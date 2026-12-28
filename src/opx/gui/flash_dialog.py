"""The window before anything is written to the phone: what it needs to know, one question at a time."""

from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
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
from opx.gui.pointer import Pointer
from opx.gui.route_box import RouteBox
from opx.gui.shell import FlowLayout, Tile, breakable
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


class AskCard(QFrame):
    """One thing the flash needs from its owner: asked, or answered (one line with a tick and Change)."""

    def __init__(self, key: str, number: int):
        super().__init__()
        self.setObjectName("stepCard")
        self.key, self.number = key, number
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 14, 11)
        row.setSpacing(12)
        self.mark = QLabel()
        self.mark.setObjectName("stepMark")
        self.mark.setFixedSize(28, 28)
        self.mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(5)
        self.title, self.text = QLabel(), QLabel()
        self.title.setObjectName("stepTitle")
        self.title.setMinimumHeight(28)
        for w in (self.title, self.text):
            w.setWordWrap(True)
            words.addWidget(w)
        self.answer_box = QWidget()
        self.tiles = FlowLayout(spacing=10, cell=225)
        self.answer_box.setLayout(self.tiles)
        self.tiles.setContentsMargins(0, 6, 0, 2)
        self.words = words
        words.addWidget(self.answer_box)
        self.extra = QVBoxLayout()  # belongs to this question and stays in view when it's answered
        words.addLayout(self.extra)
        row.addLayout(words, 1)
        self.change = QPushButton(tr("Change"))
        self.change.setAutoDefault(False)
        row.addWidget(self.change, 0, Qt.AlignmentFlag.AlignTop)
        self.buttons: dict[str, Tile] = {}

    def offer(self, name: str, icon: str, title: str, text: str, chosen) -> Tile:
        tile = Tile(icon, title, text, checkable=False)
        tile.setAutoDefault(False)
        tile.clicked.connect(chosen)
        self.buttons[name] = tile
        self.tiles.addWidget(tile)
        return tile

    def show_state(self, state: str, title: str, text: str = "", level: str = "muted", can_change: bool = True) -> None:
        """`state`: now, done or later."""
        theme.fill(self.mark, {"now": "now", "done": "good"}.get(state, ""))
        theme.fill(self, "now" if state == "now" else "")
        self.mark.setText("✓" if state == "done" else str(self.number))
        self.title.setText(title)
        theme.tone(self.title, "muted" if state == "later" else level if level == "bad" and state == "now" else "")
        self.text.setText(text)
        theme.tone(self.text, level)
        self.text.setVisible(bool(text) and state == "now")
        self.answer_box.setVisible(state == "now" and any(not b.isHidden() for b in self.buttons.values()))
        self.change.setVisible(state == "done" and can_change)
        self.change.setAccessibleName(tr("Change") + ": " + title)
        self.setAccessibleName(title + (": " + text if state == "now" else ""))


class FlashDialog(Dialog):
    """Asks only what has to be asked, one question after the other. The rest is chosen already and can be changed
    under More options. The button at the bottom always leads on: to the next question, or into the flash."""

    def __init__(self, parent, rom: RomInfo, device: pn.DeviceState, report: pn.Report, backup_hint: str = "",
                 restoring: bool = False):
        super().__init__(parent)
        from opx import arb

        self.rom, self.device, self.report = rom, device, report
        self.plan: fl.FlashPlan | None = None
        self.quick = arb.quick(rom, report, device, restoring)
        self.agreed: tuple | None = None  # what the owner agreed to at the end; anything else asks again
        self.reopened: set[str] = set()  # answered, but the owner wants to change it
        self._filling = False
        self.setWindowTitle(tr("Flash firmware"))
        self.resize(820, 720)
        outer = QVBoxLayout(self)

        top = QHBoxLayout()
        head = QLabel(f"<b>{tr('Flash')} {escape(rom.path.name)}</b><br>{tr('to')} {escape(device.label)}")
        head.setWordWrap(True)
        self.count = QLabel()
        theme.tone(self.count, "muted")
        top.addWidget(head, 1)
        top.addWidget(self.count, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top)

        self.content = QWidget()
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(9, 9, 17, 9)  # room for the ring around a card
        layout.setSpacing(10)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.content)
        outer.addWidget(self.scroll, 1)
        self._growing = QTimer(self, interval=250, singleShot=True)  # texts get their height a moment later
        self.scroll.verticalScrollBar().rangeChanged.connect(
            lambda *_: self._go_to_current() if self._growing.isActive() else None)

        # something no answer here can solve: always on top, never only in the small print
        self.trouble = QLabel()
        self.trouble.setObjectName("verdict")
        self.trouble.setWordWrap(True)
        theme.fill(self.trouble, "bad")
        self.trouble.hide()
        layout.addWidget(self.trouble)

        self._make_answers(backup_hint)
        self.cards: dict[str, AskCard] = {}
        self._make_cards(layout)

        # everything that's chosen already
        chosen_row = QHBoxLayout()
        self.chosen = QLabel()
        self.chosen.setWordWrap(True)
        theme.tone(self.chosen, "muted")
        self.more_btn = QPushButton()
        self.more_btn.setAutoDefault(False)
        self.more_btn.clicked.connect(lambda: self.show_more(self.more_box.isHidden()))
        chosen_row.addWidget(self.chosen, 1)
        chosen_row.addWidget(self.more_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(chosen_row)
        self.more_box = QWidget()
        self._make_more(self.more_box)
        layout.addWidget(self.more_box)
        layout.addStretch(1)
        self.pointer = Pointer(self.content)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        theme.tone(self.hint, "soft")
        btns = QHBoxLayout()
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        self.start_btn = QPushButton()
        self.start_btn.clicked.connect(self.accept)
        for b in (cancel, self.start_btn):
            b.setAutoDefault(False)  # Enter in a text field doesn't start a flash
        btns.addWidget(self.hint, 1)
        btns.addWidget(cancel)
        btns.addWidget(self.start_btn)
        outer.addLayout(btns)

        extra = [b for b in (self.keep_region_box, self.variant_box, self.not_updated_box, self.hw_cn,
                             self.hw_global, self.route_rec) if b is not None]
        for cb in [*self.optional_boxes.values(), self.wipe_box, self.reboot_box, self.fastbootd_box,
                   self.keep_recovery_box, self.keep_logo_box, self.keep_modem, self.slot_switch_box, self.no_backup,
                   *extra]:
            cb.toggled.connect(self.refresh)
        for edit in (self.backup_edit, self.net_edit):
            if edit is not None:
                edit.textChanged.connect(self.refresh)
        self.confirm_edit.textChanged.connect(self._typed)
        self.show_more(False)
        self.refresh()

    # --- the questions ----------------------------------------------------------

    def _make_answers(self, backup_hint: str) -> None:
        """The answers themselves, out of view: the cards set them, options() reads them."""
        self.answers = QWidget(self)
        self.answers.hide()
        lay = QVBoxLayout(self.answers)
        self.backup_edit = QLineEdit(backup_hint)
        self.no_backup = QCheckBox(tr("Flash without a backup: I agree with the risk"))
        self.variant = fl.overridable_blocks(self.report, fl.OVERRIDE_VARIANT)
        # different variant of the same phone: the user must say yes (default: no)
        self.variant_box = QCheckBox(tr("Yes, I want to flash this other variant")) if self.variant else None
        # full ROM restore with the phone not in Android: user confirms no update since the backup
        self.unknown_fw = fl.overridable_blocks(self.report, fl.OVERRIDE_UNKNOWN_FIRMWARE)
        self.not_updated_box = (QCheckBox(tr("This phone has NOT installed any update since this backup"))
                                if self.unknown_fw else None)
        # anti-rollback the app can't read or trust: the user's own, deliberate confirmation
        self.arb_accepted = False
        self.arb_blocks = [c for key in fl.RISK_OVERRIDES for c in fl.overridable_blocks(self.report, key)]
        self.arb_details = [f"{c.name}: {c.detail.split('.')[0]}." for c in self.arb_blocks]

        # China hardware: from Android 17 the ROM's own fastboot breaks on it (OnePlus 13 PJZ110)
        prof, rom = self.device.profile, self.rom
        self.keep_modem = KeepModem()  # both routes, too
        self.modem_note = QLabel()
        self.modem_note.setWordWrap(True)
        theme.tone(self.modem_note, "warn")
        self.modem_note.hide()
        self.hold = None
        if modemhold.concerns_rom(prof, rom):
            self.hold = modemhold.choice(prof, self.device.facts.get("build", ""),
                                         self.device.facts.get("serial", ""), rom.product)
        self.hw_cn: QRadioButton | None = None
        self.hw_global: QRadioButton | None = None
        self.hw_serial = self.device.facts.get("serial", "")
        self.hw_group = QButtonGroup(self)
        self.hw_why = ""  # how the answer is known without asking
        if fl.needs_hardware_choice(prof, fl._major(getattr(rom, "android", ""))):
            self.hw_cn, self.hw_global = (QRadioButton(t) for t in hwm.choice_texts(prof))
            for rb in (self.hw_cn, self.hw_global):
                self.hw_group.addButton(rb)
                lay.addWidget(rb)
            chosen = hwm.get(self.hw_serial)
            if chosen:  # the owner set it on the Phone page, or here for an earlier flash: don't ask again
                (self.hw_cn if hwm.flash_mode(chosen) == "cn" else self.hw_global).setChecked(True)
                for rb in (self.hw_cn, self.hw_global):
                    rb.setEnabled(False)
                self.hw_why = tr("remembered")
            elif hwm.model_hint(self.device.facts.get("model", "")) == "cn":
                self.hw_cn.setChecked(True)
                self.hw_why = self.device.facts.get("model", "")
            for rb in (self.hw_cn, self.hw_global):
                rb.toggled.connect(self._remember_hardware)
        for w in (self.backup_edit, self.no_backup, self.variant_box, self.not_updated_box):
            if w is not None:
                lay.addWidget(w)

    def _make_cards(self, layout) -> None:
        def card(key: str) -> AskCard:
            c = AskCard(key, len(self.cards) + 1)
            c.change.clicked.connect(lambda: self.reopen(key))
            self.cards[key] = c
            layout.addWidget(c)
            return c

        if self.variant_box is not None:
            card("variant").offer("yes", "signal", tr("Yes, change it"),
                                  tr("The phone becomes the other model"), lambda: self._answer("variant"))
        if self.not_updated_box is not None:
            card("not_updated").offer("yes", "check", tr("No update since then"),
                                      tr("Not sure? Then cancel: an older build can damage the phone for good"),
                                      lambda: self._answer("not_updated"))
        if self.hw_cn is not None:
            c = card("hardware")
            china, other = hwm.choice_texts(self.device.profile)
            for name, text in (("cn", china), ("global", other)):
                title, _, more = text.partition(" (")
                c.offer(name, "phone", title, more.rstrip(")"), lambda _c=False, n=name: self._answer("hardware", n))
            c.extra.addWidget(self.keep_modem)
            c.extra.addWidget(self.modem_note)
        c = card("backup")
        c.offer("use", "backup", tr("Use this one"), "", lambda: self._answer("backup", "use"))
        c.offer("signal", "signal", tr("Use it for my signal files"),
                tr("It can't bring the phone back: I agree with that risk"), lambda: self._answer("backup", "signal"))
        c.offer("pick", "folder", tr("Choose my backup..."), tr("A Critical or Full backup of this phone"), self._browse)
        c.offer("none", "flash", tr("Go without a backup"), tr("I agree with the risk"),
                lambda: self._answer("backup", "none"))
        if self.arb_details and not self.quick.ok:
            card("arb").offer("read", "shield", tr("Read the warning..."), tr("It takes a minute"), self._ask_arb)
        c = card("agree")
        c.offer("yes", "check", tr("I understand, go ahead"), tr("I flash at my own risk"), lambda: self._answer("agree"))
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        theme.tone(self.notes, "soft")
        self.confirm_row = QWidget()
        row = QHBoxLayout(self.confirm_row)
        row.setContentsMargins(0, 4, 0, 0)
        row.addWidget(QLabel(tr("Type FLASH to confirm:")))
        self.confirm_edit = QLineEdit()
        self.confirm_edit.setPlaceholderText("FLASH")
        self.confirm_edit.setMaximumWidth(180)
        row.addWidget(self.confirm_edit)
        row.addStretch(1)
        c.words.insertWidget(c.words.indexOf(c.answer_box), self.notes)  # read first, then agree
        c.extra.addWidget(self.confirm_row)

    def _answer(self, key: str, value: str = "") -> None:
        """A click on one of a card's answers."""
        self._filling = True  # one new plan at the end
        self.reopened.discard(key)
        if key == "variant":
            self.variant_box.setChecked(True)
        elif key == "not_updated":
            self.not_updated_box.setChecked(True)
        elif key == "hardware":
            for rb in (self.hw_cn, self.hw_global):
                rb.setEnabled(True)
            self.hw_why = ""
            (self.hw_cn if value == "cn" else self.hw_global).setChecked(True)
        elif key == "backup":
            if value == "none":
                self.backup_edit.clear()
            self.no_backup.setChecked(value in ("none", "signal"))
        self._filling = False
        self.refresh()
        if key == "agree":
            self.agreed = self._what()
            self.refresh()
        self._go_to_current(focus=True)

    def reopen(self, key: str) -> None:
        """Change: ask this one again."""
        if key == "agree":
            self.agreed = None
            self.confirm_edit.clear()
        elif key == "arb":
            self.arb_accepted = False
        elif key == "variant":
            self.variant_box.setChecked(False)
        elif key == "not_updated":
            self.not_updated_box.setChecked(False)
        else:  # its last answer stays filled in, but doesn't count until it's answered again
            self.reopened.add(key)
        self.refresh()
        self._go_to_current(focus=True)

    def _backup_folder(self) -> Path | None:
        text = self.backup_edit.text().strip()
        return Path(text) if text else None

    def _backup_problems(self) -> list[str]:
        return fl.check_backup(self._backup_folder(), self.device.facts, self.device.profile)

    def _answered(self, key: str) -> bool:
        if key in self.reopened:
            return False
        if key == "variant":
            return self.variant_box.isChecked()
        if key == "not_updated":
            return self.not_updated_box.isChecked()
        if key == "hardware":
            return self.hw_cn.isChecked() or self.hw_global.isChecked()
        if key == "backup":
            return self.no_backup.isChecked() or not self._backup_problems()
        if key == "arb":
            return self.arb_accepted
        return self.agreed is not None

    @property
    def _type_it(self) -> bool:
        """FLASH is typed when data gets erased, or when the phone's version couldn't be compared with the ROM's."""
        return self.wipe_box.isChecked() or not self.quick.ok

    def _what(self) -> tuple:
        """What exactly the owner agrees to: every step, what's kept and erased, and every note about it."""
        return (self.route, self._type_it, self.wipe_box.isChecked(), tuple(self._steps()), tuple(self._notes()))

    def _steps(self) -> list[str]:
        return self.recovery_steps() if self.route == ROUTE_RECOVERY else [s.label for s in self.plan.steps]

    def _notes(self) -> list[str]:
        if self.route == ROUTE_RECOVERY:
            return [tr("The installer on the phone checks everything again before writing (same variant, not older, "
                       "every file's SHA-256). Your data and your custom recovery stay.")]
        return list(self.plan.warnings)

    def _typed(self, text: str) -> None:
        self.agreed = self._what() if text.strip() == "FLASH" else None
        self.refresh()

    def _show_cards(self) -> None:
        facts, prof = self.device.facts, self.device.profile
        now = next((k for k in self.cards if not self._answered(k)), "")
        self.current = now
        for key, card in self.cards.items():
            done = self._answered(key)
            state = "done" if done else "now" if key == now else "later"
            title, text, level, can_change = "", "", "muted", True
            if key == "variant":
                to, frm = prof.variant_name(self.rom.product), prof.variant_name(facts.get("product", ""))
                title = tr("Becomes") + f" {to}" if done else tr("Change this phone to another model?")
                text = tr("The ROM is for") + f" {to}, " + tr("your phone is") + f" {frm}. " + tr(
                    "That changes its region, erases its data, and mobile network may need your own signal files.")
                level = "warn"
            elif key == "not_updated":
                title = tr("No update since this backup") if done else tr("Any update since this backup was made?")
                text, level = self.unknown_fw[0].detail, "warn"
            elif key == "hardware":
                chosen = self.hw_cn if self.hw_cn.isChecked() else self.hw_global
                title = (chosen.text().partition(" (")[0] + (f" ({self.hw_why})" if self.hw_why else "") if done
                         else tr("Which hardware is your phone?"))
                text = tr("How it was sold, not what it runs now. A phone from China stays China hardware after "
                          "converting. The wrong answer can leave you without fastboot. Asked once, then remembered.")
            elif key == "backup":
                title, text, level = self._backup_words(done, card)
            elif key == "arb":
                title = tr("Anti-rollback: risk accepted") if done else tr("Is this ROM really not older?")
                text = (self.quick.why + " " if self.quick.why else "") + tr(
                    "OPxFlasher can't check it here, and older firmware can break the phone for good. Read the warning "
                    "and accept the risk yourself.")
                level, can_change = "bad", False
            elif key == "agree":
                title, text, level = self._agree_words(done)
                self.notes.setText("\n".join(f"• {n}" for n in self._notes()))
                self.notes.setVisible(state == "now" and bool(self._notes()))
                self.confirm_row.setVisible(state == "now" and self._type_it)
                card.buttons["yes"].setVisible(not self._type_it)
            card.show_state(state, title, text, level, can_change)
        left = sum(not self._answered(k) for k in self.cards)
        self.count.setText(f"{len(self.cards) - left} " + tr("of") + f" {len(self.cards)} " + tr("answered"))

    def _backup_words(self, done: bool, card: AskCard) -> tuple[str, str, str]:
        folder = self._backup_folder()
        problems = self._backup_problems() if folder is not None else []
        network = bool(problems) and all(p.startswith("Use a Critical or Full backup") for p in problems)
        for name, there in (("use", folder is not None and not problems),
                            ("signal", network and fl.region_change(self.report))):
            card.buttons[name].setVisible(there)
        card.buttons["use"].text_label.setText(breakable(folder.name) if folder is not None else "")
        if done:
            if not self.no_backup.isChecked():
                return tr("Backup") + f": {breakable(folder.name)}", "", "muted"
            return (tr("No full backup, only my signal files") if folder is not None else tr("Without a backup")), "", "muted"
        if problems:
            return tr("Which backup is this phone's?"), " ".join(problems), "warn"
        text = tr("With it you can go back if something goes wrong. No backup yet? Cancel and make one on the Backup "
                  "page (needs root).")
        if fl.region_change(self.report):
            text += " " + tr("Your signal files come from it too: without them mobile network may not work afterwards.")
        return tr("Do you have a backup of this phone?"), text, "muted"

    def _agree_words(self, done: bool) -> tuple[str, str, str]:
        wipe = self.wipe_box.isChecked()
        if done:
            return (tr("Erase everything and flash: confirmed") if wipe else tr("Read and understood")), "", "muted"
        v = self.quick.validation if self.quick.ok else None
        versions = tr("Phone") + f" {v.installed}, " + tr("ROM") + f" {v.rom_version}. " if v is not None else ""
        if wipe:
            return (tr("This erases everything on the phone"),
                    versions + tr("Photos, apps, accounts, all of it. Copy what you need to the PC first."), "bad")
        title = (tr("Ready to flash?") if v is None else
                 tr("This ROM is the version you have") if v.result == "same" else tr("This ROM is newer than your phone's"))
        return title, versions + tr("Your apps and data stay. Don't unplug the phone until it's done."), "muted"

    def _go_to_current(self, focus: bool = False) -> None:
        """Bring the next question into view, and the keyboard with it."""
        card = self.cards.get(self.current)
        target = self.trouble if card is None and not self.trouble.isHidden() else card or self.start_btn
        if target is not self.start_btn:
            self.content.layout().activate()
            self.scroll.ensureWidgetVisible(target, 0, 14)
        if not focus:
            return
        self._growing.start()
        if card is None:
            self.scroll.setFocus()  # not the start button: a key pressed twice mustn't start a flash
        elif card.key == "agree" and self._type_it:
            self.confirm_edit.setFocus()
        else:
            next((b for b in card.buttons.values() if not b.isHidden()), card.change).setFocus()

    # --- what's chosen already --------------------------------------------------

    def show_more(self, on: bool) -> None:
        self.more_box.setVisible(on)
        self.more_btn.setText(tr("Fewer options") if on else tr("More options"))

    def _chosen_text(self) -> str:
        """The choices nobody had to make, in one line."""
        wipe = self.wipe_box.isChecked()
        parts = [tr("installed inside your custom recovery") if self.route == ROUTE_RECOVERY else tr("flashed from the PC"),
                 tr("all data erased") if wipe else tr("apps and data stay")]
        if self.route == ROUTE_PC:
            if any(cb.isChecked() for cb in self.optional_boxes.values()):
                parts.append(tr("signal files from the ROM"))
            elif self.options().restore_from_backup:
                parts.append(tr("your own signal files"))
            if self.keep_recovery_box.isChecked():
                parts.append(tr("your recovery kept if possible"))
            if self.slot_switch_box.isChecked():
                parts.append(tr("written to the other slot"))
        if self.keep_logo_box.isChecked():
            parts.append(tr("your boot logo kept"))
        if self.reboot_box.isChecked():
            parts.append(tr("restart when done"))
        return tr("Already chosen:") + " " + ", ".join(parts) + "."

    def _make_more(self, box: QWidget) -> None:
        device, report = self.device, self.report
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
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

        # plan preview
        layout.addWidget(QLabel(tr("What will happen:")))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(220)
        layout.addWidget(self.preview, 1)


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
        """The comparison for the long warning: the one just made with the phone in Android, else a saved one."""
        from opx import arb

        return self.quick.validation or arb.saved_for(self.device.facts.get("serial", ""), self.rom.path.name)

    def _compare_typed_build(self, build: str):
        """The installed build as the owner typed it (phone in fastboot only), against this ROM."""
        from opx import arb

        v = arb.validate(self.rom, {"ro.build.display.id": build}, self.device.facts.get("serial", ""))
        v.detail += " " + tr("(Installed build as you typed it.)")
        arb.save(v)
        return v

    def _ask_arb(self) -> None:
        from opx.gui.arb_dialog import ArbRiskDialog

        validate = getattr(self.parent(), "validate_arb_now", None)
        dialog = ArbRiskDialog(self, self.arb_details, validation=self._validation(),
                               validate=(lambda: validate(self.rom)) if validate else None,
                               compare=self._compare_typed_build)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.accept_arb()
            self._go_to_current(focus=True)

    def accept_arb(self) -> None:
        """The user went through the anti-rollback warning and accepted the risk."""
        self.arb_accepted = True
        self.refresh()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Choose your backup of this phone"), self.backup_edit.text())
        if folder:
            self.no_backup.setChecked(False)
            self.reopened.discard("backup")
            self.backup_edit.setText(folder)
            self.refresh()
            self._go_to_current(focus=True)

    def _remember_hardware(self, checked: bool) -> None:
        if not checked or not self.hw_serial:
            return
        if self.hw_cn.isChecked():
            hwm.put(self.hw_serial, "cn")
        elif hwm.flash_mode(hwm.get(self.hw_serial)) != "global":  # Europe, India ... set before stay as they are
            hwm.put(self.hw_serial, "glo")

    def options(self) -> fl.FlashOptions:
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
            # the short way covers one thing only: anti-rollback numbers that can't be read
            overrides=(list(fl.RISK_OVERRIDES) if self.arb_accepted else
                       [fl.OVERRIDE_QCOM_UNVALIDATED] if self.quick.ok and self.agreed is not None else [])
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

    def _prepare(self) -> None:
        backup = self.backup_edit.text().strip()
        self.plan = fl.prepare(self.rom, self.report, self.device, self.options(), Path(backup) if backup else None)

    def _unsolved(self) -> list[str]:
        """What stops the flash and isn't one of the open questions."""
        asked: set[str] = set()
        blocks = {"variant": self.variant, "not_updated": self.unknown_fw, "arb": self.arb_blocks,
                  "agree": self.arb_blocks if self.quick.ok else []}
        question = fl.HARDWARE_QUESTION.partition("{")[0]
        for key in self.cards:
            if not self._answered(key):
                asked.update(f"{c.name}: {c.detail}" for c in blocks.get(key, []))
                if key == "backup":
                    asked.update(self._backup_problems())
        older = self.quick.validation if not self.quick.ok else None
        return ([older.detail] if older is not None and older.result == "older" else []) + [
                p for p in self.plan.problems
                if p not in asked and not (p.startswith(question) and not self._answered("hardware"))]

    @property
    def ready(self) -> bool:
        """Everything answered for exactly this plan, and nothing stops it. The only way into a flash."""
        return bool(self.plan is not None and self.plan.ok and self.agreed is not None and self.agreed == self._what()
                    and not self._unsolved() and all(self._answered(k) for k in self.cards))

    def accept(self) -> None:
        if self.ready:
            super().accept()
            return
        self.guide()

    def guide(self) -> None:
        """Show what's missing: the next question, or what has to be fixed."""
        card = self.cards.get(self.current)
        if not self.trouble.isHidden():
            self.show_more(True)
            self.scroll.ensureWidgetVisible(self.trouble, 0, 14)
            self.pointer.point(self.trouble)
            self.hint.setText(tr("This has to be fixed first. The options below may help, or choose another ROM."))
        elif card is not None:
            self._go_to_current(focus=True)
            self.hint.setText(tr("Still needed:") + " " + card.title.text())
        self.pointer.nudge()

    def refresh(self) -> None:
        if self._filling:
            return
        hold = self.hold if self.hw_cn is not None and self.hw_cn.isChecked() else None
        self._filling = True  # its default isn't a click: one new plan is enough
        self.keep_modem.offer(hold)
        if hold is not None and not any(i.partition == "modem" for i in self.report.items):
            self.keep_modem.setChecked(True)  # a zip that was made without the modem
            self.keep_modem.setEnabled(False)
        self.modem_note.setText(hold.text if hold else "")
        self.modem_note.setVisible(hold is not None)
        self.route = ROUTE_RECOVERY if self.route_rec is not None and self.route_rec.isChecked() else ROUTE_PC
        for w in (self.preset_box, *self.pc_only):
            w.setVisible(self.route == ROUTE_PC)
        if self.keep_region_box is not None:  # the recovery zip never writes backup files
            self.keep_region_box.setEnabled(self.route == ROUTE_PC)
        if self.route == ROUTE_RECOVERY:
            # nothing hidden may still change what's written: no wipe, none of the ROM's region files
            for w in (self.wipe_box, self.slot_switch_box, *self.optional_boxes.values(),
                      *([self.keep_region_box] if self.keep_region_box is not None else [])):
                w.setChecked(False)
        self._prepare()
        if self.agreed is not None and self.agreed != self._what():
            self.agreed = None  # something else would be written now than what was agreed to
            self.confirm_edit.clear()
            self._prepare()
        self._filling = False
        self._show_cards()
        self._show_plan()
        if self.keep_region_box is not None:
            self._sync_warn_only()
        self._sync_presets()

    def _show_plan(self) -> None:
        unsolved = self._unsolved()
        self.trouble.setText(tr("This can't be flashed yet:") + "\n" + "\n".join(f"• {p}" for p in unsolved))
        self.trouble.setVisible(bool(unsolved))
        lines = [f"{i:>2}. {s}" for i, s in enumerate(self._steps(), 1)]
        if self.plan.problems:
            lines += ["", tr("Still open:")] + [f"  - {p}" for p in self.plan.problems]
        else:
            lines += ["", tr("All checks passed.")]
        if self.wipe_box.isChecked():
            lines.append(tr("All data on the phone will be erased."))
        lines += [f"Note: {n}" for n in self._notes()]
        self.preview.setPlainText("\n".join(lines))
        self.chosen.setText(self._chosen_text())
        ready = self.ready
        self.start_btn.setText(tr("Start flashing") if ready else tr("Show me what's wrong") if unsolved
                               else tr("Show me what's next"))
        theme.role(self.start_btn, "primary" if ready else "")
        self.hint.setText(tr("Everything's answered. This writes to the phone.") if ready else "")
        self.pointer.point(self.trouble if unsolved else self.cards.get(self.current))
