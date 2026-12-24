"""The confirmation dialog shown before anything is written to the phone."""

from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from opx import flash as fl
from opx import hardware as hwm
from opx import modemhold, presets
from opx import plan as pn
from opx.gui import theme
from opx.gui.boxes import Dialog, KeepLogo, KeepModem, QCheckBox, QRadioButton
from opx.gui.route_box import RouteBox
from opx.gui.shell import FlowLayout, Tile
from opx.i18n import tr
from opx.rom.ota import RomInfo

INSTALL_RECOVERY = 3  # dialog result: install the custom recovery (AERA) first

ROUTE_PC = "pc"
ROUTE_RECOVERY = "recovery"


def recovery_route_blocker(device: pn.DeviceState, report: pn.Report) -> str:
    """Why flashing inside the custom recovery isn't possible here ("" when it is)."""
    if not getattr(device.profile, "custom_recoveries", None):
        return tr("OPxFlasher knows no custom recovery for this phone.")
    if fl.region_change(report):
        return tr("This flash changes region: data must be formatted, which needs the PC route.")
    if device.source not in ("live", "props"):
        return tr("Start the phone in Android (USB debugging on): the zip is copied while Android runs.")
    return ""


class FlashDialog(Dialog):
    def __init__(self, parent, rom: RomInfo, device: pn.DeviceState, report: pn.Report, backup_hint: str = ""):
        super().__init__(parent)
        self.rom, self.device, self.report = rom, device, report
        self.plan: fl.FlashPlan | None = None
        self._filling = False
        self.setWindowTitle(tr("Flash firmware"))
        self.resize(820, 860)
        outer = QVBoxLayout(self)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 10, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        head = QLabel(f"<b>{tr('Flash')} {escape(rom.path.name)}</b><br>{tr('to')} {escape(device.label)}")
        head.setWordWrap(True)
        layout.addWidget(head)

        # how: from the PC (every write over USB) or inside the custom recovery (USB only carries a copy)
        self.route = ROUTE_PC
        self.route_pc: QRadioButton | None = None
        self.route_rec: QRadioButton | None = None
        rec_pages = getattr(device.profile, "custom_recoveries", None) or []
        if rec_pages:
            rec_name = rec_pages[0].get("name", "AERA")
            self.route_box = RouteBox(rec_name, recovery_route_blocker(device, report))
            self.route_pc, self.route_rec = self.route_box.route_pc, self.route_box.route_rec
            self.route_box.install_recovery.connect(self._install_recovery)
            layout.addWidget(self.route_box)

        # backup (recommended, not required)
        b_box = QGroupBox(tr("Your backup of this phone (recommended)"))
        b_layout = QVBoxLayout(b_box)
        row = QHBoxLayout()
        self.backup_edit = QLineEdit(backup_hint)
        self.backup_edit.setPlaceholderText(tr("A Critical or Full backup made by OPxFlasher"))
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse)
        row.addWidget(self.backup_edit, 1)
        row.addWidget(browse)
        b_layout.addLayout(row)
        self.no_backup = QCheckBox(tr("Flash without a backup: I agree with the risk"))
        self.no_backup.setToolTip(tr("A backup lets you go back if something goes wrong. Without one, the ROM can "
                                     "still be flashed again. Every other safety check stays on."))
        b_layout.addWidget(self.no_backup)
        b_hint = QLabel(tr("Recommended: Backup page > Critical (needs root). Without root, tick the box above."))
        theme.tone(b_hint, "muted")
        b_hint.setWordWrap(True)
        b_layout.addWidget(b_hint)
        layout.addWidget(b_box)

        # one click for the usual ways to flash; the options below show (and change) what it chose
        self.preset_box = QGroupBox(tr("Quick setup"))
        p_layout = FlowLayout(spacing=10, cell=225)
        self.preset_box.setLayout(p_layout)
        p_layout.setContentsMargins(8, 8, 8, 8)
        self.presets = {p.key: p for p in presets.flash_presets(
            fl.region_change(report), any(i.partition == "recovery" and i.action == "flash" for i in report.items),
            any(i.action == "conditional" for i in report.items))}
        self.preset_tiles: dict[str, Tile] = {}
        for key, item in self.presets.items():
            tile = Tile(item.icon, item.title, item.text)
            tile.clicked.connect(lambda _c=False, k=key: self.use_preset(k))
            self.preset_tiles[key] = tile
            p_layout.addWidget(tile)
        layout.addWidget(self.preset_box)

        # options
        o_box = QGroupBox(tr("Options"))
        o_layout = QVBoxLayout(o_box)
        self.optional_boxes: dict[str, QCheckBox] = {}
        for item in report.items:
            if item.action == "conditional":
                cb = QCheckBox(f"Also flash {item.partition} from the ROM (region / signal file - usually leave off)")
                self.optional_boxes[item.partition] = cb
                o_layout.addWidget(cb)
        self.wipe_box = QCheckBox(tr("Wipe data (factory reset) - needed when changing region or OS. ERASES EVERYTHING."))
        self.reboot_box = QCheckBox(tr("Reboot to Android when finished"))
        self.reboot_box.setChecked(True)
        self.keep_recovery_box = QCheckBox(tr("Keep my custom recovery (don't write the ROM's recovery)"))
        self.keep_recovery_box.setToolTip(tr("AERA, OrangeFox or TWRP stays installed. Not possible when part of "
                                             "the flash runs in fastbootd (it starts from the recovery partition): "
                                             "then the ROM's recovery is written and you're told so."))
        has_recovery = any(i.partition == "recovery" and i.action == "flash" for i in report.items)
        self.keep_recovery_box.setEnabled(has_recovery)
        has_logical = any(i.action == "super" for i in report.items)
        fastbootd_blocked = "fastbootd" in device.profile.blocked_actions(device.props)
        self.fastbootd_box = QCheckBox(tr("Use fastbootd for logical partitions (system, my_region ...)"))
        self.fastbootd_box.setChecked(has_logical and not fastbootd_blocked)
        self.fastbootd_box.setEnabled(has_logical and not fastbootd_blocked)
        self.slot_switch_box = QCheckBox(tr("Advanced: write everything from fastbootd and switch to the other slot"))
        self.slot_switch_box.setToolTip(tr(
            "The Android 17 route of LibreFastbootFirmwareFlasher: fastbootd can't write the modem of the slot it "
            "runs from, so the other slot is made active first. Firmware goes to both slots (the modem to the new "
            "one), the system into the new slot. Off = the usual route, tested on these phones."))
        self.slot_switch_box.setEnabled(has_logical and not fastbootd_blocked)
        self.keep_logo_box = KeepLogo()  # both routes: the recovery zip can leave splash out too
        if not any(i.partition == "splash" and i.action == "flash" for i in report.items):
            self.keep_logo_box.setChecked(False)
            self.keep_logo_box.setEnabled(False)
        for w in (self.wipe_box, self.reboot_box, self.fastbootd_box, self.keep_recovery_box, self.keep_logo_box,
                  self.slot_switch_box):
            o_layout.addWidget(w)
        layout.addWidget(o_box)
        self.pc_only = [self.wipe_box, self.fastbootd_box, self.keep_recovery_box, self.slot_switch_box,
                        *self.optional_boxes.values()]

        # China hardware: from Android 17 the ROM's own fastboot breaks on it (OnePlus 13 PJZ110)
        self.keep_modem = KeepModem()  # both routes, too
        self.modem_note = QLabel()
        self.modem_note.setWordWrap(True)
        theme.tone(self.modem_note, "warn")
        self.modem_note.hide()
        self.hold = None
        if modemhold.concerns_rom(device.profile, rom):
            self.hold = modemhold.choice(device.profile, device.facts.get("build", ""), device.facts.get("serial", ""),
                                         rom.product)
        self.hw_cn: QRadioButton | None = None
        self.hw_global: QRadioButton | None = None
        prof = device.profile
        android = fl._major(getattr(rom, "android", ""))
        if fl.needs_hardware_choice(prof, android):
            h_box = QGroupBox(tr("Phone hardware: asked because this ROM is Android") + " "
                              + (str(android) if android is not None else tr("17 or newer (version unknown)")))
            h_layout = QVBoxLayout(h_box)
            note = QLabel((prof.cn_hardware_note + "\n\n" if prof.cn_hardware_note else "")
                          + tr("On China hardware (also when it was converted) this ROM's own fastboot "
                             "breaks: its fastbootd restarts by itself and its abl breaks bootloader fastboot. "
                             "China hardware keeps the phone's Android 16 abl and engineering_cdt, writes the system "
                             "and firmware from the phone's own (16) recovery's fastbootd first, then the boot "
                             "images and recovery from the bootloader. The phone must "
                             "be on Android 16 now. Relock only on a completely stock phone "
                             "(no root, custom kernel or recovery): OPxFlasher doesn't relock."))
            note.setWordWrap(True)
            theme.tone(note, "warn")
            h_layout.addWidget(note)
            self.hw_cn, self.hw_global = (QRadioButton(t) for t in hwm.choice_texts(prof))
            self.hw_serial = device.facts.get("serial", "")
            chosen = hwm.get(self.hw_serial)
            if chosen:
                # the owner set it on the Phone page: use it, don't ask again
                (self.hw_cn if hwm.flash_mode(chosen) == "cn" else self.hw_global).setChecked(True)
                for rb in (self.hw_cn, self.hw_global):
                    rb.setEnabled(False)
                where = QLabel(tr("This phone's hardware:") + f" <b>{hwm.label(chosen)}</b> "
                               + tr("(set on the Phone page; change it there if it's wrong)"))
            else:
                if hwm.model_hint(device.facts.get("model", "")) == "cn":
                    self.hw_cn.setChecked(True)
                where = QLabel(tr("Tip: set it once on the Phone page (Hardware) and it's remembered."))
                for rb in (self.hw_cn, self.hw_global):
                    rb.toggled.connect(self._remember_hardware)
            where.setWordWrap(True)
            h_layout.addWidget(self.hw_cn)
            h_layout.addWidget(self.hw_global)
            h_layout.addWidget(where)
            h_layout.addWidget(self.keep_modem)
            h_layout.addWidget(self.modem_note)
            layout.addWidget(h_box)

        # region conversion
        self.keep_region_box: QCheckBox | None = None
        self.net_edit: QLineEdit | None = None
        if fl.region_change(report):
            rom_product = report.rom.get("product") or "?"
            dev_product = device.facts.get("product") or "?"
            r_box = QGroupBox(f"Region conversion: {dev_product} -> {rom_product}")
            r_layout = QVBoxLayout(r_box)
            self.keep_region_box = QCheckBox(
                "Keep mobile signal: restore this phone's own region files from the backup (recommended)"
            )
            self.keep_region_box.setChecked(True)
            kept = fl.keepable(report, device.profile.conditional) or ["none"]
            note = QLabel(
                f"Written back from your backup after the new firmware: {', '.join(kept)}, so the modem keeps "
                "the setup that works with your SIM. Region files this ROM's vbmeta checks at boot always come "
                "from the ROM. Changing region needs a factory reset, so Wipe data is switched on and locked."
            )
            theme.tone(note, "muted")
            note.setWordWrap(True)
            self.region_warn = QLabel(tr("Without your own region files, mobile network may not work after this "
                                         "flash. You can still restore them later: Signal / region page, from your "
                                         "backup."))
            theme.tone(self.region_warn, "warn")
            self.region_warn.setWordWrap(True)
            self.region_warn.hide()
            r_layout.addWidget(self.keep_region_box)
            r_layout.addLayout(self._net_row())
            r_layout.addWidget(note)
            r_layout.addWidget(self.region_warn)
            layout.addWidget(r_box)
            self.wipe_box.setChecked(True)
            self.wipe_box.setEnabled(False)
            self.keep_region_box.toggled.connect(self._sync_optional)
            self._sync_optional()
        elif fl.keepable(report, device.profile.conditional):
            # same region: the phone keeps its own network files (they aren't written). A phone converted
            # from another region earlier can have its own ones written again from a backup.
            n_box = QGroupBox(tr("Mobile network files"))
            n_layout = QVBoxLayout(n_box)
            names = ", ".join(fl.keepable(report, device.profile.conditional))
            n_text = QLabel(tr("Not written by this flash: the phone keeps its own") + f" {names}.")
            n_text.setWordWrap(True)
            theme.tone(n_text, "muted")
            self.keep_region_box = QCheckBox(tr("This phone was converted from another region: also write my own "
                                                "network files from my backup (Network essentials or Critical)"))
            self.region_warn = QLabel(tr("Choose the backup with your network files (the one made before "
                                         "converting)."))
            theme.tone(self.region_warn, "warn")
            self.region_warn.setWordWrap(True)
            self.region_warn.hide()
            n_layout.addWidget(n_text)
            n_layout.addWidget(self.keep_region_box)
            n_layout.addLayout(self._net_row())
            n_layout.addWidget(self.region_warn)
            layout.addWidget(n_box)
            self.keep_region_box.toggled.connect(self._sync_optional)

        # different variant of the same phone: the user must say yes (default: no)
        self.variant_box: QCheckBox | None = None
        variant = fl.overridable_blocks(report, fl.OVERRIDE_VARIANT)
        if variant:
            v_box = QGroupBox(tr("Different variant"))
            theme.tone(v_box, "warn")
            v_layout = QVBoxLayout(v_box)
            v_text = QLabel(variant[0].detail.replace(" Confirm the variant change to continue.", ""))
            v_text.setWordWrap(True)
            theme.tone(v_text, "warn")
            self.variant_box = QCheckBox(tr("Yes, I want to flash this other variant"))
            v_layout.addWidget(v_text)
            v_layout.addWidget(self.variant_box)
            layout.addWidget(v_box)

        # full ROM restore with the phone not in Android: user confirms no update since the backup
        self.not_updated_box: QCheckBox | None = None
        unknown_fw = fl.overridable_blocks(report, fl.OVERRIDE_UNKNOWN_FIRMWARE)
        if unknown_fw:
            f_box = QGroupBox(tr("Phone's current firmware is unknown"))
            theme.tone(f_box, "bad")
            f_layout = QVBoxLayout(f_box)
            f_text = QLabel(unknown_fw[0].detail)
            f_text.setWordWrap(True)
            theme.tone(f_text, "bad")
            self.not_updated_box = QCheckBox(tr("This phone has NOT installed any update since this backup"))
            f_layout.addWidget(f_text)
            f_layout.addWidget(self.not_updated_box)
            layout.addWidget(f_box)

        # anti-rollback the app can't read or trust: the user's own, deliberate confirmation
        self.arb_accepted = False
        self.arb_btn: QPushButton | None = None
        self.arb_details = [f"{c.name}: {c.detail.split('.')[0]}."
                            for key in fl.RISK_OVERRIDES for c in fl.overridable_blocks(report, key)]
        if self.arb_details:
            a_box = QGroupBox(tr("Anti-rollback: your confirmation"))
            theme.tone(a_box, "bad")
            a_layout = QVBoxLayout(a_box)
            warn = QLabel(tr("OPxFlasher can't check the Qualcomm anti-rollback version here. Flashing older "
                             "firmware than the phone's can brick it permanently. Read the warning and accept the "
                             "risk yourself to continue."))
            warn.setWordWrap(True)
            theme.tone(warn, "bad")
            self.arb_btn = QPushButton(tr("Read the warning and accept the risk..."))
            self.arb_btn.setObjectName("danger")
            self.arb_btn.clicked.connect(self._ask_arb)
            self.arb_status = QLabel()
            self.arb_status.setWordWrap(True)
            a_layout.addWidget(warn)
            a_layout.addWidget(self.arb_status)
            a_layout.addWidget(self.arb_btn)
            layout.addWidget(a_box)
            self._show_arb_validation()

        # plan preview
        layout.addWidget(QLabel(tr("What will happen:")))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(220)
        layout.addWidget(self.preview, 1)

        confirm_row = QHBoxLayout()
        self.confirm_label = QLabel(tr("Type FLASH to enable the button:"))
        confirm_row.addWidget(self.confirm_label)
        self.confirm_edit = QLineEdit()
        confirm_row.addWidget(self.confirm_edit, 1)
        outer.addLayout(confirm_row)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        self.start_btn = QPushButton(tr("Start flashing"))
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.accept)
        btns.addWidget(cancel)
        btns.addWidget(self.start_btn)
        outer.addLayout(btns)

        extra = [b for b in (self.keep_region_box, self.variant_box, self.not_updated_box, self.hw_cn,
                             self.hw_global, self.route_rec) if b is not None]
        for cb in [*self.optional_boxes.values(), self.wipe_box, self.reboot_box, self.fastbootd_box,
                   self.keep_recovery_box, self.keep_logo_box, self.keep_modem, self.slot_switch_box, self.no_backup,
                   *extra]:
            cb.toggled.connect(self.refresh)
        for edit in (self.backup_edit, self.confirm_edit, self.net_edit):
            if edit is not None:
                edit.textChanged.connect(self.refresh)
        self.refresh()

    # --- quick setup ----------------------------------------------------------

    def use_preset(self, key: str) -> None:
        item = self.presets[key]
        self._filling = True  # one new plan at the end, not one per box
        if self.wipe_box.isEnabled():
            self.wipe_box.setChecked(item.wipe)
        self.keep_recovery_box.setChecked(item.keep_recovery and self.keep_recovery_box.isEnabled())
        self.slot_switch_box.setChecked(False)
        self.reboot_box.setChecked(True)
        if self.keep_logo_box.isEnabled():  # Full stock means every partition; the others leave your choice alone
            if item.region == "rom":
                self.keep_logo_box.setChecked(False)
            else:
                self.keep_logo_box.restore()
        if self.keep_region_box is not None:  # region change: restore the phone's own; same region: nothing to restore
            self.keep_region_box.setChecked(item.region == "own" and fl.region_change(self.report))
        for cb in self.optional_boxes.values():
            if cb.isEnabled():
                cb.setChecked(item.region == "rom")
        self._filling = False
        self.refresh()

    def _sync_presets(self) -> None:
        """Light up the preset the options match; none once they're set by hand to something else."""
        keep_own = self.keep_region_box is not None and self.keep_region_box.isChecked()
        rom_region = bool(self.optional_boxes) and all(cb.isChecked() for cb in self.optional_boxes.values())
        no_region = not any(cb.isChecked() for cb in self.optional_boxes.values())
        change = fl.region_change(self.report)
        found = ""
        for key, p in self.presets.items():
            region = ((rom_region or not self.optional_boxes) and not keep_own if p.region == "rom"
                      else no_region and keep_own == change)
            if (region and self.wipe_box.isChecked() == p.wipe and not self.slot_switch_box.isChecked()
                    and self.keep_recovery_box.isChecked() == p.keep_recovery
                    and not (p.region == "rom" and self.keep_logo_box.isChecked())):
                found = key
                break
        for key, tile in self.preset_tiles.items():
            tile.setChecked(key == found)

    def _net_row(self) -> QHBoxLayout:
        """Where your own network files come from: their own backup (Network essentials is enough),
        or, left empty, the backup chosen at the top."""
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Network files backup:")))
        self.net_edit = QLineEdit()
        self.net_edit.setPlaceholderText(tr("Network essentials (or Critical) backup of this phone; empty = the "
                                            "backup above"))
        row.addWidget(self.net_edit, 1)
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse_net)
        row.addWidget(browse)
        return row

    def _browse_net(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Your Network essentials backup of this phone"),
                                                  self.net_edit.text() if self.net_edit else "")
        if folder and self.net_edit is not None:
            self.net_edit.setText(folder)

    def _net_folder(self) -> str:
        net = self.net_edit.text().strip() if self.net_edit is not None else ""
        return net or self.backup_edit.text().strip()

    def _sync_optional(self) -> None:
        """The ROM's own region files can't be chosen while restoring the phone's."""
        keep = bool(self.keep_region_box and self.keep_region_box.isChecked())
        if self.keep_region_box is not None:
            region = fl.region_change(self.report)
            # region change: warn when NOT keeping; converted phone: remind to pick the backup when keeping
            self.region_warn.setVisible((not keep) if region else (keep and not self._net_folder()))
        for cb in self.optional_boxes.values():
            if keep:
                cb.setChecked(False)
            cb.setEnabled(not keep)

    def _sync_warn_only(self) -> None:
        keep = self.keep_region_box.isChecked()
        region = fl.region_change(self.report)
        self.region_warn.setVisible((not keep) if region else (keep and not self._net_folder()))

    def _validation(self):
        from opx import arb

        return arb.saved_for(self.device.facts.get("serial", ""), self.rom.path.name)

    def _compare_typed_build(self, build: str):
        """The installed build as the owner typed it (phone in fastboot only), against this ROM."""
        from opx import arb

        v = arb.validate(self.rom, {"ro.build.display.id": build}, self.device.facts.get("serial", ""))
        v.detail += " " + tr("(Installed build as you typed it.)")
        arb.save(v)
        return v

    def _show_arb_validation(self) -> None:
        from opx import arb

        v = self._validation()
        if v is None:
            text, level = tr("Not validated yet: Validate ROM / ARB compares this ROM with the build the phone runs."), "warn"
        else:
            text = tr("Validated:") + " " + v.detail
            level = "bad" if v.result == arb.OLDER else "muted"
        self.arb_status.setText(text)
        theme.tone(self.arb_status, level)

    def _ask_arb(self) -> None:
        from opx.gui.arb_dialog import ArbRiskDialog

        validate = getattr(self.parent(), "validate_arb_now", None)
        dialog = ArbRiskDialog(self, self.arb_details, validation=self._validation(),
                               validate=(lambda: validate(self.rom)) if validate else None,
                               compare=self._compare_typed_build)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self._show_arb_validation()
        if accepted:
            self.accept_arb()

    def accept_arb(self) -> None:
        """The user went through the anti-rollback warning and accepted the risk."""
        self.arb_accepted = True
        if self.arb_btn is not None:
            self.arb_btn.setText(tr("Risk accepted"))
            self.arb_btn.setEnabled(False)
        self.refresh()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose your backup of this phone", self.backup_edit.text())
        if folder:
            self.backup_edit.setText(folder)

    def _remember_hardware(self, checked: bool) -> None:
        if not checked or not getattr(self, "hw_serial", ""):
            return
        if self.hw_cn.isChecked():
            hwm.put(self.hw_serial, "cn")
        elif self.hw_global.isChecked() and not hwm.get(self.hw_serial):
            hwm.put(self.hw_serial, "glo")

    def options(self) -> fl.FlashOptions:
        arb_ok = self.arb_accepted
        net = self._net_folder()
        restore = []
        if self.keep_region_box is not None and self.keep_region_box.isChecked():
            restore = fl.keepable(self.report, [n for n in self.device.profile.conditional
                                                if fl.backup_images(net, n)])
        return fl.FlashOptions(
            restore_from_backup=restore,
            network_backup=self.net_edit.text().strip() if self.net_edit is not None else "",
            keep_recovery=self.keep_recovery_box.isChecked(),
            keep_splash=self.keep_logo_box.isChecked(),
            keep_modem=self.keep_modem.choice is not None and self.keep_modem.isChecked(),
            hardware=("cn" if self.hw_cn is not None and self.hw_cn.isChecked() else
                      "global" if self.hw_global is not None and self.hw_global.isChecked() else ""),
            no_backup=self.no_backup.isChecked(),
            include_optional=[p for p, cb in self.optional_boxes.items() if cb.isChecked()],
            wipe_data=self.wipe_box.isChecked(),
            reboot_after=self.reboot_box.isChecked(),
            allow_fastbootd=self.fastbootd_box.isChecked(),
            slot_switch=self.slot_switch_box.isChecked() and self.slot_switch_box.isEnabled(),
            overrides=(list(fl.RISK_OVERRIDES) if arb_ok else [])
            + ([fl.OVERRIDE_VARIANT] if self.variant_box is not None and self.variant_box.isChecked() else [])
            + ([fl.OVERRIDE_UNKNOWN_FIRMWARE]
               if self.not_updated_box is not None and self.not_updated_box.isChecked() else []),
        )

    def _install_recovery(self) -> None:
        self.done(INSTALL_RECOVERY)

    def recovery_steps(self) -> list[str]:
        name = (getattr(self.device.profile, "custom_recoveries", None) or [{}])[0].get("name", "AERA")
        kept = name + (" " + tr("and your boot logo") if self.keep_logo_box.isChecked() else "")
        if self.keep_modem.choice is not None and self.keep_modem.isChecked():
            kept += " " + tr("and your phone's modem")
        steps = [tr("Make a recovery zip that keeps") + f" {kept} " + tr("(or reuse one made before)"),
                 tr("Copy it to the phone's internal storage (OPxFlasher folder) while Android runs"),
                 tr("Check its SHA-256 on the phone"),
                 tr("Restart into") + f" {name}",
                 tr("You: Install > Internal storage > OPxFlasher > the zip > swipe. OPxFlasher reads the result"),
                 tr("Delete the zip from the phone") + (" " + tr("and reboot to Android")
                                                        if self.reboot_box.isChecked() else "")]
        return steps

    def refresh(self) -> None:
        if self._filling:
            return
        hold = self.hold if self.hw_cn is not None and self.hw_cn.isChecked() else None
        self._filling = True  # its default isn't a click: one new plan is enough
        self.keep_modem.offer(hold)
        if hold is not None and not any(i.partition == "modem" for i in self.report.items):
            self.keep_modem.setChecked(True)  # a zip that was made without the modem
            self.keep_modem.setEnabled(False)
        self._filling = False
        self.modem_note.setText(hold.text if hold else "")
        self.modem_note.setVisible(hold is not None)
        backup = self.backup_edit.text().strip()
        self.route = ROUTE_RECOVERY if self.route_rec is not None and self.route_rec.isChecked() else ROUTE_PC
        for w in (self.preset_box, *self.pc_only):
            w.setVisible(self.route == ROUTE_PC)
        if self.keep_region_box is not None:  # the recovery zip never writes backup files
            self.keep_region_box.setEnabled(self.route == ROUTE_PC)
        if self.route == ROUTE_RECOVERY:
            # nothing hidden may still change what's written: no wipe, none of the ROM's region files
            for w in (self.wipe_box, self.slot_switch_box, *self.optional_boxes.values(),
                      *([self.keep_region_box] if self.keep_region_box is not None else [])):
                if w.isChecked():
                    w.blockSignals(True)
                    w.setChecked(False)
                    w.blockSignals(False)
        self.plan = fl.prepare(self.rom, self.report, self.device, self.options(), Path(backup) if backup else None)
        steps = self.recovery_steps() if self.route == ROUTE_RECOVERY else [s.label for s in self.plan.steps]
        lines = [f"{i:>2}. {s}" for i, s in enumerate(steps, 1)]
        if self.plan.problems:
            lines += ["", "BLOCKED - fix these first:"] + [f"  - {p}" for p in self.plan.problems]
        else:
            lines += ["", "All safety gates passed."]
            if self.wipe_box.isChecked() and self.route == ROUTE_PC:
                lines.append("All data on the phone will be erased.")
        if self.route == ROUTE_RECOVERY:
            lines.append(tr("The installer on the phone checks everything again before writing (same variant, "
                            "not older, every file's SHA-256). Your data and your custom recovery stay."))
        else:
            lines += [f"Note: {w}" for w in self.plan.warnings]
        self.preview.setPlainText("\n".join(lines))
        if self.keep_region_box is not None:
            self._sync_warn_only()
        self._sync_presets()
        typed = self.confirm_edit.text().strip() == "FLASH"
        self.start_btn.setEnabled(self.plan.ok and typed)
