"""Tick boxes, radio buttons and windows that never cut off their text.

Qt's own tick boxes don't wrap: one long text makes the whole window's content wider than the window, and
everything on the right is cut off. And a window opened at a fixed size squeezes wrapped texts that need more."""

from __future__ import annotations

from PySide6 import QtWidgets
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QSizePolicy, QStyle, QStyleOptionButton, QStylePainter

from opx import modemhold, settings
from opx.gui import theme
from opx.i18n import tr

GAP = 8  # between the box and its text
FLAGS = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop) | int(Qt.TextFlag.TextWordWrap)


class Dialog(QtWidgets.QDialog):
    """A window that opens tall enough for its texts at this width, font and display scaling (up to the screen)."""

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        lay = self.layout()
        if lay is None:
            return
        lay.setContentsMargins(20, 16, 20, 16)
        lay.activate()
        need = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        room = self.screen().availableGeometry().height() - 60 if self.screen() is not None else need
        if self.height() < min(need, room):
            self.resize(self.width(), min(need, room))
        elif self.height() > max(room, 300):  # its buttons would be below the edge of a small screen
            self.resize(self.width(), max(room, 300))
            self.move(self.x(), self.screen().availableGeometry().y() + 30)


def scroll_body(layout, stretch: int = 1) -> tuple[QtWidgets.QScrollArea, QtWidgets.QVBoxLayout]:
    """A part of a window that scrolls when the screen is too small for all of it: (the part, where to add things)."""
    body = QtWidgets.QWidget()
    inner = QtWidgets.QVBoxLayout(body)
    inner.setContentsMargins(0, 0, 10, 0)
    area = QtWidgets.QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(body)
    layout.addWidget(area, stretch)
    return area, inner


class _Wrapping:
    _element = QStyle.ControlElement.CE_CheckBox
    _metric = QStyle.PixelMetric.PM_IndicatorWidth

    def _prepare(self) -> None:
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _indent(self) -> int:
        return self.style().pixelMetric(self._metric, None, self) + GAP

    def _text_height(self, width: int) -> int:
        return self.fontMetrics().boundingRect(QRect(0, 0, max(width, 1), 10000), FLAGS, self.text()).height()

    def _line(self) -> int:
        one = self.fontMetrics().boundingRect(QRect(0, 0, 10000, 10000), FLAGS, "Ag").height()
        return max(one, self.style().pixelMetric(self._metric, None, self) + 2)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt)
        return max(self._line(), self._text_height(width - self._indent())) + 6

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt)
        self.ensurePolished()
        text = self.fontMetrics().size(int(Qt.TextFlag.TextShowMnemonic), self.text()).width()
        return QSize(self._indent() + text + 12, self._line() + 6)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt)
        hint = self.sizeHint()
        return QSize(min(hint.width(), 200), hint.height())

    def hitButton(self, pos) -> bool:  # noqa: N802 (Qt)
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text, opt.text = opt.text, ""
        opt.rect = QRect(0, 3, self.width(), self._line())
        p = QStylePainter(self)
        p.drawControl(self._element, opt)
        QPainter.setPen(p, QColor(theme.colour("text" if self.isEnabled() else "faint")))
        x = self._indent()
        top = 3 + max(0, (self._line() - self.fontMetrics().height()) // 2)
        p.drawText(QRect(x, top, self.width() - x, self.height() - top), FLAGS, text)


class QCheckBox(_Wrapping, QtWidgets.QCheckBox):
    def __init__(self, *args):
        super().__init__(*args)
        self._prepare()


class QRadioButton(_Wrapping, QtWidgets.QRadioButton):
    _element = QStyle.ControlElement.CE_RadioButton
    _metric = QStyle.PixelMetric.PM_ExclusiveIndicatorWidth

    def __init__(self, *args):
        super().__init__(*args)
        self._prepare()


class KeepLogo(QCheckBox):
    """"Keep my boot logo", the same everywhere: ticked once, it stays ticked for the next ROM too."""

    def __init__(self):
        super().__init__(tr("Keep my boot logo (don't write the ROM's splash)"))
        self.setToolTip(tr("For a phone with its own start-up picture: splash is left as it is on the phone, in both "
                           "slots. Remembered for next time."))
        self.restore()
        self.clicked.connect(lambda on: settings.put("keep_logo", bool(on)))  # the user's click, not a preset's

    def restore(self) -> None:
        self.setChecked(bool(settings.get("keep_logo", False)))


class KeepModem(QCheckBox):
    """"Keep my phone's modem": there only for China hardware and a ROM whose modem it had better not take
    (opx.modemhold). The answer isn't remembered: every ROM starts with what's advised for this phone."""

    def __init__(self, short: bool = False):
        super().__init__(tr("Keep my modem (this one: new region lock)") if short else
                         tr("Keep my phone's modem (this ROM's has a new region lock)"))
        self.choice: modemhold.Choice | None = None
        self.hide()

    def offer(self, choice: modemhold.Choice | None) -> None:
        self.setVisible(choice is not None)
        if choice == self.choice:
            return
        self.choice = choice
        self.setChecked(choice is not None and choice.advised)
        self.setEnabled(choice is not None and choice.possible)
        self.setToolTip(choice.text if choice else "")
