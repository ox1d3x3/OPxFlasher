"""Nothing is cut off: every page and window fits its text at small sizes and with larger fonts."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QPushButton, QScrollArea  # noqa: E402
from test_gui import settle, until, window  # noqa: E402, F401

from opx import presets  # noqa: E402


@pytest.fixture
def styled(window):  # noqa: F811
    from opx.gui import theme

    app, win = window
    for _ in range(12):  # a busy CI machine: the fake phone can take more than one round to connect
        if win.session is not None and not win.busy:
            break
        settle(app)
    assert win.session is not None, win.log.toPlainText()
    app.setStyle("Fusion")
    theme.apply(app, "dark")
    yield app, win
    app.setStyleSheet("")


def cut_off(top) -> list[str]:
    """Visible widgets narrower than their text needs, or sticking out of what holds them."""
    bad = []
    for w in top.findChildren(QAbstractButton) + top.findChildren(QLabel):
        if not w.isVisible() or w.size().isEmpty():
            continue
        need = w.minimumSizeHint()
        if isinstance(w, QPushButton) and w.text():
            need = w.sizeHint()
        text = getattr(w, "text", str)()
        if w.width() < need.width() or (w.hasHeightForWidth() and w.height() < w.heightForWidth(w.width())):
            bad.append(f"{type(w).__name__} {text[:40]!r}: {w.width()}x{w.height()}, needs {need.width()}x{need.height()}")
        holder = w.parentWidget()
        if holder is not None and not holder.rect().adjusted(-1, -1, 1, 1).contains(w.geometry()):
            bad.append(f"{type(w).__name__} {text[:40]!r} sticks out: {w.geometry()} in {holder.rect()}")
    for area in top.findChildren(QScrollArea):
        if area.isVisible() and area.widget().width() > area.viewport().width():
            bad.append(f"page wider than its window: {area.widget().width()} > {area.viewport().width()}")
    return bad


def bigger(app, points: int) -> None:
    app.setStyleSheet(app.styleSheet().replace("font-size: 10pt", f"font-size: {points}pt"))


@pytest.mark.parametrize("size, points", [((1180, 800), 10), ((900, 620), 10), ((900, 620), 13), ((1460, 800), 10),
                                          ((1460, 800), 13)])
def test_no_page_cuts_off_its_text(styled, size, points):
    app, win = styled
    if points != 10:
        bigger(app, points)
    win.show()
    win.resize(*size)
    assert (win.width(), win.height()) == size  # fits a small laptop screen
    problems = []
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        settle(app, 3)
        problems += [f"{win.tabs.tabText(i)}: {p}" for p in cut_off(win)]
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("region", [False, True])
def test_flash_window_fits_and_presets_fill_it_in(styled, adb_env, tmp_path, region):  # noqa: F811
    import romfactory as rf
    from test_plan import put, rom_zip, sized

    from opx.gui.flash_dialog import FlashDialog

    app, win = styled
    for slot in ("_a", "_b"):
        put(adb_env, f"vbmeta{slot}", sized(rf.build_vbmeta(2)))
    win.rom_edit.setText(str(rom_zip(tmp_path, product="CPH2653" if region else "PJZ110").path))
    win.check_rom()
    for _ in range(12):  # a busy CI machine can need more than one round
        settle(app)
        if win.report is not None:
            break
    assert win.report is not None, win.log.toPlainText()
    d = FlashDialog(win, win.check_rom_obj, win.check_device, win.report, "")
    d.show()
    settle(app, 3)
    assert not cut_off(d), "\n".join(cut_off(d))
    lit = lambda: [k for k, t in d.preset_tiles.items() if t.isChecked()]  # noqa: E731

    d.preset_tiles["stock"].click()  # every partition from the ROM, nothing of the old region kept
    assert lit() == ["stock"] and d.wipe_box.isChecked()
    assert all(cb.isChecked() for cb in d.optional_boxes.values())
    assert d.keep_region_box is None or not d.keep_region_box.isChecked()
    if region:
        d.preset_tiles["convert"].click()
        assert lit() == ["convert"] and d.keep_region_box.isChecked() and d.wipe_box.isChecked()
        assert not any(cb.isChecked() for cb in d.optional_boxes.values())
    else:
        d.preset_tiles["update"].click()
        assert lit() == ["update"] and not d.wipe_box.isChecked()
        assert not any(cb.isChecked() for cb in d.optional_boxes.values())
        d.preset_tiles["clean"].click()
        assert lit() == ["clean"] and d.wipe_box.isChecked() and "Wipe data" in d.preview.toPlainText()
        d.wipe_box.setChecked(False)  # changed by hand: the tiles follow
        assert lit() == ["update"]
        d.slot_switch_box.setChecked(True)
        assert lit() == [] or not d.slot_switch_box.isChecked()
    if d.route_rec is not None and d.route_rec.isEnabled():
        d.route_rec.setChecked(True)
        assert not d.preset_box.isVisibleTo(d)
    d.close()


def test_image_presets_fill_in_the_form(styled):
    app, win = styled
    tab = win.image_tab
    form = lambda: (tab.part_combo.currentText(), tab.slot_combo.currentData(), tab.verity.isChecked())  # noqa: E731
    for item in presets.image_presets():
        tab.preset_tiles[item.key].click()
        assert form() == (item.partition, item.slot, item.disable_verity)
        assert [k for k, t in tab.preset_tiles.items() if t.isChecked()] == [item.key]
    tab.preset_tiles["recovery"].click()
    tab.slot_combo.setCurrentIndex(tab.slot_combo.findData("current"))
    assert not any(t.isChecked() for t in tab.preset_tiles.values())  # no longer the preset

    tab.use_image("C:/Users/me/Downloads/init_boot_a.img")
    assert tab.part_combo.currentText() == "init_boot" and "init_boot" in tab.summary.text()
    tab.preset_tiles["dtbo"].click()  # another partition: that file isn't for it
    assert not tab.image_edit.text()


def test_the_file_name_says_the_partition():
    cases = {"init_boot.img": "init_boot", "boot.img": "boot", "vendor_boot_b.img": "vendor_boot",
             "recovery-aera.img": "recovery", "vbmeta_system.img": "vbmeta_system", "Magisk_Patched-30100_x.img": "init_boot",
             "apatch_patched_11.img": "boot", r"D:\rom\dtbo (1).img": "dtbo", "bootanimation.img": "", "kernel.img": "",
             "oplusstanvbk_a.img": "oplusstanvbk"}
    assert {k: presets.partition_from_name(k) for k in cases} == cases


def test_appearance_is_remembered(styled):
    from opx.gui import theme

    app, win = styled
    win.set_appearance("light")
    assert theme.appearance() == "light" and not theme.is_dark()
    assert theme.colour("muted") in win.version_label.text()
    win.set_appearance("dark")
    assert theme.is_dark()


def test_terminal_drawer(styled):
    from opx import tools

    app, win = styled
    win.show()
    settle(app, 3)
    drawer = win.log_drawer
    win.say("first\nlast line")
    assert "last line" in win.log.toPlainText() and drawer.last.toolTip() == "last line"
    assert drawer.box.isVisible()  # open unless you hide it
    drawer.toggle.click()
    settle(app, 3)
    assert not drawer.box.isVisible() and drawer.height() < 60  # hidden: one line
    drawer.toggle.click()
    tools.Tool("adb").run("shell", "getprop ro.product.model")
    for _ in range(60):
        settle(app, 5)
        if "getprop ro.product.model" in drawer.terminal.view.toPlainText():
            break
    shown = drawer.terminal.view.toPlainText()
    assert "last line" in shown and "$ adb shell" in shown  # messages and commands together, also earlier ones
    assert drawer.height() >= drawer.LOW
    drawer.log_btn.click()
    assert win.log.isVisible() and "$ adb" not in win.log.toPlainText()
    drawer.terminal_btn.click()
    drawer.terminal.clear_btn.click()
    assert drawer.terminal.view.toPlainText() == ""
    drawer.toggle.click()
    settle(app, 3)
    assert not drawer.box.isVisible() and drawer.height() < 60


def test_the_terminal_never_covers_the_buttons(styled):
    """It has its own room: under the page, or next to it in a wide window. A page's main buttons stay in view."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea

    app, win = styled
    win.show()
    main = {win.catalog_page: win.catalog_page.convert_btn, win.build_page: win.build_page.convert_btn,
            win.verify_page: win.verify_page.verify_btn, win.lock_page: win.lock_page.check_btn,
            win.report_page: win.report_page.check_btn,
            win.rom_tab: win.check_btn, win.image_tab: win.image_tab.check_btn, win.apps_tab: win.apps_tab.remove_btn}
    for size, beside in (((900, 620), False), ((1184, 888), False), ((1900, 1000), True), ((1184, 888), False)):
        win.resize(*size)
        settle(app, 4)
        drawer = win.log_drawer
        assert drawer.open and drawer.beside == beside
        for page, button in main.items():
            win.tabs.setCurrentWidget(page)
            settle(app, 2)
            assert button.isVisible(), (size, button.text())
            assert win.tabs.currentWidget().rect().contains(button.mapTo(win.tabs.currentWidget(), QPoint(4, 4)))
            area = win.tabs.currentWidget().findChild(QScrollArea)
            assert not area.isAncestorOf(button) and area.height() > 150  # it can't scroll away, the page has room
        assert not cut_off(win), cut_off(win)


@pytest.mark.timeout(400)  # 25 s here; a busy Mac runner took more than two minutes
def test_closed_windows_leave_nothing_behind_that_crashes_a_restyle():
    """In a process of its own: a crash in Qt takes the whole process with it."""
    import subprocess
    import sys
    from pathlib import Path

    code = """
import gc, pathlib, tempfile
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication
from opx import settings
f = pathlib.Path(tempfile.mkdtemp()) / "settings.json"
settings.path = lambda: f
from opx.gui import shell, theme
from opx.gui.app import MainWindow
app = QApplication([])
app.setStyle("Fusion")
restyling = False
fit = shell.LogDrawer._fit
def _fit(self, *a):  # called while everything is restyled: the worst moment for the garbage collector to run
    if restyling:
        gc.collect()
    return fit(self, *a)
shell.LogDrawer._fit = _fit
def window():
    w = MainWindow()
    w.poll_timer.stop()
    w.show()
    return w
def close(w):
    w.downloads.shutdown()
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
gc.disable()
for _ in range(8):
    w = window()
    for _ in range(30):
        app.processEvents()
    close(w)
    w = window()
    restyling = True
    theme.apply(app, "dark")
    theme.apply(app, "light")
    restyling = False
    close(w)
    del w
    gc.collect()
print("fine")
"""
    src = str(Path(__file__).resolve().parents[1] / "src")
    done = subprocess.run([sys.executable, "-X", "faulthandler", "-c", code], capture_output=True, text=True, timeout=360,
                          env={**os.environ, "PYTHONPATH": src, "QT_QPA_PLATFORM": "offscreen"})
    assert done.returncode == 0 and "fine" in done.stdout, done.stderr[-3000:]


# what the app gets on a 1080p laptop at 100% (its first window, and the 1180 x 860 it used to open with), 125% and 150%
LAPTOPS = {"100%": (1640, 940), "old window": (1180, 860), "125%": (1617, 825), "150%": (1600, 790)}


def _everything_on_the_catalog_page(win, monkeypatch):
    from opx import catalog, romprofile

    roms = [catalog.Release(str(i), "OP 13", r, "CPH2653", f"CPH2653_17.0.{i}.1(EX01)", str(i), f"2026-0{i}-01 01:00",
                            f"2026-0{i}-01", "", 8_000_000_000, source_url="https://x") for i in range(1, 9) for r in ("GLO", "EU")]
    monkeypatch.setattr(catalog, "for_phone", lambda m: list(roms))
    # the longest line about the list: a saved profile, and a list that isn't from the catalog itself
    monkeypatch.setattr(catalog, "last_source", "a saved copy, for a test of the longest text")
    romprofile.save("My OnePlus 13, converted to Global", romprofile.RomProfile(), "S1")
    p = win.catalog_page
    p.open("CPH2653", serial="S1")
    p.for_recovery.setChecked(True)
    p.hw_cn.setChecked(True)  # with its warning: the longest this page gets


@pytest.mark.parametrize("banner", ["", "No phone found. Enable USB debugging and accept the prompt, or boot a custom recovery."])
@pytest.mark.parametrize("scaling", LAPTOPS)
def test_every_page_fits_a_1080p_laptop(styled, monkeypatch, scaling, banner):
    """Nothing has to be scrolled to, and nothing lies over anything."""
    from PySide6.QtWidgets import QScrollArea

    app, win = styled
    win.show()
    settle(app, 4)
    _everything_on_the_catalog_page(win, monkeypatch)
    win._show_banner(banner, "info")
    win.resize(*LAPTOPS[scaling])
    settle(app, 5)
    win.tabs.setCurrentWidget(win.catalog_page)
    settle(app, 5)
    assert win.catalog_page.hw_note.isVisible()  # the longest form of the longest page
    hidden = {}
    for page, holder in win.tabs._holder.items():
        win.tabs.setCurrentWidget(page)
        settle(app, 12)
        area = holder.findChild(QScrollArea)
        if area.verticalScrollBar().maximum() > 0:
            hidden[win.tabs.tabText(win.tabs.currentIndex())] = area.verticalScrollBar().maximum()
        parts = [w for w in (area, getattr(page, "footer", None), win.log_drawer) if w is not None]
        rects = [w.rect().translated(w.mapTo(win, w.rect().topLeft())) for w in parts]
        assert not any(a.intersects(b) for n, a in enumerate(rects) for b in rects[n + 1:])
        assert not cut_off(win), cut_off(win)
    assert not win.catalog_page.keep_modem.isHidden()
    assert not hidden  # page: pixels out of view


def test_the_terminal_folds_for_a_long_page_and_comes_back(styled, monkeypatch):
    from opx import settings

    app, win = styled
    win.resize(1180, 860)
    win.show()
    settle(app, 6)
    _everything_on_the_catalog_page(win, monkeypatch)
    win._show_banner("No phone found.", "info")
    drawer = win.log_drawer
    win.tabs.setCurrentWidget(win.catalog_page)
    settle(app, 12)
    assert not drawer.box.isVisible() and drawer.open and settings.get("terminal_open") is None  # not the user's doing
    win.tabs.setCurrentIndex(1)
    settle(app, 12)
    assert drawer.box.isVisible() and drawer.height() >= drawer.LOW
    win.tabs.setCurrentWidget(win.catalog_page)
    settle(app, 12)
    drawer.toggle.click()  # wanted here all the same: it opens, and the page scrolls
    settle(app, 12)
    assert drawer.box.isVisible() and drawer.height() >= drawer.LOW
    # at rest: it must not go to and fro between two sizes
    arranged = []
    monkeypatch.setattr(type(drawer), "_show", lambda self, on: arranged.append(on))
    for page in (win.catalog_page, win.image_tab, win.root_tab):
        win.tabs.setCurrentWidget(page)
        for size in ((1180, 860), (1500, 800), (1000, 700), *((w, h) for w in (1180, 1500) for h in range(706, 778, 6))):
            win.resize(*size)
            settle(app, 10)
            arranged.clear()
            settle(app, 8)
            assert not arranged, (win.tabs.tabText(win.tabs.currentIndex()), size)


def test_a_window_thats_too_small_says_theres_more(styled, monkeypatch):
    from PySide6.QtWidgets import QScrollArea

    from opx.gui.shell import MoreBelow

    app, win = styled
    win.resize(900, 620)
    win.show()
    settle(app, 4)
    win.tabs.setCurrentWidget(win.root_tab)
    settle(app, 12)
    holder = win.tabs.currentWidget()
    more, area = holder.findChild(MoreBelow), holder.findChild(QScrollArea)
    assert more.isVisible() and more.text().startswith("More below") and more.geometry().top() >= area.geometry().bottom()
    for _ in range(6):
        if more.text().startswith("More below"):
            more.click()
    assert area.verticalScrollBar().value() >= area.verticalScrollBar().maximum() - 24
    more.click()
    assert area.verticalScrollBar().value() == 0
    win.resize(1200, 1300)
    settle(app, 12)
    assert not more.isVisible()


@pytest.mark.parametrize("height, dpr, scale", [
    (1032, 1.0, 1.0), (816, 1.25, 0.95), (688, 1.5, 0.8), (1040, 1.5, 1.0),  # 1080p at 100 / 125 / 150%, 1600p
    (728, 1.0, 0.9), (0, 1.0, 1.0)])  # a 768 line screen: not smaller than can be read
def test_the_interface_fits_the_screen(height, dpr, scale):
    from opx.gui import screen

    assert screen.fitting_scale(height, dpr) == scale
    assert screen.fitting_scale(height, dpr) * dpr >= 0.9


def test_interface_size_and_window_place(styled, monkeypatch):
    from opx import settings
    from opx.gui import app as gui_app
    from opx.gui import screen

    app, win = styled
    monkeypatch.setenv("QT_SCALE_FACTOR", "1")  # so that it's gone again after this test
    monkeypatch.delenv("QT_SCALE_FACTOR")
    monkeypatch.setattr(gui_app.QMessageBox, "information", lambda *a: None)
    win.size_acts[90].trigger()
    assert screen.apply_scale() == 0.9 and os.environ["QT_SCALE_FACTOR"] == "0.9"
    monkeypatch.setenv("QT_SCALE_FACTOR", "2")
    assert screen.apply_scale() == 1.0 and os.environ["QT_SCALE_FACTOR"] == "2"  # the user's own
    win.size_acts[None].trigger()
    assert screen.chosen() is None
    settings.put("interface_size", "big")
    assert screen.chosen() is None
    assert screen.first_size(1920, 1032) == (1640, 980) and screen.first_size(1280, 688) is None
    screen.place_window(win)  # the first time, then where it was left
    win.setWindowState(win.windowState() & ~win.windowState().WindowMaximized)
    win.show()
    win.resize(1000, 640)
    settle(app, 4)
    screen.remember_window(win)
    win.resize(900, 700)
    screen.place_window(win)
    settle(app, 4)
    assert win.height() == 640  # (the test screen is narrower than the window)


def test_the_result_of_a_check_scrolls_into_view(styled, tmp_path):
    """Flash is always in view, so what the check found has to be too."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea

    app, win = styled
    win.resize(900, 620)
    win.show()
    t = win.image_tab
    win.tabs.setCurrentWidget(t)
    settle(app, 3)
    t.image_edit.setText(str(tmp_path / "missing.img"))
    t.check_btn.click()
    view = win.tabs.currentWidget().findChild(QScrollArea).viewport()
    until(app, lambda: "not found" in t.summary.text() and view.rect().contains(
        t.summary.mapTo(view, QPoint(2, t.summary.height() - 2))), 5)


def test_the_terminals_size_and_choice_are_remembered(styled, monkeypatch):
    from opx import settings
    from opx.gui.shell import LogDrawer

    app, win = styled
    win.resize(1184, 888)
    win.show()
    settle(app, 4)
    drawer = win.log_drawer
    drawer.split.setSizes([400, 300])
    drawer.split.splitterMoved.emit(0, 1)
    drawer._remember_size()
    height = drawer.split.sizes()[1]
    assert settings.get("terminal_size")["under"] == height
    win.resize(1900, 1000)  # next to the page it has a size of its own
    settle(app, 4)
    win.resize(1184, 888)
    settle(app, 4)
    assert abs(drawer.split.sizes()[1] - height) <= 2
    drawer.toggle.click()
    assert settings.get("terminal_open") is False
    drawer.open_terminal()  # a job opens it, which isn't your choice
    assert settings.get("terminal_open") is False and isinstance(drawer, LogDrawer)


def test_terminal_opens_for_a_backup_and_is_exported(styled, tmp_path, monkeypatch):
    import zipfile

    from opx.gui import app as gui

    app, win = styled
    win.show()
    win.mode_group.buttons()[0].setChecked(True)
    win.out_edit.setText(str(tmp_path / "out"))
    win.start_backup()
    settle(app)
    assert win.last_folder is not None and win.log_drawer.terminal.isVisible()
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "log.zip"), ""))
    win.export_log()
    with zipfile.ZipFile(tmp_path / "log.zip") as zf:
        text = zf.read("terminal.txt").decode()
    assert "$ adb exec-out" in text and "FAKE0001" not in text
    # in the order it happened: a message before the commands it announces, a result after them
    name = win.table.item(0, 0).text()
    text = text[text.rindex("Backing up "):]  # the terminal is shared: earlier tests' backups are in it too
    at = [text.index(t) for t in ("Backing up ", "$ adb exec-out", f"Verifying {name}", f"{name}: ok")]
    assert at == sorted(at), text
    assert text.count(f"{name}: ok") == 1 == win.log.toPlainText().count(f"{name}: ok")


def test_the_terminal_keeps_steps_and_commands_in_order(styled, fb_state, tmp_path, monkeypatch):
    import sys

    import romfactory as rf
    from conftest import FAKE_FASTBOOT, tool_cmd

    from opx.gui.terminal import feed

    app, win = styled
    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, FAKE_FASTBOOT))
    (tmp_path / "boot.img").write_bytes(rf.build_boot_image(b"k", header_version=4))
    tab = win.image_tab
    tab.part_combo.setCurrentText("boot")
    tab.image_edit.setText(str(tmp_path / "boot.img"))
    tab.no_backup.setChecked(True)
    tab.check()
    tab.confirm.setText("FLASH")
    start = feed().count  # not a place in the text: that moves once the oldest lines are dropped
    tab.flash_btn.click()
    until(app, lambda: not win.busy, 60)
    text = "".join(("$ " if kind == "cmd" else "") + t for kind, t in feed().since(start)[0])
    order = ["[3/4] Flash boot.img", "$ fastboot flash boot_", "done: wrote boot_", "[4/4]", "$ fastboot reboot"]
    at = [text.index(o) for o in order]
    assert at == sorted(at), text
    assert text.count("[3/4]") == 1 and win.log.toPlainText().count("[3/4]") == 1


def test_keep_my_logo_is_remembered_but_not_by_presets(styled):
    from opx import settings
    from opx.gui.boxes import KeepLogo

    first = KeepLogo()
    assert not first.isChecked()
    first.click()
    assert KeepLogo().isChecked()
    first.setChecked(False)  # what Full stock does
    assert settings.get("keep_logo") is True


def test_no_animation_runs_while_waiting_for_a_phone(styled):
    from PySide6.QtCore import QAbstractAnimation, QTimer

    app, win = styled
    assert not win.phone_view.findChildren(QTimer) and not win.findChildren(QAbstractAnimation)


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch, tmp_path):
    from opx import settings

    monkeypatch.setattr(settings, "path", lambda: tmp_path / "settings.json")
    QApplication.instance() or QApplication([])


DIALOGS = ("about", "arb", "fixboot", "mirrors", "recovery", "rescue", "unlock", "wait")


def open_dialog(name, win, tmp_path):
    import importlib

    mod = importlib.import_module(f"opx.gui.{name}_dialog")
    job = lambda *a, **k: None  # noqa: E731  (jobs never finish: the window as it opens)
    rom = tmp_path / "PJZ110_16.0.10.501(CN01)_a_long_official_package_name_from_the_catalog.zip"
    rom.write_bytes(b"PK")
    return {
        "about": lambda: mod.AboutDialog(win),
        "arb": lambda: mod.ArbRiskDialog(win, ["Qualcomm ARB abl: the phone's value can't be read without root."],
                                         validate=lambda: None, compare=lambda b: None),
        "fixboot": lambda: mod.FixBootDialog(win, win.session.profile, "17", "PJZ110", "cn", win.session.adb),
        "mirrors": lambda: mod.MirrorsDialog(win, job),
        "recovery": lambda: mod.RecoveryDialog(win, [("OnePlus 13", {"name": "AERA", "url": "https://aera-recovery.com/devices/dodge"})], tmp_path),
        "rescue": lambda: mod.RescueDialog(win),
        "unlock": lambda: mod.UnlockDialog(win),
        "wait": lambda: mod.WaitDialog(win, "fastbootd", "restarting from the bootloader to fastbootd", lambda c: None),
    }[name]()


@pytest.mark.parametrize("name", DIALOGS)
def test_no_window_cuts_off_its_text(styled, tmp_path, name):
    app, win = styled
    d = open_dialog(name, win, tmp_path)
    d.show()
    settle(app, 3)
    if os.environ.get("OPX_SHOTS"):
        d.grab().save(os.path.join(os.environ["OPX_SHOTS"], f"dlg-{name}.png"))
    assert d.width() <= 1000 and d.height() <= 900
    assert not cut_off(d), "\n".join(cut_off(d))
    d.close()
