"""The phone on the Phone page: a still picture whose screen shows the mode the phone is in."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from opx.gui import theme

# state -> (screen colours top / bottom, words on the screen, caption)
STATES = {
    "none": ("", "", "", "No phone"),
    "checking": ("", "", "", "Looking..."),
    "android": ("#2fb457", "#0f5c3a", "Android", "Android"),
    "unauthorized": ("#e8a02a", "#8a4b0c", "Allow USB\ndebugging", "Waiting"),
    "offline": ("#e8a02a", "#8a4b0c", "Offline", "Reconnect"),
    "recovery": ("#a45be0", "#46207a", "Recovery", "Recovery"),
    "sideload": ("#a45be0", "#46207a", "Sideload", "Recovery"),
    "bootloader": ("#ef7f2e", "#8c2f0d", "Fastboot", "Bootloader"),
    "fastbootd": ("#3b8cf5", "#173a86", "Fastbootd", "fastbootd"),
    "edl": ("#ea4a4a", "#7a1420", "9008", "EDL (9008)"),
}


def state_for(device) -> str:
    """The picture's state for a dev.Device (or None)."""
    if device is None:
        return "none"
    if device.transport == "fastboot":
        return "fastbootd" if device.state == "fastbootd" else "bootloader"
    return {"device": "android"}.get(device.state, device.state if device.state in STATES else "offline")


class PhoneView(QWidget):
    W, H = 104, 208

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.W, self.H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.state = "none"
        theme.notifier.changed.connect(self.update)

    def set_state(self, state: str) -> None:
        state = state if state in STATES else "none"
        if state != self.state:
            self.state = state
            self.setToolTip(STATES[state][3])
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        top, bottom, words, _caption = STATES[self.state]
        body = QRectF(3, 2, self.W - 6, self.H - 4)
        # frame: a metal edge, then the black border around the screen
        edge = QLinearGradient(body.topLeft(), body.bottomRight())
        light, dark = ("#8b8b93", "#4b4b52") if theme.is_dark() else ("#c9c9d0", "#8f8f97")
        edge.setColorAt(0, QColor(light))
        edge.setColorAt(1, QColor(dark))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(dark))
        p.drawRoundedRect(QRectF(body.right() - 1, 58, 3, 24), 1.5, 1.5)  # power key
        p.setBrush(edge)
        p.drawRoundedRect(body, 19, 19)
        p.setBrush(QColor("#08080a"))
        p.drawRoundedRect(body.adjusted(2, 2, -2, -2), 17, 17)
        screen = body.adjusted(5.5, 5.5, -5.5, -5.5)
        clip = QPainterPath()
        clip.addRoundedRect(screen, 13.5, 13.5)
        if top:
            wall = QLinearGradient(screen.topLeft(), screen.bottomRight())
            wall.setColorAt(0, QColor(top))
            wall.setColorAt(1, QColor(bottom))
            p.fillPath(clip, wall)
            p.save()
            p.setClipPath(clip)
            p.setBrush(QColor(255, 255, 255, 26))
            p.drawEllipse(QPointF(screen.right() - 6, screen.top() + 26), 58, 58)
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawEllipse(QPointF(screen.left() + 10, screen.bottom() - 14), 66, 66)
            p.restore()
        else:
            p.fillPath(clip, QColor("#17171a"))
        p.setBrush(QColor("#08080a"))
        p.drawEllipse(QPointF(body.center().x(), screen.top() + 9), 3.4, 3.4)  # camera
        if words:
            f = QFont(self.font())
            f.setWeight(QFont.Weight.DemiBold)
            f.setPixelSize(12 if "\n" in words else 14)
            p.setFont(f)
            p.setPen(QPen(QColor("white")))
            p.drawText(screen, Qt.AlignmentFlag.AlignCenter, words)
        p.end()
