"""ROMs > Verify ROM...: is this ROM complete and intact, and what can install it? The check runs in the background
(downloads.py); the page shows it while it runs, and its result, also when you come back to it later."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opx.gui import theme
from opx.gui.boxes import QCheckBox
from opx.gui.downloads import DONE, FAILED, WAITING, Verify
from opx.gui.shell import breakable, button_row
from opx.i18n import tr
from opx.rom import verify as vf

STATUS_TEXT = {vf.OK: "OK", vf.WARN: "Warning", vf.FAIL: "FAILED", vf.INFO: "Info"}
STATUS_COLOUR = {vf.OK: "good", vf.WARN: "warn", vf.FAIL: "bad", vf.INFO: "muted"}
TARGET_TEXT = {vf.YES: "Ready", vf.CONVERT: "After converting", vf.NO: "No"}
VERDICT_FILL = {"VERIFIED": "good", "VERIFIED WITH WARNINGS": "warn", "FAILED": "bad"}


def human(n: int) -> str:
    return vf._size(n)


class VerifyPage(QWidget):
    build = Signal(str)  # build a full ROM from this path

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.manager = win.downloads
        self.rom_path: Path | None = None
        self.job: Verify | None = None
        self._shown = None  # the report that's in the table

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        top = QHBoxLayout()
        self.name = QLabel()
        self.name.setObjectName("heading")
        self.name.setWordWrap(True)
        self.back_btn = QPushButton("‹ " + tr("ROMs"))
        self.back_btn.setObjectName("link")
        top.addWidget(self.name, 1)
        top.addWidget(self.back_btn)
        layout.addLayout(top)

        self.verdict = QLabel()
        self.verdict.setObjectName("verdict")
        self.verdict.setWordWrap(True)
        layout.addWidget(self.verdict)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setWordWrap(True)
        theme.tone(self.status, "muted")
        layout.addWidget(self.status)

        self.deep = QCheckBox(tr("Full check: read every byte (takes a few minutes for a 9 GB ROM)"))
        self.deep.setChecked(True)
        layout.addWidget(self.deep)
        self.verify_btn = QPushButton(tr("Verify"))
        self.verify_btn.setObjectName("primary")
        self.verify_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton(tr("Stop"))
        self.stop_btn.clicked.connect(self.stop)
        self.build_btn = QPushButton(tr("Build a full ROM..."))
        self.build_btn.setToolTip(tr("Make an OPxFlasher image folder and/or an OrangeFox / AERA recovery zip"))
        self.build_btn.clicked.connect(lambda: self.build.emit(str(self.rom_path)))
        self.save_btn = QPushButton(tr("Save report..."))
        self.save_btn.clicked.connect(self._save)
        layout.addLayout(button_row(self.build_btn, self.verify_btn, self.stop_btn, self.save_btn))

        self.targets = QLabel()
        self.targets.setWordWrap(True)
        layout.addWidget(self.targets)
        self.table = QTableWidget(0, 3)
        theme.table(self.table)
        self.table.setHorizontalHeaderLabels([tr("Result"), tr("Check"), tr("Details")])
        for column in (0, 1):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(True)
        self.table.setMinimumHeight(260)
        layout.addWidget(self.table, 1)
        layout.addStretch(0)
        self.manager.changed.connect(self._changed)
        self.refresh()

    def open(self, rom_path: str) -> None:
        """This ROM, with the check that's running or done for it, if there is one."""
        self.rom_path = Path(rom_path)
        self.job = next((i for i in reversed(self.manager.items)
                         if isinstance(i, Verify) and i.path == self.rom_path), None)
        self.refresh()

    def show_job(self, job: Verify) -> None:
        self.rom_path, self.job = job.path, job
        self.refresh()

    @property
    def report(self) -> vf.VerifyReport | None:
        return self.job.report if self.job is not None else None

    @property
    def busy(self) -> bool:
        return self.job is not None and (self.job.running or self.job.state == WAITING)

    def start(self) -> None:
        if self.rom_path is None or self.busy:
            return
        if self.job in self.manager.items:
            self.manager.remove(self.job)  # checked again: the old result goes
        self.job = Verify(self.rom_path, self.deep.isChecked())
        self.manager.start(self.job)
        self.refresh()

    def stop(self) -> None:
        if self.job is not None:
            self.manager.remove(self.job)
            self.refresh()

    def _changed(self, item) -> None:
        if item is self.job and item is not None:
            if item.state == DONE and self.isVisible() and self.win.isActiveWindow():
                item.seen = True  # you're looking at it: the button needn't say it
            self.refresh()

    def refresh(self) -> None:
        job, rep = self.job, self.report
        self.name.setText(breakable(self.rom_path.name) if self.rom_path else tr("No ROM chosen"))
        running = job is not None and job.running
        self.progress.setVisible(running)
        fill, status = "", ""
        if job is None:
            text = tr("Press Verify to start.")
            status = tr("Checks that the ROM is complete and undamaged (every byte against the hashes the package "
                        "records, boot images against its vbmeta), and whether OPxFlasher and OrangeFox / AERA can "
                        "install it. Nothing is written.")
        elif running:
            text = tr("Stopping...") if job.cancel.is_set() else tr("Verifying...")
            status = tr("Go on using OPxFlasher: the result will be in Activity, at the top right.")
            self.progress.setValue(int(job.fraction * 1000))
            self.progress.setFormat(f"{human(job.done)} / {human(job.total)}" if job.total else "")
        elif job.state == WAITING and job in self.manager.items:
            text = tr("Waiting for the job before it...")
        elif job.state == DONE:
            text = {
                "VERIFIED": tr("VERIFIED - complete and undamaged"),
                "VERIFIED WITH WARNINGS": tr("VERIFIED with warnings - read them below"),
                "FAILED": tr("FAILED - don't flash this ROM"),
            }[rep.verdict] + ("" if rep.deep else "  " + tr("(quick check)"))
            fill = VERDICT_FILL[rep.verdict]
            if rep.needs_conversion:
                names = [n for n, _s, _k in rep.images]
                status = (f"{rep.detection.label}: {len(names)} " + tr("images") + f" ({human(rep.detection.total_size)}). "
                          + tr("Build a full ROM from it to flash it with OPxFlasher or in a custom recovery."))
        else:
            text = job.note or tr("Stopped.")
            fill = "bad" if job.state == FAILED else ""
        self.verdict.setText(breakable(text))
        theme.fill(self.verdict, fill)
        self.status.setText(breakable(status))
        self.status.setVisible(bool(status))
        self._show_report(rep)
        self.verify_btn.setVisible(not self.busy)
        self.verify_btn.setText(tr("Verify again") if rep is not None else tr("Verify"))
        self.verify_btn.setEnabled(self.rom_path is not None)
        self.stop_btn.setVisible(self.busy)
        self.stop_btn.setEnabled(self.busy and not job.cancel.is_set())
        self.deep.setVisible(not self.busy)
        self.save_btn.setVisible(rep is not None)
        self.build_btn.setVisible(rep is not None and rep.detection.ok and rep.detection.convertible[0]
                                  and not rep.failed)
        next_is_build = not self.build_btn.isHidden()  # one main button at a time
        theme.role(self.build_btn, "primary" if next_is_build else "")
        theme.role(self.verify_btn, "" if next_is_build else "primary")

    def _show_report(self, rep) -> None:
        self.table.setVisible(rep is not None)
        self.targets.setVisible(rep is not None)
        if rep is self._shown:
            return
        self._shown = rep
        shown = rep.sorted_findings() if rep is not None else []
        self.table.setRowCount(len(shown))
        for r, f in enumerate(shown):
            cell = QTableWidgetItem(STATUS_TEXT[f.status])
            cell.setForeground(QColor(theme.colour(STATUS_COLOUR[f.status])))
            self.table.setItem(r, 0, cell)
            self.table.setItem(r, 1, QTableWidgetItem(f.area))
            self.table.setItem(r, 2, QTableWidgetItem(f.text))
        self.table.resizeRowsToContents()
        self.targets.setText("\n".join(f"{t.name}: {TARGET_TEXT[t.status]} - {t.text}" for t in rep.targets)
                             if rep is not None else "")

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self.table.resizeRowsToContents()  # the width is only known now

    def _save(self) -> None:
        if not self.report:
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Save report"), "opx-verify-report.txt", "Text (*.txt)")
        if path:
            Path(path).write_text("\n".join(self.report.lines()) + "\n", "utf-8")
            self.win.say(f"Verify report saved to {path}")
