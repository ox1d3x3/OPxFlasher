"""Waiting for the phone during a flash: what it should show, what OPxFlasher sees, what to do.

Shown when a mode switch (bootloader <-> fastbootd, or a dropped USB link) takes longer than a few seconds.
There's no timeout behind it: the flash waits until the phone is seen in the right mode and the owner
continues (or it continues by itself after a short countdown), or until the owner stops it. Windows often
misses the switch to fastbootd until the cable is plugged in again, so that's the first thing it suggests.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from opx.i18n import tr

AUTO_CONTINUE = 3  # seconds

WANT_TEXT = {
    "bootloader": "the bootloader",
    "fastbootd": "fastbootd",
    "fastboot": "fastboot mode",
}

SCREEN_HINT = {
    "bootloader": "The phone shows the fastboot / bootloader screen (START, Restart bootloader, Recovery mode ...).",
    "fastbootd": "The phone shows fastbootd: a recovery-style screen with 'fastbootd' at the top (sometimes a "
                 "language choice first: leave it, don't tap anything).",
    "fastboot": "The phone shows the bootloader or fastbootd screen.",
}

STATE_TEXT = {
    "": ("Not seen on USB", "#ff6b63"),
    "silent": ("Listed, but not answering: unplug the cable and plug it back in", "#f0c24b"),
    "bootloader": ("Seen in the bootloader", "#7fb2ff"),
    "fastbootd": ("Seen in fastbootd", "#7fb2ff"),
    "android": ("The phone started Android", "#f0c24b"),
    "recovery": ("The phone is in a recovery (adb)", "#f0c24b"),
    "sideload": ("The phone is in sideload mode", "#f0c24b"),
}

STATE_STYLE = ("font-size:14px; font-weight:700; padding:8px; border-radius:8px; "
               "background:rgba(255,255,255,8); color:{colour}")

REPLUG_AFTER = 8
STUCK_AFTER = 45


class WaitDialog(QDialog):
    def __init__(self, parent, want: str, why: str, command):
        super().__init__(parent)
        self.setWindowTitle(tr("Waiting for the phone"))
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)  # Stop is the way out
        self.resize(560, 330)
        self.want, self.command = want, command
        self.ok = False
        self.countdown = 0
        layout = QVBoxLayout(self)
        head = QLabel(f"<h3>{tr('Waiting for the phone in')} {tr(WANT_TEXT.get(want, want))}</h3>"
                      + (f"<span style='color:#9aa3b5'>{why[:1].upper() + why[1:]}.</span>" if why else ""))
        head.setWordWrap(True)
        layout.addWidget(head)
        screen = QLabel(tr(SCREEN_HINT.get(want, "")))
        screen.setWordWrap(True)
        layout.addWidget(screen)
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setStyleSheet(STATE_STYLE.format(colour="#cfd8ea"))
        layout.addWidget(self.state)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#cfd8ea")
        layout.addWidget(self.hint)
        layout.addStretch(1)
        row = QHBoxLayout()
        self.elapsed = QLabel()
        self.elapsed.setStyleSheet("color:#9aa3b5")
        row.addWidget(self.elapsed)
        row.addStretch(1)
        self.stop_btn = QPushButton(tr("Stop flashing"))
        self.stop_btn.setToolTip(tr("Stop here: nothing more is written, and Resume carries on from this step"))
        self.stop_btn.clicked.connect(self._stop)
        self.check_btn = QPushButton(tr("Check now"))
        self.check_btn.clicked.connect(lambda: self.command("check"))
        self.go_btn = QPushButton(tr("Continue flashing"))
        self.go_btn.setObjectName("primary")
        self.go_btn.setEnabled(False)
        self.go_btn.clicked.connect(self._continue)
        for b in (self.stop_btn, self.check_btn, self.go_btn):
            row.addWidget(b)
        layout.addLayout(row)
        self.tick = QTimer(self, interval=1000)
        self.tick.timeout.connect(self._tick)
        self.update_status("", False, 0)

    def update_status(self, state: str, ok: bool, elapsed: int) -> None:
        text, colour = STATE_TEXT.get(state, (state, "#cfd8ea"))
        if ok:
            text, colour = f"{text}: ready", "#5fd38d"
        self.state.setText(text)
        self.state.setStyleSheet(STATE_STYLE.format(colour=colour))
        self.elapsed.setText(tr("Waiting") + f" {elapsed} s")
        self.hint.setText(tr("Found it. The flash carries on by itself in a moment, or press Continue flashing.")
                          if ok else self._hint(state, elapsed))
        if ok and not self.ok:
            self.countdown = AUTO_CONTINUE
            self.tick.start()
        elif not ok:
            self.tick.stop()
        self.ok = ok
        self.go_btn.setEnabled(ok)
        self._label_go()

    def _hint(self, state: str, elapsed: int) -> str:
        if state == "android":
            return tr("Don't use the phone. Put it back in the bootloader: hold Volume down + Power until the fastboot "
                      "screen shows, then press Check now. The flash carries on where it stopped.")
        if state in ("bootloader", "fastbootd") and state != self.want and self.want != "fastboot":
            return tr("Still switching. If the screen already shows") + f" {tr(WANT_TEXT[self.want])}, " + tr(
                "unplug the USB cable, plug it back in and press Check now.")
        if state == "silent" or elapsed >= REPLUG_AFTER:
            text = tr("Unplug the USB cable and plug it back in, then press Check now. Leave the phone as it is: "
                      "don't restart it. Windows often misses the switch until the cable is plugged in again. A port "
                      "on the PC itself (rear / motherboard) is more reliable than a hub or the case's front port.")
            if self.want == "fastbootd" and elapsed >= STUCK_AFTER:
                text += "\n\n" + tr(
                    "If the phone keeps restarting or never reaches fastbootd: fastbootd runs from the recovery "
                    "partition, and a recovery made for another build may not start. Press Stop flashing, write this "
                    "ROM's recovery.img to recovery (both slots) from the bootloader, then Resume.")
            return text
        return tr("This usually takes a few seconds.")

    def _tick(self) -> None:
        self.countdown -= 1
        if self.countdown <= 0:
            self.tick.stop()
            self._continue()
        else:
            self._label_go()

    def _label_go(self) -> None:
        text = tr("Continue flashing")
        if self.ok and self.tick.isActive():
            text += f" ({self.countdown})"
        self.go_btn.setText(text)

    def _continue(self) -> None:
        if self.ok:
            self.tick.stop()
            self.go_btn.setEnabled(False)
            self.command("continue")

    def _stop(self) -> None:
        self.tick.stop()
        self.stop_btn.setEnabled(False)
        self.go_btn.setEnabled(False)
        self.command("stop")

    def keyPressEvent(self, event):  # noqa: N802 (Qt): Esc doesn't close it silently
        if event.key() != Qt.Key.Key_Escape:
            super().keyPressEvent(event)
