"""Command Prompt: a terminal inside the app, in the look of an old green screen, for adb and fastboot only.

What may run, and how, is decided in opx.usershell; this is the screen and the keyboard. What's typed and answered here
isn't in the exported log: it can hold anything that's on the phone.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from opx import __version__, about, cmdwindow, tools
from opx import usershell as us
from opx.gui.terminal import WORDS, mono_font
from opx.i18n import tr
from opx.profile import load

LOGO = """\
 ██████╗ ██████╗ ██╗  ██╗███████╗██╗      █████╗ ███████╗██╗  ██╗███████╗██████╗
██╔═══██╗██╔══██╗╚██╗██╔╝██╔════╝██║     ██╔══██╗██╔════╝██║  ██║██╔════╝██╔══██╗
██║   ██║██████╔╝ ╚███╔╝ █████╗  ██║     ███████║███████╗███████║█████╗  ██████╔╝
██║   ██║██╔═══╝  ██╔██╗ ██╔══╝  ██║     ██╔══██║╚════██║██╔══██║██╔══╝  ██╔══██╗
╚██████╔╝██║     ██╔╝ ██╗██║     ███████╗██║  ██║███████║██║  ██║███████╗██║  ██║
 ╚═════╝ ╚═╝     ╚═╝  ╚═╝╚═╝     ╚══════╝╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝""".splitlines()
SMALL_LOGO = """\
 _____ _____     _____ _         _
|     |  _  |_ _|   __| |___ ___| |_ ___ ___
|  |  |   __|_'_|   __| | .'|_ -|   | -_|  _|
|_____|__|  |_,_|__|  |_|__,|___|_|_|___|_|""".splitlines()
# light at the top, deep at the bottom
LOGO_SHADES = ("#d4ffe0", "#a5ffbf", "#6dff98", "#3df276", "#22cf5c", "#159a45")
COLOURS = {"out": "#5df08a", "typed": "#e6ffed", "prompt": "#2fbf62", "note": "#2fbf62", "good": "#c8ff5a",
           "bad": "#ff8a5c", "warn": "#ffc24d"}
KEEP_LINES = 5000


class Screen(QPlainTextEdit):
    """The green screen. It only shows; keys typed on it go to the line below."""

    typed = Signal(object)
    dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setObjectName("retro")
        self.setReadOnly(True)
        self.setMaximumBlockCount(KEEP_LINES)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.mono = mono_font()
        self.mono.setPointSizeF(10)
        self.setFont(self.mono)
        self._formats: dict[str, QTextCharFormat] = {}
        self._open_line = False  # the last line may still change
        self._follow = True
        bar = self.verticalScrollBar()
        bar.actionTriggered.connect(lambda _a: self._scrolled(bar.sliderPosition()))
        bar.rangeChanged.connect(lambda *_: self.to_newest())

    def _scrolled(self, to: int) -> None:
        self._follow = to >= self.verticalScrollBar().maximum() - 1

    def to_newest(self, really: bool = False) -> None:
        self._follow = self._follow or really
        if self._follow:
            self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def _format(self, colour: str) -> QTextCharFormat:
        if colour not in self._formats:
            fmt = QTextCharFormat()
            fmt.setFont(self.mono)
            fmt.setForeground(QColor(COLOURS.get(colour, colour)))
            if colour in ("typed", "good", "bad"):
                fmt.setFontWeight(QFont.Weight.DemiBold)
            self._formats[colour] = fmt
        return self._formats[colour]

    def columns(self) -> int:
        width = self.viewport().width() - 2 * int(self.document().documentMargin())
        return max(20, int(width / max(1.0, self._advance())))

    def _advance(self) -> float:
        from PySide6.QtGui import QFontMetricsF

        return QFontMetricsF(self.mono).horizontalAdvance("0" * 50) / 50

    def show_lines(self, lines: list[list[tuple[str, str]]], unfinished: str = "") -> None:
        """Lines of (text, colour), then the one that isn't finished: it's replaced the next time."""
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.beginEditBlock()
        if self._open_line:
            cur.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cur.removeSelectedText()
        for line in lines[-KEEP_LINES:]:
            for text, colour in line:
                cur.insertText(text, self._format(colour))
            cur.insertBlock()
        if unfinished:
            cur.insertText(unfinished, self._format("out"))
        self._open_line = bool(unfinished)
        cur.endEditBlock()
        self.to_newest()

    def empty(self) -> None:
        self.clear()
        self._open_line = False
        self._follow = True

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt): the lines of an old screen, faint and still
        super().paintEvent(event)
        p = QPainter(self.viewport())
        p.setPen(QColor(0, 0, 0, 46))
        r = event.rect()
        for y in range(r.top() - r.top() % 3, r.bottom() + 1, 3):
            p.drawLine(r.left(), y, r.right(), y)
        p.end()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt)
        ctrl = event.modifiers() & Qt.KeyboardModifier.ControlModifier
        if event.key() in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) or (
                ctrl and event.key() in (Qt.Key.Key_A, Qt.Key.Key_C) and (
                    event.key() == Qt.Key.Key_A or self.textCursor().hasSelection())):
            super().keyPressEvent(event)
        else:
            self.typed.emit(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().mouseReleaseEvent(event)
        if not self.textCursor().hasSelection():
            self.typed.emit(None)  # a click: on with typing

    def canInsertFromMimeData(self, data) -> bool:  # noqa: N802 (Qt)
        return data.hasUrls()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 (Qt)
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    dragMoveEvent = dragEnterEvent  # noqa: N815 (Qt)

    def dropEvent(self, event) -> None:  # noqa: N802 (Qt)
        self.dropped.emit([u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()])
        event.acceptProposedAction()


class Line(QLineEdit):
    """Where the user types: Up and Down go through what was typed before, Ctrl+C stops what runs."""

    interrupt = Signal()
    end = Signal()
    clear_screen = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("retroLine")
        self.setFrame(False)
        self.history: list[str] = []
        self._at = 0
        self._draft = ""

    def remember(self, text: str) -> None:
        if text and self.history[-1:] != [text]:
            self.history = [*self.history, text][-200:]
        self._at, self._draft = len(self.history), ""

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt)
        ctrl = event.modifiers() == Qt.KeyboardModifier.ControlModifier
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            to = self._at + (-1 if key == Qt.Key.Key_Up else 1)
            if 0 <= to <= len(self.history):
                if self._at == len(self.history):
                    self._draft = self.text()
                self._at = to
                self.setText(self.history[to] if to < len(self.history) else self._draft)
        elif ctrl and key == Qt.Key.Key_C and not self.hasSelectedText():
            self.interrupt.emit()
        elif ctrl and key == Qt.Key.Key_D and not self.text():
            self.end.emit()
        elif ctrl and key == Qt.Key.Key_L:
            self.clear_screen.emit()
        else:
            super().keyPressEvent(event)


class ConsolePage(QWidget):
    folds_terminal = True  # one terminal on this page is enough: the live one next to it folds away
    _arrived = Signal()

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.session: us.Session | None = None
        self.folder = Path.home()
        self._screen_text = us.Screen()
        self._asked: us.Command | None = None  # waits for "yes"
        self._stop_asked = False
        self._began = False
        lay = QVBoxLayout(self)
        frame = QFrame()
        frame.setObjectName("retroBox")
        box = QVBoxLayout(frame)
        box.setContentsMargins(14, 12, 10, 10)
        box.setSpacing(4)
        self.view = Screen()
        self.view.setMinimumHeight(220)
        box.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.setSpacing(4)
        row.setContentsMargins(4, 0, 0, 0)  # under the text above
        self.prompt = QLabel()
        self.prompt.setObjectName("retroPrompt")
        self.prompt.setTextFormat(Qt.TextFormat.PlainText)
        self.line = Line()
        for w in (self.prompt, self.line):
            w.setFont(self.view.mono)
            w.setStyleSheet(f'font-family: "{self.view.mono.family()}"; font-size: {self.view.mono.pointSizeF():g}pt;')
        self.line.setAccessibleName(tr("Command"))
        row.addWidget(self.prompt)
        row.addWidget(self.line, 1)
        box.addLayout(row)
        lay.addWidget(frame, 1)
        lay.addSpacing(8)
        below = QHBoxLayout()
        self.file_btn = QPushButton(tr("Insert file..."))
        self.file_btn.setToolTip(tr("Put a file's full path into the command. You can also drop a file on the screen."))
        self.stop_btn = QPushButton(tr("Stop"))
        self.stop_btn.setToolTip("Ctrl+C")
        self.copy_btn = QPushButton(tr("Copy"))
        self.copy_btn.setToolTip(tr("Copy everything on the screen"))
        self.clear_btn = QPushButton(tr("Clear"))
        below.addWidget(self.file_btn)
        below.addWidget(self.stop_btn)
        below.addStretch(1)
        below.addWidget(self.copy_btn)
        below.addWidget(self.clear_btn)
        lay.addLayout(below)

        self._soon = QTimer(self, interval=40, singleShot=True)
        self._soon.timeout.connect(self._pump)
        self._arrived.connect(lambda: self._soon.isActive() or self._soon.start())
        self.line.returnPressed.connect(self._enter)
        self.line.interrupt.connect(self.interrupt)
        self.line.end.connect(lambda: self.session and self.session.end_input())
        self.line.clear_screen.connect(self.clear)
        self.view.typed.connect(self._typed_on_screen)
        self.view.dropped.connect(self.insert_files)
        self.file_btn.clicked.connect(self._pick_file)
        self.stop_btn.clicked.connect(self.interrupt)
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.view.toPlainText()))
        self.clear_btn.clicked.connect(self.clear)
        self._show_prompt()

    # --- the screen ------------------------------------------------------------------

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        QTimer.singleShot(0, self._shown)

    def _shown(self) -> None:
        if not self.isVisible():
            return
        if not self._began:  # now the width is known
            self._began = True
            self.greet()
        self.line.setFocus()

    def greet(self) -> None:
        logo = LOGO if self.view.columns() >= max(map(len, LOGO)) else SMALL_LOGO
        shades = LOGO_SHADES if logo is LOGO else LOGO_SHADES[::2] + LOGO_SHADES[-1:]
        lines = [[(text, shade)] for text, shade in zip(logo, shades, strict=True)]
        release = next((v for v in map(tools.tools_version, cmdwindow.tool_folders()) if v), "")
        lines += [[], [(f"{about.APP} {__version__} by {about.DEVELOPER}", "typed")],
                  [("adb and fastboot are ready" + (f", platform-tools {release}." if release else "."), "out")],
                  [("Commands go straight to the phone. Type help for examples.", "out")], []]
        self.view.show_lines(lines)

    def say(self, text: str, colour: str = "note") -> None:
        self.view.show_lines([[(t, colour)] for t in text.splitlines()], self._unfinished())

    def _unfinished(self) -> str:
        """The phone's own prompt is shown in front of the line to type in, not on the screen."""
        return "" if self.session is None or self.session.cmd.shell else self._screen_text.line

    def clear(self) -> None:
        self.view.empty()
        self.line.setFocus()

    def _show_prompt(self) -> None:
        if self._asked is not None:
            text = tr("Type yes to go on:")
        elif self.session is None:
            text = f"{self.folder}>"
        else:
            text = self._screen_text.line.rstrip() if self.session.cmd.shell else ""
        self.prompt.setToolTip(text)
        self.prompt.setText(text if len(text) <= 44 else "..." + text[-41:])
        self.stop_btn.setEnabled(self.session is not None)

    def _typed_on_screen(self, event) -> None:
        self.line.setFocus()
        if event is not None:
            QApplication.sendEvent(self.line, event)

    # --- files -----------------------------------------------------------------------

    def _pick_file(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, tr("Insert file"), str(self.folder))
        self.insert_files(files)

    def insert_files(self, files: list[str]) -> None:
        names = [str(Path(f)) for f in files]
        text = " ".join(f'"{n}"' if " " in n or "'" in n else n for n in names)
        if text:
            before = self.line.text()[:self.line.cursorPosition()]
            self.line.insert((" " if before and not before.endswith(" ") else "") + text)
        self.line.setFocus()

    # --- commands ----------------------------------------------------------------------

    def _enter(self) -> None:
        text = self.line.text()
        self.line.clear()
        self.view.to_newest(really=True)
        if self.session is not None and self.session.cmd.shell:
            self.line.remember(text)
            if self.win.writing or self.win.busy:
                self.say(self._busy_text(), "warn")
            else:
                self.session.send(text + "\n")  # the phone's terminal shows it
            return
        self.view.show_lines([[(self.prompt.text() + " ", "prompt"), (text, "typed")]], self._unfinished())
        if self.session is not None:
            self.session.send(text + "\n")
            return
        if self._asked is not None:
            cmd, self._asked = self._asked, None
            if text.strip().lower() == "yes":
                self.start(cmd)
            else:
                self.say(tr("Nothing was done."))
            self._show_prompt()
            return
        self.line.remember(text.strip())
        self.run(text)

    def run(self, text: str) -> None:
        try:
            cmd = us.parse(text)
        except us.NotRecognised as e:
            self.say(str(e), "bad")
            return
        if cmd is None:
            return
        if cmd.tool in us.OWN:
            {"help": self._help, "cls": self.clear, "clear": self.clear, "cd": lambda: self._cd(cmd.rest)}[cmd.tool]()
            return
        verdict = us.check(cmd, self._never_flash)
        if verdict.refuse:
            self.say(verdict.refuse, "bad")
        elif verdict.ask:
            self._asked = cmd
            self.say(verdict.ask, "warn")
            self._show_prompt()
        else:
            self.start(cmd)

    def _never_flash(self, partition: str) -> bool:
        session = self.win.session
        return load("oplus-generic").is_never_flash(partition) or (
            session is not None and session.profile.is_never_flash(partition))

    @staticmethod
    def _busy_text() -> str:
        return tr("OPxFlasher is working with the phone. Wait until it's finished.")

    def start(self, cmd: us.Command) -> None:
        if self.win.writing or self.win.busy:  # adb too: a reboot or kill-server would cut off a backup or an install
            self.say(self._busy_text(), "warn")
            return
        try:
            session = us.Session(cmd, self.folder, self._tell, min(200, self.view.columns()))
        except tools.ToolNotFound:
            self.say(tr("adb and fastboot aren't on this PC yet: Tools > Download adb and fastboot."), "bad")
            return
        except (OSError, tools.PhoneBusy) as e:
            self.say(str(e), "bad")
            return
        self.session = session
        self._stop_asked = False
        self._screen_text = us.Screen()
        if cmd.tool == "fastboot":  # nothing else of the app may talk to the bootloader meanwhile
            self.win._set_busy(True)
        self._show_prompt()

    def _tell(self) -> None:
        try:
            self._arrived.emit()  # from the command's own threads
        except RuntimeError:
            pass  # the window is gone

    def _pump(self) -> None:
        s = self.session
        if s is None:
            return
        lines = [self._coloured(t) for t in self._screen_text.feed(s.take())]
        over = s.done
        if over:
            if self._screen_text.line:
                lines.append(self._coloured(self._screen_text.line))
            self._screen_text = us.Screen()
            self.session = None
            if s.cmd.shell:
                lines.append([(tr("The phone's shell is closed."), "note")])
            elif s.code:
                lines.append([(tr("Ended with code") + f" {s.code}", "note")])
        self.view.show_lines(lines, self._unfinished())
        self._show_prompt()
        if over and s.cmd.tool == "fastboot":
            self.win._set_busy(False)

    @staticmethod
    def _coloured(text: str) -> list[tuple[str, str]]:
        return [(part, "good" if part == "OKAY" else "bad" if WORDS.fullmatch(part) else "out")
                for part in WORDS.split(text) if part]

    @property
    def flashing(self) -> bool:
        """A fastboot command runs that may be writing."""
        return self.session is not None and us.writes(self.session.cmd)

    def interrupt(self) -> None:
        if self._asked is not None:
            self._asked = None
            self.say(tr("Nothing was done."))
        elif self.session is None:
            self.line.clear()
        elif self.flashing and not self._stop_asked:
            self._stop_asked = True
            self.say(tr("If it's writing now, stopping leaves that partition half written. Press Ctrl+C or Stop again to "
                        "stop anyway."), "warn")
        else:
            self.session.interrupt()
        self._show_prompt()
        self.line.setFocus()

    def close_down(self) -> None:
        if self.session is not None:
            self.session.stop()

    def _cd(self, where: str) -> None:
        where = where.strip().strip('"')
        if where.lower().startswith("/d "):
            where = where[3:].strip().strip('"')
        if not where:
            self.say(str(self.folder), "out")
            return
        if os.name == "nt" and len(where) == 2 and where[1] == ":":
            where += "\\"
        to = (self.folder / Path(where).expanduser()).resolve()
        if not to.is_dir():
            self.say(tr("No such folder:") + f" {to}", "bad")
            return
        self.folder = to
        self._show_prompt()

    def _help(self) -> None:
        rows = (("adb devices", tr("phones connected in Android or recovery")),
                ("adb shell", tr("a shell on the phone; exit leaves it")),
                ("adb reboot bootloader", tr("restart into fastboot")),
                ("adb push FILE /sdcard/Download/", tr("copy a file to the phone")),
                ("adb logcat", tr("the phone's log; Ctrl+C stops it")),
                ("fastboot devices", tr("phones connected in fastboot")),
                ("fastboot getvar all", tr("what the bootloader says")),
                ("fastboot flash boot boot.img", tr("write one image")),
                ("cd FOLDER", tr("go to the folder your files are in")),
                ("cls", tr("clear the screen")))
        lines = [[(f"  {a:<34}", "typed"), (b, "out")] for a, b in rows]
        lines += [[], [(tr("Only adb and fastboot run here. fastboot commands that erase the phone ask first; those that lock "
                           "the bootloader or write the phone's identity partitions are refused."), "note")],
                  [(tr("adb isn't checked: with root, adb shell can change anything on the phone."), "warn")],
                  [(tr("Programs that draw the whole screen (top, vi) need Tools > Open Command Prompt window."), "note")]]
        self.view.show_lines(lines)
