"""Device profiles: which partitions matter for a given phone.

Profiles are JSON files in ``opx/profiles``. A profile can inherit from
another; the generic OPlus profile is the fallback when nothing matches.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

MODES = ("network", "critical", "full")

# Partitions that hold the user's own data rather than the OS: apps, photos and
# files (userdata), the encryption data for them (metadata) and the Google
# account lock (frp). They are never backed up and never flashed, whatever a
# device profile says. A factory reset ("fastboot -w") still erases userdata
# and metadata; that is a wipe, not a flash.
USER_DATA_PARTITIONS = ("userdata", "metadata", "frp")


def is_user_data(partition: str) -> bool:
    return any(PartitionRule(p, False).matches(partition) for p in USER_DATA_PARTITIONS)

MODE_TEXT = {
    "network": "Network essentials (oplusstanvbk + my_region)",
    "critical": "Critical (network + persist, modem, ocdt, oplusreserve ...)",
    "full": "Full firmware (the whole OS, none of your personal data)",
}


@dataclass
class PartitionRule:
    name: str  # may contain * wildcards
    logical: bool

    def matches(self, candidate: str) -> bool:
        for slot in ("", "_a", "_b"):
            if fnmatch.fnmatchcase(candidate, self.name + slot):
                return True
        return False


@dataclass
class KnownIssue:
    match: dict[str, str]
    severity: str
    message: str
    blocks: list[str] = field(default_factory=list)  # e.g. ["fastbootd", "bootloader"]

    def applies(self, props: dict[str, str]) -> bool:
        return all(fnmatch.fnmatchcase(props.get(k, ""), v) for k, v in self.match.items())


@dataclass
class Profile:
    id: str
    name: str
    match: dict[str, list[str]]
    notes: str
    network: list[PartitionRule]
    critical: list[PartitionRule]
    full_exclude: list[str]
    never_flash: list[str]
    known_issues: list[KnownIssue] = field(default_factory=list)
    conditional: list[str] = field(default_factory=list)
    avb_images: list[str] = field(default_factory=list)
    variants: dict[str, str] = field(default_factory=dict)  # model number -> region name
    codenames: list[str] = field(default_factory=list)  # OTA codenames of this one phone (they differ by region)
    recovery_boards: list[str] = field(default_factory=list)  # names custom recoveries report (restore zip)
    keep_apps: list[str] = field(default_factory=list)  # packages debloat never removes ("pkg" or "prefix*")
    rollback_fuse: str = ""  # OS version (e.g. "16.0.3.501") from which installing an older build blows a fuse
    qcom_arb_images: list[str] = field(default_factory=list)
    qcom_arb_validated: bool = False
    # the bootloader's fastboot refuses firmware partitions (xbl, xbl_config, abl ...): write every
    # physical image from fastbootd instead (OnePlus 13, Nov 2026)
    firmware_in_fastbootd: bool = False
    # with firmware_in_fastbootd: the images the bootloader does write (OnePlus 13: boot, dtbo, modem,
    # vbmeta ..., as koaaN's Super Flasher does); every other physical image goes in from fastbootd
    bootloader_images: list[str] = field(default_factory=list)
    # China hardware (OnePlus 13 PJZ110, also when converted to Global): from this Android version on, the
    # ROM's own abl / engineering_cdt / recovery break fastboot on it, so these stay as the phone has them
    # (the last 16 ones) and fastbootd runs from the old recovery, before the new boot images go in
    cn_hardware_keep: list[str] = field(default_factory=list)
    cn_hardware_from_android: int = 0
    cn_hardware_note: str = ""  # said before a flash or build that uses it (not tested on this phone yet, say)
    # "Fix bootloader fastboot" has images that are confirmed for this very phone. Never true because another phone
    # has the same problem: its abl isn't this one's
    fastboot_fix: bool = False
    # a modem China hardware had better not take (opx.modemhold): "from" / "keep" builds, the "regions" that have
    # it, how its "sha256" starts, and when the Global "keep" build was "built" (ro.build.date.utc on a phone)
    modem_hold: dict[str, str] = field(default_factory=dict)
    # custom recoveries for this phone, as {"name": ..., "url": official download page}. OPxFlasher only links
    # to the page: the owner downloads it there and loads the file (see opx.customrec)
    custom_recoveries: list[dict[str, str]] = field(default_factory=list)

    def rules_for(self, mode: str) -> list[PartitionRule]:
        if mode == "network":
            return list(self.network)
        if mode == "critical":
            return list(self.network) + list(self.critical)
        raise ValueError(f"mode {mode!r} has no rule list (full mode uses the partition table)")

    def is_never_flash(self, partition: str) -> bool:
        if is_user_data(partition):
            return True
        return any(PartitionRule(p, False).matches(partition) for p in self.never_flash)

    def same_phone(self, a: str, b: str) -> bool:
        """Are two device codenames the same phone? Equal ones are; different ones only when this
        profile lists both (e.g. OnePlus 13: OP5D0DL1 China, OP5D55L1 EU / India)."""
        if a == b:
            return True
        known = {c.upper() for c in self.codenames}
        return bool(a and b and a.upper() in known and b.upper() in known)

    def is_variant(self, model: str) -> bool:
        return model.upper() in {m.upper() for m in self.variants}

    def region_of(self, model: str) -> str:
        """The variant's region. Products can add a region to the model (CPH2649IN, CPH2653EEA): the
        longest listed model or product it starts with decides (CPH2653EEA = EU, CPH2653 = Global)."""
        up = (model or "").upper()
        best = max((m for m in self.variants if up.startswith(m.upper())), key=len, default="")
        return self.variants.get(best, "") if best else ""

    def variant_name(self, model: str) -> str:
        """e.g. "OnePlus 13 China (PJZ110)"; falls back to the model number."""
        region = self.region_of(model)
        return f"{self.name} {region} ({model})" if region else model

    def phone_variant(self, facts: dict[str, str]) -> str:
        """The phone's variant from its product (tells EU from Global), else its model."""
        product, model = facts.get("product", ""), facts.get("model", "")
        return self.variant_name(product if self.region_of(product) else model)

    def is_conditional(self, partition: str) -> bool:
        return any(PartitionRule(p, False).matches(partition) for p in self.conditional)

    def issues_for(self, props: dict[str, str]) -> list[KnownIssue]:
        return [i for i in self.known_issues if i.applies(props)]

    def blocked_actions(self, props: dict[str, str]) -> set[str]:
        return {b for i in self.issues_for(props) for b in i.blocks}


GENERIC = "oplus-generic"
ISSUE_SEVERITIES = ("info", "warning", "danger")
BLOCKABLE = ("fastbootd", "bootloader")
KNOWN_KEYS = {"id", "name", "inherits", "match", "notes", "backup", "never_flash", "known_issues",
              "conditional", "avb_images", "variants", "codenames", "recovery_boards", "qcom_arb_images", "keep_apps", "rollback_fuse",
              "qcom_arb_validated", "firmware_in_fastbootd", "bootloader_images",
              "cn_hardware_keep", "cn_hardware_from_android", "cn_hardware_note", "fastboot_fix", "modem_hold", "custom_recoveries"}


class ProfileError(ValueError):
    pass


def user_profiles_dir() -> Path:
    """Profiles people add themselves (to try a new phone before it's in a release)."""
    from opx.tools import user_tools_dir

    return user_tools_dir().parent / "profiles"


def _builtin_ids() -> set[str]:
    folder = resources.files("opx.profiles")
    return {p.name[:-5] for p in folder.iterdir() if p.name.endswith(".json")}


def _read(profile_id: str) -> dict:
    if profile_id in _builtin_ids():  # built-in profiles can't be replaced by user files
        data = resources.files("opx.profiles").joinpath(f"{profile_id}.json").read_text("utf-8")
    else:
        f = user_profiles_dir() / f"{profile_id}.json"
        if not f.is_file():
            raise ProfileError(f"No profile called {profile_id!r}.")
        data = f.read_text("utf-8")
    return json.loads(data)


def _merge(base: dict, raw: dict) -> dict:
    merged = {**base, **raw}
    merged["backup"] = {**base.get("backup", {}), **raw.get("backup", {})}
    merged["known_issues"] = base.get("known_issues", []) + raw.get("known_issues", [])
    # A child can add never-flash partitions, never remove the parent's.
    merged["never_flash"] = list(dict.fromkeys(base.get("never_flash", []) + raw.get("never_flash", [])))
    merged["keep_apps"] = list(dict.fromkeys(base.get("keep_apps", []) + raw.get("keep_apps", [])))
    return merged


def _load_raw(profile_id: str) -> dict:
    raw = _read(profile_id)
    parent = raw.get("inherits")
    if parent:
        return _merge(_load_raw(parent), raw)
    return raw


def validate(raw: dict, builtin: bool = False) -> list[str]:
    """Problems with a profile's JSON (empty list = fine)."""
    errors = []
    unknown = set(raw) - KNOWN_KEYS
    if unknown:
        errors.append(f"unknown keys: {', '.join(sorted(unknown))}")
    pid = raw.get("id")
    if not isinstance(pid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", pid or ""):
        errors.append("id must be lower-case letters, digits and dashes (e.g. 'oneplus-12')")
    if not isinstance(raw.get("name"), str) or not raw.get("name"):
        errors.append("name is required (e.g. 'OnePlus 12')")
    if pid != GENERIC:
        if raw.get("inherits") != GENERIC:
            errors.append(f"device profiles must inherit from '{GENERIC}'")
        match = raw.get("match")
        if not isinstance(match, dict) or not match or not all(
                isinstance(k, str) and k.startswith("ro.") and isinstance(v, list) and v and all(isinstance(x, str) and x for x in v)
                for k, v in match.items()):
            errors.append("match must map ro.* properties to non-empty lists, e.g. "
                          '{"ro.product.model": ["CPH2581"]}')
    for name in raw.get("never_flash", []) + raw.get("conditional", []) + raw.get("avb_images", []) \
            + raw.get("qcom_arb_images", []):
        if not re.fullmatch(r"[A-Za-z0-9_.*-]{1,64}", str(name)):
            errors.append(f"bad partition name {name!r}")
    variants = raw.get("variants", {})
    if not isinstance(variants, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in variants.items()):
        errors.append("variants must map model numbers to region names")
    codenames = raw.get("codenames", [])
    if not isinstance(codenames, list) or not all(isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_.-]{2,40}", c)
                                                  for c in codenames):
        errors.append("codenames must be a list of device codenames (ro.product.device), e.g. [\"OP5D0DL1\"]")
    if codenames and pid == GENERIC:
        errors.append("codenames belong in a device profile, not the generic one")
    boards = raw.get("recovery_boards", [])
    if not isinstance(boards, list) or not all(isinstance(b, str) and b for b in boards):
        errors.append("recovery_boards must be a list of names")
    fuse = raw.get("rollback_fuse", "")
    if fuse and not (isinstance(fuse, str) and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", fuse)):
        errors.append('rollback_fuse must be an OS version like "16.0.3.501"')
    keep = raw.get("keep_apps", [])
    if not isinstance(keep, list) or not all(isinstance(k, str) and re.fullmatch(r"\*?[A-Za-z0-9_.]+\*?", k) for k in keep):
        errors.append("keep_apps must be a list of package names (pkg, prefix*, or *contains*)")
    for i, issue in enumerate(raw.get("known_issues", [])):
        if not isinstance(issue, dict) or not isinstance(issue.get("match"), dict) or not issue.get("message"):
            errors.append(f"known_issues[{i}] needs match and message")
            continue
        if issue.get("severity", "warning") not in ISSUE_SEVERITIES:
            errors.append(f"known_issues[{i}].severity must be one of {', '.join(ISSUE_SEVERITIES)}")
        if not set(issue.get("blocks", [])) <= set(BLOCKABLE):
            errors.append(f"known_issues[{i}].blocks may only contain {', '.join(BLOCKABLE)}")
    for key in ("firmware_in_fastbootd", "fastboot_fix"):
        if key in raw and not isinstance(raw[key], bool):
            errors.append(f"{key} must be true or false")
    hold = raw.get("modem_hold")
    if hold is not None and not (isinstance(hold, dict) and hold and all(isinstance(v, str) for v in hold.values())
                                 and {"from", "keep"} <= set(hold) <= {"from", "keep", "regions", "sha256", "built"}):
        errors.append('modem_hold needs "from" and "keep" builds, like {"from": "17.0.2.300", "keep": "17.0.1.202"}')
    if raw.get("fastboot_fix") and not builtin:
        errors.append("fastboot_fix can only be set in a built-in profile: a wrong abl can't be repaired")
    if raw.get("qcom_arb_validated") and not builtin:
        errors.append("qcom_arb_validated can only be set in a built-in profile, after checking real firmware")
    return errors


def check_file(path: Path) -> list[str]:
    try:
        raw = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError) as e:
        return [f"can't read it as JSON: {e}"]
    if not isinstance(raw, dict):
        return ["the file must contain one JSON object"]
    errors = validate(raw)
    if not errors:
        try:
            load_raw_profile(raw)
        except (ProfileError, TypeError, KeyError) as e:
            errors.append(str(e))
    return errors


def load_raw_profile(raw: dict) -> Profile:
    """Build a Profile from a dict (with inheritance), for checking a file before installing it."""
    parent = raw.get("inherits")
    return _build(_merge(_load_raw(parent), raw) if parent else raw)


def load(profile_id: str) -> Profile:
    return _build(_load_raw(profile_id))


def _build(raw: dict) -> Profile:
    backup = raw.get("backup", {})
    return Profile(
        id=raw["id"],
        name=raw["name"],
        match=raw.get("match", {}),
        notes=raw.get("notes", ""),
        network=[PartitionRule(**r) for r in backup.get("network", [])],
        critical=[PartitionRule(**r) for r in backup.get("critical", [])],
        full_exclude=backup.get("full_exclude", ["userdata"]),
        never_flash=raw.get("never_flash", []),
        known_issues=[KnownIssue(**i) for i in raw.get("known_issues", [])],
        conditional=raw.get("conditional", []),
        avb_images=raw.get("avb_images", ["vbmeta"]),
        variants=raw.get("variants", {}),
        codenames=raw.get("codenames", []) if raw.get("id") != GENERIC else [],
        recovery_boards=raw.get("recovery_boards", []),
        keep_apps=raw.get("keep_apps", []),
        rollback_fuse=raw.get("rollback_fuse", ""),
        qcom_arb_images=raw.get("qcom_arb_images", []),
        qcom_arb_validated=bool(raw.get("qcom_arb_validated", False)),
        firmware_in_fastbootd=bool(raw.get("firmware_in_fastbootd", False)),
        bootloader_images=list(raw.get("bootloader_images", [])),
        cn_hardware_keep=list(raw.get("cn_hardware_keep", [])),
        cn_hardware_from_android=int(raw.get("cn_hardware_from_android", 0) or 0),
        cn_hardware_note=str(raw.get("cn_hardware_note", "")),
        fastboot_fix=bool(raw.get("fastboot_fix", False)),
        modem_hold=dict(raw.get("modem_hold") or {}),
        custom_recoveries=[{"name": str(r["name"]), "url": str(r["url"])} for r in raw.get("custom_recoveries", [])
                           if isinstance(r, dict) and r.get("name") and str(r.get("url", "")).startswith("https://")],
    )


def all_profile_ids() -> list[str]:
    """Built-in profiles, then valid user profiles (user files never replace built-ins)."""
    ids = sorted(_builtin_ids())
    folder = user_profiles_dir()
    if folder.is_dir():
        for f in sorted(folder.glob("*.json")):
            if f.stem in ids:
                continue
            try:
                raw = json.loads(f.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(raw, dict) and raw.get("id") == f.stem and not validate(raw):
                ids.append(f.stem)
    return ids


def detect(props: dict[str, str]) -> Profile:
    for pid in all_profile_ids():
        if pid == "oplus-generic":
            continue
        prof = load(pid)
        if prof.match and all(props.get(k, "") in v for k, v in prof.match.items()):
            return prof
    # a custom recovery (AERA reports the model "OnePlus 13" and the product "ossi") still names the board
    for key in ("ro.product.vendor.device", "ro.build.product", "ro.product.device", "ro.product.odm.device",
                "ro.product.board"):
        board = props.get(key, "")
        if board and board.lower() not in ("ossi", "qssi", "mssi"):
            prof = for_board(board)
            if prof.id != GENERIC:
                return prof
    return load("oplus-generic")


def for_board(board: str) -> Profile:
    """The profile for the name a bootloader (getvar product) or a custom recovery reports, e.g.
    "dodge" for the OnePlus 13: its recovery boards, OTA codenames or ro.product.device values."""
    b = (board or "").strip().lower()
    if not b:
        return load(GENERIC)
    for pid in all_profile_ids():
        if pid == GENERIC:
            continue
        prof = load(pid)
        names = {*prof.recovery_boards, *prof.codenames, *prof.match.get("ro.product.device", [])}
        if b in {n.lower() for n in names}:
            return prof
    return load(GENERIC)


def for_product(product: str) -> Profile:
    """The profile for a ROM's product. OTA products often add a region to the model (CPH2649IN,
    CPH2653EEA): when the exact model isn't listed, the longest model number it starts with decides."""
    if not product:
        return load("oplus-generic")
    prof = detect({"ro.product.model": product})
    if prof.id != "oplus-generic":
        return prof
    up, best = product.upper(), ("", None)
    for pid in all_profile_ids():
        if pid == "oplus-generic":
            continue
        cand = load(pid)
        for model in cand.variants or {}:
            if up.startswith(model.upper()) and len(model) > len(best[0]):
                best = (model, cand)
    return best[1] or prof
