"""Lock check: is anything on this phone not the maker's own? For someone who wants to lock the bootloader again.

It only reads. OPxFlasher doesn't lock, and this never says that locking is safe: the best answer is "nothing custom
found". A locked phone that finds one byte it doesn't trust doesn't start, so everything that can't be proved is
reported as not known.

What counts as proof, for each partition of the official full OTA of the build the phone runs:
- with root: its SHA-256, read on the phone, is the one the OTA records. (But root is itself a change, so a rooted
  phone is never ready; the result is the list of what still has to go back to stock.)
- without root, the state a phone is locked in: OPxFlasher's own record (flashlog.py) that it wrote exactly that image
  and nothing over it since.

`ro.boot.vbmeta.digest` covers the vbmeta structures, not the images they describe: on an unlocked phone a patched
init_boot leaves it unchanged. A match is therefore mentioned, never counted as proof.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from opx import flashlog, hardware, kmi
from opx import plan as pn
from opx.backup import _partition_tables
from opx.remote import MAPPER_DIR
from opx.rom import avb, verify
from opx.rom.ota import RomInfo

CUSTOM, UNKNOWN, OK, INFO = "custom", "unknown", "ok", "info"
NOT_READY, CANT_TELL, NOTHING_FOUND = "NOT READY", "CAN'T TELL", "NOTHING CUSTOM FOUND"

WARNING = (
    "This is not a promise. OPxFlasher doesn't lock the bootloader, and you lock at your own risk: locking erases "
    "the phone, and with anything on it that isn't the maker's own it may not start again. Keep OEM unlocking "
    "switched on in Developer options, so you can unlock it again if something goes wrong.")


class LockCheckError(RuntimeError):
    pass


class Cancelled(LockCheckError):
    pass


@dataclass
class Finding:
    status: str
    area: str
    text: str


@dataclass
class LockReport:
    rom: str
    findings: list[Finding] = field(default_factory=list)
    custom: list[str] = field(default_factory=list)  # partitions that aren't the ROM's
    unproved: list[str] = field(default_factory=list)  # partitions nothing is known about
    proved: list[str] = field(default_factory=list)

    def add(self, status: str, area: str, text: str) -> None:
        self.findings.append(Finding(status, area, text))

    @property
    def verdict(self) -> str:
        if any(f.status == CUSTOM for f in self.findings):
            return NOT_READY
        if any(f.status == UNKNOWN for f in self.findings) or not self.proved:
            return CANT_TELL
        return NOTHING_FOUND

    def sorted_findings(self) -> list[Finding]:
        order = [CUSTOM, UNKNOWN, OK, INFO]
        return sorted(self.findings, key=lambda f: order.index(f.status))

    @property
    def next_step(self) -> str:
        if self.verdict == NOT_READY and any(f.area == "Hardware" and f.status == CUSTOM for f in self.findings):
            return ("Don't lock it with this firmware. Put the firmware made for this hardware back on first, all of "
                    "it, and check again.")
        if self.verdict == NOTHING_FOUND:
            return "Start the phone once more and see that everything works before you decide."
        return ("Flash the official ROM of the build you want to stay on with Flash ROM > Full stock (every partition "
                "from the ROM, no root, stock recovery and boot logo), let the phone start, then check again without "
                "rooting it.")

    def lines(self) -> list[str]:
        mark = {CUSTOM: "CUSTOM ", UNKNOWN: "UNKNOWN", OK: "OK     ", INFO: "INFO   "}
        return ([f"Lock check: {self.verdict}", f"Compared with: {self.rom}", ""]
                + [f"{mark[f.status]} {f.area}: {f.text}" for f in self.sorted_findings()]
                + ["", self.next_step, "", WARNING])


Progress = Callable[[str, int, int], None]


def vbmeta_blob(data: bytes) -> bytes:
    """The vbmeta structure itself, without the padding of its partition or the image it's appended to."""
    import struct

    start, size = 0, len(data)
    if data[:4] != b"AVB0":
        if data[-avb.FOOTER_SIZE:][:4] != b"AVBf":
            raise avb.AvbError("no AVB metadata")
        _, _, _, _orig, start, size, _ = struct.unpack(avb.FOOTER_FMT, data[-avb.FOOTER_SIZE:])
    auth, aux = struct.unpack(">QQ", data[start + 12:start + 28])
    size = avb.HEADER_SIZE + auth + aux
    if start + size > len(data):
        raise avb.AvbError("vbmeta is cut short")
    return data[start:start + size]


def vbmeta_digest(rom: RomInfo, algorithm: str = "sha256") -> str:
    """What the bootloader reports as ro.boot.vbmeta.digest for this ROM: a hash over the top vbmeta and then each
    chained one, in the order they're named (libavb: avb_slot_verify_data_calculate_vbmeta_digest)."""
    h = hashlib.new(algorithm)
    top = rom.read_image("vbmeta")
    h.update(vbmeta_blob(top))
    for name, _location in avb.parse(top).chains:
        with tempfile.TemporaryDirectory(prefix="opx-lock-") as tmp:
            h.update(vbmeta_blob(verify._image_bytes(rom, name, Path(tmp))))
    return h.hexdigest()


def rom_kernel(rom: RomInfo) -> str:
    """The version of the kernel in the ROM's boot image, as `uname -r` gives it ("" if it can't be read)."""
    if rom.image("boot") is None:
        return ""
    try:
        with tempfile.TemporaryDirectory(prefix="opx-lock-") as tmp:
            data = verify._image_bytes(rom, "boot", Path(tmp))
        m = re.search(rb"Linux version ([^\s\x00]+)", kmi.decompress_kernel(kmi.boot_kernel(data)))
    except (kmi.KmiError, ValueError, OSError):
        return ""
    return m.group(1).decode("ascii", "replace") if m else ""


def _origin(rep: LockReport, rom: RomInfo, model: str, progress: Progress, cancel) -> None:
    """Is the ROM file itself the maker's? A repacked one carries its own hashes, so it would vouch for itself."""
    from opx import catalog

    try:
        known = {r.md5.lower() for r in catalog.for_phone(model) if r.md5 and r.size == rom.path.stat().st_size}
    except (catalog.CatalogError, OSError) as e:
        rep.add(UNKNOWN, "ROM file", f"Couldn't confirm that the file is the maker's own package: {e}")
        return
    if known:
        h, done, total = hashlib.md5(), 0, rom.path.stat().st_size
        with open(rom.path, "rb") as fh:
            while chunk := fh.read(8 << 20):
                if cancel():
                    raise Cancelled("Stopped.")
                h.update(chunk)
                done += len(chunk)
                progress("ROM file", done, total)
        if h.hexdigest() in known:
            rep.add(OK, "ROM file", "It's the maker's own package (its MD5 is in the OTA catalog).")
            return
    rep.add(UNKNOWN, "ROM file", "The OTA catalog doesn't know this file, so it may have been changed. Download the "
                                 "package again from ROMs > Official ROMs.")


def check(session, rom: RomInfo, hardware_code: str = "", recovery: str = "", record: dict | None = None,
          progress: Progress | None = None, cancel: Callable[[], bool] | None = None) -> LockReport:
    """`session`: the phone in Android. `rom`: the official full OTA of the build it runs. `hardware_code`: what the
    owner chose (hardware.py). `recovery`: the custom recovery OPxFlasher knows is on it. `record`: flashlog.get()."""
    props = session.props
    progress = progress or (lambda what, done, total: None)
    cancel = cancel or (lambda: False)
    if pn.is_recovery(props):
        raise LockCheckError("Start the phone in Android first, with USB debugging on: a recovery doesn't say which "
                             "build is installed.")
    if rom.payload is None or not rom.is_full:
        raise LockCheckError("Choose the official full OTA zip of the build the phone runs (ROMs > Official ROMs). "
                             "Only that has the maker's own hash of every partition.")
    official = flashlog.rom_hashes(rom)
    rep = LockReport(rom.path.name)
    _state(rep, props, session.access.usable)
    if not _same_build(rep, props, rom):
        return rep  # comparing with another build would call everything custom
    _hardware(rep, props, rom, hardware_code)
    if recovery:
        rep.add(CUSTOM, "Recovery", f"{recovery} is on this phone, as far as OPxFlasher knows. The ROM's own recovery "
                                    "has to be back.")
    if session.access.usable:
        rep.add(CUSTOM, "Root", "The phone is rooted, so its init_boot or boot is patched. Root has to go before "
                                "locking.")
        _read_partitions(rep, session.shell, props, rom, official, progress, cancel)
    else:
        rep.add(INFO, "Root", "OPxFlasher has no root on this phone. If it is rooted and you refused the request, "
                              "this check can't see it.")
        _from_record(rep, rom, official, record)
        progress("kernel", 0, 1)
        _kernel(rep, session, rom)
        if cancel():
            raise Cancelled("Stopped.")
        _digest(rep, props, rom)
        progress("kernel", 1, 1)
        if rep.verdict == NOTHING_FOUND:  # only then does it matter, and it takes a while
            _origin(rep, rom, props.get("ro.product.model", ""), progress, cancel)
    rep.add(INFO, "Slots", "Only the slot the phone runs from was looked at. The other one may hold an older build: "
                           "don't switch slots after locking.")
    return rep


def _state(rep: LockReport, props: dict[str, str], rooted: bool) -> None:
    says_locked = props.get("ro.boot.flash.locked") == "1" or props.get("ro.boot.vbmeta.device_state") == "locked"
    if says_locked and rooted:
        rep.add(INFO, "Bootloader", "Unlocked. Android says it's locked, but the phone is rooted: a root module hides it "
                                    "from apps.")
    elif says_locked:
        rep.add(INFO, "Bootloader", "Android says it's locked. Only the bootloader itself knows for sure: a root module "
                                    "can hide that it's unlocked.")
    else:
        rep.add(INFO, "Bootloader", "Unlocked.")


def _same_build(rep: LockReport, props: dict[str, str], rom: RomInfo) -> bool:
    phone, wanted = props.get("ro.build.display.id", ""), rom.metadata.get("post-display-id", "")
    pv, rv = pn.os_version(phone), pn.os_version(wanted)
    if pv is None or rv is None:
        stamp = rom.metadata.get("post-timestamp", "")
        same = bool(stamp) and stamp == props.get("ro.build.date.utc", "")
    else:
        same = pv == rv
    model = props.get("ro.product.name", "").upper()
    if rom.product and model and rom.product.upper() != model:
        same = False
    if same:
        rep.add(OK, "Build", f"The ROM is the build the phone runs ({phone or wanted}).")
        return True
    rep.add(UNKNOWN, "Build", f"The phone runs {phone or 'an unknown build'} ({model or '?'}), the ROM is "
                              f"{wanted or rom.path.name} ({rom.product or '?'}). Choose the official ROM of exactly "
                              "the installed build: nothing was compared.")
    return False


def _hardware(rep: LockReport, props: dict[str, str], rom: RomInfo, code: str) -> None:
    """A phone that runs another variant's firmware must not be locked."""
    wanted = [p for p in re.split(r"[,\s]+", rom.metadata.get("oplus_project_numbers", "")) if p]
    board = props.get("ro.boot.prjname", "").strip()
    chinese_rom = hardware.model_hint(rom.product) == "cn"
    if wanted and board:
        if board not in wanted:
            rep.add(CUSTOM, "Hardware", f"This firmware is made for hardware project {', '.join(wanted)}, the phone is "
                                        f"{board}: it's cross-flashed. Locked, it may not start.")
            return
    if code and (code == "cn") != chinese_rom:
        rep.add(CUSTOM, "Hardware", f"You set this phone's hardware to {hardware.label(code)}, but it runs "
                                    f"{rom.product or 'another'} firmware: it's cross-flashed. Locked, it may not start.")
        return
    if wanted and board:
        rep.add(OK, "Hardware", f"The firmware is made for this hardware (project {board}).")
    elif code:
        rep.add(OK, "Hardware", f"The firmware fits the hardware you chose ({hardware.label(code)}).")
    else:
        rep.add(UNKNOWN, "Hardware", "Neither the ROM nor the phone says which hardware this is. Choose it on the "
                                     "Phone page (the model on the box), then check again.")


def _read_partitions(rep: LockReport, shell, props, rom: RomInfo, official: dict[str, str], progress: Progress,
                     cancel) -> None:
    by_name, physical, mapper, snapshot, _left = _partition_tables(shell)
    slot = props.get("ro.boot.slot_suffix", "")
    if snapshot:
        rep.add(UNKNOWN, "Update", "A system update is still being finished in the background. Restart the phone, wait "
                                   "a few minutes and check again.")
        return
    images = {i.name: i for i in rom.images}
    total, done = sum(i.size for i in images.values()), 0
    for name, img in images.items():
        if cancel():
            raise Cancelled("Stopped.")
        progress(name, done, total)
        path = next((f"{base}/{n}" for base, names in ((by_name, physical), (MAPPER_DIR, mapper)) if base
                     for n in (name + slot, name) if n in names), None)
        got = _hash(shell, path, img.size) if path and name in official else None
        if got is None:
            rep.unproved.append(name)
        elif got == official[name]:
            rep.proved.append(name)
        else:
            rep.custom.append(name)
        done += img.size
    progress("", total, total)
    if rep.custom:
        rep.add(CUSTOM, "Partitions", f"Different from the ROM: {', '.join(rep.custom)}.")
    if rep.unproved:
        rep.add(UNKNOWN, "Partitions", f"Couldn't read {', '.join(rep.unproved)}.")
    if rep.proved:
        rep.add(OK, "Partitions", f"{len(rep.proved)} are exactly the ROM's (SHA-256).")


def _hash(shell, path: str, size: int) -> str | None:
    """SHA-256 of the first `size` bytes of a partition (it can be bigger than its image)."""
    have = shell.size_of(path)
    if have is None or have < size:
        return None
    if have == size:
        got = shell.sha256_of(path)
        if got:
            return got
    proc = shell.dd_stream(path)
    h, left = hashlib.sha256(), size
    try:
        while left:
            chunk = proc.stdout.read(min(left, 1 << 20))
            if not chunk:
                return None
            h.update(chunk)
            left -= len(chunk)
    finally:
        proc.kill()
        proc.wait(timeout=10)
    return h.hexdigest()


def _from_record(rep: LockReport, rom: RomInfo, official: dict[str, str], rec: dict | None) -> None:
    names = sorted(official)
    if rec and rec.get("unfinished"):
        rep.unproved = names
        rep.add(UNKNOWN, "Partitions", "The last flash wasn't finished. Resume it, or flash the ROM again.")
        return
    if not rec or not rec.get("images"):
        rep.unproved = names
        rep.add(UNKNOWN, "Partitions", "Without root a phone doesn't let anyone read them, and OPxFlasher has no "
                                       "record of a complete ROM flash on this phone.")
        return
    # the ROM is the build the phone runs (checked before); was it also the one OPxFlasher flashed?
    if not rec.get("stamp") or rec["stamp"] != rom.metadata.get("post-timestamp", ""):
        rep.unproved = names
        rep.add(UNKNOWN, "Partitions", f"OPxFlasher flashed {rec.get('version') or rec.get('rom')} last, but the phone "
                                       "runs another build now: it was updated some other way since.")
        return
    later = set(rec.get("changed", []))
    for name in names:
        wrote = rec["images"].get(name)
        if name in later or (wrote and wrote != official[name]):
            rep.custom.append(name)
        elif wrote:
            rep.proved.append(name)
        else:
            rep.unproved.append(name)
    rep.custom += sorted(later - set(names))
    if rep.custom:
        rep.add(CUSTOM, "Partitions", "OPxFlasher wrote something other than this ROM's image to "
                                      f"{', '.join(rep.custom)}.")
    if rep.unproved:
        rep.add(UNKNOWN, "Partitions", f"Left as they were when OPxFlasher flashed the ROM: {', '.join(rep.unproved)}. "
                                       "What's in them isn't known."
                + (" On China hardware with Android 17 that's on purpose: with this ROM's own abl / engineering_cdt "
                   "fastboot doesn't work." if {"abl", "engineering_cdt"} & set(rep.unproved) else ""))
    if rep.proved:
        rep.add(OK, "Partitions", f"OPxFlasher wrote {len(rep.proved)} of this ROM's images, and nothing over them "
                                  "since. What other tools did, it can't know.")


def _kernel(rep: LockReport, session, rom: RomInfo) -> None:
    res = session.shell.shell("uname -r")
    phone = res.stdout.strip() if res.ok else ""
    official = rom_kernel(rom)
    if not phone or not official:
        return  # one hint less; the partitions decide
    if phone == official:
        rep.add(OK, "Kernel", f"The running kernel has the ROM's version ({phone}).")
    else:
        rep.add(CUSTOM, "Kernel", f"A custom kernel is running: {phone}. The ROM's is {official}.")


def _digest(rep: LockReport, props, rom: RomInfo) -> None:
    phone = props.get("ro.boot.vbmeta.digest", "").strip().lower()
    if not phone:
        rep.add(INFO, "Signatures", "The bootloader doesn't report its vbmeta digest.")
        return
    algorithm = props.get("ro.boot.vbmeta.hash_alg", "sha256") or "sha256"
    try:
        same = vbmeta_digest(rom, algorithm) == phone
    except (avb.AvbError, ValueError, OSError):
        rep.add(INFO, "Signatures", "The ROM's vbmeta digest couldn't be worked out.")
        return
    if same:
        rep.add(INFO, "Signatures", "The signature data the phone started with is this ROM's. (That doesn't cover "
                                    "patched images: it's no proof.)")
    else:
        rep.add(UNKNOWN, "Signatures", "The signature data the phone started with isn't this ROM's. A modified vbmeta "
                                       "does that.")
