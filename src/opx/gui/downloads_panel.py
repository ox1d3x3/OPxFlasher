"""The downloads button at the top right of the window, and the panel it opens.

The button's ring fills as the download does. It's redrawn only when there is progress to show: nothing moves by
itself. The panel lies over the window instead of being a window of its own, so the rest of the app stays usable.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from opx.gui import theme
from opx.gui.downloads import (
    BUILDING,
    CHECKING,
    DONE,
    DOWNLOADING,
    FAILED,
    PAUSED,
    WAITING,
    Download,
    DownloadManager,
    left_text,
    progress_text,
)
from opx.gui.shell import ElidedLabel, FlowLayout, button_row
from opx.gui.terminal import mono_font
from opx.i18n import tr

PANEL_WIDTH = 470
RING = 20


def state_text(d: Download) -> str:
    return {WAITING: tr("Waiting"), DOWNLOADING: tr("Downloading"), CHECKING: tr("Checking"),
            BUILDING: tr("Building"), PAUSED: tr("Paused"), FAILED: tr("Stopped"), DONE: tr("Done")}[d.state]


def breakable(text: str) -> str:
    """Lets a Windows path wrap (Qt doesn't break after a backslash), and a very long word too: either would widen
    the card past the panel."""
    text = text.replace("\\", "\\\u200b")
    return re.sub(r"([^\s/\\\u200b-]{20})(?=[^\s/\\\u200b-])", "\\1\u200b", text)


class DownloadsButton(QPushButton):
    """An arrow in a ring. While something runs: how far it is, and how long it still takes."""

    resized = Signal()

    def __init__(self, manager: DownloadManager):
        super().__init__()
        self.manager = manager
        self.setObjectName("downloads")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._words = self._fraction = self._look = None
        manager.changed.connect(lambda _d: self.refresh())
        theme.notifier.changed.connect(self.update)
        self.refresh()

    def _subject(self) -> Download | None:
        """What the button is about: the one running, else the newest that stopped or finished unseen."""
        if self.manager.active is not None:
            return self.manager.active
        rest = [d for d in self.manager.items if d.state in (DONE, FAILED) and not d.seen]
        return rest[-1] if rest else next((d for d in reversed(self.manager.items) if d.state == PAUSED), None)

    def refresh(self) -> None:
        d = self._subject()
        words, look, fraction = "", "idle", 0.0
        if d is not None:
            fraction = d.fraction
            if d.running:
                look = "run"
                percent = f"{int(fraction * 100)}%"
                if d.state == DOWNLOADING:
                    words = percent + (f"  {left_text(d.seconds_left)}" if d.seconds_left is not None else "")
                else:
                    words = f"{state_text(d)} {percent}"
            else:
                look = {DONE: "done", FAILED: "bad"}.get(d.state, "paused")
                words = {"done": tr("Ready"), "bad": tr("Stopped")}.get(look, tr("Paused"))
        new = (words, look, round(fraction, 3))
        if new == (self._words, self._look, self._fraction):
            return
        width = self.sizeHint().width()
        self._words, self._look, self._fraction = new
        tip = tr("Downloads") + (f": {d.title}, {words}" if d is not None else "")
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        if self.sizeHint().width() != width:
            self.updateGeometry()
            self.resized.emit()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt)
        words = self.fontMetrics().horizontalAdvance(self._words) + 8 if self._words else 0
        # in steps, so the button doesn't shift with every digit
        return QSize(RING + 14 + (words + 11) // 12 * 12, 30)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt)
        return self.sizeHint()

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isChecked() or self.underMouse() or self.hasFocus():
            p.setPen(QPen(QColor(theme.colour("focus")), 1) if self.hasFocus() else Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.colour("selected" if self.isChecked() else "hover")))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        ring = QRectF(7, (self.height() - RING) / 2, RING, RING).adjusted(1.5, 1.5, -1.5, -1.5)
        mid = ring.center()
        idle = self._look == "idle"
        colour = QColor(theme.colour({"run": "focus", "done": "good", "bad": "bad", "paused": "warn"}.get(
            self._look, "soft")))
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(QColor(theme.colour("soft" if idle else "line_strong")), 1.6 if idle else 2.4)
        p.setPen(pen)
        p.drawEllipse(ring)
        line = QPen(colour, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(line)
        if self._look in ("run", "paused") and self._fraction:
            p.drawArc(ring, 90 * 16, -round(self._fraction * 360 * 16))
        elif self._look in ("done", "bad"):
            p.drawEllipse(ring)
        line.setWidthF(1.7)
        p.setPen(line)

        def path(*points):
            p.drawPolyline([QPointF(mid.x() + x, mid.y() + y) for x, y in points])

        if self._look == "done":
            path((-3.4, 0.3), (-0.9, 2.8), (3.6, -2.5))
        elif self._look == "bad":
            path((0, -3.8), (0, 0.8))
            path((0, 3.6), (0, 3.7))
        elif self._look == "paused":
            path((-1.9, -3), (-1.9, 3))
            path((1.9, -3), (1.9, 3))
        else:
            path((0, -4), (0, 3.6))
            path((-3, 0.8), (0, 3.8), (3, 0.8))
        if self._words:
            p.setPen(QColor(theme.colour("text")))
            p.drawText(QRectF(RING + 14, 0, self.width() - RING - 14, self.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._words)


class DownloadCard(QFrame):
    """One download: what it is, how far it is, what can be done with it, and its own log."""

    def __init__(self, d: Download, panel: DownloadsPanel):
        super().__init__()
        self.d, self.panel = d, panel
        self.setObjectName("downloadCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(5)
        head = QHBoxLayout()
        self.title = ElidedLabel()  # a version is one long word: it can't wrap, and would widen the card
        self.title.setObjectName("tileTitle")
        self.title.set_full(d.title)
        self.state = QLabel()
        head.addWidget(self.title, 1)
        head.addWidget(self.state, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)
        want = [n for on, n in ((d.make_folder, tr("image folder")), (d.make_zip, tr("recovery zip"))) if on]
        about = QLabel(d.release.size_text + (", " + tr("then builds:") + " " + " + ".join(want) if want else ""))
        about.setObjectName("fine")
        about.setWordWrap(True)
        theme.tone(about, "muted")
        lay.addWidget(about)
        self.bar = QProgressBar()
        self.bar.setObjectName("thin")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.line = QLabel()
        self.line.setObjectName("fine")
        self.line.setWordWrap(True)
        lay.addWidget(self.line)

        m = panel.manager
        self.use_btn = QPushButton(tr("Check and install...") if d.is_update else tr("Use this ROM"))
        self.use_btn.setObjectName("primary")
        self.use_btn.setToolTip(tr("Checks it against your phone. Nothing is flashed before you confirm it."))
        self.use_btn.clicked.connect(lambda: panel.use.emit(d))
        self.folder_btn = QPushButton(tr("Open folder"))
        self.folder_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(d.folder))))
        self.pause_btn = QPushButton(tr("Pause"))
        self.pause_btn.clicked.connect(lambda: m.pause(d))
        self.resume_btn = QPushButton(tr("Resume"))
        self.resume_btn.setObjectName("primary")
        self.resume_btn.clicked.connect(lambda: m.resume(d))
        self.remove_btn = QPushButton(tr("Remove"))
        self.remove_btn.clicked.connect(self._remove)
        self.log_btn = QPushButton(tr("Show log"))
        self.log_btn.setObjectName("link")
        self.log_btn.setCheckable(True)
        self.log_btn.toggled.connect(self._show_log)
        lay.addLayout(button_row(self.use_btn, self.resume_btn, self.pause_btn, self.folder_btn, self.remove_btn,
                                 self.log_btn))
        self.log = QPlainTextEdit()
        self.log.setObjectName("cardLog")
        self.log.setReadOnly(True)
        self.log.setStyleSheet(f'font-family: "{mono_font().family()}"; font-size: 9pt;')
        self.log.setFixedHeight(130)
        self.log.hide()
        self._lines = 0
        lay.addWidget(self.log)
        self.refresh()

    def _remove(self) -> None:
        d = self.d
        if d.downloaded is None and d.done and QMessageBox.question(
                self, tr("Cancel the download?"),
                tr("Delete the part that's already downloaded?") + f"\n\n{d.title}, {d.done / 1e6:,.0f} MB",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        self.panel.manager.remove(d)

    def _show_log(self, on: bool) -> None:
        self.log.setVisible(on)
        self.log_btn.setText(tr("Hide log") if on else tr("Show log"))
        self.refresh()
        bar = self.log.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.panel.fit()

    def refresh(self) -> None:
        d = self.d
        stopping = d.running and d.cancel.is_set()
        self.state.setText(state_text(d) + (f" {int(d.fraction * 100)}%" if d.running or d.state == PAUSED and d.done
                                            else ""))
        theme.tone(self.state, {DONE: "good", FAILED: "bad", PAUSED: "warn"}.get(d.state, "info" if d.running else "muted"))
        self.bar.setVisible(d.running or (d.state in (PAUSED, FAILED) and d.done > 0 and d.downloaded is None))
        self.bar.setValue(int(d.fraction * 1000))
        if stopping or (d.state in (PAUSED, FAILED) and d.note):
            text = d.note
        elif d.state == DONE:
            text = tr("Saved in") + f" {d.folder}"
        elif d.state == WAITING:
            text = tr("Starts when the one before it is ready.")
        else:
            text = progress_text(d) or d.note
        self.line.setText(breakable(text))
        self.line.setVisible(bool(text))
        self.use_btn.setVisible(d.state == DONE)
        self.folder_btn.setVisible(d.state == DONE)
        self.pause_btn.setVisible(d.running or d.state == WAITING)
        self.pause_btn.setText(tr("Stop") if d.state == BUILDING else tr("Pause"))
        self.pause_btn.setEnabled(not stopping)
        self.resume_btn.setVisible(d.state in (PAUSED, FAILED))
        self.resume_btn.setText(tr("Try again") if d.state == FAILED else tr("Resume"))
        self.remove_btn.setText(tr("Remove") if d.state in (DONE, FAILED) else tr("Cancel"))
        self.remove_btn.setEnabled(not d.removing)
        if self.log.isVisibleTo(self) and len(d.log) != self._lines:
            for text in d.log[self._lines:]:
                self.log.appendPlainText(text)
            self._lines = len(d.log)


class DownloadsPanel(QFrame):
    use = Signal(object)  # a finished Download
    browse = Signal()

    def __init__(self, window: QWidget, manager: DownloadManager, button: DownloadsButton):
        super().__init__(window)
        self.manager, self.button = manager, button
        self.cards: dict[Download, DownloadCard] = {}
        self.setObjectName("downloadsPanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 14)
        lay.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel(tr("Downloads"))
        title.setObjectName("heading")
        self.clear_btn = QPushButton(tr("Clear finished"))
        self.clear_btn.setObjectName("link")
        self.clear_btn.setToolTip(tr("Takes finished downloads off this list. The files stay."))
        self.clear_btn.clicked.connect(manager.clear_finished)
        head.addWidget(title, 1)
        head.addWidget(self.clear_btn)
        lay.addLayout(head)
        self.empty = QLabel(tr("Official ROMs you download show up here. You can go on using OPxFlasher meanwhile."))
        self.empty.setWordWrap(True)
        theme.tone(self.empty, "muted")
        lay.addWidget(self.empty)
        self.browse_btn = QPushButton(tr("Official ROMs..."))
        self.browse_btn.clicked.connect(self.browse)
        self.browse_row = FlowLayout()
        self.browse_row.addWidget(self.browse_btn)
        lay.addLayout(self.browse_row)
        body = QWidget()
        self.list = QVBoxLayout(body)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(8)
        self.body = body
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(body)
        lay.addWidget(self.scroll, 1)
        self.hide()
        manager.changed.connect(self._changed)
        button.toggled.connect(self.setVisible)
        self._rebuild()

    def open(self) -> None:
        self.button.setChecked(True)

    def close_panel(self) -> None:
        self.button.setChecked(False)

    def _changed(self, d: Download | None) -> None:
        if d is None or d not in self.cards:
            self._rebuild()
        else:
            before = self.cards[d].sizeHint().height()
            self.cards[d].refresh()
            if self.isVisible() and self.cards[d].sizeHint().height() != before:
                self.fit()
        if self.isVisible():
            self._mark_seen()

    def _rebuild(self) -> None:
        for d in [d for d in self.cards if d not in self.manager.items]:
            card = self.cards.pop(d)
            self.list.removeWidget(card)
            card.hide()
            card.deleteLater()
        # what runs, then what's next, then the rest with the newest on top
        items = self.manager.items[::-1]
        queue = [d for d in self.manager.items if d.state == WAITING]
        items = [d for d in items if d.running] + queue + [d for d in items if not d.running and d not in queue]
        for i, d in enumerate(items):
            card = self.cards.get(d)
            if card is None:
                card = self.cards[d] = DownloadCard(d, self)
            if self.list.indexOf(card) != i:
                self.list.insertWidget(i, card)
            card.refresh()
        none = not self.manager.items
        self.empty.setVisible(none)
        self.browse_btn.setVisible(none)
        self.scroll.setVisible(not none)
        self.clear_btn.setVisible(any(d.state == DONE for d in self.manager.items))
        if self.isVisible():
            self.fit()

    def _mark_seen(self) -> None:
        for d in self.manager.items:
            if d.state in (DONE, FAILED):
                d.seen = True

    def fit(self) -> None:
        """Under the button, as tall as its content, never past the window."""
        window = self.parentWidget()
        width = min(PANEL_WIDTH, window.width() - 24)
        top = self.button.mapTo(window, self.button.rect().bottomLeft()).y() + 6
        self.layout().activate()
        m = self.layout().contentsMargins()
        inner = width - m.left() - m.right() - 2
        need = m.top() + m.bottom() + 2 + self.layout().itemAt(0).sizeHint().height() + self.layout().spacing()
        if self.manager.items:
            self.list.activate()
            need += self.list.totalHeightForWidth(inner) if self.list.hasHeightForWidth() else self.list.sizeHint().height()
        else:
            need += self.empty.heightForWidth(inner) + self.layout().spacing() + self.browse_btn.sizeHint().height()
        height = min(need, window.height() - top - 16)
        self.setGeometry(window.width() - width - 12, top, width, height)
        self.raise_()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        for card in self.cards.values():
            card.refresh()
        self._mark_seen()
        self.button.refresh()
        self.fit()
        QTimer.singleShot(0, self._fit_shown)  # the texts have their final font and width now
        QApplication.instance().installEventFilter(self)

    def _fit_shown(self) -> None:
        if self.isVisible():
            self.fit()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().hideEvent(event)
        QApplication.instance().removeEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt): a click elsewhere, or Esc, closes it
        kind = event.type()
        window = self.parentWidget()
        if kind == QEvent.Type.Resize and obj is window:
            self.fit()
        elif kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget) and obj.window() is window:
            # by position: a click nobody handles travels up to the window, so `obj` says little
            at = event.globalPosition().toPoint()
            if not any(w.rect().contains(w.mapFromGlobal(at)) for w in (self, self.button)):
                self.close_panel()
        elif kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and isinstance(obj, QWidget) \
                and obj.window() is window:
            self.close_panel()
            return True
        return False
