"""Flash image page: write one image (boot, init_boot, recovery, vbmeta, dtbo, ...)."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from opx import flash as fl
from opx import plan as pn
from opx import presets
from opx import single as sg
from opx.gui import theme
from opx.gui.boxes import QCheckBox
from opx.gui.shell import FlowLayout, Tile, action_bar
from opx.i18n import tr
from opx.tools import Tool

SLOT_TEXT = {"current": "Current slot", "other": "Other slot", "both": "Both slots"}


class ImageTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.plan: fl.FlashPlan | None = None
        self._offered: Path | None = None
        layout = QVBoxLayout(self)

        intro = QLabel(tr("Pick one and choose its file. Partitions inside 'super' (system, vendor ...) need a full "
                          "ROM flash."))
        intro.setWordWrap(True)
        theme.tone(intro, "muted")
        layout.addWidget(intro)

        tiles = FlowLayout(spacing=10, cell=222)
        self.rec_btn = Tile("recovery", tr("Install AERA recovery..."),
                            tr("Load the zip you downloaded; checked, then to both slots"), checkable=False)
        self.rec_btn.setToolTip(tr("Load the AERA (or other custom recovery) zip you downloaded from its official "
                                   "page, check its SHA-256, and flash it to recovery on both slots"))
        self.rec_btn.clicked.connect(self.custom_recovery)
        tiles.addWidget(self.rec_btn)
        self.preset_tiles: dict[str, Tile] = {}
        self.preset: presets.ImagePreset | None = None
        for item in presets.image_presets():
            tile = Tile(item.icon, item.title, item.text)
            tile.clicked.connect(lambda _c=False, x=item: self.use_preset(x))
            self.preset_tiles[item.key] = tile
            tiles.addWidget(tile)
        self.fixboot_btn = Tile("wrench", tr("Fix bootloader fastboot..."),
                                tr("China hardware on Android 17 only"), checkable=False)
        self.fixboot_btn.setToolTip(tr("ColorOS 17 breaks the bootloader's fastboot on China hardware (PJZ110, also "
                                       "converted to Global): write Android 16's abl and engineering_cdt back, from "
                                       "fastbootd or with root"))
        self.fixboot_btn.clicked.connect(self.fix_bootloader)
        tiles.addWidget(self.fixboot_btn)
        layout.addLayout(tiles)

        box = QGroupBox(tr("Image"))
        form = QVBoxLayout(box)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Partition:")))
        self.part_combo = QComboBox()
        self.part_combo.setEditable(True)
        self.part_combo.addItems(presets.PARTITIONS)
        self.part_combo.setMinimumWidth(160)
        row.addWidget(self.part_combo)
        row.addWidget(QLabel(tr("Slot:")))
        self.slot_combo = QComboBox()
        for key, text in SLOT_TEXT.items():
            self.slot_combo.addItem(text, key)
        row.addWidget(self.slot_combo)
        row.addStretch(1)
        form.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel(tr("File:")))
        self.image_edit = QLineEdit()
        self.image_edit.setPlaceholderText("The .img file to flash")
        row.addWidget(self.image_edit, 1)
        pick = QPushButton(tr("Browse..."))
        pick.clicked.connect(self._pick_image)
        row.addWidget(pick)
        form.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Backup:")))
        self.backup_edit = QLineEdit()
        self.backup_edit.setPlaceholderText("A Critical or Full backup of this phone (required)")
        row.addWidget(self.backup_edit, 1)
        pick_b = QPushButton(tr("Browse..."))
        pick_b.clicked.connect(self._pick_backup)
        row.addWidget(pick_b)
        form.addLayout(row)

        self.no_backup = QCheckBox(tr("Flash without a backup: I agree with the risk"))
        self.no_backup.setToolTip(tr("For a phone that can't be backed up yet (no root). Only this one image is "
                                     "written; identity partitions, the bootloader chain and wrong images are still "
                                     "refused."))
        self.no_backup.toggled.connect(self._no_backup_toggled)

        self.verity = QCheckBox(tr("Disable verity and verification (vbmeta only; some custom kernels need it)"))
        self.reboot_after = QCheckBox(tr("Reboot to Android afterwards"))
        self.reboot_after.setChecked(True)
        ticks = FlowLayout(spacing=16)
        for w in (self.no_backup, self.reboot_after, self.verity):
            ticks.addWidget(w)
        form.addLayout(ticks)
        layout.addWidget(box)

        self.check_btn = QPushButton(tr("Check"))
        self.check_btn.clicked.connect(self.check)

        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.confirm_label = QLabel(tr("Type FLASH:"))
        self.confirm = QLineEdit()
        self.confirm.setMaximumWidth(140)
        self.confirm.textChanged.connect(lambda _t: self.refresh_buttons())
        self.flash_btn = QPushButton(tr("Flash"))
        self.flash_btn.setObjectName("danger")
        self.flash_btn.clicked.connect(self.flash)
        self.stop_btn = QPushButton(tr("Stop after this step"))
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(win._stop_flash)
        self.label = QLabel("")
        self.label.hide()
        self.bar = QProgressBar()
        self.bar.hide()
        self.footer = action_bar(self.check_btn, self.confirm_label, self.confirm, self.flash_btn, self.stop_btn,
                                  above=(self.label, self.bar))
        layout.addStretch(1)

        for w in (self.image_edit, self.backup_edit):
            w.textChanged.connect(self._invalidate)
        self.part_combo.currentTextChanged.connect(self._invalidate)
        self.slot_combo.currentIndexChanged.connect(self._invalidate)
        self.verity.toggled.connect(self._invalidate)
        self.reboot_after.toggled.connect(self._invalidate)
        self.part_combo.currentTextChanged.connect(self._sync_verity)
        self._sync_verity(self.part_combo.currentText())
        for signal in (self.part_combo.currentTextChanged, self.slot_combo.currentIndexChanged, self.verity.toggled):
            signal.connect(self._sync_preset)

    # --- presets ------------------------------------------------------------

    def use_preset(self, item: presets.ImagePreset) -> None:
        """Fill in the form; the file is still the user's to choose (kept if its name fits the partition)."""
        self.custom_loaded = False
        self.part_combo.setCurrentText(item.partition)
        self.slot_combo.setCurrentIndex(self.slot_combo.findData(item.slot))
        self.verity.setChecked(item.disable_verity)
        if self.image_edit.text() and presets.partition_from_name(self.image_edit.text()) != item.partition:
            self.image_edit.clear()
        self._sync_preset()
        theme.tone(self.summary)
        if not self.image_edit.text():
            self.summary.setText(tr("Now choose the file with Browse..., then press Check."))

    def _sync_preset(self, *_a) -> None:
        """Light up the preset the form matches; none once it's changed to something else."""
        now = (self.part_combo.currentText().strip(), self.slot_combo.currentData(), self.verity.isChecked())
        self.preset = next((p for p in presets.image_presets()
                            if (p.partition, p.slot, p.disable_verity) == now), None)
        for key, tile in self.preset_tiles.items():
            tile.setChecked(self.preset is not None and key == self.preset.key)

    # --- inputs ------------------------------------------------------------

    def _pick_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose image", "", "Images (*.img *.bin);;All files (*)")
        if path:
            self.use_image(path)

    def use_image(self, path: str) -> None:
        """A chosen file: when its name says which partition it's for, that's filled in too."""
        self.image_edit.setText(path)
        part = presets.partition_from_name(path)
        if not part or part == self.part_combo.currentText().strip():
            return
        self.part_combo.setCurrentText(part)
        theme.tone(self.summary, "info")
        self.summary.setText(tr("Partition set from the file's name:") + f" {part}. "
                             + tr("Change it if that's not right, then press Check."))

    def custom_recovery(self) -> None:
        from opx import customrec as cr
        from opx.gui.recovery_dialog import RecoveryDialog

        device = self._device()
        profile = device.profile if device is not None else (self.win.session.profile if self.win.session else None)
        entries = [(profile.name, e) for e in cr.pages(profile)] if profile is not None else []
        if not entries:
            entries = cr.all_pages()
        backup = self.backup_edit.text().strip()
        work = (Path(backup).parent if backup else Path.home() / "OPxFlasher-backups") / "opx-flash-image"
        dlg = RecoveryDialog(self, entries, work)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.loaded is None:
            return
        self.use_recovery(dlg.loaded.image)

    def fix_bootloader(self) -> None:
        from opx.gui.fixboot_dialog import FixBootDialog

        session = self.win.session
        if session is None:
            QMessageBox.information(self, tr("Fix bootloader fastboot"),
                                    tr("Connect the phone in Android with USB debugging on first."))
            return
        props = session.props
        dlg = FixBootDialog(self.win, session.profile, props.get("ro.build.version.release", ""),
                            props.get("ro.product.model", ""), self.win.current_hardware(), session.adb)
        dlg.exec()

    def use_recovery(self, image: Path) -> None:
        self.custom_loaded = True  # a custom recovery: the main window remembers it once it's written
        self.part_combo.setCurrentText("recovery")
        self.slot_combo.setCurrentIndex(self.slot_combo.findData("both"))
        self.image_edit.setText(str(image))
        theme.tone(self.summary)
        self.summary.setText(tr("Recovery image loaded for both slots. Press Check."))

    def _pick_backup(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a backup of this phone")
        if folder:
            self.backup_edit.setText(folder)

    def _sync_verity(self, part: str) -> None:
        is_vb = part.strip().startswith("vbmeta")
        self.verity.setEnabled(is_vb)
        if not is_vb:
            self.verity.setChecked(False)

    @property
    def word(self) -> str:
        return "FLASH"  # without a backup: the ticked "I agree with the risk" box is the agreement

    def _no_backup_toggled(self, on: bool) -> None:
        if on:
            self.backup_edit.clear()
        self.backup_edit.setEnabled(not on)
        self._invalidate()

    def _invalidate(self, *_a) -> None:
        self.plan = None
        self.summary.setText("")
        self.confirm.clear()
        self.refresh_buttons()

    def _device(self) -> pn.DeviceState | None:
        if self.win.session is not None:
            return pn.device_from_session(self.win.session)
        backup = Path(self.backup_edit.text().strip() or ".")
        d = self.win.selected_device()
        if d is not None and d.transport == "fastboot" and (backup / "manifest.json").exists():
            return pn.device_from_backup(backup)  # phone in fastboot: the backup tells us which phone
        if d is not None and d.transport == "fastboot" and self.no_backup.isChecked():
            props = self.win.android_props.get(d.serial, {})
            return pn.device_from_fastboot(d.serial, props)
        return None

    # --- check and flash --------------------------------------------------------

    def check(self) -> None:
        self._check()
        self.win.tabs.show_widget(self, self.summary)  # read it before typing FLASH, which is always in view

    def _check(self) -> None:
        device = self._device()
        if device is None:
            self.summary.setText("Connect the phone in Android, or put it in fastboot and choose its backup "
                                 "(or tick 'Flash without a backup').")
            return
        backup = self.backup_edit.text().strip()
        image = self.image_edit.text().strip()
        if not image:
            self.summary.setText("Choose the image file.")
            return
        try:
            self.plan, warnings = sg.prepare_image_flash(
                device, Path(backup) if backup else None, self.part_combo.currentText().strip(), Path(image),
                self.slot_combo.currentData(), self.verity.isChecked(), self.reboot_after.isChecked(),
                skip_backup=self.no_backup.isChecked())
        except ValueError as e:
            self.plan = None
            self.summary.setText(str(e))
            return
        lines = [f"{i}. {s.label}" for i, s in enumerate(self.plan.steps, 1)]
        lines += [f"! {w}" for w in warnings]
        if self.plan.ok:
            lines.append(f"Ready. Type {self.word} to enable the button.")
            theme.tone(self.summary)
        else:
            lines.append("Stopped by:")
            lines += [f"- {p}" for p in self.plan.problems]
            theme.tone(self.summary, "bad")
        self.summary.setText("\n".join(lines))
        self.refresh_buttons()

    def refresh_buttons(self) -> None:
        busy = self.win.busy
        self.check_btn.setEnabled(not busy)
        ready = self.plan is not None and self.plan.ok and self.confirm.text().strip() == self.word
        self.flash_btn.setEnabled(not busy and ready)
        last = self.win.last_folder
        if last and last != self._offered and not self.no_backup.isChecked():
            self._offered = last  # once per backup: emptying the field by hand stays possible
            if not self.backup_edit.text().strip():
                self.backup_edit.setText(str(last))  # comes back here
        self.win._point()

    def next_step(self) -> QWidget | None:
        """What's needed next; the line beside the word to type says it too."""
        if self.win.selected_device() is None:
            target, text = None, tr("Connect your phone first.")
        elif not self.image_edit.text().strip():
            target, text = self.image_edit, tr("Next: choose the file.")
        elif not self.backup_edit.text().strip() and not self.no_backup.isChecked():
            target, text = self.backup_edit, tr("Next: your backup, or tick the box.")
        elif self.plan is None:
            target, text = self.check_btn, tr("Next: press Check.")
        elif not self.plan.ok:
            target, text = None, tr("Stopped: the reasons are above.")
        else:
            typed = self.confirm.text().strip() == self.word
            target, text = self.flash_btn if typed else self.confirm, tr("Type FLASH:")
        self.confirm_label.setText(text)
        self.confirm.setVisible(self.plan is not None and self.plan.ok)
        return target

    def flash(self) -> None:
        win = self.win
        if not (self.plan and self.plan.ok):
            return
        backup = self.backup_edit.text().strip()
        work = (Path(backup).parent if backup else Path.home() / "OPxFlasher-backups") / "opx-flash-image"
        work.mkdir(parents=True, exist_ok=True)
        device = self._device()
        if device is None:
            QMessageBox.warning(self, "Flash image", "The phone is no longer connected. Check again.")
            return
        win.flash_cancel = threading.Event()
        journal = work / "journal.json"
        runner = fl.Runner(self.plan, None, device.profile, Tool("adb"), Tool("fastboot"), journal,
                           work / "images", cancel=win.flash_cancel)
        self.confirm.clear()
        win._launch(runner, journal, self.label, self.bar, self.stop_btn, "Flash image")
