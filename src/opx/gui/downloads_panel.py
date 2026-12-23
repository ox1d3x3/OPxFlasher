"""The Activity button at the top right of the window, and the panel it opens: downloads, builds and checks.

The button's ring fills as the job goes on. It's redrawn only when there is progress to show: nothing moves by
itself. The panel lies over the window instead of being a window of its own, so the rest of the app stays usable.
"""

from __future__ import annotations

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
    CLEANING,
    DONE,
    DOWNLOADING,
    FAILED,
    PAUSED,
    WAITING,
    Build,
    Download,
    DownloadManager,
    Item,
    Verify,
    left_text,
    progress_text,
)
from opx.gui.shell import ElidedLabel, FlowLayout, breakable, button_row
from opx.gui.terminal import mono_font
from opx.i18n import tr

PANEL_WIDTH = 470
RING = 20


def state_text(d: Item) -> str:
    if d.state == DONE:
        return d.outcome[0]
    if d.state == PAUSED and not isinstance(d, Download):
        return tr("Stopped")
    if d.stopping:
        return (tr("Cancelling") if d.removing else
                tr("Pausing") if isinstance(d, Download) and d.state != BUILDING else tr("Stopping"))
    return {WAITING: tr("Waiting"), DOWNLOADING: tr("Downloading"), CHECKING: tr("Checking"),
            BUILDING: tr("Building"), CLEANING: tr("Cleaning up"), PAUSED: tr("Paused"), FAILED: tr("Stopped")}[d.state]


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

    def _subject(self) -> Item | None:
        """What the button is about: the one running (a download first), else the newest that stopped or finished
        unseen."""
        running = self.manager.running
        if running:
            return self.manager.active or running[0]
        cleaning = next((d for d in self.manager.items if d.state == CLEANING), None)
        if cleaning is not None:
            return cleaning
        rest = [d for d in self.manager.items if d.state in (DONE, FAILED) and not d.seen]
        return rest[-1] if rest else next((d for d in reversed(self.manager.items) if d.state == PAUSED), None)

    def refresh(self) -> None:
        d = self._subject()
        words, look, fraction = "", "idle", 0.0
        if d is not None:
            fraction = d.fraction
            if d.running or d.state == CLEANING:
                look = "run"
                percent = f"{int(fraction * 100)}%"
                if d.stopping:
                    words = state_text(d) + "..."
                elif d.state == DOWNLOADING:
                    words = percent + (f"  {left_text(d.seconds_left)}" if d.seconds_left is not None else "")
                else:
                    words = f"{state_text(d)} {percent}"
                if len(self.manager.running) > 1:
                    words += "  +1"
            elif d.state == DONE:
                look = {"good": "done", "warn": "warn"}.get(d.outcome[1], "bad")
                words = d.outcome[0] if isinstance(d, Verify) else tr("Ready")
            else:
                look, words = "bad" if d.state == FAILED else "paused", state_text(d)
        new = (words, look, round(fraction, 3))
        if new == (self._words, self._look, self._fraction):
            return
        width = self.sizeHint().width()
        self._words, self._look, self._fraction = new
        tip = tr("Activity") + (f": {d.title}, {words}" if d is not None else "")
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
        colour = QColor(theme.colour({"run": "focus", "done": "good", "bad": "bad", "warn": "warn", "paused": "warn"}.get(
            self._look, "soft")))
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(QColor(theme.colour("soft" if idle else "line_strong")), 1.6 if idle else 2.4)
        p.setPen(pen)
        p.drawEllipse(ring)
        line = QPen(colour, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(line)
        if self._look in ("run", "paused") and self._fraction:
            p.drawArc(ring, 90 * 16, -round(self._fraction * 360 * 16))
        elif self._look in ("done", "bad", "warn"):
            p.drawEllipse(ring)
        line.setWidthF(1.7)
        p.setPen(line)

        def path(*points):
            p.drawPolyline([QPointF(mid.x() + x, mid.y() + y) for x, y in points])

        if self._look == "done":
            path((-3.4, 0.3), (-0.9, 2.8), (3.6, -2.5))
        elif self._look in ("bad", "warn"):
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
    """One job: what it is, how far it is, what can be done with it, and its own log."""

    def __init__(self, d: Item, panel: DownloadsPanel):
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
        about = QLabel(self._about())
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
        verify = isinstance(d, Verify)
        self.use_btn = QPushButton(tr("Show result") if verify else
                                   tr("Check and install...") if getattr(d, "is_update", False) else tr("Use this ROM"))
        self.use_btn.setObjectName("primary")
        if not verify:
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

    def _about(self) -> str:
        d = self.d
        if isinstance(d, Verify):
            return tr("Verify ROM") + ("" if d.deep else " " + tr("(quick check)"))
        have = (d.make_folder, d.make_zip) if isinstance(d, Download) else (d.options.get("make_folder"),
                                                                            d.options.get("make_zip"))
        want = " + ".join(n for on, n in zip(have, (tr("image folder"), tr("recovery zip")), strict=True) if on)
        if isinstance(d, Build):
            return tr("Build a full ROM:") + " " + want
        return d.release.size_text + (", " + tr("then builds:") + " " + want if want else "")

    def _remove(self) -> None:
        d = self.d
        if isinstance(d, Download) and d.downloaded is None and d.done and QMessageBox.question(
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
        stopping, cleaning = d.stopping, d.state == CLEANING
        self.state.setText(state_text(d) + ("..." if stopping else f" {int(d.fraction * 100)}%" if d.running or cleaning
                                            or d.state == PAUSED and d.done else ""))
        theme.tone(self.state, "warn" if stopping else {DONE: d.outcome[1], FAILED: "bad", PAUSED: "warn", CLEANING: "info"}
                   .get(d.state, "info" if d.running else "muted"))
        half = isinstance(d, Download) and d.downloaded is None and d.done > 0  # a part that's kept
        self.bar.setVisible(d.running or cleaning or (d.state in (PAUSED, FAILED) and half))
        self.bar.setValue(int(d.fraction * 1000))
        if stopping or (d.state in (PAUSED, FAILED) and d.note):
            text = d.note
        elif d.state == DONE:
            text = d.headline if isinstance(d, Verify) else tr("Saved in") + f" {d.folder}"
        elif d.state == WAITING:
            text = (tr("Waits: it replaces files that a flash may still need.")
                    if self.panel.manager.held(d) else tr("Starts when the one before it is ready."))
        else:
            text = progress_text(d) or d.note
        self.line.setText(breakable(text))
        self.line.setVisible(bool(text))
        self.use_btn.setVisible(d.state == DONE)
        self.folder_btn.setVisible(d.state == DONE and not isinstance(d, Verify))
        # a build or a check can't go on halfway: there's only Cancel
        self.pause_btn.setVisible(isinstance(d, Download) and (d.running or d.state == WAITING))
        self.pause_btn.setText(tr("Stop") if d.state == BUILDING else tr("Pause"))
        self.pause_btn.setEnabled(not stopping)
        self.resume_btn.setVisible(d.state in (PAUSED, FAILED))
        self.resume_btn.setText(tr("Try again") if d.state == FAILED or not isinstance(d, Download) else tr("Resume"))
        self.remove_btn.setText(tr("Cancel") if d.running or d.state == WAITING or (d.state == PAUSED and half)
                                else tr("Remove"))
        self.remove_btn.setVisible(not cleaning)
        self.remove_btn.setEnabled(not d.removing)
        if self.log.isVisibleTo(self) and len(d.log) != self._lines:
            for text in d.log[self._lines:]:
                self.log.appendPlainText(text)
            self._lines = len(d.log)


class DownloadsPanel(QFrame):
    use = Signal(object)  # a finished Item
    browse = Signal()

    def __init__(self, window: QWidget, manager: DownloadManager, button: DownloadsButton):
        super().__init__(window)
        self.manager, self.button = manager, button
        self.cards: dict[Item, DownloadCard] = {}
        self.setObjectName("downloadsPanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 14)
        lay.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel(tr("Activity"))
        title.setObjectName("heading")
        self.clear_btn = QPushButton(tr("Clear finished"))
        self.clear_btn.setObjectName("link")
        self.clear_btn.setToolTip(tr("Takes finished jobs off this list. The files stay."))
        self.clear_btn.clicked.connect(manager.clear_finished)
        head.addWidget(title, 1)
        head.addWidget(self.clear_btn)
        lay.addLayout(head)
        self.empty = QLabel(tr("ROMs you download, build or verify show up here. You can go on using OPxFlasher meanwhile."))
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

    def _changed(self, d: Item | None) -> None:
        if d is None or d not in self.cards:
            self._rebuild()
        elif self.isVisible():  # hidden: opening it refreshes every card
            before = self.cards[d].sizeHint().height()
            self.cards[d].refresh()
            if self.cards[d].sizeHint().height() != before:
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
        busy = [d for d in items if d.running or d.state == CLEANING]
        items = busy + queue + [d for d in items if d not in busy and d not in queue]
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
