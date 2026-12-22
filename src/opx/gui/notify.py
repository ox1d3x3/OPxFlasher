"""A desktop notification when a job is done or the phone needs a hand, for when you're in another window.

The icon next to the clock is there only as long as the notification: OPxFlasher doesn't stay in the background."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from opx import settings

SHOWN_MS = 12000


class Notifier(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.tray: QSystemTrayIcon | None = None
        self._then = None
        self._hide = QTimer(self, singleShot=True, interval=SHOWN_MS + 3000)
        self._hide.timeout.connect(self.close)

    @property
    def enabled(self) -> bool:
        return settings.get("notify", True) is not False

    def tell(self, title: str, text: str = "", good: bool = True, then=None) -> bool:
        """Only when OPxFlasher isn't the app in use: there you see it anyway. A click on it brings the window to
        the front and calls `then`. True if a notification was shown."""
        if QApplication.applicationState() == Qt.ApplicationState.ApplicationActive and not self.window.isMinimized():
            return False
        QApplication.alert(self.window)
        if not self.enabled or not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        if self.tray is None:
            self.tray = QSystemTrayIcon(self.window.windowIcon(), self)
            self.tray.setToolTip("OPxFlasher")
            self.tray.messageClicked.connect(self._clicked)
            self.tray.activated.connect(lambda _why: self._clicked())
        self._then = then
        self.tray.show()
        kind = QSystemTrayIcon.MessageIcon.Information if good else QSystemTrayIcon.MessageIcon.Warning
        self.tray.showMessage(title, text, kind, SHOWN_MS)
        self._hide.start()
        return True

    def _clicked(self) -> None:
        w = self.window
        w.showNormal() if w.isMinimized() else w.show()
        w.raise_()
        w.activateWindow()
        then, self._then = self._then, None
        self.close()
        if then is not None:
            then()

    def close(self) -> None:
        self._hide.stop()
        if self.tray is not None:
            self.tray.hide()
