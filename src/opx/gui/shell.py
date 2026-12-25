"""The parts the main window is made of: sidebar, pages, the log drawer, and button rows that wrap."""

from __future__ import annotations

import re

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from opx import settings
from opx.gui import icons, theme
from opx.gui.terminal import TerminalBox, feed
from opx.i18n import tr

SIDEBAR_WIDTH = 252


class FlowLayout(QLayout):
    """Left to right, wrapping to a new line when the row is full: nothing is squeezed or cut off.

    `cell` > 0 makes every item the same width instead (at least `cell`), filling the row: a grid of tiles."""

    def __init__(self, parent=None, spacing: int = 8, cell: int = 0, rows: int | None = None):
        super().__init__(parent)
        self._items = []
        self._cell = cell
        self._row_gap = rows  # between the lines; as between the items when not given
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 (Qt)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i):  # noqa: N802 (Qt)
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):  # noqa: N802 (Qt)
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 (Qt)
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt)
        m = self.contentsMargins()
        return self._arrange(QRect(0, 0, width - m.left() - m.right(), 0), move=False) + m.top() + m.bottom()

    def setGeometry(self, rect) -> None:  # noqa: N802 (Qt)
        super().setGeometry(rect)
        self._arrange(rect.marginsRemoved(self.contentsMargins()), move=True)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt)
        shown = [i.sizeHint() for i in self._items if not i.isEmpty()]
        width = sum(s.width() for s in shown) + self.spacing() * max(0, len(shown) - 1)
        return self._with_margins(QSize(width, max((s.height() for s in shown), default=0)))

    def minimumSize(self) -> QSize:  # noqa: N802 (Qt)
        size = QSize()
        for i in self._items:
            if not i.isEmpty():
                size = size.expandedTo(QSize(self._cell or i.minimumSize().width(), i.minimumSize().height()))
        return self._with_margins(size)

    def _with_margins(self, size: QSize) -> QSize:
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _rows(self, width: int):
        shown = [i for i in self._items if not i.isEmpty()]
        gap = self.spacing()
        if self._cell and shown:
            columns = max(1, min(len(shown), (width + gap) // (self._cell + gap)))
            w = (width - gap * (columns - 1)) // columns
            for start in range(0, len(shown), columns):
                yield [(i, w) for i in shown[start:start + columns]]
            return
        row, used = [], 0
        for i in shown:
            w = min(i.sizeHint().width(), max(width, 1))
            if row and used + gap + w > width:
                yield row
                row, used = [], 0
            used += (gap if row else 0) + w
            row.append((i, w))
        if row:
            yield row

    def _arrange(self, rect: QRect, move: bool) -> int:
        y = rect.y()
        for n, row in enumerate(self._rows(rect.width())):
            y += (self.spacing() if self._row_gap is None else self._row_gap) if n else 0
            height = max(i.heightForWidth(w) if i.hasHeightForWidth() else i.sizeHint().height() for i, w in row)
            x = rect.x()
            for i, w in row:
                if move:
                    own = i.heightForWidth(w) if i.hasHeightForWidth() else i.sizeHint().height()
                    h = height if self._cell else own
                    i.setGeometry(QRect(QPoint(x, y + (height - h) // 2), QSize(w, h)))
                x += w + self.spacing()
            y += height
        return y - rect.y()


def button_row(*widgets) -> FlowLayout:
    row = FlowLayout()
    for w in widgets:
        row.addWidget(w)
    return row


def action_bar(*buttons, above=()) -> QFrame:
    """A page's main buttons (and `above` them, its progress), for the strip under the page: it doesn't scroll, so
    they're in reach whatever the window's size and however much room the terminal takes."""
    bar = QFrame()
    bar.setObjectName("actionBar")
    lay = QVBoxLayout(bar)
    lay.setContentsMargins(26, 9, 26, 9)
    lay.setSpacing(6)
    for w in above:
        lay.addWidget(w)
    lay.addLayout(button_row(*buttons))
    return bar


class Tile(QPushButton):
    """A big button: icon tile, title, one line about what it does."""

    def __init__(self, icon: str, title: str, text: str, checkable: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("tile")
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setAccessibleDescription(text)
        self._icon = icon
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)
        self.badge = QLabel()
        lay.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("tileTitle")
        self.text_label = QLabel(text)
        self.text_label.setObjectName("tileText")
        for w in (self.title_label, self.text_label):
            w.setWordWrap(True)
            words.addWidget(w)
        words.addStretch(1)
        lay.addLayout(words, 1)
        for w in (self.badge, self.title_label, self.text_label):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._paint_badge()

    def _paint_badge(self) -> None:
        self.badge.setPixmap(icons.tile_pixmap(self._icon, 28, self.devicePixelRatioF(), self.isEnabled()))

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().changeEvent(event)
        if event.type() == event.Type.EnabledChange and hasattr(self, "badge"):
            self._paint_badge()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt): the screen's scaling is only known now
        super().showEvent(event)
        self._paint_badge()

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt)
        return self.layout().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt)
        return self.layout().minimumSize()

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt)
        return self.layout().totalHeightForWidth(width)


class StatCard(QFrame):
    """One live value of the phone: icon, the value, and a line that says what it is."""

    def __init__(self, icon: str, name: str, parent=None):
        super().__init__(parent)
        self.setObjectName("statCard")
        self._icon, self._name = icon, name
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 6, 8, 6)
        lay.setSpacing(9)
        self.badge = QLabel()
        lay.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(0)
        self.value, self.more = QLabel("-"), QLabel(name)
        for w, kind in ((self.value, "statValue"), (self.more, "statMore")):
            w.setObjectName(kind)
            w.setWordWrap(True)
            words.addWidget(w)
        words.addStretch(1)
        lay.addLayout(words, 1)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.show_value("-")

    def show_value(self, value: str, more: str = "", tone: str = "", tip: str = "") -> None:
        self.value.setText(value)
        self.more.setText(more or self._name)
        theme.tone(self.value, tone)
        theme.tone(self.more, tone or "muted")
        self.setToolTip(tip or self._name)
        self.setAccessibleName(f"{self._name}: {value} {more}".strip())

    def showEvent(self, event) -> None:  # noqa: N802 (Qt): the screen's scaling is only known now
        super().showEvent(event)
        self.badge.setPixmap(icons.tile_pixmap(self._icon, 26, self.devicePixelRatioF()))


class _Body(QWidget):
    """What a page scrolls. Says so when its contents need another height."""

    changed = Signal()

    def event(self, event) -> bool:
        if event.type() == event.Type.LayoutRequest:
            self.changed.emit()
        return super().event(event)

    def needs(self, width: int) -> int:
        lay = self.layout()
        least = lay.totalMinimumSize().height()
        return max(least, lay.totalHeightForWidth(width)) if lay.hasHeightForWidth() else least


class _About(QLabel):
    """A page's description: one line where it fits, else it wraps (a wrapping QLabel would ask for a narrow block)."""

    def __init__(self, text: str):
        super().__init__(text)
        self.setWordWrap(True)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt)
        self.ensurePolished()
        m = self.fontMetrics()
        return QSize(m.horizontalAdvance(self.text()) + 4, m.height())


class MoreBelow(QPushButton):
    """A thin strip of its own under a page that goes on below: nobody has to guess that there's more, and it covers
    nothing. At the end it leads back up."""

    HIGH = 24
    MARGIN = 24  # a page that's only this much too long hides nothing but its margin

    def __init__(self, area: QScrollArea, footer: QWidget | None = None):
        super().__init__()
        self.footer = footer
        self.setObjectName("moreBelow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the page itself scrolls with the keyboard
        self.setFixedHeight(self.HIGH)
        self.area = area
        self.hide()
        self.clicked.connect(self._go)
        area.verticalScrollBar().rangeChanged.connect(self._update)
        area.verticalScrollBar().valueChanged.connect(self._update)

    def _at_end(self) -> bool:
        bar = self.area.verticalScrollBar()
        return bar.maximum() - bar.value() <= self.MARGIN

    def _go(self) -> None:
        bar = self.area.verticalScrollBar()
        bar.setValue(0 if self._at_end() else bar.value() + max(80, self.area.viewport().height() - 60))

    def _update(self, *_range) -> None:
        # The page's length against all the room there is without this strip: the scroll range alone changes with the
        # strip itself, and the two would take turns.
        long = self.area.viewport().height() + self.area.verticalScrollBar().maximum()
        holder = self.parentWidget()
        others = sum(w.height() for w in (self.footer,) if w is not None and not w.isHidden())
        self.setVisible(holder is not None and long - (holder.height() - others) > self.MARGIN)
        self.setText(tr("Back to the top") + "  ⌃" if self._at_end() else tr("More below") + "  ⌄")


class Pages(QTabWidget):
    """The window's pages. The sidebar picks one, so the tab bar is hidden. Each page scrolls when the window is
    too small for it, instead of pushing the window past the edge of the screen; its action bar (`page.footer`)
    stays below it."""

    needs_changed = Signal()  # the page in view got longer or shorter

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pages")
        self.tabBar().hide()
        self.setDocumentMode(True)
        self._holder: dict[QWidget, QWidget] = {}
        self._wanted: tuple[QScrollArea, QWidget] | None = None  # what show_widget keeps in view for a moment
        self._wanted_until = QTimer(self, interval=250, singleShot=True)
        self._wanted_until.timeout.connect(self._forget_wanted)

    def add_page(self, page: QWidget, name: str, about: str, header: bool = True) -> None:
        body = _Body()
        body.changed.connect(self.needs_changed)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(26, 14, 26, 14)
        lay.setSpacing(2)
        if header:
            title = QLabel(name)
            title.setObjectName("title")
            text = _About(about)
            theme.tone(text, "muted")
            head = FlowLayout(spacing=14)  # on one line when there's room: the page needs the height more
            head.addWidget(title)
            head.addWidget(text)
            lay.addLayout(head)
            lay.addSpacing(8)
        if page.layout() is not None:
            page.layout().setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        scroll.verticalScrollBar().rangeChanged.connect(self._show_wanted)
        scroll.verticalScrollBar().rangeChanged.connect(self.needs_changed)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(scroll, 1)
        column.addWidget(MoreBelow(scroll, getattr(page, "footer", None)))
        if getattr(page, "footer", None) is not None:
            column.addWidget(page.footer)
        self._holder[page] = holder
        self.setTabToolTip(self.addTab(holder, name), about)

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802 (Qt)
        super().setCurrentWidget(self._holder.get(page, page))

    def show_widget(self, page: QWidget, widget: QWidget) -> None:
        """Scroll the page so that this part of it is in view. A text that just changed gets its new height a moment
        later, and the page with it: so again whenever the page's length changes in the next moments."""
        self._wanted = (self._holder[page].findChild(QScrollArea), widget)
        self._wanted_until.start()
        self._show_wanted()

    def _show_wanted(self, *_range) -> None:
        if self._wanted is not None:
            area, widget = self._wanted
            area.ensureWidgetVisible(widget, 0, 12)

    def _forget_wanted(self) -> None:
        self._show_wanted()
        self._wanted = None

    def missing(self, width: int) -> int:
        """How much higher the page in view would have to be to show all of itself at this width (negative: room left)."""
        area = self.currentWidget().findChild(QScrollArea) if self.currentWidget() else None
        if area is None:
            return 0
        return max(area.widget().needs(width) - area.viewport().height(), area.verticalScrollBar().maximum() or -99999)

    def needs(self, width: int) -> int:
        area = self.currentWidget().findChild(QScrollArea) if self.currentWidget() else None
        return area.widget().needs(width) if area is not None else 0

    def current_page(self) -> QWidget | None:
        return next((p for p, h in self._holder.items() if h is self.currentWidget()), None)


class DeviceCard(QFrame):
    """The phone at the top of the sidebar: always in view, opens the Phone page."""

    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("deviceCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setPixmap(icons.tile_pixmap("phone", 34, 2.0))
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.name = QLabel(tr("No phone"))
        self.name.setObjectName("sidebarName")
        self.name.setWordWrap(True)
        words.addWidget(self.name)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.dot = QLabel("●")
        self.dot.setObjectName("statusDot")
        self.status = QLabel()
        self.status.setObjectName("statusText")
        self.status.setWordWrap(True)
        theme.tone(self.status, "muted")
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.status, 1)
        words.addLayout(row)
        lay.addLayout(words, 1)

    def set_selected(self, on: bool) -> None:
        theme._set(self, "selected", "true" if on else "false")

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt)
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)


class Sidebar(QFrame):
    def __init__(self, pages: Pages, entries: list[tuple[str, int]], foot: QWidget, under: dict[int, int] | None = None):
        """`entries`: (icon, page index) in order. Page 0 is the phone's own, opened by its card.
        `under`: pages without a row of their own, and the page whose row stays lit for them."""
        super().__init__()
        self.setObjectName("sidebar")
        self.setFixedWidth(SIDEBAR_WIDTH)
        self.pages = pages
        self._under = under or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 14, 10, 12)
        lay.setSpacing(12)
        self.device = DeviceCard()
        self.device.clicked.connect(lambda: pages.setCurrentIndex(0))
        lay.addWidget(self.device)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(22, 22))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setTextElideMode(Qt.TextElideMode.ElideNone)
        self._index = [i for _, i in entries]
        for icon, i in entries:
            item = QListWidgetItem(icons.tile_icon(icon), pages.tabText(i))
            item.setToolTip(pages.tabToolTip(i))
            self.nav.addItem(item)
        self._actions: dict[int, QAction] = {}  # rows that do something instead of opening a page
        self.nav.currentRowChanged.connect(self._picked)
        self.nav.itemClicked.connect(self._clicked)
        lay.addWidget(self.nav, 1)
        lay.addWidget(foot)
        pages.currentChanged.connect(self._sync)
        self._sync(pages.currentIndex())

    def add_action(self, icon: str, action: QAction) -> None:
        """A row below the pages that runs `action` on a click. It's never lit, and the arrow keys don't run it."""
        item = QListWidgetItem(icons.tile_icon(icon), action.text())
        item.setToolTip(action.toolTip())
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav.addItem(item)
        self._actions[self.nav.row(item)] = action

    def _clicked(self, item: QListWidgetItem) -> None:
        row = self.nav.row(item)
        self._picked(row)  # also the lit row again: back to its page
        if row in self._actions:
            self._actions[row].trigger()

    def _picked(self, row: int) -> None:
        if row in self._actions:
            self._sync(self.pages.currentIndex())  # the open page's row stays lit
        elif row >= 0:
            self.pages.setCurrentIndex(self._index[row])

    def _sync(self, index: int) -> None:
        self.nav.blockSignals(True)
        index = self._under.get(index, index)
        if index in self._index:
            self.nav.setCurrentRow(self._index.index(index))
        else:
            self.nav.setCurrentRow(-1)
            self.nav.clearSelection()
        self.nav.blockSignals(False)
        self.device.set_selected(index == 0)


def breakable(text: str) -> str:
    """Lets a Windows path wrap (Qt doesn't break after a backslash), and a very long word too: either would
    widen what it's in."""
    text = text.replace("\\", "\\\u200b")
    return re.sub(r"([^\s/\\\u200b-]{20})(?=[^\s/\\\u200b-])", "\\1\u200b", text)


class ElidedLabel(QLabel):
    """One line that ends in ... when there's no room, and never makes the window wider."""

    def __init__(self):
        super().__init__()
        self._full = ""
        self.quiet = False  # keeps its text, shows none
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_full(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._fit()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        self.setText("" if self.quiet else self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width() - 2)))


class LogDrawer(QWidget):
    """The live terminal (every command and its output) or the plain log, open unless the user hides it: a strip under
    the page, or a column next to it when the window is wide enough for both. Hidden, the newest line stays in view.
    It lives in a splitter, which gives it room of its own; the size and the choice are remembered.

    The page comes first: what it needs to show everything, the terminal gives up, down to its least size, and folds
    to its one line when even that isn't enough. It opens again on the next page that leaves room. When the user or
    a job opens it on such a page it stays open there, and the page scrolls."""

    BESIDE = 1460  # window width from which the terminal goes next to the page
    LOW, NARROW = 120, 380  # the least it needs: under the page, next to it
    PAGE = 940  # next to it, the page gets this width before the terminal gets more than its least

    def __init__(self, export_btn: QPushButton):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.bar = QFrame()
        self.bar.setObjectName("logBar")
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(18, 5, 18, 5)
        self.toggle = QPushButton(tr("Show terminal"))
        self.toggle.setObjectName("link")
        self.toggle.setCheckable(True)
        self.open = False  # wanted, by the user or a job; it may be folded all the same
        self.insist = False  # opened by hand (or a job) on this page: not folded here
        self.pages: Pages | None = None
        self._arranging = False
        self._last: tuple = ()  # what the last arrangement was made for
        self.toggle.toggled.connect(self._toggled)
        self.toggle.clicked.connect(lambda on: settings.put("terminal_open", on))  # the user's choice, not a job's
        self.last = ElidedLabel()
        theme.tone(self.last, "muted")
        row.addWidget(self.toggle)
        self.terminal_btn, self.log_btn = QPushButton(tr("Terminal")), QPushButton(tr("Log"))
        self.terminal_btn.setToolTip(tr("Every adb and fastboot command OPxFlasher runs, live"))
        self.log_btn.setToolTip(tr("OPxFlasher's own messages only"))
        pick = QButtonGroup(self)
        for b in (self.terminal_btn, self.log_btn):
            b.setObjectName("segment")
            b.setCheckable(True)
            b.hide()
            pick.addButton(b)
            row.addWidget(b)
        row.addWidget(self.last, 1)
        self.terminal = TerminalBox(height=40, title=False)
        self.extras = (self.terminal.state, self.terminal.copy_btn, self.terminal.clear_btn)
        for w in self.extras:
            if isinstance(w, QPushButton):
                w.setObjectName("link")
            row.addWidget(w)
            w.hide()
        export_btn.setObjectName("link")
        row.addWidget(export_btn)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(20000)  # a very long session can't grow the log without limit
        self.box = QWidget()
        inner = QVBoxLayout(self.box)
        inner.setContentsMargins(18, 2, 18, 12)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.terminal)
        self.stack.addWidget(self.text)
        inner.addWidget(self.stack)
        self.terminal_btn.setChecked(True)
        self.log_btn.toggled.connect(self._pick)
        self.box.hide()
        lay.addWidget(self.bar)
        lay.addWidget(self.box, 1)
        self._save_size = QTimer(self, interval=400, singleShot=True)
        self._save_size.timeout.connect(self._remember_size)
        self._soon = QTimer(self, interval=0, singleShot=True)
        self._soon.timeout.connect(self.arrange)
        self._fit()

    def _pick(self, log: bool) -> None:
        self.stack.setCurrentWidget(self.text if log else self.terminal)
        for w in self.extras:
            w.setVisible(self.toggle.isChecked() and not log)

    # --- its place and size -------------------------------------------------------

    @property
    def split(self) -> QSplitter | None:
        w = self.parentWidget()
        return w if isinstance(w, QSplitter) else None

    @property
    def beside(self) -> bool:
        return self.split is not None and self.split.orientation() == Qt.Orientation.Horizontal

    def start(self, pages: Pages) -> None:
        """In its splitter: as the user left it, open the first time."""
        self.pages = pages
        self.split.splitterMoved.connect(self._moved)
        pages.currentChanged.connect(self._other_page)
        pages.needs_changed.connect(self._soon.start)
        self.toggle.setChecked(settings.get("terminal_open", True) is not False)
        self.insist = False

    def _moved(self, *_where) -> None:
        self.insist = True  # by hand: it stays like that on this page
        self._save_size.start()

    def _other_page(self, *_index) -> None:
        self.insist = False
        self._soon.start()

    def place(self, window_width: int) -> None:
        """Next to the page or under it: called when the window's size changes."""
        beside = self.open and window_width >= self.BESIDE - (60 if self.beside else 0)  # no flicker
        if self.split is not None and beside != self.beside:
            self.split.setOrientation(Qt.Orientation.Horizontal if beside else Qt.Orientation.Vertical)
            self._fit()
        self.arrange()

    def arrange(self) -> None:
        """Share the room: the page what it needs, the terminal the rest."""
        split = self.split
        if split is None or self._arranging or not self.isVisible():
            return
        self._arranging = True
        try:
            total = split.width() if self.beside else split.height()
            bar = self.bar.sizeHint().height()
            own = bar
            if self.open:
                saved = settings.get("terminal_size", {})
                saved = saved.get("beside" if self.beside else "under") if isinstance(saved, dict) else None
                own = saved if isinstance(saved, int) else round(total * 0.36) if self.beside else 180
                own = max(self._narrow() if self.beside else self.LOW, min(own, total // 2))  # the page keeps half
                own_wish = own
                if self.insist:
                    self._last = ()
                elif self.beside:
                    own = max(self._narrow(), min(own, total - self.PAGE))
                elif self.pages is not None:
                    have = split.sizes()[1]
                    room = have - self.pages.missing(split.width())  # what the page doesn't need
                    own = min(own, room) if room >= self.LOW else bar
                    now = (split.size(), self.pages.currentIndex(), self.pages.height() + have, own_wish,
                           self.pages.needs(split.width()))
                    if now == self._last and own > have:  # nothing changed but our own arrangement: no to and fro
                        own = have
                    self._last = now
            self._show(own > bar)
            if abs(split.sizes()[1] - own) > 1:
                split.setSizes([max(0, total - own), own])
        finally:
            self._arranging = False

    def _show(self, on: bool) -> None:
        """Open or folded: the look only, what the user wants stays."""
        if self.toggle.isChecked() != on:
            self.toggle.blockSignals(True)
            self.toggle.setChecked(on)
            self.toggle.blockSignals(False)
            self._dress()
        self._fit()

    def _narrow(self) -> int:
        return max(self.NARROW, self.bar.minimumSizeHint().width())

    def _fit(self) -> None:
        """Hidden: only the bar, and the splitter can't pull it open."""
        on, free = self.toggle.isChecked(), 16777215
        self.setMinimumSize(self._narrow() if on and self.beside else 0, self.LOW if on and not self.beside else 0)
        self.setMaximumHeight(free if on else self.bar.sizeHint().height())

    def _remember_size(self) -> None:
        if self.toggle.isChecked():
            saved = settings.get("terminal_size", {})
            settings.put("terminal_size", {**(saved if isinstance(saved, dict) else {}),
                                           "beside" if self.beside else "under": self.split.sizes()[1]})

    def _toggled(self, on: bool) -> None:
        self.open = self.insist = on
        self._dress()
        self._fit()
        self.place(self.window().width())

    def _dress(self) -> None:
        on = self.toggle.isChecked()
        self.box.setVisible(on)
        self.toggle.setText(tr("Hide terminal") if on else tr("Show terminal"))
        for b in (self.terminal_btn, self.log_btn):
            b.setVisible(on)
        self._pick(self.log_btn.isChecked())
        self.last.quiet = on  # the terminal has it
        self.last.set_full(self.last.toolTip())

    def open_terminal(self) -> None:
        """An operation starts: show what it does."""
        self.terminal_btn.setChecked(True)
        if self.toggle.isChecked():
            self.insist = True
        else:
            self.toggle.setChecked(True)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt): the splitter has its real size from now on
        super().showEvent(event)
        QTimer.singleShot(0, self._shown)

    def _shown(self) -> None:
        self.place(self.window().width())

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt): another font: the bar's height changes with it
        super().changeEvent(event)
        if event.type() in (event.Type.FontChange, event.Type.StyleChange) and hasattr(self, "stack"):
            self._fit()

    def say(self, text: str, terminal: bool = True) -> None:
        self.text.appendPlainText(text)
        if terminal:
            feed().console.note(text)
        lines = text.strip().splitlines()
        if lines:
            self.last.set_full(lines[-1])
