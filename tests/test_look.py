"""Nothing is cut off: every page and window fits its text at small sizes and with larger fonts."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QPushButton, QScrollArea  # noqa: E402
from test_gui import settle, window  # noqa: E402, F401

from opx import presets  # noqa: E402


@pytest.fixture
def styled(window):  # noqa: F811
    from opx.gui import theme

    app, win = window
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


@pytest.mark.parametrize("size, points", [((1180, 800), 10), ((900, 620), 10), ((900, 620), 13)])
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


def test_log_line_and_drawer(styled):
    app, win = styled
    win.show()
    win.say("first\nlast line")
    assert "last line" in win.log.toPlainText() and win.log_drawer.last.toolTip() == "last line"
    assert not win.log.isVisible()
    win.log_drawer.toggle.click()
    assert win.log.isVisible()


def test_no_animation_runs_while_waiting_for_a_phone(styled):
    from PySide6.QtCore import QAbstractAnimation, QTimer

    app, win = styled
    assert not win.phone_view.findChildren(QTimer) and not win.findChildren(QAbstractAnimation)


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch, tmp_path):
    from opx import settings

    monkeypatch.setattr(settings, "path", lambda: tmp_path / "settings.json")
    QApplication.instance() or QApplication([])


DIALOGS = ("about", "arb", "catalog", "convert", "fixboot", "mirrors", "recovery", "rescue", "unlock", "verify", "wait")


def open_dialog(name, win, tmp_path):
    import importlib

    from opx import catalog

    mod = importlib.import_module(f"opx.gui.{name}_dialog")
    job = lambda *a, **k: None  # noqa: E731  (jobs never finish: the window as it opens)
    rom = tmp_path / "PJZ110_16.0.10.501(CN01)_a_long_official_package_name_from_the_catalog.zip"
    rom.write_bytes(b"PK")
    assert catalog.SITE
    return {
        "about": lambda: mod.AboutDialog(win),
        "arb": lambda: mod.ArbRiskDialog(win, ["Qualcomm ARB abl: the phone's value can't be read without root."],
                                         validate=lambda: None, compare=lambda b: None),
        "catalog": lambda: mod.CatalogDialog(win, job, "PJZ110", "16", "PJZ110_16.0.3.501(CN01)"),
        "convert": lambda: mod.ConvertDialog(win, job, str(rom)),
        "fixboot": lambda: mod.FixBootDialog(win, win.session.profile, "17", "PJZ110", "cn", win.session.adb),
        "mirrors": lambda: mod.MirrorsDialog(win, job),
        "recovery": lambda: mod.RecoveryDialog(win, [("OnePlus 13", {"name": "AERA", "url": "https://aera-recovery.com/devices/dodge"})], tmp_path),
        "rescue": lambda: mod.RescueDialog(win),
        "unlock": lambda: mod.UnlockDialog(win),
        "verify": lambda: mod.VerifyDialog(win, job, str(rom)),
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
