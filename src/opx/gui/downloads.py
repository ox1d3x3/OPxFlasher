"""Jobs in the background: ROM downloads, building a full ROM, verifying a ROM.

The main window owns the manager, so a job goes on while the rest of the app is used, and nothing it does touches the
phone or makes the app busy. Downloads run one at a time; so do the jobs that only need the disk, next to them.
Stopped downloads are remembered and offered again after a restart. The button and the panel that show the jobs are
in downloads_panel.py.
"""

from __future__ import annotations

import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QObject, Signal

from opx import catalog, otadl, settings
from opx.i18n import tr

WAITING, DOWNLOADING, CHECKING, BUILDING, PAUSED, FAILED, DONE = (
    "waiting", "downloading", "checking", "building", "paused", "failed", "done")
CLEANING = "cleaning"  # cancelled: its unfinished file is being deleted, in a thread of its own
RUNNING = (DOWNLOADING, CHECKING, BUILDING)
SPEED_OVER = 8.0  # seconds the shown speed is averaged over
TELL_EVERY = 0.15  # seconds between two progress updates of the window
OPTIONS = ("make_folder", "make_zip", "hardware", "keep_recovery", "keep_logo", "keep_modem", "android", "build", "is_update")


@dataclass(eq=False)
class Item:
    """One job. `work` runs in a thread of its own; everything it has to say goes through its three functions."""

    lane: ClassVar[str] = "disk"  # one at a time in each lane
    first_state: ClassVar[str] = BUILDING

    state: str = field(default=WAITING, kw_only=True)
    done: int = field(default=0, kw_only=True)
    total: int = field(default=0, kw_only=True)
    bps: float = field(default=0.0, kw_only=True)
    note: str = field(default="", kw_only=True)  # what it's doing, or why it stopped
    log: list[str] = field(default_factory=list, kw_only=True)
    cancel: threading.Event = field(default_factory=threading.Event, kw_only=True)
    removing: bool = field(default=False, kw_only=True)
    seen: bool = field(default=False, kw_only=True)  # the panel was open since it finished or stopped
    _rate: list[tuple[float, int]] = field(default_factory=list, kw_only=True)
    _told: int = field(default=0, kw_only=True)  # the last tenth that went into the log

    title: ClassVar[str] = ""

    def work(self, progress, stage, tell):
        raise NotImplementedError

    @property
    def result_path(self) -> Path | None:
        return None

    @property
    def outcome(self) -> tuple[str, str]:
        """How it ended, once it's done: (text, tone)."""
        return tr("Done"), "good"

    @property
    def headline(self) -> str:
        """What a notification says when it's done."""
        return tr("Done")

    @property
    def running(self) -> bool:
        return self.state in RUNNING

    @property
    def stopping(self) -> bool:
        """Told to stop, and not there yet."""
        return self.running and self.cancel.is_set()

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0

    @property
    def seconds_left(self) -> int | None:
        return int((self.total - self.done) / self.bps) if self.bps > 0 and self.total > self.done else None

    def progressed(self, done: int, total: int, now: float) -> None:
        if done < self.done:
            self._rate = []  # another count starts (the check, the next file)
        self.done, self.total = done, total
        self._rate = [(t, d) for t, d in self._rate if now - t < SPEED_OVER] + [(now, done)]
        since, first = self._rate[0]
        if now - since > 1:
            self.bps = max(0.0, (done - first) / (now - since))

    def restart_count(self) -> None:
        self.done = self.total = 0
        self.bps, self._rate, self._told = 0.0, [], 0


@dataclass(eq=False)
class Download(Item):
    lane: ClassVar[str] = "net"
    first_state: ClassVar[str] = DOWNLOADING

    release: catalog.Release
    folder: Path
    make_folder: bool = False  # what to build once it's here
    make_zip: bool = False
    hardware: str = ""
    keep_recovery: bool = False
    keep_logo: bool = False
    keep_modem: bool = False
    android: str = ""  # the phone's own, for the request the official server expects
    build: str = ""
    is_update: bool = False  # from Check for update: next step is installing it
    downloaded: Path | None = None
    converted: dict[str, Path] = field(default_factory=dict)  # {"folder": ..., "zip": ...}

    @property
    def title(self) -> str:
        return self.release.version or self.release.filename

    @property
    def headline(self) -> str:
        return tr("The ROM is downloaded and built") if self.converted else tr("The ROM is downloaded")

    @property
    def converts(self) -> bool:
        return self.make_folder or self.make_zip

    @property
    def result_path(self) -> Path | None:
        """What to use next: the image folder, else the recovery zip made, else the download."""
        return self.converted.get("folder") or self.converted.get("zip") or self.downloaded

    def work(self, progress, stage, tell):
        path = self.downloaded
        if path is None:
            path = catalog.download(self.release, self.folder, progress=progress, stage=stage,
                                    cancel=self.cancel.is_set, android=self.android, build=self.build)
            tell("downloaded", path)
        if not self.converts:
            return {}
        with one_build(self.cancel, stage):
            tell("building", path)
            return convert_download(path, self.make_folder, self.make_zip, hardware=self.hardware,
                                    keep_recovery=self.keep_recovery, keep_splash=self.keep_logo, keep_modem=self.keep_modem,
                                    progress=lambda _what, n, t: progress(n, t), stage=stage,
                                    cancel=self.cancel.is_set)


@dataclass(eq=False)
class Build(Item):
    """Build a full ROM from one that's on the disk."""

    rom: object  # opx.rom.RomInfo
    folder: Path  # where it goes
    options: dict = field(default_factory=dict)  # for opx.convert
    replaces: tuple[Path, ...] = ()  # deleted first and written again: never while a flash may need them
    fresh: bool = False  # made anew, whatever is there; else an earlier result is verified and used
    converted: dict[str, Path] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return self.rom.path.name

    @property
    def headline(self) -> str:
        return tr("The full ROM is built")

    def touches(self, path: Path) -> bool:
        """Is `path` one of the files it deletes, or in there?"""
        path = Path(path)
        return any(t == path or t in path.parents for t in self.replaces)

    @property
    def result_path(self) -> Path | None:
        return self.converted.get("folder") or self.converted.get("zip")

    def work(self, progress, stage, tell):
        from opx import convert as cv

        with one_build(self.cancel, stage):
            make = cv.convert if self.fresh else cv.convert_or_reuse
            return make(self.rom, self.folder, **self.options, **({"replace": True} if self.fresh else {}),
                        progress=lambda _what, n, t: progress(n, t), stage=stage, cancel=self.cancel.is_set)


@dataclass(eq=False)
class Verify(Item):
    first_state: ClassVar[str] = CHECKING

    path: Path
    deep: bool = True
    report: object = None  # opx.rom.verify.VerifyReport

    @property
    def title(self) -> str:
        return self.path.name

    @property
    def outcome(self) -> tuple[str, str]:
        return {"VERIFIED": (tr("Verified"), "good"), "VERIFIED WITH WARNINGS": (tr("Warnings"), "warn")}.get(
            self.report.verdict if self.report is not None else "", (tr("Damaged"), "bad"))

    @property
    def headline(self) -> str:
        return {"good": tr("The ROM is complete and undamaged"), "warn": tr("The ROM is verified, with warnings")}.get(
            self.outcome[1], tr("Don't flash this ROM: the check failed"))

    def work(self, progress, stage, tell):
        from opx.rom import verify as vf

        now = [""]

        def show(what, done, total):
            if what != now[0]:
                now[0] = what
                tell("part", what)
            progress(done, total)

        return vf.verify(self.path, deep=self.deep, progress=show, cancel=self.cancel.is_set)


_building = threading.Lock()


@contextmanager
def one_build(cancel: threading.Event, stage):
    """Building fills the disk's whole speed, and two builds of the same ROM would write the same files: the second
    waits (and then finds the first one's result)."""
    waited = False
    while not _building.acquire(timeout=0.2):
        if cancel.is_set():
            raise RuntimeError("Stopped while waiting for another build.")
        if not waited:
            waited = True
            stage("Waiting for the other build to finish...")
    try:
        yield
    finally:
        _building.release()


def left_text(seconds: int) -> str:
    if seconds < 60:
        return tr("less than a minute left")
    minutes = round(seconds / 60)
    return f"{minutes} min" + " " + tr("left") if minutes < 90 else f"{minutes // 60} h {minutes % 60:02d} min " + tr("left")


def progress_text(d: Item) -> str:
    """'2,980 of 8,703 MB, 6.6 MB/s, 14 min left' while it runs."""
    parts = []
    if d.state == CLEANING:
        return tr("Deleting the unfinished file:") + f" {d.done / 1e6:,.0f} " + tr("of") + f" {d.total / 1e6:,.0f} MB" \
            if d.total else d.note
    if d.total:
        parts.append(f"{d.done / 1e6:,.0f} " + tr("of") + f" {d.total / 1e6:,.0f} MB")
    if d.running and d.bps > 0:
        parts.append(f"{d.bps / 1e6:.1f} MB/s")
        if d.seconds_left is not None:
            parts.append(left_text(d.seconds_left))
    return ", ".join(parts)


class DownloadManager(QObject):
    changed = Signal(object)  # an Item: progress, state; None: the list itself
    finished = Signal(object)  # done or failed by itself, not stopped by the user
    _event = Signal(object, object)  # from the worker thread

    def __init__(self, parent=None, say=None, whisper=None, files_in_use=None):
        """`say`: the app's log and terminal; `whisper`: the terminal only. `files_in_use(build)`: while it's
        true, a build that deletes an older one doesn't start (a flash may need it); call `go_on` when that changes."""
        super().__init__(parent)
        self.items: list[Item] = []
        self.lanes: dict[str, Item] = {}  # what runs in each
        self.say = say or (lambda text: None)
        self.whisper = whisper or (lambda text: None)
        self.files_in_use = files_in_use or (lambda build: False)
        self._threads: dict[str, threading.Thread] = {}
        self._cleaners: list[threading.Thread] = []
        self._closing = False
        self._event.connect(self._on_event)

    # --- what the window asks for ----------------------------------------------

    @property
    def active(self) -> Download | None:
        """The download that's running."""
        return self.lanes.get("net")

    @property
    def running(self) -> list[Item]:
        return list(self.lanes.values())

    def start(self, item: Item) -> Item:
        """A job that isn't a download: starts, or waits for the one before it."""
        self.items.append(item)
        self.changed.emit(None)
        self.go_on()
        return item

    def replacing(self, path: Path) -> Build | None:
        """A build that deletes and rewrites files where `path` is: don't flash from there now."""
        return next((b for b in self.running if isinstance(b, Build) and b.touches(path)), None)

    def find(self, release: catalog.Release, folder: Path | None = None) -> Download | None:
        return next((d for d in reversed(self.items) if isinstance(d, Download) and d.release.id == release.id
                     and (folder is None or d.folder == Path(folder))), None)

    def add(self, d: Download) -> Download:
        """Start it, or put it in the queue. A stopped one of the same ROM is replaced: it resumes the same file."""
        old = self.find(d.release, d.folder)
        if old is not None:
            if (old.running and not old.removing) or old.state == WAITING:
                return old
            if not old.removing:  # else it's going by itself, and the new one waits for that
                self.items.remove(old)
        self.items.append(d)
        self._show_partial(d)
        self._save()
        self.changed.emit(None)
        self.go_on()
        return d

    def pause(self, d: Item) -> None:
        if d in self.running:
            d.cancel.set()
            d.note = (tr("Cancelling...") if d.removing else tr("Stopping...") if not isinstance(d, Download) else
                      tr("Stopping... (the download is kept)") if d.state == BUILDING else tr("Pausing..."))
            self.changed.emit(d)
        elif d.state == WAITING:
            d.state = PAUSED
            self.changed.emit(d)

    def resume(self, d: Item) -> None:
        if d.state in (PAUSED, FAILED):
            d.state, d.note, d.seen = WAITING, "", False
            d.cancel.clear()
            self.changed.emit(d)
            self.go_on()

    def remove(self, d: Item) -> None:
        """Off the list. An unfinished download is deleted; finished files always stay."""
        if d in self.running:
            d.removing = True
            self.pause(d)
            self._save()
            self.changed.emit(None)  # the same ROM can be started again: it waits until this one is gone
            return
        if d in self.items and d.state != CLEANING:
            self._take_off(d)
            self._save()
            self.changed.emit(None)

    def _take_off(self, d: Item) -> None:
        """Off the list now, or as soon as the file it left is deleted. That can be gigabytes, and take Windows its
        time: never in the window's thread."""
        if not (isinstance(d, Download) and d.downloaded is None and catalog.has_partial(d.folder, d.release)):
            self.items.remove(d)
            return
        d.removing, d.state = True, CLEANING
        d.restart_count()
        d.note = tr("Deleting the unfinished file...")
        thread = threading.Thread(target=self._clean, args=(d,), daemon=True, name="opx-clean")
        self._cleaners = [t for t in self._cleaners if t.is_alive()] + [thread]
        thread.start()

    def _clean(self, d: Download) -> None:
        """In a thread of its own."""
        try:
            catalog.discard_partial(d.folder, d.release, self._throttled(d))
            self._report(d, ("cleaned", None))
        except OSError as e:
            self._report(d, ("cleaned", e))

    def _being_cleaned(self, d: Item) -> bool:
        """Is an earlier, cancelled download of the same file still on its way out?"""
        return isinstance(d, Download) and any(
            c is not d and c.removing and isinstance(c, Download) and c.release.id == d.release.id and c.folder == d.folder
            for c in self.items)

    def clear_finished(self) -> None:
        self.items = [d for d in self.items if d.state != DONE]
        self.changed.emit(None)

    def shutdown(self, wait: float = 8.0) -> None:
        """The app closes: stop, keeping what's there. It's offered again at the next start."""
        self._save()
        self._closing = True  # nothing new starts, and a worker that needs longer has nobody to tell
        for d in self.running:
            d.cancel.set()
        until = time.monotonic() + wait
        for thread in (*self._threads.values(), *self._cleaners):
            thread.join(max(0.0, until - time.monotonic()))

    # --- unfinished downloads survive a restart --------------------------------

    def _save(self) -> None:
        unfinished = [d for d in self.items if isinstance(d, Download) and d.state != DONE]
        data = [{**({"delete": True} if d.removing else {}), "release": {k: getattr(d.release, k) for k in d.release.__dataclass_fields__ if k != "extra"},
                 "folder": str(d.folder), **{k: getattr(d, k) for k in OPTIONS}} for d in unfinished]
        try:
            if data or settings.get("downloads"):
                settings.put("downloads", data)
        except OSError as e:
            self.say(f"Couldn't remember the unfinished downloads: {e}")

    def restore(self) -> None:
        """The downloads that weren't finished last time, paused: nothing starts by itself."""
        saved = settings.get("downloads") or []
        for entry in saved if isinstance(saved, list) else []:
            try:
                d = Download(catalog.Release.from_json(entry["release"]), Path(entry["folder"]),
                             **{k: entry[k] for k in OPTIONS if k in entry})
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            d.state = PAUSED
            if entry.get("delete"):  # cancelled, and the app was closed before its file was gone
                self.items.append(d)
                self._take_off(d)
                self._save()  # when there's nothing left to delete
                continue
            self._show_partial(d)
            if self.find(d.release, d.folder) is None:
                self.items.append(d)
        if self.items:
            self.changed.emit(None)

    @staticmethod
    def _show_partial(d: Download) -> None:
        for name in (d.release.filename, d.release.legacy_filename):
            done, total = otadl.saved_progress(d.folder / name)
            if total:
                d.done, d.total = done, total
                return

    # --- the work ----------------------------------------------------------------

    def held(self, d: Item) -> bool:
        return isinstance(d, Build) and bool(d.replaces) and self.files_in_use(d)

    def go_on(self) -> None:
        """Start what can start."""
        for lane in ("net", "disk"):
            if self._closing or lane in self.lanes:
                continue
            d = next((d for d in self.items if d.lane == lane and d.state == WAITING and not self.held(d)
                      and not self._being_cleaned(d)), None)
            if d is not None:
                self._start(d)

    def _start(self, d: Item) -> None:
        self.lanes[d.lane] = d
        d.cancel.clear()
        d.state, d.note = d.first_state, ""
        if not isinstance(d, Download):
            d.restart_count()
        what = ""
        if isinstance(d, Download):
            if d.downloaded is not None and not d.downloaded.exists():
                d.downloaded = None  # moved or deleted since
            if d.downloaded is not None:
                d.state = BUILDING
            else:
                what = f"Official ROMs: downloading {d.release.model} {d.title} to {d.folder}"
        elif isinstance(d, Build):
            what = f"Convert: {d.title} -> {d.folder}"
        elif isinstance(d, Verify):
            what = f"Verify: {d.path} ({'full' if d.deep else 'quick'} check)"
        if what:
            self._tell(d, what)
        thread = self._threads[d.lane] = threading.Thread(target=self._work, args=(d,), daemon=True,
                                                          name=f"opx-{d.lane}")
        thread.start()
        self.changed.emit(d)

    def _report(self, d: Item, ev: tuple) -> None:
        if not self._closing:
            self._event.emit(d, ev)

    def _throttled(self, d: Item):
        """The progress function for a worker thread: tells the window a few times a second at most."""
        told = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if now - told[0] >= TELL_EVERY or done >= total:
                told[0] = now
                self._report(d, ("progress", done, total, now))

        return progress

    def _work(self, d: Item) -> None:
        """In its own thread. Everything it has to say goes through the event signal to the window's thread."""
        try:
            self._report(d, ("done", d.work(self._throttled(d), lambda text: self._report(d, ("stage", text)),
                                            lambda *ev: self._report(d, ev))))
        except BaseException as e:  # noqa: BLE001 - reported in the panel and the log
            self._report(d, ("stopped", e))

    def _tell(self, d: Item, text: str, short: str = "") -> None:
        """Into the app's log and terminal, and the download's own log (`short` there: it's clear which ROM)."""
        d.log.append(short or text)
        self.say(text)

    def _on_event(self, d: Item, ev: tuple) -> None:
        kind = ev[0]
        if kind == "progress":
            d.progressed(*ev[1:])
            tenth = int(d.fraction * 10)
            if d.state == DOWNLOADING and d._told < tenth < 10:
                d._told = tenth
                line = f"{tenth * 10}%, {progress_text(d)}"
                self._tell(d, f"{d.title}: {line}", line)
        elif kind == "stage":
            d.note = ev[1]
            self._tell(d, ev[1])
            if not isinstance(d, Download) or d.downloaded is not None:
                pass  # building: its own checks are part of it
            elif ev[1].startswith(("Checking", "Already downloaded")):
                d.state = CHECKING
                d.restart_count()  # the check counts from zero
            elif d.state == CHECKING and "again" in ev[1]:
                d.state = DOWNLOADING
                d.restart_count()
            elif ev[1].startswith("Resuming"):
                self._show_partial(d)
                d._told = int(d.fraction * 10)
        elif kind == "part":
            d.note = tr("Checking") + f" {ev[1]}..."
            d.log.append(f"Checking {ev[1]}...")
            self.whisper(f"Checking {ev[1]}...")  # dozens of them: not into the app's log
        elif kind == "downloaded":
            d.downloaded = ev[1]
        elif kind == "building":
            d.state, d.note = BUILDING, tr("Building the full ROM...")
            d.restart_count()
            what = [n for on, n in ((d.make_folder, "image folder"), (d.make_zip, "recovery zip")) if on]
            self._tell(d, f"Convert: {ev[1].name} -> {ev[1].parent} ({' + '.join(what)})"
                       + (f" for {'China' if d.hardware == 'cn' else 'Global'} hardware" if d.hardware else "")
                       + (", keeping the custom recovery" if d.keep_recovery and d.make_zip else "")
                       + (", keeping the boot logo" if d.keep_logo and d.make_zip else "")
                       + (", keeping the phone's modem" if d.keep_modem and d.make_zip else ""))
        elif kind == "done":
            d.state, d.note = DONE, ""
            if isinstance(d, Verify):
                d.report = ev[1]
                self._tell(d, f"Verify: {d.report.verdict}")
                for f in d.report.sorted_findings():
                    if f.status in ("fail", "warn"):
                        self._tell(d, f"  {f.status.upper()} {f.area}: {f.text}")
            else:
                d.converted = ev[1]
                for made, label in (("folder", "Image folder"), ("zip", "Recovery zip")):
                    if made in d.converted:
                        self._tell(d, f"Convert: {label}: {d.converted[made]}")
                self._tell(d, f"Done: {d.title} is in {d.folder}" if isinstance(d, Download) else f"Done: {d.title}")
            self._ended(d, by_itself=True)
            return
        elif kind == "stopped":
            self._stopped(d, ev[1])
            return
        elif kind == "cleaned":
            self._cleaned(d, ev[1])
            return
        self.changed.emit(d)

    def _stopped(self, d: Item, exc: BaseException) -> None:
        asked = d.cancel.is_set() or isinstance(exc, catalog.DownloadPaused)
        d.state = PAUSED if asked else FAILED
        d.bps = 0.0
        if isinstance(d, Verify):
            d.note = tr("Stopped.") if asked else tr("Verify failed:") + f" {exc}"
            self._tell(d, "Verify stopped." if asked else f"Verify failed: {exc}")
        elif isinstance(d, Build):
            d.note = tr("Stopped; nothing was kept.") if asked else str(exc)
            self._tell(d, f"Convert {'stopped' if asked else 'failed'}: {exc}")
        elif d.downloaded is not None:
            d.note = (tr("Building stopped. The download is kept.") if asked
                      else tr("Downloaded, but building the full ROM failed:") + f" {exc}")
            self._tell(d, f"Convert {'stopped' if asked else 'failed'}: {exc}")
        else:
            d.note = "" if asked else str(exc)
            if asked and d.removing:
                self._tell(d, f"Download cancelled: {d.title}. Deleting the unfinished file...")
            else:
                self._tell(d, ("Download paused: " if asked else "Official ROMs: ") + str(exc))
        self._ended(d, by_itself=not asked)

    def _ended(self, d: Item, by_itself: bool) -> None:
        self.lanes.pop(d.lane, None)
        if d.removing:
            self._take_off(d)
        self._save()
        self.changed.emit(d)
        self.changed.emit(None)
        if by_itself and not d.removing:
            self.finished.emit(d)
        self.go_on()

    def _cleaned(self, d: Download, problem: OSError | None) -> None:
        if problem is None:
            self.items.remove(d)
            self._tell(d, f"Removed the unfinished download of {d.title}.")
        else:  # still there: say so, and let the user try again
            d.state, d.removing = FAILED, False
            d.note = tr("The unfinished file couldn't be deleted; another program may be using it.") + f" ({problem})"
            self._tell(d, f"Couldn't delete the unfinished download of {d.title}: {problem}")
        self._save()
        self.changed.emit(d)
        self.changed.emit(None)
        self.go_on()


def release_needs_hardware(rel: catalog.Release) -> bool:
    """Before downloading: does this release's recovery zip depend on China / Global hardware?"""
    from opx import flash as fl
    from opx import profile as profiles

    m = re.search(r"(?:^|_)(\d+)\.\d", rel.version)
    try:
        prof = profiles.detect({"ro.product.model": rel.model})
    except Exception:  # noqa: BLE001 - an unknown phone has nothing China-specific
        return False
    return fl.needs_hardware_choice(prof, int(m.group(1)) if m else None)


def convert_download(path: Path, make_folder: bool, make_zip: bool, progress=None, stage=None, cancel=None,
                     hardware: str = "", keep_recovery: bool = False, keep_splash: bool = False,
                     keep_modem: bool = False) -> dict:
    """Convert a downloaded full OTA next to it. `hardware` ("cn" / "global") for a recovery zip that depends
    on it (OnePlus 13, Android 17+); without it that zip isn't made here."""
    from opx import convert as cv
    from opx.rom.ota import open_rom

    rom = open_rom(path)
    if make_zip and cv.hardware_needed(rom) and hardware:
        return cv.convert_or_reuse(rom, path.parent, make_zip=True, make_folder=make_folder, progress=progress,
                                   stage=stage, cancel=cancel, hardware=hardware, keep_recovery_zip=keep_recovery,
                                   keep_splash=keep_splash, keep_modem=keep_modem)
    if make_zip and cv.hardware_needed(rom):
        # the zip needs the China / Global hardware choice: made from Convert, where it's asked
        if stage:
            stage("Recovery zip not made: for this ROM it depends on the phone's hardware (China or Global). "
                  "Make it from ROMs > Build a full ROM.")
        make_zip = False
        if not make_folder:
            raise cv.ConvertError("For this ROM the recovery zip depends on the phone's hardware (China or "
                                  "Global): make it from ROMs > Build a full ROM, where it's asked.")
    return cv.convert_or_reuse(rom, path.parent, make_zip=make_zip, make_folder=make_folder,
                               progress=progress, stage=stage, cancel=cancel,
                               keep_recovery_zip=keep_recovery and make_zip,
                               keep_splash=keep_splash and make_zip)
