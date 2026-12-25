"""Check for update: the phone's own variant only, strictly newer, never from a recovery."""

import pytest
from test_gui import settle, window  # noqa: F401

from opx import catalog, settings
from opx import update as up
from opx.profile import load


def op13():
    return load("oneplus-13")


def rel(id, model, region, version, ts=""):
    return catalog.Release(id=id, device="OnePlus 13", region=region, model=model, version=version,
                           build_timestamp=ts, source_url="https://gauss-componentotacostmanual-eu.allawnfs.com/x.zip")


RELEASES = [
    rel("g1", "CPH2653", "GLO", "CPH2653_16.0.5.700(EX01)"),
    rel("g2", "CPH2653", "GLO", "CPH2653_17.0.0.102(EX01)"),
    rel("g3", "CPH2653", "GLO", "CPH2653_17.0.1.200(EX01)"),
    rel("e1", "CPH2653", "EU", "CPH2653_17.0.2.300(EX01)"),  # EU: same model, other region
    rel("c1", "PJZ110", "CN", "PJZ110_17.0.3.400(CN01)"),
    rel("i1", "CPH2649", "IN", "CPH2649_17.0.1.200(IN01)"),
]


def props(model="CPH2653", product="CPH2653", display="CPH2653_17.0.0.102(EX01)", **extra):
    return {"ro.product.model": model, "ro.product.name": product, "ro.build.display.id": display, **extra}


def test_offers_the_newest_build_of_the_same_variant():
    res = up.check(props(), op13(), RELEASES)
    assert res.installed.region == "GLO" and res.installed.version == (17, 0, 0, 102)
    assert [r.id for r in res.candidates] == ["g3", "g2", "g1"]  # never EU, CN or IN builds
    assert res.update.id == "g3"


def test_eu_phone_gets_eu_builds_only():
    res = up.check(props(product="CPH2653EEA"), op13(), RELEASES)
    assert res.installed.region == "EU" and [r.id for r in res.candidates] == ["e1"]


def test_up_to_date_and_never_older():
    res = up.check(props(display="CPH2653_17.0.1.200(EX01)"), op13(), RELEASES)
    assert res.update is None and res.latest.id == "g3"
    res = up.check(props(display="CPH2653_17.0.5.900(EX01)"), op13(), RELEASES)
    assert res.update is None  # the catalog only has older ones: nothing is offered


def test_china_phone():
    res = up.check(props(model="PJZ110", product="PJZ110", display="PJZ110_16.0.7.201(CN01)"), op13(), RELEASES)
    assert res.update.id == "c1"


def test_build_tag_must_match_when_both_have_one():
    odd = [rel("x", "CPH2653", "GLO", "CPH2653_17.0.9.999(IN01)")]
    assert up.check(props(), op13(), odd).candidates == []


def test_recovery_or_missing_props_are_refused():
    with pytest.raises(up.UpdateError, match="recovery"):
        up.check(props(**{"ro.twrp.version": "3.7"}), op13(), RELEASES)
    with pytest.raises(up.UpdateError, match="installed build"):
        up.check({"ro.product.model": "CPH2653"}, op13(), RELEASES)


def test_version_helpers():
    assert up.parse_version("PJZ110_17.0.1.202(CN01)") == (17, 0, 1, 202)
    assert up.suffix("PJZ110_17.0.1.202(CN01)") == "CN01" and up.suffix("17.0.1") == ""
    assert up.region_code("Global") == "GLO" and up.region_code("EEA") == "EU" and up.region_code("?") == ""


# --- CLI ----------------------------------------------------------------------------------


def test_cli_update(adb_env, capsys, monkeypatch, tmp_path):
    from opx import cli

    fake = up.Result(installed=up.installed(props(), op13()),
                     candidates=[RELEASES[2], RELEASES[1]], update=RELEASES[2])
    monkeypatch.setattr(up, "check", lambda *a, **k: fake)
    assert cli.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "Update:    CPH2653_17.0.1.200(EX01)" in out and "opx install-in-recovery" in out
    fake.update = None
    assert cli.main(["update"]) == 0
    assert "Up to date" in capsys.readouterr().out
    got = []
    fake.update = RELEASES[2]
    monkeypatch.setattr(catalog, "download", lambda rel, dest, **k: got.append(rel.id) or (dest / rel.filename))
    assert cli.main(["update", "--download", str(tmp_path)]) == 0
    assert got == ["g3"] and "Saved" in capsys.readouterr().out


# --- which phones have AERA -----------------------------------------------------------------


def test_custom_recovery_is_remembered_per_phone():
    from opx import customrec as cr

    assert cr.installed("S1") == ""
    cr.remember("S1")
    assert cr.installed("S1") == "AERA" and cr.installed("S2") == ""
    cr.forget("S1")
    assert cr.installed("S1") == ""
    assert cr.running_name({"ro.product.name": "aera_dodge"}) == "AERA"
    assert cr.running_name({"ro.orangefox.version": "R11"}) == "OrangeFox"
    assert cr.running_name({"ro.product.name": "CPH2653"}) == ""


# --- GUI --------------------------------------------------------------------------------------


def test_gui_check_for_update(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    app, win = window
    assert win.session is not None and win.update_btn.isEnabled()
    fake = up.Result(installed=up.installed(props(), op13()), candidates=[RELEASES[2]], update=None)
    monkeypatch.setattr(up, "check", lambda *a, **k: fake)
    seen = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: seen.append(a[2]))
    win.check_for_update()
    settle(app)
    assert seen and "Up to date" in seen[0]

    fake.update = RELEASES[2]
    from opx.gui import update_dialog

    shown = []
    monkeypatch.setattr(update_dialog.UpdateDialog, "exec", lambda self: shown.append(self.release.id) or 0)
    win.check_for_update()
    settle(app)
    assert shown == ["g3"] and not win.downloads.items and "not now" in win.log.toPlainText()

    from PySide6.QtWidgets import QDialog

    monkeypatch.setattr(update_dialog.UpdateDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    win.check_for_update()
    settle(app)
    assert win.tabs.current_page() is win.guide_page and "Cooking CPH2653_17.0.1.200(EX01)" in win.log.toPlainText()


@pytest.fixture
def wizard(window, monkeypatch, tmp_path):
    """Makes the update window for a phone that runs Global 17 on China hardware."""
    from PySide6.QtWidgets import QMessageBox

    from opx.gui.update_dialog import UpdateDialog

    app, win = window
    monkeypatch.setattr(win.downloads, "go_on", lambda: None)  # queued, never really downloaded
    settings.put("download_folder", str(tmp_path / "roms"))
    monkeypatch.setattr("shutil.disk_usage", lambda p: type("U", (), {"free": 500_000_000_000})())
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    result = up.Result(installed=up.installed(props(), op13()), candidates=[RELEASES[2]], update=RELEASES[2])
    made = []

    def make():
        made.append(UpdateDialog(win, result))
        return made[-1]

    yield win, make
    for d in made:
        d.deleteLater()


def test_update_window_steps_settings_and_profile(wizard, tmp_path):
    from opx import hardware as hwm
    from opx import romprofile as rp

    win, make = wizard
    serial = win.session.serial
    d = make()
    assert d.steps.currentIndex() == 0 and d.next_btn.text() == "Download and install..." and d.back_btn.isHidden()
    d.next()
    assert not d.next_btn.isEnabled() and "Choose one" in d.hw_note.text()  # never guessed for a converted phone
    d.hw_cn.click()
    d.for_recovery.click()
    d.keep_recovery.click()
    d.keep_logo.click()
    assert d.next_btn.isEnabled() and "abl and engineering_cdt stay" in d.hw_note.text()
    d.next()
    assert d.next_btn.text() == "Start cooking" and "custom recovery, boot logo, abl" in d.summary.text()
    d.previous()
    d.for_opx.click()  # changed my mind
    d.next()
    assert "image folder" not in d.summary.text()
    d.name_edit.setText("")
    assert not d.next_btn.isEnabled()
    d.name_edit.setText("My converted 13")
    assert not win.downloads.items  # nothing starts before the last button
    d.next()
    job = win.downloads.items[0]
    assert d.download is job and job.is_update and (job.make_folder, job.make_zip, job.hardware, job.keep_recovery,
                                                    job.keep_logo) == (False, True, "cn", True, True)
    assert job.folder == tmp_path / "roms" and hwm.get(serial) == "cn" and settings.get("keep_logo") is True
    assert rp.for_phone(serial) == ("My converted 13", rp.RomProfile(False, True, "cn", True, True, str(tmp_path / "roms")))

    # it's in the queue: a second start says so instead of quietly keeping the first one's settings
    again = make()
    again._show(2)
    again.next()
    assert again.download is None and "downloading already" in again.problem.text() and len(win.downloads.items) == 1

    # the next update: Next, Next, Start cooking
    win.downloads.items.clear()
    d = make()
    assert "My converted 13" in d.profile_line.text() and not d.hw_cn.isEnabled()  # set on the Phone page now
    for _ in range(3):
        assert d.next_btn.isEnabled()
        d.next()
    job = win.downloads.items[0]
    assert (job.make_folder, job.make_zip, job.hardware, job.keep_recovery, job.keep_logo) == (False, True, "cn", True, True)


def test_update_window_profiles_can_be_switched_and_deleted(wizard, tmp_path):
    from opx import hardware as hwm
    from opx import romprofile as rp

    win, make = wizard
    rp.save("Zip only", rp.RomProfile(False, True, "global", True, False, str(tmp_path)))
    rp.save("Folder", rp.RomProfile(True, False, "", False, False, str(tmp_path)), win.session.serial)
    hwm.put(win.session.serial, "cn")
    d = make()
    assert d.profiles.currentData() == "Folder" and d.for_opx.isChecked()
    d.profiles.setCurrentIndex(d.profiles.findData("Zip only"))
    d._profile_picked()
    assert d.for_recovery.isChecked() and not d.for_opx.isChecked()
    assert d.hw_cn.isChecked() and not d.hw_global.isEnabled()  # another phone's hardware is never taken over
    d._delete_profile()
    assert rp.names() == ["Folder"] and d.profiles.currentData() == "" and d.for_recovery.isChecked()


def test_update_window_says_what_doesnt_fit(wizard, monkeypatch):
    win, make = wizard
    monkeypatch.setattr(RELEASES[2], "size", 8_700_000_000)
    d = make()
    d.hw_cn.click()
    d._show(2)
    d.remember.setChecked(False)
    monkeypatch.setattr("shutil.disk_usage", lambda p: type("U", (), {"free": 0})())
    d.next()
    assert "Not enough space" in d.problem.text() and not win.downloads.items and d.steps.currentIndex() == 2


def test_profiles_file_edited_by_hand():
    from opx import romprofile as rp

    rp.path().parent.mkdir(parents=True, exist_ok=True)
    rp.path().write_text('{"profiles": {"a": {"make_zip": "yes", "hardware": "x", "folder": "D:/r"}, "b": 3}, '
                         '"phones": {"S1": "a", "S2": "gone", "S3": 7}}')
    assert rp.get("a") == rp.RomProfile(folder="D:/r") and rp.get("b") is None
    assert rp.for_phone("S1")[0] == "a" and rp.for_phone("S2") == rp.for_phone("S3") == rp.for_phone("") == ("", None)
    with pytest.raises(ValueError):
        rp.save("  ", rp.RomProfile())
    rp.path().write_text("broken")
    assert rp.names() == []
    rp.save(" My   phone ", rp.RomProfile(), "S1")
    assert rp.for_phone("S1")[0] == "My phone"
    rp.delete("My phone")
    assert rp.for_phone("S1") == ("", None)


@pytest.mark.parametrize("points", [10, 13])
def test_update_window_cuts_nothing_off(wizard, monkeypatch, points):
    """Each step, with the longest texts there are: a 13T's note, a deep folder, a problem."""
    from PySide6.QtWidgets import QApplication
    from test_look import bigger, cut_off

    from opx.gui import theme

    win, make = wizard
    app = QApplication.instance()
    theme.apply(app, "light")
    try:
        if points != 10:
            bigger(app, points)
        monkeypatch.setattr(win.session, "profile", load("oneplus-13t"))
        settings.put("download_folder", "C:/Users/somebody/Downloads/" + "a rather long folder name/" * 5)
        d = make()
        d.hw_cn.click()
        d.for_recovery.setChecked(True)
        d.show()
        for step in range(3):
            d._show(step)
            if step == 2:
                d._stop("This build is downloading already, with other settings. Cancel it there first.")
            settle(app, 4)
            assert not cut_off(d), f"step {step + 1}: {cut_off(d)}"
    finally:
        theme.apply(app)
