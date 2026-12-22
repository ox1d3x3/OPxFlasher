"""The "How to flash" choice at the top of the flash window, made to be seen.

Two big cards (A: from the PC, B: inside the custom recovery), the chosen one lit up, a NEW badge on B.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from opx.gui import theme
from opx.gui.boxes import QRadioButton
from opx.i18n import tr


class RouteCard(QFrame):
    """One route: its radio button, what it does, and why it's unavailable (if it is). A click anywhere picks it."""

    def __init__(self, radio: QRadioButton, text: str, badge: str = "", blocked: str = ""):
        super().__init__()
        self.setObjectName("routeCard")
        self.radio = radio
        self.setCursor(Qt.CursorShape.PointingHandCursor if not blocked else Qt.CursorShape.ArrowCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(radio)
        if badge:
            b = QLabel(badge)
            b.setObjectName("routeBadge")
            top.addWidget(b)
        top.addStretch(1)
        lay.addLayout(top)
        note = QLabel(text)
        note.setWordWrap(True)
        note.setContentsMargins(22, 0, 0, 0)
        theme.tone(note, "muted")
        lay.addWidget(note)
        if blocked:
            radio.setEnabled(False)
            why = QLabel(tr("Not possible now:") + " " + blocked)
            why.setWordWrap(True)
            why.setContentsMargins(22, 0, 0, 0)
            theme.tone(why, "warn")
            lay.addWidget(why)
        self.setProperty("blocked", bool(blocked))
        radio.toggled.connect(self._sync)
        self._sync()

    def _sync(self, *_):
        self.setProperty("selected", self.radio.isChecked())
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event):  # noqa: N802 (Qt)
        if self.radio.isEnabled():
            self.radio.setChecked(True)
        super().mousePressEvent(event)


class RouteBox(QGroupBox):
    install_recovery = Signal()

    def __init__(self, rec_name: str, blocker: str = ""):
        super().__init__(tr("Choose how to flash"))
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        sub = QLabel(tr("Two ways to get this ROM onto the phone. Pick one before you go on."))
        theme.tone(sub, "muted")
        sub.setWordWrap(True)
        lay.addWidget(sub)

        self.route_pc = QRadioButton(tr("A. From the PC (fastboot / fastbootd)"))
        self.route_rec = QRadioButton(tr("B. Inside the custom recovery") + f" ({rec_name})")
        self.card_pc = RouteCard(self.route_pc, tr(
            "The PC writes every partition over USB. Works with the stock recovery; changing region and wiping "
            "data are possible."))
        self.card_rec = RouteCard(self.route_rec, tr("OPxFlasher makes a recovery zip that keeps") + f" {rec_name}, "
                                  + tr("copies it to the phone (about 10 GB free needed) and checks it there. The "
                                       "phone restarts into the recovery and you press Install: the phone writes "
                                       "everything itself, the cable only carried the copy. Same variant only; your "
                                       "data stays."), badge=tr("NEW"), blocked=blocker)
        # one choice: the radios sit in different cards, so Qt doesn't make them exclusive by itself
        self.group = QButtonGroup(self)
        self.group.addButton(self.route_pc)
        self.group.addButton(self.route_rec)
        self.route_pc.setChecked(True)
        lay.addWidget(self.card_pc)
        lay.addWidget(self.card_rec)

        rec_row = QHBoxLayout()
        rec_tip = QLabel(tr("Recommended for both: install") + f" {rec_name} " + tr(
            "first (from its official page). It gave the cleanest flashes on the OnePlus 13. Skip it to keep the "
            "stock recovery (route A)."))
        rec_tip.setWordWrap(True)
        theme.tone(rec_tip, "soft")
        self.rec_btn = QPushButton(tr("Install") + f" {rec_name}...")
        self.rec_btn.setToolTip(tr("Opens the official download page and loads the file you downloaded (zip or "
                                   "recovery.img); written to recovery on both slots"))
        self.rec_btn.clicked.connect(self.install_recovery)
        rec_row.addWidget(rec_tip, 1)
        rec_row.addWidget(self.rec_btn)
        lay.addLayout(rec_row)
