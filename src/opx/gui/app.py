"""OPxFlasher desktop app (PySide6). Phase 1: read-only backup."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from contextlib import nullcontext
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QKeySequence, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opx import (
    __version__,
    apphistory,
    cmdwindow,
    customrec,
    guide,
    lockstate,
    phoneinfo,
    romprofile,
    settings,
    support,
)
from opx import apps as ap
from opx import backup as bk
from opx import device as dev
from opx import flash as fl
from opx import hardware as hwm
from opx import plan as pn
from opx import reboot as rb
from opx import root as rootmod
from opx.gui import screen, theme
from opx.gui.apps_tab import AppsTab
from opx.gui.boxes import QCheckBox, QRadioButton
from opx.gui.build_page import BuildPage
from opx.gui.catalog_page import CatalogPage
from opx.gui.console_page import ConsolePage
from opx.gui.diag_tab import DiagTab
from opx.gui.downloads import BUILDING, Download, DownloadManager, Verify
from opx.gui.downloads_panel import DownloadsButton, DownloadsPanel
from opx.gui.flash_dialog import FlashDialog
from opx.gui.guide_page import GuidePage
from opx.gui.icon import app_icon, set_windows_app_id
from opx.gui.image_tab import ImageTab
from opx.gui.lock_page import LockPage
from opx.gui.notify import Notifier
from opx.gui.phone_view import PhoneView, state_for
from opx.gui.pointer import Pointer
from opx.gui.report_page import ReportPage
from opx.gui.root_tab import RootTab
from opx.gui.shell import FlowLayout, LogDrawer, Pages, Sidebar, StatCard, Tile, action_bar, button_row
from opx.gui.terminal import feed
from opx.gui.verify_page import VerifyPage
from opx.i18n import tr
from opx.profile import MODE_TEXT, MODES
from opx.rom.ota import open_rom
from opx.session import Session, open_session
from opx.tools import PhoneBusy, Tool, fetch_platform_tools, missing_tools, quietly


def human(n: int | None) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return str(n)


def make_table(headers: list[str], stretch: int) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    header = table.horizontalHeader()
    for col in range(len(headers)):
        mode = QHeaderView.Stretch if col == stretch else QHeaderView.ResizeToContents
        header.setSectionResizeMode(col, mode)
    theme.table(table)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setWordWrap(True)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.verticalHeader().setDefaultSectionSize(30)
    return table


class JobSignals(QObject):
    done = Signal(object)
    failed = Signal(object)
    event = Signal(object)


class Job(QRunnable):
    """Runs a blocking function off the UI thread."""

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals = JobSignals()
        self.setAutoDelete(False)

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except BaseException as exc:  # report everything to the UI
            self.signals.failed.emit(exc)
        else:
            self.signals.done.emit(result)


def _phone_status(session: Session, quiet: bool) -> tuple[Session, phoneinfo.Status]:
    with quietly() if quiet else nullcontext():
        return session, phoneinfo.read(session.adb)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"OPxFlasher {__version__}")
        self.setWindowIcon(app_icon())
        self.resize(1180, 860)
        self.pool = QThreadPool.globalInstance()
        self.jobs: list[Job] = []
        self.devices: list[dev.Device] = []
        self.session: Session | None = None
        self.last_facts: dict[str, str] = {}  # the last connected phone, for log exports
        self.last_props: dict[str, str] = {}  # ...and its props
        # serial -> props from Android (not a recovery): what the phone is and runs, to compare a ROM
        # with it while it's in fastboot / recovery, where Android can't be asked
        self.android_props: dict[str, dict[str, str]] = {}
        self.unlocked: dict[str, bool] = {}  # serial -> what its bootloader said last
        self.plan: bk.Plan | None = None
        self.cancel_flag = threading.Event()
        self.last_folder: Path | None = None
        self.busy = False
        self.cancellable = False  # True only while a backup or recovery zip runs
        self.tools_ok = True
        self.polling = False
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(self.POLL_MS)
        self.poll_timer.timeout.connect(self.poll_devices)
        self.asking_status = False
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(self.STATUS_MS)
        self.status_timer.timeout.connect(self.ask_status)
        self._after_battery = None  # what goes on once the battery is known
        # A flash or restore runs. Only its own end clears this: `busy` is also cleared by other jobs' ends
        self.writing = False
        self.unfinished_rom: Path | None = None  # what a stopped flash still has to be resumed from
        self.notifier = Notifier(self)
        self.downloads = DownloadManager(self, say=self.say, whisper=feed().console.note,
                                         files_in_use=self._files_in_use)
        self.downloads.finished.connect(self._download_finished)
        self.placed = False  # main() puts the window in place; then its size and place are remembered
        self._build_ui()
        self._update_buttons()

    # --- layout -----------------------------------------------------------

    def _build_ui(self) -> None:
        # --- Phone page ----------------------------------------------------
        phone_tab = QWidget()
        phone_tab.setObjectName("phonePage")
        phone_layout = QVBoxLayout(phone_tab)
        phone_layout.setSpacing(4)
        hero = QHBoxLayout()
        hero.setSpacing(24)
        self.phone_view = PhoneView()
        hero.addWidget(self.phone_view, 0, Qt.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(6)
        self.device_name = QLabel(tr("No phone"))
        self.device_name.setObjectName("deviceName")
        self.device_name.setWordWrap(True)
        words.addWidget(self.device_name)
        self.device_line = QLabel()
        self.device_line.setWordWrap(True)
        theme.tone(self.device_line, "muted")
        words.addWidget(self.device_line)
        self.device_combo = QComboBox()
        self.device_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.device_combo.setToolTip(tr("More than one phone is connected: choose which one to work with"))
        self.device_combo.currentIndexChanged.connect(self._device_selected)
        self.device_combo.hide()  # shown when there's more than one phone to choose from
        words.addWidget(self.device_combo)
        words.addSpacing(6)
        self.update_btn = QPushButton(tr("Check for update"))
        self.update_btn.setObjectName("primary")
        self.update_btn.setToolTip(tr("Newest official build for this phone's own variant, downloaded and installed "
                                      "by OPxFlasher: keeps a China-hardware phone's abl / engineering_cdt and "
                                      "your custom recovery, which the phone's own updater would replace"))
        self.update_btn.clicked.connect(self.check_for_update)
        self.refresh_btn = QPushButton(tr("Refresh"))
        self.refresh_btn.clicked.connect(self.refresh_devices)
        self.tools_btn = QPushButton(tr("Download adb and fastboot"))
        self.tools_btn.setToolTip(tr("Downloads Google's official platform-tools (Google's terms apply)"))
        self.tools_btn.clicked.connect(self.download_tools)
        self.tools_btn.hide()
        self.usb_btn = QPushButton(tr("Not showing up?"))
        self.usb_btn.setToolTip(tr("Phone not showing up? Check USB drivers (Windows) or permissions (Linux)"))
        self.usb_btn.clicked.connect(self.usb_check)
        self.rescue_btn = QPushButton(tr("Won't start?"))
        self.rescue_btn.setToolTip(tr("Phone won't start? See what state it's in (fastboot, recovery, 9008, ...) "
                                      "and what to try"))
        self.rescue_btn.clicked.connect(self.open_rescue)
        words.addLayout(button_row(self.update_btn, self.refresh_btn, self.tools_btn))
        self.lock_btn = QPushButton(tr("Lock check..."))
        self.lock_btn.setToolTip(tr("Read-only: is anything custom left, before you lock the bootloader yourself?"))
        self.lock_btn.clicked.connect(lambda: self.open_lock_check())
        words.addLayout(button_row(self.usb_btn, self.rescue_btn, self.lock_btn))
        # live values, only while the phone runs Android: nothing else is ever asked for them
        self.stat_box = QWidget()
        stats = FlowLayout(self.stat_box, spacing=8, cell=220)
        self.stat_cards: dict[str, StatCard] = {}
        for key, icon, text in (("battery", "battery", tr("Battery")), ("temperature", "heat", tr("Temperature")),
                                ("network", "signal", tr("Network")), ("storage", "storage", tr("Storage")),
                                ("memory", "memory", tr("Memory")), ("uptime", "clock", tr("Running for"))):
            self.stat_cards[key] = StatCard(icon, text)
            stats.addWidget(self.stat_cards[key])
        self.stat_box.hide()
        words.addSpacing(6)
        words.addWidget(self.stat_box)
        words.addStretch(1)
        hero.addLayout(words, 1)
        phone_layout.addLayout(hero)

        reboot_box = QGroupBox(tr("Restart to"))
        reboot_row = button_row()
        reboot_box.setLayout(reboot_row)
        reboot_row.setContentsMargins(8, 8, 8, 8)
        self.reboot_btns: dict[str, QPushButton] = {}
        for target, text in (("system", tr("Android")), ("bootloader", tr("Bootloader")),
                             ("fastbootd", tr("Fastbootd")), ("recovery", tr("Recovery"))):
            btn = QPushButton(text)
            btn.clicked.connect(lambda _c=False, t=target: self.reboot_to(t))
            self.reboot_btns[target] = btn
            reboot_row.addWidget(btn)
        phone_layout.addWidget(reboot_box)

        info_box = QGroupBox(tr("Details"))
        grid = QGridLayout(info_box)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(9)
        self.info_labels: dict[str, QLabel] = {}
        software = (
            ("os", tr("System")),
            ("android", tr("Android")),
            ("build", tr("Build")),
            ("security_patch", tr("Security patch")),
            ("kernel", tr("Kernel")),
            ("modem", tr("Modem")),
            ("slot_suffix", tr("Active slot")),
        )
        phone = (
            ("model", tr("Model")),
            ("variant", tr("Variant")),
            ("profile", tr("Profile")),
            ("chip", tr("Chip")),
            ("bootloader", tr("Bootloader")),
            ("access", tr("Root access")),
            ("last_backup", tr("Last backup")),
        )
        half = max(len(software), len(phone))
        places = [(row, col, *what) for col, rows in ((0, software), (2, phone)) for row, what in enumerate(rows)]
        for row, col, key, text in places:
            name = QLabel(text)
            theme.tone(name, "muted")
            lbl = QLabel(tr("-"))
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.info_labels[key] = lbl
            grid.addWidget(name, row, col, Qt.AlignTop)
            grid.addWidget(lbl, row, col + 1, Qt.AlignTop)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        # the phone's hardware, said once by the owner (a converted phone reports its new model)
        self.hw_combo = QComboBox()
        self.hw_combo.addItem(tr("Not set (choose)"), "")
        for code in hwm.CHOICES:
            self.hw_combo.addItem(tr(hwm.label(code)), code)
        self.hw_combo.setToolTip(tr("Which hardware this phone really is. A phone converted from China to Global "
                                    "is still China hardware. Flashing uses it (Android 17 on China hardware is "
                                    "flashed its own way); saved per phone."))
        self.hw_combo.activated.connect(self._hardware_chosen)
        hw_name = QLabel(tr("Hardware"))
        theme.tone(hw_name, "muted")
        grid.addWidget(hw_name, half, 0, Qt.AlignVCenter)
        grid.addWidget(self.hw_combo, half, 1, 1, 3, Qt.AlignLeft)
        phone_layout.addWidget(info_box)
        phone_layout.addStretch(1)

        self.banner = QLabel()
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        self.banner.setOpenExternalLinks(False)
        self.banner.linkActivated.connect(self._banner_link)
        self.banner.hide()

        # --- Backup page ---------------------------------------------------
        backup_tab = QWidget()
        backup_layout = QVBoxLayout(backup_tab)
        opt_box = QGroupBox(tr("What to back up"))
        opt_layout = QVBoxLayout(opt_box)
        self.mode_group = QButtonGroup(self)
        modes = FlowLayout(spacing=10, cell=230)
        for i, mode in enumerate(MODES):
            name, _, what = MODE_TEXT[mode].partition(" (")
            tile = Tile({"network": "signal", "critical": "shield"}.get(mode, "layers"), tr(name),
                        (what if what.startswith("oplus") else what[:1].upper() + what[1:]).rstrip(")"))
            tile.setProperty("mode", mode)
            if mode == "critical":
                tile.setChecked(True)
            self.mode_group.addButton(tile, i)
            modes.addWidget(tile)
        opt_layout.addLayout(modes)
        self.mode_group.buttonToggled.connect(lambda *_: self._invalidate_plan())

        out_row = QHBoxLayout()
        self.out_edit = QLineEdit(str(Path.home() / "OPxFlasher-backups"))
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse)
        out_row.addWidget(QLabel(tr("Save to:")))
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(browse)
        opt_layout.addLayout(out_row)
        self.verify_box = QCheckBox(tr("Verify every image on the phone with sha256sum (recommended)"))
        self.verify_box.setChecked(True)
        opt_layout.addWidget(self.verify_box)

        self.preview_btn = QPushButton(tr("Preview"))
        self.preview_btn.clicked.connect(self.preview)
        self.start_btn = QPushButton(tr("Start backup"))
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.start_backup)
        self.cancel_btn = QPushButton(tr("Cancel"))
        self.cancel_btn.clicked.connect(self.cancel)
        self.open_btn = QPushButton(tr("Open folder"))
        self.open_btn.clicked.connect(self._open_folder)
        # what you do with a backup afterwards: one "Use a backup" menu instead of three more buttons
        self.use_backup_btn = QPushButton(tr("Use a backup"))
        self.use_backup_btn.setToolTip(tr("Verify a backup, restore the whole OS from it, or make a recovery zip"))
        use_menu = QMenu(self.use_backup_btn)
        self.verify_backup_act = use_menu.addAction(tr("Verify a backup..."), self.verify_existing)
        self.restore_rom_act = use_menu.addAction(tr("Restore full ROM..."), self.restore_full_rom)
        self.restore_rom_act.setToolTip(tr("Put the whole OS back from a Full firmware backup of this phone"))
        self.restore_zip_act = use_menu.addAction(tr("Make recovery zip..."), self.make_restore_zip)
        self.restore_zip_act.setToolTip(tr("Turn a Full firmware backup into a zip you can flash in AERA, OrangeFox or TWRP"))
        use_menu.setToolTipsVisible(True)
        self.use_backup_btn.setMenu(use_menu)
        self.use_backup_btn.setProperty("menu", True)
        backup_layout.addWidget(opt_box)

        self.item_label = QLabel(tr("Idle"))
        self.item_bar = QProgressBar()
        self.item_bar.setFormat("Current partition  %p%")
        self.overall_bar = QProgressBar()
        self.overall_bar.setFormat("Overall  %p%")
        for w in (self.item_label, self.item_bar, self.overall_bar):
            w.hide()  # shown once a backup runs
        backup_tab.footer = action_bar(self.start_btn, self.preview_btn, self.cancel_btn, self.open_btn,
                                        self.use_backup_btn, above=(self.item_label, self.item_bar, self.overall_bar))

        self.table = make_table(["Partition", "Size", "Path", "Status"], stretch=2)
        self.table.setMinimumHeight(200)
        self.table.hide()  # shown once there's something in it (Preview or Start backup)
        backup_layout.addWidget(self.table, 100)
        backup_layout.addStretch(1)

        # --- ROMs page: get, verify and convert ROMs (nothing touches the phone) ------
        build_tab = QWidget()
        build_layout = QVBoxLayout(build_tab)
        b_box = QGroupBox(tr("Your ROM"))
        b_form = QVBoxLayout(b_box)
        b_row = QHBoxLayout()
        self.build_rom_edit = QLineEdit()
        self.build_rom_edit.setPlaceholderText("Full OTA zip, payload.bin, image folder, flasher-kit zip or a full ROM")
        b_file = QPushButton(tr("File..."))
        b_file.clicked.connect(self._choose_rom_file)
        b_folder = QPushButton(tr("Folder..."))
        b_folder.clicked.connect(self._choose_rom_folder)
        b_row.addWidget(QLabel(tr("ROM:")))
        b_row.addWidget(self.build_rom_edit, 1)
        b_row.addWidget(b_file)
        b_row.addWidget(b_folder)
        b_form.addLayout(b_row)
        self.catalog_btn = Tile("download", tr("Official ROMs..."),
                                tr("Download the newest one for your phone from the maker's own servers"), checkable=False)
        self.catalog_btn.setToolTip("Download an official ROM for your phone (OTA catalog by Daniel Springer)")
        self.catalog_btn.clicked.connect(lambda: self.open_catalog())
        self.verify_btn = Tile("check", tr("Verify ROM..."), tr("Every byte checked: complete, undamaged, and who can install it"),
                               checkable=False)
        self.verify_btn.setToolTip(tr("Is this ROM complete and undamaged, and can OPxFlasher / OrangeFox / AERA "
                                      "install it? No phone needed."))
        self.verify_btn.clicked.connect(lambda: self.open_verify())
        self.convert_btn = Tile("layers", tr("Build a full ROM..."),
                                tr("An image folder to flash from here, or a recovery zip that keeps what's yours"),
                                checkable=False)
        self.convert_btn.setToolTip(tr("Make a recovery zip (OrangeFox / TWRP / AERA) or an image folder "
                                       "from this ROM"))
        self.convert_btn.clicked.connect(lambda: self.open_convert())
        self.build_rom_info = QLabel("")
        self.build_rom_info.setObjectName("romInfo")
        self.build_rom_info.setWordWrap(True)
        self.build_rom_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.build_rom_info.hide()
        b_form.addWidget(self.build_rom_info)
        b_help = QLabel(tr("Already have one? Choose it here, then Verify or Build. Flash it on the Flash ROM page."))
        b_help.setWordWrap(True)
        theme.tone(b_help, "muted")
        b_form.addWidget(b_help)
        tools_row = FlowLayout(spacing=10, cell=244)
        for tile in (self.catalog_btn, self.verify_btn, self.convert_btn):
            tools_row.addWidget(tile)
        build_layout.addLayout(tools_row)
        build_layout.addWidget(b_box)
        build_layout.addStretch(1)

        # --- Flash ROM page: choose a ROM, check it against the phone, flash -----------
        rom_tab = QWidget()
        rom_layout = QVBoxLayout(rom_tab)
        rom_box = QGroupBox(tr("1. Choose it   2. Check ROM   3. Flash"))
        rom_form = QVBoxLayout(rom_box)
        rom_row = QHBoxLayout()
        self.rom_edit = QLineEdit()
        self.rom_edit.setPlaceholderText("Full OTA zip, payload.bin, image folder, flasher-kit zip or a full ROM")
        pick_file = QPushButton(tr("File..."))
        pick_file.clicked.connect(self._choose_rom_file)
        pick_folder = QPushButton(tr("Folder..."))
        pick_folder.clicked.connect(self._choose_rom_folder)
        rom_row.addWidget(QLabel(tr("ROM:")))
        rom_row.addWidget(self.rom_edit, 1)
        rom_row.addWidget(pick_file)
        rom_row.addWidget(pick_folder)
        rom_form.addLayout(rom_row)
        # the same ROM on both tabs
        self.rom_edit.textChanged.connect(
            lambda t: self.build_rom_edit.setText(t) if self.build_rom_edit.text() != t else None)
        self.build_rom_edit.textChanged.connect(
            lambda t: self.rom_edit.setText(t) if self.rom_edit.text() != t else None)
        # what the chosen ROM is, as soon as it's chosen (before Check ROM)
        self.rom_info = QLabel("")
        self.rom_info.setObjectName("romInfo")
        self.rom_info.setWordWrap(True)
        self.rom_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.rom_info.hide()
        rom_form.addWidget(self.rom_info)
        self.rom_info_gen = 0
        self.rom_info_timer = QTimer(self)
        self.rom_info_timer.setSingleShot(True)
        self.rom_info_timer.setInterval(350)
        self.rom_info_timer.timeout.connect(self._detect_rom_info)
        self.rom_edit.textChanged.connect(lambda _t: self.rom_info_timer.start())

        # the phone: whatever mode it's in (Android, recovery, fastboot, fastbootd)
        self.flash_phone = QLabel(tr("Phone: not connected. Connect it in Android, fastboot, fastbootd or recovery."))
        self.flash_phone.setWordWrap(True)
        theme.tone(self.flash_phone, "muted")
        rom_form.addWidget(self.flash_phone)

        # comparing with a backup instead of the phone: tucked away
        cmp_row = QHBoxLayout()
        self.cmp_group = QButtonGroup(self)
        self.cmp_live = QRadioButton(tr("Connected phone"))
        self.cmp_live.setChecked(True)
        self.cmp_backup = QRadioButton(tr("Backup folder:"))
        self.cmp_group.addButton(self.cmp_live)
        self.cmp_group.addButton(self.cmp_backup)
        self.cmp_backup_edit = QLineEdit()
        self.cmp_backup_edit.setPlaceholderText("An OPxFlasher backup (Full mode gives the most checks)")
        pick_backup = QPushButton(tr("Browse..."))
        pick_backup.clicked.connect(self._choose_compare_backup)
        cmp_widgets = (self.cmp_live, self.cmp_backup, self.cmp_backup_edit, pick_backup)
        self.cmp_more = QCheckBox(tr("Compare with a backup instead of the phone"))
        cmp_row.addWidget(self.cmp_more)
        for w in cmp_widgets:
            cmp_row.addWidget(w, 1 if w is self.cmp_backup_edit else 0)
            w.setVisible(False)
        self.cmp_more.toggled.connect(lambda on: [w.setVisible(on) for w in cmp_widgets]
                                      or (None if on else self.cmp_live.setChecked(True)))
        rom_form.addLayout(cmp_row)

        self.check_btn = QPushButton(tr("Check ROM"))
        self.check_btn.setObjectName("primary")
        self.check_btn.clicked.connect(self.check_rom)
        self.save_report_btn = QPushButton(tr("Save report..."))
        self.save_report_btn.clicked.connect(self._save_report)
        self.save_report_btn.setEnabled(False)
        self.flash_btn = QPushButton(tr("Flash..."))
        self.flash_btn.setObjectName("danger")
        self.flash_btn.setEnabled(False)
        self.flash_btn.setToolTip(tr("Writes to the phone. Needs a ROM check on this phone first."))
        self.flash_btn.clicked.connect(self.start_flash)
        self.stop_flash_btn = QPushButton(tr("Stop after this step"))
        self.stop_flash_btn.setEnabled(False)
        self.stop_flash_btn.clicked.connect(self._stop_flash)
        self.resume_flash_btn = QPushButton(tr("Resume a stopped flash..."))
        self.resume_flash_btn.setToolTip(tr("Continue a flash that stopped, from its journal: finished steps "
                                            "are skipped"))
        self.resume_flash_btn.clicked.connect(lambda: self.resume_flash())
        rom_layout.addWidget(rom_box)

        self.verdict = QLabel(tr("Choose a ROM and press Check ROM."))
        self.verdict.setObjectName("verdict")
        theme.fill(self.verdict, "")
        self.verdict.setWordWrap(True)
        self.rom_summary = QLabel("")
        theme.tone(self.rom_summary, "muted")
        self.rom_summary.setWordWrap(True)
        self.reasons = QLabel("")
        self.reasons.setWordWrap(True)
        theme.tone(self.reasons, "bad")
        self.reasons.hide()
        rom_layout.addWidget(self.verdict)
        rom_layout.addWidget(self.reasons)
        self.rom_summary.hide()  # the details live in the ROM box now
        rom_layout.addWidget(self.rom_summary)
        rom_split = QSplitter(Qt.Vertical)
        self.checks_table = make_table(["Result", "Check", "Details"], stretch=2)
        self.plan_table = make_table(["Partition", "Size", "Action", "Target", "Note"], stretch=4)
        rom_split.addWidget(self.checks_table)
        rom_split.addWidget(self.plan_table)
        self.flash_label = QLabel("")
        self.flash_label.hide()
        self.flash_bar = QProgressBar()
        self.flash_bar.setFormat("Flashing  %p%")
        self.flash_bar.hide()
        rom_tab.footer = action_bar(self.check_btn, self.flash_btn, self.stop_flash_btn, self.resume_flash_btn,
                                     self.save_report_btn, above=(self.flash_label, self.flash_bar))
        rom_split.setMinimumHeight(360)
        rom_split.setChildrenCollapsible(False)
        rom_split.hide()  # shown once a ROM is checked
        self.rom_split = rom_split
        rom_layout.addWidget(rom_split, 100)
        rom_layout.addStretch(1)
        self.check_rom_obj = None
        self.check_device = None
        self.flash_cancel = threading.Event()
        self.report: pn.Report | None = None
        self.flashed_path = ""  # the ROM that was just written: no need to point at Flash again

        # --- assemble -----------------------------------------------------
        # pages in the order of the job: the phone, back up, get a ROM and flash it, root, single images,
        # then the things you come back to (signal, apps, diagnostics)
        self.tabs = Pages()
        self.phone_tab, self.rom_tab = phone_tab, rom_tab
        self.root_tab = RootTab(self)
        self.image_tab = ImageTab(self)
        self.apps_tab = AppsTab(self)
        self.diag_tab = DiagTab(self)
        self.report_page = ReportPage(self)
        self.guide_page = GuidePage(self)
        self.console_page = ConsolePage(self)
        entries = []
        for icon, widget, name, tip in (
            ("phone", phone_tab, tr("Phone"), tr("The connected phone: what it is, what it runs, and restarting it")),
            ("update", self.guide_page, tr("Update"), tr("From Check for update to root back, step by step")),
            ("backup", backup_tab, tr("Backup"), tr("Start here: back up the phone before changing anything")),
            ("roms", build_tab, tr("ROMs"), tr("Get, verify and convert ROMs: nothing is written to the phone")),
            ("flash", rom_tab, tr("Flash ROM"), tr("Choose a ROM, check it against your phone, flash it")),
            ("root", self.root_tab, tr("Root"), tr("Root with Magisk, KernelSU or APatch, or undo it")),
            ("image", self.image_tab, tr("Flash image"), tr("One image: a custom recovery, a patched boot, a vbmeta ...")),
            ("signal", self._build_signal_tab(), tr("Signal / region"),
             tr("Get mobile network back: restore your region files")),
            ("apps", self.apps_tab, tr("Apps"), tr("Remove system apps you don't use (debloat), and put them back")),
            ("report", self.report_page, tr("Phone report"), tr("Battery health, charge cycles, temperatures, crashes ...")),
            ("diag", self.diag_tab, tr("Diagnostics"), tr("Phone logs, boot problems, partitions")),
            ("command", self.console_page, tr("Command Prompt"), tr("Type adb and fastboot commands yourself")),
        ):
            self.tabs.add_page(widget, name, tip, header=widget is not phone_tab)  # that one starts with the phone
            entries.append((icon, self.tabs.count() - 1))
        # opened from the ROMs page, so it has no row of its own in the sidebar
        self.build_tab = build_tab
        self.catalog_page = CatalogPage(self)
        self.catalog_page.back_btn.clicked.connect(lambda: self.tabs.setCurrentWidget(self.build_tab))
        self.tabs.add_page(self.catalog_page, tr("Official ROMs"),
                           tr("Downloads run in the background: go on using OPxFlasher meanwhile"))
        self.verify_page = VerifyPage(self)
        self.verify_page.build.connect(self.open_convert)
        self.tabs.add_page(self.verify_page, tr("Verify ROM"), tr("Is it complete and undamaged, and what can install it?"))
        self.build_page = BuildPage(self)
        self.build_page.use.connect(self.use_download)
        self.tabs.add_page(self.build_page, tr("Build a full ROM"),
                           tr("An image folder to flash from here, or a recovery zip that keeps what's yours"))
        for page in (self.verify_page, self.build_page):
            page.back_btn.clicked.connect(lambda: self.tabs.setCurrentWidget(self.build_tab))
        roms_row = next(i for i in range(self.tabs.count()) if self.tabs.widget(i) is self.tabs._holder[build_tab])
        under = dict.fromkeys(range(self.tabs.count() - 3, self.tabs.count()), roms_row)
        self.lock_page = LockPage(self)
        self.pointer = Pointer(self.tabs, radius=9)
        self.tabs.currentChanged.connect(self._point)
        self.rom_edit.textChanged.connect(self._point)
        self.lock_page.back_btn.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        self.tabs.add_page(self.lock_page, tr("Lock check"), tr("Is anything custom left on this phone?"))
        under[self.tabs.count() - 1] = 0

        self.version_label = QLabel()
        self.version_label.setObjectName("fine")
        self.version_label.setWordWrap(True)
        self.version_label.setOpenExternalLinks(True)
        self.version_label.setToolTip(tr("Help > About OPxFlasher for details"))
        self.sidebar = Sidebar(self.tabs, entries[1:], self.version_label, under)
        self.status_dot, self.status_text = self.sidebar.device.dot, self.sidebar.device.status

        self.export_log_btn = QPushButton(tr("Export log..."))
        self.export_log_btn.setToolTip(tr("Save the log and phone details as a zip for a bug report (serials hidden)"))
        self.export_log_btn.clicked.connect(self.export_log)
        self._command_opened = float("-inf")
        self.command_windows = []  # the processes of those still open, on Windows
        self.log_drawer = LogDrawer(self.export_log_btn)
        self.log = self.log_drawer.text

        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        main = QVBoxLayout()
        main.setSpacing(0)
        banner_row = QVBoxLayout()
        banner_row.setContentsMargins(26, 0, 26, 0)
        banner_row.addWidget(self.banner)
        self.banner_gap = banner_row
        main.addLayout(banner_row)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.addWidget(self.tabs)
        split.addWidget(self.log_drawer)
        split.setStretchFactor(0, 1)  # a bigger window is for the page; the terminal keeps its size
        split.setStretchFactor(1, 0)
        self.log_drawer.start(self.tabs)
        main.addWidget(split, 1)
        layout.addLayout(main, 1)
        theme.notifier.changed.connect(self._appearance_changed)
        self._appearance_changed()

        self.setCentralWidget(root)
        self._build_menus()
        root.setFocusPolicy(Qt.ClickFocus)
        root.setFocus()  # no focus ring on the phone card until someone uses the keyboard
        self._update_status(checking=True)

    def _build_menus(self) -> None:
        from opx import about, i18n

        bar = self.menuBar()
        self.downloads_btn = DownloadsButton(self.downloads)
        if bar.isNativeMenuBar():  # macOS shows the menus at the top of the screen, not in the window
            self.banner_gap.insertWidget(0, self.downloads_btn, 0, Qt.AlignRight)
        else:
            bar.setCornerWidget(self.downloads_btn, Qt.TopRightCorner)
            # the menu bar only looks at its corner's size when it's resized itself
            self.downloads_btn.resized.connect(
                lambda: QApplication.sendEvent(bar, QResizeEvent(bar.size(), bar.size())))
        self.downloads_panel = DownloadsPanel(self, self.downloads, self.downloads_btn)
        self.downloads_panel.use.connect(self.use_download)
        self.downloads_panel.browse.connect(self.open_catalog)

        def act(menu, text, slot, shortcut=None, tip=None):
            a = QAction(text, self)
            a.triggered.connect(lambda _c=False: slot())
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            if tip:
                a.setStatusTip(tip)
                a.setToolTip(tip)
            menu.addAction(a)
            return a

        def web(url):
            return lambda: QDesktopServices.openUrl(QUrl(url))

        file_menu = bar.addMenu(tr("&File"))
        act(file_menu, tr("Open backups folder"), self._open_backups_root)
        act(file_menu, tr("Verify a backup..."), self.verify_existing)
        file_menu.addSeparator()
        act(file_menu, tr("Export log..."), self.export_log, tip=tr("Save the log for a bug report (serials hidden)"))
        file_menu.addSeparator()
        act(file_menu, tr("Quit"), self.close, QKeySequence.Quit)

        phone = bar.addMenu(tr("&Phone"))
        self.refresh_act = act(phone, tr("Refresh"), self.refresh_devices, "F5")
        reboot_menu = phone.addMenu(tr("Reboot to"))
        self.reboot_acts = {}
        for target, text in (("system", tr("Android")), ("bootloader", tr("Bootloader")),
                             ("fastbootd", tr("Fastbootd")), ("recovery", tr("Recovery"))):
            self.reboot_acts[target] = act(reboot_menu, text, lambda t=target: self.reboot_to(t))
        self.phone_update_act = act(phone, tr("Check for update..."), self.check_for_update)
        hw_menu = phone.addMenu(tr("Phone hardware"))
        self.hw_acts = {}
        for code in hwm.CHOICES:
            a = hw_menu.addAction(tr(hwm.label(code)))
            a.setCheckable(True)
            a.triggered.connect(lambda _c=False, c=code: self._hardware_chosen(code=c))
            self.hw_acts[code] = a
        phone.addSeparator()
        act(phone, tr("Phone report"), lambda: self.tabs.setCurrentWidget(self.report_page),
            tip=tr("Battery health, charge cycles, temperatures, storage, crashes and more: read-only"))
        phone.addSeparator()
        act(phone, tr("Unlock bootloader..."), self.unlock_bootloader,
            tip=tr("Unlock with the phone maker's own command; erases the phone"))
        act(phone, tr("Lock check..."), self.open_lock_check,
            tip=tr("Read-only: is anything custom left, before you lock the bootloader yourself?"))
        phone.addSeparator()
        act(phone, tr("Phone not showing up?"), self.usb_check)
        act(phone, tr("Phone won't start?"), self.open_rescue)

        roms = bar.addMenu(tr("&ROMs"))
        act(roms, tr("Official ROMs..."), self.open_catalog)
        act(roms, tr("Verify ROM..."), self.open_verify)
        act(roms, tr("Build a full ROM..."), self.open_convert)
        act(roms, tr("Activity"), self.downloads_panel.open, "Ctrl+J")
        roms.addSeparator()
        catalog = self.catalog_menu = roms.addMenu(tr("ROM catalog"))
        act(catalog, tr("Save ROM catalog snapshot..."), self.save_catalog_snapshot,
            tip=tr("Keep a copy of the whole official-ROM list, for when the catalog is down"))
        act(catalog, tr("Use a ROM catalog snapshot..."), self.use_catalog_snapshot)
        act(catalog, tr("ROM catalog mirrors..."), self.catalog_mirrors,
            tip=tr("Servers used when the OTA catalog is down; add your own"))

        tools = bar.addMenu(tr("&Tools"))
        act(tools, tr("Command Prompt"), lambda: self.tabs.setCurrentWidget(self.console_page), "Ctrl+T",
            tip=tr("Type adb and fastboot commands yourself"))
        act(tools, tr("Open Command Prompt window") if os.name == "nt" else tr("Open terminal window"),
            self.open_command_window, tip=tr("The system's own command window, where adb and fastboot work too"))
        tools.addSeparator()
        act(tools, tr("Download adb and fastboot"), self.download_tools)
        act(tools, tr("Replace platform-tools..."), self.replace_platform_tools)
        act(tools, tr("Read a logs zip..."), lambda: self.diag_tab.read_logs())
        tools.addSeparator()
        look = tools.addMenu(tr("Appearance"))
        self.look_group = QActionGroup(self)
        self.look_acts: dict[str, QAction] = {}
        for code, name in (("dark", tr("Dark")), ("light", tr("Light")), ("system", tr("Same as the system"))):
            a = QAction(name, self, checkable=True)
            a.setChecked(code == theme.appearance())
            a.triggered.connect(lambda _c=False, c=code: self.set_appearance(c))
            self.look_group.addAction(a)
            look.addAction(a)
            self.look_acts[code] = a
        size = tools.addMenu(tr("Interface size"))
        self.size_group = QActionGroup(self)
        self.size_acts: dict[int | None, QAction] = {}
        for percent in (None, *screen.SIZES):
            a = QAction(f"{percent}%" if percent else tr("Automatic (fits the screen)"), self, checkable=True)
            a.setChecked(percent == screen.chosen())
            a.triggered.connect(lambda _c=False, p=percent: self.set_interface_size(p))
            self.size_group.addAction(a)
            size.addAction(a)
            self.size_acts[percent] = a
        self.notify_act = QAction(tr("Notify me when a job is done"), self, checkable=True)
        self.notify_act.setChecked(self.notifier.enabled)
        self.notify_act.toggled.connect(lambda on: settings.put("notify", on))
        tools.addAction(self.notify_act)
        lang = tools.addMenu(tr("Language"))
        self.lang_group = QActionGroup(self)
        self.lang_actions: dict[str, QAction] = {}
        for code, name in i18n.available().items():
            a = QAction(name, self, checkable=True)
            a.setChecked(code == i18n.language())
            a.triggered.connect(lambda _c=False, c=code, n=name: self.change_language(c, n))
            self.lang_group.addAction(a)
            lang.addAction(a)
            self.lang_actions[code] = a

        help_menu = bar.addMenu(tr("&Help"))
        act(help_menu, tr("User guide"), web(about.GUIDE_URL), QKeySequence.HelpContents)
        act(help_menu, tr("Command-line reference"), web(about.CLI_URL))
        act(help_menu, tr("Report a problem"), web(about.ISSUES_URL))
        help_menu.addSeparator()
        self.update_act = act(help_menu, tr("Check for updates"), self.check_updates)
        act(help_menu, tr("Releases page"), web(about.RELEASES_URL))
        help_menu.addSeparator()
        act(help_menu, tr("About OPxFlasher"), self.show_about)

    def set_interface_size(self, percent: int | None) -> None:
        settings.put("interface_size", percent)
        QMessageBox.information(self, tr("Interface size"), tr("Restart OPxFlasher to use the new size."))

    def show_about(self) -> None:
        from opx.gui.about_dialog import AboutDialog

        self.about_dialog = AboutDialog(self)
        self.about_dialog.open()

    def _open_backups_root(self) -> None:
        folder = Path(self.out_edit.text()).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # --- helpers ----------------------------------------------------------

    def say(self, text: str, terminal: bool = True) -> None:
        """A line for the log and the terminal (`terminal` False: it's there already)."""
        self.log_drawer.say(text, terminal)

    def open_command_window(self) -> None:
        """A real Command Prompt (or the system's terminal) with OPxFlasher's adb and fastboot on its PATH."""
        if time.monotonic() - self._command_opened < 1:
            return  # a double click: one window is enough
        if self.writing:
            QMessageBox.warning(self, tr("Not now"), tr(
                "The phone is being written. A command typed now could break that. Wait until it's finished."))
            return
        if not self.tools_ok and not cmdwindow.tool_folders():
            QMessageBox.information(self, cmdwindow.name(), tr(
                "adb and fastboot aren't on this PC yet: Tools > Download adb and fastboot."))
            return
        try:
            opened = cmdwindow.open_window()
        except (OSError, cmdwindow.NoTerminal) as e:
            QMessageBox.warning(self, cmdwindow.name(), tr("The command window didn't open:") + f"\n{e}")
            return
        self._command_opened = time.monotonic()
        self.command_windows = [w for w in (*self.command_windows, opened) if w is not None and w.poll() is None]
        self.say(f"{cmdwindow.name()} opened. What you type there isn't checked or logged by OPxFlasher.")

    def _appearance_changed(self) -> None:
        """Texts with a colour of their own inside (links) and the light: redone for dark / light."""
        from opx import about

        muted = theme.colour("muted")
        self.version_label.setText(
            f'<span style="color:{muted}">OPxFlasher {escape(__version__)}<br>{escape(tr("by"))} '
            f'<a href="{about.DEVELOPER_URL}" style="color:{muted}">{about.shown(about.DEVELOPER)}</a></span>')
        if self.status_dot.property("state"):
            self._paint_dot()

    def set_appearance(self, choice: str) -> None:
        settings.put("appearance", choice)
        theme.apply(QApplication.instance(), choice)

    def open_rescue(self) -> None:
        from opx.gui.rescue_dialog import RescueDialog

        self.rescue_dialog = RescueDialog(self)
        self.rescue_dialog.show()
        self.rescue_dialog.check()

    def usb_check(self) -> None:
        from opx import usbcheck

        self.usb_btn.setEnabled(False)
        self.run_job(Job(usbcheck.check), self._usb_checked, self._usb_failed)

    def _usb_checked(self, findings) -> None:
        self.usb_btn.setEnabled(True)
        for f in findings:
            self.say(f"USB check: {f.message}")
        text = "\n\n".join(f.message for f in findings)
        actions = [a for f in findings for a in f.actions]
        if not actions:
            if any(f.level == "problem" for f in findings):
                QMessageBox.warning(self, "USB check", text)
            else:
                QMessageBox.information(self, "USB check", text)
            return
        labels = {"driver-page": tr("Get the driver"), "copy-steps": tr("Copy steps")}
        self.usb_steps = "\n\n".join(f.message for f in findings if f.actions)
        box = QMessageBox(QMessageBox.Warning, tr("USB check"), text, parent=self)
        buttons = {box.addButton(labels[a], QMessageBox.ActionRole): a for a in dict.fromkeys(actions)}
        box.addButton(QMessageBox.Close)
        self.usb_box = box
        while True:  # stays open so several fixes can be tried; Close ends it
            box.exec()
            action = buttons.get(box.clickedButton())
            if not action:
                break
            self.usb_action(action)

    def usb_action(self, action: str) -> None:
        from opx import usbcheck

        if action == "driver-page":  # a web page only: OPxFlasher never opens Windows settings
            QDesktopServices.openUrl(QUrl(usbcheck.GOOGLE_DRIVER))
            self.say(f"Opened {usbcheck.GOOGLE_DRIVER}")
        elif action == "copy-steps":
            QApplication.clipboard().setText(getattr(self, "usb_steps", ""))
            self.say("Driver steps copied to the clipboard.")

    def _usb_failed(self, exc: BaseException) -> None:
        self.usb_btn.setEnabled(True)
        self.say(f"USB check failed: {exc}")

    def export_log(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        default = Path(self.out_edit.text()).expanduser() / f"opxflasher-log-{stamp}.zip"
        path, _ = QFileDialog.getSaveFileName(self, "Save log", str(default), "Zip (*.zip)")
        if not path:
            return
        # the phone may be in fastboot / recovery / unplugged by now: keep the last one that was connected
        facts = bk.device_facts(self.session.props) if self.session else dict(self.last_facts)
        serials = [d.serial for d in self.devices] + [facts.get("serial", "")]
        root = Path(self.out_edit.text()).expanduser()
        journals = sorted(root.glob("*/journal.json"), key=lambda p: p.stat().st_mtime)[-3:] if root.is_dir() else []
        report = self.report_page.report
        serial = facts.get("serial", "")
        back = None
        if self.session and not self.busy and ap.removed_by_us(serial):
            try:
                back = ap.came_back(self.session.adb, serial)
            except (ap.AppError, OSError):
                pass  # unplugged meanwhile
        out = support.export_log(Path(path), self.log.toPlainText(), facts, serials, journals, terminal=feed().text(),
                                 report="\n".join(report.lines()) if report else "",
                                 networks=support.operators(self.session.props) if self.session else [],
                                 history=apphistory.report(serial, back), own_apps=apphistory.own_apps(serial))
        self.say(f"Log saved to {out} (serial numbers, addresses and Wi-Fi names hidden). Attach it to a GitHub issue.")

    def check_updates(self) -> None:
        self.update_act.setEnabled(False)
        self.say("Checking GitHub for a newer release...")
        self.run_job(Job(support.check_for_update), self._update_checked, self._update_failed)

    def _update_checked(self, update) -> None:
        self.update_act.setEnabled(True)
        if update is None:
            self.say(f"You have the newest version ({__version__}).")
            return
        kind = "release candidate" if update.prerelease else "release"
        self.say(f"New {kind} available: {update.tag} - {update.url}")
        answer = QMessageBox.question(self, "Update available",
                                      f"OPxFlasher {update.tag} ({kind}) is available; you have {__version__}.\n\n"
                                      "Open the download page?")
        if answer == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl(update.url))

    def _update_failed(self, exc: BaseException) -> None:
        self.update_act.setEnabled(True)
        self.say(str(exc))

    def mode(self) -> str:
        return self.mode_group.checkedButton().property("mode")

    def run_job(self, job: Job, done, failed=None, event=None) -> None:
        # Slots are bound methods of this window, so Qt queues them onto the UI thread.
        self.jobs = self.jobs[-20:] + [job]  # keep references alive while running
        job.signals.done.connect(done)
        job.signals.failed.connect(failed or self._job_failed)
        if event:
            job.signals.event.connect(event)
        self.pool.start(job)

    def _job_failed(self, exc: BaseException) -> None:
        self._flash_after_check = False
        self._set_busy(False)
        self.say(f"Error: {exc}")
        QMessageBox.warning(self, "OPxFlasher", str(exc))

    def _set_busy(self, busy: bool, cancellable: bool = False) -> None:
        self.busy = busy
        self.cancellable = busy and cancellable
        self._update_buttons()
        if not busy and hasattr(self, "downloads"):
            self.downloads.go_on()  # a build may have waited for the phone

    def _update_buttons(self) -> None:
        if hasattr(self, "hw_combo"):
            self.hw_combo.setEnabled(self.selected_device() is not None and not self.busy)
        ready = self.session is not None and self.session.access.usable
        self.refresh_btn.setEnabled(not self.busy)
        in_android = self.session is not None
        if hasattr(self, "update_btn"):
            self.update_btn.setEnabled(in_android and not self.busy)
        if hasattr(self, "phone_update_act"):
            self.phone_update_act.setEnabled(in_android and not self.busy)
        if hasattr(self, "refresh_act"):
            self.refresh_act.setEnabled(not self.busy)
        self.device_combo.setEnabled(not self.busy)
        self.preview_btn.setEnabled(ready and not self.busy)
        self.start_btn.setEnabled(ready and not self.busy)
        self.cancel_btn.setEnabled(self.cancellable)
        self.open_btn.setEnabled(self.last_folder is not None)
        self.check_btn.setEnabled(not self.busy)
        self.use_backup_btn.setEnabled(not self.busy)
        if hasattr(self, "flash_btn"):
            self.flash_btn.setEnabled(not self.busy and self._can_offer_flash())
            self.resume_flash_btn.setEnabled(not self.busy)
        if hasattr(self, "root_tab"):
            self.root_tab.refresh_buttons()
        if hasattr(self, "image_tab"):
            self.image_tab.refresh_buttons()
        if hasattr(self, "apps_tab"):
            self.apps_tab.refresh_buttons()
        if hasattr(self, "diag_tab"):
            self.diag_tab.refresh_buttons()
        if hasattr(self, "lock_page"):
            self.lock_page.refresh()
        if hasattr(self, "report_page"):
            self.report_page.refresh()
        if hasattr(self, "guide_page"):
            self.guide_page.refresh()
        self._point()
        if hasattr(self, "reboot_btns"):
            for c in rb.choices(self.selected_device(), self._blocked_for_reboot()):
                btn = self.reboot_btns[c.target]
                btn.setEnabled(not self.busy and c.allowed)
                btn.setToolTip(c.reason or f"Reboot the phone to {c.label.lower()}")
                if hasattr(self, "reboot_acts"):  # the same rules for Phone > Reboot to
                    self.reboot_acts[c.target].setEnabled(btn.isEnabled())
                    self.reboot_acts[c.target].setToolTip(btn.toolTip())
        if hasattr(self, "restore_btn"):
            ready = bool(self.sig_plan and self.sig_plan.ok) and self.sig_confirm.text().strip() == "RESTORE"
            self.restore_btn.setEnabled(not self.busy and ready)
        for b in self.mode_group.buttons():
            b.setEnabled(not self.busy)

    def _point(self, *_a) -> None:
        """The ring around what's needed next on the page in view, so nobody gets stuck."""
        if not hasattr(self, "pointer"):
            return  # the window is still being made
        page = self.tabs.page()
        step = self._next_on_rom_page if page is self.rom_tab else getattr(page, "next_step", None)
        self.pointer.point(step() if step is not None and not self.busy else None)

    def _next_on_rom_page(self) -> QWidget | None:
        """Flash ROM: choose a ROM, check it, flash it. Nothing when it's flashed, or when something has to be fixed."""
        rom = self.rom_edit.text().strip()
        if not rom:
            return self.rom_edit
        checked = str(self.check_rom_obj.path) if self.report is not None and self.check_rom_obj is not None else ""
        if not checked or Path(checked) != Path(rom):
            return self.check_btn if self.selected_device() is not None else None
        return self.flash_btn if self.flash_btn.isEnabled() and self.flashed_path != checked else None

    def current_hardware(self) -> str:
        """The hardware code the owner chose for the selected phone ("" = not set)."""
        d = self.selected_device()
        return hwm.get(d.serial) if d is not None else ""

    def _sync_hardware(self) -> None:
        d = self.selected_device()
        code = hwm.get(d.serial) if d is not None else ""
        self.hw_combo.setCurrentIndex(max(0, self.hw_combo.findData(code)))
        self.hw_combo.setEnabled(d is not None and not self.busy)
        for c, a in getattr(self, "hw_acts", {}).items():
            a.setChecked(c == code)
            a.setEnabled(d is not None)

    def _hardware_chosen(self, _index: int = -1, code: str | None = None) -> None:
        d = self.selected_device()
        if d is None:
            return
        code = self.hw_combo.currentData() if code is None else code
        hwm.put(d.serial, code or "")
        self.say(f"Hardware of {d.serial}: {hwm.label(code or '')}")
        self._sync_hardware()

    def selected_device(self) -> dev.Device | None:
        i = self.device_combo.currentIndex()
        return self.devices[i] if 0 <= i < len(self.devices) else None

    def _blocked_for_reboot(self) -> set[str] | None:
        """Blocked actions for the phone's build; None when the build can't be read."""
        if self.session is not None:
            return self.session.profile.blocked_actions(self.session.props)
        d = self.selected_device()
        return None if d is None or d.transport == "fastboot" else set()

    def reboot_to(self, target: str) -> None:
        d = self.selected_device()
        blocked = self._blocked_for_reboot()
        choice = next(c for c in rb.choices(d, blocked) if c.target == target)
        if not choice.allowed:
            return
        if choice.confirm:
            answer = QMessageBox.warning(
                self, "Reboot", choice.reason + "\n\nReboot to fastbootd?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._set_busy(True)
        self.run_job(Job(rb.reboot, d, target, blocked), self._rebooted)

    def _rebooted(self, message: str) -> None:
        self._set_busy(False)
        self.say(message)
        self.session = None
        QTimer.singleShot(5000, self.refresh_devices)

    def _show_banner(self, text: str, level: str) -> None:
        theme.fill(self.banner, {"danger": "bad", "warning": "warn"}.get(level, "info"))
        self.banner_gap.setContentsMargins(26, 10 if text else 0, 26, 0)
        self.banner.setText(text)
        self.banner.setVisible(bool(text))
        self.tabs.needs_changed.emit()  # the page has less room, or more

    def _invalidate_plan(self) -> None:
        self.plan = None
        self.table.setRowCount(0)

    # --- devices ----------------------------------------------------------

    def refresh_devices(self) -> None:
        self._update_status(checking=True)
        self._set_busy(True)
        self.say("Looking for phones...")
        self.run_job(Job(dev.scan), self._devices_found)

    def _devices_found(self, scan: dev.Scan) -> None:
        self._set_busy(False)
        for err in scan.errors:
            self.say(err)
        tools_missing = any("not found" in e for e in scan.errors)
        self.tools_ok = not tools_missing
        self.tools_btn.setVisible(tools_missing)
        if tools_missing and not scan.devices:
            self.devices = []
            self._update_status()
            self._show_tools_banner()
            self._update_buttons()
            return
        if not self.poll_timer.isActive():
            self.poll_timer.start()
        self.devices = scan.devices
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for d in self.devices:
            self.device_combo.addItem(d.label)
            self.device_combo.setItemData(self.device_combo.count() - 1, d.label, Qt.ToolTipRole)
        self.device_combo.blockSignals(False)
        self._update_status()
        if not self.devices:
            self.session = None
            self._clear_info()
            self._show_banner(
                "No phone found. Enable USB debugging and accept the prompt, or boot a custom recovery.",
                "info",
            )
            self._update_buttons()
            return
        self._device_selected(0)

    # --- connection light ----------------------------------------------------

    POLL_MS = 3000
    STATUS_COLOURS = {"connected": "good", "waiting": "warn", "disconnected": "bad", "checking": "faint"}

    def connection_state(self) -> tuple[str, str]:
        """("connected" | "waiting" | "disconnected", text) for the light."""
        if not self.tools_ok:
            return "disconnected", tr("Disconnected: adb and fastboot are missing")
        if not self.devices:
            return "disconnected", tr("Disconnected: no phone found")
        d = self.selected_device() or self.devices[0]
        if d.transport == "fastboot" or d.state in ("device", "recovery", "sideload"):
            more = f" (+{len(self.devices) - 1})" if len(self.devices) > 1 else ""
            return "connected", f"{tr('Connected')}: {d.mode_text}{more}"
        if d.state == "unauthorized":
            return "waiting", tr("Waiting: allow USB debugging on the phone")
        return "waiting", tr("Waiting: the phone is offline, reconnect the cable")

    def _update_status(self, checking: bool = False) -> None:
        state, text = ("checking", tr("Looking for phones...")) if checking else self.connection_state()
        self.status_text.setText(text)
        self.status_text.setToolTip(text)
        self.status_dot.setProperty("state", state)
        self._paint_dot()
        self._name_device()
        if checking and not self.devices:
            self.phone_view.set_state("checking")
        elif not checking:
            d = (self.selected_device() or (self.devices[0] if self.devices else None)) if self.tools_ok else None
            self.phone_view.set_state(state_for(d))
        if hasattr(self, "flash_phone"):
            self.flash_phone.setText(self._flash_phone_text(state))

    def _paint_dot(self) -> None:
        self.status_dot.setStyleSheet(f"color: {theme.colour(self.STATUS_COLOURS[self.status_dot.property('state')])}")

    def _name_device(self) -> None:
        """The phone's name, in the sidebar and at the top of the Phone page."""
        d = self.selected_device() if self.tools_ok else None
        name, line = tr("No phone"), tr("Connect a phone with USB debugging on, or in fastboot or recovery.")
        if d is not None:
            facts = bk.device_facts(self.session.props) if self.session is not None else {}
            known = self.session.profile if self.session is not None else None
            model = facts.get("model") or self.android_props.get(d.serial, {}).get("ro.product.model", "")
            name = known.name if known is not None and known.id != "oplus-generic" else model or tr("Phone")
            line = " ".join(x for x in (facts.get("build") or model, f"({d.serial})") if x)
        self.sidebar.device.name.setText(name)
        self.device_name.setText(name)
        self.device_line.setText(line)
        self.device_combo.setVisible(len(self.devices) > 1)

    def _flash_phone_text(self, state: str) -> str:
        """The Flash ROM page's one line about the phone, in whatever mode it is."""
        d = self.selected_device() if self.tools_ok else None
        if state != "connected" or d is None:
            return tr("Phone: not connected. Connect it in Android, recovery, fastboot or fastbootd.")
        if d.transport == "fastboot":
            known = self.android_props.get(d.serial)
            how = (tr("compared with what it reported in Android") if known
                   else tr("known from the bootloader: you confirm the installed build when flashing"))
            return tr("Phone:") + f" {d.mode_text} ({how})."
        return tr("Phone:") + f" {d.mode_text}."

    def poll_devices(self) -> None:
        """Every few seconds, quietly: has a phone been plugged in or unplugged?"""
        if self.isMinimized() or self.busy or self.polling or not self.tools_ok or QApplication.activeModalWidget() is not None:
            return
        self.polling = True
        self.run_job(Job(dev.quick_scan), self._polled, self._poll_failed)

    def _polled(self, seen) -> None:
        self.polling = False
        if seen is None:  # adb / fastboot went missing
            self.tools_ok = False
            self._update_status()
            return
        if seen != dev.presence(self.devices) and not self.busy and QApplication.activeModalWidget() is None:
            gone = {s for s, *_ in dev.presence(self.devices)} - {s for s, *_ in seen}
            if gone:
                self.say("Phone disconnected.")
            self.refresh_devices()

    def _poll_failed(self, exc: BaseException) -> None:
        self.polling = False  # a failed quick check is not worth a message; the next one retries

    # --- adb / fastboot ------------------------------------------------------

    TOOLS_LINK = "download-tools"

    def start_up(self) -> None:
        """Put the built-in adb and fastboot in place (first start, or a newer release), then look for phones."""
        from opx.tools import bundled_tools_dir, install_bundled_tools

        self.downloads.restore()
        self._check_ai_programs()

        if not bundled_tools_dir().is_dir():  # not a portable build
            self.check_tools()
            return
        self._set_busy(True)
        self.run_job(Job(install_bundled_tools), self._bundled_ready, self._bundled_failed)

    def _check_ai_programs(self) -> None:
        """The portable .exe has its version in its name: after an update an AI program still starts the old file."""
        from opx import ai_clients

        for c in ai_clients.outdated():
            self.say(f"{c.title} is connected to another OPxFlasher than this one. To use this one: Apps > Let an AI do "
                     "it > Update.")

    def _bundled_ready(self, version: str) -> None:
        self._set_busy(False)
        if version:
            self.say(f"Installed the built-in adb and fastboot (platform-tools {version}).")
        self.check_tools()

    def _bundled_failed(self, exc: BaseException) -> None:
        self._set_busy(False)
        self.say(f"Couldn't install the built-in adb and fastboot: {exc}")
        self.check_tools()  # an earlier copy may still be there; otherwise it offers the download

    def check_tools(self) -> None:
        """Start-up: are adb and fastboot there? If not, offer to download them."""
        self._show_banner(tr("Checking tool requirements..."), "info")
        self.say("Checking tool requirements...")
        missing = missing_tools()
        self.tools_ok = not missing
        if not missing:
            self.say("adb and fastboot found.")
            self._show_banner("", "info")
            self.refresh_devices()
            return
        self.say(f"Not found: {', '.join(missing)}")
        if self.ask_download_tools(missing):
            self.start_tools_download()
        else:
            self.say("Tools not downloaded. Use \"Click here to download\" on the Phone page whenever you're ready.")
            self.tools_btn.show()
            self._update_status()
            self._show_tools_banner()
            self._update_buttons()

    def ask_download_tools(self, missing: list[str]) -> bool:
        box = QMessageBox(QMessageBox.Question, tr("Tool requirements"),
                          tr("adb and fastboot aren't installed. OPxFlasher needs them to talk to your phone."),
                          parent=self)
        box.setInformativeText(tr(
            "Download Google's official Android platform-tools now? It's about 10 MB, comes straight "
            "from dl.google.com (Google's terms apply) and is saved for your user only."))
        download = box.addButton(tr("Download"), QMessageBox.AcceptRole)
        box.addButton(tr("Decline"), QMessageBox.RejectRole)
        box.setDefaultButton(download)
        box.exec()
        return box.clickedButton() is download

    def _show_tools_banner(self, problem: str = "") -> None:
        head = problem or tr("Tools not downloaded.")
        self._show_banner(
            f"<b>{escape(head)}</b> {escape(tr('adb and fastboot are needed to work with your phone.'))} "
            f'<a href="{self.TOOLS_LINK}" style="color:{theme.colour("on_fill")}">{escape(tr("Click here to download"))}</a>',
            "danger")

    def _banner_link(self, link: str) -> None:
        if link == self.TOOLS_LINK:
            self.start_tools_download()

    def download_tools(self) -> None:
        """The 'Download adb and fastboot' button."""
        if self.ask_download_tools(missing_tools()):
            self.start_tools_download()

    def replace_platform_tools(self) -> None:
        """Swap OPxFlasher's own adb / fastboot for another Google release (a fastboot that misbehaves with a
        phone's bootloader, say). Only the per-user copy OPxFlasher downloaded is replaced."""
        from opx.tools import KNOWN_GOOD_PLATFORM_TOOLS, find_tool, user_tools_dir

        try:
            now = " ".join(find_tool("fastboot"))
            ver = Tool("fastboot").run("--version", timeout=15).stdout.strip().splitlines()[:1]
        except Exception:  # noqa: BLE001 (only shown)
            now, ver = tr("not found"), []
        box = QMessageBox(QMessageBox.Question, tr("Replace platform-tools"),
                          tr("fastboot in use:") + f" {now}" + (f"\n{ver[0]}" if ver else ""), parent=self)
        box.setInformativeText(
            tr("Download Google's platform-tools again into") + f" {user_tools_dir()}. "
            + tr("Version") + f" {KNOWN_GOOD_PLATFORM_TOOLS} " + tr(
                "flashed the OnePlus 13 end to end; the latest may be newer than anything tested. A "
                "platform-tools folder next to OPxFlasher, or OPX_FASTBOOT, still comes first."))
        good = box.addButton(f"{KNOWN_GOOD_PLATFORM_TOOLS} " + tr("(tested)"), QMessageBox.AcceptRole)
        latest = box.addButton(tr("Latest"), QMessageBox.AcceptRole)
        box.addButton(tr("Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(good)
        box.exec()
        if box.clickedButton() is good:
            self.start_tools_download(KNOWN_GOOD_PLATFORM_TOOLS)
        elif box.clickedButton() is latest:
            self.start_tools_download()

    def start_tools_download(self, version: str | None = None) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.tools_btn.setEnabled(False)
        self._show_banner(tr("Downloading adb and fastboot from Google..."), "info")
        self.say("Downloading platform-tools from Google...")
        dlg = QProgressDialog(tr("Downloading adb and fastboot from Google..."), "", 0, 100, self)
        dlg.setWindowTitle(tr("Tool requirements"))
        dlg.setCancelButton(None)  # the download is small and can't be stopped halfway safely
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        self.tools_progress = dlg
        job = Job(fetch_platform_tools)
        if version:
            job.kwargs["version"] = version
        job.kwargs["progress"] = lambda done, total: job.signals.event.emit((done, total))
        self.run_job(job, self._tools_downloaded, self._tools_failed, self._tools_progress)

    def _tools_progress(self, ev) -> None:
        done, total = ev
        if total and getattr(self, "tools_progress", None):
            self.tools_progress.setValue(min(99, int(done * 100 / total)))

    def _close_tools_progress(self) -> None:
        dlg = getattr(self, "tools_progress", None)
        if dlg is not None:
            dlg.close()
            self.tools_progress = None

    def _tools_downloaded(self, path) -> None:
        self._close_tools_progress()
        self._set_busy(False)
        self.tools_btn.setEnabled(True)
        self.tools_btn.hide()
        self._show_banner("", "info")
        self.say(f"platform-tools saved to {path}")
        self.refresh_devices()

    def _tools_failed(self, exc: BaseException) -> None:
        self._close_tools_progress()
        self._set_busy(False)
        self.tools_btn.setEnabled(True)
        self.tools_btn.show()
        self.say(f"Download failed: {exc}")
        self._show_tools_banner(tr("Download failed."))
        QMessageBox.warning(self, tr("Tool requirements"),
                            f"{tr('Download failed.')}\n\n{exc}\n\n"
                            + tr("Check your internet connection and try again."))

    def _clear_info(self) -> None:
        for lbl in self.info_labels.values():
            lbl.setText("-")
        self._show_status(None)

    def _device_selected(self, index: int) -> None:
        self._update_status()
        self._sync_hardware()
        self.session = None
        self._invalidate_plan()
        self._clear_info()
        self._update_buttons()
        if index < 0 or index >= len(self.devices):
            return
        d = self.devices[index]
        if not d.can_backup:
            msg = {
                "unauthorized": "Unlock the phone and accept the USB debugging prompt, then press Refresh.",
                "bootloader": "The phone is in the bootloader. Backups need Android (rooted) or a custom recovery.",
                "fastbootd": "The phone is in fastbootd. Backups need Android (rooted) or a custom recovery.",
            }.get(d.state, f"Backups are not possible in '{d.mode_text}' mode.")
            self._show_banner(msg, "warning")
            if d.transport == "fastboot":
                self.fastboot_serial = d.serial
                self.run_job(Job(support.fastboot_info, d.serial), self._fastboot_info, self._fastboot_info_failed)
            return
        self._set_busy(True)
        self.say(f"Connecting to {d.serial}...")
        self.run_job(Job(open_session, d.serial), self._session_ready)

    def _fastboot_info(self, info: dict) -> None:
        """Fill the phone panel for a phone in the bootloader / fastbootd."""
        d = self.selected_device()
        if d is None or d.transport != "fastboot" or d.serial != getattr(self, "fastboot_serial", None):
            return  # another phone was picked meanwhile
        last = self.android_props.get(d.serial)
        if info.get("unlocked") in ("yes", "no"):
            self.unlocked[d.serial] = info["unlocked"] == "yes"
        if info.get("_raw"):
            self.say(f"The bootloader didn't say which phone this is ({info['_raw']})")
        for key, text in support.fastboot_panel(info, last).items():
            if key in self.info_labels:
                self.info_labels[key].setText(text)
        self.info_labels["bootloader"].setToolTip("")

    def _fastboot_info_failed(self, exc: BaseException) -> None:
        if isinstance(exc, PhoneBusy):
            return  # a flash started meanwhile; the panel fills in after it
        self.say(f"Couldn't read the phone's details in fastboot: {exc}")

    def _session_ready(self, session: Session) -> None:
        self._set_busy(False)
        self.session = session
        facts = bk.device_facts(session.props)
        self.last_facts = facts
        self.last_props = dict(session.props)
        if not pn.is_recovery(session.props):
            self.android_props[session.serial] = dict(session.props)
        elif customrec.running_name(session.props):  # seen running: Check for update can install inside it
            customrec.remember(session.serial, customrec.running_name(session.props))
        for key in ("model", "build", "android", "security_patch", "slot_suffix"):
            self.info_labels[key].setText(facts.get(key) or "-")
        access_text = {
            "su": "Yes (su)",
            "root-shell": "Yes (recovery / adb root)",
            "none": "No",
        }[session.access.kind]
        self.info_labels["access"].setText(access_text)
        self.info_labels["profile"].setText(session.profile.name)
        self.info_labels["variant"].setText(session.profile.phone_variant(facts) or "-")
        session.bootloader_said = self.unlocked.get(session.serial)
        lock = (session.lock_state, session.props, session.access.usable)
        self.info_labels["bootloader"].setText(lockstate.label(*lock))
        self.info_labels["bootloader"].setToolTip(lockstate.explain(*lock))
        self._refresh_last_backup()
        self._name_device()

        issues = session.profile.issues_for(session.props)
        if issues:
            self._show_banner("\n\n".join(i.message for i in issues), issues[0].severity)
        elif not session.access.usable:
            self._show_banner(
                "No root access. Grant root to 'Shell' in Magisk/KernelSU/APatch, or boot a custom recovery, "
                "then press Refresh.",
                "warning",
            )
        else:
            self._show_banner("", "info")
        self.say(f"Connected: {facts.get('model')} {facts.get('build')} (root: {session.access.kind})")
        if self._in_android():
            for key, text in (("os", phoneinfo.os_name(session.props)), ("chip", phoneinfo.chip(session.props)),
                              ("modem", phoneinfo.modem(session.props))):
                if key == "modem" and len(text) > 20:  # one long word on many phones: let it wrap
                    text = re.sub(r"([._,-])", "\\1\u200b", text)
                self.info_labels[key].setText(text or "-")
            self._show_status(phoneinfo.Status(phoneinfo.Battery()))
            self.ask_status(first=True)
            self.status_timer.start()
        self._sig_device = None
        if not self.sig_backup_edit.text().strip() and self.last_folder:
            self.sig_backup_edit.setText(str(self.last_folder))
        self.refresh_signal()
        self._update_buttons()

    # --- battery, temperature, network ... (Android only) --------------------

    STATUS_MS = 30_000

    def _in_android(self) -> bool:
        """The chosen phone runs Android over adb: not a recovery, fastboot or sideload."""
        d, s = self.selected_device(), self.session
        return (d is not None and s is not None and d.transport == "adb" and d.state == "device"
                and d.serial == s.serial and not pn.is_recovery(s.props))

    def ask_status(self, first: bool = False) -> None:
        """Right after connecting (shown in the terminal), then quietly now and then while the page is in view."""
        if self.asking_status or self.busy or self.writing or not self._in_android():
            return
        if not first and (self.isMinimized() or QApplication.activeModalWidget() is not None
                          or self.tabs.current_page() is not self.phone_tab):
            return
        self.asking_status = True
        self.run_job(Job(_phone_status, self.session, quiet=not first), self._status_read, self._status_failed)

    def _status_read(self, answer: tuple[Session, phoneinfo.Status]) -> None:
        self.asking_status = False
        session, status = answer
        if session is self.session and self._in_android():
            self._show_status(status)
        elif self._in_android():
            self.ask_status(first=True)  # another phone was picked meanwhile

    def _status_failed(self, _exc: BaseException) -> None:
        self.asking_status = False  # not worth a message; the next look tries again

    def _show_status(self, s: phoneinfo.Status | None) -> None:
        """None: no phone in Android, nothing to show."""
        self.stat_box.setVisible(s is not None)
        if s is None:
            self.status_timer.stop()
            return
        for key, texts in phoneinfo.cards(s).items():
            self.stat_cards[key].show_value(*texts)
        self.info_labels["kernel"].setText(s.kernel or "-")

    def with_battery(self, go) -> None:
        """Before a ROM is flashed: read the battery now, and ask first when it's below 50%. A phone that isn't in
        Android isn't asked, and one that doesn't answer isn't held up."""
        if not self._in_android():
            self.say("The battery can only be read in Android. Make sure it's at 50% or more before you flash.")
            go()
            return
        self._after_battery = go
        self._set_busy(True)
        self.run_job(Job(phoneinfo.read_battery, self.session.adb), self._battery_read, self._battery_unread)

    def _battery_unread(self, _exc: BaseException) -> None:
        self._battery_read(phoneinfo.Battery())

    def _battery_read(self, battery: phoneinfo.Battery) -> None:
        self._set_busy(False)
        go, self._after_battery = self._after_battery, None
        if battery.level is None:
            self.say("The phone didn't say how full its battery is. Make sure it's at 50% or more before you flash.")
        else:
            for key in ("battery", "temperature"):
                self.stat_cards[key].show_value(*phoneinfo.cards(phoneinfo.Status(battery))[key])
            self.say(f"Battery: {battery.level}%")
        if battery.low:
            answer = self.ask_low_battery(battery)
            if answer == "again":
                self.with_battery(go)
                return
            if answer != "flash":
                self.say("Flash cancelled: charge the phone first. Nothing was written.")
                return
            self.say(f"Going on with the battery at {battery.level}%, as you chose.")
        go()

    def ask_low_battery(self, battery: phoneinfo.Battery) -> str:
        """"again" | "flash" | "" (charge it first)."""
        box = QMessageBox(QMessageBox.Warning, tr("Charge the phone first"), phoneinfo.low_battery_text(battery),
                          parent=self)
        again = box.addButton(tr("Check again"), QMessageBox.ActionRole)
        flash = box.addButton(tr("Flash anyway"), QMessageBox.DestructiveRole)
        stop = box.addButton(tr("Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(stop)
        box.setEscapeButton(stop)
        box.exec()
        return {again: "again", flash: "flash"}.get(box.clickedButton(), "")

    # --- backup -----------------------------------------------------------

    def preview(self, then=None) -> None:
        if not self.session:
            return
        self._set_busy(True)
        self._after_plan = then if callable(then) else None
        s = self.session
        self.run_job(Job(bk.build_plan, s.shell, s.profile, self.mode(), s.props), self._plan_ready)

    def _plan_ready(self, plan: bk.Plan) -> None:
        then, self._after_plan = getattr(self, "_after_plan", None), None
        self._set_busy(False)
        self.plan = plan
        self.table.setRowCount(len(plan.items))
        self.table.show()
        for row, item in enumerate(plan.items):
            for col, text in enumerate((item.name, human(item.size), item.path, "waiting")):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self.say(f"{MODE_TEXT[plan.mode]}: {len(plan.items)} partition(s), {human(plan.total_bytes)} total")
        if plan.missing:
            self.say("Not found on this phone: " + ", ".join(plan.missing))
        for w in plan.warnings:
            self.say("Note: " + w)
        if then:
            then()

    def start_backup(self) -> None:
        if not self.session:
            return
        if not self.plan or self.plan.mode != self.mode():
            self.preview(then=self.start_backup)
            return
        out = Path(self.out_edit.text()).expanduser()
        self.cancel_flag = threading.Event()
        self._set_busy(True, cancellable=True)
        self._show_progress()
        self.log_drawer.open_terminal()
        self.overall_bar.setValue(0)
        self.item_bar.setValue(0)
        for b in (self.overall_bar, self.item_bar):
            theme.fill(b, "")
        job = Job(
            bk.run_backup,
            self.session.shell,
            self.plan,
            out,
            verify_on_device=self.verify_box.isChecked(),
            cancel=self.cancel_flag,
        )

        def tell(event: dict) -> None:
            # into the terminal right away, from the thread that runs the commands: in order with them
            line = backup_line(event)
            if line:
                feed().console.note(line)
            job.signals.event.emit(event)

        job.kwargs["on_event"] = tell
        self.run_job(job, self._backup_done, self._backup_failed, self._backup_event)

    def cancel(self) -> None:
        self.cancel_flag.set()
        if getattr(self, "zip_cancel", None) is not None:
            self.zip_cancel.set()
        self.say("Cancelling...")

    def _show_progress(self, bars: bool = True) -> None:
        self.item_label.show()
        self.item_bar.setVisible(bars)
        self.overall_bar.setVisible(bars)

    def _row_of(self, name: str) -> int:
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).text() == name:
                return row
        return -1

    def _backup_event(self, e: dict) -> None:
        t = e["type"]
        line = backup_line(e)
        if line:
            self.say(line, terminal=False)
        if t == "item_start":
            self.item_label.setText(f"[{e['index']}/{e['total']}] Reading {e['name']} ({human(e['size'])})")
            self.item_bar.setValue(0)
            row = self._row_of(e["name"])
            if row >= 0:
                self.table.item(row, 3).setText("reading...")
        elif t == "progress":
            if e.get("size"):
                self.item_bar.setValue(int(100 * e["done"] / e["size"]))
            if e.get("overall_total"):
                self.overall_bar.setValue(int(100 * e["overall_done"] / e["overall_total"]))
        elif t == "item_done":
            self.item_bar.setValue(100)
            row = self._row_of(e["name"])
            if row >= 0:
                label = {"ok": "verified", "unverified": "saved (not verified)", "failed": "FAILED"}[e["status"]]
                self.table.item(row, 3).setText(label + (f" - {e['error']}" if e["error"] else ""))
        elif t == "finished":
            self.overall_bar.setValue(100)
            self.last_folder = Path(e["folder"])

    def _refresh_last_backup(self) -> None:
        if self.session is None:
            return
        serial = self.session.props.get("ro.serialno", "")
        backups = support.find_backups(Path(self.out_edit.text()).expanduser(), serial)
        self.info_labels["last_backup"].setText(support.last_backup_text(backups))

    @staticmethod
    def finish_bar(bar, text: str = "Done") -> None:
        """A finished job's bar says so, instead of showing its last step."""
        bar.setRange(0, 100)
        bar.setValue(100)
        bar.setFormat(text)
        theme.fill(bar, "good")

    def _backup_done(self, folder: Path) -> None:
        self._set_busy(False)
        self.last_folder = Path(folder)
        self._refresh_last_backup()
        if not self.sig_backup_edit.text().strip():
            self.sig_backup_edit.setText(str(folder))
        self.item_label.setText(f"Done: backup saved to {folder}")
        self.finish_bar(self.item_bar)
        self.finish_bar(self.overall_bar, "Done")
        self.say(f"Done: backup saved to {folder}")
        self.notifier.tell(tr("The backup is done"), Path(folder).name)
        self._update_buttons()

    def _backup_failed(self, exc: BaseException) -> None:
        if isinstance(exc, bk.Cancelled):
            self._set_busy(False)
            self.item_label.setText("Cancelled")
            self.say("Backup cancelled. Finished images and the manifest were kept.")
            return
        self.notifier.tell(tr("The backup stopped"), str(exc), good=False)
        self._job_failed(exc)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose backup folder", self.out_edit.text())
        if folder:
            self.out_edit.setText(folder)

    def _open_folder(self) -> None:
        if self.last_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_folder)))

    def verify_existing(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a backup folder (with manifest.json)")
        if not folder:
            return
        self._set_busy(True)
        self.run_job(Job(bk.verify_folder, Path(folder)), self._verify_done)

    def _verify_done(self, report) -> None:
        self._set_busy(False)
        bad = [f"{f}: {msg}" for f, ok, msg in report if not ok]
        self.say(f"Verified {len(report)} image(s): {len(report) - len(bad)} OK, {len(bad)} problem(s)")
        self._show_progress(bars=False)
        self.item_label.setText(f"Done: verified {len(report)} image(s), " + (f"{len(bad)} problem(s)" if bad else "all OK"))
        for line in bad:
            self.say("  " + line)
        if bad:
            QMessageBox.warning(self, "Verify backup", "Problems found:\n\n" + "\n".join(bad))
        else:
            QMessageBox.information(self, "Verify backup", f"All {len(report)} image(s) match the manifest.")

    # --- ROM check --------------------------------------------------------

    def _choose_rom_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose ROM", "", "Firmware (*.zip *.bin);;All files (*)")
        if path:
            self.rom_edit.setText(path)

    def _choose_rom_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a folder with payload.bin or .img files")
        if folder:
            self.rom_edit.setText(folder)

    def _choose_compare_backup(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose an OPxFlasher backup folder", self.out_edit.text())
        if folder:
            self.cmp_backup_edit.setText(folder)
            self.cmp_backup.setChecked(True)

    def _dialog_job(self, fn, done, failed, event=None) -> None:
        job = Job(fn)
        if event:
            job.kwargs["emit"] = job.signals.event.emit
        self.run_job(job, done, failed, event)

    def save_catalog_snapshot(self) -> None:
        from opx import catalog

        path, _ = QFileDialog.getSaveFileName(self, tr("Save ROM catalog snapshot"),
                                              str(Path.home() / "opx-catalog-snapshot.json"), "JSON (*.json)")
        if not path:
            return
        self._set_busy(True)
        self.say("Saving the ROM catalog...")
        self.run_job(Job(catalog.snapshot, Path(path)), self._snapshot_saved)

    def _snapshot_saved(self, res) -> None:
        from opx import settings

        self._set_busy(False)
        self.say(f"Catalog snapshot: {res['count']} releases for {res['devices']} devices -> {res['path']}")
        try:
            settings.put("catalog_snapshot", str(res["path"]))  # used when every catalog server is down
        except OSError:
            pass
        QMessageBox.information(self, tr("ROM catalog snapshot"),
                                f"{res['count']} releases for {res['devices']} devices saved to\n{res['path']}\n\n"
                                + tr("If the catalog is ever down, Official ROMs uses this list (downloads still "
                                     "come from OPPO's servers)."))

    def use_catalog_snapshot(self) -> None:
        from opx import catalog, settings

        path, _ = QFileDialog.getOpenFileName(self, tr("Use a ROM catalog snapshot"), str(Path.home()),
                                              "JSON (*.json)")
        if not path:
            return
        try:
            n = len(catalog.load_snapshot(Path(path)))
            settings.put("catalog_snapshot", path)
        except (catalog.CatalogError, OSError) as e:
            QMessageBox.warning(self, tr("ROM catalog snapshot"), str(e))
            return
        self.say(f"Catalog snapshot set: {path} ({n} releases), used when the catalog is down.")

    def catalog_mirrors(self) -> None:
        from opx.gui.mirrors_dialog import MirrorsDialog

        MirrorsDialog(self, self._dialog_job).exec()

    def check_for_update(self) -> None:
        """Newest official build of the phone's own variant; if it's newer, download it and flash it with
        OPxFlasher (route B inside AERA when it's on the phone, else from the PC)."""
        from opx import update as up

        if self.session is None or self.busy:
            QMessageBox.information(self, tr("Check for update"),
                                    tr("Start the phone in Android with USB debugging on: OPxFlasher reads the "
                                       "build it runs from there."))
            return
        self._set_busy(True)
        self.say("Checking for an update...")
        session = self.session
        self.run_job(Job(up.check, session.props, session.profile), self._ota_checked, self._ota_failed)

    def _ota_failed(self, exc: BaseException) -> None:
        self._set_busy(False)
        self.say(f"Check for update: {exc}")
        QMessageBox.warning(self, tr("Check for update"), str(exc))

    def _ota_checked(self, res) -> None:
        from opx import catalog

        self._set_busy(False)
        inst = res.installed
        phone = f"{inst.model} {inst.region_name}".strip()
        source = ("" if catalog.last_source == catalog.API
                  else "\n\n" + tr("(The OTA catalog didn't answer; from") + f" {catalog.describe_source(catalog.last_source)}.)")
        if res.update is None:
            newest = res.latest
            text = (tr("Up to date.") + f" {phone} " + tr("runs") + f" {inst.display or inst.version_text}."
                    + (("\n" + tr("Newest in the catalog for this variant:") + f" {newest.version}") if newest else
                       ("\n" + tr("The catalog lists no builds for this variant yet."))) + source)
            self.say(text.replace("\n", " "))
            QMessageBox.information(self, tr("Check for update"), text)
            return
        rel = res.update
        self.say(f"Update available for {phone}: {inst.display} -> {rel.version}")
        from opx.gui.update_dialog import UpdateDialog

        dialog = UpdateDialog(self, res, source.strip())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.say("Update: not now.")
            return
        self._sync_hardware()
        self.say(f"Cooking {rel.version}: it downloads and builds in the background.")
        if self.session is not None and dialog.download is not None:
            guide.begin(self.session.serial, rel, dialog.download.folder, inst.display or inst.version_text,
                        self.session.access.usable)
        self.guide_page.refresh()
        self.tabs.setCurrentWidget(self.guide_page)

    def open_catalog(self) -> None:
        """The Official ROMs page, for the connected phone (or the model typed there)."""
        from opx import update as up

        props = self.session.props if self.session else {}
        prof = self.session.profile if self.session else None
        region = ""
        if prof is not None:
            region = up.region_code(prof.region_of(props.get("ro.product.name", ""))
                                    or prof.region_of(props.get("ro.product.model", "")))
        try:
            hardware = hwm.flash_mode(self.current_hardware())
        except Exception:  # noqa: BLE001 - a guess only; the owner can still choose
            hardware = ""
        self.downloads_panel.close_panel()
        self.catalog_page.open(props.get("ro.product.model", ""), props.get("ro.build.version.release", ""),
                               props.get("ro.build.id", ""), region, hardware,
                               self.session.serial if self.session else "", props.get("ro.build.display.id", ""))
        self.tabs.setCurrentWidget(self.catalog_page)

    def _download_finished(self, d) -> None:
        """In the background, whatever the user is doing: only the button changes, and a notification says it."""
        good = d.state == "done" and d.outcome[1] != "bad"
        title = d.headline if d.state == "done" else {
            True: tr("The download stopped"), False: tr("The job stopped")}[isinstance(d, Download)]
        self.notifier.tell(title, d.title if d.state == "done" else f"{d.title}\n{d.note}", good,
                           self.downloads_panel.open)

    def use_download(self, d) -> None:
        """Activity > Use this ROM: choose it and check it against the phone. Show result: the check's page."""
        if isinstance(d, Verify):
            self.downloads_panel.close_panel()
            self.verify_page.show_job(d)
            self.tabs.setCurrentWidget(self.verify_page)
            return
        if self.busy:
            QMessageBox.information(self, tr("Activity"), tr("The phone is in use. Try again when that's finished."))
            return
        self.check_and_flash(d.result_path, getattr(d, "is_update", False))

    def check_and_flash(self, path, flash: bool = True) -> None:
        """Choose this ROM and check it against the phone; then, when nothing stands against it, the flash window."""
        if self.busy:
            return
        if not path or not Path(path).exists():
            QMessageBox.warning(self, tr("Activity"), tr("It isn't there any more:") + f" {path}")
            return
        self.downloads_panel.close_panel()
        self.tabs.setCurrentWidget(self.rom_tab)
        self.rom_edit.setText(str(path))
        self._flash_after_check = flash
        self.check_rom()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().resizeEvent(event)
        if hasattr(self, "log_drawer"):
            self.log_drawer.place(event.size().width())

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt)
        if self.writing or self.console_page.flashing:
            QMessageBox.warning(self, tr("Not now"), tr(
                "The phone is being written. Closing OPxFlasher now could leave it unable to start.\n\n"
                "Wait until it's finished, or press Stop after this step."))
            event.ignore()
            return
        running = [d for d in self.downloads.running if not d.cancel.is_set()]  # not one that's stopping already
        if running:
            d = running[0]
            text = (tr("A ROM is being verified. If you quit, the check stops.") if isinstance(d, Verify) else
                    tr("A full ROM is being built. If you quit, it stops; a download is kept.") if d.state == BUILDING else
                    tr("A ROM is downloading. If you quit, it pauses, and you can resume it next time."))
            if QMessageBox.question(self, tr("Quit OPxFlasher?"), text + "\n\n" + "\n".join(d.title for d in running),
                                    QMessageBox.StandardButton.Close | QMessageBox.StandardButton.Cancel,
                                    QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Close:
                event.ignore()
                return
        if self.placed:
            screen.remember_window(self)
        self.notifier.close()
        self.hide()  # gone at once; a job may need a moment to stop
        self.console_page.close_down()
        self.downloads.shutdown()
        super().closeEvent(event)

    def unlock_bootloader(self) -> None:
        from opx.gui.unlock_dialog import UnlockDialog

        d = self.selected_device()
        if d is None or not ((d.transport == "adb" and d.state == "device")
                             or (d.transport == "fastboot" and d.state in ("bootloader", "fastbootd"))):
            QMessageBox.information(
                self, tr("Unlock bootloader"),
                tr("Connect the phone first: started normally with USB debugging on, or in the bootloader."))
            return
        s = self.session if self.session is not None and self.session.serial == d.serial else None
        # root alone proves nothing: an exploit gives it to locked phones too, and those may want to unlock
        if self.unlocked.get(d.serial) or (s is not None and s.lock_state == lockstate.UNLOCKED):
            QMessageBox.information(self, tr("Already unlocked"), tr("This phone's bootloader is already unlocked."))
            return
        dlg = UnlockDialog(self)
        self.unlock_dialog = dlg
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self.say("Bootloader unlock: cancelled.")
            return
        from opx import unlock as ul

        blocked = self._blocked_for_reboot()
        self.say("Bootloader unlock: started.")
        self._set_busy(True)
        job = Job(lambda emit=None: ul.run(d, blocked, say=emit))
        job.kwargs["emit"] = job.signals.event.emit
        self.run_job(job, self._unlock_done, self._unlock_failed, self._unlock_progress)

    def _unlock_progress(self, text) -> None:
        self.say(f"  {text}")

    def _unlock_done(self, result) -> None:
        self._set_busy(False)
        self.say(f"Bootloader unlock: {result.status}")
        title = {"already-unlocked": tr("Already unlocked"), "unlocked": tr("Bootloader unlocked"),
                 "confirm-on-phone": tr("Confirm on the phone"), "needs-oem-unlocking": tr("Turn on OEM unlocking"),
                 }.get(result.status, tr("Unlock bootloader"))
        box = QMessageBox.information if result.status in ("already-unlocked", "unlocked", "confirm-on-phone") \
            else QMessageBox.warning
        box(self, title, result.message)
        self.session = None
        QTimer.singleShot(3000, self.refresh_devices)

    def _unlock_failed(self, exc) -> None:
        self._set_busy(False)
        self.say(f"Bootloader unlock failed: {exc}")
        QMessageBox.warning(self, tr("Unlock bootloader"), str(exc))
        QTimer.singleShot(3000, self.refresh_devices)

    def open_verify(self) -> None:
        rom_path = self.rom_edit.text().strip()
        if not rom_path:
            QMessageBox.information(self, tr("Verify ROM"), tr("Choose a ROM file or folder first."))
            return
        self.verify_page.open(rom_path)
        self.tabs.setCurrentWidget(self.verify_page)
        if self.verify_page.report is None:
            self.verify_page.start()

    def open_convert(self, rom_path: str = "") -> None:
        rom_path = rom_path or self.rom_edit.text().strip()
        if not rom_path:
            QMessageBox.information(self, tr("Build a full ROM"), tr("Choose a ROM file or folder first."))
            return
        try:
            hardware = hwm.flash_mode(self.current_hardware())
        except Exception:  # noqa: BLE001 - a guess only; the owner can still choose
            hardware = ""
        props = self.session.props if self.session is not None else {}
        self.build_page.open(rom_path, hardware, props.get("ro.build.display.id", ""),
                             self.session.serial if self.session is not None else "")
        self.tabs.setCurrentWidget(self.build_page)

    def open_lock_check(self) -> None:
        self.lock_page.open()
        self.tabs.setCurrentWidget(self.lock_page)

    def _files_in_use(self, build) -> bool:
        """May a flash still need the files this build deletes? One that's running, or one that stopped halfway."""
        return self.writing or self.busy or (self.unfinished_rom is not None and build.touches(self.unfinished_rom))

    def _being_replaced(self, path) -> bool:
        """Flash from `path`? Not while a build deletes and rewrites files there."""
        b = self.downloads.replacing(Path(path))
        if b is not None:
            QMessageBox.information(self, tr("Not now"), tr(
                "A full ROM is being built again in that folder, so its files change right now. Flash when it's done.")
                + f"\n\n{b.title}")
        return b is not None

    def _show_rom_info(self, html: str | None) -> None:
        """What the chosen ROM is, on both the ROMs and the Flash ROM page (None hides it)."""
        for label in (self.rom_info, self.build_rom_info):
            if html is None:
                label.hide()
            else:
                label.setText(html)
                label.show()

    def _detect_rom_info(self) -> None:
        from opx.rom import detect

        path = self.rom_edit.text().strip()
        self.rom_info_gen += 1
        if not path or not Path(path).exists():
            self._show_rom_info(None)
            return
        self._show_rom_info(tr("Reading the ROM..."))
        gen = self.rom_info_gen
        job = Job(lambda: (gen, detect.summary(detect.detect(path))))
        self.run_job(job, self._rom_info_ready, self._rom_info_failed)

    def _rom_info_ready(self, result) -> None:
        gen, (first, second) = result
        if gen != self.rom_info_gen:
            return  # another ROM was chosen meanwhile
        if not first:  # not a ROM
            self._show_rom_info(f'<span style="color:{theme.colour("bad")}">{escape(second)}</span>')
            return
        self._show_rom_info(f"<b>{escape(first)}</b><br>"
                            f'<span style="color:{theme.colour("muted")}">{escape(second)}</span>')

    def _rom_info_failed(self, exc) -> None:
        self._show_rom_info(f'<span style="color:{theme.colour("bad")}">{escape(str(exc))}</span>')

    def check_rom(self) -> None:
        rom_path = self.rom_edit.text().strip()
        if not rom_path:
            QMessageBox.information(self, "ROM check", "Choose a ROM file or folder first.")
            return
        backup = self.cmp_backup_edit.text().strip() if self.cmp_backup.isChecked() else ""
        if self.cmp_backup.isChecked() and not backup:
            QMessageBox.information(self, "ROM check", "Choose the backup folder to compare with.")
            return
        self._set_busy(True)
        self.say(f"Checking {rom_path} ...")
        d = self.selected_device()
        serial = self.session.serial if self.session else (d.serial if d is not None else "")
        where = ("recovery" if self.session and pn.is_recovery(self.session.props)
                 else (d.state if d is not None and d.transport == "fastboot" else "fastboot"))
        self.run_job(Job(run_rom_check, rom_path, backup, self.session, serial,
                         self.android_props.get(serial), where), self._rom_report_ready)

    def _rom_report_ready(self, result) -> None:
        rom, device, report = result
        self.check_rom_obj, self.check_device = rom, device
        self._set_busy(False)
        self.report = report
        self.save_report_btn.setEnabled(True)
        levels = {"BLOCKED": "bad", "OK WITH WARNINGS": "warn", "OK": "good", "NOT COMPARED": "info"}
        text = {
            "BLOCKED": "BLOCKED - this ROM must not be flashed as things stand",
            "OK WITH WARNINGS": "OK with warnings - read them before going further",
            "OK": "OK - all safety checks passed (dry run)",
            "NOT COMPARED": "ROM checked - connect your phone or choose a backup to compare it with your phone",
        }[report.verdict]
        blocks = [c for c in report.checks if c.status == "block"]
        confirm_only = report.verdict == "BLOCKED" and not fl.hard_blocks(report, list(fl.CONFIRMABLE))
        if confirm_only:  # only things the owner can confirm in the flash window (variant change, ARB)
            text = tr("Almost ready - press Flash..., it asks you what's left")
            levels["BLOCKED"] = "ask"
        self.verdict.setText(text)
        theme.fill(self.verdict, levels[report.verdict])
        # the table below has the details; the banner only names what to fix
        self.reasons.setText((tr("You confirm there:") + " " if confirm_only else "Fix first: ")
                             + ", ".join(c.name for c in blocks) if report.verdict == "BLOCKED" else "")
        theme.tone(self.reasons, "muted" if confirm_only else "bad")
        self.reasons.setVisible(report.verdict == "BLOCKED")
        from opx.rom import detect

        found = detect.describe(rom)
        first, second = detect.summary(found)  # the same details as in the ROM box, for the log / tests
        self.rom_summary.setText(f"{first}\n{second}")
        self.say(f"Detected: {found.label}" + (f" for {found.product}" if found.product else "")
                 + (f", missing {', '.join(found.missing)}" if found.missing else ""))
        for note in found.notes:
            self.say(f"  Note: {note}")
        status_text = {"pass": "OK", "info": "Info", "warn": "Warning", "block": "STOP"}
        status_colour = {"pass": "good", "info": "muted", "warn": "warn", "block": "bad"}
        shown = pn.sort_checks(report.checks)
        self.checks_table.setRowCount(len(shown))
        for row, c in enumerate(shown):
            waiting = report.verdict == "NOT COMPARED" and c.name == "Phone"  # a next step, not a problem
            asked = fl.override_key(c) is not None  # the flash window asks about it
            cell = QTableWidgetItem("Next" if waiting else tr("You confirm") if asked else status_text[c.status])
            cell.setForeground(QColor(theme.colour("info" if waiting else "warn" if asked else status_colour[c.status])))
            self.checks_table.setItem(row, 0, cell)
            self.checks_table.setItem(row, 1, QTableWidgetItem(c.name))
            self.checks_table.setItem(row, 2, QTableWidgetItem(c.detail))
        self.rom_split.show()
        self.checks_table.resizeRowsToContents()
        action_text = {"flash": "flash", "super": "into super", "conditional": "optional", "skip": "never flashed"}
        self.plan_table.setRowCount(len(report.items))
        for row, i in enumerate(report.items):
            values = (i.partition, human(i.size), action_text[i.action], i.target, i.note)
            for col, v in enumerate(values):
                self.plan_table.setItem(row, col, QTableWidgetItem(v))
        self.say(f"ROM check: {report.verdict}")
        for c in report.checks:  # the reasons, so an exported log explains the verdict
            if c.status in (pn.BLOCK, pn.WARN) and report.verdict != "NOT COMPARED":
                self.say(f"  {c.status.upper()} {c.name}: {c.detail}")
        self._update_buttons()
        if getattr(self, "_flash_after_check", False):  # Check for update: straight on to the flash window
            self._flash_after_check = False
            if self._can_offer_flash():
                self.start_flash(prefer_recovery=True)

    def _save_report(self) -> None:
        if not self.report:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save report", "opx-rom-report.json", "JSON (*.json)")
        if path:
            Path(path).write_text(self.report.to_json(), "utf-8")
            self.say(f"Report saved to {path}")


    # --- anti-rollback: validate ------------------------------------------------

    def validate_arb_now(self, rom=None):
        """Compare the ROM with the build the connected phone runs; saved per phone. None if it can't run."""
        from opx import arb

        if self.session is None or pn.is_recovery(self.session.props):
            QMessageBox.information(self, tr("Validate ROM / ARB"),
                                    tr("Start the phone in Android with USB debugging on and let OPxFlasher "
                                       "connect, then validate again. In fastboot or a custom recovery the "
                                       "installed build can't be read."))
            return None
        if rom is None:
            rom_path = self.rom_edit.text().strip()
            if not rom_path:
                QMessageBox.information(self, tr("Validate ROM / ARB"), tr("Choose a ROM file or folder first."))
                return None
            try:
                rom = open_rom(rom_path)
            except Exception as e:  # noqa: BLE001 (shown to the user)
                QMessageBox.warning(self, tr("Validate ROM / ARB"), str(e))
                return None
        v = arb.validate(rom, self.session.props, self.session.serial)
        arb.save(v)
        self.say(f"Validate ROM / ARB: {v.detail}")
        return v

    def validate_arb(self) -> None:
        v = self.validate_arb_now()
        if v is None:
            return
        box = QMessageBox.warning if v.result == "older" else QMessageBox.information
        box(self, tr("Validate ROM / ARB"), v.detail)

    # --- flashing -----------------------------------------------------------

    def _can_offer_flash(self) -> bool:
        if not self.report or not self.check_device or self.check_device.source not in ("live", "props", "fastboot"):
            return False
        d = self.selected_device()
        if self.session is None and (d is None or d.serial != self.check_device.facts.get("serial", d.serial)):
            return False  # the phone that was checked must be the one connected
        return not fl.hard_blocks(self.report, list(fl.CONFIRMABLE))

    def start_flash(self, prefer_recovery: bool = False) -> None:
        if self._can_offer_flash() and not self._being_replaced(self.check_rom_obj.path):
            self.with_battery(lambda: self._open_flash(prefer_recovery))

    def _backup_for(self, device) -> str:
        """This phone's newest backup that counts for a flash ("" = none known), so nobody has to look for it."""
        found = support.find_backups(Path(self.out_edit.text()).expanduser(), device.facts.get("serial", ""))
        typed = self.cmp_backup_edit.text().strip()
        for folder in [self.last_folder, Path(typed) if typed else None, *(b.folder for b in found)]:
            try:
                if folder is not None and not fl.check_backup(folder, device.facts, device.profile):
                    return str(folder)
            except (OSError, ValueError):
                continue
        return ""

    def _open_flash(self, prefer_recovery: bool) -> None:
        if not self._can_offer_flash() or self._being_replaced(self.check_rom_obj.path):
            return  # the phone went away while its battery was asked
        from opx.gui import flash_dialog as fdm

        hint = self._backup_for(self.check_device)

        dialog = FlashDialog(self, self.check_rom_obj, self.check_device, self.report, hint)
        _name, saved = romprofile.for_phone(self.check_device.facts.get("serial", "")) if prefer_recovery else ("", None)
        if saved is not None and saved.keep_recovery and dialog.keep_recovery_box.isEnabled():
            dialog.keep_recovery_box.setChecked(True)  # the update was made with this choice
        if prefer_recovery and dialog.route_rec is not None and dialog.route_rec.isEnabled() \
                and customrec.installed(self.check_device.facts.get("serial", "")):
            dialog.route_rec.setChecked(True)  # the update installs inside AERA, which is on this phone
        answer = dialog.exec()
        self._sync_hardware()  # it may have been answered there
        if answer == fdm.INSTALL_RECOVERY:
            self.tabs.setCurrentWidget(self.image_tab)
            self.image_tab.custom_recovery()
            return
        if answer != QDialog.DialogCode.Accepted or not dialog.ready:
            self.say("Flash cancelled. Nothing was written.")
            return
        if self._being_replaced(self.check_rom_obj.path):  # one that had to wait may have started meanwhile
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        work = Path(self.out_edit.text()).expanduser() / f"flash-{stamp}"
        work.mkdir(parents=True, exist_ok=True)
        self.flash_cancel = threading.Event()
        if dialog.route == fdm.ROUTE_RECOVERY:
            self.install_in_recovery(dialog, work)
            return
        runner = fl.Runner(
            dialog.plan, self.check_rom_obj, self.check_device.profile, Tool("adb"), Tool("fastboot"),
            work / "journal.json", work / "images", cancel=self.flash_cancel,
        )
        self._launch(runner, work / "journal.json", self.flash_label, self.flash_bar, self.stop_flash_btn, "Flash")

    def restore_full_rom(self) -> None:
        d = self.selected_device()
        if self.session is None and (d is None or d.transport != "fastboot"):
            QMessageBox.information(self, "Restore full ROM",
                                    "Connect the phone in Android (USB debugging) or in fastboot first.")
            return
        self.with_battery(self._restore_full_rom)

    def _restore_full_rom(self) -> None:
        from opx import restore as rs

        d = self.selected_device()
        if self.session is None and (d is None or d.transport != "fastboot"):
            return  # the phone went away while its battery was asked
        folder = QFileDialog.getExistingDirectory(self, "Choose a Full firmware backup of this phone",
                                                  str(self.last_folder or self.out_edit.text()))
        if not folder:
            return
        folder = Path(folder)
        try:
            if self.session is not None:
                device, profile, live = pn.device_from_session(self.session), self.session.profile, True
            else:
                device = rs.device_in_fastboot(folder, d.serial)
                profile, live = device.profile, False
            older = any(c.name == "Older build" for c in rs.restore_checks(folder, device, live, False))
            rom, report, _ = rs.prepare_restore_rom(folder, device, live, older, [])
        except rs.RestoreError as e:
            QMessageBox.warning(self, "Restore full ROM", str(e))
            return
        dialog = FlashDialog(self, rom, device, report, str(folder), restoring=True)
        dialog.setWindowTitle(tr("Restore full ROM"))
        for name, cb in dialog.optional_boxes.items():
            cb.setChecked(rom.image(name) is not None)  # the phone's own region files
        if older:
            dialog.wipe_box.setChecked(True)
            dialog.wipe_box.setEnabled(False)
        dialog.refresh()
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.ready:
            self.say("Restore cancelled. Nothing was written.")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        work = folder.parent / f"restore-rom-{stamp}"
        work.mkdir(parents=True, exist_ok=True)
        self.flash_cancel = threading.Event()
        runner = fl.Runner(dialog.plan, rom, profile, Tool("adb"), Tool("fastboot"),
                           work / "journal.json", work / "images", cancel=self.flash_cancel)
        self.tabs.setCurrentWidget(self.rom_tab)  # progress shows under the ROM check
        self._launch(runner, work / "journal.json", self.flash_label, self.flash_bar, self.stop_flash_btn,
                     "Restore full ROM")

    def change_language(self, code: str, name: str = "") -> None:
        from opx import settings

        try:
            settings.put("language", code)
        except OSError as e:
            self.say(f"Couldn't save the language: {e}")
            return
        self.say(f"Language set to {name or code}. Restart OPxFlasher to apply it.")
        QMessageBox.information(self, tr("Language"), tr("Restart OPxFlasher to use the new language."))

    def ask_recovery(self) -> str | None:
        box = QMessageBox(self)
        box.setWindowTitle(tr("Make recovery zip"))
        box.setText(tr("Which recovery will you flash it in?"))
        box.setInformativeText(tr(
            "AERA: AERA's own image-zip install (it checks the model and anti-rollback).\n"
            "OrangeFox / TWRP: a normal flashable zip. It checks this is the same phone, the same "
            "slot and unchanged bootloader firmware, verifies every file, then restores."))
        aera = box.addButton("AERA", QMessageBox.AcceptRole)
        ofox = box.addButton(tr("OrangeFox / TWRP"), QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return {aera: "aera", ofox: "orangefox"}.get(box.clickedButton())

    def make_restore_zip(self, recovery: str | None = None) -> None:
        from opx import restore_zip as rz

        recovery = recovery if isinstance(recovery, str) else self.ask_recovery()
        if not recovery:
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose a Full firmware backup",
                                                  str(self.last_folder or self.out_edit.text()))
        if not folder:
            return
        self.zip_recovery = recovery
        self.zip_cancel = threading.Event()
        self._set_busy(True, cancellable=True)
        self._show_progress()
        self.item_label.setText("Making the recovery zip...")
        self.overall_bar.setValue(0)
        job = Job(lambda emit=None: rz.build(Path(folder), Path(folder).parent, progress=lambda w, d, t: emit((w, d, t)),
                                             cancel=self.zip_cancel.is_set, recovery=recovery))
        job.kwargs["emit"] = job.signals.event.emit
        self.run_job(job, self._zip_done, self._zip_failed, self._zip_progress)

    def _zip_progress(self, ev) -> None:
        what, done, total = ev
        self.item_label.setText(f"Recovery zip: {what}")
        self.overall_bar.setValue(int(done * 100 / total) if total else 100)

    def _zip_done(self, path) -> None:
        self._set_busy(False)
        self.finish_bar(self.overall_bar)
        self.item_label.setText(f"Done: recovery zip ready ({path.name})")
        self.say(f"Recovery zip saved: {path}")
        from opx import restore_zip as rz

        where = rz.RECOVERIES.get(getattr(self, "zip_recovery", "aera"), "AERA Recovery")
        QMessageBox.information(
            self, "Recovery zip",
            f"Saved {path.name} next to the backup.\n\nFlash it in {where} (Install). "
            "It's ONLY for the phone this backup came from, and it checks that before writing.")

    def _zip_failed(self, exc: BaseException) -> None:
        self._set_busy(False)
        self.item_label.setText("Idle")
        self.say(f"Recovery zip not made: {exc}")
        QMessageBox.warning(self, "Recovery zip", str(exc))

    def install_in_recovery(self, dialog, work: Path) -> None:
        """Route B: copy a recovery zip to the phone, restart into AERA, the owner installs it there."""
        from opx import inrecovery as ir

        serial = self.check_device.facts.get("serial", "")
        chosen = dialog.options()
        opts = ir.Options(keep_splash=chosen.keep_splash, keep_modem=chosen.keep_modem, hardware=chosen.hardware,
                          reboot_after=dialog.reboot_box.isChecked())
        out = Path(self.check_rom_obj.path).parent  # the recovery zip goes next to the ROM (reused next time)
        runner = ir.Runner(self.check_rom_obj, Tool("adb"), serial, out, work, opts, cancel=self.flash_cancel)
        self._launch(runner, None, self.flash_label, self.flash_bar, self.stop_flash_btn, "Install in recovery",
                     done=self._recovery_install_done)

    def _recovery_install_done(self, outcome) -> None:
        label, bar, stop, what = self._active
        self.writing = False
        self._set_busy(False)
        stop.setEnabled(False)
        label.setText(tr("Done: installed in the recovery"))
        self.finish_bar(bar)
        self._show_banner("", "info")
        text = tr("The ROM is installed.") + " " + " ".join(outcome.notes)
        if outcome.log:
            text += "\n\n" + tr("Install log:") + f" {outcome.log}"
        self.say(text)
        self._guide_goes_on(self.check_device.facts.get("serial", ""), self.check_rom_obj.path)
        self.notifier.tell(tr("The ROM is installed."), good=True)
        QMessageBox.information(self, what, text)

    def _launch(self, runner, journal, label, bar, stop_btn, what: str, done=None) -> None:
        """Run a flash/restore Runner off the UI thread, showing progress in the given widgets."""
        self.flash_journal = journal or ""
        self._active = (label, bar, stop_btn, what)
        self.writing = True
        self._set_busy(True)
        stop_btn.setEnabled(True)
        bar.setValue(0)
        theme.fill(bar, "")
        bar.show()
        label.show()
        label.setText("Preparing...")
        self.log_drawer.open_terminal()
        self.say(f"{what} started." + (f" Journal: {journal}" if journal else ""))
        if any(w.poll() is None for w in self.command_windows):
            self.say(f"Your {cmdwindow.name()} is still open: don't use adb or fastboot there until this is finished.")
        self._runner = runner
        if hasattr(runner, "interactive"):
            runner.interactive = True  # mode switches that take a while open the waiting window, no timeout
        job = Job(runner.run)

        def tell(event: dict) -> None:
            # into the terminal right away, from the thread that runs the commands: in order with them
            line = flash_line(event)
            if line:
                feed().console.note(line)
            job.signals.event.emit(event)

        runner.emit = tell
        self.run_job(job, done or self._flash_done, self._flash_failed, self._flash_event)

    def resume_flash(self, journal: Path | None = None) -> None:
        """Continue a stopped flash from its journal (GUI side of opx flash --resume)."""
        from opx import profile as profiles

        if self.busy:
            return
        if journal is None:
            start = str(Path(getattr(self, "flash_journal", "") or "").parent
                        if getattr(self, "flash_journal", "") else self.out_edit.text())
            name, _ = QFileDialog.getOpenFileName(self, tr("Journal of the stopped flash"), start,
                                                  "journal.json (journal.json);;JSON (*.json)")
            if not name:
                return
            journal = Path(name)
        try:
            plan = fl.load_journal(journal)
        except (OSError, ValueError, KeyError, TypeError) as e:
            QMessageBox.warning(self, tr("Resume a stopped flash"), tr("That isn't a flash journal:") + f" {e}")
            return
        done = sum(st.status == "done" for st in plan.steps)
        rest = [st for st in plan.steps if st.status != "done"]
        if not rest:
            QMessageBox.information(self, tr("Resume a stopped flash"), tr("Every step of that flash is done."))
            return
        if self._being_replaced(plan.rom_path):
            return
        answer = QMessageBox.question(
            self, tr("Resume a stopped flash"),
            f"{Path(plan.rom_path).name}\n" + tr("Done:") + f" {done} " + tr("steps. Next:") + f" {rest[0].label}\n\n"
            + tr("Continue? The phone can be in the bootloader, fastbootd or Android."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        dev = plan.device
        profile = (profiles.detect({"ro.product.model": dev["model"]}) if dev.get("model")
                   else profiles.for_board(dev.get("board", "")))
        self.flash_cancel = threading.Event()
        try:
            runner = fl.resume_runner(journal, profile, Tool("adb"), Tool("fastboot"), cancel=self.flash_cancel)
        except Exception as e:  # noqa: BLE001 (shown)
            QMessageBox.warning(self, tr("Resume a stopped flash"), str(e))
            return
        self.tabs.setCurrentWidget(self.rom_tab)
        self._launch(runner, journal, self.flash_label, self.flash_bar, self.stop_flash_btn, "Flash")

    def _stop_flash(self) -> None:
        self.flash_cancel.set()
        for btn in (self.stop_flash_btn, self.stop_restore_btn, self.root_tab.stop_btn, self.image_tab.stop_btn):
            btn.setEnabled(False)
        self.say("Will stop after the current step (a running write is never interrupted).")

    def _flash_event(self, e: dict) -> None:
        label, bar, _stop, _what = self._active
        t = e["type"]
        line = flash_line(e)
        if line:
            self.say(line, terminal=False)
        if t in ("wait", "wait_status", "wait_done"):
            self._wait_event(e)
            return
        if t == "extract":
            label.setText(f"Preparing image {e['index']}/{e['total']}: {e['name']}")
        elif t == "step_start":
            label.setText(f"Step {e['index']}/{e['total']}: {e['label']}")
            bar.setValue(int(100 * (e["index"] - 1) / e["total"]))
        elif t == "step_done":
            if self.banner.isVisible() and "plug it back in" in self.banner.text():
                self._show_banner("", "info")  # the phone answered again
        elif t == "replug":
            # Windows misses the switch to fastbootd (or loses it): the one thing the user has to do
            self._show_banner(tr("Unplug the USB cable and plug it back in.") + " " + e["message"], "warning")
            self.notifier.tell(tr("Unplug the USB cable and plug it back in."), e["message"], good=False)
        elif t == "replug_done":
            self._show_banner("", "info")
        elif t == "transfer":
            pct = int(100 * e["done"] / e["total"]) if e["total"] else 0
            label.setText(f"{e['what']}: {pct}%  ({e['done'] / 1e9:.1f} / {e['total'] / 1e9:.1f} GB)")
            bar.setValue(pct)
        elif t == "on_phone":
            # the next thing happens on the phone's screen (route B: unlock, press Install)
            if e["message"]:
                self._show_banner(e["message"], "warning")
                self.notifier.tell(tr("Look at your phone"), e["message"])
            else:
                self._show_banner("", "info")
        elif t == "finished":
            bar.setValue(100)

    def _wait_event(self, e: dict) -> None:
        """The flash waits for the phone (a mode switch, a dropped link): the waiting window."""
        from opx.gui.wait_dialog import WaitDialog

        t = e["type"]
        dlg = getattr(self, "wait_dialog", None)
        if t == "wait":
            if dlg is not None:
                dlg.close()
            runner = getattr(self, "_runner", None)
            self.wait_dialog = WaitDialog(self, e["want"], e.get("why", ""),
                                          lambda cmd: runner.wait_command(cmd) if runner is not None else None)
            self.wait_dialog.setModal(True)
            self.wait_dialog.show()
            self.notifier.tell(tr("The flash waits for the phone"), e.get("why", ""), good=False)
        elif t == "wait_status" and dlg is not None:
            dlg.update_status(e["state"], e["ok"], e["elapsed"])
        elif t == "wait_done" and dlg is not None:
            dlg.tick.stop()
            dlg.close()
            dlg.deleteLater()
            self.wait_dialog = None
            self.say("Phone found: carrying on.")

    def _flash_done(self, plan) -> None:
        self._note_recovery(plan)
        label, _bar, stop, what = self._active
        self.writing = False
        self.unfinished_rom = None
        self.flashed_path = str(getattr(plan, "rom_path", "") or "")
        self._set_busy(False)
        self.notifier.tell(f"{what}: " + tr("done"), tr("The phone is rebooting.") if plan.options.reboot_after else "")
        stop.setEnabled(False)
        label.setText(f"Done: {what.lower()} complete")
        self.finish_bar(_bar)
        self.say(f"Done: {what} complete.")
        self._guide_goes_on(plan.device.get("serial", "") if isinstance(getattr(plan, "device", None), dict) else "",
                            getattr(plan, "rom_path", ""))
        text = (f"{what} complete. The phone is rebooting." if plan.options.reboot_after
                else f"{what} complete. The phone is still in the bootloader.")
        hint = rootmod.reroot_hint(plan, rootmod.load_saved()) if getattr(plan, "steps", None) else ""
        if hint:
            text += "\n\n" + hint
            if getattr(plan, "rom_path", ""):
                self.root_tab.offer_rom(plan.rom_path)
        QMessageBox.information(self, what, text)

    def _guide_goes_on(self, serial: str, rom_path) -> None:
        """Something was written: when that phone is being updated, its page shows what's next."""
        guide.flashed(serial, rom_path or "")
        if guide.load(serial) is not None:
            self.guide_page.refresh()
            self.tabs.setCurrentWidget(self.guide_page)

    def _note_recovery(self, plan) -> None:
        """Keep "this phone has AERA" right: set when a custom recovery was written, cleared when the
        ROM's own recovery was."""
        device = getattr(plan, "device", None)
        serial = device.get("serial", "") if isinstance(device, dict) else getattr(device, "serial", "") or ""
        serial = serial or (self.session.serial if self.session else "")
        if not serial:
            d = self.selected_device()
            serial = d.serial if d is not None else ""
        for st in getattr(plan, "steps", []):
            if st.partition == "recovery" and st.status == "done":
                if st.source == "file" and getattr(self.image_tab, "custom_loaded", False):
                    customrec.remember(serial)
                elif st.source == "rom":
                    customrec.forget(serial)

    def _flash_failed(self, exc: BaseException) -> None:
        label, _bar, stop, what = self._active
        self.writing = False
        self.unfinished_rom = self._rom_of(getattr(self, "flash_journal", ""))
        self._set_busy(False)
        self.notifier.tell(f"{what}: " + tr("stopped"), str(exc), good=False)
        stop.setEnabled(False)
        label.setText(f"{what} stopped")
        self.say(str(exc))
        journal = getattr(self, "flash_journal", "")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(f"{what} stopped")
        if journal:
            box.setText(f"{exc}\n\n" + tr("Fix the cause, then resume: finished steps are skipped.")
                        + f"\n(opx flash --resume \"{journal}\")")
        else:
            self._show_banner("", "info")
            box.setText(f"{exc}\n\n" + tr("Fix the cause, then start it again: a zip already made, or already on "
                                           "the phone, isn't made or copied again."))
        resume = box.addButton(tr("Resume now"), QMessageBox.ButtonRole.AcceptRole) if journal else None
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if resume is not None and box.clickedButton() is resume:
            self.resume_flash(Path(journal))

    @staticmethod
    def _rom_of(journal) -> Path | None:
        """The ROM a stopped flash continues from."""
        try:
            path = fl.load_journal(Path(journal)).rom_path if journal else ""
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return Path(path) if path else None

    # --- signal / region tab ------------------------------------------------

    def _build_signal_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "Lost mobile signal after an update on a converted phone? The update probably replaced the region "
            "files. This writes your phone's <b>own</b> oplusstanvbk and my_region back from a verified backup of "
            "this same phone. Nothing else is touched."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        box = QGroupBox(tr("Backup to restore from"))
        b_layout = QVBoxLayout(box)
        row = QHBoxLayout()
        self.sig_backup_edit = QLineEdit()
        self.sig_backup_edit.setPlaceholderText("A Critical or Full backup of this phone")
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._choose_signal_backup)
        row.addWidget(self.sig_backup_edit, 1)
        row.addWidget(browse)
        b_layout.addLayout(row)
        self.sig_table = make_table(["File", "Size", "Type", "Backup hash"], stretch=0)
        self.sig_table.setMaximumHeight(140)
        b_layout.addWidget(self.sig_table)
        self.sig_fastbootd = QCheckBox(tr("Allow fastbootd (needed for my_region, which lives inside super)"))
        self.sig_fastbootd.setChecked(True)
        b_layout.addWidget(self.sig_fastbootd)
        layout.addWidget(box)

        layout.addWidget(QLabel(tr("What will happen:")))
        self.sig_preview = QPlainTextEdit()
        self.sig_preview.setReadOnly(True)
        layout.addWidget(self.sig_preview, 1)

        act = QHBoxLayout()
        act.addWidget(QLabel(tr("Type RESTORE:")))
        self.sig_confirm = QLineEdit()
        self.sig_confirm.setMaximumWidth(160)
        act.addWidget(self.sig_confirm)
        self.restore_btn = QPushButton(tr("Restore signal files"))
        self.restore_btn.setObjectName("primary")
        self.restore_btn.setEnabled(False)
        self.restore_btn.clicked.connect(self.start_restore)
        self.stop_restore_btn = QPushButton(tr("Stop after this step"))
        self.stop_restore_btn.setEnabled(False)
        self.stop_restore_btn.clicked.connect(self._stop_flash)
        act.addWidget(self.restore_btn)
        act.addWidget(self.stop_restore_btn)
        act.addStretch(1)
        layout.addLayout(act)
        self.sig_label = QLabel("")
        self.sig_label.hide()
        self.sig_bar = QProgressBar()
        self.sig_bar.setFormat("Restoring  %p%")
        self.sig_bar.hide()
        layout.addWidget(self.sig_label)
        layout.addWidget(self.sig_bar)

        self.sig_plan = None
        self._sig_device = None
        self._sig_hash_cache: dict[tuple[str, str], bool] = {}
        self.sig_backup_edit.textChanged.connect(self.refresh_signal)
        self.sig_fastbootd.toggled.connect(self.refresh_signal)
        self.sig_confirm.textChanged.connect(self.refresh_signal)
        return tab

    def _choose_signal_backup(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a backup of this phone", self.out_edit.text())
        if folder:
            self.sig_backup_edit.setText(folder)

    def _signal_device(self):
        if self.session is None or not self.session.access.usable:
            return None
        if self._sig_device is None or self._sig_device_serial != self.session.serial:
            self._sig_device = pn.device_from_session(self.session)
            self._sig_device_serial = self.session.serial
        return self._sig_device

    def refresh_signal(self) -> None:
        folder = self.sig_backup_edit.text().strip()
        profile = self.session.profile if self.session else None
        rows = []
        names = []
        if folder and profile:
            for name in profile.conditional:
                images = fl.backup_images(folder, name)
                if images:
                    names.append(name)
                for full, (path, sha, src) in sorted(images.items()):
                    key = (str(path), sha)
                    if key not in self._sig_hash_cache:
                        self._sig_hash_cache[key] = path.exists() and fl.sha256_file(path) == sha
                    rows.append((full, human(path.stat().st_size) if path.exists() else "missing",
                                 "logical" if src == "mapper" else "physical",
                                 "OK" if self._sig_hash_cache[key] else "MISMATCH"))
        self.sig_table.setRowCount(len(rows))
        for r, values in enumerate(rows):
            for c, v in enumerate(values):
                self.sig_table.setItem(r, c, QTableWidgetItem(v))

        device = self._signal_device()
        if device is None:
            self.sig_plan = None
            self.sig_preview.setPlainText("Connect the phone in Android with root access (see the Phone page).")
        elif not folder:
            self.sig_plan = None
            self.sig_preview.setPlainText("Choose the backup to restore from.")
        else:
            options = fl.FlashOptions(restore_from_backup=names, allow_fastbootd=self.sig_fastbootd.isChecked())
            self.sig_plan = fl.prepare_restore(device, Path(folder), options)
            lines = [f"{i:>2}. {st.label}" for i, st in enumerate(self.sig_plan.steps, 1)]
            if self.sig_plan.problems:
                lines += ["", "BLOCKED:"] + [f"  - {p}" for p in self.sig_plan.problems]
            else:
                lines += ["", "Ready. Type RESTORE to enable the button."]
            self.sig_preview.setPlainText("\n".join(lines))
        self._update_buttons()

    def start_restore(self) -> None:
        plan = self.sig_plan
        if not plan or not plan.ok or self.sig_confirm.text().strip() != "RESTORE" or self.session is None:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        work = Path(self.out_edit.text()).expanduser() / f"restore-{stamp}"
        work.mkdir(parents=True, exist_ok=True)
        self.flash_cancel = threading.Event()
        runner = fl.Runner(plan, None, self.session.profile, Tool("adb"), Tool("fastboot"),
                           work / "journal.json", work / "images", cancel=self.flash_cancel)
        self.sig_confirm.clear()
        self._launch(runner, work / "journal.json", self.sig_label, self.sig_bar, self.stop_restore_btn, "Restore")


def backup_line(e: dict) -> str:
    """What a backup's event says in the log and the terminal ("" = nothing)."""
    if e["type"] == "item_done":
        return f"{e['name']}: {e['status']} {e['error'] or ''}".strip()
    return e["message"] if e["type"] == "log" else ""


def flash_line(e: dict) -> str:
    """What a flash event says in the log and the terminal ("" for progress)."""
    t = e["type"]
    if t == "step_start":
        return f"[{e['index']}/{e['total']}] {e['label']}"
    if t == "step_done":
        return f"    {e['status']}: {e['detail']}"
    if t in ("log", "replug", "replug_done", "on_phone"):
        return e["message"]
    if t == "wait":
        return f"Waiting for the phone in {e['want']}" + (f" ({e['why']})" if e.get("why") else "") + "..."
    return ""


def run_rom_check(rom_path: str, backup: str, session: Session | None, serial: str = "",
                  android_props: dict[str, str] | None = None, where: str = "fastboot"):
    rom = open_rom(rom_path)
    if backup:
        device = pn.device_from_backup(Path(backup))
    elif session is not None and not pn.is_recovery(session.props):
        device = pn.device_for_session(session)  # without root: what Android reports
    elif serial and android_props:
        # in fastboot / recovery: what the phone reported the last time it was in Android
        device = pn.device_from_fastboot(serial, android_props, where)
    elif serial:
        # never seen in Android (or its Android doesn't start): known from what the bootloader /
        # recovery says; the installed build is then the user's to confirm
        device = pn.adopt_rom_profile(rom, pn.device_from_fastboot(serial, None, where, _phone_info(session, serial)))
    else:
        device = pn.no_device()
    return rom, device, pn.build_report(rom, device)


def _phone_info(session: Session | None, serial: str) -> dict[str, str]:
    """getvar-style facts for a phone in fastboot, or in a custom recovery (its board name)."""
    if session is not None:
        p = session.props
        board = next((p.get(k, "") for k in ("ro.product.vendor.device", "ro.build.product", "ro.product.device",
                                              "ro.product.odm.device") if p.get(k) and p.get(k) != "ossi"), "")
        slot = p.get("ro.boot.slot_suffix", "").lstrip("_")
        return {"product": board, "current-slot": slot}
    try:
        return support.fastboot_info(serial)
    except Exception:  # noqa: BLE001  shown as an unknown phone, which the check refuses
        return {}


def smoke_test_tools() -> bool:
    """The packaged app's own adb and fastboot install and start."""
    from opx.tools import find_tool, install_bundled_tools, tested_fastboot, user_tools_dir

    print("built-in platform-tools:", install_bundled_tools() or "MISSING", flush=True)
    current = Tool("fastboot", prefix=find_tool("fastboot"))
    tools = [Tool("adb"), current, tested_fastboot(current)]
    good = str(user_tools_dir()) in current.prefix[0]
    for t in tools:
        res = t.run("--version", timeout=60) if t is not None else None
        print(t.prefix if t else "no tested fastboot", (res.stdout or res.stderr).split("\n")[:2] if res else "", flush=True)
        good = good and res is not None and res.ok
    return good


def main() -> int:
    set_windows_app_id()  # must run before the first window is created
    scale = screen.apply_scale()  # and this before the application is
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("OPxFlasher")
    app.setDesktopFileName("opxflasher")
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    from opx import i18n

    i18n.load()
    win = MainWindow()
    theme.apply(app)  # after building the window: its widgets are styled once, not at every step
    if "--smoke-test" in sys.argv:
        # Used by CI on the packaged .exe / AppImage: the app, its data files and
        # icon load, without touching any phone.
        app.processEvents()
        ok = not app.windowIcon().isNull() and win.windowTitle().startswith("OPxFlasher") and theme.FONT in app.styleSheet()
        if getattr(sys, "frozen", False):
            ok = smoke_test_tools() and ok
        area = app.primaryScreen().availableGeometry()
        print(f"interface: {scale:.0%}, work area {area.width()} x {area.height()}, "
              f"Windows says {screen.windows_screen()}", flush=True)
        print("smoke test", "ok" if ok else "FAILED", flush=True)
        return 0 if ok else 1
    screen.place_window(win)
    win.placed = True
    win.show()
    QTimer.singleShot(0, win.start_up)  # once the window is on screen
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
