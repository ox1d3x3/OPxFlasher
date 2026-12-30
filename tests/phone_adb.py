"""A tiny stand-in for adb used by the tests.

It serves partitions from a folder instead of a real phone:
  $FAKE_DEVICE_DIR/by-name/<partition>   physical partitions
  $FAKE_DEVICE_DIR/mapper/<partition>    logical partitions
  $FAKE_DEVICE_DIR/props.json            getprop values
  $FAKE_DEVICE_DIR/packages.json         system apps {name: {"removed": bool, "disabled": bool}}
  $FAKE_DEVICE_DIR/pstore/<file>         last-crash logs
Environment knobs:
  FAKE_ACCESS = su | root-shell | none   how root is obtained
  $FAKE_DEVICE_DIR/<name>.txt             another answer to one of the phone report's questions (REPORT below)
  FAKE_NO_SHA = 1                         phone has no sha256sum
  FAKE_CORRUPT = <partition>              flip a byte in dd output
  FAKE_STATE = device | recovery | unauthorized
  FAKE_LOG = <file>                        append every command run
  FAKE_AERA = 1                            the recovery is a custom one with adb (state "recovery")
  FAKE_AERA_RESULT = <line>                what the zip's installer leaves in /tmp (as if installed on the phone)
  FAKE_PUSH_DROP = 1                       the first copy to /sdcard/OPxFlasher stops half way
  FAKE_PUSH_CORRUPT = 1                    copies to /sdcard/OPxFlasher arrive with one byte changed
  FAKE_FREE_KB = <n>                       free space df reports for /sdcard
  FAKE_DD_CORRUPT = <partition>            a root dd write to it lands with one byte changed
"""


import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(os.environ["FAKE_DEVICE_DIR"])
ACCESS = os.environ.get("FAKE_ACCESS", "su")


def sha256(data: bytes) -> str:
    import hashlib  # takes longer to load than most of these commands to run

    return hashlib.sha256(data).hexdigest()


def log(cmd: str) -> None:
    path = os.environ.get("FAKE_LOG")
    if not path:
        return
    # several fake adb processes can run at once (a copy and the size polls beside it); on Windows two
    # appends from different processes can land on the same offset and one line is lost, so take a lock
    lock = path + ".lock"
    for _ in range(2000):
        try:
            os.mkdir(lock)
            break
        except (FileExistsError, PermissionError):  # Windows says the second while another process removes it
            time.sleep(0.005)
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(cmd + "\n")
    finally:
        try:
            os.rmdir(lock)
        except OSError:
            pass


def local(path: str) -> Path | None:
    for prefix, sub in (("/dev/block/by-name/", "by-name"), ("/dev/block/mapper/", "mapper")):
        if path.startswith(prefix):
            return ROOT / sub / path[len(prefix):]
    if path.startswith("/data/local/tmp/"):
        return ROOT / "data-local-tmp" / path[len("/data/local/tmp/"):]
    if path == "/dev/block/by-name":
        return ROOT / "by-name"
    if path == "/dev/block/mapper":
        return ROOT / "mapper"
    if path.startswith("/metadata/"):
        return ROOT / "metadata" / path[len("/metadata/"):]
    return None


DOWNLOAD = ROOT / "sdcard" / "Download"
PACKAGES = ROOT / "packages.json"
DEFAULT_PACKAGES = ["android", "com.android.systemui", "com.android.settings", "com.android.providers.media",
                    "com.heytap.browser", "com.oplus.games", "com.coloros.weather2", "com.android.chrome"]


def packages() -> dict:
    if PACKAGES.exists():
        return json.loads(PACKAGES.read_text())
    return {p: {"removed": False, "disabled": p == "com.coloros.weather2"} for p in DEFAULT_PACKAGES}


STATUS = {
    "dumpsys battery": ("battery", "Current Battery Service state:\n  AC powered: false\n  USB powered: true\n"
                                   "  status: 2\n  health: 2\n  present: true\n  level: 82\n  scale: 100\n"
                                   "  voltage: 4210\n  temperature: 312\n  technology: Li-ion\n"),
    "cmd wifi status | grep -oiE 'Wifi is (connected|not connected|enabled|disabled)|RSSI: -[0-9]+'":
        ("wifi", "Wifi is enabled\nWifi is connected\nRSSI: -54\n"),
    "df -k /data": ("storage", "Filesystem       1K-blocks      Used Available Use% Mounted on\n"
                               "/dev/block/dm-60 480000000 250000000 230000000  53% /data\n"),
    "head -n 3 /proc/meminfo": ("memory", "MemTotal:       15600000 kB\nMemFree:         1200000 kB\n"
                                          "MemAvailable:    7400000 kB\n"),
    "cat /proc/uptime": ("uptime", "183845.12 1100000.00\n"),
}

def _named(cmd: str) -> str:
    """The part of a phone report's command that says which one it is."""
    return next((k for k in ("IHealth", "batterystats", "thermalservice", "/proc/meminfo", "cpuinfo_max_freq", "dropbox",
                             "sensorservice", "media.camera", "wm size", "getenforce", "health_descriptor",
                             "/sys/class/oplus_chg") if k in cmd), "")


PSY, OPLUS = "/sys/class/power_supply/battery/", "/sys/class/oplus_chg/"
# command -> (file in $FAKE_DEVICE_DIR that replaces it, the answer). Only real grep output: the filter ran already.
REPORT = {
    "IHealth": ("health", "batteryCycleCount: 212\nbatteryFullChargeUah: 5820000\nbatteryStateOfHealth: 0\n"
                          "batteryFullChargeDesignCapacityUah: 6000000\neol: 1\nlifetimeA: 1\nlifetimeB: 1\n"),
    "batterystats": ("learned", "  Estimated battery capacity: 6000 mAh\n  Last learned battery capacity: 5790 mAh\n"
                                "  Time on battery: 9h 41m 12s 804ms (99.8%) realtime, 6h 2m 1s 100ms (62%) uptime\n"
                                "  Screen on: 3h 7m 40s 12ms (32.3%) 61x, Interactive: 3h 6m 1s 5ms (32%)\n"),
    "thermalservice": ("thermal", "Thermal Status: 0\nCached temperatures:\n"
                       "\tTemperature{mValue=70.0, mType=3, mName=skin, mStatus=0}\nCurrent temperatures from HAL:\n"
                       "\tTemperature{mValue=41.2, mType=0, mName=CPU0, mStatus=0}\n"
                       "\tTemperature{mValue=44.9, mType=0, mName=CPU7, mStatus=0}\n"
                       "\tTemperature{mValue=39.0, mType=1, mName=GPU0, mStatus=0}\n"
                       "\tTemperature{mValue=33.4, mType=3, mName=skin, mStatus=0}\n"
                       "\tTemperature{mValue=98.0, mType=8, mName=soc, mStatus=0}\n"
                       "Current cooling devices from HAL:\nTemperature static thresholds from HAL:\n"),
    "/proc/meminfo": ("swap", "SwapTotal:      12000000 kB\nSwapFree:        9000000 kB\n"),
    "cpuinfo_max_freq": ("cpu", "".join(f"/sys/devices/system/cpu/cpu{i}/cpufreq/cpuinfo_max_freq:"
                                        f"{4320000 if i > 5 else 3532800}\n" for i in range(8))),
    "dropbox": ("crashes", "2026-12-24 08:00:01 SYSTEM_BOOT\n2026-12-24 08:00:02 SYSTEM_LAST_KMSG\n"
                           "2026-12-24 21:10:00 data_app_crash\n2026-12-25 07:00:00 data_app_anr\n"),
    "sensorservice": ("sensors", "".join(f"type: android.sensor.{t}\n" for t in (
        "accelerometer", "gyroscope", "light", "magnetic_field", "proximity", "step_counter"))),
    "media.camera": ("cameras", "Number of camera devices: 6\n"),
    "wm size": ("screen", "Physical size: 1440x3168\nPhysical density: 640\nfps=120.00001\nfps=60.0\n"),
    "getenforce": ("selinux", "Enforcing\n"),
}
GAUGE = {PSY + "cycle_count": "212", PSY + "voltage_now": "4213000", PSY + "current_now": "-640"}
GAUGE_ROOT = {**GAUGE, OPLUS + "battery/battery_soh": "97", OPLUS + "battery/battery_fcc": "5820",
              OPLUS + "battery/design_capacity": "6000", OPLUS + "battery/battery_manu_date": "2025-01-18",
              OPLUS + "battery/battery_first_usage_date": "1970-01-01", OPLUS + "battery/authenticate": "1",
              OPLUS + "battery/battery_type": "SiC-6000", OPLUS + "common/deep_dischg_counts": "3"}


def report_answer(cmd: str, root: bool) -> str | None:
    """What the phone report asks (None: not one of its commands)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from opx import remote

    if cmd not in (remote.REPORT_ROOT if root else remote.REPORT).values():
        return None
    name = _named(cmd)
    if name in ("/sys/class/oplus_chg", "health_descriptor"):
        f = ROOT / ("wear.txt" if name == "health_descriptor" else "gauge-root.json" if root else "gauge.json")
        if name == "health_descriptor":
            return f.read_text() if f.exists() else ""
        values = json.loads(f.read_text()) if f.exists() else GAUGE_ROOT if root else GAUGE
        return "".join(f"{k}:{v}\n" for k, v in values.items())
    file, answer = REPORT[name]
    f = ROOT / f"{file}.txt"
    return f.read_text() if f.exists() else answer


def run_unprivileged(cmd: str, out) -> int | None:
    """Commands that work without root (None = not one of them)."""
    if cmd == "uname -r":  # the running kernel's release ($FAKE_DEVICE_DIR/uname, else a 6.6 GKI)
        f = ROOT / "uname"
        out.write((f.read_text() if f.exists() else "6.6.30-android15-8-o-g1a2b3c4d").strip().encode() + b"\n")
        return 0
    if cmd in STATUS:  # $FAKE_DEVICE_DIR/<name>.txt replaces an answer
        f = ROOT / f"{STATUS[cmd][0]}.txt"
        out.write((f.read_text() if f.exists() else STATUS[cmd][1]).encode())
        return 0
    if os.environ.get("FAKE_SILENT") and (cmd.startswith("echo KEYBOARD") or cmd == "pm list packages -U"):
        return 0  # a phone that doesn't answer these
    if cmd.startswith("echo KEYBOARD"):  # apps in use as the keyboard, home screen ... ("role" in packages.json)
        for role in ("KEYBOARD", "HOME", "DIALER", "SMS", "BROWSER"):
            held = [n for n, st in packages().items() if st.get("role") == role and not st["removed"]]
            out.write((role + " " + ";".join(n + "/.Ime" if role == "KEYBOARD" else n for n in held)).encode() + b"\n")
        return 0
    if cmd == "pm list packages -U":
        for name, st in sorted(packages().items()):
            if not st["removed"]:
                out.write(f"package:{name} uid:{st.get('uid', 10123)}\n".encode())
        return 0
    if cmd.startswith("dumpsys package packages"):
        for name, st in sorted(packages().items()):
            on, paused = str(not st["removed"]).lower(), str(bool(st.get("suspended"))).lower()
            out.write(f"  Package [{name}] (3b1f5ee):\n    User 0: ceDataInode=1 installed={on} hidden=false "
                      f"suspended={paused} stopped=false\n".encode())
        return 0
    m = re.match(r"dumpsys package (\S+) ", cmd)
    if m:
        st = packages().get(m.group(1))
        if st:
            persistent = " PERSISTENT" if st.get("persistent") else ""
            out.write(f"    versionName=1.2.3\n    flags=[ SYSTEM HAS_CODE{persistent} ]\n".encode())
            out.write((f"{m.group(1)}/.Main\n" if st.get("icon") else "No activity found\n").encode())
        return 0
    if cmd.startswith("pm list packages"):
        flags = cmd.split()[3:]
        for name, st in sorted(packages().items()):
            if st["removed"] and "-u" not in flags:
                continue
            if "-d" in flags and not st["disabled"]:
                continue
            if "-e" in flags and st["disabled"]:
                continue
            user = st.get("user", False)
            if ("-3" in flags and not user) or ("-s" in flags and user):
                continue
            if "-f" in flags:
                path = st.get("path") or (f"/data/app/{name}-1/base.apk" if user
                                          else f"/system/app/{name.rsplit('.', 1)[-1]}/{name}.apk")
                out.write(f"package:{path}={name}\n".encode())
            else:
                out.write(f"package:{name}\n".encode())
        return 0
    m = re.fullmatch(r"pm uninstall -k --user 0 (\S+)", cmd)
    if m:
        pk = packages()
        st = pk.get(m.group(1))
        if not st or st["removed"]:
            out.write(b"Failure [not installed for 0]\n")
            return 1
        if m.group(1) in os.environ.get("FAKE_UNINSTALL_REFUSED", "").split(","):
            # what ColorOS answers for some of its system apps
            out.write(b"Failure [DELETE_FAILED_INTERNAL_ERROR]\n")
            return 1
        st["removed"] = True
        PACKAGES.write_text(json.dumps(pk))
        out.write(b"Success\n")
        return 0
    m = re.fullmatch(r"(pm disable-user|pm enable|cmd package suspend|cmd package unsuspend) --user 0 (\S+)", cmd)
    if m:
        verb, name = m.groups()
        pk = packages()
        st = pk.get(name)
        if not st:
            sys.stderr.write(f"Unknown package: {name}\n")
            return 1
        refused = name in os.environ.get("FAKE_DISABLE_REFUSED", "").split(",")
        if verb == "pm disable-user":
            if refused:
                sys.stderr.write(f"java.lang.SecurityException: Cannot disable a protected package: {name}\n")
                return 1
            st["disabled"] = True
            out.write(f"Package {name} new state: disabled-user\n".encode())
        elif verb == "pm enable":
            st["disabled"] = False
            out.write(f"Package {name} new state: enabled\n".encode())
        elif verb == "cmd package suspend":
            if name in os.environ.get("FAKE_SUSPEND_REFUSED", "").split(","):
                out.write(f"Package {name} new suspended state: false\n".encode())
                return 0
            st["suspended"] = True
            out.write(f"Package {name} new suspended state: true\n".encode())
        else:
            st["suspended"] = False
            out.write(f"Package {name} new suspended state: false\n".encode())
        PACKAGES.write_text(json.dumps(pk))
        return 0
    m = re.fullmatch(r"pm list packages -e --user 0 (\S+)", cmd)
    if m:
        st = packages().get(m.group(1))
        if st and not st["removed"] and not st["disabled"]:
            out.write(f"package:{m.group(1)}\n".encode())
        return 0
    m = re.fullmatch(r"cmd package install-existing --user 0 (\S+)", cmd)
    if m:
        pk = packages()
        if m.group(1) not in pk:
            sys.stderr.write(f"Package {m.group(1)} doesn't exist\n")
            return 1
        pk[m.group(1)]["removed"] = False
        PACKAGES.write_text(json.dumps(pk))
        out.write(f"Package {m.group(1)} installed for user: 0\n".encode())
        return 0
    if cmd == "logcat -d -b all":
        out.write(b"11-13 08:00:00.000  1000  1000 I ActivityManager: Start proc FAKE0001\n")
        return 0
    return None


def run(cmd: str, root: bool) -> int:
    out = sys.stdout.buffer
    if cmd == "ls -t /sdcard/Download":  # shared storage needs no root
        DOWNLOAD.mkdir(parents=True, exist_ok=True)
        files = sorted(DOWNLOAD.iterdir(), key=lambda f: f.stat().st_mtime_ns, reverse=True)
        out.write("".join(f.name + "\n" for f in files).encode())
        return 0
    if cmd == "id -u":
        out.write(b"0\n" if root else b"2000\n")
        return 0
    if cmd.startswith(("grep -", "dumpsys ", "wm ", "getenforce")):
        said = report_answer(cmd, root)
        if said is not None:
            out.write(said.encode())
            return 0 if said else 1
    handled = run_unprivileged(cmd, out)
    if handled is not None:
        return handled
    m = re.fullmatch(r"getprop ([\w.]+)", cmd)
    if m:
        props = json.loads((ROOT / "props.json").read_text())
        out.write((props.get(m.group(1), "") + "\n").encode())
        return 0
    if cmd == "getprop":
        props = json.loads((ROOT / "props.json").read_text())
        for k, v in props.items():
            out.write(f"[{k}]: [{v}]\n".encode())
        return 0
    if not root:
        sys.stderr.write("Permission denied\n")
        return 1
    if cmd.startswith("grep -ohs -e androidboot.verifiedbootstate"):
        f = ROOT / "bootconfig"  # what the bootloader told the kernel; missing = hidden
        out.write(f.read_bytes() if f.exists() else b"")
        return 0
    if cmd == "dmesg":
        out.write(b"[    0.000000] Booting Linux on physical CPU 0x0 serial FAKE0001\n")
        return 0
    if cmd == "ls -1 /sys/fs/pstore":
        d = ROOT / "pstore"
        for name in sorted(os.listdir(d)) if d.is_dir() else []:
            out.write((name + "\n").encode())
        return 0
    m = re.fullmatch(r"cat /sys/fs/pstore/(\S+)", cmd)
    if m:
        f = ROOT / "pstore" / m.group(1)
        if not f.exists():
            sys.stderr.write("No such file or directory\n")
            return 1
        out.write(f.read_bytes())
        return 0
    if cmd == "cat /proc/last_kmsg":
        sys.stderr.write("cat: /proc/last_kmsg: No such file or directory\n")
        return 1
    m = re.fullmatch(r"ls -1 (\S+)", cmd)
    if m:
        p = local(m.group(1))
        if not p or not p.is_dir():
            sys.stderr.write("No such file or directory\n")
            return 1
        for name in sorted(os.listdir(p)):
            out.write((name + "\n").encode())
        return 0
    m = re.fullmatch(r"blockdev --getsize64 (\S+)", cmd)
    if m:
        p = local(m.group(1))
        out.write(f"{p.stat().st_size}\n".encode())
        return 0
    m = re.fullmatch(r"sha256sum (\S+)", cmd)
    if m:
        if os.environ.get("FAKE_NO_SHA"):
            sys.stderr.write("sha256sum: inaccessible or not found\n")
            return 127
        p = local(m.group(1))
        out.write(f"{sha256(p.read_bytes())}  {m.group(1)}\n".encode())
        return 0
    # fix bootloader (root): make writable, write, read back, clean up
    m = re.fullmatch(r"blockdev --setrw (\S+)", cmd)
    if m:
        return 0 if local(m.group(1)) and local(m.group(1)).exists() else 1
    m = re.fullmatch(r"dd if=(/data/local/tmp/\S+) of=(/dev/block/by-name/\S+) bs=4M conv=fsync && sync", cmd)
    if m:
        src, dst = local(m.group(1)), local(m.group(2))
        data = bytearray(src.read_bytes())
        if os.environ.get("FAKE_DD_CORRUPT") == dst.name and data:
            data[-1] ^= 0xFF
        current = dst.read_bytes()
        dst.write_bytes(bytes(data) + current[len(data):])
        return 0
    m = re.fullmatch(r"head -c (\d+) (\S+) \| sha256sum", cmd)
    if m:
        data = local(m.group(2)).read_bytes()[: int(m.group(1))]
        out.write(f"{sha256(data)}  -\n".encode())
        return 0
    m = re.fullmatch(r"rm -f (/data/local/tmp/\S+(?: /data/local/tmp/\S+)*)", cmd)
    if m:
        for f in m.group(1).split():
            local(f).unlink(missing_ok=True)
        return 0
    m = re.fullmatch(r"dd if=(\S+) bs=\d+ 2>/dev/null", cmd)
    if m:
        p = local(m.group(1))
        data = bytearray(p.read_bytes())
        if os.environ.get("FAKE_CORRUPT") == p.name and data:
            data[0] ^= 0xFF
        out.write(bytes(data))
        return 0
    sys.stderr.write(f"fake adb: unsupported command: {cmd}\n")
    return 99


def boot_mode() -> str:
    """Mode shared with fake_fastboot.py (android when no state file)."""
    state = ROOT / "fastboot.json"
    return json.loads(state.read_text())["mode"] if state.exists() else "android"


def phone_file(path: str) -> Path:
    """/sdcard/... and /tmp/... on the fake phone."""
    path = path.strip("'\"")
    for prefix in ("/sdcard/", "/tmp/"):
        if path.startswith(prefix):
            return ROOT / prefix.strip("/") / path[len(prefix):]
    raise AssertionError(path)


def aera(args: list[str]) -> int | None:
    """Route B: the copy to internal storage and what the custom recovery answers (None: not one of these)."""
    if args[:1] == ["push"] and args[2].startswith("/sdcard/OPxFlasher/"):
        src, dst = Path(args[1]), phone_file(args[2])
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        log(f"push {args[2]}")
        dropped = ROOT / "push-dropped"
        if os.environ.get("FAKE_PUSH_DROP") and not dropped.exists():
            dropped.write_text("1")
            dst.write_bytes(data[: len(data) // 2])
            sys.stderr.write("adb: error: failed to copy: no devices/emulators found\n")
            return 1
        if os.environ.get("FAKE_PUSH_CORRUPT"):
            data = data[:-1] + bytes([data[-1] ^ 1])
        dst.write_bytes(data)
        return 0
    if args[:1] == ["pull"] and args[1].startswith("/tmp/"):
        f = phone_file(args[1])
        if not f.exists():
            sys.stderr.write(f"adb: error: remote object '{args[1]}' does not exist\n")
            return 1
        Path(args[2]).write_bytes(f.read_bytes())
        return 0
    if args[:1] != ["shell"]:
        return None
    cmd = " ".join(args[1:])
    m = re.fullmatch(r"(stat -c %s|sha256sum|ls|rm -f|mkdir -p|cat) ('?/(?:sdcard|tmp)/\S*)", cmd)
    if cmd == "df -k /sdcard":
        free = int(os.environ.get("FAKE_FREE_KB", str(64 * 1024 * 1024)))
        print("Filesystem 1K-blocks Used Available Use% Mounted on")
        print(f"/dev/fuse 100000000 1 {free} 1% /storage/emulated")
        return 0
    if not m:
        return None
    log(cmd)
    op, f = m.group(1), phone_file(m.group(2))
    if op == "mkdir -p":
        f.mkdir(parents=True, exist_ok=True)
        return 0
    if op == "rm -f":
        if f.exists():
            f.unlink()
        return 0
    if op == "cat" and f.name == "opx-install.result" and not f.exists() and os.environ.get("FAKE_AERA_RESULT"):
        # the owner installed the zip on the phone: the installer left its line, and its log
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(os.environ["FAKE_AERA_RESULT"] + "\n")
        (f.parent / "opx-install.log").write_text("OPxFlasher full ROM installer\n")
    if not f.exists():
        sys.stderr.write(f"{op.split()[0]}: {m.group(2)}: No such file or directory\n")
        return 1
    if op == "stat -c %s":
        print(f.stat().st_size)
    elif op == "sha256sum":
        print(f"{sha256(f.read_bytes())}  {m.group(2)}")
    elif op == "ls":
        print(m.group(2).strip("'"))
    else:
        sys.stdout.write(f.read_text())
    return 0


OP_PROTECTED = ("android", "com.android.systemui", "com.android.settings", "com.android.phone")


def op_debloat_engine(args: list[str]) -> int:
    """OP Debloater's engine in machine mode (-m), as bin/debloater answers: removal chain uninstall ->
    disable -> suspend, its protected list, a summary line."""
    cmd, rest = args[0], args[1:]
    pk = packages()
    names: list[str] = []
    label = ""
    i = 0
    while i < len(rest):
        if rest[i] == "-f":
            src = rest[i + 1]
            assert src.startswith("/data/media/0/debloater/"), src  # root has no /sdcard FUSE view
            f = ROOT / "sdcard" / src[len("/data/media/0/"):]
            if not f.exists():
                print(f"E\tCannot read {src}")
                return 1
            names += json.loads(f.read_text())["packages"]
            i += 2
        elif rest[i] == "--label":
            label = rest[i + 1]
            i += 2
        else:
            names.append(rest[i])
            i += 1
    log(f"op-debloat {cmd} {' '.join(names)}")
    if cmd == "undo":
        state = ROOT / "op-debloat-state.json"
        names = json.loads(state.read_text()) if state.exists() else []
        if not names:
            print("E\tNothing to undo.")
            return 1
        cmd = "restore"
    print(f"T\t{len(names)}\t{label or cmd}")
    ok = skip = fail = 0
    removed = []
    for name in sorted(set(names)):
        st = pk.get(name)
        if cmd == "remove":
            if name in OP_PROTECTED:
                print(f"R\t{name}\tskip\t-\tprotected")
                skip += 1
            elif not st:
                print(f"R\t{name}\tskip\t-\tnot installed")
                skip += 1
            elif name in os.environ.get("FAKE_UNINSTALL_REFUSED", "").split(","):
                st["disabled"] = True
                print(f"R\t{name}\tok\tdisabled\tuninstall refused, fell back")
                ok += 1
                removed.append(name)
            else:
                st["removed"] = True
                print(f"R\t{name}\tok\tuninstalled\t")
                ok += 1
                removed.append(name)
        else:
            if not st:
                print(f"R\t{name}\tskip\t-\tnot on device")
                skip += 1
            else:
                st["removed"] = st["disabled"] = False
                print(f"R\t{name}\tok\tinstalled\t")
                ok += 1
    PACKAGES.write_text(json.dumps(pk))
    if cmd == "remove":
        (ROOT / "op-debloat-state.json").write_text(json.dumps(removed))
    print(f"S\t{ok}\t{skip}\t{fail}")
    return 0


def phone_shell() -> int:
    """`adb shell` with a terminal: a prompt, what's typed comes back, su changes the prompt, Ctrl+C a new one."""
    def say(text):
        sys.stdout.buffer.write(text.encode())
        sys.stdout.buffer.flush()

    who = "$"
    while True:
        say(f"\x1b]0;adb\x07PJZ110:/ {who} ")
        typed = b""
        while not typed.endswith((b"\n", b"\x03", b"\x04")):
            c = os.read(0, 1)
            if not c:
                return 0
            typed += c
        word = typed.decode().strip("\n")
        if word.endswith("\x03"):
            say("^C\r\n")
        elif word.endswith("\x04") or word == "exit":
            say(word.strip("\x04") + "\r\n")
            if who == "$":
                return 0
            who = "$"
        else:
            say(word + "\r\n")
            if word == "su":
                who = "#"
            elif word:
                say(f"\x1b[1;32mran {word}\x1b[0m\r\n")


def main(argv: list[str]) -> int:
    args = list(argv)
    if args[:1] == ["-s"]:
        args = args[2:]
    in_aera = boot_mode() == "recovery" and os.environ.get("FAKE_AERA")
    if args[:1] == ["devices"]:
        state = os.environ.get("FAKE_STATE", "device")
        print("List of devices attached")
        if boot_mode() == "android":
            extra = " product:PJZ110 model:PJZ110 device:testdevice transport_id:1" if args[1:2] == ["-l"] else ""
            print(f"FAKE0001       {state}{extra}")
        elif in_aera:
            print("FAKE0001       recovery")
        return 0
    if boot_mode() != "android" and not in_aera:
        sys.stderr.write("adb: no devices/emulators found\n")
        return 1
    if args[:1] == ["get-state"]:
        print("recovery" if in_aera else os.environ.get("FAKE_STATE", "device"))
        return 0
    if args[:1] == ["shell"] and "-tt" in args:
        return phone_shell()
    handled = aera(args)
    if handled is not None:
        return handled
    if in_aera and args[:1] != ["reboot"]:
        sys.stderr.write(f"fake adb (recovery): unsupported args {args}\n")
        return 99
    if args[:1] == ["push"] and args[2].startswith("/sdcard/debloater/"):
        f = ROOT / "sdcard" / args[2][len("/sdcard/"):]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(Path(args[1]).read_bytes())
        log(f"push {args[2]}")
        return 0
    if args[:1] == ["push"] and args[2].startswith("/data/local/tmp/"):
        f = local(args[2])
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(Path(args[1]).read_bytes())
        log(f"push {args[2]}")
        return 0
    if args[:1] == ["push"]:
        src, dst = Path(args[1]), args[2]
        assert dst.startswith("/sdcard/Download/"), dst
        DOWNLOAD.mkdir(parents=True, exist_ok=True)
        (DOWNLOAD / dst.rsplit("/", 1)[1]).write_bytes(src.read_bytes())
        log(f"push {dst}")
        return 0
    if args[:1] == ["pull"]:
        src, dst = args[1], Path(args[2])
        f = DOWNLOAD / src.rsplit("/", 1)[1]
        if not f.exists():
            sys.stderr.write(f"adb: error: remote object '{src}' does not exist\n")
            return 1
        dst.write_bytes(f.read_bytes())
        return 0
    if args[:1] == ["reboot"]:
        state_file = ROOT / "fastboot.json"
        state = json.loads(state_file.read_text())
        target = args[1] if len(args) > 1 else ""
        state["mode"] = {"bootloader": "bootloader", "fastboot": "fastbootd", "recovery": "recovery", "": "android"}[target]
        state.setdefault("log", []).append(f"adb reboot {target}".strip())
        state_file.write_text(json.dumps(state, indent=1))
        return 0
    if args and args[0] in ("shell", "exec-out"):
        if os.environ.get("FAKE_READS_STDIN"):  # like the real `adb shell`, which passes its input to the phone
            import threading

            t = threading.Thread(target=lambda: os.read(0, 65536), daemon=True)
            t.start()
            t.join(0.2)
        cmd = " ".join(args[1:])
        log(cmd)
        root = ACCESS == "root-shell"
        if cmd.startswith("mkdir -p /sdcard/debloater/"):
            return 0
        m = re.fullmatch(r"su -c '(.*)'", cmd)
        if m:
            if ACCESS != "su":
                sys.stderr.write("/system/bin/sh: su: inaccessible or not found\n")
                return 127
            inner = m.group(1)
            # OP Debloater: FAKE_OP_DEBLOAT=1 installed, =disabled installed but disabled in the root manager
            mod = os.environ.get("FAKE_OP_DEBLOAT", "")
            engine = "/data/adb/modules/debloater_systemless_x1/bin/debloater"
            if inner.startswith("id -u;"):
                print("0")
                if mod:
                    print("opx-engine")
                if mod == "disabled":
                    print("opx-off")
                return 0
            if inner.startswith(f"sh {engine} -m "):
                if not mod:
                    sys.stderr.write(f"sh: {engine}: No such file or directory\n")
                    return 127
                return op_debloat_engine(inner[len(f"sh {engine} -m "):].split())
            return run(inner, True)
        return run(cmd, root)
    sys.stderr.write(f"fake adb: unsupported args {args}\n")
    return 99


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
