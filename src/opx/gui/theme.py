"""How the app looks: colours, font and stylesheet, dark and light.

Colours live here only. A label says what it means (`tone(label, "muted")`) instead of naming a colour,
so switching between dark and light restyles everything that's on screen.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from string import Template

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QPalette

from opx import settings

APPEARANCES = ("dark", "light", "system")
FONT = "Inter"
FONT_FILES = ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf")

DARK = {
    "window": "#1c1c1f", "sidebar": "#242427", "card": "#28282c", "field": "#1f1f22", "raised": "#3a3a3f",
    "raised_hover": "#46464c", "raised_down": "#313135", "line": "#38383d", "line_strong": "#4c4c53",
    "selected": "#3d3d43", "hover": "#303035", "stripe": "#232326",
    "text": "#f4f4f6", "soft": "#d0d0d6", "muted": "#a0a0a8", "faint": "#74747c",
    "accent": "#e3222f", "accent_hover": "#f03a46", "accent_down": "#bd1824", "accent_off": "#4a282c",
    "accent_off_text": "#a58a8d", "focus": "#5e9eff", "highlight": "#2f5fa8", "highlight_soft": "#26364d",
    "good": "#4cd471", "warn": "#f5c04a", "bad": "#ff7a72", "info": "#7fb2ff",
    "fill_good": "#1d4229", "fill_warn": "#4a3a14", "fill_bad": "#54201f", "fill_info": "#1e3552",
    "fill_neutral": "#28282c", "fill_ask": "#5a3614", "on_fill": "#ffffff",
}
LIGHT = {
    "window": "#f5f5f7", "sidebar": "#e9e9ed", "card": "#ffffff", "field": "#ffffff", "raised": "#ffffff",
    "raised_hover": "#f1f1f4", "raised_down": "#e2e2e7", "line": "#dfdfe4", "line_strong": "#c4c4cb",
    "selected": "#d6d6dc", "hover": "#dfdfe5", "stripe": "#f8f8fa",
    "text": "#1d1d1f", "soft": "#3c3c43", "muted": "#66666d", "faint": "#8e8e95",
    "accent": "#d91c29", "accent_hover": "#c51723", "accent_down": "#a8121d", "accent_off": "#f1c9cc",
    "accent_off_text": "#a4666b", "focus": "#2f7cf6", "highlight": "#2f7cf6", "highlight_soft": "#dbe8ff",
    "good": "#1a7f37", "warn": "#8a5a00", "bad": "#c0241c", "info": "#1b62c9",
    "fill_good": "#d9f2df", "fill_warn": "#fdeec8", "fill_bad": "#fbdcda", "fill_info": "#dbe8ff",
    "fill_neutral": "#ffffff", "fill_ask": "#fde2c4", "on_fill": "#1d1d1f",
}

QSS = Template("""
QMainWindow, QDialog, QMessageBox { background: $window; }
QWidget { color: $text; font-family: $font; font-size: 10pt; }
QCheckBox:disabled, QRadioButton:disabled, QLabel:disabled { color: $faint; }
QToolTip { background: $raised; color: $text; border: 1px solid $line_strong; border-radius: 6px; padding: 5px 8px; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }

QGroupBox { background: $card; border: 1px solid $line; border-radius: 12px; margin-top: 26px; padding: 4px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 2px; top: 2px; color: $soft; font-weight: 600; }
QGroupBox[tone="warn"] { border-color: $warn; }
QGroupBox[tone="bad"] { border-color: $bad; }

QPushButton { background: $raised; border: 1px solid $line; border-radius: 8px; padding: 5px 14px; min-height: 18px; }
QPushButton:hover { background: $raised_hover; }
QPushButton:pressed { background: $raised_down; }
QPushButton:focus { border-color: $focus; }
QPushButton:disabled { color: $faint; background: $card; border-color: $line; }
QPushButton::menu-indicator { image: url($chevron); width: 10px; height: 10px; subcontrol-origin: padding; subcontrol-position: center right; right: 9px; }
QPushButton[menu="true"] { padding-right: 26px; }
QPushButton#primary, QPushButton#danger { background: $accent; border-color: $accent; color: white; font-weight: 600; }
QPushButton#primary:hover, QPushButton#danger:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton#primary:pressed, QPushButton#danger:pressed { background: $accent_down; border-color: $accent_down; }
QPushButton#primary:focus, QPushButton#danger:focus { border-color: $focus; }
QPushButton#primary:disabled, QPushButton#danger:disabled { background: $accent_off; border-color: $accent_off; color: $accent_off_text; }
QPushButton#link { background: transparent; border: none; color: $soft; padding: 4px 8px; }
QPushButton#link:hover { color: $text; background: $hover; }

QLineEdit, QComboBox, QPlainTextEdit, QTableWidget, QListWidget, QTextBrowser {
    background: $field; border: 1px solid $line; border-radius: 8px; padding: 5px;
    selection-background-color: $highlight; selection-color: white;
}
QLineEdit, QComboBox { padding: 5px 8px; min-height: 18px; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus { border-color: $focus; }
QLineEdit:disabled, QComboBox:disabled { color: $faint; background: $card; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url($chevron); width: 10px; height: 10px; }
QComboBox QAbstractItemView { background: $card; border: 1px solid $line_strong; selection-background-color: $highlight; outline: 0; }
QTableWidget { gridline-color: transparent; alternate-background-color: $stripe; outline: 0; }
QTableWidget::item { padding: 4px 6px; border: none; }
QTableWidget::item:selected, QListWidget::item:selected { background: $highlight_soft; color: $text; }
QListWidget::item { padding: 5px 6px; border-radius: 6px; }
QHeaderView { background: transparent; }
QHeaderView::section { background: $field; border: none; border-bottom: 1px solid $line; padding: 6px; color: $muted; font-weight: 600; text-align: left; }
QTableCornerButton::section { background: $field; border: none; }

QProgressBar { background: $raised_down; border: none; border-radius: 9px; text-align: center; min-height: 18px; max-height: 18px; }
QProgressBar::chunk { background: $accent; border-radius: 9px; }
QProgressBar[fill="good"]::chunk { background: #2ea44f; }

QLabel[tone="muted"] { color: $muted; }
QLabel[tone="soft"] { color: $soft; }
QLabel[tone="good"] { color: $good; }
QLabel[tone="warn"] { color: $warn; }
QLabel[tone="bad"] { color: $bad; }
QLabel[tone="info"] { color: $info; }
QLabel[fill="good"] { background: $fill_good; color: $on_fill; }
QLabel[fill="warn"] { background: $fill_warn; color: $on_fill; }
QLabel[fill="bad"] { background: $fill_bad; color: $on_fill; }
QLabel[fill="info"] { background: $fill_info; color: $on_fill; }
QLabel[fill="ask"] { background: $fill_ask; color: $on_fill; }
QLabel#banner { border-radius: 10px; padding: 7px 14px; }
QLabel#title { font-size: 20pt; font-weight: 700; }
QLabel#deviceName { font-size: 18pt; font-weight: 700; }
QLabel#heading { font-size: 12pt; font-weight: 600; }
QLabel#fine { font-size: 9pt; }
QLabel#verdict { font-size: 12pt; font-weight: 600; padding: 10px 14px; border-radius: 10px; }
QLabel#verdict[fill=""] { background: $fill_neutral; border: 1px solid $line; }
QLabel#waitState { font-size: 11pt; font-weight: 600; padding: 10px 12px; border-radius: 10px; background: $card; }
QLabel#statusText { font-size: 9pt; }
QLabel#romInfo { background: $field; border: 1px solid $line; border-radius: 8px; padding: 8px 10px; }

QTabWidget#pages::pane { border: none; }
QFrame#sidebar { background: $sidebar; border: none; border-right: 1px solid $line; }
QFrame#deviceCard { background: transparent; border: 1px solid transparent; border-radius: 10px; }
QFrame#deviceCard:hover { background: $hover; }
QFrame#deviceCard[selected="true"] { background: $selected; }
QFrame#deviceCard:focus { border-color: $focus; }
QLabel#sidebarName { font-weight: 600; font-size: 11pt; }
QListWidget#nav { background: transparent; border: none; padding: 0; outline: 0; }
QListWidget#nav::item { padding: 5px 8px; border-radius: 8px; color: $text; }
QListWidget#nav::item:hover { background: $hover; }
QListWidget#nav::item:selected { background: $selected; color: $text; }
QFrame#logBar { background: transparent; border: none; border-top: 1px solid $line; }

QFrame#terminalBox { background: #0c0d10; border: 1px solid $line_strong; border-radius: 10px; }
QFrame#terminalHead { background: #1b1c20; border: none; border-top-left-radius: 9px; border-top-right-radius: 9px; }
QLabel#terminalTitle { color: #d0d0d6; font-weight: 600; font-size: 9pt; }
QLabel#terminalState { color: #4cd471; font-size: 9pt; }
QPushButton#terminalButton { background: transparent; border: none; color: #a0a0a8; padding: 2px 8px; font-size: 9pt; min-height: 16px; }
QPushButton#terminalButton:hover { color: white; background: #2c2d32; }
QPlainTextEdit#terminal { background: #0c0d10; color: #a9b1bd; border: none; border-radius: 9px; padding: 8px 10px; selection-background-color: #2f5fa8; }
QFrame#retroBox { background: #020a05; border: 1px solid #1d5c35; border-radius: 12px; }
QPlainTextEdit#retro { background: transparent; color: #5df08a; border: none; padding: 0; selection-background-color: #1f7a41; selection-color: #ffffff; }
QFrame#retroBox QScrollBar::handle:vertical { background: #1f7a41; }
QLabel#retroPrompt { color: #2fbf62; background: transparent; }
QLineEdit#retroLine { background: transparent; color: #e6ffed; border: none; padding: 2px 0; min-height: 18px; selection-background-color: #1f7a41; selection-color: #ffffff; }
QPushButton#segment { background: transparent; border: none; color: $muted; padding: 3px 10px; min-height: 16px; }
QPushButton#segment:hover { color: $text; }
QPushButton#segment:checked { background: $selected; color: $text; font-weight: 600; }

QPushButton#tile { background: $card; border: 1px solid $line; border-radius: 12px; padding: 0; text-align: left; }
QPushButton#tile:hover { border-color: $line_strong; background: $hover; }
QPushButton#tile:checked { border: 2px solid $focus; background: $highlight_soft; }
QPushButton#tile:focus { border-color: $focus; }
QPushButton#tile:disabled { background: transparent; }
QLabel#tileTitle { font-weight: 600; background: transparent; }
QLabel#tileText { font-size: 9pt; color: $muted; background: transparent; }
QLabel#tileTitle:disabled, QLabel#tileText:disabled { color: $faint; }

QFrame#stepCard { background: $card; border: 1px solid $line; border-radius: 12px; }
QFrame#stepCard[fill="now"] { border-color: $line_strong; }
QLabel#stepMark { border-radius: 14px; background: $raised_down; color: $muted; font-weight: 700; }
QLabel#stepMark[fill="now"] { background: $accent; color: white; }
QLabel#stepMark[fill="good"] { background: $fill_good; color: $good; }
QLabel#stepMark[fill="warn"] { background: $fill_warn; color: $warn; }
QLabel#stepTitle { font-size: 11pt; font-weight: 600; }
QFrame#statCard { background: $card; border: 1px solid $line; border-radius: 12px; }
QLabel#statValue { font-size: 11pt; font-weight: 600; }
QLabel#statMore { font-size: 9pt; }

QFrame#routeCard { border: 1px solid $line; border-radius: 10px; background: $field; }
QFrame#routeCard:hover { border-color: $line_strong; }
QFrame#routeCard[selected="true"] { border: 2px solid $focus; background: $highlight_soft; }
QFrame#routeCard[blocked="true"] { border-style: dashed; }
QFrame#routeCard QRadioButton { font-weight: 600; }
QLabel#routeBadge { color: white; background: $highlight; border-radius: 8px; padding: 1px 8px; font-size: 8pt; font-weight: 700; }

QPushButton#moreBelow { background: $sidebar; border: none; border-top: 1px solid $line; border-radius: 0; padding: 0; color: $soft; font-size: 9pt; }
QPushButton#moreBelow:hover { color: $text; }
QFrame#actionBar { background: $window; border-top: 1px solid $line; }
QFrame#downloadsPanel { background: $sidebar; border: 1px solid $line_strong; border-radius: 12px; }
QFrame#downloadCard { background: $card; border: 1px solid $line; border-radius: 10px; }
QProgressBar#thin { min-height: 6px; max-height: 6px; border-radius: 3px; }
QProgressBar#thin::chunk { background: $focus; border-radius: 3px; }
QPlainTextEdit#cardLog { background: #0c0d10; color: #a9b1bd; border: none; border-radius: 8px; padding: 6px 8px; }

QSplitter::handle { background: transparent; }
QSplitter::handle:horizontal { background: $line; margin: 0 2px; }
QSplitter::handle:hover { background: $line; }
QScrollBar:vertical, QScrollBar:horizontal { background: transparent; border: none; width: 10px; height: 10px; margin: 2px; }
QScrollBar::handle { background: $line_strong; border-radius: 3px; min-height: 28px; min-width: 28px; }
QScrollBar::handle:hover { background: $faint; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QMenuBar { background: $sidebar; border-bottom: 1px solid $line; padding: 2px; }
QMenuBar::item { padding: 5px 11px; background: transparent; border-radius: 6px; }
QMenuBar::item:selected { background: $selected; }
QMenu { background: $card; border: 1px solid $line_strong; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 6px 26px 6px 20px; border-radius: 6px; }
QMenu::item:selected { background: $highlight; color: white; }
QMenu::item:disabled { color: $faint; background: transparent; }
QMenu::separator { height: 1px; background: $line; margin: 5px 8px; }

QCheckBox, QRadioButton { spacing: 8px; padding: 2px 0; background: transparent; }
QCheckBox::indicator, QRadioButton::indicator { width: 14px; height: 14px; background: $field; border: 1px solid $faint; }
QCheckBox::indicator { border-radius: 4px; }
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: $muted; }
QCheckBox::indicator:focus, QRadioButton::indicator:focus { border-color: $focus; }
QCheckBox::indicator:checked { background: $accent; border-color: $accent; image: url($check); }
QRadioButton::indicator:checked {
    border-color: $accent;
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, stop:0 white, stop:0.36 white, stop:0.44 $accent, stop:1 $accent);
}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: $line; background: $card; }
QCheckBox::indicator:checked:disabled { background: $accent_off; border-color: $accent_off; }
QRadioButton::indicator:checked:disabled {
    border-color: $accent_off;
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, stop:0 $accent_off_text, stop:0.36 $accent_off_text, stop:0.44 $accent_off, stop:1 $accent_off);
}
""")


class _Notifier(QObject):
    changed = Signal()


notifier = _Notifier()  # painted widgets redraw, and icons are rebuilt, when the appearance changes
_dark = True
_font_loaded: str | None = None


def appearance() -> str:
    """The user's choice: dark (the default), light or system."""
    value = settings.get("appearance", "dark")
    return value if value in APPEARANCES else "dark"


def is_dark() -> bool:
    return _dark


def colour(name: str) -> str:
    return (DARK if _dark else LIGHT)[name]


def asset(name: str) -> str:
    return Path(str(resources.files("opx.gui") / "assets" / name)).as_posix()


def _font_family() -> str:
    """The bundled Inter, loaded once; the system font stands in for scripts it doesn't cover."""
    global _font_loaded
    if _font_loaded is None:
        ids = [QFontDatabase.addApplicationFont(asset(f"fonts/{f}")) for f in FONT_FILES]
        _font_loaded = FONT if all(i >= 0 for i in ids) else ""
    return _font_loaded


def style_sheet() -> str:
    tokens = dict(DARK if _dark else LIGHT)
    family = _font_family()
    fallback = '"Segoe UI", "Noto Sans", "Helvetica Neue", sans-serif'
    tokens["font"] = f'"{family}", {fallback}' if family else fallback
    tokens["check"] = asset("check.png")
    tokens["chevron"] = asset("chevron-dark.png" if _dark else "chevron-light.png")
    return QSS.substitute(tokens)


def _system_is_dark(app) -> bool:
    try:
        return app.styleHints().colorScheme() != Qt.ColorScheme.Light
    except AttributeError:  # Qt before 6.5
        return True


def _palette() -> QPalette:
    p = QPalette()
    roles = QPalette.ColorRole
    for role, name in ((roles.Window, "window"), (roles.Base, "field"), (roles.AlternateBase, "stripe"),
                       (roles.Button, "raised"), (roles.Text, "text"), (roles.WindowText, "text"),
                       (roles.ButtonText, "text"), (roles.ToolTipBase, "raised"), (roles.ToolTipText, "text"),
                       (roles.PlaceholderText, "faint"), (roles.Highlight, "highlight"), (roles.Link, "info"),
                       (roles.LinkVisited, "info")):
        p.setColor(role, QColor(colour(name)))
    p.setColor(roles.HighlightedText, QColor("white"))
    return p


def apply(app, choice: str | None = None) -> None:
    """Style the whole app; `choice` None = the saved appearance."""
    global _dark
    choice = choice or appearance()
    app.setStyleSheet("")  # the steps below would each restyle every widget with the old sheet
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):  # the window's own title bar follows too (Qt 6.8+)
        hints.setColorScheme({"dark": Qt.ColorScheme.Dark, "light": Qt.ColorScheme.Light}.get(
            choice, Qt.ColorScheme.Unknown))
    _dark = _system_is_dark(app) if choice == "system" else choice == "dark"
    app.setPalette(_palette())
    app.setStyleSheet(style_sheet())
    notifier.changed.emit()


def _set(widget, prop: str, value: str) -> None:
    if (widget.property(prop) or "") == value and widget.property(prop) is not None:
        return
    widget.setProperty(prop, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def table(widget) -> None:
    """The same look for every table: no grid, striped, headings over the start of their column."""
    widget.setShowGrid(False)
    widget.setAlternatingRowColors(True)
    widget.verticalHeader().setVisible(False)
    widget.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    widget.horizontalHeader().setHighlightSections(False)


def role(button, name: str = "") -> None:
    """Make a button the main one ("primary") or an ordinary one ("")."""
    if button.objectName() != name:
        button.setObjectName(name)
        button.style().unpolish(button)
        button.style().polish(button)


def tone(widget, name: str = "") -> None:
    """What a text means: "", muted, soft, good, warn, bad, info."""
    _set(widget, "tone", name)


def fill(widget, name: str = "") -> None:
    """A filled label's level: "", good, warn, bad, info, ask."""
    _set(widget, "fill", name)
