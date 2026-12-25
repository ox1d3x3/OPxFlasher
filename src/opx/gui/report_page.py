"""Phone report: battery health, charge cycles, temperatures, storage, crashes ... on one page. It only reads."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from opx import phonereport
from opx.gui import theme
from opx.gui.shell import FlowLayout, StatCard, action_bar, breakable
from opx.i18n import tr


class Columns(FlowLayout):
    """Boxes of different heights in as many columns as fit, each put where the page is shortest: no holes."""

    def _arrange(self, rect: QRect, move: bool) -> int:
        shown, gap = [i for i in self._items if not i.isEmpty()], self.spacing()
        if not shown:
            return 0
        n = max(1, min(len(shown), (rect.width() + gap) // (self._cell + gap)))
        w = (rect.width() - gap * (n - 1)) // n
        ends = [0] * n
        for i in shown:
            c = ends.index(min(ends))
            h = i.heightForWidth(w) if i.hasHeightForWidth() else i.sizeHint().height()
            if move:
                i.setGeometry(QRect(rect.x() + c * (w + gap), rect.y() + ends[c], w, h))
            ends[c] += h + gap
        return max(ends) - gap


class Cards(FlowLayout):
    """Tiles of one width, never a lonely one in the last row."""

    def _rows(self, width: int):
        shown = [i for i in self._items if not i.isEmpty()]
        if not shown:
            return
        gap = self.spacing()
        n = max(1, min(len(shown), (width + gap) // (self._cell + gap)))
        while n > 2 and len(shown) % n == 1:
            n -= 1
        w = (width - gap * (n - 1)) // n
        for start in range(0, len(shown), n):
            yield [(i, w) for i in shown[start:start + n]]


def _box(section: phonereport.Section) -> QGroupBox:
    box = QGroupBox(section.title)
    grid = QGridLayout(box)
    grid.setContentsMargins(12, 8, 12, 10)
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(2)
    line = 0
    for r in section.rows:
        name, value = QLabel(r.name), QLabel(breakable(r.value))
        theme.tone(name, "muted")
        theme.tone(value, r.tone)
        words = [name, value]
        if r.note:
            note = QLabel(breakable(r.note))
            note.setObjectName("fine")
            theme.tone(note, "muted")
            words.append(note)
        for w in words:
            w.setWordWrap(True)
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        name.setMinimumWidth(110)
        value.setAccessibleName(f"{r.name}: {r.value}")
        grid.addWidget(name, line, 0, 2 if r.note else 1, 1, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(value, line, 1)
        if r.note:
            grid.addWidget(words[2], line + 1, 1)
        line += 2
        grid.setRowMinimumHeight(line, 5)
        line += 1
    grid.setColumnStretch(0, 2)
    grid.setColumnStretch(1, 3)
    return box


class ReportPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.report: phonereport.PhoneReport | None = None
        self.running = False
        self._message = ""
        self.cancel = threading.Event()
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        self.verdict = QLabel()
        self.verdict.setObjectName("verdict")
        self.verdict.setWordWrap(True)
        layout.addWidget(self.verdict)
        self.about = QLabel()
        self.about.setWordWrap(True)
        theme.tone(self.about, "muted")
        layout.addWidget(self.about)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self.results = QWidget()  # replaced with every report
        layout.addWidget(self.results)
        layout.addStretch(1)

        self.check_btn = QPushButton(tr("Check the phone"))
        self.check_btn.setObjectName("primary")
        self.check_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton(tr("Stop"))
        self.stop_btn.clicked.connect(self._stop)
        self.save_btn = QPushButton(tr("Save report..."))
        self.save_btn.setToolTip(tr("As a page for your browser, or as text. There's no serial number in it."))
        self.save_btn.clicked.connect(self._save)
        self.copy_btn = QPushButton(tr("Copy as text"))
        self.copy_btn.clicked.connect(self._copy)
        self.footer = action_bar(self.check_btn, self.stop_btn, self.save_btn, self.copy_btn)
        self.refresh()

    def start(self) -> None:
        from opx.gui.app import Job

        win, s = self.win, self.win.session
        if s is None or win.busy:
            return
        self._message, self.running = "", True
        self.cancel.clear()
        win._set_busy(True)
        win.say("Phone report: reading (nothing on the phone is changed)")
        job = Job(lambda: phonereport.read(
            s, progress=lambda what, at, of: job.signals.event.emit((what, at, of)), cancel=self.cancel.is_set))
        win.run_job(job, self._done, self._failed, self._progress)

    def _stop(self) -> None:
        self.cancel.set()
        self.stop_btn.setEnabled(False)

    def _progress(self, event) -> None:
        what, at, of = event
        self.progress.setRange(0, of)
        self.progress.setValue(at)
        self.progress.setFormat(what)

    def _done(self, report: phonereport.PhoneReport) -> None:
        self.running, self.report = False, report
        self._show(report)
        self.win.say(f"Phone report: {report.verdict}")
        self.win._set_busy(False)

    def _failed(self, exc: BaseException) -> None:
        self.running, self._message = False, str(exc)
        self.win.say(f"Phone report: {exc}")
        self.win._set_busy(False)

    def _show(self, report: phonereport.PhoneReport) -> None:
        fresh = QWidget()
        column = QVBoxLayout(fresh)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        if report.cards:
            cards = Cards(spacing=8, cell=150)
            for c in report.cards:
                card = StatCard(c.icon, c.name)
                card.show_value(c.value, " ".join(x for x in (c.name, c.more) if x), c.tone)
                cards.addWidget(card)
            column.addLayout(cards)
        boxes = Columns(spacing=12, cell=370)
        for section in report.sections:
            boxes.addWidget(_box(section))
        column.addLayout(boxes)
        for text in report.footnotes():
            note = QLabel(text)
            note.setWordWrap(True)
            theme.tone(note, "muted")
            column.addWidget(note)
        old = self.layout().replaceWidget(self.results, fresh)
        if old is not None:
            self.results.hide()
            self.results.deleteLater()
        self.results = fresh

    def refresh(self) -> None:
        s, rep = self.win.session, self.report
        fill = ""
        if self.running:
            text = tr("Reading the phone...")
        elif self._message:
            text, fill = self._message, "warn"
        elif rep is not None:
            text, fill = rep.verdict, rep.tone
        elif s is None:
            text = tr("Connect the phone, started in Android with USB debugging on.")
        else:
            text = tr("Press Check the phone to start.")
        self.verdict.setText(breakable(text))
        theme.fill(self.verdict, fill)
        self.about.setText(
            f"{rep.title}, {rep.when:%Y-%m-%d %H:%M}, " + (tr("with root") if rep.rooted else tr("without root"))
            if rep is not None else tr("It takes a few seconds, works with and without root (root shows a bit more), and "
                                       "changes nothing on the phone."))
        self.progress.setVisible(self.running)
        self.check_btn.setVisible(not self.running)
        self.check_btn.setText(tr("Check again") if rep is not None else tr("Check the phone"))
        self.check_btn.setEnabled(s is not None and not self.win.busy)
        self.stop_btn.setVisible(self.running)
        self.stop_btn.setEnabled(self.running and not self.cancel.is_set())
        for b in (self.save_btn, self.copy_btn):
            b.setVisible(rep is not None and not self.running)

    def _save(self, _=None, path: str | None = None) -> None:
        if self.report is None:
            return
        name = str(Path.home() / f"{phonereport.file_name(self.report)}.html")
        path = path or QFileDialog.getSaveFileName(self, tr("Save report"), name,
                                                   f"{tr('Web page')} (*.html);;{tr('Text')} (*.txt)")[0]
        if not path:
            return
        try:
            phonereport.save(self.report, path)
        except OSError as e:
            QMessageBox.warning(self, tr("Phone report"), str(e))
            return
        self.win.say(f"Phone report saved: {path}")

    def _copy(self) -> None:
        if self.report is not None:
            QApplication.clipboard().setText("\n".join(self.report.lines()))
            self.win.say("Phone report copied")
