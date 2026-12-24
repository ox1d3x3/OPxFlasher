"""Fix bootloader fastboot on China hardware that took ColorOS 17 (abl / engineering_cdt from Android 16).

ColorOS 17's own abl / engineering_cdt break the bootloader's fastboot mode on China hardware (PJZ110,
also after a conversion to Global); fastbootd and Android still work. Writing Android 16's two images back
brings fastboot back. This is the community fix (yashaswee-exe's AndroidGuides wiki, "Fixing bootloader on
ColorOS17"), done with checks:

- the images come from the last Android 16 build: PJZ110_16.0.10.501(CN01), or the last Global one,
  16.0.10.600(EX01). Owners found that earlier 16 builds' abl / engineering_cdt don't bring fastboot back.
  The build is read from the backup / ROM / catalog release they come from, or confirmed by the owner
  for loose .img files;
- abl must be a signed ELF and both must fit their partitions;
- both slots are written, the inactive one first, so a fall-back to the other slot doesn't break fastboot
  again;
- two ways, both for an unlocked bootloader: fastbootd from the PC (no root), or root over adb (su + dd), where the
  phone's current images are saved to the PC first and every write is read back and compared.

Nothing else is ever written. OPxFlasher doesn't relock the bootloader.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from opx import flashlog
from opx.device import parse_fastboot_devices
from opx.fastboot import Fastboot, FastbootError
from opx.profile import Profile
from opx.tools import Tool

IMAGES = ("abl", "engineering_cdt")
# the last Android 16 builds: the only ones confirmed to bring fastboot back
CONFIRMED = {
    (16, 0, 10, 501): "PJZ110_16.0.10.501(CN01), the last China 16 build",
    (16, 0, 10, 600): "16.0.10.600(EX01), the last Global 16 build",
}
CN_MODEL = "PJZ110"
CONFIRMED_TEXT = "16.0.10.501 (China, PJZ110) or 16.0.10.600 (Global)"
MANUAL_HINT = (
    "To add the images yourself: download abl.img and engineering_cdt.img of PJZ110_16.0.10.501(CN01) (or the "
    "Global 16.0.10.600) - for example from the OTA catalog at roms.danielspringer.at, which offers a build's "
    "single images - or take them from that full ROM, then choose them under 'abl.img and engineering_cdt.img "
    "files'.")
ELF = b"\x7fELF"
TMP = "/data/local/tmp"
_VERSION = re.compile(r"(?<![\d.])(\d{2})\.(\d+)\.(\d+)\.(\d+)")

HARDWARE_WARNING = (
    "Only for China hardware (PJZ110, also after a conversion to Global) on ColorOS / OxygenOS 17. A converted "
    "phone reports a Global model, so make sure it is China hardware: factory-Global phones keep working "
    "fastboot on 17 and don't need this.")
RELOCK_WARNING = (
    "OPxFlasher doesn't relock the bootloader. If you relock by hand, the phone must be completely stock first "
    "(no root, no custom kernel or recovery, stock vbmeta): relocking with anything modified bricks it.")

Emit = Callable[[str], None]


class FixBootError(RuntimeError):
    pass


def default_save_dir() -> Path:
    """Where the root way saves the phone's current abl / engineering_cdt before writing."""
    from datetime import datetime

    return Path.home() / "OPxFlasher-backups" / f"fixboot-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def parse_version(text: str) -> tuple[int, ...] | None:
    """'PJZ110_16.0.10.501(CN01)' -> (16, 0, 10, 501)."""
    m = _VERSION.search(text or "")
    return tuple(int(g) for g in m.groups()) if m else None


def version_text(v: tuple[int, ...] | None) -> str:
    return ".".join(map(str, v)) if v else "unknown"


@dataclass
class FixImages:
    files: dict[str, Path]
    source: str  # where they came from, for the log
    version: tuple[int, ...] | None = None  # the Android build they're from; None = not known
    confirmed: bool = False  # loose files: the owner confirmed they're from 16.0.10.501 / 16.0.10.600
    notes: list[str] = field(default_factory=list)

    def sha(self, name: str) -> str:
        return hashlib.sha256(self.files[name].read_bytes()).hexdigest()


# --- where the images come from ------------------------------------------------------------------------


def from_files(abl: Path | str, cdt: Path | str, confirmed: bool = False) -> FixImages:
    files = {"abl": Path(abl), "engineering_cdt": Path(cdt)}
    names = " ".join(p.name for p in files.values())
    return FixImages(files, f"files {names}", parse_version(names), confirmed)


def from_backup(folder: Path | str) -> FixImages:
    """The images of the build that ran when the backup was taken (its active slot's copies)."""
    folder = Path(folder)
    try:
        manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise FixBootError(f"{folder} isn't an OPxFlasher backup (no readable manifest.json).") from e
    device = manifest.get("device") or {}
    slot = device.get("slot_suffix") or ""
    shas = {r.get("file"): r.get("sha256") for r in manifest.get("partitions", []) if isinstance(r, dict)}
    files = {}
    for name in IMAGES:
        candidates = [f"{name}{slot}.img"] if slot in ("_a", "_b") else [f"{name}_a.img", f"{name}_b.img"]
        found = next((folder / c for c in candidates if (folder / c).is_file()), None)
        if found is None:
            raise FixBootError(f"The backup has no {candidates[0]}: back up with the Full or Critical mode.")
        want = shas.get(found.name)
        if want and hashlib.sha256(found.read_bytes()).hexdigest() != want:
            raise FixBootError(f"{found.name} in the backup doesn't match its recorded hash: the backup is damaged.")
        files[name] = found
    build = device.get("build", "")
    return FixImages(files, f"backup {folder.name} ({build or 'build unknown'})", parse_version(build))


def from_rom(path: Path | str, workdir: Path) -> FixImages:
    from opx.rom.ota import RomError, materialize, open_rom

    try:
        rom = open_rom(path)
    except (RomError, OSError) as e:
        raise FixBootError(f"Can't read {Path(path).name}: {e}") from e
    text = " ".join([rom.metadata.get("post-display-id", ""), rom.metadata.get("version_name", ""),
                     Path(path).name])
    version = parse_version(text)
    if version is None and rom.android and rom.android != "16":
        raise FixBootError(f"This ROM is Android {rom.android}: the fix needs Android 16's images.")
    workdir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in IMAGES:
        if rom.image(name) is None:
            raise FixBootError(f"This ROM has no {name}.")
        try:
            files[name] = materialize(rom, name, workdir / f"{name}.img")
        except (RomError, OSError) as e:
            raise FixBootError(f"Can't take {name} from the ROM: {e}") from e
    return FixImages(files, f"ROM {Path(path).name}", version)


def from_release(release, workdir: Path, opener=None) -> FixImages:
    """Only the two images, read from the official package on the server (a few MB of a 9 GB zip)."""
    from opx import catalog, otadl
    from opx.rom import remote_zip

    try:
        reader = remote_zip.HttpReader(release.source_url, otadl.updater_headers(release.model, "16"),
                                       catalog.DOWNLOAD_HOSTS, opener)
        files = remote_zip.fetch_images(reader, list(IMAGES), workdir)
    except remote_zip.RemoteError as e:
        raise FixBootError(str(e)) from e
    return FixImages(files, f"official package {release.version}", parse_version(release.version),
                     notes=[f"{reader.requests} requests to the official server"])


def pick_release(releases) -> object | None:
    """A confirmed build in a catalog list: the China 16.0.10.501 first, else the Global 16.0.10.600."""
    good = [(v, r) for r in releases if (v := parse_version(r.version or r.ota_version)) and version_ok(v)]
    return min(good, key=lambda vr: vr[0])[1] if good else None


def find_release(model: str, fetch=None):
    """The confirmed build: PJZ110_16.0.10.501 from the catalog, else the phone's own model's 16.0.10.600."""
    from opx import catalog

    fetch = fetch or catalog.for_phone
    for m in dict.fromkeys([CN_MODEL, model]):
        if not m:
            continue
        try:
            rel = pick_release(fetch(m))
        except catalog.CatalogError:
            continue
        if rel is not None:
            return rel
    return None


# --- checks -------------------------------------------------------------------------------------------------


def version_ok(v: tuple[int, ...] | None) -> bool:
    return bool(v) and tuple(v) in CONFIRMED


def check_images(fix: FixImages, sizes: dict[str, int | None] | None = None) -> list[str]:
    problems = []
    if fix.version is not None:
        if not version_ok(fix.version):
            problems.append(f"These images are from {version_text(fix.version)}: only the last Android 16 "
                            f"builds are confirmed to bring fastboot back, {CONFIRMED_TEXT}. Earlier 16 builds' "
                            "images don't work, and older ones can be below the phone's anti-rollback level.")
    elif not fix.confirmed:
        problems.append("The build these images come from isn't known: confirm they're from "
                        f"{CONFIRMED_TEXT}.")
    data = {}
    for name in IMAGES:
        f = fix.files.get(name)
        if f is None or not f.is_file():
            problems.append(f"No {name} image.")
            continue
        data[name] = f.read_bytes()
        if len(data[name]) < 4096 or len(set(data[name][:65536])) < 2:
            problems.append(f"{f.name} is empty or blank: not a {name} image.")
        size = (sizes or {}).get(name)
        if size and len(data[name]) > size:
            problems.append(f"{f.name} ({len(data[name]):,} bytes) is bigger than {name} ({size:,} bytes).")
    if "abl" in data and not data["abl"].startswith(ELF):
        problems.append("The abl image isn't a signed bootloader (ELF) image.")
    if len(data) == 2 and data["abl"] == data["engineering_cdt"]:
        problems.append("abl and engineering_cdt are the same file.")
    return problems


def eligibility(profile: Profile, android: str, hardware: str) -> tuple[list[str], list[str]]:
    """(problems, warnings) for this phone."""
    problems, warnings = [], [HARDWARE_WARNING, RELOCK_WARNING]
    if not profile.fastboot_fix:
        problems.append(f"The fix isn't available for {profile.name}. The only confirmed images are the OnePlus 13's, "
                        "and another phone's abl can leave a phone that never starts again.")
    m = re.match(r"\d+", android or "")
    if m and int(m.group()) < (profile.cn_hardware_from_android or 17):
        problems.append(f"The phone runs Android {android}: fastboot isn't broken before "
                        f"{profile.cn_hardware_from_android or 17}.")
    if hardware and hardware != "cn":
        warnings.insert(0, "This phone is set as Global hardware in OPxFlasher: factory-Global phones don't "
                           "need the fix. Continue only if it really is China hardware.")
    return problems, warnings


# --- fastboot helpers ------------------------------------------------------------------------------------------


def wait_fastboot(tool: Tool, profile: Profile, want: str, timeout: float = 180, emit: Emit | None = None,
                  cancel: Callable[[], bool] | None = None, poll: float = 1.0) -> Fastboot | None:
    """The phone in fastboot mode `want` (bootloader / fastbootd), or None after `timeout`."""
    start = time.monotonic()
    told = False
    while time.monotonic() - start < timeout:
        if cancel and cancel():
            raise FixBootError("Stopped.")
        res = tool.run("devices", timeout=15)
        for serial in parse_fastboot_devices(res.stdout):
            fb = Fastboot(tool.bind(serial), profile)
            try:
                if fb.mode() == want:
                    return fb
            except FastbootError:
                pass
        if emit and not told and time.monotonic() - start > 20:
            emit(f"Still waiting for {want}. If the phone shows it, unplug the USB cable and plug it back in.")
            told = True
        time.sleep(poll)
    return None


def _slots(current: str) -> tuple[str, str]:
    if current not in ("a", "b"):
        raise FixBootError(f"The phone reported slot {current!r}: can't tell which slot is active.")
    return ("b" if current == "a" else "a"), current  # inactive first


def check_bootloader(fastboot: Tool, profile: Profile, emit: Emit, timeout: float, cancel=None) -> bool:
    fb = wait_fastboot(fastboot, profile, "bootloader", timeout, emit, cancel)
    if fb is None:
        emit("The bootloader's fastboot didn't show up. Look at the phone: if it shows the fastboot screen, "
             "plug the cable in again. If it started Android instead, the fix didn't take.")
        return False
    emit("Bootloader fastboot is back.")
    return True


# --- the two ways ------------------------------------------------------------------------------------------


def run_fastbootd(adb: Tool, fastboot: Tool, profile: Profile, fix: FixImages, emit: Emit,
                  wait: float = 180, cancel=None) -> bool:
    """From Android (or fastbootd already): adb reboot fastboot, write both slots, restart to the bootloader."""
    fb = wait_fastboot(fastboot, profile, "fastbootd", 2, None, cancel)
    if fb is None:
        emit("Restarting the phone to fastbootd...")
        if not adb.run("reboot", "fastboot", timeout=30).ok:
            raise FixBootError("adb couldn't restart the phone to fastbootd. Is it in Android with USB debugging "
                               "allowed?")
        fb = wait_fastboot(fastboot, profile, "fastbootd", wait, emit, cancel)
        if fb is None:
            raise FixBootError("fastbootd didn't show up. Nothing was written.")
    if fb.query("unlocked") == "no":
        raise FixBootError("The bootloader is locked: nothing was written. This fix is only for unlocked phones; if "
                           "it goes wrong on a locked one, nothing can bring the phone back.")
    inactive, active = _slots(fb.getvar("current-slot") or "")
    for name in IMAGES:
        size = fb.partition_size(f"{name}_{active}")
        if size and fix.files[name].stat().st_size > size:
            raise FixBootError(f"{fix.files[name].name} is bigger than {name}. Nothing was written.")
    flashlog.forget_all()
    for slot in (inactive, active):
        for name in IMAGES:
            emit(f"Writing {name}_{slot}...")
            try:
                fb.flash(f"{name}_{slot}", fix.files[name])
            except FastbootError as e:
                raise FixBootError(f"Writing {name}_{slot} failed: {e}") from e
    emit("Written to both slots. Restarting to the bootloader to check fastboot...")
    fb.reboot("bootloader")
    return check_bootloader(fastboot, profile, emit, wait, cancel)


class RootWriter:
    """Root over adb, for the two partitions only. Every command is built here from fixed names."""

    def __init__(self, adb: Tool, emit: Emit):
        from opx.remote import RemoteShell

        self.adb, self.emit = adb, emit
        self.access = RemoteShell(adb).detect_access().kind
        if self.access not in ("su", "root-shell"):
            raise FixBootError("No root over adb: allow root for 'Shell' in KernelSU / Magisk, then try again.")

    def sh(self, cmd: str, timeout: float = 120):
        wrapped = f"su -c '{cmd}'" if self.access == "su" else cmd
        return self.adb.run("shell", wrapped, timeout=timeout)

    def head_sha(self, path: str, length: int) -> str:
        r = self.sh(f"head -c {int(length)} {path} | sha256sum")
        m = re.match(r"^([0-9a-fA-F]{64})", r.stdout.strip())
        if not r.ok or not m:
            raise FixBootError(f"Can't read {path} back to check it.")
        return m.group(1).lower()


def _root_needs_unlocked(w: RootWriter) -> None:
    """Root isn't proof of an unlocked bootloader (GhostLock and other exploits give it to locked phones), and a
    locked phone can't be flashed back if its abl is wrong. The bootloader can't be asked here: its fastboot is what's
    broken. fastbootd can, so whoever is really unlocked but hides it still has that way."""
    from opx import lockstate
    from opx.remote import Access, RemoteShell

    shell = RemoteShell(w.adb, Access(w.access))
    if lockstate.judge(shell.getprops(), True, lockstate.kernel_says_unlocked(shell)) != lockstate.UNLOCKED:
        raise FixBootError("Nothing was written: it isn't certain that this phone's bootloader is unlocked. Root "
                           "alone doesn't prove it, as exploits give temporary root to locked phones too, and a locked "
                           "phone can't be repaired if this goes wrong. Use the fastbootd way: it asks the phone itself.")


def run_root(adb: Tool, fastboot: Tool, profile: Profile, fix: FixImages, save_dir: Path, emit: Emit,
             wait: float = 180, cancel=None) -> bool:
    """In Android with root: save the current images, push, write inactive then active slot, read back."""
    w = RootWriter(adb, emit)
    _root_needs_unlocked(w)
    flashlog.forget_all()
    slot = w.sh("getprop ro.boot.slot_suffix").stdout.strip()
    inactive, active = _slots(slot.lstrip("_"))
    dev = {(n, s): f"/dev/block/by-name/{n}_{s}" for n in IMAGES for s in ("a", "b")}

    # 1. sizes, and a copy of what's there now (both slots) on the PC
    save_dir.mkdir(parents=True, exist_ok=True)
    for (name, s), path in dev.items():
        r = w.sh(f"blockdev --getsize64 {path}")
        try:
            size = int(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError) as e:
            raise FixBootError(f"{path} isn't there: not a phone this fix is for. Nothing was written.") from e
        if fix.files[name].stat().st_size > size:
            raise FixBootError(f"{fix.files[name].name} is bigger than {name}. Nothing was written.")
        proc = adb.popen("exec-out", f"su -c 'dd if={path} bs=1048576 2>/dev/null'" if w.access == "su"
                         else f"dd if={path} bs=1048576 2>/dev/null")
        data, _ = proc.communicate(timeout=120)
        if proc.returncode != 0 or len(data) != size:
            raise FixBootError(f"Couldn't save {name}_{s} to the PC first. Nothing was written.")
        (save_dir / f"{name}_{s}.img").write_bytes(data)
    emit(f"Saved the phone's current abl / engineering_cdt (both slots) to {save_dir}")

    # 2. the new images on the phone, checked
    staged = {}
    for name in IMAGES:
        remote = f"{TMP}/opx-fix-{name}.img"
        if not adb.run("push", str(fix.files[name]), remote, timeout=120).ok:
            raise FixBootError(f"Couldn't copy {name} to the phone. Nothing was written.")
        r = w.sh(f"sha256sum {remote}")
        if not r.stdout.strip().lower().startswith(fix.sha(name)):
            raise FixBootError(f"{name} arrived damaged on the phone. Nothing was written.")
        staged[name] = remote

    # 3. write, inactive slot first, each one read back
    try:
        for s in (inactive, active):
            for name in IMAGES:
                if cancel and cancel():
                    raise FixBootError("Stopped." + (" The inactive slot was written; the active one wasn't."
                                                     if s == active else ""))
                path, length = dev[(name, s)], fix.files[name].stat().st_size
                emit(f"Writing {name}_{s}...")
                w.sh(f"blockdev --setrw {path}")
                r = w.sh(f"dd if={staged[name]} of={path} bs=4M conv=fsync && sync", timeout=300)
                if not r.ok:
                    raise FixBootError(f"Writing {name}_{s} failed: {(r.stderr or r.stdout).strip()[:200]}. "
                                       f"Your saved copies are in {save_dir}.")
                if w.head_sha(path, length) != fix.sha(name):
                    raise FixBootError(f"{name}_{s} doesn't read back as written. Don't restart the phone: write "
                                       f"your saved copy back. They're in {save_dir}.")
    finally:
        w.sh(f"rm -f {TMP}/opx-fix-abl.img {TMP}/opx-fix-engineering_cdt.img")
    emit("Written and checked on both slots. Restarting to the bootloader to check fastboot...")
    adb.run("reboot", "bootloader", timeout=30)
    return check_bootloader(fastboot, profile, emit, wait, cancel)
