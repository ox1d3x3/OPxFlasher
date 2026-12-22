"""Phone > Lock check...: is anything custom left on the phone? It reads and compares; it can't lock anything."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opx import customrec, flashlog, lockcheck
from opx import hardware as hwm
from opx import plan as pn
from opx.gui import theme
from opx.gui.shell import action_bar, breakable
from opx.i18n import tr
from opx.rom.ota import open_rom

STATUS_TEXT = {lockcheck.CUSTOM: "Custom", lockcheck.UNKNOWN: "Not known", lockcheck.OK: "Official",
               lockcheck.INFO: "Info"}
STATUS_COLOUR = {lockcheck.CUSTOM: "bad", lockcheck.UNKNOWN: "warn", lockcheck.OK: "good", lockcheck.INFO: "muted"}
# "nothing custom found" isn't green: green would read as "go ahead"
VERDICT_FILL = {lockcheck.NOT_READY: "bad", lockcheck.CANT_TELL: "warn", lockcheck.NOTHING_FOUND: "info"}


def rom_for_build(folder: Path, build: str) -> Path | None:
    """A downloaded package of the installed build, by the version in its name."""
    want = pn.os_version(build)
    if want is None:
        return None
    try:
        found = [p for p in folder.glob("*.zip") if pn.os_version(p.name) == want and "fullrom" not in p.name.lower()
                 and p.name.upper().startswith(build.split("_")[0].upper())]
    except OSError:
        return None
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


class LockPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.report: lockcheck.LockReport | None = None
        self.running = False
        self.cancel = threading.Event()
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        top = QHBoxLayout()
        about = QLabel(tr("For someone who wants to lock the bootloader again. The phone is compared with the official "
                          "ROM of the build it runs. Nothing is written, and OPxFlasher doesn't lock it."))
        about.setWordWrap(True)
        theme.tone(about, "muted")
        self.back_btn = QPushButton("‹ " + tr("Phone"))
        self.back_btn.setObjectName("link")
        top.addWidget(about, 1)
        top.addWidget(self.back_btn)
        layout.addLayout(top)

        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Official ROM:")))
        self.rom_edit = QLineEdit()
        self.rom_edit.setPlaceholderText(tr("The full OTA zip of the build the phone runs now"))
        self.rom_edit.textChanged.connect(self.refresh)
        browse = QPushButton(tr("File..."))
        browse.clicked.connect(self._browse)
        row.addWidget(self.rom_edit, 1)
        row.addWidget(browse)
        layout.addLayout(row)

        self.verdict = QLabel()
        self.verdict.setObjectName("verdict")
        self.verdict.setWordWrap(True)
        layout.addWidget(self.verdict)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.next = QLabel()
        self.next.setWordWrap(True)
        layout.addWidget(self.next)

        self.check_btn = QPushButton(tr("Check"))
        self.check_btn.setObjectName("primary")
        self.check_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton(tr("Stop"))
        self.stop_btn.clicked.connect(self._stop)
        self.get_btn = QPushButton(tr("Official ROMs..."))
        self.get_btn.setToolTip(tr("Download the package of the installed build"))
        self.get_btn.clicked.connect(lambda: win.open_catalog())
        self.save_btn = QPushButton(tr("Save report..."))
        self.save_btn.clicked.connect(self._save)
        self.footer = action_bar(self.check_btn, self.stop_btn, self.get_btn, self.save_btn)

        self.warning = QLabel(tr(lockcheck.WARNING))
        self.warning.setWordWrap(True)
        theme.tone(self.warning, "warn")
        layout.addWidget(self.warning)
        self.table = QTableWidget(0, 3)
        theme.table(self.table)
        self.table.setHorizontalHeaderLabels([tr("Result"), tr("What"), tr("Details")])
        head = self.table.horizontalHeader()
        for column in (0, 1):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        # one timer of the page's own: a call queued from here for each change outlived the page and crashed Qt
        self._fit_soon = QTimer(self, interval=0, singleShot=True)
        self._fit_soon.timeout.connect(self._fit_rows)
        head.sectionResized.connect(self._columns_changed)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(True)
        self.table.setMinimumHeight(240)
        layout.addWidget(self.table, 1)
        layout.addStretch(0)
        self._message = ""
        self.refresh()

    def _columns_changed(self, *_sizes) -> None:
        self._fit_soon.start()

    def _fit_rows(self) -> None:
        self.table.resizeRowsToContents()

    def open(self) -> None:
        """For the connected phone, with a downloaded package of its build filled in if there is one."""
        s = self.win.session
        if not self.running:
            self.report, self._message = None, ""
            build = s.props.get("ro.build.display.id", "") if s else ""
            found = rom_for_build(self.win.catalog_page.folder, build)
            self.rom_edit.setText(str(found) if found else "")
        self.refresh()

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("Official ROM of the installed build"),
                                              str(self.win.catalog_page.folder), "ROM (*.zip *.bin)")
        if path:
            self.rom_edit.setText(path)

    def start(self) -> None:
        from opx.gui.app import Job

        s, win = self.win.session, self.win
        if s is None or win.busy or not self.rom_edit.text().strip():
            return
        path = Path(self.rom_edit.text().strip())
        serial = win.selected_device().serial if win.selected_device() is not None else s.serial
        self.report, self._message, self.running = None, "", True
        self.cancel.clear()
        self.progress.setValue(0)
        win._set_busy(True)
        win.log_drawer.open_terminal()
        win.say(f"Lock check: comparing the phone with {path.name} (read-only)")
        job = Job(lambda: lockcheck.check(
            s, open_rom(path), hwm.get(serial), customrec.installed(serial),
            flashlog.get(flashlog.serial_of(s.props, serial)),
            progress=lambda what, done, total: job.signals.event.emit((what, done, total)), cancel=self.cancel.is_set))
        win.run_job(job, self._done, self._failed, self._progress)
        self.refresh()

    def _stop(self) -> None:
        self.cancel.set()
        self.stop_btn.setEnabled(False)

    def _progress(self, event) -> None:
        what, done, total = event
        self.progress.setValue(int(1000 * done / total) if total else 0)
        self.progress.setFormat(what)

    def _done(self, report: lockcheck.LockReport) -> None:
        self.running, self.report = False, report
        self.win._set_busy(False)
        for f in report.sorted_findings():
            self.win.say(f"  {f.status.upper()} {f.area}: {f.text}")
        self.win.say(f"Lock check: {report.verdict}")
        self.win.notifier.tell(tr("Lock check:") + f" {report.verdict.lower()}", report.rom,
                               good=report.verdict != lockcheck.NOT_READY)
        self.refresh()

    def _failed(self, exc: BaseException) -> None:
        self.running, self._message = False, str(exc)
        self.win._set_busy(False)
        self.win.say(f"Lock check: {exc}")
        self.refresh()

    def refresh(self) -> None:
        s, rep = self.win.session, self.report
        fill = ""
        if self.running:
            text = tr("Checking...")
        elif rep is not None:
            text = {
                lockcheck.NOT_READY: tr("NOT READY: something on this phone is custom"),
                lockcheck.CANT_TELL: tr("CAN'T TELL: some of it can't be proved"),
                lockcheck.NOTHING_FOUND: tr("NOTHING CUSTOM FOUND"),
            }[rep.verdict]
            fill = VERDICT_FILL[rep.verdict]
        elif self._message:
            text, fill = self._message, "warn"
        elif s is None:
            text = tr("Connect the phone, started in Android with USB debugging on.")
        elif not self.rom_edit.text().strip():
            text = tr("Choose the official ROM of the installed build:") + " " + (
                s.props.get("ro.build.display.id", "") or "?")
        else:
            text = tr("Press Check to start.")
        self.verdict.setText(breakable(text))
        theme.fill(self.verdict, fill)
        self.next.setText(tr("Next:") + f" {tr(rep.next_step)}" if rep is not None else "")
        self.next.setVisible(rep is not None)
        self.progress.setVisible(self.running)
        self.check_btn.setVisible(not self.running)
        self.check_btn.setText(tr("Check again") if rep is not None else tr("Check"))
        self.check_btn.setEnabled(s is not None and not self.win.busy and bool(self.rom_edit.text().strip()))
        self.stop_btn.setVisible(self.running)
        self.stop_btn.setEnabled(self.running and not self.cancel.is_set())
        self.get_btn.setVisible(not self.running)
        self.save_btn.setVisible(rep is not None)
        self.rom_edit.setEnabled(not self.running)
        self.table.setVisible(rep is not None)
        shown = rep.sorted_findings() if rep is not None else []
        self.table.setRowCount(len(shown))
        for r, f in enumerate(shown):
            cell = QTableWidgetItem(tr(STATUS_TEXT[f.status]))
            cell.setForeground(QColor(theme.colour(STATUS_COLOUR[f.status])))
            self.table.setItem(r, 0, cell)
            self.table.setItem(r, 1, QTableWidgetItem(tr(f.area)))
            self.table.setItem(r, 2, QTableWidgetItem(f.text))
        self._fit_rows()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self._fit_soon.start()  # the width is only known now

    def _save(self) -> None:
        if self.report is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Save report"), "opx-lock-check.txt", "Text (*.txt)")
        if path:
            Path(path).write_text("\n".join(self.report.lines()) + "\n", "utf-8")
            self.win.say(f"Lock check report saved to {path}")
