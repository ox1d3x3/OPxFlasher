"""Ready-made choices for flashing: what people flash most, filled in with one click.

A preset only fills in the form. Every check still runs on what it filled in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePath

from opx.i18n import tr


@dataclass(frozen=True)
class ImagePreset:
    key: str
    icon: str
    title: str
    text: str
    partition: str
    slot: str = "current"
    disable_verity: bool = False


def image_presets() -> list[ImagePreset]:
    return [
        ImagePreset("root", "root", tr("Patched init_boot"), tr("Root: the image your root app patched"), "init_boot"),
        ImagePreset("kernel", "kernel", tr("Custom kernel"), tr("The kernel's boot.img, to the current slot"), "boot"),
        ImagePreset("recovery", "recovery", tr("Recovery image"), tr("Stock or custom, to both slots"), "recovery", "both"),
        ImagePreset("vbmeta", "shield", tr("vbmeta, checks off"),
                    tr("Verity and verification disabled, for custom kernels that need it"), "vbmeta", "current", True),
        ImagePreset("vendor_boot", "layers", tr("vendor_boot"), tr("From the build the phone runs now"), "vendor_boot"),
        ImagePreset("dtbo", "display", tr("dtbo"), tr("Display overlays: stock, or the ones a kernel brings"), "dtbo"),
        ImagePreset("logo", "picture", tr("Boot logo (splash)"), tr("Your own start-up picture, to both slots"),
                    "splash", "both"),
        ImagePreset("signal", "signal", tr("Signal file (oplusstanvbk)"),
                    tr("Only from a backup of this same phone, to both slots"), "oplusstanvbk", "both"),
    ]


# partitions the Flash image page offers; any other name can be typed
PARTITIONS = ("boot", "init_boot", "recovery", "vendor_boot", "dtbo", "vbmeta", "vbmeta_system", "vbmeta_vendor",
              "splash", "oplusstanvbk")
# what root apps call the file they patched -> the partition it belongs to on these phones
PATCHED = (("magisk_patched", "init_boot"), ("kernelsu_next_patched", "init_boot"), ("kernelsu_patched", "init_boot"),
           ("apatch_patched", "boot"))


def partition_from_name(file: str) -> str:
    """The partition a file's name says it's for ("" when it doesn't say): init_boot_a.img, recovery-aera.img."""
    stem = PurePath(file.replace("\\", "/")).stem.lower()
    for start, part in PATCHED:
        if stem.startswith(start):
            return part
    for part in sorted(PARTITIONS, key=len, reverse=True):
        if re.fullmatch(rf"{part}(_[ab])?([-. (].*)?", stem):
            return part
    return ""


@dataclass(frozen=True)
class FlashPreset:
    """How a full ROM is flashed. `region`: "own" = keep the phone's signal files, "rom" = the ROM's own."""
    key: str
    icon: str
    title: str
    text: str
    wipe: bool = False
    keep_recovery: bool = False
    region: str = "own"


def flash_presets(region_change: bool, can_keep_recovery: bool, region_files: bool) -> list[FlashPreset]:
    if region_change:  # data is always wiped: only where the signal files come from is left to choose
        return [
            FlashPreset("convert", "signal", tr("Convert, keep my signal"),
                        tr("New region, your own signal files back from the backup. Data is erased."), wipe=True),
            FlashPreset("stock", "stock", tr("Full stock"),
                        tr("Every partition from the ROM, its own region files too. Data is erased."),
                        wipe=True, region="rom"),
        ]
    out = [FlashPreset("update", "flash", tr("Update"), tr("New version, your apps and data stay."))]
    if can_keep_recovery:
        out.append(FlashPreset("update-recovery", "recovery", tr("Update, keep my recovery"),
                               tr("As Update, and AERA, OrangeFox or TWRP stays when possible."), keep_recovery=True))
    out.append(FlashPreset("clean", "clean", tr("Clean install"), tr("Same phone, fresh start. Data is erased."),
                           wipe=True))
    if region_files:  # without any in the ROM it would be the same as a clean install
        out.append(FlashPreset("stock", "stock", tr("Full stock"),
                               tr("Every partition from the ROM, its own region files too. Data is erased."),
                               wipe=True, region="rom"))
    return out
