"""Phase 3: actually flashing a ROM, behind every safety gate we have.

Gates, all before a single byte is written:
  1. The Phase 2 report must have no blocking checks. The only block that can
     be overridden is the *unvalidated* Qualcomm ARB reader, and only on
     purpose (``overrides={"qcom-arb-unvalidated"}``). A lower ARB, a lower AVB
     index, a wrong device or an incremental OTA can never be overridden.
  2. A verified Critical or Full backup of this phone, unless the user typed NO BACKUP (then a
     backup is only recommended; one that IS chosen must still be this phone's).
  3. The phone's current firmware must not be known to break the reboot we
     need (e.g. ColorOS 17 CN: no fastbootd, no bootloader).
  4. Never-flash partitions are refused again at write time (opx.fastboot).

While flashing: images are extracted and hash-checked first, every step is
journalled, the run stops at the first error, and an interrupted flash can
be resumed from the journal.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from opx import __version__, flashlog, modemhold
from opx.backup import manifest_file
from opx.fastboot import (
    Fastboot,
    FastbootError,
    LostPhone,
    NoAnswer,
    is_transport_error,
    poll_interval,
    wait_for_fastboot,
)
from opx.hardware import china_model
from opx.plan import BLOCK, DeviceState, Report
from opx.profile import Profile
from opx.rom.ota import RomInfo, materialize, open_rom
from opx.tools import Tool

OVERRIDE_QCOM_UNVALIDATED = "qcom-arb-unvalidated"
OVERRIDE_VARIANT = "variant-change"  # same phone model, other region: user confirms
OVERRIDE_UNKNOWN_FIRMWARE = "restore-phone-not-booted"  # full ROM restore with the phone not in Android
OVERRIDE_UNKNOWN_BUILD = "installed-build-unknown"  # build unknown (phone or ROM): the user confirms "same or newer"
OVERRIDE_UNKNOWN_ROM = "rom-identity-unknown"  # loose images: the user confirms they're for this phone
# confirmed together in the anti-rollback warning
RISK_OVERRIDES = (OVERRIDE_QCOM_UNVALIDATED, OVERRIDE_UNKNOWN_BUILD, OVERRIDE_UNKNOWN_ROM)
# everything the flash window asks the user to confirm (the ARB ones together, the others with their own
# tick box): a STOP from these must open the window, not grey out the Flash button
CONFIRMABLE = (*RISK_OVERRIDES, OVERRIDE_VARIANT, OVERRIDE_UNKNOWN_FIRMWARE)
AVB_ORDER_LAST = ("vbmeta_system", "vbmeta_vendor", "vbmeta")

Event = dict
EventFn = Callable[[Event], None]


class FlashError(RuntimeError):
    pass


class Cancelled(FlashError):
    pass


# --- options and gates --------------------------------------------------------


@dataclass
class FlashOptions:
    include_optional: list[str] = field(default_factory=list)
    wipe_data: bool = False
    reboot_after: bool = True
    allow_fastbootd: bool = False
    overrides: list[str] = field(default_factory=list)
    restore_from_backup: list[str] = field(default_factory=list)  # region files written from YOUR backup
    keep_splash: bool = False  # don't write splash: the phone's own boot logo stays
    keep_modem: bool = False  # don't write modem: this ROM's has something China hardware shouldn't take (modemhold)
    keep_recovery: bool = False  # don't write recovery: a custom recovery (AERA, OrangeFox) stays
    no_backup: bool = False  # the user typed NO BACKUP: a backup is recommended, not required
    network_backup: str = ""  # where restore_from_backup comes from, if not the main backup (Network essentials)
    hardware: str = ""  # "cn" / "global": asked for ROMs where China hardware needs its own way (OnePlus 13, 17)
    # everything from fastbootd, into the other slot after switching to it (LibreFastbootFirmwareFlasher's
    # Android 17 route): opt-in, the normal routes stay the default
    slot_switch: bool = False


def override_key(check) -> str | None:
    if check.status == BLOCK and check.name.startswith("Qualcomm ARB") and (
            "not yet validated" in check.detail or "can't be read without root" in check.detail):
        return OVERRIDE_QCOM_UNVALIDATED
    if check.status == BLOCK and check.name == "Variant":
        return OVERRIDE_VARIANT
    if check.status == BLOCK and check.name == "Current firmware":
        return OVERRIDE_UNKNOWN_FIRMWARE
    if check.status == BLOCK and check.name in ("Installed build", "ROM age"):
        return OVERRIDE_UNKNOWN_BUILD
    if check.status == BLOCK and check.name == "ROM identity":
        return OVERRIDE_UNKNOWN_ROM
    return None


def hard_blocks(report: Report, overrides: list[str]) -> list:
    return [c for c in report.checks if c.status == BLOCK and (override_key(c) is None or override_key(c) not in overrides)]


FASTBOOT_CLIENT_FETCH = (
    "This PC's fastboot asked the bootloader for 'fetch' (to read super) before writing, and the bootloader "
    "doesn't have that command, so nothing was written. It's the fastboot program on the PC, not the phone: "
    "use Google's platform-tools 35.0.2 (Tools > Replace platform-tools..., or put that platform-tools folder "
    "next to OPxFlasher), then put the phone in the bootloader and press Resume.")


def is_client_fetch_error(exc: BaseException) -> bool:
    """fastboot (the PC side) tried `fetch:` and the bootloader answered unknown command."""
    text = str(exc).lower()
    return "fetch:" in text and ("unknown command" in text or "unrecognized command" in text)


def _short(exc: BaseException) -> str:
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    return lines[0][:300] if lines else ""


def overridable_blocks(report: Report, key: str | None = None) -> list:
    return [c for c in report.checks if override_key(c) is not None and (key is None or override_key(c) == key)]


# shown before the user confirms anti-rollback themselves (GUI dialog, CLI prompt)
ARB_WARNINGS = (
    "Qualcomm phones carry anti-rollback fuses. Firmware (xbl, xbl_config, abl ...) with a LOWER anti-rollback "
    "version than the phone's is refused by the chip itself: the phone no longer starts.",
    "OnePlus 13 / 13T / 15 from ColorOS 16.0.3.501 also burn a fuse when an older build is installed. That damage "
    "is permanent.",
    "A phone bricked this way can't be fixed with fastboot, recovery or OPxFlasher. Sometimes only an authorised "
    "OnePlus / OPPO service centre (official EDL tools, often a board replacement) can repair it, and sometimes "
    "nothing can.",
    "Only flash the same build as the phone, or a newer one, of your phone's own model line. Never go back to an "
    "older build to \"fix\" something.",
    "Make sure the ROM is complete and works on your phone (check it in Verify ROM; read reports from other users).",
)
NO_BACKUP_ROM_WARNING = ("No backup: you chose to flash without one. If the phone doesn't start afterwards, there's "
                         "no backup of this phone to restore it from; the ROM itself can be flashed again.")
NO_BACKUP_WARNING = ("No backup: you chose to flash without one. Only this image is written; if the phone doesn't "
                     "start afterwards, there's no backup of this phone to restore it from.")


def backup_problems(folder: Path | None, device, skip: bool, warnings: list[str]) -> list[str]:
    """check_backup for single-image and root flashes. With `skip` (typed NO BACKUP) a missing or
    unusable backup doesn't block; a backup that IS chosen is still checked, so the wrong phone's
    backup is never silently accepted."""
    if skip and not folder:
        warnings.append(NO_BACKUP_WARNING)
        return []
    return check_backup(folder, device.facts, device.profile)


def check_backup(folder: Path | None, facts: dict[str, str], profile: Profile | None = None) -> list[str]:
    """A verified Critical or Full backup of this phone is required before flashing.

    The serial number says which phone it is. The model changes when the phone is converted to another
    region (PJZ110 -> CPH2653), so a backup from before the conversion still counts when the serials
    match and both models are variants of the phone's profile."""
    if folder is None:
        return ["Choose a backup of this phone (Critical or Full) before flashing."]
    manifest_path = Path(folder) / "manifest.json"
    if not manifest_path.exists():
        return [f"{folder} is not an OPxFlasher backup (no manifest.json)."]
    manifest = json.loads(manifest_path.read_text("utf-8"))
    problems = []
    if not manifest.get("finished"):
        problems.append("The backup did not finish.")
    if manifest.get("mode") not in ("critical", "full"):
        problems.append("Use a Critical or Full backup; Network-only isn't enough to recover from a bad flash.")
    dev = manifest.get("device", {})
    same_serial = bool(dev.get("serial") and facts.get("serial") and dev["serial"] == facts["serial"])
    if dev.get("serial") and facts.get("serial") and not same_serial:
        problems.append(f"The backup is from a different phone (serial {dev['serial']}, this phone {facts['serial']}).")
    if dev.get("model") and facts.get("model") and dev["model"] != facts["model"]:
        converted = (same_serial and profile is not None
                     and profile.is_variant(dev["model"]) and profile.is_variant(facts["model"]))
        if not converted:
            problems.append(f"The backup is from a different phone (model {dev['model']}, this phone {facts['model']}).")
    parts = manifest.get("partitions", [])
    failed = [p["name"] for p in parts if p.get("status") == "failed"]
    if failed:
        problems.append("Some backup images failed: " + ", ".join(failed))
    if not any(p["name"].startswith("oplusstanvbk") for p in parts):
        problems.append("The backup has no oplusstanvbk (network/region file).")
    return problems


def backup_images(folder: Path | str | None, name: str) -> dict[str, tuple[Path, str, str]]:
    """Backed-up images of one partition: {full_name: (file, sha256, source)}."""
    if not folder:
        return {}
    manifest_path = Path(folder) / "manifest.json"
    if not manifest_path.exists():
        return {}
    manifest = json.loads(manifest_path.read_text("utf-8"))
    out = {}
    for part in manifest.get("partitions", []):
        if part.get("status") == "failed":
            continue
        if part["name"] in (name, f"{name}_a", f"{name}_b"):
            out[part["name"]] = (manifest_file(folder, part["file"]), part["sha256"], part.get("source", "by-name"))
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def keepable(report: Report | None, names) -> list[str]:
    """Of `names`, the region files this ROM leaves optional (so the phone's own copy can be kept
    or restored from a backup). Ones the ROM's vbmeta checks at boot always come from the ROM."""
    optional = {i.partition for i in report.items if i.action == "conditional"} if report else set()
    return [n for n in names if n in optional]


def region_change(report: Report | None) -> bool:
    return bool(report) and any(c.name == "Variant" and c.status == BLOCK for c in report.checks)


# --- steps ----------------------------------------------------------------------


@dataclass
class Step:
    kind: str  # to-bootloader, preflight, wipe, flash, flash-super, to-fastbootd, snapshot, flash-logical, back-to-bootloader, reboot(-from-fastbootd)
    partition: str = ""
    status: str = "pending"  # pending, done, failed
    detail: str = ""
    source: str = "rom"  # "rom", "backup", or "patched"/"stock" for a single checked image file
    image: str = ""  # explicit image file (root assistant)
    sha256: str = ""  # expected hash of `image`, checked again right before writing
    slot: str = ""  # flash-image: "current", "other" or "both"
    flags: list[str] = field(default_factory=list)  # flash-image: e.g. --disable-verity for vbmeta

    @property
    def label(self) -> str:
        if self.kind == "flash-current":
            return f"Flash {self.source} {self.partition} to the current slot"
        if self.kind in ("flash-image", "flash-image-fw"):
            where = {"current": "the current slot", "other": "the other slot", "both": "both slots"}[self.slot]
            extra = " with verity disabled" if self.flags else ""
            where += ", in fastbootd" if self.kind == "flash-image-fw" else ""
            return f"Flash {Path(self.image).name} to {self.partition} ({where}){extra}"
        if self.source == "backup":
            where = {"flash": "both slots", "flash-any": "both slots", "flash-bl": "both slots",
                     "flash-fw": "both slots, in fastbootd", "flash-sw": "both slots, in fastbootd"}.get(
                self.kind, "logical, in fastbootd")
            return f"Restore {self.partition} from your backup ({where})"
        return {
            "to-bootloader": "Reboot to bootloader",
            "preflight": "Check bootloader (unlocked, slot)",
            "flash": f"Flash {self.partition} (both slots)",
            "flash-fw": f"Flash {self.partition} (both slots, in fastbootd)",
            "flash-any": f"Flash {self.partition} (both slots)",
            "flash-bl": f"Flash {self.partition} (both slots)",
            "free-super": "Make room in super (remove the other slot's copies)",
            "switch-slot": "Switch the active slot to the other slot (in fastbootd)",
            "flash-sw": (f"Flash {self.partition} (new active slot, in fastbootd)" if self.partition in SLOT_SWITCH_TARGET_ONLY
                         else f"Flash {self.partition} (both slots, in fastbootd)"),
            "to-fastbootd": "Reboot to fastbootd",
            "snapshot": "Cancel any pending OTA snapshot",
            "flash-logical": f"Flash {self.partition} (logical, in fastbootd)",
            "flash-super": "Flash super.img",
            "back-to-bootloader": "Reboot back to bootloader",
            "wipe": "Wipe data (factory reset)",
            "reboot": "Reboot to Android",
            "reboot-from-fastbootd": "Reboot to Android",
        }[self.kind]

    @property
    def mode(self) -> str | None:
        """The mode the phone must be in before this step runs (flash-any: either)."""
        if self.kind == "flash-any":
            return None
        if self.kind in ("preflight", "flash", "flash-bl", "flash-super", "flash-current", "flash-image", "to-fastbootd",
                         "wipe", "reboot"):
            return "bootloader"
        if self.kind in ("snapshot", "flash-fw", "flash-image-fw", "free-super", "flash-logical", "back-to-bootloader",
                         "reboot-from-fastbootd", "switch-slot", "flash-sw"):
            return "fastbootd"
        return None


@dataclass
class FlashPlan:
    rom_path: str
    device: dict[str, str]
    options: FlashOptions
    steps: list[Step]
    problems: list[str]
    blocked_actions: list[str]
    backup: str | None
    warnings: list[str] = field(default_factory=list)  # shown, don't block

    @property
    def ok(self) -> bool:
        return not self.problems


def prepare(
    rom: RomInfo,
    report: Report,
    device: DeviceState,
    options: FlashOptions,
    backup_folder: Path | None,
) -> FlashPlan:
    problems: list[str] = []
    warnings: list[str] = []
    for c in hard_blocks(report, options.overrides):
        problems.append(f"{c.name}: {c.detail}")
    if not options.no_backup:
        problems += check_backup(backup_folder, device.facts, device.profile)
    elif backup_folder is None:
        warnings.append(NO_BACKUP_ROM_WARNING)
    else:
        # no backup required, but a folder that IS chosen (e.g. Network essentials, for the phone's own
        # network files) must still be this phone's and complete
        problems += [p for p in check_backup(backup_folder, device.facts, device.profile)
                     if not p.startswith("Use a Critical or Full backup")]
        warnings.append("Not a full backup: only your network files can come from it." if _mode(backup_folder)
                        not in ("critical", "full") else "")
        warnings = [w for w in warnings if w]

    blocked = device.profile.blocked_actions(device.props)
    if "bootloader" in blocked:
        problems.append("This phone's current firmware is known to break the bootloader's fastboot mode. Flashing is disabled.")

    items = report.items
    optional = {i.partition for i in items if i.action == "conditional"}
    unknown_optional = sorted(set(options.include_optional) - optional)
    if unknown_optional:
        problems.append("Not optional partitions in this ROM: " + ", ".join(unknown_optional))

    chosen = set(options.include_optional)
    physical = [i.partition for i in items if not i.logical and (i.action == "flash" or (i.action == "conditional" and i.partition in chosen))]
    logical = [i.partition for i in items if i.logical and (i.action == "super" or (i.action == "conditional" and i.partition in chosen))]
    has_super_image = "super" in physical
    if has_super_image:
        physical.remove("super")
    profile = device.profile
    android = _major(getattr(rom, "android", ""))
    if options.hardware not in ("", "cn", "global"):
        problems.append(f"Unknown hardware choice {options.hardware!r}.")
    cn = options.hardware == "cn"
    if needs_hardware_choice(profile, android) and not options.hardware:
        problems.append(HARDWARE_QUESTION.format(android=android or "17+", phone=profile.name,
                                                 china=china_model(profile)))
    china = next((m for m in (_backup_model(backup_folder), _backup_model(options.network_backup),
                              device.facts.get("model", "")) if profile.region_of(m) == "China"), "")
    if options.hardware == "global" and profile.cn_hardware_keep and china:
        problems.append(f"This phone or its backup is a {china}: China hardware, also after a conversion. "
                        "Choose China hardware.")
    if cn:
        if not profile.cn_hardware_keep or not profile.firmware_in_fastbootd:
            problems.append(f"China-hardware mode isn't defined for {profile.name}.")
            cn = False
        else:
            physical = [n for n in physical if n not in profile.cn_hardware_keep]
            warnings.append(CN_HARDWARE_NOTE.format(kept=", ".join(profile.cn_hardware_keep)))
            if profile.cn_hardware_note:
                warnings.append(profile.cn_hardware_note)
    holds_modem = modemhold.concerns_rom(profile, rom)
    if holds_modem:
        warnings.append(modemhold.kernel_note(profile))
    if holds_modem and cn:
        keep = options.keep_modem or not any(i.partition == "modem" for i in items)  # also a zip made without it
        hold = modemhold.choice(profile, device.facts.get("build", ""), device.facts.get("serial", ""), rom.product)
        if keep and not hold.possible:
            problems.append("The phone's modem can't stay: " + hold.text)
        elif keep:
            warnings.append("Your phone's own modem stays; this ROM's isn't written.")
            if hold.status == modemhold.UNKNOWN:
                warnings.append(hold.text)
        else:
            warnings.append("This ROM's modem is written. " + hold.text)
        if options.keep_modem:
            physical = [n for n in physical if n != "modem"]
    elif options.keep_modem:
        problems.append("Keeping the phone's modem is only for China hardware and a ROM whose modem it shouldn't take.")
    if options.slot_switch:
        problems += slot_switch_problems(items, chosen, set(options.restore_from_backup), cn, has_super_image,
                                         logical, blocked)
    kept_recovery = options.keep_recovery and "recovery" in physical
    if kept_recovery:
        physical = [n for n in physical if n != "recovery"]

    if options.keep_splash and "splash" in physical:
        physical = [n for n in physical if n != "splash"]
        warnings.append("Your boot logo stays: the ROM's splash isn't written."
                        + (" The other slot becomes the active one: yours shows only if it's there too."
                           if options.slot_switch else ""))

    if region_change(report) and not options.wipe_data:
        problems.append(
            "This ROM is for a different region/variant. Converting needs a data wipe (factory reset); "
            "the phone would not boot with the old data."
        )
    from_rom = {i.partition for i in items if device.profile.is_conditional(i.partition) and i.action != "conditional"}
    for name in dict.fromkeys(options.restore_from_backup):
        if name in from_rom:
            problems.append(f"{name} can't come from your backup with this ROM: its vbmeta checks {name} at boot, "
                            "so an old copy would fail verification. It's written from the ROM.")
    net_folder = Path(options.network_backup) if options.network_backup else backup_folder
    if options.network_backup and options.restore_from_backup:
        # your own network files from their own backup (Network essentials is enough): still this phone's
        problems += [f"Network files backup: {p}" for p in check_backup(net_folder, device.facts, device.profile)
                     if not p.startswith("Use a Critical or Full backup")]
    restore_physical, restore_logical = _restore_targets(
        options, device.profile, net_folder, chosen | from_rom, problems,
        skip=from_rom)
    if region_change(report) and not (restore_physical or restore_logical) and keepable(
            report, device.profile.conditional):
        warnings.append("Region change without your own network files: mobile network may not work afterwards. "
                        "You can restore them later from a backup (Signal / region).")

    def assemble(rom_physical):
        return _assemble(
            rom_physical=rom_physical,
            rom_logical=[] if has_super_image else logical,
            super_image=has_super_image,
            restore_physical=restore_physical,
            restore_logical=restore_logical,
            options=options,
            blocked=blocked,
            problems=problems,
            fw_in_fastbootd=device.profile.firmware_in_fastbootd,
            bootloader_images=device.profile.bootloader_images,
            cn_hardware=cn,
        )

    steps = assemble(physical)
    # China-hardware mode runs fastbootd from the phone's own recovery while its old boot images are still in
    # place, and writes the boot images only afterwards: a kept custom recovery (AERA) works there (real phone,
    # 27 Nov 2026), so it's honoured
    if kept_recovery and not cn and any(s.mode == "fastbootd" for s in steps):
        # fastbootd starts from the recovery partition. A custom recovery made for another build may not start
        # with the new boot / vendor_boot (AERA for 16 under a 17 ROM: fastbootd never came up, the flash stopped
        # half way). So the ROM's own recovery is written first, as Super Flasher does.
        problems_before = len(problems)
        steps = assemble([*physical, "recovery"])
        del problems[problems_before:]  # same checks again; don't list them twice
        warnings.append(KEEP_RECOVERY_NEEDS_STOCK)

    return FlashPlan(
        rom_path=str(rom.path),
        device=dict(device.facts),
        options=options,
        steps=steps,
        problems=problems,
        blocked_actions=sorted(blocked),
        backup=str(backup_folder) if backup_folder else None,
        warnings=warnings,
    )


def _mode(folder: Path) -> str:
    try:
        return json.loads((Path(folder) / "manifest.json").read_text("utf-8")).get("mode", "")
    except (OSError, ValueError):
        return ""


def _restore_targets(options, profile, backup_folder, chosen, problems, skip=frozenset()) -> tuple[list[str], list[str]]:
    restore_physical, restore_logical = [], []
    for name in dict.fromkeys(options.restore_from_backup):
        if name in skip:
            continue  # already reported
        if not profile.is_conditional(name):
            problems.append(
                f"{name} can't be restored by OPxFlasher; only region files ({', '.join(profile.conditional)}) can."
            )
            continue
        if name in chosen:
            problems.append(f"{name} is set to come from both the ROM and your backup. Choose one.")
            continue
        images = backup_images(backup_folder, name)
        if not images:
            problems.append(f"Your backup has no {name} image to restore.")
            continue
        if any(src == "mapper" for _, _, src in images.values()):
            restore_logical.append(name)
        else:
            restore_physical.append(name)
    return restore_physical, restore_logical


def _assemble(rom_physical, rom_logical, super_image, restore_physical, restore_logical, options, blocked, problems,
              fw_in_fastbootd: bool = False, bootloader_images=(), cn_hardware: bool = False) -> list[Step]:
    # a phone whose bootloader refuses some firmware (OnePlus 13: xbl ...) and whose fastbootd refuses
    # other firmware (modem): each image goes in from the bootloader if it takes it, else from fastbootd
    def kind_for(name: str) -> str:
        if not fw_in_fastbootd:
            return "flash"
        if bootloader_images:  # known split (Super Flasher's): bootloader list first, the rest from fastbootd
            return "flash-any" if name in bootloader_images else "flash-fw"
        return "flash-any"
    physical = ([Step(kind_for(n), n) for n in rom_physical]
                + [Step(kind_for(n), n, source="backup") for n in restore_physical])
    physical.sort(key=lambda st: (AVB_ORDER_LAST.index(st.partition) + 1) if st.partition in AVB_ORDER_LAST else 0)
    steps = [Step("to-bootloader"), Step("preflight")]
    if options.slot_switch:
        # everything from fastbootd: fastbootd can't write the modem of the slot it runs from, so the other
        # slot is made active first; firmware goes to both slots (the modem to the new one), the system into
        # the new slot (super rebuilt from the firmware's layout if that slot has none)
        for st in physical:
            st.kind = "flash-sw"
        logical = ([Step("flash-logical", n) for n in rom_logical]
                   + [Step("flash-logical", n, source="backup") for n in restore_logical])
        steps += [Step("wipe")] if options.wipe_data else []
        steps += [Step("to-fastbootd"), Step("snapshot"), Step("switch-slot"), *physical,
                  Step("free-super", flags=[st.partition for st in logical]), *logical,
                  Step("reboot-from-fastbootd" if options.reboot_after else "back-to-bootloader")]
        return steps
    # The wipe runs first, while the bootloader is still the phone's own. A region conversion writes a
    # new abl, and a ColorOS / OxygenOS 17 abl is reported to leave bootloader fastboot within a second
    # on Chinese OnePlus 13 hardware, so a wipe planned after it might never run. Every later step
    # (fastbootd, reboot) doesn't need the bootloader's fastboot mode.
    if options.wipe_data:
        steps.append(Step("wipe"))
    if fw_in_fastbootd and physical:
        # the bootloader writes what it accepts; what it refuses is written from fastbootd right after
        # the reboot there (a whole super.img goes in from the bootloader first)
        if super_image:
            steps.append(Step("flash-super", "super", detail="super.img replaces every logical partition, including my_region"))
        logical = [Step("flash-logical", n) for n in rom_logical] + [Step("flash-logical", n, source="backup") for n in restore_logical]
        # no separate consent: this phone can't be flashed any other way (firmware known to break
        # fastbootd is still refused)
        if "fastbootd" in blocked:
            problems.append("This phone writes some firmware from fastbootd, which is known to be broken on this firmware.")
        in_bootloader = [st for st in physical if st.kind == "flash-any"]
        in_fastbootd = [st for st in physical if st.kind == "flash-fw"]
        # before the system partitions: the other slot's copies and leftover OTA "-cow" partitions out of
        # super, so the new images have room (as Super Flasher does)
        free = [Step("free-super", flags=[st.partition for st in logical])] if logical else []
        if cn_hardware:
            # China hardware with a ROM whose fastbootd / abl break fastboot on it: fastbootd first, from the
            # phone's own (old) recovery while its old boot images are still in place - the setup that works -
            # then back to the bootloader (old abl) for the boot images. Nothing here needs the new fastbootd.
            late = [Step("flash-bl", st.partition, source=st.source) for st in in_bootloader]
            # system first, then firmware: a stop in the long system writes leaves 16 firmware in place
            steps += [Step("to-fastbootd"), Step("snapshot"), *free, *logical, *in_fastbootd,
                      Step("back-to-bootloader"), *late]
            if options.reboot_after:
                steps.append(Step("reboot"))
            return steps
        steps += [*in_bootloader, Step("to-fastbootd"), Step("snapshot"), *in_fastbootd, *free, *logical]
        steps.append(Step("reboot-from-fastbootd" if options.reboot_after else "back-to-bootloader"))
        return steps
    steps += physical
    if super_image:
        steps.append(Step("flash-super", "super", detail="super.img replaces every logical partition, including my_region"))

    logical = [Step("flash-logical", n) for n in rom_logical] + [Step("flash-logical", n, source="backup") for n in restore_logical]
    if logical:
        names = ", ".join(st.partition for st in logical[:4]) + ("..." if len(logical) > 4 else "")
        if "fastbootd" in blocked:
            problems.append(f"Flashing {names} needs fastbootd, which is known to be broken on this firmware.")
        elif not options.allow_fastbootd:
            hint = " or use a ROM folder that includes super.img" if rom_logical else ""
            problems.append(f"Flashing {names} (logical partitions) needs fastbootd. Allow fastbootd{hint}.")
        else:
            steps += [Step("to-fastbootd"), Step("snapshot"), *logical]
            # finish from fastbootd: going back to the bootloader would go through the new abl
            steps.append(Step("reboot-from-fastbootd" if options.reboot_after else "back-to-bootloader"))
            return steps
    if options.reboot_after:
        steps.append(Step("reboot"))
    return steps


def prepare_restore(device: DeviceState, backup_folder: Path | None, options: FlashOptions) -> FlashPlan:
    """Restore only the region files from a backup (e.g. after an OTA replaced them). No ROM involved."""
    problems = check_backup(backup_folder, device.facts, device.profile)
    blocked = device.profile.blocked_actions(device.props)
    if "bootloader" in blocked:
        problems.append("This phone's current firmware is known to break the bootloader's fastboot mode. Restoring is disabled.")
    if not options.restore_from_backup:
        problems.append("Choose at least one region file to restore.")
    if options.include_optional or options.wipe_data:
        problems.append("A restore only writes region files from your backup.")
    restore_physical, restore_logical = _restore_targets(options, device.profile, backup_folder, set(), problems)
    steps = _assemble([], [], False, restore_physical, restore_logical, options, blocked, problems,
                      fw_in_fastbootd=device.profile.firmware_in_fastbootd,
                      bootloader_images=device.profile.bootloader_images)
    return FlashPlan(
        rom_path="",
        device=dict(device.facts),
        options=options,
        steps=steps,
        problems=problems,
        blocked_actions=sorted(blocked),
        backup=str(backup_folder) if backup_folder else None,
    )


# --- journal ------------------------------------------------------------------


def save_journal(plan: FlashPlan, path: Path) -> None:
    data = {
        "tool": "OPxFlasher",
        "tool_version": __version__,
        "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **asdict(plan),
    }
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    tmp.replace(path)


def load_journal(path: Path) -> FlashPlan:
    data = json.loads(Path(path).read_text("utf-8"))
    return FlashPlan(
        rom_path=data["rom_path"],
        device=data["device"],
        options=FlashOptions(**data["options"]),
        steps=[Step(**s) for s in data["steps"]],
        problems=data["problems"],
        blocked_actions=data["blocked_actions"],
        backup=data.get("backup"),
    )


# --- running ------------------------------------------------------------------


def _image_names(plan: FlashPlan) -> list[str]:
    return [s.partition for s in plan.steps if s.kind in ("flash", "flash-fw", "flash-any", "flash-bl", "flash-sw", "flash-logical", "flash-super")
            and s.source == "rom"]


def verified_step_images(plan: FlashPlan) -> None:
    """Explicit image files (root assistant) must still match the hash recorded when they were checked."""
    for step in plan.steps:
        if step.image and step.status != "done":
            path = Path(step.image)
            if not path.is_file() or sha256_file(path) != step.sha256:
                raise FlashError(f"{path.name} changed since it was checked (hash mismatch). Nothing was written.")


def verified_backup_files(plan: FlashPlan, emit: EventFn) -> dict[str, Path]:
    """Check every backup image we'll write against the hash recorded when it was made."""
    files: dict[str, Path] = {}
    for step in plan.steps:
        if step.source != "backup" or step.status == "done":
            continue
        images = backup_images(plan.options.network_backup or plan.backup, step.partition)
        if not images:
            raise FlashError(f"The backup no longer has {step.partition}.")
        for full, (path, sha, _src) in images.items():
            emit({"type": "log", "message": f"Checking backup image {path.name} ..."})
            if not path.exists() or sha256_file(path) != sha:
                raise FlashError(f"Backup image {path.name} doesn't match the hash recorded in its manifest. Nothing was written.")
            files[full] = path
    return files


def extract_images(rom: RomInfo, names: list[str], workdir: Path, emit: EventFn, cancel: threading.Event,
                   hashes: dict[str, str] | None = None) -> dict[str, Path]:
    """The image files to write. `hashes` is filled with their SHA-256, where the ROM has one to compare with: the
    payload's, or for an image folder that of the file itself, which someone may have changed since it was built."""
    hashes = {} if hashes is None else hashes
    known = flashlog.rom_hashes(rom)
    workdir.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}
    for i, name in enumerate(names, 1):
        if cancel.is_set():
            raise Cancelled("cancelled before flashing started; nothing was written")
        img = rom.image(name)
        if img is None:
            raise FlashError(f"{name} is not in the ROM")
        emit({"type": "extract", "name": name, "index": i, "total": len(names)})
        if img.file is not None and not img.pieces:
            files[name] = img.file  # fastboot takes raw and sparse images as they are
            if getattr(img, "sha256", ""):
                hashes[name] = sha256_file(img.file)
                if hashes[name] != img.sha256:
                    emit({"type": "log", "message": f"    {img.file.name} was changed since this ROM was built "
                                                    "(its SHA-256 is another one). Writing it as it is."})
        else:
            target = workdir / f"{name}.img"
            if not (target.exists() and target.stat().st_size == img.size):
                materialize(rom, name, target)  # payload, zip entry, split super, inside super.img
            files[name] = target
            if name in known or getattr(img, "sha256", ""):
                hashes[name] = known.get(name) or img.sha256  # checked while it was unpacked
    return files


class Runner:
    def __init__(
        self,
        plan: FlashPlan,
        rom: RomInfo | None,
        profile: Profile,
        adb: Tool,
        fastboot: Tool,
        journal: Path,
        workdir: Path,
        on_event: EventFn | None = None,
        cancel: threading.Event | None = None,
        wait_timeout: float = 120,
    ):
        self.plan = plan
        self.rom = rom
        self.profile = profile
        self.adb = adb
        self.fastboot_tool = fastboot
        self.journal = Path(journal)
        self.workdir = Path(workdir)
        self.emit = on_event or (lambda e: None)
        self.cancel = cancel or threading.Event()
        self.wait_timeout = wait_timeout
        self.serial = plan.device.get("serial") or None
        self.fb: Fastboot | None = None
        self.backup_files: dict[str, Path] = {}
        # guided waiting (the GUI): instead of a timeout, the window shows what the phone is doing and the
        # owner presses Check / Continue flashing / Stop (wait_command); off for the CLI and scripts
        self.interactive = False
        self.quick_wait = 8.0  # seconds a mode switch may take before the window is shown
        self._wait_signal = threading.Event()
        self._wait_cmd = ""

    # --- mode handling ------------------------------------------------

    def _log_fastboot(self) -> None:
        """Which fastboot does the work: an old copy on the PATH is a classic cause of USB trouble."""
        try:
            res = self.fastboot_tool.run("--version", timeout=15)
            version = (res.stdout or res.stderr).strip().splitlines()[:1]
        except OSError:
            version = []
        where = " ".join(self.fastboot_tool.prefix)
        self.emit({"type": "log", "message": f"fastboot: {where}" + (f" ({version[0]})" if version else "")})

    def _adb_in_android(self) -> bool:
        res = self.adb.run("devices", timeout=15)
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("device", "recovery") and (not self.serial or parts[0] == self.serial):
                return True
        return False

    def wait_command(self, cmd: str) -> None:
        """From the waiting window: "check" (look again now), "continue" or "stop"."""
        self._wait_cmd = cmd
        self._wait_signal.set()

    def _probe(self) -> tuple[str, str]:
        """(what the phone is in right now, its serial): bootloader / fastbootd / silent (listed, not answering)
        / android / recovery / sideload / "" (not seen)."""
        from opx.fastboot import fastboot_serials

        serials = fastboot_serials(self.fastboot_tool)
        found = [s for s in serials if s == self.serial] if self.serial else serials
        if self.serial and not found and len(serials) == 1:
            found = serials  # some phones report another serial in fastboot
        if len(found) == 1:
            res = self.fastboot_tool.bind(found[0]).run("getvar", "is-userspace", timeout=8)
            out = res.stderr + res.stdout
            low = out.lower()
            if res.returncode == 124 or "waiting for" in low or (is_transport_error(out) and "remote:" not in low):
                return "silent", found[0]
            return ("fastbootd" if "is-userspace: yes" in out else "bootloader"), found[0]
        res = self.adb.run("devices", timeout=15)
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and (not self.serial or parts[0] == self.serial) and parts[1] in (
                    "device", "recovery", "sideload"):
                return ("android" if parts[1] == "device" else parts[1]), parts[0]
        return "", ""

    def _wait_guided(self, userspace: bool | None, why: str) -> str:
        """No timeout: the window shows what the phone is in until the owner continues (it's in the wanted
        mode) or stops. Stopping leaves the flash resumable, like any stop."""
        want = "fastboot" if userspace is None else "fastbootd" if userspace else "bootloader"
        self._wait_cmd = ""
        self._wait_signal.clear()
        self.emit({"type": "wait", "want": want, "why": why})
        start = time.monotonic()
        try:
            while True:
                if self.cancel.is_set():
                    raise FlashError(f"Stopped while waiting for the phone in {want}. Nothing more was written; "
                                     "Resume carries on from here.")
                state, serial = self._probe()
                ok = state == want or (want == "fastboot" and state in ("bootloader", "fastbootd"))
                self.emit({"type": "wait_status", "want": want, "state": state, "ok": ok,
                           "elapsed": int(time.monotonic() - start)})
                self._wait_signal.wait(max(0.01, min(2.0, poll_interval() * 2)))
                cmd, self._wait_cmd = self._wait_cmd, ""
                self._wait_signal.clear()
                if cmd == "stop":
                    self.cancel.set()
                    continue
                if cmd == "continue" and ok:
                    return serial
        finally:
            self.emit({"type": "wait_done"})

    def _connect(self, userspace: bool | None, why: str = "") -> Fastboot:
        if self.interactive:
            try:  # most switches take a few seconds: no window for those
                serial = wait_for_fastboot(self.fastboot_tool, self.serial, userspace, self.quick_wait, self.cancel)
            except FastbootError:
                if self.cancel.is_set():
                    raise
                serial = self._wait_guided(userspace, why)
        else:
            serial = wait_for_fastboot(self.fastboot_tool, self.serial, userspace, self.wait_timeout, self.cancel,
                                       on_slow=lambda text: self.emit({"type": "replug", "message": text}),
                                       slow_after=10)
        self.serial = self.serial or serial
        self.fb = Fastboot(self.fastboot_tool.bind(serial), self.profile)
        return self.fb

    def _to_bootloader(self) -> None:
        if "bootloader" in self.plan.blocked_actions:
            raise FlashError("Refusing to reboot to the bootloader: this firmware is known to break it.")
        if self._adb_in_android():
            self.emit({"type": "log", "message": "Rebooting the phone to the bootloader..."})
            adb = self.adb.bind(self.serial) if self.serial else self.adb
            adb.run("reboot", "bootloader", timeout=30)
            self._connect(userspace=False, why="restarting from Android to the bootloader")
            return
        try:
            fb = self._connect_now()
        except FastbootError:
            fb = self._connect(userspace=False)
        if fb.mode() == "fastbootd":
            fb.reboot("bootloader")
            self._connect(userspace=False, why="restarting from fastbootd to the bootloader")

    def _connect_now(self) -> Fastboot:
        return Fastboot(self.fastboot_tool.bind(self._find_now()), self.profile)

    def _find_now(self) -> str:
        from opx.fastboot import fastboot_serials

        serials = fastboot_serials(self.fastboot_tool)
        if self.serial in serials:
            return self.serial
        if len(serials) == 1:
            return serials[0]
        raise LostPhone("the phone isn't in fastboot (it may have restarted or dropped off USB)")

    def _ensure_any(self) -> Fastboot:
        """flash-any: the phone in the bootloader or in fastbootd, whichever it is in."""
        if self.fb is None:
            try:
                self.fb = self._connect_now()
            except FastbootError:
                if self._adb_in_android():
                    self._to_bootloader()  # resuming after the phone restarted to Android
                else:
                    self._connect(userspace=None)  # resuming: wait for it (a replug, on Windows)
        self.fb.mode()  # is it still answering? (raises NoAnswer, so nothing waits on a silent phone)
        return self.fb

    def _ensure(self, mode: str) -> Fastboot:
        """Before each step: the phone must already be in the expected mode (and answering)."""
        fresh = self.fb is None  # (re)connecting, e.g. on Resume: the phone may be in the other fastboot mode
        if fresh:
            try:
                self.fb = self._connect_now()
            except FastbootError:
                if mode == "bootloader" and self._adb_in_android():
                    self._to_bootloader()  # resuming after the phone booted back to Android
                else:
                    # resuming with the phone not (yet) seen: wait for it, with the replug hint
                    self._connect(userspace=None)
        fb = self.fb
        actual = fb.mode()
        if actual != mode and fresh and "fastbootd" not in self.plan.blocked_actions:
            # Resume with the phone in the bootloader for a fastbootd step (it restarted), or the other way round
            self.emit({"type": "log", "message": f"The phone is in {actual}; switching it to {mode} to carry on..."})
            fb.reboot("fastboot" if mode == "fastbootd" else "bootloader")
            fb = self._connect(userspace=mode == "fastbootd")
            actual = fb.mode()
        if actual != mode:
            raise FlashError(f"Expected the phone in {mode}, but it is in {actual}. Stopping.")
        return fb

    # --- steps --------------------------------------------------------

    def _flash_physical(self, fb: Fastboot, name: str, image_for) -> str:
        # some bootloaders don't answer has-slot for every partition: an existing name_a also means A/B
        slotted = fb.has_slot(name) or fb.partition_size(f"{name}_a") is not None
        targets = [f"{name}_a", f"{name}_b"] if slotted else [name]
        chosen = {t: image_for(t) for t in targets}
        unchecked = []
        for target, image in chosen.items():
            size = image.stat().st_size
            part_size = fb.partition_size(target)
            if part_size is None:
                # some fastbootd builds don't answer partition-size for every partition (OnePlus 13: modem).
                # Ask whether it exists at all; if so, fastboot checks the size itself when writing.
                if fb.is_logical(target) is None and not fb.has_slot(name):
                    raise FlashError(f"{target} does not exist on this phone")
                unchecked.append(target)
                continue
            if size > part_size:
                raise FlashError(f"{image.name} ({size} bytes) is larger than {target} ({part_size} bytes)")
        for target, image in chosen.items():
            fb.flash(target, image)
        note = f" (size checked by fastboot: {', '.join(unchecked)})" if unchecked else ""
        return " + ".join(targets) + note

    def _flash_both_slots(self, fb: Fastboot, name: str, image_for) -> str:
        """The profile's bootloader images, the way Super Flasher writes them: name_a then name_b, no
        questions first. Every extra question is another USB round trip to a bootloader that may be
        flaky, and a missed answer must never turn "both slots" into something else. The phone
        checks the size itself and says why if it refuses."""
        for target in (f"{name}_a", f"{name}_b"):
            fb.flash(target, image_for(target))
        return f"{name}_a + {name}_b"

    def _backup_image(self, name: str, target: str) -> Path:
        """The backup image for a target, falling back to the other slot's copy."""
        slot = self.plan.device.get("slot_suffix", "")
        for candidate in (target, name + slot, name, f"{name}_a", f"{name}_b"):
            if candidate in self.backup_files:
                return self.backup_files[candidate]
        raise FlashError(f"No backup image for {target}")

    def _run_step(self, step: Step, files: dict[str, Path]) -> str:
        if step.kind == "to-bootloader":
            self._to_bootloader()
            return "in bootloader"
        if step.kind == "back-to-bootloader":
            fb = self._ensure("fastbootd")
            fb.reboot("bootloader")
            self._connect(userspace=False)
            return "in bootloader"
        if step.kind == "to-fastbootd":
            if "fastbootd" in self.plan.blocked_actions:
                raise FlashError("Refusing to reboot to fastbootd: this firmware is known to break it.")
            try:  # resuming after the reboot already happened: nothing to do
                if self._connect_now().mode() == "fastbootd":
                    self.fb = self._connect_now()
                    return "already in fastbootd"
            except FastbootError:
                pass
            try:
                fb = self._ensure("bootloader")
                fb.reboot("fastboot")
                self._connect(userspace=True, why="restarting from the bootloader to fastbootd")
            except FastbootError as exc:
                # a phone stuck in a fastbootd that doesn't answer lands here too (rc.67, AERA for 16 + a 17 ROM)
                self.fb = None
                text = FASTBOOTD_DIDNT_START_CN if self.plan.options.hardware == "cn" else FASTBOOTD_DIDNT_START
                raise FlashError(f"{text}\n({exc})") from exc
            return "in fastbootd"

        fb = self._ensure(step.mode) if step.mode else self._ensure_any()
        if step.kind == "preflight":
            unlocked = None
            for attempt in range(3):  # a bootloader that just came up can miss the first question
                try:
                    unlocked = fb.query("unlocked")
                    break
                except NoAnswer:
                    if attempt == 2:
                        raise
                    time.sleep(1.5)
            if unlocked != "yes":
                raise FlashError("The bootloader is locked. Flashing is not possible." if unlocked == "no" else
                                 "The bootloader didn't say whether it's unlocked. Nothing was written; try again.")
            slot = fb.query("current-slot")
            if slot not in ("a", "b") and self.profile.bootloader_images:
                raise FlashError(f"The bootloader didn't report its current slot ({slot!r}). Nothing was written.")
            return f"unlocked, current slot {slot or '?'}"
        if step.kind in ("flash-any", "flash-bl"):
            if step.source == "backup":
                return "restored " + self._flash_both_slots(fb, step.partition,
                                                            lambda t: self._backup_image(step.partition, t))
            return "wrote " + self._flash_both_slots(fb, step.partition, lambda t: files[step.partition])
        if step.kind == "switch-slot":
            current = fb.getvar("current-slot")
            if current not in ("a", "b"):
                raise FlashError("fastbootd didn't report its current slot; nothing was switched")
            if step.slot in ("a", "b") and current == step.slot:
                return f"already on slot {current}"  # resumed after the switch
            target = "b" if current == "a" else "a"
            fb.set_active(target)
            if fb.getvar("current-slot") != target:
                raise FlashError(f"fastbootd didn't switch to slot {target}; nothing was written")
            step.slot = target
            return f"active slot {current} -> {target}"
        if step.kind == "flash-sw":
            def image_for(t):
                return self._backup_image(step.partition, t) if step.source == "backup" else files[step.partition]
            verb = "restored " if step.source == "backup" else "wrote "
            if not (fb.has_slot(step.partition) or fb.partition_size(f"{step.partition}_a") is not None):
                fb.flash(step.partition, image_for(step.partition))
                return verb + step.partition
            new = fb.getvar("current-slot")
            if new not in ("a", "b"):
                raise FlashError("fastbootd didn't report its current slot; nothing was written")
            old = "b" if new == "a" else "a"
            targets = [f"{step.partition}_{new}"]
            if step.partition not in SLOT_SWITCH_TARGET_ONLY:
                targets.append(f"{step.partition}_{old}")
            for target in targets:
                fb.flash(target, image_for(target))
            return verb + " + ".join(targets)
        if step.kind in ("flash", "flash-fw"):
            if step.source == "backup":
                return "restored " + self._flash_physical(fb, step.partition, lambda t: self._backup_image(step.partition, t))
            return "wrote " + self._flash_physical(fb, step.partition, lambda t: files[step.partition])
        if step.kind == "flash-current":
            image = Path(step.image)
            if sha256_file(image) != step.sha256:
                raise FlashError(f"{image.name} changed since it was checked; not writing it")
            slot = fb.getvar("current-slot")
            target = f"{step.partition}_{slot}" if slot in ("a", "b") and fb.has_slot(step.partition) else step.partition
            part_size = fb.partition_size(target)
            if part_size is None:
                raise FlashError(f"{target} does not exist on this phone")
            if image.stat().st_size > part_size:
                raise FlashError(f"{image.name} is larger than {target}")
            fb.flash(target, image)
            return f"wrote {target}"
        if step.kind in ("flash-image", "flash-image-fw"):  # -fw: one this phone's bootloader refuses
            image = Path(step.image)
            if sha256_file(image) != step.sha256:
                raise FlashError(f"{image.name} changed since it was checked; not writing it")
            targets = [step.partition]
            if fb.has_slot(step.partition):
                cur = fb.getvar("current-slot")
                if cur not in ("a", "b"):
                    raise FlashError(f"Can't read the current slot from {step.mode}.")
                other = "b" if cur == "a" else "a"
                slots = {"current": [cur], "other": [other], "both": [cur, other]}[step.slot]
                targets = [f"{step.partition}_{s}" for s in slots]
            for target in targets:
                part_size = fb.partition_size(target)
                if part_size is None:
                    raise FlashError(f"{target} does not exist on this phone")
                if image.stat().st_size > part_size:
                    raise FlashError(f"{image.name} is larger than {target}")
            for target in targets:
                fb.flash(target, image, flags=tuple(step.flags))
            return "wrote " + ", ".join(targets)
        if step.kind == "flash-super":
            size = files["super"].stat().st_size
            super_size = fb.partition_size("super")
            if super_size is None or size > super_size:
                raise FlashError(f"super.img ({size} bytes) does not fit super ({super_size})")
            fb.flash("super", files["super"])
            return "wrote super"
        if step.kind == "free-super":
            slot = fb.getvar("current-slot")
            if slot not in ("a", "b"):
                return "skipped: current slot unknown"
            rebuilt = self._rebuild_super(fb, slot, step.flags)
            if rebuilt:
                return rebuilt
            other = "b" if slot == "a" else "a"
            removed = []
            for name in step.flags:
                for target in (f"{name}_{other}", f"{name}_{slot}-cow", f"{name}_{other}-cow"):
                    if fb.delete_logical(target):
                        removed.append(target)
            return "removed " + (", ".join(removed) if removed else "nothing (already free)")
        if step.kind == "snapshot":
            status = fb.getvar("snapshot-update-status")
            if status and status != "none":
                fb.cancel_snapshot_update()
                return f"cancelled ({status})"
            return "none pending"
        if step.kind == "flash-logical":
            if step.source == "backup":
                fb.flash(step.partition, self._backup_image(step.partition, step.partition))
                return f"restored {step.partition} from your backup (current slot)"
            fb.flash(step.partition, files[step.partition])
            return f"wrote {step.partition} (current slot)"
        if step.kind == "wipe":
            fb.wipe_data()
            return "userdata and metadata erased"
        if step.kind in ("reboot", "reboot-from-fastbootd"):
            fb.reboot()
            return "rebooting to Android"
        raise FlashError(f"unknown step {step.kind}")

    def _rebuild_super(self, fb: Fastboot, slot: str, names: list[str]) -> str:
        """When this slot lacks some of the ROM's logical partitions, fastbootd can't flash them (they don't
        exist) and creating them by hand puts them outside their group, where the phone's next updates
        fail. Then: write the firmware's own empty super layout (fastboot wipe-super) and flash into it.

        Only when nothing is lost: every partition of the new layout for this slot is flashed by this plan
        (none kept from the phone, like a region file), and every logical partition on the phone is in the
        layout. Otherwise the slot is left as it is and the reason is logged. "" = not rebuilt."""
        from opx import lp, stubs

        def note(text: str) -> str:
            self.emit({"type": "log", "message": f"    super layout: {text}"})
            return ""

        device = fb.logical_partitions()
        if not device:
            return note("couldn't read the phone's partitions; kept as they are")
        suffix = f"_{slot}"
        missing = [n for n in names if f"{n}{suffix}" not in device]
        if not missing:
            return ""  # every partition is there: resized in place, groups kept
        layout = self.rom.layout if self.rom is not None else None
        if not layout:
            return note(f"this slot has no {', '.join(missing)} and this ROM doesn't carry its partition "
                        "layout (convert it again with this version); kept as it is")
        size = fb.partition_size("super")
        if not size:
            return note("couldn't read the size of super; kept as it is")
        sizes = {img.name: img.size for img in self.rom.images}

        def plain(n: str) -> str:
            return n[:-2] if n.endswith(("_a", "_b")) else n

        # my_company / my_preload: OPlus phones have them, full OTA payloads leave them out. They get their
        # empty factory stand-ins, in both slots, rather than being lost (as LibreFastbootFirmwareFlasher does)
        members = {p for g in layout["groups"] for p in g[2]}
        on_phone = {plain(n) for n in device}
        stub_names = [n for n in stubs.NAMES if n not in members
                      and (n in on_phone or stubs.is_oplus_firmware(members))]
        stub_files = {n: stubs.stub_image(n) for n in stub_names}
        try:
            md = lp.layout_from_groups([tuple(g) for g in layout["groups"]], bool(layout.get("virtual_ab")),
                                       size, sizes=sizes, stubs={n: len(b) for n, b in stub_files.items()})
        except lp.LpError as e:
            return note(f"{e}; kept as it is")
        wanted = set(lp.layout_names(md, suffix)) - set(stub_names)
        flashed = set(names)
        not_flashed = sorted(wanted - flashed)
        if not_flashed:
            return note(f"the firmware's layout has {', '.join(not_flashed)}, which this flash keeps from the "
                        "phone: rebuilding super would empty them. Kept as it is")
        outside = sorted(flashed - wanted)
        if outside:
            return note(f"this flash writes {', '.join(outside)}, which the firmware's layout doesn't list; "
                        "kept as it is")
        cow = ("-cow", "_cow", "-cow-img")
        lost = sorted({plain(n) for n in device if not n.endswith(cow)} - wanted - set(stub_names))
        if lost:
            return note(f"the phone has {', '.join(lost)}, which this firmware doesn't: rebuilding super would "
                        "delete them. Kept as it is")
        image = self.workdir / "super_empty.img"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(lp.write_image(md))
        if lp.write_image(lp.read_image(image.read_bytes())) != image.read_bytes():
            raise FlashError("the new super layout doesn't read back as written; nothing was changed")
        fb.wipe_super(image)
        for name, data in stub_files.items():
            stub = self.workdir / f"{name}-stand-in.img"
            stub.write_bytes(data)
            for target in (f"{name}_a", f"{name}_b"):
                fb.flash(target, stub)
        extra = f"; {', '.join(stub_names)} written as empty factory stand-ins (both slots)" if stub_names else ""
        groups = ", ".join(f"{g[0]} ({int(g[1]) / 2**30:.2f} GiB)" for g in layout["groups"])
        return (f"rebuilt super from the firmware's layout ({groups}); this slot had no "
                f"{', '.join(missing)}{extra}")

    def run(self) -> FlashPlan:
        from opx.tools import exclusive_fastboot

        with exclusive_fastboot():  # nothing else talks to the phone over fastboot meanwhile
            return self._run_all()

    def _run_all(self) -> FlashPlan:
        plan = self.plan
        if not plan.ok:
            raise FlashError("Flashing is blocked:\n- " + "\n- ".join(plan.problems))
        rom_names = _image_names(plan)
        if rom_names and self.rom is None:
            raise FlashError("This plan needs the ROM, but none was given.")
        self._log_fastboot()
        written: dict[str, str] = {}
        files = (extract_images(self.rom, rom_names, self.workdir, self.emit, self.cancel, written)
                 if rom_names else {})
        self.backup_files = verified_backup_files(plan, self.emit)
        verified_step_images(plan)
        save_journal(plan, self.journal)
        pending = [s for s in plan.steps if s.status != "done"]
        flashlog.began(self.serial, plan, resumed=len(pending) < len(plan.steps))
        total = len(plan.steps)
        for step in pending:
            index = plan.steps.index(step) + 1
            if self.cancel.is_set():
                save_journal(plan, self.journal)
                raise Cancelled(f"Stopped before step {index} ({step.label}). Resume with the journal: {self.journal}")
            self.emit({"type": "step_start", "index": index, "total": total, "label": step.label})
            retried = deferred = False
            while True:
                try:
                    step.detail = self._run_step(step, files)
                    step.status = "done"
                    if step.kind == "to-fastbootd":
                        self._run_deferred(files, total)
                    break
                except LostPhone as exc:
                    # Windows often loses fastbootd (and sometimes the bootloader) until the cable is plugged in
                    # again: ask for that and carry on with this step, once, instead of stopping the flash
                    if not retried and self._replug(step, exc):
                        retried = True
                        continue
                    self._fail(step, index, exc, lost=True)
                except FastbootError as exc:
                    if is_client_fetch_error(exc) and self._use_tested_fastboot():
                        continue
                    if is_client_fetch_error(exc):
                        # the PC's fastboot asked the bootloader for something it doesn't have: nothing was
                        # written, and deferring it would only send every image down the same dead end
                        self._fail(step, index, FlashError(f"{FASTBOOT_CLIENT_FETCH}\n({_short(exc)})"))
                    try:
                        in_bootloader = self.fb is not None and self.fb.mode() == "bootloader"
                    except LostPhone as lost:
                        self._fail(step, index, lost, lost=True)
                    if step.kind == "flash-any" and in_bootloader:
                        # the bootloader refused it: written from fastbootd after the reboot there
                        step.status = "deferred"
                        step.detail = f"the bootloader refused it ({exc}); written from fastbootd"
                        deferred = True
                        break
                    self._fail(step, index, exc)
                except (FlashError, OSError) as exc:
                    self._fail(step, index, exc)
            if deferred:
                save_journal(plan, self.journal)
                self.emit({"type": "step_done", "index": index, "label": step.label, "status": "deferred",
                           "detail": step.detail})
                continue
            save_journal(plan, self.journal)
            self.emit({"type": "step_done", "index": index, "label": step.label, "status": "done", "detail": step.detail})
        flashlog.finished(self.serial, plan, self.rom, written)
        wrote_modem = any(s.partition == "modem" for s in plan.steps)
        if wrote_modem or (self.rom is not None and plan.options.hardware == "cn"
                           and modemhold.concerns_rom(self.profile, self.rom)):
            modemhold.remember(self.serial, self.profile, stayed=not wrote_modem)
        self.emit({"type": "finished", "journal": str(self.journal)})
        return plan

    def _use_tested_fastboot(self) -> bool:
        """This PC's fastboot asked the bootloader for something it doesn't have, and nothing was written: carry
        on with the known-good release instead. False when there's none to change to."""
        from opx.tools import KNOWN_GOOD_PLATFORM_TOOLS, tested_fastboot

        tool = tested_fastboot(self.fastboot_tool)
        if tool is None:
            return False
        self.fastboot_tool, self.fb = tool, None  # _ensure reconnects with it
        self.emit({"type": "log", "message": f"This phone's bootloader can't work with the newest fastboot (nothing "
                                             f"was written): using the tested {KNOWN_GOOD_PLATFORM_TOOLS} instead."})
        return True

    def _replug(self, step: Step, exc: BaseException) -> bool:
        """The phone stopped answering mid-step: ask for the cable to be plugged in again and wait for it.
        True when it's back (in either fastboot mode; _ensure switches it if needed)."""
        self.fb = None
        self.emit({"type": "log", "message": f"Lost the phone during \"{step.label}\" ({exc})."})
        if not self.interactive:
            self.emit({"type": "replug", "message": REPLUG_NOW})
        try:
            self._connect(userspace=None, why="the phone stopped answering during this step")
        except FastbootError:
            return False
        self.fb = None  # _ensure reconnects and checks the mode
        self.emit({"type": "replug_done", "message": "Found the phone again: doing this step again."})
        return True

    def _run_deferred(self, files, total: int) -> None:
        """Right after the reboot to fastbootd: what the bootloader refused."""
        for step in self.plan.steps:
            if step.status != "deferred":
                continue
            index = self.plan.steps.index(step) + 1
            self.emit({"type": "step_start", "index": index, "total": total, "label": step.label + " (from fastbootd)"})
            try:
                step.detail = self._run_step(step, files) + " (from fastbootd)"
                step.status = "done"
            except LostPhone as exc:
                self._fail(step, index, exc, lost=True)
            except (FastbootError, FlashError, OSError) as exc:
                self._fail(step, index, exc)
            save_journal(self.plan, self.journal)
            self.emit({"type": "step_done", "index": index, "label": step.label, "status": "done", "detail": step.detail})

    def _fail(self, step: Step, index: int, exc: BaseException, lost: bool = False):
        step.status = "failed"
        step.detail = str(exc)
        save_journal(self.plan, self.journal)
        self.emit({"type": "step_done", "index": index, "label": step.label, "status": "failed", "detail": step.detail})
        switched = next((st.slot for st in self.plan.steps if st.kind == "switch-slot" and st.status == "done"), "")
        if switched:
            exc = FlashError(f"{exc}\n{SWITCHED_SLOT.format(slot=switched)}")
        if lost:
            raise FlashError(f"Step {index} ({step.label}) failed: {exc}\n{USB_LOST}\nJournal: {self.journal}") from exc
        raise FlashError(
            f"Step {index} ({step.label}) failed: {exc}\n"
            "Do not reboot or unplug the phone. Fix the cause, then resume from the journal: "
            f"{self.journal}"
        ) from exc


HARDWARE_QUESTION = (
    "Say which hardware this {phone} is. With Android {android} ROMs, China hardware ({china}, also when it was "
    "converted) needs its own way: the ROM's own fastboot breaks on it. Choose China hardware or "
    "Global hardware (in the CLI: --hardware cn / global)."
)
CN_HARDWARE_NOTE = (
    "China hardware: {kept} stay as the phone has them (they must be the last Android 16 ones: flash the newest "
    "16 ROM first if the phone isn't on 16). The phone's own (16) recovery runs fastbootd for the system and "
    "firmware, then the 16 bootloader writes the new boot images and recovery. Relock only on a completely "
    "stock phone (no root, custom kernel or recovery): OPxFlasher doesn't relock."
)
FASTBOOTD_DIDNT_START_CN = (
    "fastbootd didn't start. In China-hardware mode it runs from the phone's own recovery, which must be the "
    "Android 16 one. Put the phone in the bootloader, flash the newest Android 16 ROM first (Keep my custom "
    "recovery unticked), let it start, then flash this ROM again with China hardware chosen."
)


# fastbootd can't write these for the slot it runs from: after the switch, only the new active slot gets them
SLOT_SWITCH_TARGET_ONLY = ("modem",)

SWITCHED_SLOT = (
    "The phone's active slot is now {slot} and that slot isn't finished: don't start Android. Resume finishes "
    "the flash (the slot isn't switched again)."
)


def slot_switch_problems(items, chosen: set[str], restored: set[str], cn: bool, super_image: bool,
                         logical: list[str], blocked) -> list[str]:
    """Why the slot-switch route can't take this flash. The phone starts from the other slot afterwards, so
    that slot needs everything: nothing may be left as the phone has it, because the other slot's old copy
    is what it would get."""
    problems = []
    if cn:
        problems.append("The slot switch isn't for China hardware: its own route keeps abl and engineering_cdt.")
    if super_image:
        problems.append("The slot switch writes the system partition by partition from fastbootd; this ROM has a "
                        "super.img. Use a payload-based ROM (OTA zip or one converted by OPxFlasher).")
    if not logical:
        problems.append("The slot switch needs the system in the same flash (the phone starts from the other "
                        "slot), and this ROM has no partitions inside super.")
    if "fastbootd" in blocked:
        problems.append("The slot switch runs from fastbootd, which is known to be broken on this firmware.")
    # a region file inside super, kept from the phone, would be missing or old in the new slot (one outside super
    # stays as both slots have it, as with the normal routes)
    left = sorted(i.partition for i in items if i.action == "conditional" and i.logical
                  and i.partition not in chosen and i.partition not in restored)
    if left:
        problems.append("With the slot switch, every partition inside super must be written: the new slot has "
                        f"no copy of the phone's own. Include or restore {', '.join(left)}.")
    return problems


def needs_hardware_choice(profile, android: int | None) -> bool:
    """Does this ROM need the China / Global hardware question? Also when its Android version is unknown."""
    return bool(profile.cn_hardware_keep and profile.firmware_in_fastbootd
                and (android is None or android >= profile.cn_hardware_from_android))


def _backup_model(folder) -> str:
    try:
        manifest = json.loads((Path(folder) / "manifest.json").read_text("utf-8")) if folder else {}
    except (OSError, ValueError):
        return ""
    return str((manifest.get("device") or {}).get("model", "")) if isinstance(manifest, dict) else ""


def _major(version: str) -> int | None:
    m = re.match(r"\s*(\d+)", version or "")
    return int(m.group(1)) if m else None


KEEP_RECOVERY_NEEDS_STOCK = (
    "Keep my custom recovery: not possible for this flash. Part of it is written from fastbootd, which starts from "
    "the recovery partition, and a custom recovery made for another build may not start with this ROM's boot "
    "images. The ROM's own recovery is written; install your custom recovery again afterwards (Flash image)."
)

FASTBOOTD_DIDNT_START = (
    "fastbootd didn't start. It runs from the phone's recovery partition: a custom recovery (AERA, OrangeFox, "
    "TWRP) made for another build may not start with the boot images just written. Put the phone in the "
    "bootloader, write this ROM's recovery.img to recovery_a and recovery_b (Flash image, or fastboot flash "
    "recovery_a / recovery_b), then press Resume."
)

REPLUG_NOW = (
    "The phone stopped answering. Unplug the USB cable and plug it back in (leave the phone where it is: "
    "bootloader or fastbootd). OPxFlasher waits for it and carries on with this step."
)

USB_LOST = (
    "The phone stopped answering over USB (it dropped off, restarted or got stuck), so this step didn't finish; "
    "nothing after it was written. That's the USB link between this PC and the phone, not the ROM.\n"
    "1. Unplug the USB cable and plug it back in. If the phone still shows the bootloader or fastbootd, leave it "
    "there; if it restarted or is stuck, put it in the bootloader (hold the buttons to force it). Don't start "
    "Android before the flash is finished.\n"
    "2. Plug it straight into a port on the PC itself (a rear port, USB 2.0 if there is one; no hub, extension or "
    "front-panel port) with a good data cable.\n"
    "3. Press Resume: finished steps are skipped and this one is written again. Resume waits for the phone, in "
    "either mode, and takes it from there."
)


def resume_runner(journal: Path, profile: Profile, adb: Tool, fastboot: Tool, **kwargs) -> Runner:
    plan = load_journal(journal)
    for step in plan.steps:
        if step.status == "failed":
            step.status = "pending"
    if any(st.status == "deferred" for st in plan.steps):
        # what the bootloader refused still needs fastbootd: go there again (a no-op if it's there)
        for st in plan.steps:
            if st.kind == "to-fastbootd":
                st.status = "pending"
    rom = open_rom(plan.rom_path) if plan.rom_path else None
    if rom is not None and not plan.options.hardware and needs_hardware_choice(profile, _major(rom.android)):
        left = [st.partition for st in plan.steps if st.status != "done" and st.partition in profile.cn_hardware_keep]
        if left:
            # a flash planned before the hardware question existed (rc.68 and older): resuming it would write
            # this ROM's own abl / engineering_cdt, which break fastboot on China hardware
            raise FlashError(
                f"This stopped flash would still write {', '.join(left)} from an Android {rom.android or '17+'} ROM, "
                "and it was planned before OPxFlasher asked which hardware the phone is. On China hardware that "
                "breaks fastboot. Don't resume it: start a new flash (choose the hardware), or flash the newest "
                "Android 16 ROM first if the phone doesn't start.")
    return Runner(plan, rom, profile, adb, fastboot, journal, Path(journal).parent / "images", **kwargs)
