"""An update from start to finish: download, build, flash, first start, root back.

What is remembered per phone is only what can't be seen later: which update it is, whether the phone had root before,
and that the flash went through. Every step's state is worked out from what is there now (the files, the build the
phone runs, whether it has root), so a step done some other way counts too, and a restart of the phone or the app
loses nothing.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from opx import settings
from opx.i18n import tr
from opx.update import parse_version

KEY = "guided_updates"
DONE, NOW, WAIT, LATER, PROBLEM = "done", "now", "wait", "later", "problem"


@dataclass
class Guide:
    serial: str
    version: str  # CPH2653_17.0.2.300(EX01)
    release: str = ""  # the catalog's id of it
    folder: str = ""
    before: str = ""  # the build the phone ran
    rooted: bool = False  # it had root before
    rom: str = ""  # what was built (or downloaded): this gets flashed
    flashed: int = 0  # when
    skip_root: bool = False
    started: int = 0  # when the guide began


def _all() -> dict:
    data = settings.get(KEY, {})
    return dict(data) if isinstance(data, dict) else {}


def load(serial: str | None) -> Guide | None:
    raw = _all().get(serial or "")
    if not isinstance(raw, dict):
        return None
    try:
        g = Guide(**{k: v for k, v in raw.items() if k in Guide.__dataclass_fields__})
    except TypeError:
        return None
    ok = isinstance(g.version, str) and parse_version(g.version) and isinstance(g.rom, str) and isinstance(g.folder, str)
    return g if ok else None


def latest() -> Guide | None:
    """The one begun last: for the moments when no phone is connected, because it's restarting."""
    found = [g for s in _all() if (g := load(s)) is not None]
    return max(found, key=lambda g: g.started if isinstance(g.started, int) else 0, default=None)


def save(g: Guide) -> None:
    data = _all()
    data[g.serial] = asdict(g)
    settings.put(KEY, data)


def end(serial: str) -> None:
    data = _all()
    if data.pop(serial, None) is not None:
        settings.put(KEY, data)


def begin(serial: str, release, folder: Path | str, before: str, rooted: bool) -> Guide:
    g = Guide(serial, release.version or release.ota_version, str(release.id), str(folder), before, rooted,
              started=int(time.time()))
    save(g)
    return g


def is_of(g: Guide, path: Path | str) -> bool:
    """Is this ROM file or folder the update's? The very one, or one with its version in the name."""
    if not str(path):
        return False
    if g.rom and Path(path) == Path(g.rom):
        return True
    wanted = parse_version(g.version)
    return bool(re.search(r"(?<!\d)" + r"[.\-_]".join(map(str, wanted)) + r"(?!\d)", Path(path).name))


def flashed(serial: str, rom_path: Path | str) -> Guide | None:
    """A flash went through: the update's? Then remember it."""
    g = load(serial)
    if g is None or not is_of(g, rom_path):
        return None
    g.flashed = int(time.time())
    save(g)
    return g


# --- the steps ------------------------------------------------------------------


@dataclass
class Phone:
    """The guide's phone, as it is connected now."""

    android: bool = False  # in Android, and OPxFlasher has read it
    build: str = ""
    rooted: bool = False


@dataclass
class Now:
    """What's going on around it."""

    phone: Phone = field(default_factory=Phone)
    working: str = ""  # "downloading 40%": the download or build runs
    stopped: str = ""  # it stopped, and why ("" = it didn't)
    rom_there: bool = False
    writing: bool = False
    backup: str = ""  # the last one
    kernel: str = ""  # the image saved for getting root back
    recovery: str = ""  # the custom recovery on the phone


@dataclass
class Step:
    key: str
    title: str
    state: str
    text: str = ""
    buttons: list[tuple[str, str]] = field(default_factory=list)  # (what it does, its label); the first is the main one


def updated(g: Guide, build: str) -> bool:
    """Does the phone run it (or something newer)?"""
    have, wanted = parse_version(build), parse_version(g.version)
    return bool(have and wanted and have >= wanted)


def steps(g: Guide, now: Now) -> list[Step]:
    p = now.phone
    runs_it = p.android and updated(g, p.build)
    flash_done = runs_it or bool(g.flashed)
    out = [_get(g, now, flash_done), _flash(g, now, flash_done), _start(g, now, flash_done, runs_it)]
    if g.rooted:
        out.append(_root(g, now, runs_it))
    ready = runs_it and all(s.state == DONE for s in out)
    out.append(Step("look", tr("Look it over"), NOW if ready else LATER,
                    tr("Try calls, mobile data, Wi-Fi and the camera. The phone report shows how the phone is doing."),
                    [("finish", tr("Finish")), ("report", tr("Phone report"))] if ready else []))
    return out


def _get(g: Guide, now: Now, flash_done: bool) -> Step:
    title = tr("Download and build")
    if now.rom_there or flash_done:
        return Step("get", title, DONE, Path(g.rom).name if g.rom else g.version)
    if now.working:
        return Step("get", title, WAIT, now.working, [("activity", tr("Show"))])
    if now.stopped:
        return Step("get", title, PROBLEM, now.stopped, [("resume", tr("Continue")), ("activity", tr("Show"))])
    return Step("get", title, PROBLEM, tr("The ROM isn't there any more."), [("check", tr("Check for update"))])


def _flash(g: Guide, now: Now, flash_done: bool) -> Step:
    title = tr("Check and flash")
    if flash_done:
        return Step("flash", title, DONE, tr("The update is on the phone."))
    if now.writing:
        return Step("flash", title, WAIT, tr("The phone is being written. Leave it connected."), [("flashing", tr("Show"))])
    text = tr("OPxFlasher checks the ROM against your phone, then the flash window opens. Nothing is written before you "
              "confirm it there.")
    if now.backup:
        text += " " + tr("Last backup:") + f" {now.backup}."
    if not now.rom_there:
        return Step("flash", title, LATER, text)
    if not now.phone.android:
        return Step("flash", title, WAIT, tr("Connect the phone, started in Android with USB debugging on."))
    return Step("flash", title, NOW, text, [("flash", tr("Check and flash..."))])


def _start(g: Guide, now: Now, flash_done: bool, runs_it: bool) -> Step:
    title = tr("First start")
    if runs_it:
        return Step("start", title, DONE, tr("The phone runs") + f" {now.phone.build}.")
    if not flash_done:
        return Step("start", title, LATER, tr("The first start after an update takes a few minutes longer."))
    if now.phone.android:
        return Step("start", title, PROBLEM, tr("The phone still runs") + f" {now.phone.build or '?'}. " + tr(
            "If it didn't take the update, flash it again."), [("again", tr("Flash again..."))])
    return Step("start", title, WAIT, tr("Let the phone start: it takes a few minutes. Keep it connected; OPxFlasher goes on "
                                         "by itself when it's there. The phone may ask to allow USB debugging again."))


def _root(g: Guide, now: Now, runs_it: bool) -> Step:
    title = tr("Get root back")
    if runs_it and now.phone.rooted:
        return Step("root", title, DONE, tr("The phone has root."))
    if g.skip_root:
        return Step("root", title, DONE, tr("Skipped. The Root page can do it any time."))
    if not runs_it:
        return Step("root", title, LATER, tr("The update writes the ROM's own boot images, so root is off afterwards."))
    skip = ("skip_root", tr("Skip"))
    note = " " + tr("When it's rooted again: allow Shell in your root app, then Look again.")
    again = ("refresh", tr("Look again"))
    if now.kernel:
        return Step("root", title, NOW, tr("Your saved image goes back on:") + f" {now.kernel}. "
                    + tr("It's checked against the new build first.") + note, [("reroot", tr("Re-root now")), again, skip])
    text = tr("The Root page patches this ROM's own image with your root app, step by step.")
    buttons = [("root", tr("Open the Root page")), again, skip]
    if now.recovery:
        text += " " + tr("Or flash your kernel's zip in") + f" {now.recovery}."
        buttons.insert(1, ("recovery", tr("Restart to the recovery")))
    return Step("root", title, NOW, text + note, buttons)
