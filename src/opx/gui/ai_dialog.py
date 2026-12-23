"""Let an AI do it: connect OPxFlasher to the AI programs on this PC."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout

from opx import ai_clients
from opx.gui import theme
from opx.gui.boxes import Dialog, scroll_body
from opx.i18n import tr

FIRST_WORDS = "Debloat my phone"


class _Row(QFrame):
    """One program: its name, whether it's connected, and the one thing to do about it."""

    def __init__(self, dialog: AiDialog, c: ai_clients.Client):
        super().__init__(dialog)
        self.dialog, self.c = dialog, c
        self.setObjectName("downloadCard")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 12, 12)
        lay.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(3)
        top = QHBoxLayout()
        self.name = QLabel(f"<b>{c.title}</b>")
        self.state = QLabel()
        theme.tone(self.state, "muted")
        top.addWidget(self.name)
        top.addWidget(self.state)
        top.addStretch(1)
        words.addLayout(top)
        self.about = QLabel()
        self.about.setWordWrap(True)
        theme.tone(self.about, "muted")
        words.addWidget(self.about)
        lay.addLayout(words, 1)
        self.btn = QPushButton()
        self.btn.clicked.connect(self._go)
        lay.addWidget(self.btn)
        self.refresh()

    def refresh(self, after: str = "") -> None:
        st = ai_clients.state(self.c)
        text, tone, button = {
            "connected": (tr("Connected"), "good", tr("Connect again")),
            "old": (tr("Starts another OPxFlasher"), "warn", tr("Update")),
            "ready": (tr("Found on this PC"), "info", tr("Connect")),
            "": (tr("Found on this PC"), "info", tr("Copy command")),
            "missing": (tr("Not found on this PC"), "muted",
                        tr("Copy command") if self.c.how == "command" else tr("Copy config")),
        }[st]
        self.state.setText(text)
        theme.tone(self.state, tone)
        self.btn.setText(button)
        theme.role(self.btn, "primary" if st in ("ready", "old") else "")
        kind = tr("Runs models on this PC.") + " " if self.c.local else ""
        asks = tr("Asks you before it removes anything.") if self.c.asks else \
            tr("OPxFlasher asks you before anything is removed.")
        self.about.setText(after or kind + asks)

    def _go(self) -> None:
        if self.c.how == "command" or ai_clients.state(self.c) == "missing":
            QApplication.clipboard().setText(ai_clients.snippet(self.c))
            self.dialog.say(f"{self.c.title}: copied to the clipboard")
            where = tr("Copied. Paste it in a terminal (PowerShell) and press Enter.") if self.c.how == "command" else \
                tr("Copied. Paste it in the program's MCP settings.")
            self.refresh(f"{where} {self.c.after}")
            return
        try:
            path, backup = ai_clients.add(self.c)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, self.c.title, str(e))
            return
        self.dialog.say(f"{self.c.title}: added OPxFlasher to {path}" + (f" (old file: {backup.name})" if backup else ""))
        self.refresh(self.c.after)


class AiDialog(Dialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Let an AI do it"))
        self.resize(720, 680)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        head = QLabel(tr("Connect your AI once. From then on, plug in the phone and tell it:"))
        head.setWordWrap(True)
        layout.addWidget(head)
        say = QHBoxLayout()
        self.words = QLabel(f"<b>{FIRST_WORDS}</b>")
        self.copy_btn = QPushButton(tr("Copy"))
        self.copy_btn.clicked.connect(self._copy_words)
        say.addWidget(self.words)
        say.addWidget(self.copy_btn)
        say.addStretch(1)
        layout.addLayout(say)
        about = QLabel(tr("It gets OPxFlasher's own advice for your phone: what can go, what each app does, and what to "
                          "ask you about. It can only look at apps, remove them for your user and put them back. It "
                          "can't flash, wipe or reboot, and protected apps stay protected."))
        about.setWordWrap(True)
        theme.tone(about, "muted")
        layout.addWidget(about)
        _area, body = scroll_body(layout)
        order = {"old": 0, "connected": 1, "ready": 2, "": 2, "missing": 3}
        self.rows = [_Row(self, c) for c in sorted(ai_clients.CLIENTS, key=lambda c: order[ai_clients.state(c)])]
        for r in self.rows:
            body.addWidget(r)
        body.addStretch(1)
        foot = QHBoxLayout()
        note = QLabel(tr("Another program that speaks MCP? Copy the config."))
        note.setWordWrap(True)
        theme.tone(note, "muted")
        foot.addWidget(note, 1)
        self.other_btn = QPushButton(tr("Copy config"))
        self.other_btn.clicked.connect(self._copy_other)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.accept)
        foot.addWidget(self.other_btn)
        foot.addWidget(close)
        layout.addLayout(foot)
        self._copied = QTimer(self, interval=1500, singleShot=True)
        self._copied.timeout.connect(lambda: self.copy_btn.setText(tr("Copy")))

    def say(self, text: str) -> None:
        self.win.say(text)

    def _copy_words(self) -> None:
        QApplication.clipboard().setText(FIRST_WORDS)
        self.copy_btn.setText(tr("Copied"))
        self._copied.start()

    def _copy_other(self) -> None:
        # --confirm: we don't know whether that program asks
        QApplication.clipboard().setText(ai_clients.snippet(ai_clients.client("anythingllm")))
        self.say("MCP config copied to the clipboard")
