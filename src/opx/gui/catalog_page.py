"""The Official ROMs page: pick a ROM from Daniel Springer's OTA catalog. The download itself runs in the background
(downloads.py), so the page stays usable and so does the rest of the app."""

from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opx import catalog, modemhold, romprofile, settings
from opx import profile as profiles
from opx import update as up
from opx.gui import theme
from opx.gui.boxes import KeepLogo, KeepModem, QCheckBox, QRadioButton
from opx.gui.downloads import DONE, Download, release_needs_hardware
from opx.gui.downloads_panel import state_text
from opx.gui.shell import FlowLayout, Tile, action_bar
from opx.hardware import choice_texts
from opx.i18n import tr

COLUMNS = ("Version", "Region", "Model", "Security patch", "Built", "Size", "Status")
STATUS = COLUMNS.index("Status")
REGIONS = {"CN": "China", "GLO": "Global", "EU": "Europe", "IN": "India", "NA": "North America"}


def default_download_dir() -> Path:
    return Path.home() / "Downloads" / "OPxFlasher"


def folder_problem(folder: Path, rel: catalog.Release, copies: int) -> tuple[str, bool]:
    """Better said now than after an hour: can the folder be used, does it all fit? (problem, certain): what
    building `copies` full ROMs needs is only known roughly."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(folder).free
    except OSError as e:
        return tr("Can't save there:") + f" {e}", True
    there = catalog.finished_download(folder, rel) or catalog.partial_download(folder, rel)
    package = 0 if there is not None else rel.size
    have = f" {free / 1e9:.1f} GB " + tr("free in") + f" {folder}."
    if free < package:
        return tr("Not enough space:") + f" {rel.size_text} " + tr("needed,") + have, True
    if free < package + copies * rel.size:  # each about as big as the package, or bigger
        return (tr("Downloading and building may not fit: about") + f" {(package + copies * rel.size) / 1e9:.0f} GB "
                + tr("needed,") + have), False
    return "", False


def region_of(rel: catalog.Release) -> str:
    return up.region_code(rel.region) or (rel.region or "").strip().upper()


def region_name(code: str) -> str:
    return tr(REGIONS[code]) if code in REGIONS else code or tr("Other")


def version_key(rel: catalog.Release) -> tuple:
    """By number, not by text: 16.0.10 is newer than 16.0.3."""
    return up.parse_version(rel.version) or up.parse_version(rel.ota_version) or (), rel.build_timestamp or ""


def smart_order(releases: list[catalog.Release], model: str, region: str = "") -> list[catalog.Release]:
    """The phone's own model first, then its own region, the other regions together (the one with the newest build
    first), and the newest build on top in each."""
    def group(r):
        return r.model.upper() == model.upper(), region_of(r)

    newest: dict[tuple, tuple] = {}
    for r in releases:
        newest[group(r)] = max(newest.get(group(r), ((), "")), version_key(r))
    return sorted(releases, key=lambda r: (group(r)[0], bool(region) and region_of(r) == region, newest[group(r)],
                                           group(r)[1], r.model, version_key(r)), reverse=True)


# what a click on a column heading sorts by
SORT_KEYS = (version_key, lambda r: region_name(region_of(r)), lambda r: r.model.upper(), lambda r: r.security_patch or "",
             lambda r: r.build_timestamp or "", lambda r: r.size)
NEWEST_FIRST = (0, 3, 4, 5)  # the first click on these: the biggest on top


ROWS_HEIGHT = 136  # the heading and three ROMs at least; all the room the page has over is the table's


class _Table(QTableWidget):
    def sizeHint(self) -> QSize:  # noqa: N802 (Qt): not Qt's 192, which the page would reserve
        return QSize(super().sizeHint().width(), ROWS_HEIGHT)


class CatalogPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.manager = win.downloads
        self.model = self.region = self.android = self.build = self.serial = self.installed = ""
        self.applied: tuple = ()  # (serial, name, settings) of the saved profile this page started with
        self.profile_name = ""
        self.all: list[catalog.Release] = []  # what the catalog answered
        self.releases: list[catalog.Release] = []  # what the table shows, row by row
        self.sort: tuple[int, bool] | None = None  # (column, descending); None: smart_order
        self.loading = 0  # the number of the newest question; older answers are ignored
        self.busy = False

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        self.back_btn = QPushButton("‹ " + tr("ROMs"))
        self.back_btn.setObjectName("link")
        look = QHBoxLayout()
        look.addWidget(QLabel(tr("Phone model:")))
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText(tr("PJZ110, CPH2653 ... (Settings > About phone, or the box)"))
        self.model_edit.returnPressed.connect(self.look_up)
        self.look_btn = QPushButton(tr("Show ROMs"))
        self.look_btn.clicked.connect(self.look_up)
        look.addWidget(self.model_edit, 1)
        look.addWidget(self.look_btn)
        look.addWidget(self.back_btn)
        layout.addLayout(look)

        self.status = QLabel(tr("Connect the phone, or type its model number."))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.regions = FlowLayout(spacing=6)
        self.region_group = QButtonGroup(self)
        self.region_btns: dict[str, QPushButton] = {}
        layout.addLayout(self.regions)

        self.table = _Table(0, len(COLUMNS))
        theme.table(self.table)
        self.table.setHorizontalHeaderLabels([tr(c) for c in COLUMNS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(ROWS_HEIGHT)
        self.table.verticalHeader().setDefaultSectionSize(32)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setStretchLastSection(True)
        head.setSectionsClickable(True)
        head.sectionClicked.connect(self._sort_by)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, 1)

        self.others = QCheckBox(tr("Also show other variants of this phone (other regions)"))
        self.others.toggled.connect(self.load)
        layout.addWidget(self.others)

        make = QGroupBox(tr("Build it for"))
        make_lay = QVBoxLayout(make)
        tiles = FlowLayout(spacing=10, cell=260)
        self.for_opx = Tile("folder", tr("OPxFlasher"), tr("An image folder, flashed from the PC"))
        self.for_opx.setChecked(True)
        self.for_recovery = Tile("zip", tr("Custom recovery"), tr("A zip for AERA, OrangeFox or TWRP"))
        for box in (self.for_opx, self.for_recovery):
            box.toggled.connect(self._update_buttons)
            tiles.addWidget(box)
        self.keep_recovery = QCheckBox(tr("Keep my custom recovery"))
        self.keep_recovery.setToolTip(tr("The recovery zip leaves the ROM's recovery out, so AERA / OrangeFox stays "
                                         "on the phone after flashing it."))
        self.keep_logo = KeepLogo()
        make_lay.addLayout(tiles)
        keep = FlowLayout(spacing=16, rows=2)
        keep.addWidget(self.keep_recovery)
        keep.addWidget(self.keep_logo)
        self.keep_modem = KeepModem(short=True)
        keep.addWidget(self.keep_modem)
        make_lay.addLayout(keep)
        # Android 17 zips (OnePlus 13, 13T): China hardware, also converted, keeps its own abl / engineering_cdt
        self.hw_label = QLabel(tr("Recovery zip for:"))
        self.hw_cn, self.hw_global = QRadioButton(tr("China hardware")), QRadioButton(tr("Global hardware"))
        hw_row = FlowLayout(spacing=14)
        for w in (self.hw_label, self.hw_cn, self.hw_global):
            hw_row.addWidget(w)
        make_lay.addLayout(hw_row)
        self.hw_words = tr(
            "The zip leaves out this ROM's abl and engineering_cdt, so the phone keeps its own and fastboot keeps "
            "working. Flash it in AERA / OrangeFox or with OPxFlasher. Don't take updates from the phone's own "
            "updater: it writes the ROM's abl / engineering_cdt, which break fastboot on China hardware.")
        self.hw_note = QLabel(self.hw_words)
        self.hw_note.setWordWrap(True)
        theme.tone(self.hw_note, "warn")
        make_lay.addWidget(self.hw_note)
        for b in (self.hw_cn, self.hw_global):
            b.toggled.connect(self._update_buttons)
        layout.addWidget(make)

        save = QHBoxLayout()
        self.folder_edit = QLineEdit(settings.get("download_folder") or str(default_download_dir()))
        self.folder_edit.editingFinished.connect(self._folder_changed)
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse)
        save.addWidget(QLabel(tr("Save to:")))
        save.addWidget(self.folder_edit, 1)
        save.addWidget(browse)
        layout.addLayout(save)

        self.convert_btn = QPushButton(tr("Download and convert"))
        self.convert_btn.setObjectName("primary")
        self.convert_btn.setToolTip(tr("Download, then make the full ROM you ticked above"))
        self.convert_btn.clicked.connect(self.download_and_convert)
        self.download_btn = QPushButton(tr("Download only"))
        self.download_btn.setToolTip(tr("Download the full OTA zip (MD5 checked)"))
        self.download_btn.clicked.connect(self.download)
        self.footer = action_bar(self.convert_btn, self.download_btn)

        self.credit = QLabel()
        self.credit.setWordWrap(True)
        self.credit.setOpenExternalLinks(True)
        theme.tone(self.credit, "muted")
        layout.addWidget(self.credit)
        theme.notifier.changed.connect(self._show_credit)
        self._show_credit()
        self.manager.changed.connect(self._download_changed)
        self._update_buttons()

    def _show_credit(self) -> None:
        self.credit.setText(
            f'<a style="color:{theme.colour("info")}" href="{catalog.SITE}">{catalog.CREDIT}</a>. '
            "Packages come straight from OPPO / OnePlus servers.")

    # --- which phone ----------------------------------------------------------

    def open(self, model: str = "", android: str = "", build: str = "", region: str = "", hardware: str = "",
             serial: str = "", installed: str = "") -> None:
        """Show the ROMs for this phone; without a model, for the one looked up last."""
        known = bool(model)
        model = (model or self.model or settings.get("catalog_model") or "").upper()
        if model != self.model:
            self._reset()
        self.model, self.region = model, region
        self.android, self.build = android, build
        self.serial, self.installed = serial, installed  # the build it runs: PJZ110_17.0.1.202(CN01)
        self.model_edit.setText(model)
        if known or not (self.hw_cn.isChecked() or self.hw_global.isChecked()):
            self._set_hardware(hardware)
        self.keep_logo.restore()
        self._use_profile(serial)
        if model:
            self.load()

    def _use_profile(self, serial: str) -> None:
        """What was saved for this phone (Check for update), once: what's changed here afterwards stays."""
        self.profile_name, p = romprofile.for_phone(serial)
        if p is None or self.applied == (serial, self.profile_name, p):
            return
        self.applied = (serial, self.profile_name, p)
        self.for_opx.setChecked(p.make_folder)
        self.for_recovery.setChecked(p.make_zip)
        self.keep_recovery.setChecked(p.keep_recovery)
        self.keep_logo.setChecked(p.keep_logo)
        if p.folder:
            self.folder_edit.setText(p.folder)
        if p.hardware and not self.hardware:  # else it's set on the Phone page
            self._set_hardware(p.hardware)

    def _set_hardware(self, hardware: str) -> None:
        group = [self.hw_cn, self.hw_global]
        for b in group:
            b.setAutoExclusive(False)
        self.hw_cn.setChecked(hardware == "cn")
        self.hw_global.setChecked(hardware == "global")
        for b in group:
            b.setAutoExclusive(True)

    def _reset(self) -> None:
        self.all, self.sort = [], None
        self.others.blockSignals(True)
        self.others.setChecked(False)
        self.others.blockSignals(False)
        self.table.horizontalHeader().setSortIndicatorShown(False)
        self._show([])

    def look_up(self) -> None:
        model = self.model_edit.text().strip().upper()
        if not model:
            self.status.setText(tr("Connect the phone, or type its model number."))
            return
        if model != self.model:  # typed: nothing is known about that phone but its model
            self._reset()
            self.model, self.region, self.android, self.build = model, "", "", ""
            self.serial = self.installed = ""
            self.profile_name = ""
        settings.put("catalog_model", model)
        self.load()

    # --- the list ---------------------------------------------------------------

    def load(self) -> None:
        if not self.model:
            return
        self.loading += 1
        self.busy = True
        self._update_buttons()
        n, model = self.loading, self.model
        device = self.all[0].device if self.others.isChecked() and self.all else ""
        self.status.setText(tr("Looking up ROMs for") + f" {device or model}...")

        def ask():
            try:
                return n, catalog.fetch(device=device) if device else catalog.for_phone(model)
            except catalog.CatalogError as e:
                return n, e

        self.win._dialog_job(ask, self._answered, self._broke)

    def _broke(self, exc: BaseException) -> None:
        self._answered((self.loading, exc))

    def _answered(self, answer) -> None:
        n, releases = answer
        if n != self.loading:
            return
        self.busy = False
        if isinstance(releases, BaseException):
            self.status.setText(str(releases))
            self.win.say(f"Official ROMs: {releases}")
            self._update_buttons()
            return
        self.all = releases
        present = [region_of(r) for r in smart_order(releases, self.model, self.region)]
        codes = list(dict.fromkeys(present))
        # the phone's own region is picked for you; looking at the other variants means all of them
        self._make_region_buttons(codes, "" if self.others.isChecked() or self.region not in codes else self.region)
        self._fill()
        own = sum(r.model.upper() == self.model.upper() for r in releases)
        if not releases:
            text = tr("The catalog has no ROMs for") + f" {self.model} " + tr("yet.")
        else:
            text = f"{own} ROM(s) for {self.model}" + (f", {len(releases) - own} for other variants" if len(releases) > own else "")
            text += ". " + tr("Newest first. It's checked against your phone before anything is flashed.")
            if self.profile_name:
                text += " " + tr("Your saved profile is used:") + f" {self.profile_name}."
            if catalog.last_source != catalog.API:
                text += f" (The OTA catalog didn't answer; list from {catalog.describe_source(catalog.last_source)}.)"
        self.status.setText(text)

    def _make_region_buttons(self, codes: list[str], pick: str) -> None:
        for b in self.region_btns.values():
            self.region_group.removeButton(b)
            self.regions.removeWidget(b)
            b.hide()
            b.deleteLater()
        self.region_btns = {}
        if len(codes) < 2:
            return
        for code in ["", *codes]:
            n = len(self.all) if not code else sum(region_of(r) == code for r in self.all)
            b = QPushButton((region_name(code) if code else tr("All")) + f"  {n}")
            b.setObjectName("segment")
            b.setCheckable(True)
            b.setChecked(code == pick)
            b.clicked.connect(lambda _c=False: self._fill())
            self.region_group.addButton(b)
            self.regions.addWidget(b)
            self.region_btns[code] = b

    def show_region(self, code: str) -> None:
        self.region_btns[code].click()

    def _shown_region(self) -> str:
        return next((code for code, b in self.region_btns.items() if b.isChecked()), "")

    def _sort_by(self, column: int) -> None:
        if column == STATUS:  # nothing to sort by there: back to the order it started with
            self.sort = None
        elif self.sort is not None and self.sort[0] == column:
            self.sort = (column, not self.sort[1])
        else:
            self.sort = (column, column in NEWEST_FIRST)
        head = self.table.horizontalHeader()
        head.setSortIndicatorShown(self.sort is not None)
        if self.sort is not None:
            head.setSortIndicator(column, Qt.SortOrder.DescendingOrder if self.sort[1] else Qt.SortOrder.AscendingOrder)
        self._fill()

    def _fill(self) -> None:
        """The table: this region, in this order, the same ROM still selected."""
        keep = self.selected()
        code = self._shown_region()
        rows = smart_order([r for r in self.all if not code or region_of(r) == code], self.model, self.region)
        if self.sort is not None:
            rows.sort(key=SORT_KEYS[self.sort[0]], reverse=self.sort[1])
        self._show(rows)
        if rows:
            self._select(keep.id if keep is not None else rows[0].id)

    def _show(self, rows: list[catalog.Release]) -> None:
        self.table.blockSignals(True)
        self.releases = rows
        self.table.clearSelection()
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            cells = (r.version, region_name(region_of(r)), r.model, r.security_patch or "-", (r.build_timestamp or "")[:10],
                     r.size_text, "")
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self._show_states()
        self.table.blockSignals(False)
        self._update_buttons()

    def _select(self, release_id: str) -> None:
        self.table.selectRow(next((i for i, r in enumerate(self.releases) if r.id == release_id), 0))
        self._update_buttons()

    def _state_of(self, r: catalog.Release) -> tuple[str, str]:
        """(what the last column says, its colour)."""
        d = self.manager.find(r, self.folder) or self.manager.find(r)  # also one that goes to another folder
        if d is not None and d.state != DONE:
            return (state_text(d) + (f" {int(d.fraction * 100)}%" if d.running and not d.stopping else ""),
                    "info" if d.running and not d.stopping else "warn")
        if catalog.finished_download(self.folder, r) is not None:
            return tr("Downloaded"), "good"
        if r.model.upper() != self.model.upper():
            return tr("Other variant") + (", " + tr("latest") if r.is_latest else ""), "muted"
        if self.region and region_of(r) != self.region:
            return tr("Other region") + (", " + tr("latest") if r.is_latest else ""), "muted"
        return (tr("Latest"), "good") if r.is_latest else ("", "muted")

    def _show_states(self, only: catalog.Release | None = None) -> None:
        from PySide6.QtGui import QColor

        for i, r in enumerate(self.releases):
            if only is not None and r.id != only.id:
                continue
            text, colour = self._state_of(r)
            item = self.table.item(i, STATUS)
            if item is not None and item.text() != text:
                item.setText(text)
                item.setForeground(QColor(theme.colour(colour)))

    def _download_changed(self, d: Download | None) -> None:
        if self.isVisible() and self.releases:
            self._show_states(d.release if d is not None else None)
            if d is None:
                self._update_buttons()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self._show_states()
        self._update_buttons()

    # --- the choice ---------------------------------------------------------------

    @property
    def folder(self) -> Path:
        return Path(self.folder_edit.text().strip() or default_download_dir()).expanduser()

    def _folder_changed(self) -> None:
        settings.put("download_folder", str(self.folder))
        self._show_states()
        self._update_buttons()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Save ROMs in"), str(self.folder))
        if folder:
            self.folder_edit.setText(folder)
            self._folder_changed()

    def selected(self) -> catalog.Release | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self.releases[rows[0].row()] if rows and rows[0].row() < len(self.releases) else None

    def hardware_needed(self) -> bool:
        """The selected ROM's recovery zip depends on the phone's hardware (OnePlus 13, Android 17+)."""
        rel = self.selected()
        return bool(rel and self.for_recovery.isChecked() and release_needs_hardware(rel))

    @property
    def hardware(self) -> str:
        return "cn" if self.hw_cn.isChecked() else "global" if self.hw_global.isChecked() else ""

    def _update_buttons(self) -> None:
        needed = self.hardware_needed()
        if needed:
            prof = profiles.detect({"ro.product.model": self.selected().model})
            for b, words in zip((self.hw_cn, self.hw_global), choice_texts(prof, short=True), strict=True):
                b.setText(words)
            self.hw_note.setText(" ".join(x for x in (self.hw_words, prof.cn_hardware_note) if x))
        for w in (self.hw_label, self.hw_cn, self.hw_global):
            w.setVisible(needed)
        self.hw_note.setVisible(needed and self.hardware == "cn")
        rel = self.selected()
        hold = None
        if needed and self.hardware == "cn" and modemhold.concerns_release(prof, rel):
            hold = modemhold.choice(prof, self.installed, self.serial, rel.model)
        self.keep_modem.offer(hold)
        d = self.manager.find(rel, self.folder) if rel is not None else None
        free = rel is not None and not self.busy and (d is None or d.removing or not (d.running or d.state == "waiting"))
        self.download_btn.setEnabled(free)
        self.convert_btn.setEnabled(free and (self.for_opx.isChecked() or self.for_recovery.isChecked())
                                    and not (needed and not self.hardware))
        for w in (self.keep_recovery, self.keep_logo):
            w.setVisible(self.for_recovery.isChecked())
        self.others.setEnabled(not self.busy and bool(self.all))

    # --- start --------------------------------------------------------------------

    def download_and_convert(self) -> None:
        make_zip = self.for_recovery.isChecked()
        self._start(make_folder=self.for_opx.isChecked(), make_zip=make_zip,
                    hardware=self.hardware if self.hardware_needed() else "",
                    keep_recovery=make_zip and self.keep_recovery.isChecked(),
                    keep_logo=make_zip and self.keep_logo.isChecked(),
                    keep_modem=make_zip and self.keep_modem.choice is not None and self.keep_modem.isChecked())

    def download(self) -> None:
        self._start()

    def _start(self, **options) -> None:
        rel = self.selected()
        if rel is None:
            return
        own = rel.model.upper() == self.model.upper()
        if not own:
            answer = QMessageBox.question(
                self, tr("Different variant"),
                f"This ROM is for {rel.device} {rel.region} ({rel.model}); your phone is {self.model}.\n\n"
                "Flashing another variant changes the region and needs a data wipe. "
                "Download it anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        folder = self.folder
        problem, certain = folder_problem(
            folder, rel, bool(options.get("make_folder")) + bool(options.get("make_zip")))
        if problem and certain:
            QMessageBox.warning(self, tr("Official ROMs"), problem)
            return
        if problem and QMessageBox.question(
                self, tr("Official ROMs"), problem + "\n\n" + tr("Start anyway?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        settings.put("download_folder", str(folder))
        self.manager.add(Download(rel, folder, android=self.android if own else "", build=self.build if own else "",
                                  **options))
        self._update_buttons()
