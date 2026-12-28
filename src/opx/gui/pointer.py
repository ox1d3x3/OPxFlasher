"""A soft pulsing ring around the one thing that's needed next, so nobody has to search for it."""

from __future__ import annotations

import math
import sys

from PySide6.QtCore import QElapsedTimer, QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QRegion
from PySide6.QtWidgets import QWidget

from opx.gui import theme

ROOM = 7  # how far the ring grows around its target
BEAT = 1700  # ms
NUDGE = 900  # ms: the stronger flash after a click on "what's next"


def calm() -> bool:
    """Animations are switched off in Windows (Accessibility > Visual effects): the ring stands still."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        on = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
        return not on.value
    except Exception:  # noqa: BLE001 (only decoration)
        return False


class Pointer(QWidget):
    """Lies over `host` and draws a ring around one of the widgets in it. Clicks go through it. It has one timer of
    its own, which runs only while there's something to point at in view."""

    def __init__(self, host: QWidget, radius: int = 12):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.radius = radius
        self.target: QWidget | None = None
        self._still = calm()
        self._clock = QElapsedTimer()
        self._clock.start()
        self._nudged = -NUDGE
        self._timer = QTimer(self, interval=250 if self._still else 45)
        self._timer.timeout.connect(self._tick)
        host.installEventFilter(self)
        self.hide()

    def point(self, target: QWidget | None) -> None:
        if target is not self.target:
            self.target = target
            self._clock.restart()
            self._nudged = -NUDGE
        if target is None:
            self._timer.stop()
            self.hide()
            return
        self._timer.start()
        self._tick()

    def eventFilter(self, host, event) -> bool:  # noqa: N802 (Qt)
        if event.type() == QEvent.Type.Show and self.target is not None:
            self._timer.start()
        elif event.type() == QEvent.Type.Hide:
            self._timer.stop()  # started again when it's shown
        return super().eventFilter(host, event)

    def nudge(self) -> None:
        self._nudged = self._clock.elapsed()
        self._tick()

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    @property
    def _on_red(self) -> bool:
        """Around a main button, which has the ring's own colour already."""
        return self.target is not None and self.target.objectName() in ("primary", "danger")

    def _place(self) -> QRect | None:
        """The target's place in the host, or None while it isn't in view."""
        t, host = self.target, self.parentWidget()
        try:
            if t is None or not host.isVisible() or not t.isVisible() or not host.isAncestorOf(t) \
                    or t.visibleRegion().isEmpty():
                return None
            place = QRect(t.mapTo(host, QPoint(0, 0)), t.size())
            return place.adjusted(-2, -2, 2, 2) if self._on_red else place
        except RuntimeError:  # the target was deleted
            self.target = None
            return None

    def _tick(self) -> None:
        place = self._place()
        if place is None:
            self.hide()
            return
        outer = place.adjusted(-ROOM - 1, -ROOM - 1, ROOM + 1, ROOM + 1)
        if self.geometry() != outer:
            self.setGeometry(outer)
            inside = QRect(QPoint(0, 0), outer.size()).adjusted(ROOM + 6, ROOM + 6, -ROOM - 6, -ROOM - 6)
            self.setMask(QRegion(self.rect()).subtracted(QRegion(inside)))  # what's inside isn't painted again
        if not self.isVisible():
            self.show()
            self.raise_()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt)
        now = self._clock.elapsed()
        colour = QColor(theme.colour("text" if self._on_red else "accent"))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(ROOM + 1, ROOM + 1, -ROOM - 1, -ROOM - 1)
        p.setPen(QPen(colour, 2))  # always there: the sign, also without the animation
        p.drawRoundedRect(box, self.radius, self.radius)
        strong = now - self._nudged < NUDGE
        if self._still and not strong:
            return
        beat = ((now - self._nudged) * 3 / NUDGE if strong else now / BEAT) % 1.0
        out = ROOM * math.sin(beat * math.pi / 2)
        colour.setAlphaF((0.95 if strong else 0.6) * (1 - beat))
        p.setPen(QPen(colour, 4 if strong else 3))
        p.drawRoundedRect(box.adjusted(-out + 1, -out + 1, out - 1, out - 1), self.radius + out, self.radius + out)
