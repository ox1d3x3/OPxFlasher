"""The question OPxFlasher asks itself when an AI program that doesn't ask wants to remove apps.

A program of its own (`OPxFlasher mcp-ask`), started by the MCP server: the question comes in as JSON on stdin,
the answer goes out as the exit code: 0 = remove, 1 = don't. Closing the window or doing nothing is a no.
"""

from __future__ import annotations

import json
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout

from opx.gui import theme
from opx.gui.boxes import Dialog
from opx.i18n import tr

OPEN_MINUTES = 15


class AskWindow(Dialog):
    def __init__(self, question: dict):
        super().__init__(None)
        apps = [str(a) for a in question.get("apps", [])]
        self.setWindowTitle(tr("Remove apps?"))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.resize(620, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        head = QLabel(f"{question.get('client') or 'An AI'} wants to remove {len(apps)} app(s) from "
                      f"{question.get('model') or 'your phone'}")
        theme.role(head, "title")
        head.setWordWrap(True)
        layout.addWidget(head)
        about = QLabel(tr("They're removed for your user only. You can put them back in OPxFlasher under Apps, or by "
                          "asking the AI."))
        if own := question.get("no_undo"):
            about.setText(about.text() + "\n" + tr("Installed from a store, so to have these back you install them "
                                                   "again:") + " " + ", ".join(str(o) for o in own))
        about.setWordWrap(True)
        theme.tone(about, "muted")
        layout.addWidget(about)
        self.apps = QListWidget()
        self.apps.setWordWrap(True)
        self.apps.setSelectionMode(QListWidget.SelectionMode.NoSelection)  # to read, not to pick from
        self.apps.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.apps.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for a in apps:
            package, _, what = a.partition(" = ")
            self.apps.addItem(f"{what}\n{package}" if what else package)
        layout.addWidget(self.apps, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.no = QPushButton(tr("Don't remove"))
        self.no.setDefault(True)
        self.no.clicked.connect(self.reject)
        self.yes = QPushButton(tr("Remove") + f" ({len(apps)})")
        self.yes.setObjectName("danger")
        self.yes.setAutoDefault(False)
        self.yes.clicked.connect(self.accept)
        row.addWidget(self.no)
        row.addWidget(self.yes)
        layout.addLayout(row)
        self._limit = QTimer(self, interval=OPEN_MINUTES * 60_000, singleShot=True)
        self._limit.timeout.connect(self.reject)
        self._limit.start()


def _question() -> dict:
    from opx.mcp_server import _stdio

    data = json.loads(_stdio()[0].read() or b"{}")
    return data if isinstance(data, dict) else {}


def main() -> int:
    question = _question()
    if not question.get("apps"):
        return 2
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("OPxFlasher")
    app.setStyle("Fusion")
    from opx import i18n
    from opx.gui.app import app_icon

    i18n.load()
    app.setWindowIcon(app_icon())
    theme.apply(app)
    window = AskWindow(question)
    window.show()
    window.raise_()
    window.activateWindow()
    return 0 if window.exec() == AskWindow.DialogCode.Accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
