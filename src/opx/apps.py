"""Debloat: remove system apps for your user, and put them back.

Uses ``pm uninstall -k --user 0`` (the app stays on the system partition, it's
just removed for you) and ``cmd package install-existing --user 0`` to bring it
back. No root needed, nothing on the system partition changes, and a factory
reset brings everything back. Every removal is written to an undo list for
this phone so "Restore all" can undo it.

Apps the phone can't run without (system UI, settings, the phone app, the
package installer, ...) are never removed; a device profile can add more
with "keep_apps".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from opx import apphistory, debloatlists, safefile
from opx.tools import Tool

PKG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")

# Removing any of these can stop the phone booting to a usable screen.
KEEP = {
    "android",
    "com.android.systemui",
    "com.android.settings",
    "com.android.phone",
    "com.android.shell",
    "com.android.server.telecom",
    "com.android.packageinstaller",
    "com.google.android.packageinstaller",
    "com.android.permissioncontroller",
    "com.google.android.permissioncontroller",
    "com.android.externalstorage",
    "com.android.inputdevices",
    "com.android.keychain",
    "com.android.location.fused",
    "com.android.se",
    "com.android.bluetooth",
    "com.android.nfc",
    "com.android.ons",
    "com.android.wallpaperbackup",
    "com.android.localtransport",
    "com.android.dynsystem",
    "com.android.devicelock",
}
KEEP_PREFIXES = (
    "com.android.providers.",
    "com.android.networkstack",
    "com.google.android.networkstack",
    "com.android.wifi.",
    "com.google.android.wifi.",
    "com.android.ims",
    "com.android.carrierconfig",
    "com.android.connectivity.",
    "com.google.android.connectivity.",
    "com.android.modulemetadata",
    "com.android.mtp",
)


class AppError(RuntimeError):
    pass


@dataclass
class App:
    package: str
    removed: bool      # removed for this user
    disabled: bool
    keep: str = ""     # why it can't be removed ("" = can be)
    location: str = ""  # where the APK lives: system, product, vendor, odm, my_*, data (user app)
    user_app: bool = False  # installed by the user (Play Store etc.), not part of the ROM
    suspended: bool = False  # paused: still there, but it can't be opened or run (the last way remove() has)

    @property
    def gone(self) -> bool:
        """Not in use any more, whichever way it was removed."""
        return self.removed or self.disabled or self.suspended


def check_package(name: str) -> str:
    if not (name == "android" or PKG_RE.match(name)) or len(name) > 255:
        raise AppError(f"Not a package name: {name!r}")
    return name


def keep_reason(package: str, extra_keep: list[str] | None = None) -> str:
    if package in KEEP or package.startswith(KEEP_PREFIXES):
        return "Needed by Android"
    for pattern in extra_keep or []:
        if pattern.startswith("*") and pattern.endswith("*") and len(pattern) > 2:
            hit = pattern[1:-1] in package
        elif pattern.startswith("*"):
            hit = package.endswith(pattern[1:])
        elif pattern.endswith("*"):
            hit = package.startswith(pattern[:-1])
        else:
            hit = package == pattern
        if hit:
            return "Needed by this phone (device profile)"
    return "On the protected list" if debloatlists.is_protected(package) else ""


def _packages(adb: Tool, flags: str) -> set[str]:
    res = adb.run("shell", f"pm list packages {flags}".strip(), timeout=60)
    if not res.ok:
        raise AppError(f"Couldn't list apps: {(res.stderr or res.stdout).strip()}")
    out = set()
    for line in res.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            name = line[len("package:"):]
            if name == "android" or PKG_RE.match(name):
                out.add(name)
    return out


def _paths(adb: Tool, flags: str) -> dict[str, str]:
    """package -> APK path, from `pm list packages -f` ("package:/system/app/X/X.apk=com.x")."""
    res = adb.run("shell", f"pm list packages -f {flags}".strip(), timeout=60)
    if not res.ok:
        raise AppError(f"Couldn't list apps: {(res.stderr or res.stdout).strip()}")
    out = {}
    for line in res.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:") and "=" in line:
            path, name = line[len("package:"):].rsplit("=", 1)
            if name == "android" or PKG_RE.match(name):
                out[name] = path
    return out


def location_of(path: str) -> str:
    parts = [p for p in path.split("/") if p]
    if not parts:
        return ""
    if parts[0] == "data":
        return "data"
    if parts[0] == "system" and len(parts) > 1 and parts[1] in ("product", "system_ext", "vendor"):
        return parts[1]
    return parts[0]


# what an app can be right now that the phone can't do without: removing it leaves no keyboard, no home screen ...
_IN_USE = {"KEYBOARD": "your keyboard", "HOME": "your home screen", "DIALER": "your phone app",
           "SMS": "your messages app"}


def default_apps(adb: Tool) -> dict[str, str]:
    """package -> "your keyboard", "your home screen", "your browser" ... for the apps in use as that now.
    Empty when the phone doesn't say (Android 9 and older have no roles)."""
    res = adb.run("shell", "echo KEYBOARD $(settings get secure default_input_method 2>/dev/null); "
                           "for r in HOME DIALER SMS BROWSER; do echo $r $(cmd role get-role-holders "
                           "android.app.role.$r 2>/dev/null); done", timeout=30)
    out: dict[str, str] = {}
    for line in res.stdout.splitlines():
        kind, _, rest = line.strip().partition(" ")
        what = {**_IN_USE, "BROWSER": "your browser"}.get(kind)
        for name in re.split(r"[;\s]+", rest) if what else []:
            name = name.split("/", 1)[0]
            if PKG_RE.match(name):
                out.setdefault(name, what)
    return out


def _lock_in_use(apps: list[App], adb: Tool) -> list[App]:
    used = default_apps(adb)
    for a in apps:
        if not a.keep and used.get(a.package) in _IN_USE.values():
            a.keep = f"It's {used[a.package]}: choose another one first"
    return apps


def android_uid_apps(adb: Tool) -> set[str]:
    """Apps that run as one of Android's own users (system, phone ...), not as an ordinary app."""
    res = adb.run("shell", "pm list packages -U", timeout=60)
    found = re.findall(r"^package:(\S+) uid:(\d+)", res.stdout, re.M)
    return {p for p, uid in found if int(uid) % 100000 < 10000}


def suspended_apps(adb: Tool) -> set[str]:
    """Apps that are paused for user 0; `pm list packages` shows them like any other."""
    res = adb.run("shell", "dumpsys package packages | grep -E '^ *Package \\[|^ *User 0:'", timeout=60)
    out, name = set(), ""
    for line in res.stdout.splitlines():
        if m := re.match(r"\s*Package \[([^\]]+)\]", line):
            name = m[1]
        elif name and re.search(r"\bsuspended=true\b", line):
            out.add(name)
    return out


def came_back(adb: Tool, serial: str) -> list[str]:
    """On the list of removed apps, but in use again on the phone: put back by a reset, an update, OP Debloater ..."""
    ours = removed_by_us(serial)
    if not ours:
        return []
    active = _packages(adb, "-e") - suspended_apps(adb)
    return [p for p in ours if p in active]


def scan_apps(adb: Tool, extra_keep: list[str] | None = None, include_user: bool = True) -> list[App]:
    """Every app on the phone with where it lives and whether it may be removed. Works without root:
    `pm` runs as the shell user; removing is per user (`pm uninstall -k --user 0`) and reversible."""
    system = _paths(adb, "-s -u")
    installed = _packages(adb, "-s")
    disabled = _packages(adb, "-s -d")
    apps = [App(p, p not in installed, p in disabled, keep_reason(p, extra_keep), location_of(path))
            for p, path in sorted(system.items())]
    if include_user:
        user = _paths(adb, "-3")
        apps += [App(p, False, False, "", location_of(path) or "data", True)
                 for p, path in sorted(user.items()) if p not in system]
    paused = suspended_apps(adb)
    for a in apps:
        a.suspended = a.package in paused
    return _lock_in_use(apps, adb)


def list_system_apps(adb: Tool, extra_keep: list[str] | None = None) -> list[App]:
    installed = _packages(adb, "-s")
    everything = _packages(adb, "-s -u")
    disabled = _packages(adb, "-s -d")
    return _lock_in_use([App(p, p not in installed, p in disabled, keep_reason(p, extra_keep))
                         for p in sorted(everything | installed)], adb)


# --- undo list ----------------------------------------------------------------


def undo_dir() -> Path:
    from opx.tools import user_tools_dir

    return user_tools_dir().parent / "debloat"


def _undo_file(serial: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in serial) or "unknown"
    return undo_dir() / f"{safe}.json"


def removed_by_us(serial: str) -> list[str]:
    try:
        data = json.loads(_undo_file(serial).read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return [e["package"] for e in data.get("removed", []) if isinstance(e, dict) and "package" in e]


def _save_undo(serial: str, packages: list[str]) -> None:
    f = _undo_file(serial)
    f.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    old, data = {}, {}
    try:
        data = json.loads(f.read_text("utf-8"))
        old = {e["package"]: e for e in data.get("removed", [])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        data = {}
    entries = [old.get(p) or {"package": p, "when": now} for p in packages]
    data = dict(data) if isinstance(data, dict) else {}
    data.update(serial=serial, removed=entries)  # keeps the recorded runs
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    safefile.move(tmp, f)


# --- remove / restore -------------------------------------------------------------


def _pm(adb: Tool, cmd: str) -> str:
    res = adb.run("shell", cmd, timeout=60)
    return (res.stdout + res.stderr).strip()


_system: dict[str, set[str]] = {}  # serial -> the apps that belong to its system


def _is_own(adb: Tool, serial: str, package: str) -> bool:
    """Installed by the owner, not part of the system. When the phone doesn't say: yes, so it's not named in a log."""
    if not _system.get(serial):
        try:
            _system[serial] = _packages(adb, "-s -u")
        except Exception:  # noqa: BLE001 (only for the history)
            return True
    return package not in _system[serial]


def remove(adb: Tool, serial: str, package: str, extra_keep: list[str] | None = None, by: str = "") -> str:
    """Remove an app for user 0 (see _remove) and note it in this phone's history. `by`: who asked for it."""
    own = _is_own(adb, serial, check_package(package))
    try:
        method = _remove(adb, serial, package, extra_keep)
    except AppError as e:
        apphistory.note(serial, "failed", package, f"removing: {e}", by, own)
        raise
    apphistory.note(serial, "removed", package, method, by, own)
    return method


def restore(adb: Tool, serial: str, package: str, by: str = "") -> None:
    """Put an app back for user 0, whichever way it was removed, and note it in this phone's history."""
    own = _is_own(adb, serial, check_package(package))
    try:
        _restore(adb, serial, package)
    except AppError as e:
        apphistory.note(serial, "failed", package, f"putting back: {e}", by, own)
        raise
    apphistory.note(serial, "restored", package, "", by, own)


def _remove(adb: Tool, serial: str, package: str, extra_keep: list[str] | None = None) -> str:
    """Remove an app for user 0, the way OP Debloater does: uninstall (keeping its data), and when ColorOS
    refuses that for a system app, disable it, and when that's refused too, suspend it. Returns the method
    ("uninstalled", "disabled" or "suspended"). All three are undone by restore()."""
    check_package(package)
    why = keep_reason(package, extra_keep)
    if why:
        raise AppError(f"{package} can't be removed: {why.lower()}.")
    out = _pm(adb, f"pm uninstall -k --user 0 {package}")
    if "Success" in out:
        method = "uninstalled"
    elif "not installed for 0" in out or "Unknown package" in out:
        raise AppError(f"{package}: not installed")
    else:
        refused = out.splitlines()[0] if out else "uninstall refused"
        if "new state: disabled" in _pm(adb, f"pm disable-user --user 0 {package}"):
            method = "disabled"
        elif "suspended state: true" in _pm(adb, f"cmd package suspend --user 0 {package}"):
            method = "suspended"
        else:
            raise AppError(f"{package}: {refused} (disable and suspend refused too)")
    done = removed_by_us(serial)
    if package not in done:
        _save_undo(serial, done + [package])
    return method


def _restore(adb: Tool, serial: str, package: str) -> None:
    """Put an app back for user 0, whichever way it was removed (uninstalled, disabled or suspended)."""
    check_package(package)
    out = _pm(adb, f"cmd package install-existing --user 0 {package}")
    if "doesn't exist" in out or "Unknown package" in out:
        raise AppError(f"{package}: {out}")
    _pm(adb, f"pm enable --user 0 {package}")
    _pm(adb, f"cmd package unsuspend --user 0 {package}")
    listed = _pm(adb, f"pm list packages -e --user 0 {package}")
    if f"package:{package}" not in listed.split():
        raise AppError(f"{package}: {out or 'restore failed'}")
    _save_undo(serial, [p for p in removed_by_us(serial) if p != package])


def recommended(built_in: debloatlists.BuiltinList) -> list[Recommendation]:
    """A built-in list the way an imported one looks. The apps to be careful with are there, but not ticked."""
    return [Recommendation(e.package, "aggressive" if e.careful else "safe", f"{e.name}: {e.what}")
            for e in built_in.entries]


def read_list(path: Path) -> list[str]:
    """A shared debloat list: one package per line, '#' starts a comment."""
    out = []
    for raw in Path(path).read_text("utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            out.append(check_package(line))
    return list(dict.fromkeys(out))


def write_list(path: Path, packages: list[str], title: str = "") -> Path:
    head = f"# {title}\n" if title else ""
    Path(path).write_text(head + "# OPxFlasher debloat list: one package per line\n"
                          + "".join(p + "\n" for p in packages), "utf-8")
    return Path(path)


# --- AI-assisted lists: export the phone's apps, import recommendations ------------------------

LEVELS = ("safe", "recommended", "aggressive", "keep")
DEFAULT_LEVELS = ("safe", "recommended")  # ticked after import; aggressive is the owner's choice

AI_PROMPT = """You are helping me debloat my Android phone ({model}, {build}, Android {android}).
The attached JSON (format "opxflasher-apps") lists every app on it: package, where it lives
(system / product / vendor / my_* = part of the ROM, data = installed by me), its state, and
"protected": true for apps OPxFlasher will never remove (don't suggest those).

Apps are removed only for my user (`pm uninstall -k --user 0`): reversible, nothing on the system
partition changes. Still, removing the wrong app can break calls, the camera, notifications,
updates or banking apps.

Reply with JSON only, in exactly this format (one entry per app you have an opinion on):

{{"format": "opxflasher-recommendations", "version": 1, "phone": "{model}",
  "packages": [
    {{"package": "com.example.app", "level": "safe", "reason": "what it is, why it can go"}}
  ]}}

level is one of:
- "safe": bloat or ads nobody needs; removing it breaks nothing
- "recommended": rarely used; removing it is fine for most people
- "aggressive": works, but some people use it (say what stops working)
- "keep": needed, or removing it breaks something (say what)
Only use package names from the list. When unsure, use "keep"."""


def inventory(apps: list[App], props: dict[str, str], rooted: bool) -> dict:
    """What `Export for AI` saves: the phone and its apps. No serial number, accounts or user data."""
    return {
        "format": "opxflasher-apps", "version": 1,
        "phone": {"model": props.get("ro.product.model", ""), "build": props.get("ro.build.display.id", ""),
                  "android": props.get("ro.build.version.release", ""), "rooted": rooted},
        "apps": [{"package": a.package, "location": a.location or ("data" if a.user_app else ""),
                  "user_app": a.user_app,
                  "state": "removed" if a.removed else "disabled" if a.disabled else "installed",
                  "protected": bool(a.keep), **({"why_protected": a.keep} if a.keep else {})}
                 for a in apps],
    }


def ai_prompt(props: dict[str, str]) -> str:
    return AI_PROMPT.format(model=props.get("ro.product.model", "phone") or "phone",
                            build=props.get("ro.build.display.id", "") or "?",
                            android=props.get("ro.build.version.release", "") or "?")


@dataclass
class Recommendation:
    package: str
    level: str = "recommended"
    reason: str = ""


def read_recommendations(path: Path) -> list[Recommendation]:
    """An AI's (or anyone's) answer: the JSON format from AI_PROMPT, a plain list of entries, or a
    text list (one package per line, like a debloat list). Package names are checked; nothing runs."""
    text = Path(path).read_text("utf-8-sig")
    stripped = text.strip()
    if stripped.startswith("```"):  # pasted straight from a chat
        stripped = stripped.strip("`")
        stripped = stripped[stripped.find("\n") + 1:] if "\n" in stripped else stripped
    if stripped.startswith(("{", "[")):
        try:
            data = json.loads(stripped)
        except ValueError as e:
            raise AppError(f"Not valid JSON: {e}") from e
        entries = data.get("packages", []) if isinstance(data, dict) else data
        if not isinstance(entries, list):
            raise AppError("No \"packages\" list in that file.")
        out: dict[str, Recommendation] = {}
        for e in entries:
            if isinstance(e, str):
                e = {"package": e}
            if not isinstance(e, dict) or "package" not in e:
                continue
            name = check_package(str(e["package"]).strip())
            level = str(e.get("level", "recommended")).strip().lower()
            if level not in LEVELS:
                level = "keep"  # an answer we can't read is never a reason to remove something
            out[name] = Recommendation(name, level, str(e.get("reason", ""))[:500])
        return list(out.values())
    return [Recommendation(p) for p in read_list(Path(path))]


@dataclass
class Planned:
    package: str
    level: str
    reason: str
    status: str  # "remove", "protected", "not installed", "already removed", "keep"
    note: str = ""

    @property
    def removable(self) -> bool:
        return self.status == "remove"


def plan_recommendations(recs: list[Recommendation], apps: list[App]) -> list[Planned]:
    """Match recommendations against the phone. Protected apps are refused whatever the list says."""
    known = {a.package: a for a in apps}
    out = []
    for r in recs:
        a = known.get(r.package)
        if a is None:
            out.append(Planned(r.package, r.level, r.reason, "not installed", "not on this phone"))
        elif a.keep:
            out.append(Planned(r.package, r.level, r.reason, "protected", a.keep))
        elif a.removed:
            out.append(Planned(r.package, r.level, r.reason, "already removed"))
        elif r.level == "keep":
            out.append(Planned(r.package, r.level, r.reason, "keep"))
        else:
            out.append(Planned(r.package, r.level, r.reason, "remove"))
    order = {lv: i for i, lv in enumerate(LEVELS)}
    return sorted(out, key=lambda p: (not p.removable, order.get(p.level, 9), p.package))


# --- restore points: every debloat run is recorded, so it can be undone as a whole --------------


def record_run(serial: str, packages: list[str], source: str = "", run_id: str = "") -> None:
    """Remember what was removed together. With a run_id, a run that was done in parts stays one run."""
    if not packages:
        return
    f = _undo_file(serial)
    try:
        data = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        data = {"serial": serial, "removed": []}
    runs = data.get("runs") if isinstance(data.get("runs"), list) else []
    if run_id and runs and runs[-1].get("id") == run_id:
        runs[-1]["packages"] += [p for p in packages if p not in runs[-1]["packages"]]
    else:
        runs.append({"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": source,
                     "packages": packages, **({"id": run_id} if run_id else {})})
    data["runs"] = runs[-50:]
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    safefile.move(tmp, f)


def runs(serial: str) -> list[dict]:
    try:
        data = json.loads(_undo_file(serial).read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data.get("runs", []) if isinstance(r, dict) and isinstance(r.get("packages"), list)]


def apply(adb: Tool, serial: str, packages: list[str], extra_keep: list[str] | None = None,
          source: str = "") -> tuple[list[str], list[str]]:
    """Remove these apps for user 0 and record the run. Returns (removed, problems)."""
    done, problems = [], []
    for p in packages:
        try:
            remove(adb, serial, p, extra_keep, source)
            done.append(p)
        except AppError as e:
            problems.append(str(e))
    record_run(serial, done, source)
    return done, problems


# --- OP Debloater (Ox1d3x3's root module, github.com/ox1d3x3/op-debloat) -------------------------
# Rooted phones can hand a list to the module instead: it removes systemlessly with its own state, keeps
# APK backups of user apps, re-applies after OTAs and has a boot-loop guard. Its import format is a JSON
# file {"format": "op-debloat", "schema": 1, ..., "packages": [...]} or a .list (one package per line).

OP_DEBLOAT_MODULE = "debloater_systemless_x1"
OP_DEBLOAT_DIR = "/sdcard/debloater"  # where adb (shell) copies lists
OP_DEBLOAT_ROOT_DIR = "/data/media/0/debloater"  # the same folder as root sees it (no FUSE /sdcard under su)
OP_DEBLOAT_MODDIR = f"/data/adb/modules/{OP_DEBLOAT_MODULE}"
# the engine itself: /system/bin/debloater only exists when the root manager mounts the module's system
# folder (Magisk, or KernelSU with a mount metamodule); this path is always there
OP_DEBLOAT_ENGINE = f"{OP_DEBLOAT_MODDIR}/bin/debloater"
OP_DEBLOAT_UNDO = f"su -c 'sh {OP_DEBLOAT_ENGINE} undo'"

OP_STATUS_TEXT = {
    "ready": "OP Debloater is installed and enabled.",
    "no-root": "No root for adb: allow 'Shell' (com.android.shell) in your root manager.",
    "missing": "OP Debloater isn't installed (github.com/ox1d3x3/op-debloat).",
    "disabled": "OP Debloater is installed but disabled (or set to be removed) in the root manager.",
}


def _safe_name(text: str) -> str:
    out = "".join(c if c.isalnum() or c in "_-" else "_" for c in text)[:40]
    return out or "list"


def op_debloat_json(packages: list[str], label: str, props: dict[str, str]) -> dict:
    from opx import __version__

    pkgs = sorted({check_package(p) for p in packages})
    return {"format": "op-debloat", "schema": 1, "app_version": f"OPxFlasher {__version__}",
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "label": label,
            "device": props.get("ro.product.model", ""), "rom": props.get("ro.build.display.id", ""),
            "android": props.get("ro.build.version.release", ""), "count": len(pkgs), "packages": pkgs}


def op_debloat_name(label: str, props: dict[str, str]) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"op-debloat_{_safe_name(props.get('ro.product.model', '') or 'phone')}_{_safe_name(label)}_{stamp}"


def write_op_debloat(path: Path, packages: list[str], label: str, props: dict[str, str]) -> tuple[Path, Path]:
    """The module's own export format: <name>.json plus <name>.list (its profiles / v0.x lists)."""
    data = op_debloat_json(packages, label, props)
    path = Path(path).with_suffix(".json")
    path.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    lst = path.with_suffix(".list")
    lst.write_text(f"# NAME: {label}\n" + "".join(p + "\n" for p in data["packages"]), "utf-8")
    return path, lst


def op_debloater_status(adb: Tool) -> str:
    """"ready", "no-root", "missing" or "disabled" (one su call)."""
    res = adb.run("shell", f"su -c 'id -u; [ -f {OP_DEBLOAT_ENGINE} ] && echo opx-engine; "
                           f"[ -f {OP_DEBLOAT_MODDIR}/disable ] && echo opx-off; "
                           f"[ -f {OP_DEBLOAT_MODDIR}/remove ] && echo opx-off; true'", timeout=20)
    lines = res.stdout.split()
    if not lines or lines[0] != "0":
        return "no-root"
    if "opx-engine" not in lines:
        return "missing"
    return "disabled" if "opx-off" in lines else "ready"


def op_debloater_installed(adb: Tool) -> bool:
    """Is the module there, enabled, with root to run it? Unrooted phones just answer no."""
    return op_debloater_status(adb) == "ready"


def parse_op_machine(text: str) -> dict:
    """The engine's machine output (debloater -m): T total label / R pkg result method msg / S ok skip fail /
    E error."""
    out: dict = {"results": [], "summary": None, "error": ""}
    for line in text.splitlines():
        f = line.rstrip("\r").split("\t")
        if f[0] == "R" and len(f) >= 4:
            out["results"].append({"package": f[1], "result": f[2], "method": f[3],
                                   "message": f[4] if len(f) > 4 else ""})
        elif f[0] == "S" and len(f) >= 4:
            try:
                out["summary"] = {"ok": int(f[1]), "skip": int(f[2]), "fail": int(f[3])}
            except ValueError:
                pass
        elif f[0] == "E":
            out["error"] = "\t".join(f[1:])
    return out


def op_debloat_run(adb: Tool, args: str, timeout: int = 900) -> dict:
    """Run the engine as root with machine output; raise when it stopped or said nothing we can read."""
    res = adb.run("shell", f"su -c 'sh {OP_DEBLOAT_ENGINE} -m {args}'", timeout=timeout)
    text = (res.stdout + res.stderr).strip()
    parsed = parse_op_machine(res.stdout)
    if parsed["error"]:
        raise AppError(f"OP Debloater: {parsed['error']}")
    if parsed["summary"] is None:
        raise AppError(f"OP Debloater didn't finish: {text[-400:] or res.returncode}")
    parsed["output"] = text[-4000:]
    return parsed


def send_to_op_debloat(adb: Tool, packages: list[str], label: str, props: dict[str, str], workdir: Path,
                       run: bool = False, serial: str = "", by: str = "") -> dict:
    """Copy the list to the phone where OP Debloater finds it (debloater/import, and as a custom profile so
    it shows in the WebUI). No root needed for that. With run=True (root + module), also apply it now with the
    module's engine (`debloater -m remove -f`); the module then owns the removal (its undo, re-apply after OTA,
    boot-loop guard). The result says, per app, what the module did."""
    name = op_debloat_name(label, props)
    js, lst = write_op_debloat(Path(workdir) / f"{name}.json", packages, label, props)
    profile_id = _safe_name(label)
    targets = {js: f"{OP_DEBLOAT_DIR}/import/{js.name}", lst: f"{OP_DEBLOAT_DIR}/profiles/{profile_id}.list"}
    adb.run("shell", f"mkdir -p {OP_DEBLOAT_DIR}/import {OP_DEBLOAT_DIR}/profiles", timeout=20)
    for local, remote in targets.items():
        res = adb.run("push", str(local), remote, timeout=60)
        if not res.ok:
            raise AppError(f"Couldn't copy {local.name} to the phone: {(res.stderr or res.stdout).strip()}")
    out = {"json": targets[js], "profile": f"custom:{profile_id}", "count": len(packages), "ran": False}
    if serial:
        apphistory.note(serial, "sent", detail=f"{len(packages)} apps, {label}", by=by)
    if run:
        status = op_debloater_status(adb)
        if status != "ready":
            raise AppError(OP_STATUS_TEXT[status] + " The list was copied; nothing was removed.")
        done = op_debloat_run(adb, f"remove -f {OP_DEBLOAT_ROOT_DIR}/import/{js.name} --label {profile_id}")
        found = {"ok": [], "skip": [], "fail": []}
        for r in done["results"]:
            found.setdefault(r["result"], []).append(r)
            if serial and r["result"] in ("ok", "fail"):
                apphistory.note(serial, "removed" if r["result"] == "ok" else "failed", r["package"],
                                f"OP Debloater: {r['method']} {r['message']}".strip(), by,
                                _is_own(adb, serial, r["package"]))
        out.update(ran=True, results=done["results"], summary=done["summary"], output=done["output"],
                   removed=[r["package"] for r in found["ok"]],
                   skipped=[f"{r['package']}: {r['message']}" for r in found["skip"]],
                   failed=[f"{r['package']}: {r['message']}" for r in found["fail"]])
    return out


def op_debloat_restore(adb: Tool, packages: list[str] | None = None) -> dict:
    """Put apps back through the module (None: undo its last removal)."""
    args = "undo" if not packages else "restore " + " ".join(check_package(p) for p in packages)
    return op_debloat_run(adb, args)
