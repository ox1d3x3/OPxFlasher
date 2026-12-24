"""Check for update found one: what it is, how to build it, where to save it - then it downloads and builds by itself.

Three steps, back and forth. The answers can be saved as a profile for this phone (opx.romprofile), and then the next
update is Next, Next, Start cooking."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from opx import customrec, modemhold, romprofile, settings
from opx import hardware as hwm
from opx.gui import theme
from opx.gui.boxes import Dialog, KeepLogo, KeepModem, QCheckBox, QRadioButton
from opx.gui.catalog_page import default_download_dir, folder_problem
from opx.gui.downloads import WAITING, Download, release_needs_hardware
from opx.gui.shell import FlowLayout, Tile
from opx.i18n import tr
from opx.romprofile import RomProfile


def _text(words: str = "", tone: str = "") -> QLabel:
    label = QLabel(words)
    label.setWordWrap(True)
    if tone:
        theme.tone(label, tone)
    return label


class UpdateDialog(Dialog):
    """Accepted: the download is in the queue (`download`)."""

    def __init__(self, win, result, note: str = ""):
        super().__init__(win)
        self.win, self.result, self.release = win, result, result.update
        session = win.session
        self.serial, self.phone, self.props = session.serial, session.profile, session.props
        self.download: Download | None = None
        self.setWindowTitle(tr("Update available"))
        self.resize(640, 470)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.step_label = _text(tone="muted")
        layout.addWidget(self.step_label)
        self.head = _text()
        self.head.setObjectName("heading")
        layout.addWidget(self.head)
        self.steps = QStackedWidget()
        layout.addWidget(self.steps, 1)
        self.titles = [tr("A newer build for your phone"), tr("What should OPxFlasher make?"), tr("Ready to cook")]
        for page in (self._what_page(note), self._settings_page(), self._start_page()):
            self.steps.addWidget(page)

        row = QHBoxLayout()
        self.cancel_btn = QPushButton(tr("Not now"))
        self.cancel_btn.clicked.connect(self.reject)
        self.back_btn = QPushButton(tr("Previous"))
        self.back_btn.clicked.connect(self.previous)
        self.next_btn = QPushButton()
        self.next_btn.setObjectName("primary")
        self.next_btn.setDefault(True)
        self.next_btn.clicked.connect(self.next)
        for b in (self.cancel_btn, self.back_btn):
            b.setAutoDefault(False)
        row.addWidget(self.cancel_btn)
        row.addStretch(1)
        row.addWidget(self.back_btn)
        row.addWidget(self.next_btn)
        layout.addLayout(row)

        self.profile_name, saved = romprofile.for_phone(self.serial)
        self._fill_profiles()
        self.use(saved or self._defaults())
        self._show(0)

    # --- the steps ----------------------------------------------------------------------

    def _what_page(self, note: str) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        inst, rel = self.result.installed, self.release
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        for i, (name, value) in enumerate((
                (tr("Phone"), f"{inst.model} {inst.region_name}".strip()),
                (tr("Installed"), inst.display or inst.version_text), (tr("Update"), rel.version),
                (tr("Security patch"), rel.security_patch or "-"), (tr("Size"), rel.size_text))):
            grid.addWidget(_text(name, "muted"), i, 0)
            grid.addWidget(_text(f"<b>{value}</b>" if value == rel.version else value), i, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        words = tr("OPxFlasher downloads it from the official server and checks it against your phone. Nothing is "
                   "flashed until you say so.")
        if self.phone.cn_hardware_keep:
            words += " " + tr("China hardware keeps its own abl / engineering_cdt, which the phone's own updater would "
                              "replace: don't take this update there.")
        lay.addSpacing(6)
        lay.addWidget(_text(words))
        self.new_modem = modemhold.concerns_release(self.phone, rel)
        if self.new_modem:
            lay.addWidget(_text(tr("A developer reports a new region lock for China hardware in this build's modem. "
                                   "The next step lets you keep your own."), "warn"))
            lay.addWidget(_text(modemhold.kernel_note(self.phone), "muted"))
        if note:
            lay.addWidget(_text(note, "muted"))
        self.profile_line = _text(tone="info")
        lay.addWidget(self.profile_line)
        lay.addStretch(1)
        return page

    def _settings_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.profile_row = QWidget()
        row = QHBoxLayout(self.profile_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.profiles = QComboBox()
        self.profiles.activated.connect(self._profile_picked)
        self.delete_btn = QPushButton(tr("Delete"))
        self.delete_btn.setToolTip(tr("Delete this saved profile"))
        self.delete_btn.setAutoDefault(False)
        self.delete_btn.clicked.connect(self._delete_profile)
        row.addWidget(QLabel(tr("Saved profile:")))
        row.addWidget(self.profiles, 1)
        row.addWidget(self.delete_btn)
        lay.addWidget(self.profile_row)

        tiles = FlowLayout(spacing=10, cell=250)
        self.for_opx = Tile("folder", tr("OPxFlasher"), tr("An image folder, flashed from the PC"))
        self.for_recovery = Tile("zip", tr("Custom recovery"), tr("A zip for AERA, OrangeFox or TWRP"))
        for tile in (self.for_opx, self.for_recovery):
            tile.toggled.connect(self._refresh)
            tiles.addWidget(tile)
        lay.addLayout(tiles)
        self.nothing = _text(tr("Nothing is built: the official package itself is used."), "muted")
        lay.addWidget(self.nothing)
        self.keep_recovery = QCheckBox(tr("Keep my custom recovery"))
        self.keep_logo = KeepLogo()
        lay.addWidget(self.keep_recovery)
        lay.addWidget(self.keep_logo)

        self.hw_box = QWidget()
        hw = QVBoxLayout(self.hw_box)
        hw.setContentsMargins(0, 4, 0, 0)
        hw.addWidget(QLabel(tr("Your phone's hardware:")))
        self.hw_cn, self.hw_global = (QRadioButton(t) for t in hwm.choice_texts(self.phone))
        for b in (self.hw_cn, self.hw_global):
            b.toggled.connect(self._refresh)
            hw.addWidget(b)
        self.hw_note = _text(tone="warn")
        hw.addWidget(self.hw_note)
        self.needs_hardware = release_needs_hardware(self.release)
        self.hw_box.setVisible(self.needs_hardware)
        lay.addWidget(self.hw_box)
        self.keep_modem = KeepModem()
        self.keep_modem.toggled.connect(self._refresh)
        self.modem_note = _text(tone="warn")
        lay.addWidget(self.keep_modem)
        lay.addWidget(self.modem_note)
        lay.addStretch(1)
        return page

    def _start_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.summary = _text()
        lay.addWidget(self.summary)
        row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.textChanged.connect(self._refresh)
        browse = QPushButton(tr("Browse..."))
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        row.addWidget(QLabel(tr("Save to:")))
        row.addWidget(self.folder_edit, 1)
        row.addWidget(browse)
        lay.addLayout(row)
        self.remember = QCheckBox(tr("Save these settings for this phone, and use them for its next update"))
        self.remember.setChecked(True)
        self.remember.toggled.connect(self._refresh)
        lay.addWidget(self.remember)
        name = QHBoxLayout()
        self.name_label = QLabel(tr("Profile name:"))
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(romprofile.NAME_MAX)
        self.name_edit.textChanged.connect(self._refresh)
        name.addWidget(self.name_label)
        name.addWidget(self.name_edit, 1)
        lay.addLayout(name)
        self.problem = _text(tone="bad")
        self.problem.hide()
        lay.addWidget(self.problem)
        lay.addWidget(_text(tr("It runs in the background: the button at the top right shows how far it is. When it's "
                               "ready, press Check and install there."), "muted"))
        lay.addStretch(1)
        return page

    def _show(self, step: int) -> None:
        self.steps.setCurrentIndex(step)
        self.step_label.setText(tr("Step") + f" {step + 1} " + tr("of") + f" {self.steps.count()}")
        self.head.setText(self.titles[step])
        self.back_btn.setVisible(step > 0)
        self.next_btn.setText((tr("Download and install..."), tr("Next"), tr("Start cooking"))[step])
        self.problem.hide()
        self._refresh()
        self.next_btn.setFocus()

    def next(self) -> None:
        if self.steps.currentIndex() < self.steps.count() - 1:
            self._show(self.steps.currentIndex() + 1)
        else:
            self.start()

    def previous(self) -> None:
        self._show(max(0, self.steps.currentIndex() - 1))

    # --- the settings ---------------------------------------------------------------------

    def _defaults(self) -> RomProfile:
        recovery = bool(customrec.installed(self.serial))
        return RomProfile(make_zip=recovery, keep_recovery=recovery, keep_logo=bool(settings.get("keep_logo", False)),
                          folder=settings.get("download_folder") or str(default_download_dir()))

    def use(self, p: RomProfile) -> None:
        self.for_opx.setChecked(p.make_folder)
        self.for_recovery.setChecked(p.make_zip)
        self.keep_recovery.setChecked(p.keep_recovery)
        self.keep_logo.setChecked(p.keep_logo)
        self.folder_edit.setText(p.folder or settings.get("download_folder") or str(default_download_dir()))
        # what the owner set on the Phone page wins over a profile, which may be another phone's
        code = hwm.get(self.serial)
        model = self.result.installed.model
        fixed = "cn" if self.phone.region_of(model) == "China" else hwm.flash_mode(code)
        wanted = fixed or p.hardware or hwm.flash_mode(hwm.model_hint(model))
        for b, mode in ((self.hw_cn, "cn"), (self.hw_global, "global")):
            b.setAutoExclusive(False)
            b.setChecked(wanted == mode)
            b.setAutoExclusive(True)
            b.setEnabled(not fixed)
            b.setToolTip(tr("Known from the phone's model, or set on the Phone page (Hardware): change it there if it's wrong")
                         if fixed else "")
        self.name_edit.setText(self.profile_name or f"{self.phone.name} {self.result.installed.region_name}".strip())
        self._refresh()

    def chosen(self) -> RomProfile:
        zip_too = self.for_recovery.isChecked()
        return RomProfile(self.for_opx.isChecked(), zip_too, self._hardware(), zip_too and self.keep_recovery.isChecked(),
                          zip_too and self.keep_logo.isChecked(), self.folder_edit.text().strip())

    def _modem_stays(self) -> bool:
        return self.keep_modem.choice is not None and self.keep_modem.isChecked()

    def _hardware(self) -> str:
        if not self.needs_hardware:
            return ""
        return "cn" if self.hw_cn.isChecked() else "global" if self.hw_global.isChecked() else ""

    def _fill_profiles(self) -> None:
        names = romprofile.names()
        self.profiles.clear()
        self.profiles.addItem(tr("None"), "")
        for n in names:
            self.profiles.addItem(n, n)
        self.profiles.setCurrentIndex(max(0, self.profiles.findData(self.profile_name)))
        self.profile_row.setVisible(bool(names))
        self.delete_btn.setEnabled(bool(self.profile_name))
        self.profile_line.setText(tr("Your saved profile is used:") + f" {self.profile_name}" if self.profile_name else "")
        self.profile_line.setVisible(bool(self.profile_name))

    def _profile_picked(self, _index: int = 0) -> None:
        self.profile_name = self.profiles.currentData()
        self._fill_profiles()
        self.use(romprofile.get(self.profile_name) or self._defaults())

    def _delete_profile(self) -> None:
        if not self.profile_name:
            return
        if QMessageBox.question(self, tr("Delete"), tr("Delete this saved profile?") + f"\n\n{self.profile_name}") \
                != QMessageBox.StandardButton.Yes:
            return
        romprofile.delete(self.profile_name)
        self.profile_name = ""  # what it had chosen stays on the page
        self._fill_profiles()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Save ROMs in"), self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    def _refresh(self, *_args) -> None:
        if not hasattr(self, "next_btn"):
            return  # still being built
        zip_too, folder_too = self.for_recovery.isChecked(), self.for_opx.isChecked()
        self.nothing.setVisible(not (zip_too or folder_too))
        self.keep_recovery.setVisible(zip_too)
        self.keep_logo.setVisible(zip_too)
        hardware = self._hardware()
        if hardware == "cn":
            note = " ".join(x for x in (tr("The phone's own abl and engineering_cdt stay: this ROM's own break fastboot "
                                           "on China hardware."), self.phone.cn_hardware_note) if x)
        else:
            note = "" if hardware else tr("Choose one: this ROM is flashed differently on China hardware.")
        self.hw_note.setText(note)
        self.hw_note.setVisible(bool(note))
        hold = None
        if self.new_modem and hardware == "cn":
            hold = modemhold.choice(self.phone, self.result.installed.display, self.serial, self.release.model)
            self.modem_note.setText(hold.text if zip_too else tr("The image folder holds the ROM's modem too: the flash "
                                                                 "window asks which one goes on the phone."))
        self.modem_note.setVisible(hold is not None)
        self.keep_modem.offer(hold if zip_too else None)
        for w in (self.name_label, self.name_edit):
            w.setEnabled(self.remember.isChecked())

        make = [t for on, t in ((folder_too, tr("an image folder for OPxFlasher")),
                                (zip_too, tr("a zip for the custom recovery"))) if on]
        keep = [t for on, t in ((zip_too and self.keep_recovery.isChecked(), tr("custom recovery")),
                                (zip_too and self.keep_logo.isChecked(), tr("boot logo")),
                                (zip_too and self._modem_stays(), tr("modem")),
                                (hardware == "cn", "abl, engineering_cdt")) if on]
        lines = [f"<b>{self.release.version}</b>, {self.release.size_text}",
                 tr("Makes:") + " " + (", ".join(make) or tr("nothing, it's only downloaded"))]
        if hardware:
            lines.append(tr("For:") + " " + (tr("China hardware") if hardware == "cn" else tr("Global hardware")))
        if keep:
            lines.append(tr("Stays on the phone:") + " " + ", ".join(keep))
        if hold is not None and zip_too and not self._modem_stays():
            lines.append(tr("The zip writes this ROM's modem, with the new region lock."))
        self.summary.setText("<br>".join(lines))

        step = self.steps.currentIndex()
        ready = not self.needs_hardware or bool(hardware)
        if step == 2:
            ready = ready and bool(self.folder_edit.text().strip()) and (
                not self.remember.isChecked() or bool(romprofile.clean_name(self.name_edit.text())))
        self.next_btn.setEnabled(step == 0 or ready)

    # --- go ---------------------------------------------------------------------------------

    def _stop(self, why: str) -> None:
        self.problem.setText(why)
        self.problem.show()

    def start(self) -> None:
        self.problem.hide()
        p, manager = self.chosen(), self.win.downloads
        folder = Path(p.folder).expanduser()
        old = manager.find(self.release, folder)
        if old is not None and (old.running or old.state == WAITING):
            self._stop(tr("This build is downloading already, with other settings. Cancel it there first (the button at "
                          "the top right), or wait for it."))
            return
        why, certain = folder_problem(folder, self.release, p.make_folder + p.make_zip)
        if why and certain:
            self._stop(why)
            return
        if why and QMessageBox.question(
                self, self.windowTitle(), why + "\n\n" + tr("Start anyway?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        try:
            if self.remember.isChecked():
                romprofile.save(self.name_edit.text(), p, self.serial)
            settings.put("download_folder", str(folder))
            if p.make_zip:
                settings.put("keep_logo", p.keep_logo)  # the flash window starts with the same choice
            if p.hardware and not hwm.get(self.serial):
                hwm.put(self.serial, "cn" if p.hardware == "cn" else "glo")
        except OSError as e:
            self._stop(tr("Couldn't save the settings:") + f" {e}")
            return
        self.download = manager.add(Download(
            self.release, folder, make_folder=p.make_folder, make_zip=p.make_zip,
            hardware=p.hardware if p.make_zip else "", keep_recovery=p.keep_recovery, keep_logo=p.keep_logo,
            keep_modem=p.make_zip and self._modem_stays(), android=self.props.get("ro.build.version.release", ""), build=self.props.get("ro.build.id", ""),
            is_update=True))
        self.accept()
