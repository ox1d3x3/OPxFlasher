"""The section icons: a white line drawing on a coloured tile, drawn from SVG at any size and display scaling."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

GLYPHS = {
    "battery": '<rect x="3" y="7.500" width="15.500" height="9" rx="2.400"/><path d="M21.200 10.800v2.400M6.500 11v2M10 11v2"/>',
    "heat": '<path d="M9.500 14V5.900a2.500 2.500 0 0 1 5 0V14a4.300 4.300 0 1 1-5 0z"/><path d="M12 9v8"/>',
    "storage": '<ellipse cx="12" cy="6.500" rx="7.500" ry="3"/><path d="M4.500 6.500v11c0 1.700 3.400 3 7.500 3s7.500-1.300 7.500-3v-11M4.500 12c0 1.700 3.400 3 7.500 3s7.500-1.300 7.500-3"/>',
    "memory": '<rect x="3" y="7" width="18" height="9" rx="1.800"/><path d="M7 10.500v2M12 10.500v2M17 10.500v2M6.500 16v2.500M10.200 16v2.500M13.800 16v2.500M17.500 16v2.500"/>',
    "clock": '<circle cx="12" cy="12" r="8.500"/><path d="M12 7v5.200l3.400 2"/>',
    "phone": '<rect x="7" y="3" width="10" height="18" rx="2.6"/><path d="M10.7 18h2.6"/>',
    "backup": '<path d="M12 4v10M8 10.4l4 4 4-4"/><path d="M4.5 15v2.6A2.4 2.4 0 0 0 6.900 20h10.200a2.400 2.400 0 0 0 2.400-2.400V15"/>',
    "roms": '<path d="M12 3.500l8 4.200-8 4.200-8-4.200z"/><path d="M4 12l8 4.200 8-4.200"/><path d="M4 16.300l8 4.200 8-4.200"/>',
    "flash": '<path d="M13.200 3L5.500 13.400h5.700L10.300 21l8.200-10.900h-6z"/>',
    "root": '<circle cx="8.300" cy="15.700" r="4.300"/><path d="M11.500 12.500L19.500 4.500M16 8l2.800 2.800M13.600 10.400l1.700 1.700"/>',
    "image": '<rect x="6.500" y="6.500" width="11" height="11" rx="2"/><path d="M9.500 6.500V3.500M14.500 6.500V3.500M9.500 20.500v-3M14.500 20.500v-3M6.500 9.500h-3M6.500 14.500h-3M20.500 9.500h-3M20.500 14.500h-3"/>',
    "signal": '<path d="M4.500 19.500v-3M9.500 19.500v-6.500M14.500 19.500V9M19.500 19.500V4.500"/>',
    "apps": '<rect x="4" y="4" width="6.600" height="6.600" rx="1.800"/><rect x="13.400" y="4" width="6.600" height="6.600" rx="1.800"/><rect x="4" y="13.400" width="6.600" height="6.600" rx="1.800"/><rect x="13.400" y="13.400" width="6.600" height="6.600" rx="1.800"/>',
    "command": '<path d="M5 7.500l4.500 4.500L5 16.500M12.500 17H19"/>',
    "report": '<rect x="5" y="4.500" width="14" height="16" rx="2.400"/><path d="M9.500 4.500V3.200h5v1.300M7.800 13h2l1.500-3.200 2 5.400 1.300-2.200h1.700"/>',
    "update": '<path d="M12 19.500V6M6.800 11.200L12 6l5.200 5.200"/>',
    "diag": '<path d="M3 12.500h4l2.600-7 4.300 13.500 2.600-6.500H21"/>',
    "recovery": '<path d="M19.700 12a7.700 7.700 0 1 1-2.500-5.700"/><path d="M19.800 3.500v4.200h-4.200"/>',
    "kernel": '<circle cx="12" cy="12" r="3.200"/><path d="M12 3.500v3M12 17.500v3M3.500 12h3M17.500 12h3M6 6l2.100 2.100M15.900 15.900L18 18M18 6l-2.100 2.100M8.100 15.900L6 18"/>',
    "shield": '<path d="M12 3.300l7.200 2.700v5.300c0 4.600-3 7.900-7.200 9.400-4.200-1.500-7.200-4.800-7.200-9.400V6z"/>',
    "display": '<rect x="3.500" y="5" width="17" height="11.500" rx="2"/><path d="M9 20h6M12 16.500V20"/>',
    "wrench": '<path d="M20 7.200a4.900 4.900 0 0 1-6.700 5.700L7 19.200a2 2 0 0 1-2.900-2.900l6.400-6.200A4.900 4.900 0 0 1 16.600 4l-3 3 .6 2.700 2.700.6z"/>',
    "layers": '<rect x="4" y="8" width="12" height="12" rx="2.400"/><path d="M8 8V6.400A2.400 2.400 0 0 1 10.400 4h7.200A2.400 2.400 0 0 1 20 6.400v7.200a2.400 2.400 0 0 1-2.400 2.400H16"/>',
    "clean": '<path d="M5 7h14M9.500 7V4.500h5V7M7 7l.8 12.500h8.400L17 7"/>',
    "picture": '<rect x="3.500" y="5" width="17" height="14" rx="2.400"/><circle cx="8.700" cy="9.800" r="1.500"/><path d="M4.500 17l4.600-4 3 2.500 3.400-3.700 4.300 4.200"/>',
    "folder": '<path d="M3.500 7.400A1.900 1.900 0 0 1 5.400 5.500h3.500l2.200 2.400h7.500a1.900 1.900 0 0 1 1.900 1.900v6.800a1.900 1.900 0 0 1-1.900 1.900H5.400a1.900 1.900 0 0 1-1.900-1.900z"/>',
    "zip": '<rect x="5" y="3.500" width="14" height="17" rx="2.400"/><path d="M12 3.500v2M12 7.500v2M12 11.500v2"/><rect x="10.200" y="14" width="3.600" height="3.400" rx=".8"/>',
    "download": '<circle cx="12" cy="12" r="8.500"/><path d="M12 7.500v8M8.700 12.400l3.300 3.300 3.300-3.300"/>',
    "check": '<circle cx="12" cy="12" r="8.500"/><path d="M8.200 12.400l2.700 2.700 5-5.600"/>',
    "stock": '<path d="M4.500 11L12 4.500 19.500 11"/><path d="M6.500 9.500V19.500h11V9.500"/>',
}
TILES = {
    "battery": "#2fa84f", "heat": "#e8821e", "storage": "#2f7cf6", "memory": "#9a4fd6", "clock": "#6e6e76",
    "phone": "#6e6e76", "backup": "#2fa84f", "roms": "#2f7cf6", "flash": "#e3222f", "root": "#9a4fd6",
    "image": "#e8821e", "signal": "#1f9fae", "apps": "#5a5bd8", "diag": "#d63a6f", "report": "#2fa84f", "update": "#2f7cf6", "command": "#4a4a52",
    "recovery": "#9a4fd6", "kernel": "#e8821e", "shield": "#2fa84f", "display": "#2f7cf6", "wrench": "#6e6e76",
    "layers": "#5a5bd8", "clean": "#d63a6f",
    "picture": "#d63a6f", "folder": "#2f7cf6", "zip": "#e8821e", "download": "#2f7cf6", "check": "#2fa84f", "stock": "#2f7cf6",
}


@lru_cache(maxsize=128)
def tile_pixmap(name: str, size: int, ratio: float = 1.0, enabled: bool = True) -> QPixmap:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="6" '
           f'fill="{TILES[name] if enabled else "#77777e"}"/><g transform="translate(3.600 3.600) scale(.7)" fill="none" stroke="#fff" '
           f'stroke-width="2.100" stroke-linecap="round" stroke-linejoin="round">{GLYPHS[name]}</g></svg>')
    pm = QPixmap(round(size * ratio), round(size * ratio))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    if not enabled:
        p.setOpacity(0.45)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, pm.width(), pm.height()))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def tile_icon(name: str, size: int = 22) -> QIcon:
    icon = QIcon()
    for ratio in (1.0, 2.0, 3.0):
        for mode in (QIcon.Mode.Normal, QIcon.Mode.Selected):  # not tinted in the selected row
            icon.addPixmap(tile_pixmap(name, size, ratio), mode)
    return icon
