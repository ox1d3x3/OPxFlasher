"""The guided flash window: one question at a time, one click only when nothing is left to guess, and no way around it."""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

import romfactory as rf  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402
from test_flash import backup_of  # noqa: E402
from test_gui import settle, window  # noqa: E402, F401
from test_look import bigger, cut_off, styled  # noqa: E402, F401
from test_plan import put, sized  # noqa: E402

from opx import arb  # noqa: E402
from opx import flash as fl  # noqa: E402
from opx import hardware as hwm  # noqa: E402
from opx import plan as pn  # noqa: E402
from opx.gui.flash_dialog import ROUTE_RECOVERY, FlashDialog  # noqa: E402
from opx.rom.ota import open_rom  # noqa: E402
from opx.session import open_session  # noqa: E402

PROJECT = "23821"


@pytest.fixture
def phone(adb_env):
    for slot in ("_a", "_b"):
        put(adb_env, f"vbmeta{slot}", sized(rf.build_vbmeta(2)))
    set_props(adb_env, **{"ro.boot.prjname": PROJECT})
    return adb_env


def set_props(folder, **changes):
    props = json.loads((folder / "props.json").read_text())
    props.update(changes)
    (folder / "props.json").write_text(json.dumps(props))


def make(tmp_path, version="PJZ110_16.0.5.700(CN01)", product="PJZ110", android="16", project=PROJECT, name="rom.zip"):
    parts = {"boot": b"B" * 8192, "recovery": b"C" * 8192, "abl": rf.build_qcom_elf(arb=1), "vbmeta": rf.build_vbmeta(2),
             "splash": b"P" * 4096, "modem": b"M" * 4096, "system": b"S" * 8192, "my_region": b"R" * 4096, "oplusstanvbk": b"O" * 4096}
    extra = {"post-display-id": version, "oplus_project_numbers": project}
    return open_rom(rf.build_ota_zip(tmp_path / name, rf.build_payload(parts, groups={"main": ["system", "my_region"]}),
                                     rf.ota_metadata(product=product, android=android, **extra)))


def quick(rom, device=None, **kw):
    device = device or pn.device_from_session(open_session("FAKE0001"))
    return arb.quick(rom, pn.build_report(rom, device), device, **kw)


# --- when one click is enough -------------------------------------------------------


def test_one_click_for_the_same_phone_and_a_newer_or_the_same_version(phone, tmp_path):
    q = quick(make(tmp_path))
    assert q.ok and q.validation.result == arb.NEWER and not q.why
    assert quick(make(tmp_path, "PJZ110_16.0.3.501(CN01)")).ok


@pytest.mark.parametrize("change", [
    dict(product="CPH2653"),  # another region
    dict(project="24875"),  # the same model name on other hardware (converted)
    dict(project=""),  # doesn't say which hardware it's for
    dict(version="custom"),  # no version to compare
])
def test_the_long_warning_when_the_rom_leaves_something_open(phone, tmp_path, change):
    q = quick(make(tmp_path, **change))
    assert not q.ok and q.why


def test_the_long_warning_when_the_phone_leaves_something_open(phone, tmp_path):
    rom = make(tmp_path)
    s = open_session("FAKE0001")
    # in fastboot, compared with what Android said the last time: it may have changed since
    assert not quick(rom, pn.device_from_fastboot("FAKE0001", dict(s.props))).ok
    assert not quick(rom, pn.device_from_fastboot("FAKE0001")).ok
    assert not quick(rom, restoring=True).ok
    # a custom recovery's own version isn't the phone's
    device = pn.device_from_session(s)
    device.props = {**device.props, "ro.bootmode": "recovery"}
    assert not arb.quick(rom, pn.build_report(rom, device), device).ok
    set_props(phone, **{"ro.build.display.id": "custom rom"})
    assert not quick(rom).ok
    set_props(phone, **{"ro.build.display.id": "PJZ110_16.0.3.501(CN01)", "ro.boot.prjname": ""})
    assert not quick(rom).ok


def test_an_older_rom_never_gets_one_click(phone, tmp_path):
    q = quick(make(tmp_path, "PJZ110_16.0.2.400(CN01)"))
    assert not q.ok and q.validation.result == arb.OLDER


def test_a_version_typed_by_hand_doesnt_count(phone, tmp_path):
    rom = make(tmp_path)
    device = pn.device_from_fastboot("FAKE0001")
    arb.save(arb.validate(rom, {"ro.build.display.id": "PJZ110_16.0.3.501(CN01)"}, "FAKE0001"))
    assert arb.saved_for("FAKE0001", rom.path.name).ok
    assert not arb.quick(rom, pn.build_report(rom, device), device).ok


def test_a_built_rom_still_says_which_hardware_it_is_for(phone, tmp_path):
    from opx import convert

    assert {"oplus_project_numbers", "oplus_hex_nv_id", "version_name"} <= set(convert.META_KEYS)


# META-INF/com/android/metadata of OPPO's own CPH2805 packages, as posted in issue #138: no post-display-id in them
OPPO = {"android_version": "16", "build_type": "user", "display_os_version": "16.0.5", "oplus_hex_nv_id": "1B",
        "oplus_project_numbers": "25861", "os_version": "V16.0.0", "ota-type": "AB", "patch_type": "1",
        "ota_version": "CPH2805_11.A.16_0160_202605200144", "pre-device": "OP6505L1", "product_name": "CPH2805IN",
        "post-build": "OnePlus/CPH2805IN/OP6505L1:16/BP2A.250605.015/B.R4T2.27d991a-414579-40112b:user/release-keys",
        "post-build-incremental": "B.R4T2.27d991a-414579-40112b", "post-sdk-level": "36", "wipe": "0",
        "post-security-patch-level": "2026-05-01", "post-timestamp": "1778748450",
        "version_name": "CPH2805_16.0.5.901(EX01)", "version_name_show": "CPH2805_16.0.5.901(EX01)"}
OPPO_17 = {**OPPO, "android_version": "17", "display_os_version": "17.0", "os_version": "V17.0.0",
           "ota_version": "CPH2805_11.C.11_1110_202611041134", "post-sdk-level": "37",
           "post-build": "OnePlus/CPH2805IN/OP6505L1:17/CP2A.260605.016/B.R4T2.189c344_e31395_e1e419:user/release-keys",
           "post-build-incremental": "B.R4T2.189c344_e31395_e1e419", "post-security-patch-level": "2026-11-01",
           "post-timestamp": "1793607778", "version_name": "CPH2805_17.0.0.101(EX01)",
           "version_name_show": "CPH2805_17.0.0.101(EX01)"}


def oppo(tmp_path, metadata, name="CPH2805.zip"):
    parts = {"boot": b"B" * 8192, "abl": rf.build_qcom_elf(arb=1), "vbmeta": rf.build_vbmeta(2), "system": b"S" * 8192}
    return open_rom(rf.build_ota_zip(tmp_path / name, rf.build_payload(parts, groups={"main": ["system"]}), metadata))


def nord_ce6(phone, project, version="CPH2805_16.0.5.901(EX01)", built="1778748450"):
    set_props(phone, **{"ro.product.model": "CPH2805", "ro.product.name": "CPH2805IN", "ro.product.device": "OP6505L1",
                        "ro.build.product": "OP6505L1", "ro.build.display.id": version, "ro.boot.prjname": project,
                        "ro.build.date.utc": built})


def test_oppos_own_packages_say_their_version(phone, tmp_path):
    rom = oppo(tmp_path, OPPO_17)
    assert rom.version == "CPH2805_17.0.0.101(EX01)"
    nord_ce6(phone, "25861")
    q = quick(rom)
    assert q.ok, q.why
    assert q.validation.result == arb.NEWER and q.validation.rom_version == rom.version
    assert quick(oppo(tmp_path, OPPO, "same.zip")).validation.result == arb.SAME
    nord_ce6(phone, "25861", "CPH2805_17.0.0.101(EX01)", "1793607778")
    assert quick(oppo(tmp_path, OPPO, "old.zip")).validation.result == arb.OLDER


def test_a_converted_turbo_6v_gets_the_long_warning(phone, tmp_path):
    """Issue #138: a Turbo 6V board (25811) that runs Nord CE6 firmware (25861)."""
    nord_ce6(phone, "25811")
    q = quick(oppo(tmp_path, OPPO_17))
    assert not q.ok and "other hardware" in q.why


def test_a_newer_number_built_earlier_gets_the_long_warning(phone, tmp_path):
    nord_ce6(phone, "25861", built="1799999999")
    q = quick(oppo(tmp_path, OPPO_17))
    assert not q.ok and q.validation.result == arb.NEWER and "built before" in q.why


def test_a_built_rom_keeps_the_version_of_oppos_package(phone, tmp_path):
    from opx import convert

    folder = convert.convert(oppo(tmp_path, OPPO_17), tmp_path / "out", make_zip=False, make_folder=True)
    built = open_rom(next((tmp_path / "out").glob("*-fullrom*")))
    assert folder and built.version == "CPH2805_17.0.0.101(EX01)"
    nord_ce6(phone, "25861")
    assert quick(built).ok


# --- the window -----------------------------------------------------------------------


def dialog(tmp_path, backup="", **kw):
    app = QApplication.instance() or QApplication([])
    rom = make(tmp_path, **{k: v for k, v in kw.items() if k != "restoring"})
    device = pn.device_from_session(open_session("FAKE0001"))
    d = FlashDialog(None, rom, device, pn.build_report(rom, device), str(backup), restoring=kw.get("restoring", False))
    d.show()
    settle(app, 2)
    return app, d


def done(app, d):
    d.close()
    d.deleteLater()
    app.processEvents()


def test_two_clicks_for_a_plain_update_with_a_backup(phone, adb, tmp_path):
    folder = backup_of(adb, tmp_path)
    app, d = dialog(tmp_path, backup=folder)
    assert list(d.cards) == ["backup", "agree"]  # nothing else has to be asked
    assert d._answered("backup") and d.current == "agree"
    assert not d.ready and d.pointer.target is d.cards["agree"] and d.pointer.running
    assert not d.confirm_row.isVisible()  # nothing is erased: no word to type
    d.start_btn.click()
    assert d.result() != QDialog.DialogCode.Accepted and "Still needed" in d.hint.text()
    d.cards["agree"].buttons["yes"].click()
    assert d.ready and d.start_btn.text() == "Start flashing" and not d.pointer.running
    assert d.options().overrides == [fl.OVERRIDE_QCOM_UNVALIDATED]  # only what the click stands for
    d.start_btn.click()
    assert d.result() == QDialog.DialogCode.Accepted
    done(app, d)


def test_without_a_backup_it_asks(phone, tmp_path):
    app, d = dialog(tmp_path)
    card = d.cards["backup"]
    assert d.current == "backup" and not card.buttons["use"].isVisible() and not card.buttons["signal"].isVisible()
    d.cards["agree"].buttons["yes"].click()  # hidden, but even so: the open question still counts
    assert not d.ready
    card.buttons["none"].click()
    assert d._answered("backup") and any(n.startswith("No backup") for n in d._notes())
    assert not d.ready  # what was agreed to before didn't say "without a backup"
    d.cards["agree"].buttons["yes"].click()
    assert d.ready
    card.change.click()
    assert not d.ready and d.current == "backup"
    done(app, d)


def test_the_wrong_phones_backup_is_explained(phone, adb, tmp_path):
    folder = backup_of(adb, tmp_path)
    m = json.loads((folder / "manifest.json").read_text())
    m["device"]["serial"] = "SOMEONEELSE"
    (folder / "manifest.json").write_text(json.dumps(m))
    app, d = dialog(tmp_path, backup=folder)
    assert not d._answered("backup") and "different phone" in d.cards["backup"].text.text()
    assert not d.cards["backup"].buttons["use"].isVisible()
    done(app, d)


@pytest.mark.parametrize("change", ["wipe", "stock", "recovery"])
def test_agreeing_covers_only_what_was_shown(phone, adb, tmp_path, change):
    app, d = dialog(tmp_path, backup=backup_of(adb, tmp_path))
    d.cards["agree"].buttons["yes"].click()
    assert d.ready
    if change == "wipe":
        d.wipe_box.setChecked(True)
    elif change == "stock":
        d.preset_tiles["stock"].click()
    else:
        d.route_rec.setChecked(True)
        assert d.route == ROUTE_RECOVERY
    assert not d.ready and d.agreed is None and d.options().overrides == []
    if change == "recovery":
        d.cards["agree"].buttons["yes"].click()
        assert d.ready and "inside your custom recovery" in d.chosen.text()
    else:  # data is erased: the word is typed
        assert d.confirm_row.isVisible() and not d.cards["agree"].buttons["yes"].isVisible()
        d.confirm_edit.setText("flash")
        assert not d.ready
        d.confirm_edit.setText("FLASH")
        assert d.ready and "all data erased" in d.chosen.text()
        d.wipe_box.setChecked(False)  # less than agreed to is something else, too
        assert not d.ready and not d.confirm_edit.text()
    done(app, d)


def test_another_model_goes_the_long_way(phone, adb, tmp_path):
    app, d = dialog(tmp_path, backup=backup_of(adb, tmp_path), product="CPH2653")
    assert list(d.cards) == ["variant", "backup", "arb", "agree"]
    d.confirm_edit.setText("FLASH")
    assert not d.ready
    d.cards["variant"].buttons["yes"].click()
    d.confirm_edit.setText("FLASH")
    assert not d.ready and d.current == "arb" and "another model" in d.cards["arb"].text.text()
    d.accept_arb()
    d.confirm_edit.setText("FLASH")
    assert d.ready
    d.cards["variant"].change.click()
    assert not d.ready
    done(app, d)


def test_putting_a_backup_back_is_typed(phone, adb, tmp_path):
    app, d = dialog(tmp_path, backup=backup_of(adb, tmp_path), restoring=True)
    assert "arb" in d.cards and d.confirm_row.isHidden() is (d.current != "agree")
    d.accept_arb()
    assert not d.ready and d.confirm_row.isVisible()
    done(app, d)


def test_an_older_rom_is_refused_whatever_is_clicked(phone, adb, tmp_path):
    from opx import profile as profiles

    app = QApplication.instance() or QApplication([])
    rom = make(tmp_path, "PJZ110_16.0.2.400(CN01)")
    device = pn.device_from_session(open_session("FAKE0001"))
    device.profile = profiles.load("oplus-generic")  # a phone without the rollback fuse
    d = FlashDialog(None, rom, device, pn.build_report(rom, device), str(backup_of(adb, tmp_path)))
    d.show()
    assert "OLDER" in d.trouble.text() and d.trouble.isVisible()
    d.accept_arb()
    d.confirm_edit.setText("FLASH")
    assert not d.ready and d.start_btn.text() == "Show me what's wrong"
    d.start_btn.click()
    assert d.result() != QDialog.DialogCode.Accepted
    done(app, d)


def test_what_no_answer_solves_is_shown_on_top(phone, adb, tmp_path):
    """China hardware by its backup, but Global was clicked: the reason isn't left to the small print."""
    set_props(phone, **{"ro.product.model": "CPH2653", "ro.product.name": "CPH2653",
                        "ro.build.display.id": "CPH2653_16.0.10.501(EX01)"})
    folder = backup_of(adb, tmp_path)
    m = json.loads((folder / "manifest.json").read_text())
    m["device"]["model"] = "PJZ110"
    (folder / "manifest.json").write_text(json.dumps(m))
    app, d = dialog(tmp_path, backup=folder, product="CPH2653", version="CPH2653_17.0.2.300(EX01)", android="17")
    assert d.current == "hardware" and d.trouble.isHidden()  # an open question isn't a problem
    d.cards["hardware"].buttons["global"].click()
    d.cards["agree"].buttons["yes"].click()
    assert not d.ready and d.trouble.isVisible() and "Choose China hardware" in d.trouble.text()
    d.start_btn.click()
    assert d.pointer.target is d.trouble and d.more_box.isVisible()
    d.cards["hardware"].change.click()
    d.cards["hardware"].buttons["cn"].click()
    assert hwm.get("FAKE0001") == "cn" and d.trouble.isHidden(), d.trouble.text()
    done(app, d)


def test_known_hardware_isnt_asked_again_but_can_be_changed(phone, adb, tmp_path):
    hwm.put("FAKE0001", "eu")
    set_props(phone, **{"ro.product.model": "CPH2653", "ro.product.name": "CPH2653",
                        "ro.build.display.id": "CPH2653_16.0.10.501(EX01)"})
    app, d = dialog(tmp_path, backup=backup_of(adb, tmp_path), product="CPH2653", version="CPH2653_17.0.2.300(EX01)",
                    android="17")
    assert d._answered("hardware") and "remembered" in d.cards["hardware"].title.text()
    assert d.options().hardware == "global" and hwm.get("FAKE0001") == "eu"  # not made less exact
    d.cards["hardware"].change.click()
    assert d.current == "hardware" and not d.ready
    d.cards["hardware"].buttons["cn"].click()
    assert d.options().hardware == "cn" and hwm.get("FAKE0001") == "cn"
    assert d.keep_modem.isVisible() and d.modem_note.isVisible()  # its question about the modem stays in view
    d.cards["hardware"].change.click()
    d.cards["hardware"].buttons["global"].click()
    assert hwm.get("FAKE0001") == "glo" and not d.keep_modem.isVisible()
    done(app, d)


@pytest.mark.parametrize("points", [10, 13])
@pytest.mark.parametrize("region", [False, True])
def test_every_step_fits_the_window(styled, phone, tmp_path, points, region):  # noqa: F811
    app, _win = styled
    if points != 10:
        bigger(app, points)
    set_props(phone, **{"ro.product.model": "CPH2653", "ro.product.name": "CPH2653",
                        "ro.build.display.id": "CPH2653_16.0.10.501(EX01)"})
    _, d = dialog(tmp_path, product="CPH2655" if region else "CPH2653", version="CPH2655_17.0.2.300(EX01)", android="17")
    clicks = [("variant", "yes")] * region + [("hardware", "cn"), ("backup", "none")]
    for more in (False, True):
        d.show_more(more)
        settle(app, 3)
        assert not cut_off(d), cut_off(d)
        for key, answer in clicks if not more else []:
            assert d.current == key
            d.cards[key].buttons[answer].click()
            settle(app, 3)
            assert not cut_off(d), cut_off(d)
            card, view = d.cards[d.current], d.scroll.viewport()
            place = card.rect().translated(card.mapTo(view, card.rect().topLeft()))
            assert view.rect().intersects(place)  # the next question is in view, all of it when there's room
            assert view.rect().contains(place) or card.height() > view.height() - 30, (place, view.rect())
    done(app, d)


# --- the ring on the pages ----------------------------------------------------------------


def test_the_pages_point_at_what_is_next(styled, phone, tmp_path):  # noqa: F811
    app, win = styled
    win.show()
    win.tabs.setCurrentWidget(win.rom_tab)
    settle(app, 3)
    assert win.pointer.target is win.rom_edit and win.pointer.isVisible()
    win.rom_edit.setText(str(make(tmp_path).path))
    assert win.pointer.target is win.check_btn
    win.check_rom()
    assert win.pointer.target is None  # not while something runs
    for _ in range(12):
        settle(app)
        if win.report is not None and not win.busy:
            break
    assert win.flash_btn.isEnabled() and win.pointer.target is win.flash_btn
    win.flashed_path = str(win.check_rom_obj.path)
    win._point()
    assert win.pointer.target is None  # done: no invitation to flash it again

    tab = win.image_tab
    win.tabs.setCurrentWidget(tab)
    assert win.pointer.target is tab.image_edit and "choose the file" in tab.confirm_label.text()
    image = tmp_path / "boot.img"
    image.write_bytes(b"ANDROID!" + b"\0" * 8184)
    tab.image_edit.setText(str(image))
    assert win.pointer.target is tab.backup_edit
    tab.no_backup.setChecked(True)
    assert win.pointer.target is tab.check_btn and not tab.flash_btn.isEnabled()

    win.tabs.setCurrentWidget(win.root_tab)
    assert win.pointer.target is None and "root already" in win.root_tab.confirm_label.text()
    win.tabs.setCurrentWidget(win.phone_tab)
    assert win.pointer.target is None and not win.pointer.running


def test_the_ring_stops_with_its_window(styled):  # noqa: F811
    from opx.gui.pointer import Pointer

    app, win = styled
    win.show()
    win.tabs.setCurrentWidget(win.rom_tab)
    settle(app, 2)
    assert isinstance(win.pointer, Pointer) and win.pointer.running
    win.hide()
    assert not win.pointer.running
    win.show()
    assert win.pointer.running


def test_the_last_backup_is_filled_in_once(styled, tmp_path):  # noqa: F811
    app, win = styled
    win.last_folder = tmp_path / "critical"
    win._update_buttons()
    for tab in (win.root_tab, win.image_tab):
        assert tab.backup_edit.text() == str(win.last_folder)
        tab.backup_edit.clear()
        win._update_buttons()
        assert tab.backup_edit.text() == ""  # emptied by hand: it stays empty
    win.last_folder = tmp_path / "newer"
    win._update_buttons()
    assert win.image_tab.backup_edit.text() == str(win.last_folder)
