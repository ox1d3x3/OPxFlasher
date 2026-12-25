"""Update: the whole way on one page, from Check for update to root back. opx.guide knows the steps."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from opx import customrec, guide, support
from opx import root as rootmod
from opx.gui import theme
from opx.gui.downloads import BUILDING, CHECKING, DOWNLOADING, WAITING, Download, progress_text
from opx.gui.shell import action_bar, breakable, button_row
from opx.i18n import tr

MARK = {guide.DONE: "✓", guide.PROBLEM: "!"}


class StepCard(QFrame):
    """One step: its number (or ✓), what it is, and the buttons for what comes next."""

    def __init__(self, number: int):
        super().__init__()
        self.setObjectName("stepCard")
        self.number = number
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(14)
        self.mark = QLabel()
        self.mark.setObjectName("stepMark")
        self.mark.setFixedSize(28, 28)
        self.mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(4)
        self.title, self.text = QLabel(), QLabel()
        self.title.setObjectName("stepTitle")
        for w in (self.title, self.text):
            w.setWordWrap(True)
            words.addWidget(w)
        self.buttons = [QPushButton() for _ in range(4)]
        self.keys: list[str] = []
        self.button_box = QWidget()
        buttons = button_row(*self.buttons)
        buttons.setContentsMargins(0, 6, 0, 0)
        self.button_box.setLayout(buttons)
        words.addWidget(self.button_box)
        row.addLayout(words, 1)

    def show_step(self, step: guide.Step) -> None:
        theme.fill(self.mark, {guide.DONE: "good", guide.PROBLEM: "warn", guide.NOW: "now"}.get(step.state, ""))
        theme.fill(self, "now" if step.state in (guide.NOW, guide.PROBLEM, guide.WAIT) else "")
        self.mark.setText(MARK.get(step.state, str(self.number)))
        self.title.setText(step.title)
        theme.tone(self.title, "muted" if step.state == guide.LATER else "")
        self.text.setText(breakable(step.text))
        theme.tone(self.text, "warn" if step.state == guide.PROBLEM else "muted")
        self.keys = [key for key, _ in step.buttons]
        self.button_box.setVisible(bool(step.buttons))
        for i, button in enumerate(self.buttons):
            button.setVisible(i < len(step.buttons))
            if i < len(step.buttons):
                button.setText(step.buttons[i][1])
                theme.role(button, "primary" if i == 0 and step.state != guide.WAIT else "")
        self.setAccessibleName(f"{step.title}: {step.text}")


class GuidePage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.guide: guide.Guide | None = None
        self.steps: list[guide.Step] = []
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.head = QLabel()
        self.head.setObjectName("verdict")
        self.head.setWordWrap(True)
        layout.addWidget(self.head)
        self.about = QLabel()
        self.about.setWordWrap(True)
        theme.tone(self.about, "muted")
        layout.addWidget(self.about)
        self.cards = [StepCard(n) for n in range(1, 6)]
        for card in self.cards:
            layout.addWidget(card)
            for i, button in enumerate(card.buttons):
                button.clicked.connect(lambda _c=False, c=card, n=i: self.act(c.keys[n]))
        layout.addStretch(1)
        self.check_btn = QPushButton(tr("Check for update"))
        self.check_btn.setObjectName("primary")
        self.check_btn.clicked.connect(lambda: win.check_for_update())
        self.stop_btn = QPushButton(tr("Close this guide"))
        self.stop_btn.setToolTip(tr("Files stay, and so does everything on the phone. Check for update starts a new one."))
        self.stop_btn.clicked.connect(self._close_guide)
        self.footer = action_bar(self.check_btn, self.stop_btn)
        win.downloads.changed.connect(self._download_changed)
        self.refresh()

    # --- what's going on ------------------------------------------------------------

    def _download(self) -> Download | None:
        g = self.guide
        return next((d for d in reversed(self.win.downloads.items) if isinstance(d, Download) and g is not None
                     and str(d.release.id) == g.release and Path(d.folder) == Path(g.folder)), None)

    def _phone(self) -> guide.Phone:
        win, s = self.win, self.win.session
        if s is None or s.serial != self.guide.serial or not win._in_android():
            return guide.Phone()
        return guide.Phone(True, s.props.get("ro.build.display.id", ""), s.access.usable)

    def _now(self) -> guide.Now:
        g, d = self.guide, self._download()
        working = stopped = ""
        if d is not None and d.result_path is not None and d.state == "done":
            if g.rom != str(d.result_path):  # finished: from now on the file counts, the list may be cleared
                g.rom = str(d.result_path)
                guide.save(g)
        elif d is not None and (d.running or d.state == WAITING):
            what = {DOWNLOADING: tr("Downloading"), CHECKING: tr("Checking the download"), BUILDING: tr("Building")}
            working = ": ".join(x for x in (what.get(d.state, tr("Waiting for another job")), progress_text(d)) if x)
        elif d is not None:
            stopped = d.note or tr("The download is paused.")
        saved = rootmod.load_saved()
        # not while a download reports its progress a few times a second
        backups = [] if working else support.find_backups(Path(self.win.out_edit.text()).expanduser(), g.serial)
        return guide.Now(self._phone(), working, stopped, bool(g.rom) and Path(g.rom).exists() and not working,
                         self.win.writing, support.last_backup_text(backups) if any(b.finished for b in backups) else "",
                         saved.name if saved is not None else "", customrec.installed(g.serial))

    def _download_changed(self, _item) -> None:
        if self.isVisible():
            self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        win = self.win
        # the connected phone's; while it restarts, and none is there, the one begun last
        self.guide = guide.load(win.session.serial) if win.session is not None else (
            None if win.selected_device() is not None and guide.load(win.selected_device().serial) is None else guide.latest())
        g = self.guide
        self.steps = guide.steps(g, self._now()) if g is not None else []
        if g is not None:
            self.head.setText(tr("Updating to") + f" {g.version}")
            self.about.setText(tr("From") + f" {g.before}. " + tr("You can use the rest of OPxFlasher meanwhile, or close it: "
                                                                 "this page knows where you were."))
            finished = all(s.state == guide.DONE for s in self.steps[:-1])
            if finished:
                self.head.setText(tr("Updated to") + f" {g.version}")
            theme.fill(self.head, "good" if finished else "info")
        else:
            build = win.session.props.get("ro.build.display.id", "") if win.session is not None else ""
            self.head.setText(tr("Your phone runs") + f" {build}" if build else
                              tr("Connect the phone, started in Android with USB debugging on."))
            theme.fill(self.head, "")
            self.about.setText(tr("Check for update finds the newest official build of your phone's own variant. This page then "
                                  "takes you through it: download, build, flash, first start, and root back if you had it."))
        for i, card in enumerate(self.cards):
            card.setVisible(i < len(self.steps))
            if i < len(self.steps):
                card.show_step(self.steps[i])
                for button in card.buttons:
                    button.setEnabled(not win.busy or card.keys[:1] in (["activity"], ["flashing"]))
        self.check_btn.setVisible(g is None)
        self.check_btn.setEnabled(win.session is not None and not win.busy)
        self.stop_btn.setVisible(g is not None)
        self.stop_btn.setEnabled(not win.writing)

    # --- the buttons ----------------------------------------------------------------

    def act(self, key: str) -> None:
        win, g, d = self.win, self.guide, self._download()
        if g is None:
            return
        if key == "activity":
            win.downloads_panel.open()
        elif key == "resume" and d is not None:
            win.downloads.resume(d)
        elif key == "check":
            win.check_for_update()
        elif key in ("flash", "again"):
            win.check_and_flash(g.rom)
        elif key == "flashing":
            win.tabs.setCurrentWidget(win.rom_tab)
        elif key == "reroot":
            win.tabs.setCurrentWidget(win.root_tab)  # its progress is there
            win.root_tab.reroot()
        elif key == "root":
            win.root_tab.offer_rom(self._stock_rom())
            win.tabs.setCurrentWidget(win.root_tab)
        elif key == "recovery":
            win.reboot_to("recovery")
        elif key == "refresh":
            win.refresh_devices()
        elif key == "skip_root":
            g.skip_root = True
            guide.save(g)
        elif key == "report":
            win.tabs.setCurrentWidget(win.report_page)
            win.report_page.start()
        elif key == "finish":
            guide.end(g.serial)
            win.say(f"Update finished: the phone runs {g.version}.")
        self.refresh()

    def _stock_rom(self) -> str:
        """The official package, which says which build it is; else what was flashed."""
        d = self._download()
        return str(d.downloaded) if d is not None and d.downloaded is not None and d.downloaded.exists() else self.guide.rom

    def _close_guide(self) -> None:
        if self.guide is not None:
            guide.end(self.guide.serial)
        self.refresh()
