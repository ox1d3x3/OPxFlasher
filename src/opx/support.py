"""Everyday helpers: phone dashboard facts, log export, update check.

Nothing here runs in the background or sends anything on its own: the log is
saved where the user chooses (serial numbers masked), and the update check
asks GitHub's public releases list only when the user clicks it.
"""

from __future__ import annotations

import json
import platform
import re
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from opx import __version__, apphistory

RELEASES_API = "https://api.github.com/repos/ox1d3x3/OPxFlasher/releases?per_page=20"
RELEASES_PAGE = "https://github.com/ox1d3x3/OPxFlasher/releases"


# --- dashboard ------------------------------------------------------------------


def fastboot_info(serial: str, retries: int = 4, delay: float = 1.5) -> dict[str, str]:
    """What the bootloader / fastbootd tells about the phone (read-only getvars)."""
    import time

    from opx import profile as profiles
    from opx.fastboot import Fastboot
    from opx.tools import Tool

    fb = Fastboot(Tool("fastboot", serial=serial), profiles.load("oplus-generic"))
    info: dict[str, str] = {}
    # a bootloader that has just come up (or a slow USB link) can leave the first questions
    # unanswered: ask again, a few times, for what's still missing
    for attempt in range(retries):
        for key in ("product", "current-slot", "unlocked", "is-userspace", "version-bootloader", "secure"):
            if info.get(key):
                continue
            try:
                info[key] = fb.getvar(key) or ""
            except Exception:  # noqa: BLE001  a getvar the phone doesn't know is just left out
                info[key] = ""
        if info.get("product") and info.get("unlocked"):
            break
        if attempt + 1 < retries:
            time.sleep(delay)
    if not info.get("product"):
        # for the log: what the phone (or the fastboot program) actually said
        try:
            res = fb.tool.run("getvar", "product", timeout=20)
            raw = " | ".join(ln.strip() for ln in (res.stderr + "\n" + res.stdout).splitlines() if ln.strip())
            info["_raw"] = f"{' '.join(fb.tool.argv('getvar', 'product'))} -> exit {res.returncode}: {raw[:300]}"
        except Exception as e:  # noqa: BLE001
            info["_raw"] = f"getvar product failed: {e}"
    return info


def fastboot_panel(info: dict[str, str], last_props: dict[str, str] | None = None) -> dict[str, str]:
    """Phone-panel texts for a phone in fastboot. Model and build come from the last time the phone
    was connected in Android (same serial), marked as such; the bootloader can't tell them."""
    from opx import backup as bk
    from opx import profile as profiles

    out = {}
    if last_props:
        facts = bk.device_facts(last_props)
        prof = profiles.detect(last_props)
        for key in ("model", "build", "android", "security_patch"):
            if facts.get(key):
                out[key] = facts[key] + (" (last seen in Android)" if key == "build" else "")
        out["variant"] = prof.phone_variant(facts) or "-"
        out["profile"] = prof.name
    elif info.get("product"):
        out["model"] = f"board '{info['product']}'"
    slot = info.get("current-slot", "")
    if slot:
        out["slot_suffix"] = "_" + slot.lstrip("_")
    out["bootloader"] = {"yes": "Unlocked", "no": "Locked"}.get(info.get("unlocked", ""), "Unknown")
    out["access"] = "fastbootd (Android's userspace fastboot)" if info.get("is-userspace") == "yes" else "bootloader"
    return out


@dataclass
class BackupInfo:
    folder: Path
    mode: str
    created: str
    finished: bool


def find_backups(root: Path, serial: str) -> list[BackupInfo]:
    """This phone's backups under `root` (one level deep), newest first."""
    out = []
    root = Path(root)
    if not serial or not root.is_dir():
        return out
    for manifest in root.glob("*/manifest.json"):
        try:
            data = json.loads(manifest.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("device", {}).get("serial") != serial:
            continue
        out.append(BackupInfo(manifest.parent, data.get("mode", "?"), data.get("created_utc", ""),
                              bool(data.get("finished"))))
    return sorted(out, key=lambda b: b.created, reverse=True)


def last_backup_text(backups: list[BackupInfo]) -> str:
    done = [b for b in backups if b.finished]
    if not done:
        return "None yet: make one before flashing"
    b = done[0]
    names = {"network": "Network", "critical": "Critical", "full": "Full"}
    return f"{names.get(b.mode, b.mode)}, {b.created[:16].replace('T', ' ')}"


# --- log export -----------------------------------------------------------------


def mask(text: str, serials: list[str]) -> str:
    """Hide serial numbers: keep the first and last 2 characters."""
    for s in sorted({s for s in serials if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(s, s[:2] + "*" * (len(s) - 4) + s[-2:])
    return text


# What Android's log lets slip about its owner. Android hides most of it itself, but not everywhere.
_SSID = re.compile(r"""\b\w*ssid\w*\s*[:=]\s*(["'])((?:(?!\1)[^\n]){1,32})\1""", re.I)
# not "0@com.google.android.gm": that's an app, its name the other way round
_EMAIL = re.compile(r"[\w.+-]{1,64}@(?!(?:com|net|org|android|vendor)\.)[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,12}\b")
_MAC = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![\w:])")
_IPV6 = re.compile(r"(?<![\w:])[23][0-9A-Fa-f]{3}(?::[0-9A-Fa-f]{0,4}){3,7}(?![\w:])")
_LONG = re.compile(r"(?<![\w.])\d{15,20}(?![\w.])")
_PHONE = re.compile(r"(?<![\w+])\+\d{9,14}(?!\w)")


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c) * (1 + i % 2)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def scrub(text: str, serials: list[str], networks: list[str] | None = None) -> str:
    """mask(), and also Wi-Fi names, e-mail and hardware addresses, phone numbers, IMEI, SIM card and subscriber
    numbers. `networks`: the SIMs' operators as digits (50503), which a subscriber number starts with."""
    text = mask(text, serials)
    names = {m[2].strip() for m in _SSID.finditer(text)} - {"", "<unknown ssid>"}
    text = _SSID.sub(lambda m: m[0].replace(m[2], "<Wi-Fi name>"), text)
    for name in sorted((n for n in names if len(n) >= 5), key=len, reverse=True):  # elsewhere it has no label
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "<Wi-Fi name>", text)
    starts = tuple(n for n in networks or [] if re.fullmatch(r"\d{5,6}", n))

    def number(m: re.Match) -> str:
        n = m[0]
        sim = n.startswith("89") and len(n) >= 18
        device = len(n) == 15 and (_luhn(n) or bool(starts) and n.startswith(starts))
        return "<number>" if sim or device else n

    text = _LONG.sub(number, _PHONE.sub("<phone number>", text))
    return _IPV6.sub("<address>", _MAC.sub("<address>", _EMAIL.sub("<e-mail>", text)))


def operators(props: dict[str, str]) -> list[str]:
    return [n.strip() for key in ("gsm.sim.operator.numeric", "gsm.operator.numeric")
            for n in props.get(key, "").split(",") if n.strip()]


def hide_home(text: str) -> str:
    """The user's name on this PC is in every path below the home folder."""
    home = str(Path.home())
    if len(home) < 4:
        return text
    for form in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
        text = text.replace(form, "~")
    return text


def export_log(dest: Path, log_text: str, facts: dict[str, str] | None = None,
               serials: list[str] | None = None, journals: list[Path] | None = None,
               terminal: str = "", report: str = "", networks: list[str] | None = None,
               history: str = "", own_apps: list[str] | None = None) -> Path:
    """Write a support zip: app log, phone facts, the last phone report, the debloat history
    and recent journals, without what's private."""

    def clean(text: str) -> str:
        return apphistory.hide(hide_home(scrub(text, serials, networks)), own_apps or [])

    facts = dict(facts or {})
    serials = list(serials or []) + [facts.get("serial", "")]
    info = {
        "opxflasher": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "phone": facts,
    }
    try:
        from PySide6 import __version__ as qt

        info["pyside6"] = qt
    except ImportError:
        pass
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("about.json", clean(json.dumps(info, indent=2)))
        zf.writestr("log.txt", clean(log_text))
        if terminal:  # the commands that ran, with their output
            zf.writestr("terminal.txt", clean(terminal))
        if report:
            zf.writestr("phone-report.txt", clean(report))
        if history:  # also what an AI did, which the window never saw
            zf.writestr("debloat-history.txt", clean(history))
        for j in journals or []:
            try:
                zf.writestr(f"journals/{j.parent.name}-{j.name}", clean(j.read_text("utf-8")))
            except OSError:
                continue
    return dest


# --- update check ---------------------------------------------------------------


def parse_version(tag: str) -> tuple:
    """'v0.7.0-rc.6' -> (0, 7, 0, 0, 6); a final '0.7.0' sorts after its candidates."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?$", tag.strip())
    if not m:
        return ()
    major, minor, patch, rc = m.groups()
    return (int(major), int(minor), int(patch), 0 if rc else 1, int(rc or 0))


@dataclass
class Update:
    tag: str
    url: str
    prerelease: bool


def check_for_update(current: str = __version__, include_candidates: bool = True,
                     opener=None) -> Update | None:
    """The newest release newer than `current`, or None. Raises OSError when offline."""
    opener = opener or urllib.request.urlopen
    req = urllib.request.Request(RELEASES_API, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"OPxFlasher/{__version__}",
    })
    try:
        with opener(req, timeout=15) as resp:
            releases = json.loads(resp.read())
    except (urllib.error.URLError, ValueError) as e:
        raise OSError(f"Couldn't reach GitHub: {e}") from e
    mine = parse_version(current)
    best = None
    for r in releases:
        if r.get("draft") or (r.get("prerelease") and not include_candidates):
            continue
        v = parse_version(r.get("tag_name", ""))
        if v and v > mine and (best is None or v > parse_version(best.tag)):
            best = Update(r["tag_name"], r.get("html_url") or RELEASES_PAGE, bool(r.get("prerelease")))
    return best
