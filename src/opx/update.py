"""Check for an update: the newest official build of the phone's own variant, newer than what it runs.

Why OPxFlasher instead of the phone's own updater: the stock updater writes everything in the package,
which on a converted China phone (PJZ110 on Global 17) means 17's abl and engineering_cdt (bootloader
fastboot breaks), and it replaces a custom recovery. Installed through OPxFlasher, the update keeps the
phone's own abl / engineering_cdt in China-hardware mode and, inside AERA, AERA itself.

Rules, because every brick we've seen started with someone picking the wrong file:
- same model and the same region as the phone runs (CPH2653 Global is not CPH2653EEA EU);
- strictly newer than the installed build (never older: anti-rollback);
- the phone must be in Android, where its installed build can be read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from opx import catalog

# the profile's region names and the codes catalogs use, to one code
REGION_CODES = {
    "china": "CN", "cn": "CN",
    "global": "GLO", "glo": "GLO", "gl": "GLO",
    "eu": "EU", "eea": "EU", "europe": "EU",
    "india": "IN", "in": "IN",
    "na": "NA", "us": "NA", "north america": "NA",
}

_VERSION = re.compile(r"(?<!\d)(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,4})(?!\d)")
_SUFFIX = re.compile(r"\(([A-Z]{2}\d{2})\)")


class UpdateError(RuntimeError):
    pass


def region_code(text: str) -> str:
    return REGION_CODES.get((text or "").strip().lower(), "")


def parse_version(text: str) -> tuple[int, ...] | None:
    """'CPH2653_17.0.0.102(EX01)' -> (17, 0, 0, 102)."""
    m = _VERSION.search(text or "")
    return tuple(int(g) for g in m.groups()) if m else None


def suffix(text: str) -> str:
    """'CPH2653_17.0.0.102(EX01)' -> 'EX01' (the build's own region tag)."""
    m = _SUFFIX.search(text or "")
    return m.group(1) if m else ""


@dataclass
class Installed:
    model: str
    product: str
    region: str  # REGION_CODES value
    region_name: str
    display: str
    version: tuple[int, ...]
    tag: str  # EX01, CN01 ... ('' if the build doesn't show one)

    @property
    def version_text(self) -> str:
        return ".".join(map(str, self.version))


@dataclass
class Result:
    installed: Installed
    candidates: list[catalog.Release] = field(default_factory=list)  # same variant, newest first
    update: catalog.Release | None = None  # newer than installed (None: up to date)

    @property
    def latest(self) -> catalog.Release | None:
        return self.candidates[0] if self.candidates else None


def installed(props: dict[str, str], profile) -> Installed:
    """What the phone runs, from its Android props."""
    from opx import plan as pn

    if pn.is_recovery(props):
        raise UpdateError("The phone is in a recovery: start it in Android (USB debugging on), so OPxFlasher can "
                          "read the build it runs.")
    model = (props.get("ro.product.model") or "").strip().upper()
    product = (props.get("ro.product.name") or "").strip().upper()
    display = props.get("ro.build.display.id", "")
    version = parse_version(display) or parse_version(props.get("ro.build.version.ota", ""))
    if not model or version is None:
        raise UpdateError("Couldn't read the phone's model and installed build. Start it in Android with USB "
                          "debugging on.")
    name = ""
    if profile is not None and getattr(profile, "variants", None):
        name = profile.region_of(product) or profile.region_of(model)
    return Installed(model=model, product=product, region=region_code(name), region_name=name,
                     display=display, version=version, tag=suffix(display))


def same_variant(release: catalog.Release, inst: Installed) -> bool:
    if (release.model or "").strip().upper() != inst.model:
        return False
    rel_region = region_code(release.region)
    if inst.region and rel_region and rel_region != inst.region:
        return False
    rel_tag = suffix(release.version) or suffix(release.ota_version)
    if inst.tag and rel_tag and rel_tag != inst.tag:
        return False
    # nothing to tell the region by on either side: not the phone's variant for sure
    return bool((inst.region and rel_region) or (inst.tag and rel_tag))


def pick(releases: list[catalog.Release], inst: Installed) -> Result:
    """The phone's variant's builds, newest first, and the newest one that's newer than installed."""
    mine = [r for r in releases if same_variant(r, inst) and parse_version(r.version or r.ota_version)]
    mine.sort(key=lambda r: (parse_version(r.version or r.ota_version), r.build_timestamp or ""), reverse=True)
    newer = [r for r in mine if parse_version(r.version or r.ota_version) > inst.version]
    return Result(installed=inst, candidates=mine, update=newer[0] if newer else None)


def check(props: dict[str, str], profile, releases: list[catalog.Release] | None = None) -> Result:
    inst = installed(props, profile)
    if releases is None:
        releases = catalog.for_phone(inst.model)
    return pick(releases, inst)
