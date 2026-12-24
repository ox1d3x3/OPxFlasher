"""ROMs > Build a full ROM...: say what a ROM is, then make a recovery zip (OrangeFox / TWRP / AERA) and/or an image
folder from it. Building runs in the background (downloads.py)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from opx import convert as cv
from opx import modemhold
from opx.gui import theme
from opx.gui.boxes import KeepLogo, KeepModem, QCheckBox, QRadioButton
from opx.gui.downloads import DONE, FAILED, WAITING, Build, progress_text
from opx.gui.shell import FlowLayout, Tile, action_bar, breakable
from opx.gui.terminal import mono_font
from opx.hardware import choice_texts
from opx.i18n import tr
from opx.rom import detect


class BuildPage(QWidget):
    use = Signal(object)  # a finished Build: check it against the phone

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.manager = win.downloads
        self.rom_path: Path | None = None
        self.detection: detect.Detection | None = None
        self.job: Build | None = None
        self.reading = 0  # the number of the newest look at a ROM; older answers are ignored

        layout = form = QVBoxLayout(self)
        layout.setSpacing(8)
        top = QHBoxLayout()
        self.name = QLabel()
        self.name.setObjectName("heading")
        self.name.setWordWrap(True)
        self.back_btn = QPushButton("‹ " + tr("ROMs"))
        self.back_btn.setObjectName("link")
        top.addWidget(self.name, 1)
        top.addWidget(self.back_btn)
        layout.addLayout(top)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setFont(mono_font())
        self.report.setStyleSheet(f'font-family: "{mono_font().family()}"; font-size: 9pt')
        self.report.setFixedHeight(130)
        form.addWidget(self.report)

        make = QGroupBox(tr("What to build"))
        tiles = FlowLayout(spacing=10, cell=260)
        make.setLayout(tiles)
        tiles.setContentsMargins(8, 8, 8, 8)
        self.want_folder = Tile("folder", tr("Image folder"), tr("To check and flash from OPxFlasher. Holds the whole ROM."))
        self.want_folder.setChecked(True)
        self.want_zip = Tile("zip", tr("Recovery zip"),
                             tr("To install in AERA, OrangeFox or TWRP. Checks the phone, the variant and the version "
                                "before it writes."))
        for tile in (self.want_folder, self.want_zip):
            tile.toggled.connect(self._update_buttons)
            tiles.addWidget(tile)
        form.addWidget(make)

        # recovery zip options
        self.zip_box = QGroupBox(tr("What stays on your phone (recovery zip)"))
        keep = QVBoxLayout(self.zip_box)
        self.keep_recovery = QCheckBox(tr("Keep my custom recovery (leave the ROM's recovery out)"))
        self.keep_recovery.setToolTip(tr("AERA, OrangeFox or TWRP stays on the phone after flashing the zip."))
        self.keep_logo = KeepLogo()
        self.ready = QCheckBox(tr("Convert ready: pack my phone's network files from my backup (change region "
                                  "in recovery with one flash)"))
        self.ready.setToolTip(tr("For changing region (e.g. China to Global) from a custom recovery. The zip "
                                 "carries this phone's own oplusstanvbk / my_region from your backup, only "
                                 "installs on this phone (serial number), and formats data at the end."))
        ready_row = QHBoxLayout()
        ready_row.addSpacing(24)
        ready_row.addWidget(QLabel(tr("Backup:")))
        self.ready_edit = QLineEdit()
        self.ready_edit.setPlaceholderText(tr("Network essentials or Critical backup of the phone"))
        ready_row.addWidget(self.ready_edit, 1)
        self.ready_browse = QPushButton(tr("Browse..."))
        self.ready_browse.clicked.connect(self._browse_ready)
        ready_row.addWidget(self.ready_browse)
        for box in (self.keep_recovery, self.keep_logo, self.ready):
            keep.addWidget(box)
        for box in (self.keep_recovery, self.ready):
            box.toggled.connect(self._ready_toggled)
        keep.addLayout(ready_row)
        note = QLabel(tr("Your data and your phone's own network files stay too, unless the ROM's vbmeta checks them."))
        note.setWordWrap(True)
        theme.tone(note, "muted")
        keep.addWidget(note)
        form.addWidget(self.zip_box)
        self.ready_edit.textChanged.connect(self._update_buttons)

        self.installed = self.serial = ""
        # Android 17 zips for the OnePlus 13: China hardware keeps its 16 abl / engineering_cdt
        self.hw_box = QGroupBox(tr("Your phone's hardware"))
        theme.tone(self.hw_box, "warn")
        hw = QVBoxLayout(self.hw_box)
        self.hw_label = QLabel(tr("Recovery zip for which hardware? China hardware (also when it was converted) "
                                  "keeps its Android 16 abl and engineering_cdt: this ROM's own break "
                                  "fastboot on it."))
        self.hw_label.setWordWrap(True)
        theme.tone(self.hw_label, "warn")
        self.hw_cn, self.hw_global = QRadioButton(tr("China hardware")), QRadioButton(tr("Global hardware"))
        for w in (self.hw_label, self.hw_cn, self.hw_global):
            hw.addWidget(w)
        self.keep_modem = KeepModem()
        self.modem_note = QLabel()
        self.modem_note.setWordWrap(True)
        theme.tone(self.modem_note, "warn")
        hw.addWidget(self.keep_modem)
        hw.addWidget(self.modem_note)
        for b in (self.hw_cn, self.hw_global):
            b.toggled.connect(self._update_buttons)
        self.hw_box.hide()
        form.addWidget(self.hw_box)
        out_row = QHBoxLayout()
        out_row.addWidget(QLabel(tr("Save in:")))
        self.out_edit = QLineEdit()
        out_row.addWidget(self.out_edit, 1)
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse)
        out_row.addWidget(browse)
        layout.addLayout(out_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.convert_btn = QPushButton(tr("Build"))
        self.convert_btn.setObjectName("primary")
        self.convert_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton(tr("Stop"))
        self.stop_btn.clicked.connect(self.stop)
        self.use_btn = QPushButton(tr("Use this ROM"))
        self.use_btn.setObjectName("primary")
        self.use_btn.setToolTip(tr("Checks it against your phone. Nothing is flashed before you confirm it."))
        self.use_btn.clicked.connect(lambda: self.use.emit(self.job))
        self.open_btn = QPushButton(tr("Open folder"))
        self.open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.job.folder))))
        self.footer = action_bar(self.use_btn, self.convert_btn, self.stop_btn, self.open_btn)
        layout.addStretch(1)
        self.manager.changed.connect(self._changed)
        self._update_buttons()

    # --- which ROM ------------------------------------------------------------------

    def open(self, rom_path: str, hardware: str = "", installed: str = "", serial: str = "") -> None:
        """This ROM; with the build that's running or done for it, if there is one."""
        self.installed, self.serial = installed, serial  # the phone's build, for keeping its modem
        path = Path(rom_path)
        same = path == self.rom_path and self.detection is not None
        self.rom_path = path
        self.name.setText(breakable(path.name))
        self.job = next((i for i in reversed(self.manager.items) if isinstance(i, Build) and i.rom.path == path), None)
        self.keep_logo.restore()
        if not same:
            self.want_folder.setChecked(True)
            for box in (self.want_zip, self.keep_recovery, self.ready):
                box.setChecked(False)
            self.ready_edit.clear()
            for b in (self.hw_cn, self.hw_global):
                b.setAutoExclusive(False)
                b.setChecked(b is (self.hw_cn if hardware == "cn" else self.hw_global if hardware == "global" else None))
                b.setAutoExclusive(True)
            self.out_edit.setText(str(path.parent))
        self.detection = None
        self.status.setText("")
        self.report.setPlainText(tr("Reading the ROM..."))
        self.reading += 1
        n = self.reading

        def look():
            try:
                return n, detect.detect(path)
            except Exception as e:  # noqa: BLE001 - shown on the page
                return n, e

        self.win._dialog_job(look, self._detected, self._broke)
        self._update_buttons()

    def _broke(self, exc: BaseException) -> None:
        self._detected((self.reading, exc))

    def _detected(self, answer) -> None:
        n, d = answer
        if n != self.reading:
            return
        if isinstance(d, BaseException):
            self.report.setPlainText(str(d))
            self.win.say(f"Convert: {d}")
            self._update_buttons()
            return
        self.detection = d
        self.report.setPlainText("\n".join(d.lines()))
        ok, why = d.convertible
        if not ok:
            self.status.setText(why)
        self.win.say(f"Convert: {d.label or 'not a ROM'}" + (f" for {d.product}" if d.product else ""))
        self._update_buttons()

    @property
    def zip_possible(self) -> bool:
        """A recovery can only check a ROM that says which phone it's for and how new it is."""
        d = self.detection
        return bool(d is not None and d.device and d.product and (d.built or d.security_patch))

    # --- conversion -------------------------------------------------------------------

    def _browse_ready(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Your backup of this phone"), self.ready_edit.text())
        if folder:
            self.ready_edit.setText(folder)

    def _ready_toggled(self, *_a) -> None:
        if self.ready.isChecked():  # a convert ready zip is for one phone: made on its own
            self.want_zip.setChecked(True)
            self.want_folder.setChecked(False)
        self._update_buttons()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Save the full ROM in"), self.out_edit.text())
        if folder:
            self.out_edit.setText(folder)

    def start(self) -> None:
        d = self.detection
        if d is None or not d.convertible[0] or self.busy:
            return
        if not self.out_edit.text().strip():
            self.status.setText(tr("Choose where to save it."))
            return
        out = Path(self.out_edit.text().strip())
        make_zip, make_folder = self.want_zip.isChecked(), self.want_folder.isChecked()
        ready = Path(self.ready_edit.text().strip()) if self.ready.isChecked() and make_zip else None
        keep_rec = self.keep_recovery.isChecked() and make_zip
        keep_logo = self.keep_logo.isChecked() and make_zip
        keep_modem = make_zip and self.keep_modem.choice is not None and self.keep_modem.isChecked()
        if self.ready.isChecked() and not self.ready_edit.text().strip():
            self.status.setText(tr("Choose the backup of this phone for the convert ready zip."))
            return
        hardware = "cn" if self.hw_cn.isChecked() else "global" if self.hw_global.isChecked() else ""
        if make_zip and not hardware and ready is None and cv.hardware_needed(d.rom):
            self.status.setText(tr("Choose China or Global hardware for the recovery zip."))
            return
        replace = ready is not None  # a convert ready zip carries backup files: always made fresh
        old = tuple(out.glob("*-ready-*.zip")) if replace else ()
        have = {} if replace else cv.existing_outputs(d.rom, out, make_zip, make_folder, keep_rec, hardware, keep_logo,
                                                            keep_modem)
        if have:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle(tr("Already converted"))
            box.setText(", ".join(p.name for p in have.values()) + " "
                        + tr("already exists in that folder. Verify it and use it, or make it again?"))
            use = box.addButton(tr("Verify and use"), QMessageBox.ButtonRole.AcceptRole)
            again = box.addButton(tr("Replace"), QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(use)
            box.exec()
            if box.clickedButton() is again:
                replace, old = True, tuple(have.values())
            elif box.clickedButton() is not use:
                return
        self.job, before = Build(d.rom, out, {}, replaces=old, fresh=replace), self.job
        rom = self.win.unfinished_rom
        if rom is not None and self.job.touches(rom):
            if QMessageBox.question(
                    self, tr("A stopped flash needs these files"),
                    tr("A flash from this ROM stopped before it was finished, and resuming it needs these files. "
                       "If you replace them now, you can't resume it until they're built again. Replace them?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                self.job = before
                return
            self.win.unfinished_rom = None
        if before in self.manager.items:
            self.manager.remove(before)  # an earlier build of this ROM: off the list, its files stay
        options = {"make_zip": make_zip, "make_folder": make_folder, "keep_recovery_zip": keep_rec,
                   "keep_splash": keep_logo, "keep_modem": keep_modem, "hardware": hardware}
        if ready is not None:
            options["ready_backup"] = ready
        self.status.setText("")
        self.job.options = options
        self.manager.start(self.job)
        self._update_buttons()

    def stop(self) -> None:
        if self.job is not None:
            self.manager.remove(self.job)
            self._update_buttons()

    def show_job(self, job: Build) -> None:
        self.open(str(job.rom.path))

    def _changed(self, item) -> None:
        if item is not None and item is self.job:
            if item.state == DONE and self.isVisible() and self.win.isActiveWindow():
                item.seen = True  # you're looking at it: the button needn't say it
            self._update_buttons()

    @property
    def busy(self) -> bool:
        return self.job is not None and (self.job.running or (self.job.state == WAITING
                                                              and self.job in self.manager.items))

    @property
    def made(self) -> dict[str, Path]:
        return self.job.converted if self.job is not None and self.job.state == DONE else {}

    def _show_job(self) -> None:
        job = self.job
        self.progress.setVisible(job is not None and job.running)
        if job is None:
            return
        if job.running:
            self.progress.setValue(int(job.fraction * 1000))
            self.progress.setFormat(progress_text(job))
            text = tr("Stopping...") if job.cancel.is_set() else (
                (job.note or tr("Building the full ROM...")) + "\n"
                + tr("Go on using OPxFlasher: it's in Activity, at the top right."))
        elif self.busy:
            text = (tr("Waits: it replaces files that a flash may still need.") if self.manager.held(job)
                    else tr("Waiting for the job before it..."))
        elif job.state == DONE:
            lines = [tr("Done.")]
            if "zip" in self.made:
                lines.append(f"Recovery zip: {self.made['zip'].name} - copy it to the phone and flash it in OrangeFox, "
                             "TWRP or AERA.")
            if "folder" in self.made:
                lines.append(f"Image folder: {self.made['folder'].name} - flash it with OPxFlasher.")
            text = "\n".join(lines)
        else:
            text = job.note or tr("Stopped.")
        self.status.setText(breakable(text))
        theme.tone(self.status, "bad" if job.state == FAILED else "")

    def _update_buttons(self) -> None:
        ok = self.detection is not None and self.detection.convertible[0]
        busy = self.busy
        if ok and not self.zip_possible and self.want_zip.isChecked():
            self.want_zip.setChecked(False)
            self.want_folder.setChecked(True)
        self.want_zip.setToolTip("" if not ok or self.zip_possible else tr(
            "This ROM doesn't say which phone it's for or how new it is, so a recovery couldn't check it: only an "
            "image folder can be made."))
        chosen = self.want_zip.isChecked() or self.want_folder.isChecked()
        self.convert_btn.setVisible(not busy)
        self.convert_btn.setEnabled(ok and chosen)
        self.stop_btn.setVisible(busy)
        self.stop_btn.setEnabled(busy and not self.job.cancel.is_set())
        self.use_btn.setVisible(bool(self.made))
        self.open_btn.setVisible(bool(self.made))
        self.convert_btn.setText(tr("Build again") if self.made else tr("Build"))
        theme.role(self.convert_btn, "" if self.made else "primary")  # one main button at a time
        self.want_folder.setEnabled(ok and not busy and not self.ready.isChecked())
        self.want_zip.setEnabled(ok and not busy and self.zip_possible)
        # the zip options only mean something with a zip; a convert ready zip is made on its own
        zip_on = self.want_zip.isChecked()
        for w in (self.keep_recovery, self.keep_logo, self.ready, self.ready_edit, self.ready_browse):
            w.setEnabled(ok and zip_on and not busy)
        self.zip_box.setVisible(zip_on)
        asks = bool(ok and zip_on and cv.hardware_needed(self.detection.rom))
        self.hw_box.setVisible(asks)
        if asks:
            for b, words in zip((self.hw_cn, self.hw_global), choice_texts(cv.phone_profile(self.detection.rom)), strict=True):
                b.setText(words)
        hold = None
        if asks and self.hw_cn.isChecked() and not self.ready.isChecked():
            rom, prof = self.detection.rom, cv.phone_profile(self.detection.rom)
            if modemhold.concerns_rom(prof, rom):
                hold = modemhold.choice(prof, self.installed, self.serial, rom.product)
                self.modem_note.setText(hold.text)
        self.keep_modem.offer(hold)
        self.modem_note.setVisible(hold is not None)
        self.hw_box.setEnabled(not busy)
        self.out_edit.setEnabled(not busy)
        self._show_job()
