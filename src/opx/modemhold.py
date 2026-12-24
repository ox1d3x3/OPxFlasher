"""A ROM whose modem China hardware had better not take.

OnePlus 13, from 17.0.2.300 on: the maker of the GlobalCOS flasher compared the modem images and found a new kind of
region lock (an "OLCK/SML RPMB trustlet" part) that 17.0.1.202's modem doesn't have
(sourceforge.net/projects/oneplus13-pjz110, README-GLO of 17.0.2.300, 23 Dec 2026). He read it from the files: it isn't
active in that build, he expects a later one to use it, and nobody else has confirmed it. The Global and the India build
have the same modem; the others weren't looked at. He ships 17.0.2.300 with 17.0.1.202's modem, which ran on a phone
with the India build only.

So a phone that runs 17.0.1.202 may keep its modem. An older one may not stay: a 16 modem under 17 is reported to
restart the phone every few minutes. The older region lock in the modem's settings (NV) isn't touched by any of this.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from opx import settings
from opx.i18n import tr

SETTINGS_KEY = "modem_kept"  # serial -> the build whose modem stayed when a newer ROM went on

KEEP, KEPT, HAS, OLD, OTHER, UNKNOWN = "keep", "kept", "has", "old", "other", "unknown"


@dataclass(frozen=True)
class Choice:
    """Can the phone's modem stay with this ROM, and should it?"""

    status: str
    text: str

    @property
    def possible(self) -> bool:
        return self.status not in (OLD, OTHER)

    @property
    def advised(self) -> bool:
        return self.status in (KEEP, KEPT)


def version(text: str) -> tuple[int, ...] | None:
    from opx.catalog import version_tag

    tag = version_tag(text)
    return tuple(int(n) for n in tag.split("-")) if tag else None


def rom_version(rom) -> tuple[int, ...] | None:
    """From the ROM's name (also as downloads are named: ...-17-0-2-300.zip) or its metadata."""
    from opx.convert import rom_version_tag

    named = re.search(r"-(\d{2})-(\d{1,2})-(\d{1,2})-(\d{1,4})(?=[-.]|$)", rom.path.name)
    return version(".".join(named.groups()) if named else rom_version_tag(rom).replace("-", "."))


def dotted(v: tuple[int, ...]) -> str:
    return ".".join(map(str, v))


def limits(profile) -> tuple[tuple[int, ...], tuple[int, ...]] | None:
    """(the first build with the new modem, the oldest build whose modem may stay)."""
    h = getattr(profile, "modem_hold", None) or {}
    first, oldest = version(h.get("from", "")), version(h.get("keep", ""))
    return (first, oldest) if first and oldest else None


def _region_listed(profile, region: str) -> bool:
    return region in (profile.modem_hold.get("regions") or "").split()


def concerns_release(profile, rel) -> bool:
    """Before downloading: does this build of the catalog bring that modem?"""
    from opx.update import region_code

    lim, v = limits(profile), version(rel.version) or version(rel.ota_version)
    return bool(lim and v and v >= lim[0] and _region_listed(profile, region_code(rel.region)))


def concerns_rom(profile, rom) -> bool:
    """Does this ROM bring that modem? By the image itself, else by region and version; a ROM that doesn't say its
    version counts when it's newer than the build whose modem may stay."""
    from opx.convert import region_code

    lim = limits(profile)
    if lim is None:
        return False
    region = region_code(rom)
    if region == "CN":
        return False  # China's own build on China hardware
    image, sha = next((i for i in rom.images if i.name == "modem"), None), profile.modem_hold.get("sha256", "")
    if image is not None and sha and (image.sha256 or "").startswith(sha):
        return True
    if not _region_listed(profile, region):
        return False
    v = rom_version(rom)
    if v is not None:
        return v >= lim[0]
    stamp, built = (rom.metadata or {}).get("post-timestamp", ""), profile.modem_hold.get("built", "")
    return stamp.isdigit() and built.isdigit() and int(stamp) > int(built) + 86400


def choice(profile, installed: str, serial: str = "", product: str = "") -> Choice:
    """For China hardware and a ROM that `concerns_...` it. `installed`: the build the phone runs, like
    CPH2653_17.0.1.202(EX01) ("" = not known); `product`: the ROM's."""
    first, oldest = limits(profile)
    news = tr("This ROM's modem has a new kind of region lock for China hardware. One developer found it in the files: "
              "it isn't active yet, but a later update may switch it on.")
    have = version(installed)
    if have is None:
        return Choice(UNKNOWN, news + " " + tr("OPxFlasher doesn't know what your phone runs. Keep its modem only if "
                                               "it runs") + f" {dotted(oldest)}.")
    model = installed.split("_")[0].upper()
    if product and model and not product.upper().startswith(model):
        return Choice(OTHER, news + " " + tr("Your phone's modem is from another region's build, so it can't stay. To "
                                             "avoid the new one, change region with this build first:")
                      + f" {dotted(oldest)}.")
    if have < oldest:
        return Choice(OLD, news + " " + tr("Your phone's modem is too old to stay with this ROM. To avoid the new one, "
                                           "flash this build first:") + f" {dotted(oldest)}.")
    if have < first:
        return Choice(KEEP, news + " " + tr("Your phone's modem doesn't have it: keep it. This mix ran on a phone with "
                                            "the India build; other regions are untested. If the network misbehaves, "
                                            "flash this ROM's modem later: Flash image > modem."))
    if kept(serial):
        return Choice(KEPT, news + " " + tr("Your phone kept its older modem last time: keep it again. How far an old "
                                            "modem works with newer builds isn't known."))
    return Choice(HAS, news + " " + tr("Your phone runs such a build already. Tick this only if its modem was kept "
                                       "back then."))


def kept(serial: str) -> str:
    data = settings.get(SETTINGS_KEY, {}) if serial else {}
    return data.get(serial, "") if isinstance(data, dict) else ""


def remember(serial: str, profile, stayed: bool) -> None:
    """After a ROM with the new modem went on: did the phone's own stay?"""
    lim = limits(profile)
    if not serial or lim is None:
        return
    data = settings.get(SETTINGS_KEY, {})
    data = dict(data) if isinstance(data, dict) else {}
    if stayed:
        data[serial] = dotted(lim[1])
    else:
        data.pop(serial, None)
    settings.put(SETTINGS_KEY, data)


def zip_writes_modem(path) -> bool:
    """Does this OPxFlasher recovery zip write the modem?"""
    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            return " modem " in zf.read("opx/rom.list").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return True


def kernel_note(profile) -> str:
    """palazik/op13_kernel_6.18, release test-96: 6.18 kernels hung at the logo on 17.0.2.300 until they were changed."""
    return (f"Custom kernel: {dotted(limits(profile)[0])}'s dtbo turns off a modem memory region, and 6.18 custom "
            "kernels hung at the logo until they were changed for that. Start the phone once with this ROM's own kernel, then "
            "flash yours, and keep this ROM's boot image at hand.")
