"""Apps page: remove system apps for your user (debloat), and put them back."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opx import advice, debloatlists
from opx import apps as ap
from opx.gui import theme
from opx.gui.boxes import QCheckBox
from opx.gui.shell import action_bar, button_row
from opx.i18n import tr


def _scan_all(adb, keep):
    return ap.scan_apps(adb, keep, include_user=True)


def _apply(adb, serial, keep, packages: list[str], source: str):
    done, problems = ap.apply(adb, serial, packages, keep, source=source)
    return problems


def _change(adb, serial, keep, remove: list[str], restore: list[str]) -> list[str]:
    problems = []
    for p in remove:
        try:
            ap.remove(adb, serial, p, keep, "Apps page")
        except ap.AppError as e:
            problems.append(str(e))
    for p in restore:
        try:
            ap.restore(adb, serial, p, "Apps page")
        except ap.AppError as e:
            problems.append(str(e))
    return problems


class AppsTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.apps: list[ap.App] = []
        self.by_name: dict[str, ap.App] = {}
        self.loaded_for = None
        layout = QVBoxLayout(self)

        intro = QLabel(tr("Apps are only removed for your user: "
                          "nothing on the system partition changes, you can put them back here at any "
                          "time, and a factory reset brings them all back. Apps Android needs are locked."))
        intro.setWordWrap(True)
        theme.tone(intro, "muted")
        layout.addWidget(intro)

        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search names, packages and what they do"))
        self.search.textChanged.connect(self._fill)
        row.addWidget(self.search, 1)
        self.only_removed = QCheckBox(tr("Only removed"))
        self.only_removed.toggled.connect(self._fill)
        row.addWidget(self.only_removed)
        self.load_btn = QPushButton(tr("Load apps"))
        self.load_btn.clicked.connect(self.load)
        row.addWidget(self.load_btn)
        layout.addLayout(row)

        self.table = QTableWidget(0, 3)
        theme.table(self.table)
        self.table.setHorizontalHeaderLabels([tr("Package"), tr("What it is"), tr("State")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.refresh_buttons)
        self.table.setMinimumHeight(220)
        layout.addWidget(self.table, 1)

        self.remove_btn = QPushButton(tr("Remove selected"))
        self.remove_btn.clicked.connect(self.remove_selected)
        self.restore_btn = QPushButton(tr("Restore selected"))
        self.restore_btn.clicked.connect(self.restore_selected)
        self.restore_all_btn = QPushButton(tr("Restore all I removed"))
        self.restore_all_btn.clicked.connect(self.restore_all)
        self.import_btn = QPushButton(tr("Remove from list..."))
        self.import_btn.setToolTip(tr("Remove the apps in a shared debloat list (one package per line)"))
        self.import_btn.clicked.connect(lambda: self.remove_from_list())
        self.builtin_btn = QPushButton(tr("Built-in lists"))
        self.builtin_btn.setToolTip(tr("OP Debloater's lists for the system on this phone: look through one, then remove"))
        self.lists_menu = QMenu(self.builtin_btn)
        self.lists_menu.setToolTipsVisible(True)
        self.builtin_btn.setMenu(self.lists_menu)
        self.lists_for = ""  # "cn" or "glo", as the phone's system is
        self.export_btn = QPushButton(tr("Save my list..."))
        self.export_btn.setToolTip(tr("Save what you removed as a list to share or reuse"))
        self.export_btn.clicked.connect(self.export_list)
        self.undo_run_btn = QPushButton(tr("Restore last run"))
        self.undo_run_btn.setToolTip(tr("Put back everything the last debloat run removed"))
        self.undo_run_btn.clicked.connect(self.restore_last_run)
        self.builtin_btn.setProperty("menu", True)
        layout.addLayout(button_row(self.builtin_btn, self.import_btn, self.export_btn))
        self.footer = action_bar(self.remove_btn, self.restore_btn, self.undo_run_btn, self.restore_all_btn)

        # AI-assisted: export the phone's apps, let an AI (or anyone) recommend, import and apply
        self.ai_export_btn = QPushButton(tr("Export for AI..."))
        self.ai_export_btn.setToolTip(tr("Save this phone's apps (no serial, no personal data) with a prompt to "
                                         "paste into any AI; it answers with a list you can import"))
        self.ai_export_btn.clicked.connect(self.export_for_ai)
        self.ai_import_btn = QPushButton(tr("Import recommendations..."))
        self.ai_import_btn.setToolTip(tr("Load an AI's answer (or any list): matching apps are ticked by level"))
        self.ai_import_btn.clicked.connect(lambda: self.import_recommendations())
        self.ai_btn = QPushButton(tr("Let an AI do it..."))
        self.ai_btn.setToolTip(tr("Connect Claude, Codex, LM Studio, AnythingLLM, Hermes, OpenClaw ... : the AI looks at "
                                  "the phone's apps through OPxFlasher and debloats it with you"))
        self.ai_btn.clicked.connect(self.connect_ai)
        layout.addLayout(button_row(self.ai_btn, self.ai_export_btn, self.ai_import_btn))
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh_buttons()

    # --- the built-in lists ------------------------------------------------------

    def _rom(self) -> str:
        return debloatlists.rom_of(self.win.session.props) if self.win.session else "glo"

    def _offer_lists(self, rom: str) -> None:
        """This system's lists first, the other's below in a menu of their own."""
        if self.lists_for == rom:
            return
        self.lists_for = rom
        self.lists_menu.clear()
        for r in sorted(debloatlists.ROMS, key=lambda r: r != rom):
            name = debloatlists.ROMS[r]
            if r == rom:
                self.lists_menu.addSection(name)
                menu = self.lists_menu
            else:
                self.lists_menu.addSeparator()
                menu = self.lists_menu.addMenu(name)
                menu.setToolTipsVisible(True)
            for built_in in debloatlists.builtin(r):
                act = menu.addAction(built_in.title)
                act.setToolTip(built_in.about)
                act.setStatusTip(built_in.about)
                act.triggered.connect(lambda _=False, b=built_in: self.open_list(b))

    def open_list(self, built_in: debloatlists.BuiltinList) -> None:
        """What each app in it is, and whether it would go: nothing is removed before Remove is pressed."""
        planned = [p for p in ap.plan_recommendations(ap.recommended(built_in), self.apps) if p.status != "not installed"]
        title = f"{built_in.title}: {debloatlists.ROMS[built_in.rom]}"
        if not any(p.removable for p in planned):
            QMessageBox.information(self, title, tr(
                "None of the system apps on this phone is left to remove with this list. Apps you can uninstall on the "
                "phone itself aren't in it."))
            return
        self._review(planned, title, built_in.title, f"list: {title}")

    # --- state -----------------------------------------------------------------

    def _live(self) -> bool:
        return self.win.session is not None and not self.win.busy

    def refresh_buttons(self) -> None:
        live = self._live()
        self._offer_lists(self._rom())
        current = getattr(self.win.session, "serial", None)
        if self.apps and self.loaded_for != current and current is not None:
            self.apps, self.by_name, self.loaded_for = [], {}, None  # another phone: its list is stale
            self.table.setRowCount(0)
            self.status.setText("")
        loaded = live and self.loaded_for == current
        rows = self._selected()
        self.load_btn.setEnabled(live)
        self.remove_btn.setEnabled(loaded and any(not a.removed and not a.keep for a in rows))
        self.restore_btn.setEnabled(loaded and any(self._can_restore(a) for a in rows))
        mine = ap.removed_by_us(self.win.session.serial) if self.win.session else []
        self.restore_all_btn.setEnabled(loaded and bool(mine))
        self.export_btn.setEnabled(live and bool(mine))
        self.import_btn.setEnabled(loaded)
        self.builtin_btn.setEnabled(loaded)
        self.undo_run_btn.setEnabled(loaded and bool(ap.runs(self.win.session.serial)) if self.win.session else False)
        self.ai_export_btn.setEnabled(live)
        self.ai_import_btn.setEnabled(loaded)

    def _selected(self) -> list[ap.App]:
        out = []
        for r in sorted({i.row() for i in self.table.selectedIndexes()}):
            item = self.table.item(r, 0)
            app = self.by_name.get(item.text()) if item is not None else None
            if app is not None:
                out.append(app)
        return out

    def _fill(self) -> None:
        text = self.search.text().strip().lower()
        mine = set(ap.removed_by_us(self.win.session.serial)) if self.win.session else set()
        known = advice.catalog(self._rom())
        about = {a.package: f"{k.name}: {k.what}" for a in self.apps if (k := known.get(a.package))}
        shown = [a for a in self.apps if (not text or text in f"{a.package} {about.get(a.package, '')}".lower())
                 and (not self.only_removed.isChecked() or a.gone)]
        self.table.setRowCount(len(shown))
        for r, a in enumerate(shown):
            name = QTableWidgetItem(a.package)  # plain text only: no Python objects inside Qt items
            if a.keep:
                name.setToolTip(a.keep)
            state = "Removed" if a.removed else "Disabled" if a.disabled else "Paused" if a.suspended else "Installed"
            if a.package in mine:
                state += " (by OPxFlasher)" if a.gone else " (removed before, came back)"
            if a.keep:
                state = f"Locked: {a.keep.lower()}"
            st = QTableWidgetItem(state)
            if a.gone:
                st.setForeground(Qt.gray)
            what = QTableWidgetItem(about.get(a.package, ""))
            what.setToolTip(what.text() + ("\n" + tr("Be careful: some people need it.") if a.package in known
                                           and known[a.package].caution else ""))
            for column, item in enumerate((name, what, st)):
                self.table.setItem(r, column, item)
        self.refresh_buttons()

    # --- actions ----------------------------------------------------------------

    def load(self) -> None:
        from opx.gui.app import Job

        s = self.win.session
        if s is None:
            return
        self.load_btn.setEnabled(False)
        self.status.setText(tr("Reading the app list..."))
        self.win.run_job(Job(ap.scan_apps, s.adb, s.profile.keep_apps, False), self._loaded, self._failed)

    def _loaded(self, apps) -> None:
        self.apps = apps
        self.by_name = {a.package: a for a in apps}
        self.loaded_for = self.win.session.serial if self.win.session else None
        gone = sum(a.gone for a in apps)
        mine = set(ap.removed_by_us(self.loaded_for)) if self.loaded_for else set()
        back = [a.package for a in apps if a.package in mine and not a.gone]
        text = f"{len(apps)} system apps, {gone} removed or switched off for your user."
        if back:
            text += f" {len(back)} you removed before are active again."
            self.win.say("Active again on the phone (put back by a reset, an update or another tool): " + ", ".join(back))
        self.status.setText(text)
        self._fill()

    def _failed(self, exc: BaseException) -> None:
        self.status.setText(str(exc))
        self.win.say(f"Apps: {exc}")
        self.refresh_buttons()

    def _run(self, remove: list[str], restore: list[str]) -> None:
        from opx.gui.app import Job

        s = self.win.session
        self.win._set_busy(True)
        self.status.setText(tr("Working..."))
        self.win.run_job(Job(_change, s.adb, s.serial, s.profile.keep_apps, remove, restore),
                         lambda problems: self._changed(problems, remove, restore), self._change_failed)

    def _changed(self, problems: list[str], remove: list[str], restore: list[str]) -> None:
        self.win._set_busy(False)
        for p in remove:
            self.win.say(f"Removed {p} for your user")
        for p in restore:
            self.win.say(f"Restored {p}")
        for p in problems:
            self.win.say(f"Apps: {p}")
        if problems:
            QMessageBox.warning(self, tr("Apps"), "\n".join(problems))
        self.load()

    def _change_failed(self, exc: BaseException) -> None:
        self.win._set_busy(False)
        self._failed(exc)

    def remove_selected(self, _=None, packages: list[str] | None = None) -> None:
        packages = packages or [a.package for a in self._selected() if not a.removed and not a.keep]
        if not packages:
            return
        listed = "\n".join(packages[:25]) + ("\n..." if len(packages) > 25 else "")
        if QMessageBox.question(
                self, tr("Remove apps"),
                f"Remove {len(packages)} app(s) for your user?\n\n{listed}\n\n"
                "You can put them back with Restore. Removing the wrong app can break a feature "
                "(for example the camera or calls), so only remove apps you know.") != QMessageBox.Yes:
            return
        self._run(packages, [])

    def _can_restore(self, a) -> bool:
        """Removed or paused, or switched off by OPxFlasher (not what the phone itself has switched off)."""
        return a.removed or a.suspended or (a.disabled and a.package in ap.removed_by_us(self.win.session.serial))

    def restore_selected(self) -> None:
        packages = [a.package for a in self._selected() if self._can_restore(a)]
        if packages:
            self._run([], packages)

    def restore_all(self) -> None:
        packages = ap.removed_by_us(self.win.session.serial)
        if packages:
            self._run([], packages)

    def remove_from_list(self, path: Path | str | None = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, tr("Choose a debloat list"), "", "Text files (*.txt);;All files (*)")
            if not path:
                return
        try:
            wanted = ap.read_list(Path(path))
        except (OSError, UnicodeDecodeError, ap.AppError) as e:
            QMessageBox.warning(self, tr("Apps"), f"Can't use that list: {e}")
            return
        known = {a.package: a for a in self.apps}
        todo = [p for p in wanted if p in known and not known[p].removed and not known[p].keep]
        skipped = len(wanted) - len(todo)
        if skipped:
            self.win.say(f"Debloat list: {skipped} package(s) skipped (not on this phone, already removed or locked)")
        if not todo:
            QMessageBox.information(self, tr("Apps"), tr("Nothing in that list can be removed on this phone."))
            return
        self.remove_selected(packages=todo)

    def export_list(self) -> None:
        s = self.win.session
        path, chosen = QFileDialog.getSaveFileName(
            self, tr("Save debloat list"), "debloat.txt",
            "Text files (*.txt);;OP Debloater (*.json)")
        if not path:
            return
        label = f"Removed on {s.props.get('ro.product.model', '')}"
        if path.lower().endswith(".json") or "OP Debloater" in chosen:
            js, lst = ap.write_op_debloat(Path(path), ap.removed_by_us(s.serial), label, s.props)
            self.win.say(f"OP Debloater list saved: {js} (+ {lst.name})")
            return
        ap.write_list(Path(path), ap.removed_by_us(s.serial), label)
        self.win.say(f"Debloat list saved: {path}")

    # --- AI-assisted ------------------------------------------------------------------

    def restore_last_run(self) -> None:
        r = ap.runs(self.win.session.serial)
        mine = set(ap.removed_by_us(self.win.session.serial))
        packages = [p for p in (r[-1]["packages"] if r else []) if p in mine]
        if packages:
            self._run([], packages)

    def export_for_ai(self) -> None:
        from opx.gui.app import Job

        s = self.win.session
        if s is None:
            return
        model = (s.props.get("ro.product.model") or "phone").replace(" ", "_")
        path, _ = QFileDialog.getSaveFileName(self, tr("Export apps for AI"), f"{model}-apps.json", "JSON (*.json)")
        if not path:
            return
        self.status.setText(tr("Reading every app..."))

        def done(apps):
            import json

            from PySide6.QtWidgets import QApplication

            Path(path).write_text(json.dumps(ap.inventory(apps, s.props, s.access.usable), indent=1), "utf-8")
            prompt = ap.ai_prompt(s.props)
            Path(path).with_suffix(".prompt.txt").write_text(prompt, "utf-8")
            QApplication.clipboard().setText(prompt)
            self.status.setText(f"Saved {len(apps)} apps to {path}.")
            self.win.say(f"Apps exported for AI: {path} (prompt copied to the clipboard)")
            QMessageBox.information(
                self, tr("Export for AI"),
                f"Saved {Path(path).name} and {Path(path).with_suffix('.prompt.txt').name}.\n\n"
                "The prompt is on the clipboard: paste it into any AI chat, attach the JSON file, and save its answer "
                "as a .json file. Then press Import recommendations.")

        self.win.run_job(Job(_scan_all, s.adb, s.profile.keep_apps), done, self._failed)

    def import_recommendations(self, path: Path | str | None = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, tr("Choose recommendations"), "",
                                                  "Recommendations (*.json *.txt);;All files (*)")
            if not path:
                return
        try:
            recs = ap.read_recommendations(Path(path))
        except (OSError, UnicodeDecodeError, ap.AppError) as e:
            QMessageBox.warning(self, tr("Apps"), f"Can't use that file: {e}")
            return
        if not recs:
            QMessageBox.information(self, tr("Apps"), tr("No apps in that file."))
            return
        self._review(ap.plan_recommendations(recs, self.apps), Path(path).name, Path(path).stem,
                     f"recommendations: {Path(path).name}")

    def _review(self, planned: list[ap.Planned], title: str, label: str, source: str) -> None:
        from opx.gui.recommend_dialog import OP_DEBLOATER, RecommendDialog

        dlg = RecommendDialog(self, planned, title)
        result, ticked = dlg.exec(), dlg.ticked()
        dlg.deleteLater()
        if result == OP_DEBLOATER:
            self.send_to_op_debloater(ticked, label)
        elif result == RecommendDialog.Accepted:
            self._apply_run(ticked, source)

    def send_to_op_debloater(self, packages: list[str], label: str) -> None:
        """Rooted phones: the OP Debloater module removes them (systemless, its own undo, re-apply after OTA)."""
        import tempfile

        from opx.gui.app import Job

        s = self.win.session
        if s is None or not packages:
            return
        status = ap.op_debloater_status(s.adb)
        installed = status == "ready"
        run = False
        if installed:
            run = QMessageBox.question(
                self, tr("OP Debloater"),
                f"OP Debloater is installed. Send {len(packages)} app(s) to it and remove them now?\n\n"
                "Yes: the module removes them (undo from its WebUI > Undo).\n"
                "No: only copy the list to the phone, to import in the module later.") == QMessageBox.Yes
        work = Path(tempfile.mkdtemp(prefix="opx-opdebloat-"))

        def done(out):
            where = f"{out['json']} and profile {out['profile']}"
            if out["ran"]:
                removed, skipped, failed = out["removed"], out["skipped"], out["failed"]
                text = f"OP Debloater removed {len(removed)} of {out['count']} app(s)."
                if skipped:
                    text += f"\n\nSkipped ({len(skipped)}):\n" + "\n".join(skipped[:25])
                if failed:
                    text += f"\n\nFailed ({len(failed)}):\n" + "\n".join(failed[:25])
                text += "\n\nUndo it from the module's WebUI (Undo) or with:\n" + ap.OP_DEBLOAT_UNDO
                self.win.say(f"OP Debloater: {len(removed)} removed, {len(skipped)} skipped, {len(failed)} failed; "
                             f"list at {where}\n{out.get('output', '')}")
                (QMessageBox.warning if failed or not removed else QMessageBox.information)(
                    self, tr("OP Debloater"), text)
                self.load()
            else:
                self.win.say(f"List copied for OP Debloater: {where}")
                QMessageBox.information(
                    self, tr("OP Debloater"),
                    f"Copied to the phone: {out['json']}\nIt's also the custom profile {out['profile']}.\n\n"
                    + ("Open OP Debloater's WebUI > Import (or Profiles) to apply it." if installed else
                       ap.OP_STATUS_TEXT[status] + " Then import this list in OP Debloater's WebUI."))

        self.win.run_job(Job(ap.send_to_op_debloat, s.adb, packages, label, s.props, work, run, s.serial, "Apps page"), done, self._failed)

    def _apply_run(self, packages: list[str], source: str) -> None:
        from opx.gui.app import Job

        if not packages:
            return
        s = self.win.session
        self.win._set_busy(True)
        self.status.setText(tr("Working..."))
        self.win.run_job(Job(_apply, s.adb, s.serial, s.profile.keep_apps, packages, source),
                         lambda problems: self._changed(problems, packages, []), self._change_failed)

    def connect_ai(self) -> None:
        from opx.gui.ai_dialog import AiDialog

        dialog = AiDialog(self.win)
        dialog.exec()
        dialog.deleteLater()
