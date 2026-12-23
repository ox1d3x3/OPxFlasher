"""How big the interface and the window should be on this screen.

Windows' own scaling makes everything bigger, but not the screen: a 1080p laptop at 150% has room for only
1280 x 688 of what a page is made of. The interface is then drawn a little smaller, so every page fits, and
still bigger than the same laptop shows it at 100%.
"""

from __future__ import annotations

import base64
import os
import sys

from opx import settings

ROOM = 860  # the height (of the work area) that every page fits in
SIZES = (80, 90, 100, 110, 125, 150)  # what the user can pick, in percent of the system's own scaling


def fitting_scale(height: float, dpr: float) -> float:
    """The scale for a work area this high (in Qt's units) at this system scaling: 1, or a little less.
    Never so small that text gets smaller than about 90% of what it is on a screen without scaling."""
    if height <= 0 or dpr <= 0:
        return 1.0
    return round(min(1.0, max(height / ROOM, 0.8, 0.9 / dpr)), 2)


def windows_screen() -> tuple[float, float] | None:
    """(work area height in Qt's units, scaling) of the main screen, before Qt has started. Windows tells a program
    that hasn't said it knows about scaling smaller numbers, so both cases are worked out."""
    try:
        import ctypes
        from ctypes import wintypes

        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        dc = user32.GetDC(None)
        real, seen = gdi32.GetDeviceCaps(dc, 117), user32.GetSystemMetrics(1)  # DESKTOPVERTRES, SM_CYSCREEN
        dpi = gdi32.GetDeviceCaps(dc, 90)  # LOGPIXELSY
        user32.ReleaseDC(None, dc)
        work = wintypes.RECT()
        if not user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0) or seen <= 0:  # SPI_GETWORKAREA
            return None
        dpr = real / seen if real > seen else dpi / 96
        height = work.bottom - work.top
        return (height if real > seen else height / dpr), dpr
    except (AttributeError, OSError, ValueError):
        return None


def chosen() -> int | None:
    """The size the user picked (percent), None: automatic."""
    size = settings.get("interface_size")
    return size if size in SIZES else None


def apply_scale() -> float:
    """Before the QApplication is made. A QT_SCALE_FACTOR the user set himself stays."""
    if os.environ.get("QT_SCALE_FACTOR"):
        return 1.0
    scale = (chosen() or 0) / 100
    if not scale:
        found = windows_screen() if sys.platform.startswith("win") else None
        scale = fitting_scale(*found) if found else 1.0
    if scale != 1.0:
        os.environ["QT_SCALE_FACTOR"] = str(scale)
    return scale


def first_size(width: int, height: int) -> tuple[int, int] | None:
    """The window's size the first time, for a work area of this size. None: use all of it."""
    if width < 1500 or height < 900:
        return None
    return min(1640, width * 92 // 100), min(1000, height * 95 // 100)


def place_window(win) -> None:
    """Where the user left it; the first time, as big as the pages like on this screen."""
    saved = settings.get("window")
    if isinstance(saved, str):
        try:
            if win.restoreGeometry(base64.b64decode(saved)):  # Qt moves it back onto a screen that's there
                return
        except ValueError:
            pass
    screen = win.screen()
    if screen is None:
        return
    area = screen.availableGeometry()
    size = first_size(area.width(), area.height())
    if size is None:
        win.resize(min(win.width(), area.width() * 9 // 10), min(win.height(), area.height() * 9 // 10))
        win.setWindowState(win.windowState() | win.windowState().WindowMaximized)
        return
    win.resize(*size)
    win.move(area.x() + (area.width() - size[0]) // 2, area.y() + (area.height() - size[1]) // 3)


def remember_window(win) -> None:
    settings.put("window", base64.b64encode(win.saveGeometry().data()).decode())
