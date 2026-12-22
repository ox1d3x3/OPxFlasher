"""The terminal: every adb and fastboot command OPxFlasher runs, live, with its own messages in between.

One feed collects the text; any number of boxes show it (the main window's drawer, the windows that run jobs).
Text is added in batches, and only to boxes that are on screen, so a fast command can't slow the app down.
"""

from __future__ import annotations

import re
import threading
from collections import deque

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from opx import tools
from opx.console import Console
from opx.i18n import tr

KEEP = 6000  # pieces of text a box opened later still gets
BATCH_MS = 60
PROMPT = "$ "
# the same in dark and light, as terminals are
COLOURS = {"cmd": "#ffffff", "prompt": "#4cd471", "out": "#a9b1bd", "end": "#74747c", "note": "#7fb2ff",
           "good": "#4cd471", "bad": "#ff7a72"}
WORDS = re.compile(r"(OKAY|FAILED|error:|failed)")


class Feed(QObject):
    _arrived = Signal()  # from any thread
    updated = Signal()

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self.pieces: deque[tuple[str, str]] = deque(maxlen=KEEP)
        self.count = 0  # pieces so far, including those no longer kept
        self.console = Console(self._add)
        self._timer = QTimer(self, interval=BATCH_MS, singleShot=True)
        self._timer.timeout.connect(self.updated)
        self._arrived.connect(self._schedule)
        self._waiting = False

    def _add(self, kind: str, text: str) -> None:
        with self._lock:
            self.pieces.append((kind, text))
            self.count += 1
            tell, self._waiting = not self._waiting, True
        if tell:
            self._arrived.emit()

    def _schedule(self) -> None:
        self._timer.start()

    def since(self, seen: int) -> tuple[list[tuple[str, str]], int]:
        with self._lock:
            self._waiting = False
            new = min(self.count - seen, len(self.pieces))
            return (list(self.pieces)[len(self.pieces) - new:] if new > 0 else []), self.count

    def text(self) -> str:
        with self._lock:
            return "".join((PROMPT if k == "cmd" else "") + t for k, t in self.pieces)


_feed: Feed | None = None


def feed() -> Feed:
    """The app's one feed; made (and connected to the commands) the first time it's asked for."""
    global _feed
    if _feed is None:
        _feed = Feed()
        tools.show_commands(_feed.console)
    return _feed


def mono_font() -> QFont:
    have = set(QFontDatabase.families())
    name = next((f for f in ("Cascadia Mono", "SF Mono", "JetBrains Mono", "Menlo", "Consolas", "DejaVu Sans Mono")
                 if f in have), None)
    f = QFont(name) if name else QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPointSizeF(9.5)
    return f


class TerminalView(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setObjectName("terminal")
        self.setReadOnly(True)
        self.setMaximumBlockCount(5000)
        self._mono = mono_font()
        self._formats = {}
        for kind, colour in COLOURS.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(colour))
            fmt.setFont(self._mono)
            if kind == "cmd":
                fmt.setFontWeight(QFont.Weight.DemiBold)
            self._formats[kind] = fmt
        self._seen = 0
        # At the newest line until the user scrolls up. Not decided by where the bar is: before the box has its
        # size, and when that changes, the bar's range is wrong for a moment.
        self._follow = True
        bar = self.verticalScrollBar()
        bar.actionTriggered.connect(lambda _a: self._user_scrolled(bar.sliderPosition()))
        bar.rangeChanged.connect(lambda *_: self._to_newest())
        feed().updated.connect(self.refresh)

    def _user_scrolled(self, to: int) -> None:
        self._follow = to >= self.verticalScrollBar().maximum() - 2

    def _to_newest(self) -> None:
        if self._follow:
            self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self.refresh()
        self._to_newest()

    def refresh(self) -> None:
        new, count = feed().since(self._seen) if self.isVisible() else ([], self._seen)
        if not new:
            return
        self._seen = count
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.beginEditBlock()
        for kind, text in new:
            if kind == "cmd":
                cur.insertText(PROMPT, self._formats["prompt"])
                cur.insertText(text, self._formats["cmd"])
            elif kind == "out":
                for part in WORDS.split(text):
                    fmt = "good" if part == "OKAY" else "bad" if WORDS.fullmatch(part) else "out"
                    cur.insertText(part, self._formats[fmt])
            elif kind == "end":
                cur.insertText("  " + text, self._formats["bad" if text.startswith("failed") else "end"])
            else:
                cur.insertText(text, self._formats["note"])
        cur.endEditBlock()
        self._to_newest()

    def clear(self) -> None:
        self._seen = feed().count
        self._follow = True
        super().clear()


class TerminalBox(QFrame):
    """The terminal with its title bar: what's running and for how long, copy, clear."""

    def __init__(self, height: int = 170, title: bool = True):
        super().__init__()
        self.setObjectName("terminalBox")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QFrame(self)
        head.setObjectName("terminalHead")
        row = QHBoxLayout(head)
        row.setContentsMargins(12, 4, 6, 4)
        row.setSpacing(6)
        if title:
            name = QLabel(tr("Terminal"))
            name.setObjectName("terminalTitle")
            row.addWidget(name)
        self.state = QLabel()
        self.state.setObjectName("terminalState")
        row.addWidget(self.state, 1)
        self.copy_btn = QPushButton(tr("Copy"))
        self.copy_btn.setToolTip(tr("Copy everything in the terminal"))
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.view.toPlainText()))
        self.clear_btn = QPushButton(tr("Clear"))
        for b in (self.copy_btn, self.clear_btn):
            b.setObjectName("terminalButton")
            row.addWidget(b)
        self.view = TerminalView()
        self.view.setMinimumHeight(height)
        self.clear_btn.clicked.connect(self.view.clear)
        lay.addWidget(head)
        head.setVisible(title)  # without: the holder shows `state`, `copy_btn` and `clear_btn` in a bar of its own
        lay.addWidget(self.view, 1)
        self._clock = QTimer(self, interval=1000)  # runs only while a command does
        self._clock.timeout.connect(self._show_state)
        feed().updated.connect(self._show_state)

    def _show_state(self) -> None:
        if not self.isVisible():
            self._clock.stop()
            return
        now = feed().console.running()
        if now is None or now[1] < 0.8:
            self.state.setText("")
        else:
            secs = int(now[1])
            self.state.setText(tr("running") + f"  {secs // 60}:{secs % 60:02d}")
        if now is None:
            self._clock.stop()
        elif not self._clock.isActive():
            self._clock.start()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self._show_state()
