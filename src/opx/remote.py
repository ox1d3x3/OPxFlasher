"""Read-only commands that run on the phone over ADB.

Every command sent to the device is built in this module, from a small fixed
set of read-only programs (getprop, id, ls, blockdev, sha256sum and
``dd if=`` with no ``of=``). Partition names and paths are validated before
they are placed into a command string, so nothing from a partition table or
a profile can inject extra shell syntax.

Log readers (``logcat -d``, ``dmesg``, ``cat`` of /sys/fs/pstore files and
/proc/last_kmsg) are matched as exact commands.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

from opx.tools import Result, Tool

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
# block devices, plus the one folder that says whether an OTA update is still in progress
PATH_RE = re.compile(r"^(/dev/block/[A-Za-z0-9_./\-]+|/metadata/ota/snapshots)$")

BY_NAME_DIRS = ("/dev/block/by-name", "/dev/block/bootdevice/by-name")
MAPPER_DIR = "/dev/block/mapper"

DD_BLOCK = 4 * 1024 * 1024

# Read-only log readers, matched exactly
PSTORE_DIR = "/sys/fs/pstore"
LOG_COMMANDS = {"logcat": "logcat -d -b all", "dmesg": "dmesg", "last_kmsg": "cat /proc/last_kmsg"}
PSTORE_CAT_RE = re.compile(r"^cat /sys/fs/pstore/[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
# what the bootloader told the kernel about its lock, and nothing else from there (serial numbers are next to it)
KERNEL_LOCK_COMMAND = ("grep -ohs -e androidboot.verifiedbootstate[^a-z]*[a-z]* "
                       "-e androidboot.vbmeta.device_state[^a-z]*[a-z]* /proc/bootconfig /proc/cmdline")
# for the Phone page (phoneinfo.py), matched exactly: `dumpsys battery` with anything after it can change things, and
# the whole Wi-Fi status has the network's name and the phone's addresses in it
STATUS = {
    "battery": "dumpsys battery",
    "wifi": "cmd wifi status | grep -oiE 'Wifi is (connected|not connected|enabled|disabled)|RSSI: -[0-9]+'",
    "storage": "df -k /data",
    "memory": "head -n 3 /proc/meminfo",
    "uptime": "cat /proc/uptime",
}
# for the phone report (phonereport.py), matched exactly like STATUS. Each one lets only the named fields through, on
# the phone: the whole answers have the battery's serial number, app names or camera users in them.
_PSY, _OPLUS = "/sys/class/power_supply/battery", "/sys/class/oplus_chg"
GAUGE_FILES = (
    *(f"{_PSY}/{f}" for f in ("cycle_count", "charge_full", "charge_full_design", "current_now", "voltage_now")),
    *(f"{_OPLUS}/battery/{f}" for f in (
        "battery_soh", "battery_cc", "battery_fcc", "battery_qmax", "design_capacity", "battery_manu_date",
        "battery_first_usage_date", "battery_type", "authenticate")),
    f"{_OPLUS}/common/deep_dischg_counts",
)
REPORT = {
    "health": "dumpsys android.hardware.health.IHealth/default | grep -oE '(batteryCycleCount|batteryFullChargeUah|"
              "batteryFullChargeDesignCapacityUah|batteryStateOfHealth|batteryManufacturingDateSeconds|"
              "batteryFirstUsageSeconds|eol|lifetimeA|lifetimeB): [0-9]+'",
    "learned": "dumpsys batterystats --charged | grep -E '^ *(Estimated battery capacity|Last learned battery capacity|"
               "Time on battery|Screen on): '",
    "gauge": "grep -sH . " + " ".join(GAUGE_FILES),
    "thermal": "dumpsys thermalservice | grep -E 'Thermal Status:|temperatures|cooling devices|Temperature.mValue='",
    "swap": "grep -E '^Swap(Total|Free):' /proc/meminfo",
    "cpu": "grep -sH . /sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq",
    "crashes": "dumpsys dropbox | grep -oE '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8} [A-Za-z_]+'",
    "sensors": "dumpsys sensorservice | grep -oE 'type: +android[.]sensor[.][a-z_]+' | sort -u",
    "cameras": "dumpsys media.camera | grep -E '^Number of camera devices: [0-9]+'",
    "screen": "wm size; wm density; dumpsys display | grep -oE 'fps=[0-9.]+' | sort -u",
    "selinux": "getenforce",
}
# what only root can read; wrapped in su -c '...', so without single quotes
REPORT_ROOT = {
    "gauge": REPORT["gauge"],
    "storage": "grep -sH . /sys/bus/platform/devices/*ufs*/health_descriptor/life_time_estimation_a "
               "/sys/bus/platform/devices/*ufs*/health_descriptor/life_time_estimation_b "
               "/sys/bus/platform/devices/*ufs*/health_descriptor/eol_info",
}


class UnsafeCommand(ValueError):
    pass


def check_name(name: str) -> str:
    if not NAME_RE.match(name) or ".." in name:
        raise UnsafeCommand(f"Refusing unexpected partition name: {name!r}")
    return name


def check_path(path: str) -> str:
    if not PATH_RE.match(path) or ".." in path:
        raise UnsafeCommand(f"Refusing unexpected device path: {path!r}")
    return path


def _assert_read_only(cmd: str) -> None:
    tokens = cmd.split()
    if not tokens:
        raise UnsafeCommand("empty command")
    if cmd in ("uname -r", KERNEL_LOCK_COMMAND, *STATUS.values(), *REPORT.values(), *REPORT_ROOT.values()):
        return
    if cmd in LOG_COMMANDS.values() or PSTORE_CAT_RE.match(cmd) or cmd == f"ls -1 {PSTORE_DIR}":
        return
    allowed = {"getprop", "id", "ls", "blockdev", "sha256sum", "dd", "readlink"}
    if tokens[0] not in allowed:
        raise UnsafeCommand(f"'{tokens[0]}' is not on the read-only allow list")
    if tokens[0] == "dd" and any(t.startswith("of=") for t in tokens):
        raise UnsafeCommand("dd with of= is never allowed in read-only mode")
    if tokens[0] == "blockdev" and tokens[1:2] != ["--getsize64"]:
        raise UnsafeCommand("only 'blockdev --getsize64' is allowed")
    for bad in (";", "&", "|", "`", "$", ">", "<", "'", '"', "\\", "\n", "\r"):
        # 2>/dev/null is the only redirection we add, and only to dd.
        if bad in cmd.replace("2>/dev/null", ""):
            raise UnsafeCommand(f"shell metacharacter {bad!r} not allowed")


@dataclass
class Access:
    """How we get root on the device for reading partitions."""

    kind: str  # "root-shell" (recovery / adb root), "su" (Magisk/KSU/APatch) or "none"

    @property
    def usable(self) -> bool:
        return self.kind in ("root-shell", "su")


class RemoteShell:
    def __init__(self, adb: Tool, access: Access | None = None):
        self.adb = adb
        self.access = access or Access("none")

    def _wrap(self, cmd: str) -> str:
        _assert_read_only(cmd)
        if self.access.kind == "su":
            return f"su -c '{cmd}'"
        return cmd

    def shell(self, cmd: str, timeout: float = 30) -> Result:
        return self.adb.run("shell", self._wrap(cmd), timeout=timeout)

    def stream(self, cmd: str) -> subprocess.Popen:
        """Binary-safe output stream (adb exec-out, no pty)."""
        return self.adb.popen("exec-out", self._wrap(cmd))

    # --- probes -------------------------------------------------------

    def detect_access(self) -> Access:
        plain = self.adb.run("shell", "id -u", timeout=15)
        if plain.ok and plain.stdout.strip() == "0":
            self.access = Access("root-shell")
            return self.access
        su = self.adb.run("shell", "su -c 'id -u'", timeout=20)
        if su.ok and su.stdout.strip().splitlines()[-1:] == ["0"]:
            self.access = Access("su")
        else:
            self.access = Access("none")
        return self.access

    def getprops(self) -> dict[str, str]:
        res = self.adb.run("shell", "getprop", timeout=20)
        props: dict[str, str] = {}
        for line in res.stdout.splitlines():
            m = re.match(r"^\[(.+?)\]: \[(.*)\]$", line.strip())
            if m:
                props[m.group(1)] = m.group(2)
        return props

    def list_dir(self, path: str) -> list[str]:
        check_path(path)
        res = self.shell(f"ls -1 {path}")
        if not res.ok:
            return []
        return [n.strip() for n in res.stdout.splitlines() if n.strip() and NAME_RE.match(n.strip())]

    def size_of(self, path: str) -> int | None:
        check_path(path)
        res = self.shell(f"blockdev --getsize64 {path}")
        try:
            return int(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None

    def sha256_of(self, path: str, timeout: float = 1800) -> str | None:
        check_path(path)
        res = self.shell(f"sha256sum {path}", timeout=timeout)
        if not res.ok:
            return None
        m = re.match(r"^([0-9a-fA-F]{64})\s", res.stdout.strip())
        return m.group(1).lower() if m else None

    def dd_stream(self, path: str) -> subprocess.Popen:
        check_path(path)
        return self.stream(f"dd if={path} bs={DD_BLOCK} 2>/dev/null")

    def read_small(self, path: str, limit: int = 64 * 1024 * 1024) -> bytes | None:
        """Read a whole small partition (vbmeta, xbl_config ...) into memory."""
        proc = self.dd_stream(path)
        assert proc.stdout is not None
        data = proc.stdout.read(limit + 1)
        if len(data) > limit:
            proc.kill()
            proc.wait(timeout=10)
            return None
        proc.wait(timeout=60)
        return data if proc.returncode == 0 and data else None

    # --- logs (read-only) ----------------------------------------------------

    def list_pstore(self) -> list[str]:
        res = self.shell(f"ls -1 {PSTORE_DIR}")
        if not res.ok:
            return []
        return [n.strip() for n in res.stdout.splitlines() if n.strip() and NAME_RE.match(n.strip())]

    def read_log(self, which: str, name: str = "") -> Result:
        if which == "pstore":
            check_name(name)
            cmd = f"cat {PSTORE_DIR}/{name}"
        else:
            cmd = LOG_COMMANDS[which]
        return self.shell(cmd, timeout=120)
