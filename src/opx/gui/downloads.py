"""ROM downloads in the background: one at a time, the others wait their turn.

The main window owns the manager, so a download (and building the full ROM after it) goes on while the rest of the
app is used, and nothing it does touches the phone or makes the app busy. Stopped downloads are remembered and
offered again after a restart. The button and the panel that show them are in downloads_panel.py.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from opx import catalog, otadl, settings
from opx.i18n import tr

WAITING, DOWNLOADING, CHECKING, BUILDING, PAUSED, FAILED, DONE = (
    "waiting", "downloading", "checking", "building", "paused", "failed", "done")
RUNNING = (DOWNLOADING, CHECKING, BUILDING)
SPEED_OVER = 8.0  # seconds the shown speed is averaged over
TELL_EVERY = 0.15  # seconds between two progress updates of the window
OPTIONS = ("make_folder", "make_zip", "hardware", "keep_recovery", "keep_logo", "android", "build", "is_update")


@dataclass(eq=False)
class Download:
    release: catalog.Release
    folder: Path
    make_folder: bool = False  # what to build once it's here
    make_zip: bool = False
    hardware: str = ""
    keep_recovery: bool = False
    keep_logo: bool = False
    android: str = ""  # the phone's own, for the request the official server expects
    build: str = ""
    is_update: bool = False  # from Check for update: next step is installing it

    state: str = WAITING
    done: int = 0
    total: int = 0
    bps: float = 0.0
    note: str = ""  # what it's doing, or why it stopped
    log: list[str] = field(default_factory=list)
    downloaded: Path | None = None
    converted: dict[str, Path] = field(default_factory=dict)  # {"folder": ..., "zip": ...}
    cancel: threading.Event = field(default_factory=threading.Event)
    removing: bool = False
    seen: bool = False  # the panel was open since it finished or stopped
    _rate: list[tuple[float, int]] = field(default_factory=list)
    _told: int = 0  # the last tenth that went into the log

    @property
    def title(self) -> str:
        return self.release.version or self.release.filename

    @property
    def running(self) -> bool:
        return self.state in RUNNING

    @property
    def converts(self) -> bool:
        return self.make_folder or self.make_zip

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0

    @property
    def seconds_left(self) -> int | None:
        return int((self.total - self.done) / self.bps) if self.bps > 0 and self.total > self.done else None

    @property
    def result_path(self) -> Path | None:
        """What to use next: the image folder, else the recovery zip made, else the download."""
        return self.converted.get("folder") or self.converted.get("zip") or self.downloaded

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


def left_text(seconds: int) -> str:
    if seconds < 60:
        return tr("less than a minute left")
    minutes = round(seconds / 60)
    return f"{minutes} min" + " " + tr("left") if minutes < 90 else f"{minutes // 60} h {minutes % 60:02d} min " + tr("left")


def progress_text(d: Download) -> str:
    """'2,980 of 8,703 MB, 6.6 MB/s, 14 min left' while it runs."""
    parts = []
    if d.total:
        parts.append(f"{d.done / 1e6:,.0f} " + tr("of") + f" {d.total / 1e6:,.0f} MB")
    if d.running and d.bps > 0:
        parts.append(f"{d.bps / 1e6:.1f} MB/s")
        if d.seconds_left is not None:
            parts.append(left_text(d.seconds_left))
    return ", ".join(parts)


class DownloadManager(QObject):
    changed = Signal(object)  # a Download: progress, state; None: the list itself
    finished = Signal(object)  # done or failed by itself, not stopped by the user
    _event = Signal(object, object)  # from the worker thread

    def __init__(self, parent=None, say=None):
        super().__init__(parent)
        self.items: list[Download] = []
        self.active: Download | None = None
        self.say = say or (lambda text: None)
        self._thread: threading.Thread | None = None
        self._closing = False
        self._event.connect(self._on_event)

    # --- what the window asks for ----------------------------------------------

    def find(self, release: catalog.Release, folder: Path | None = None) -> Download | None:
        return next((d for d in reversed(self.items) if d.release.id == release.id
                     and (folder is None or d.folder == Path(folder))), None)

    def add(self, d: Download) -> Download:
        """Start it, or put it in the queue. A stopped one of the same ROM is replaced: it resumes the same file."""
        old = self.find(d.release, d.folder)
        if old is not None:
            if old.running or old.state == WAITING:
                return old
            self.items.remove(old)
        self.items.append(d)
        self._show_partial(d)
        self._save()
        self.changed.emit(None)
        self._next()
        return d

    def pause(self, d: Download) -> None:
        if d is self.active:
            d.cancel.set()
            d.note = (tr("Stopping... (the download is kept)") if d.state == BUILDING else tr("Pausing..."))
            self.changed.emit(d)
        elif d.state == WAITING:
            d.state = PAUSED
            self.changed.emit(d)

    def resume(self, d: Download) -> None:
        if d.state in (PAUSED, FAILED):
            d.state, d.note, d.seen = WAITING, "", False
            d.cancel.clear()
            self.changed.emit(d)
            self._next()

    def remove(self, d: Download) -> None:
        """Off the list. An unfinished download is deleted; finished files always stay."""
        if d is self.active:
            d.removing = True
            self.pause(d)
            return
        if d in self.items:
            self.items.remove(d)
            if d.downloaded is None:
                catalog.discard_partial(d.folder, d.release)
            self._save()
            self.changed.emit(None)

    def clear_finished(self) -> None:
        self.items = [d for d in self.items if d.state != DONE]
        self.changed.emit(None)

    def shutdown(self, wait: float = 8.0) -> None:
        """The app closes: stop, keeping what's there. It's offered again at the next start."""
        self._save()
        self._closing = True  # nothing new starts, and a worker that needs longer has nobody to tell
        if self.active is not None:
            self.active.cancel.set()
            if self._thread is not None:
                self._thread.join(wait)

    # --- unfinished downloads survive a restart --------------------------------

    def _save(self) -> None:
        unfinished = [d for d in self.items if d.state != DONE and not d.removing]
        data = [{"release": {k: getattr(d.release, k) for k in d.release.__dataclass_fields__ if k != "extra"},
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

    def _next(self) -> None:
        if self.active is not None or self._closing:
            return
        d = next((d for d in self.items if d.state == WAITING), None)
        if d is None:
            return
        self.active = d
        d.cancel.clear()
        if d.downloaded is not None and not d.downloaded.exists():
            d.downloaded = None  # moved or deleted since
        d.state = BUILDING if d.downloaded else DOWNLOADING
        d.note = ""
        if d.downloaded is None:
            what = f"Official ROMs: downloading {d.release.model} {d.title} to {d.folder}"
            d.log.append(what)
            self.say(what)
        self._thread = threading.Thread(target=self._work, args=(d,), daemon=True, name="opx-download")
        self._thread.start()
        self.changed.emit(d)

    def _report(self, d: Download, ev: tuple) -> None:
        if not self._closing:
            self._event.emit(d, ev)

    def _work(self, d: Download) -> None:
        """In its own thread. Everything it has to say goes through the event signal to the window's thread."""
        told = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if now - told[0] >= TELL_EVERY or done >= total:
                told[0] = now
                self._report(d, ("progress", done, total, now))

        def stage(text: str) -> None:
            self._report(d, ("stage", text))

        try:
            path = d.downloaded
            if path is None:
                path = catalog.download(d.release, d.folder, progress=progress, stage=stage, cancel=d.cancel.is_set,
                                        android=d.android, build=d.build)
                self._report(d, ("downloaded", path))
            made = {}
            if d.converts:
                self._report(d, ("building", path))
                made = convert_download(path, d.make_folder, d.make_zip, hardware=d.hardware,
                                        keep_recovery=d.keep_recovery, keep_splash=d.keep_logo,
                                        progress=lambda _what, n, t: progress(n, t), stage=stage,
                                        cancel=d.cancel.is_set)
            self._report(d, ("done", made))
        except BaseException as e:  # noqa: BLE001 - reported in the panel and the log
            self._report(d, ("stopped", e))

    def _tell(self, d: Download, text: str, short: str = "") -> None:
        """Into the app's log and terminal, and the download's own log (`short` there: it's clear which ROM)."""
        d.log.append(short or text)
        self.say(text)

    def _on_event(self, d: Download, ev: tuple) -> None:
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
            if d.downloaded is not None:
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
        elif kind == "downloaded":
            d.downloaded = ev[1]
        elif kind == "building":
            d.state, d.note = BUILDING, tr("Building the full ROM...")
            d.restart_count()
            what = [n for on, n in ((d.make_folder, "image folder"), (d.make_zip, "recovery zip")) if on]
            self._tell(d, f"Convert: {ev[1].name} -> {ev[1].parent} ({' + '.join(what)})"
                       + (f" for {'China' if d.hardware == 'cn' else 'Global'} hardware" if d.hardware else "")
                       + (", keeping the custom recovery" if d.keep_recovery and d.make_zip else "")
                       + (", keeping the boot logo" if d.keep_logo and d.make_zip else ""))
        elif kind == "done":
            d.state, d.converted, d.note = DONE, ev[1], ""
            for made, label in (("folder", "Image folder"), ("zip", "Recovery zip")):
                if made in d.converted:
                    self._tell(d, f"Convert: {label}: {d.converted[made]}")
            self._tell(d, f"Done: {d.title} is in {d.folder}")
            self._ended(d, by_itself=True)
            return
        elif kind == "stopped":
            self._stopped(d, ev[1])
            return
        self.changed.emit(d)

    def _stopped(self, d: Download, exc: BaseException) -> None:
        asked = d.cancel.is_set() or isinstance(exc, catalog.DownloadPaused)
        building = d.downloaded is not None
        d.state = PAUSED if asked else FAILED
        d.bps = 0.0
        if building:
            d.note = (tr("Building stopped. The download is kept.") if asked
                      else tr("Downloaded, but building the full ROM failed:") + f" {exc}")
            self._tell(d, f"Convert {'stopped' if asked else 'failed'}: {exc}")
        else:
            d.note = "" if asked else str(exc)
            self._tell(d, ("Download paused: " if asked else "Official ROMs: ") + str(exc))
        self._ended(d, by_itself=not asked)

    def _ended(self, d: Download, by_itself: bool) -> None:
        self.active = None
        if d.removing:
            self.items.remove(d)
            if d.downloaded is None:
                catalog.discard_partial(d.folder, d.release)
                self._tell(d, f"Removed the unfinished download of {d.title}.")
        self._save()
        self.changed.emit(None)
        if by_itself and not d.removing:
            self.finished.emit(d)
        self._next()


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
                     hardware: str = "", keep_recovery: bool = False, keep_splash: bool = False) -> dict:
    """Convert a downloaded full OTA next to it. `hardware` ("cn" / "global") for a recovery zip that depends
    on it (OnePlus 13, Android 17+); without it that zip isn't made here."""
    from opx import convert as cv
    from opx.rom.ota import open_rom

    rom = open_rom(path)
    if make_zip and cv.hardware_needed(rom) and hardware:
        return cv.convert_or_reuse(rom, path.parent, make_zip=True, make_folder=make_folder, progress=progress,
                                   stage=stage, cancel=cancel, hardware=hardware, keep_recovery_zip=keep_recovery,
                                   keep_splash=keep_splash)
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
