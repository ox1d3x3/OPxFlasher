"""Fix bootloader fastboot: Android 16's abl / engineering_cdt back on China hardware that took ColorOS 17."""

from __future__ import annotations

import tempfile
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
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from opx import fixboot as fx
from opx.gui import theme
from opx.gui.boxes import Dialog, QCheckBox, QRadioButton, scroll_body
from opx.gui.terminal import TerminalBox
from opx.i18n import tr
from opx.tools import Tool

WORD = "FIX"


class FixBootDialog(Dialog):
    def __init__(self, win, profile, android: str, model: str, hardware: str, adb: Tool | None):
        super().__init__(win)
        self.win, self.profile, self.model, self.adb = win, profile, model, adb
        self.fix: fx.FixImages | None = None
        self.busy = False
        self.cancel = threading.Event()
        self.work = Path(tempfile.mkdtemp(prefix="opx-fixboot-"))
        self.setWindowTitle(tr("Fix bootloader fastboot"))
        self.resize(720, 800)
        window = QVBoxLayout(self)
        _, layout = scroll_body(window, 3)

        head = QLabel("<h3>" + tr("Fix bootloader fastboot (China hardware, ColorOS 17)") + "</h3>"
                      + tr("Writes Android 16's abl and engineering_cdt back to both slots. Nothing else is "
                           "written."))
        head.setWordWrap(True)
        layout.addWidget(head)
        problems, warnings = fx.eligibility(profile, android, hardware)
        self.blocked = problems
        warn = QLabel("\n\n".join(tr(w) for w in (problems or warnings)))
        warn.setWordWrap(True)
        theme.tone(warn, "bad" if problems else "warn")
        layout.addWidget(warn)

        src = QGroupBox(tr("Images from the last Android 16: 16.0.10.501 (China) or 16.0.10.600 (Global)"))
        sl = QVBoxLayout(src)
        self.src_group = QButtonGroup(self)
        self.src_catalog = QRadioButton(tr("PJZ110_16.0.10.501(CN01) from the official server (only these two "
                                           "images are downloaded)"))
        self.src_backup = QRadioButton(tr("My backup taken on 16.0.10.501 / 16.0.10.600"))
        self.src_rom = QRadioButton(tr("The 16.0.10.501 / 16.0.10.600 ROM (full OTA zip or OPxFlasher full ROM)"))
        self.src_files = QRadioButton(tr("abl.img and engineering_cdt.img files"))
        self.src_catalog.setChecked(True)
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(tr("Backup folder or ROM"))
        browse = QPushButton(tr("Browse..."))
        browse.clicked.connect(self._browse)
        self.cdt_edit = QLineEdit()
        self.cdt_edit.setPlaceholderText(tr("engineering_cdt.img (abl.img goes above)"))
        self.confirm16 = QCheckBox(tr("These files are from 16.0.10.501 (China) or 16.0.10.600 (Global)"))
        self.manual_hint = QLabel(tr(fx.MANUAL_HINT))
        self.manual_hint.setWordWrap(True)
        theme.tone(self.manual_hint, "muted")
        for b in (self.src_catalog, self.src_backup, self.src_rom, self.src_files):
            self.src_group.addButton(b)
            sl.addWidget(b)
            b.toggled.connect(self._changed)
        row = QHBoxLayout()
        row.addWidget(self.path_edit, 1)
        row.addWidget(browse)
        sl.addLayout(row)
        sl.addWidget(self.cdt_edit)
        sl.addWidget(self.confirm16)
        sl.addWidget(self.manual_hint)
        self.get_btn = QPushButton(tr("Get and check the images"))
        self.get_btn.clicked.connect(self.get_images)
        sl.addWidget(self.get_btn)
        layout.addWidget(src)

        how = QGroupBox(tr("How to write them"))
        hl = QVBoxLayout(how)
        self.via_fastbootd = QRadioButton(tr("fastbootd from the PC (unlocked bootloader, no root needed)"))
        self.via_root = QRadioButton(tr("Root over adb (unlocked bootloader, KernelSU / Magisk): your current images are saved to the "
                                        "PC first, and every write is read back"))
        self.via_fastbootd.setChecked(True)
        for b in (self.via_fastbootd, self.via_root):
            hl.addWidget(b)
        layout.addWidget(how)

        self.log = QPlainTextEdit()  # what this window said (the terminal shows it with the commands)
        self.log.setReadOnly(True)
        self.log.hide()
        self.terminal = TerminalBox(height=130)
        layout.addStretch(1)
        layout = window
        layout.addWidget(self.terminal, 1)

        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Type") + f" {WORD}:"))
        self.confirm = QLineEdit()
        self.confirm.setMaximumWidth(90)
        self.confirm.textChanged.connect(self._changed)
        row.addWidget(self.confirm)
        row.addStretch(1)
        self.fix_btn = QPushButton(tr("Fix bootloader"))
        self.fix_btn.setObjectName("primary")
        self.fix_btn.clicked.connect(self.run_fix)
        self.close_btn = QPushButton(tr("Close"))
        self.close_btn.clicked.connect(self._close_or_stop)
        row.addWidget(self.fix_btn)
        row.addWidget(self.close_btn)
        layout.addLayout(row)
        self._changed()

    # --- state -----------------------------------------------------------------------------------------

    def say(self, text: str) -> None:
        self.log.appendPlainText(text)
        try:
            self.win.say(f"Fix bootloader: {text}")
        except AttributeError:
            pass

    def _changed(self) -> None:
        files = self.src_files.isChecked()
        needs_path = not self.src_catalog.isChecked()
        self.path_edit.setEnabled(needs_path and not self.busy)
        self.path_edit.setPlaceholderText(tr("abl.img") if files else tr("Backup folder or ROM"))
        self.cdt_edit.setVisible(files)
        self.confirm16.setVisible(files)
        self.get_btn.setEnabled(not self.busy and not self.blocked)
        ready = self.fix is not None and not fx.check_images(self.fix) and self.confirm.text().strip() == WORD
        self.fix_btn.setEnabled(not self.busy and not self.blocked and ready)
        self.close_btn.setText(tr("Stop") if self.busy else tr("Close"))

    def _browse(self) -> None:
        if self.src_backup.isChecked():
            path = QFileDialog.getExistingDirectory(self, tr("Your Android 16 backup"))
        else:
            path, _ = QFileDialog.getOpenFileName(self, tr("Android 16 ROM or abl.img"))
        if path:
            self.path_edit.setText(path)
            self.fix = None
            self._changed()

    def _close_or_stop(self) -> None:
        if self.busy:
            self.cancel.set()
            self.say("Stopping after the current step...")
        else:
            self.reject()

    def _job(self, fn, done) -> None:
        self.busy = True
        self.cancel.clear()
        self._changed()

        def finished(result):
            self.busy = False
            done(result)
            self._changed()

        def failed(exc):
            self.busy = False
            self.say(f"Stopped: {exc}")
            self._changed()

        self.win._dialog_job(fn, finished, failed, event=lambda line: self.say(str(line)))

    # --- images ----------------------------------------------------------------------------------------

    def get_images(self) -> None:
        self.fix = None
        path = self.path_edit.text().strip()
        work = self.work / datetime.now().strftime("%H%M%S")
        if self.src_catalog.isChecked():
            def fn(emit=None):
                from opx import catalog

                emit("Looking for PJZ110_16.0.10.501(CN01) in the catalog...")
                rel = fx.find_release(self.model, catalog.for_phone)
                if rel is None:
                    raise fx.FixBootError("The catalog doesn't list 16.0.10.501 (China) or 16.0.10.600 (Global). "
                                          + fx.MANUAL_HINT)
                emit(f"Taking abl and engineering_cdt from {rel.version} on the official server...")
                return fx.from_release(rel, work)
        elif self.src_backup.isChecked():
            def fn(emit=None):
                return fx.from_backup(path)
        elif self.src_rom.isChecked():
            def fn(emit=None):
                emit("Reading the ROM...")
                return fx.from_rom(path, work)
        else:
            cdt, confirmed = self.cdt_edit.text().strip(), self.confirm16.isChecked()

            def fn(emit=None):
                return fx.from_files(path, cdt, confirmed)
        self._job(fn, self._got)

    def _got(self, fix: fx.FixImages) -> None:
        self.fix = fix
        problems = fx.check_images(fix)
        self.say(f"Images: {fix.source}, Android build {fx.version_text(fix.version)}")
        for note in fix.notes:
            self.say(f"  {note}")
        for p in problems:
            self.say(f"  ! {p}")
        if not problems:
            self.say(f"  abl {fix.files['abl'].stat().st_size:,} bytes, engineering_cdt "
                     f"{fix.files['engineering_cdt'].stat().st_size:,} bytes: OK. Type {WORD} and press "
                     "Fix bootloader.")

    # --- fix -------------------------------------------------------------------------------------------

    def run_fix(self) -> None:
        if self.fix is None or self.adb is None:
            self.say("Connect the phone in Android (USB debugging on) first.")
            return
        fix, adb, profile, cancel = self.fix, self.adb, self.profile, self.cancel.is_set
        root = self.via_root.isChecked()
        saved = fx.default_save_dir()

        def fn(emit=None):
            if root:
                return fx.run_root(adb, Tool("fastboot"), profile, fix, saved, emit, cancel=cancel)
            return fx.run_fastbootd(adb, Tool("fastboot"), profile, fix, emit, cancel=cancel)

        self.confirm.clear()
        self.say("Fixing through " + ("root" if root else "fastbootd") + "...")
        self._job(fn, self._fixed)

    def _fixed(self, ok: bool) -> None:
        self.say("Done: bootloader fastboot works again." if ok else
                 "Written, but fastboot wasn't seen. Check the phone's screen.")
