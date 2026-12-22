"""ROM check > Convert to full ROM...: detect what a ROM is, then make a recovery
zip (OrangeFox / TWRP / AERA) and/or an image folder from it."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from opx import convert as cv
from opx.gui import theme
from opx.gui.boxes import Dialog, QCheckBox, QRadioButton
from opx.i18n import tr
from opx.rom import detect


class ConvertDialog(Dialog):
    """`run_job(fn, done, failed, event=None)` as in CatalogDialog. After a
    conversion, `made` holds {"zip": path, "folder": path} for what was written."""

    def __init__(self, parent, run_job, rom_path: str):
        super().__init__(parent)
        self.setWindowTitle(tr("Convert to full ROM"))
        self.resize(760, 480)
        self.run_job = run_job
        self.rom_path = Path(rom_path)
        self.detection: detect.Detection | None = None
        self.made: dict[str, Path] = {}
        self.cancel = threading.Event()
        self.busy = False

        layout = QVBoxLayout(self)
        intro = QLabel(tr("Makes a full ROM that installs from a custom recovery (OrangeFox, TWRP, AERA) "
                          "or from OPxFlasher, keeping your data. The recovery zip checks the phone, the "
                          "variant and that the ROM isn't older than what's installed before it writes anything."))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.report.setFont(mono)
        self.report.setPlainText(f"Looking at {self.rom_path.name}...")
        layout.addWidget(self.report, 1)

        self.want_folder = QCheckBox(tr("OPxFlasher image folder (check and flash it from OPxFlasher)"))
        self.want_folder.setChecked(True)
        self.want_zip = QCheckBox(tr("Also a recovery zip for OrangeFox / TWRP / AERA"))
        for box in (self.want_folder, self.want_zip):
            box.toggled.connect(self._update_buttons)
            layout.addWidget(box)

        # recovery zip options
        self.keep_recovery = QCheckBox(tr("Keep my custom recovery (leave the ROM's recovery out of the zip)"))
        self.keep_recovery.setToolTip(tr("AERA, OrangeFox or TWRP stays on the phone after flashing the zip."))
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
        for box in (self.keep_recovery, self.ready):
            box.toggled.connect(self._ready_toggled)
            layout.addWidget(box)
        layout.addLayout(ready_row)
        self.ready_edit.textChanged.connect(self._update_buttons)

        # Android 17 zips for the OnePlus 13: China hardware keeps its 16 abl / engineering_cdt
        self.hw_label = QLabel(tr("Recovery zip for which hardware? China hardware (PJZ110, also converted to "
                                  "Global) keeps its Android 16 abl and engineering_cdt: this ROM's own break "
                                  "fastboot on it."))
        self.hw_label.setWordWrap(True)
        theme.tone(self.hw_label, "warn")
        self.hw_cn = QRadioButton(tr("China hardware (PJZ110, also converted to Global)"))
        self.hw_global = QRadioButton(tr("Global hardware (CPH2653 / CPH2655 / CPH2649 from the factory)"))
        for w in (self.hw_label, self.hw_cn, self.hw_global):
            layout.addWidget(w)
            w.hide()
        try:  # the hardware set for the phone that's connected, if any
            from opx import hardware as hwm

            mode = hwm.flash_mode(parent.current_hardware()) if hasattr(parent, "current_hardware") else ""
        except Exception:  # noqa: BLE001  a convenience only
            mode = ""
        if mode:
            (self.hw_cn if mode == "cn" else self.hw_global).setChecked(True)

        out_row = QHBoxLayout()
        out_row.addWidget(QLabel(tr("Save in:")))
        self.out_edit = QLineEdit(str(self.rom_path.parent))
        out_row.addWidget(self.out_edit, 1)
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse)
        out_row.addWidget(browse)
        layout.addLayout(out_row)

        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        row = QHBoxLayout()
        self.open_btn = QPushButton(tr("Open folder"))
        self.open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.out_edit.text())))
        self.open_btn.hide()
        self.use_btn = QPushButton(tr("Use in ROM check"))
        self.use_btn.setToolTip(tr("Check the converted ROM against the phone (and flash it from OPxFlasher)"))
        self.use_btn.clicked.connect(self.accept)
        self.use_btn.hide()
        self.convert_btn = QPushButton(tr("Convert"))
        self.convert_btn.setObjectName("primary")
        self.convert_btn.clicked.connect(self.start)
        self.close_btn = QPushButton(tr("Close"))
        self.close_btn.clicked.connect(self._close_or_cancel)
        row.addWidget(self.open_btn)
        row.addStretch(1)
        row.addWidget(self.use_btn)
        row.addWidget(self.convert_btn)
        row.addWidget(self.close_btn)
        layout.addLayout(row)

        self.busy = True
        self._update_buttons()
        self.run_job(lambda: detect.detect(self.rom_path), self._detected, self._failed)

    # --- detection ----------------------------------------------------------------

    def _detected(self, d: detect.Detection) -> None:
        self.busy = False
        self.detection = d
        self.report.setPlainText("\n".join(d.lines()))
        ok, why = d.convertible
        if ok and self.want_zip.isChecked():
            rom_ok = bool(d.device and d.product) and bool(d.built or d.security_patch)
            if not rom_ok:
                self.want_zip.setChecked(False)
                self.want_folder.setChecked(True)
                self.status.setText(tr("This ROM doesn't say which phone it's for or how new it is, so a "
                                       "recovery couldn't check it: only an image folder can be made."))
        if not ok:
            self.status.setText(why)
        self.log(f"Convert: {d.label or 'not a ROM'}" + (f" for {d.product}" if d.product else ""))
        self._update_buttons()

    def _failed(self, exc: BaseException) -> None:
        self.busy = False
        self.progress.hide()
        self.status.setText(str(exc))
        self.log(f"Convert: {exc}")
        self._update_buttons()

    def log(self, text: str) -> None:
        say = getattr(self.parent(), "say", None)
        if say:
            say(text)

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
        if d is None or not d.convertible[0]:
            return
        out = Path(self.out_edit.text().strip())
        make_zip, make_folder = self.want_zip.isChecked(), self.want_folder.isChecked()
        ready = Path(self.ready_edit.text().strip()) if self.ready.isChecked() and make_zip else None
        keep_rec = self.keep_recovery.isChecked() and make_zip
        if self.ready.isChecked() and not self.ready_edit.text().strip():
            self.status.setText(tr("Choose the backup of this phone for the convert ready zip."))
            return
        hardware = "cn" if self.hw_cn.isChecked() else "global" if self.hw_global.isChecked() else ""
        if make_zip and not hardware and ready is None and cv.hardware_needed(d.rom):
            self.status.setText(tr("Choose China or Global hardware for the recovery zip."))
            return
        replace = ready is not None  # a convert ready zip carries backup files: always made fresh
        have = {} if replace else cv.existing_outputs(d.rom, out, make_zip, make_folder, keep_rec, hardware)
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
                replace = True
            elif box.clickedButton() is not use:
                return
        self.cancel.clear()
        self.busy = True
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText(tr("Converting..."))
        self.log(f"Convert: {d.rom.path.name} -> {out}")
        self._update_buttons()
        rom = d.rom
        self.run_job(
            lambda emit=None: (cv.convert if replace else cv.convert_or_reuse)(
                rom, out, make_zip=make_zip, make_folder=make_folder, keep_recovery_zip=keep_rec,
                hardware=hardware, **({"ready_backup": ready} if ready is not None else {}),
                progress=lambda w, n, t: emit(("progress", w, n, t)),
                stage=lambda s: emit(("stage", s)), cancel=self.cancel.is_set, **({"replace": True} if replace else {})),
            self._done, self._failed, event=self._event,
        )

    def _event(self, ev) -> None:
        if ev[0] == "stage":
            self.status.setText(ev[1])
            self.log(f"  {ev[1]}")
            return
        _, what, done, total = ev
        if total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(done * 1000 / total))
        self.progress.setFormat(f"{what}  ·  {done / 1e9:.2f} of {total / 1e9:.2f} GB")

    def _done(self, made: dict) -> None:
        self.busy = False
        self.made = made
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000)
        self.progress.setFormat(tr("Done"))
        lines = [tr("Done.")]
        if "zip" in made:
            lines.append(f"Recovery zip: {made['zip'].name} - copy it to the phone and flash it in OrangeFox, "
                         "TWRP or AERA.")
        if "folder" in made:
            lines.append(f"Image folder: {made['folder'].name} - ROM check and flash it with OPxFlasher.")
        self.status.setText("\n".join(lines))
        for ln in lines[1:]:
            self.log(f"Convert done: {ln}")
        self.open_btn.show()
        self.use_btn.show()
        self._update_buttons()

    @property
    def result_path(self) -> Path | None:
        return self.made.get("folder") or self.made.get("zip")

    def reject(self) -> None:
        # Esc or the window's X while a job runs means "stop", not "leave it running unseen"
        if self.busy and self.progress.isVisible():
            self._close_or_cancel()
        else:
            super().reject()

    def _close_or_cancel(self) -> None:
        if self.busy and self.progress.isVisible():
            self.cancel.set()
            self.status.setText(tr("Cancelling... (nothing is kept)"))
        else:
            self.reject()

    def _update_buttons(self) -> None:
        ok = self.detection is not None and self.detection.convertible[0]
        chosen = self.want_zip.isChecked() or self.want_folder.isChecked()
        self.convert_btn.setEnabled(ok and chosen and not self.busy and not self.made)
        for box in (self.want_zip, self.want_folder):
            box.setEnabled(ok and not self.busy and not self.made)
        # the zip options only mean something with a zip; a convert ready zip is made on its own
        zip_on = self.want_zip.isChecked()
        for w in (self.keep_recovery, self.ready, self.ready_edit, self.ready_browse):
            w.setEnabled(ok and zip_on and not self.busy and not self.made)
        if self.ready.isChecked():
            self.want_folder.setEnabled(False)
        need_hw = ok and zip_on and cv.hardware_needed(self.detection.rom)
        for w in (self.hw_label, self.hw_cn, self.hw_global):
            w.setVisible(bool(need_hw))
            w.setEnabled(not self.busy and not self.made)
        self.close_btn.setText(tr("Cancel") if self.busy and self.progress.isVisible() else tr("Close"))
