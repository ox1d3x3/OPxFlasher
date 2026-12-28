"""The Root page: a four-step assistant around the root manager app on the phone."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import (
    QButtonGroup,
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
from opx import root as rt
from opx.gui import theme
from opx.gui.boxes import QCheckBox, QRadioButton
from opx.gui.shell import action_bar, button_row
from opx.i18n import tr
from opx.rom.ota import open_rom
from opx.tools import Tool

PATCH_HINT = {
    "magisk": "Open <b>Magisk</b> → Install → <b>Select and Patch a File</b> → choose <b>Download/{name}</b> → Let's Go.",
    "kernelsu": "Open <b>KernelSU</b> → Install → <b>Select a file</b> → choose <b>Download/{name}</b> (LKM mode) → Next.",
    "apatch": "Open <b>APatch</b> → Patch → <b>Select a boot image</b> → choose <b>Download/{name}</b>, set your superkey → Start.",
}


def prepare_on_phone(session_live, manager: str, rom_path: str, backup_path: str, work: Path) -> rt.RootSession:
    device = pn.device_from_session(session_live)
    partition = rt.MANAGERS[manager][1]
    if rom_path:
        stock = rt.stock_from_rom(open_rom(rom_path), partition, device.facts, work)
        source = f"ROM {Path(rom_path).name}"
    else:
        stock = rt.stock_from_backup(Path(backup_path), partition, device.facts, work)
        source = f"backup {Path(backup_path).name}"
    session = rt.new_session(manager, device, stock, source)
    rt.push_stock(session_live.adb, session)
    session.save(work)
    return session


def pull_from_phone(adb: Tool, session: rt.RootSession, work: Path) -> list[str]:
    problems = rt.pull_patched(adb, session, work)
    session.save(work)
    return problems


class RootTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.session: rt.RootSession | None = None
        self.work: Path | None = None
        self.pull_problems: list[str] | None = None
        self._offered: Path | None = None
        layout = QVBoxLayout(self)
        layout.setSpacing(2)

        # re-root after an update: your own image, saved once
        g0 = QGroupBox(tr("Re-root after an update"))
        l0 = QVBoxLayout(g0)
        hint0 = QLabel(tr("Root is off after an update. Save your custom kernel's boot.img once: after each update, "
                          "Re-root checks that it fits the new build and flashes it to the current slot."))
        hint0.setWordWrap(True)
        theme.tone(hint0, "muted")
        l0.addWidget(hint0)
        self.saved_label = QLabel()
        self.saved_label.setWordWrap(True)
        l0.addWidget(self.saved_label)
        self.save_kernel_btn = QPushButton(tr("Save my kernel (boot.img)..."))
        self.save_kernel_btn.clicked.connect(lambda: self._save_image("boot"))
        self.save_init_btn = QPushButton(tr("Save a patched init_boot..."))
        self.save_init_btn.setToolTip(tr("A patched init_boot only fits the build it was patched on. For a new build, "
                                         "use steps 1-4."))
        self.save_init_btn.clicked.connect(lambda: self._save_image("init_boot"))
        self.reroot_btn = QPushButton(tr("Re-root now"))
        self.reroot_btn.setObjectName("primary")
        self.reroot_btn.clicked.connect(self.reroot)
        self.forget_btn = QPushButton(tr("Forget"))
        self.forget_btn.clicked.connect(self._forget)
        l0.addLayout(button_row(self.reroot_btn, self.save_kernel_btn, self.save_init_btn, self.forget_btn))
        layout.addWidget(g0)

        # 1. root app
        g1 = QGroupBox(tr("1. Your root app"))
        l1 = button_row()
        g1.setLayout(l1)
        l1.setSpacing(20)
        l1.setContentsMargins(8, 8, 8, 8)
        self.manager_group = QButtonGroup(self)
        for key, (name, part) in rt.MANAGERS.items():
            rb = QRadioButton(f"{name}  ({part})")
            rb.setProperty("manager", key)
            rb.setChecked(key == "magisk")
            self.manager_group.addButton(rb)
            l1.addWidget(rb)
        layout.addWidget(g1)

        # 2. stock image
        g2 = QGroupBox(tr("2. Stock image of the build the phone is running now"))
        l2 = QVBoxLayout(g2)
        self.src_group = QButtonGroup(self)
        self.src_rom = QRadioButton(tr("Full OTA of this build:"))
        self.src_rom.setChecked(True)
        self.src_backup = QRadioButton(tr("Full backup made on this build:"))
        self.src_group.addButton(self.src_rom)
        self.src_group.addButton(self.src_backup)
        self.rom_edit, self.backup_src_edit = QLineEdit(), QLineEdit()
        for radio, edit, picker in ((self.src_rom, self.rom_edit, self._pick_rom), (self.src_backup, self.backup_src_edit, self._pick_backup_src)):
            row = QHBoxLayout()
            row.addWidget(radio)
            row.addWidget(edit, 1)
            b = QPushButton(tr("Browse..."))
            b.clicked.connect(picker)
            row.addWidget(b)
            l2.addLayout(row)
        row = QHBoxLayout()
        self.prepare_btn = QPushButton(tr("Check and send to phone"))
        self.prepare_btn.clicked.connect(self.prepare)
        row.addWidget(self.prepare_btn)
        self.prepare_status = QLabel("")
        self.prepare_status.setWordWrap(True)
        row.addWidget(self.prepare_status, 1)
        l2.addLayout(row)
        layout.addWidget(g2)

        # 3. patch on the phone
        g3 = QGroupBox(tr("3. Patch it on the phone"))
        l3 = QVBoxLayout(g3)
        self.hint = QLabel(tr("Send the stock image first."))
        self.hint.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.hint, 1)
        self.pull_btn = QPushButton(tr("I've patched it - find and check it"))
        self.pull_btn.clicked.connect(self.pull)
        row.addWidget(self.pull_btn)
        self.pull_status = QLabel("")
        self.pull_status.setWordWrap(True)
        l3.addLayout(row)
        l3.addWidget(self.pull_status)
        self.pull_status.hide()  # takes no room before there's something to say
        layout.addWidget(g3)

        # 4. flash
        g4 = QGroupBox(tr("4. Flash (current slot only)"))
        l4 = QVBoxLayout(g4)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Your backup:")))
        self.backup_edit = QLineEdit()
        self.backup_edit.setPlaceholderText("Critical or Full backup of this phone (required)")
        b = QPushButton(tr("Browse..."))
        b.clicked.connect(self._pick_backup)
        row.addWidget(self.backup_edit, 1)
        row.addWidget(b)
        l4.addLayout(row)
        self.no_backup = QCheckBox(tr("Flash without a backup: I agree with the risk (a phone without root can't "
                                      "make one yet)"))
        self.no_backup.setToolTip(tr("Only init_boot / boot of the current slot is written, and the stock image "
                                     "prepared in step 1 is kept for Restore stock image. Make your backups "
                                     "right after rooting."))
        self.no_backup.toggled.connect(self._no_backup_toggled)
        l4.addWidget(self.no_backup)
        self.confirm_label = QLabel(tr("Type ROOT or UNROOT:"))
        self.confirm = QLineEdit()
        self.confirm.setMaximumWidth(120)
        self.root_btn = QPushButton(tr("Flash patched image"))
        self.root_btn.setObjectName("primary")
        self.root_btn.clicked.connect(lambda: self.flash("root"))
        self.unroot_btn = QPushButton(tr("Restore stock image"))
        self.unroot_btn.clicked.connect(lambda: self.flash("unroot"))
        self.stop_btn = QPushButton(tr("Stop after this step"))
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(win._stop_flash)
        self.label = QLabel("")
        self.label.hide()
        self.bar = QProgressBar()
        self.bar.setFormat("%p%")
        self.bar.hide()
        self.footer = action_bar(self.confirm_label, self.confirm, self.root_btn, self.unroot_btn, self.stop_btn,
                                 above=(self.label, self.bar))
        layout.addWidget(g4)
        layout.addStretch(1)

        self._show_saved()
        self.confirm.textChanged.connect(self.refresh_buttons)
        for edit in (self.rom_edit, self.backup_src_edit, self.backup_edit):
            edit.textChanged.connect(self.refresh_buttons)
        self.src_rom.toggled.connect(self.refresh_buttons)
        self.manager_group.buttonToggled.connect(lambda *_: self._reset())
        self.refresh_buttons()

    # --- helpers --------------------------------------------------------

    def manager(self) -> str:
        return self.manager_group.checkedButton().property("manager")

    def _reset(self) -> None:
        self.session = None
        self.pull_problems = None
        self.prepare_status.setText("")
        self.pull_status.setText("")
        self.pull_status.hide()
        self.hint.setText("Send the stock image first.")
        self.refresh_buttons()

    def _pick_rom(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Full OTA of the current build", "", "OTA (*.zip);;All files (*)")
        if path:
            self.rom_edit.setText(path)
            self.src_rom.setChecked(True)

    def _pick_backup_src(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Full backup made on this build")
        if folder:
            self.backup_src_edit.setText(folder)
            self.src_backup.setChecked(True)

    def _pick_backup(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Your backup of this phone")
        if folder:
            self.backup_edit.setText(folder)

    def _status(self, label: QLabel, ok: bool, text: str) -> None:
        theme.tone(label, "good" if ok else "bad")
        label.setText(text)
        label.show()

    def _no_backup_toggled(self, on: bool) -> None:
        if on:
            self.backup_edit.clear()
        self.backup_edit.setEnabled(not on)
        self.confirm.clear()
        self.refresh_buttons()

    def refresh_buttons(self, *_a) -> None:
        win = self.win
        live = win.session is not None and not win.busy
        self.prepare_btn.setEnabled(live)
        self.pull_btn.setEnabled(live and self.session is not None)
        word = self.confirm.text().strip()
        tail = ""  # without a backup, the ticked "I agree with the risk" box is the agreement
        patched_ok = self.session is not None and self.pull_problems == []
        self.root_btn.setEnabled(live and patched_ok and word == "ROOT" + tail)
        self.unroot_btn.setEnabled(live and self.session is not None and word == "UNROOT" + tail)
        saved = getattr(self, "saved", None)
        self.reroot_btn.setEnabled(live and saved is not None)
        self.forget_btn.setEnabled(saved is not None and not win.busy)
        if win.last_folder and win.last_folder != self._offered and not self.no_backup.isChecked():
            self._offered = win.last_folder  # once per backup: emptying the field by hand stays possible
            if not self.backup_edit.text().strip():
                self.backup_edit.setText(str(win.last_folder))
        win._point()

    def next_step(self) -> QWidget | None:
        """What's needed next; the line beside the word to type says it too."""
        source = self.rom_edit if self.src_rom.isChecked() else self.backup_src_edit
        if self.win.session is None:
            target, text = None, tr("Connect your phone in Android first.")
        elif self.session is None and self.win.session.access.usable:
            target, text = None, tr("This phone has root already.")
        elif self.session is None and self.saved is not None:
            target, text = self.reroot_btn, tr("Next: Re-root now, or steps 1 to 4.")
        elif self.session is None and not source.text().strip():
            target, text = source, tr("Next: step 2, the ROM the phone runs now.")
        elif self.session is None:
            target, text = self.prepare_btn, tr("Next: Check and send to phone.")
        elif self.pull_problems is None:
            target, text = self.pull_btn, tr("Step 3, or type UNROOT:")
        elif self.pull_problems:
            target, text = None, tr("Step 3 failed. Type UNROOT:")
        elif not self.backup_edit.text().strip() and not self.no_backup.isChecked():
            target, text = self.backup_edit, tr("Next: your backup, or tick the box.")
        else:
            typed = self.confirm.text().strip() == "ROOT"
            target, text = self.root_btn if typed else self.confirm, tr("Type ROOT or UNROOT:")
        self.confirm_label.setText(text)
        self.confirm.setVisible(self.session is not None)  # nothing to type before there's an image to flash
        return target

    # --- actions --------------------------------------------------------

    def prepare(self) -> None:
        win = self.win
        if win.session is None:
            return
        rom = self.rom_edit.text().strip() if self.src_rom.isChecked() else ""
        backup = self.backup_src_edit.text().strip() if self.src_backup.isChecked() else ""
        if not rom and not backup:
            QMessageBox.information(self, "Root", "Choose the full OTA (or Full backup) of the build the phone runs now.")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.work = Path(win.out_edit.text()).expanduser() / f"root-{stamp}"
        self._reset()
        win._set_busy(True)
        win.say("Preparing the stock image...")
        from opx.gui.app import Job

        win.run_job(Job(prepare_on_phone, win.session, self.manager(), rom, backup, self.work), self._prepared, self._prepare_failed)

    def _prepared(self, session: rt.RootSession) -> None:
        self.win._set_busy(False)
        self.session = session
        name = Path(session.remote_stock).name
        self._status(self.prepare_status, True,
                     f"Stock {session.partition} matches build {session.device.get('build')} ({session.source}). "
                     f"Sent to {session.remote_stock}.")
        self.hint.setText(PATCH_HINT[session.manager].format(name=name) + "<br>Then press the button here.")
        self.win.say(f"Stock {session.partition} sent to {session.remote_stock}")
        self.win._update_buttons()

    def _prepare_failed(self, exc: BaseException) -> None:
        self.win._set_busy(False)
        self._status(self.prepare_status, False, str(exc))
        self.win.say(f"Root: {exc}")
        self.win._update_buttons()

    def pull(self) -> None:
        if not self.session or self.win.session is None:
            return
        from opx.gui.app import Job

        self.win._set_busy(True)
        self.win.run_job(Job(pull_from_phone, self.win.session.adb, self.session, self.work), self._pulled, self._pull_failed)

    def _pulled(self, problems: list[str]) -> None:
        self.win._set_busy(False)
        self.pull_problems = problems
        if problems:
            self._status(self.pull_status, False, "The patched image doesn't look right:\n- " + "\n- ".join(problems))
        else:
            self._status(self.pull_status, True,
                         f"Found {Path(self.session.patched_remote).name}: valid boot image, same format as stock, "
                         "and actually patched.")
        self.win._update_buttons()

    def _pull_failed(self, exc: BaseException) -> None:
        self.win._set_busy(False)
        self.pull_problems = None
        self._status(self.pull_status, False, str(exc))
        self.win._update_buttons()

    def flash(self, purpose: str) -> None:
        win = self.win
        if not self.session or win.session is None:
            return
        device = pn.device_from_session(win.session)
        backup = self.backup_edit.text().strip()
        plan = rt.prepare_flash(device, Path(backup) if backup else None, self.session, purpose,
                                skip_backup=self.no_backup.isChecked())
        if not plan.ok:
            QMessageBox.warning(self, "Root", "Blocked:\n\n- " + "\n- ".join(plan.problems))
            return
        win.flash_cancel = threading.Event()
        journal = self.work / f"{purpose}-journal.json"
        runner = fl.Runner(plan, None, win.session.profile, Tool("adb"), Tool("fastboot"), journal,
                           self.work / "images", cancel=win.flash_cancel)
        self.confirm.clear()
        win._launch(runner, journal, self.label, self.bar, self.stop_btn, "Root" if purpose == "root" else "Unroot")

    # --- re-root ------------------------------------------------------

    def _show_saved(self) -> None:
        self.saved = rt.load_saved()
        if self.saved is None:
            self.saved_label.setText(tr("Nothing saved yet."))
        elif self.saved.partition == "boot":
            self.saved_label.setText(f"{tr('Saved kernel')}: <b>{self.saved.name}</b> ({self.saved.kmi}), "
                                     f"{self.saved.saved[:10]}")
        else:
            self.saved_label.setText(f"{tr('Saved patched init_boot')}: <b>{self.saved.name}</b>, "
                                     f"{tr('for build')} {self.saved.fingerprint}")
        if hasattr(self, "root_btn"):
            self.refresh_buttons()

    def _save_image(self, partition: str) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("Your kernel's boot image") if partition == "boot"
                                              else tr("Your patched init_boot"), "", "Images (*.img);;All files (*)")
        if not path:
            return
        facts = pn.device_from_props(self.win.session).facts if self.win.session is not None else {}
        try:
            rt.save_root_image(path, partition, facts)
        except (rt.RootError, OSError) as e:
            QMessageBox.warning(self, tr("Re-root"), str(e))
            return
        self._show_saved()
        self.win.say(f"Saved {Path(path).name} for re-rooting")

    def _forget(self) -> None:
        rt.forget_saved()
        self._show_saved()

    def offer_rom(self, rom_path: str) -> None:
        """After a flash: the ROM just written is the stock image of the build the phone now runs."""
        self.rom_edit.setText(rom_path)
        self.src_rom.setChecked(True)

    def reroot(self) -> None:
        win = self.win
        if self.saved is None or win.session is None:
            return
        device = pn.device_for_session(win.session)
        backup = self.backup_edit.text().strip()
        plan = rt.prepare_reroot(device, Path(backup) if backup else None, self.saved, rt.phone_kmi(win.session.adb),
                                 skip_backup=self.no_backup.isChecked())
        if not plan.ok:
            QMessageBox.warning(self, tr("Re-root"), tr("Blocked:") + "\n\n- " + "\n- ".join(plan.problems))
            return
        if QMessageBox.question(self, tr("Re-root"), tr("Flash") + f" {self.saved.name} " + tr("to")
                                + f" {self.saved.partition}{device.facts.get('slot_suffix', '')} "
                                + tr("(current slot only), then restart the phone?")) != QMessageBox.StandardButton.Yes:
            return
        win.flash_cancel = threading.Event()
        work = Path(win.out_edit.text()).expanduser() / f"reroot-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        work.mkdir(parents=True, exist_ok=True)
        journal = work / "reroot-journal.json"
        runner = fl.Runner(plan, None, win.session.profile, Tool("adb"), Tool("fastboot"), journal, work / "images",
                           cancel=win.flash_cancel)
        win._launch(runner, journal, self.label, self.bar, self.stop_btn, "Re-root")
