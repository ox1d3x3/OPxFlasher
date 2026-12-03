"""Check for update: the phone's own variant only, strictly newer, never from a recovery."""

import pytest
from test_gui import settle, window  # noqa: F401

from opx import catalog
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

    from opx.gui import app as gui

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
    opened = {}

    class FakeCatalog:
        def __init__(self, parent, run_job, model, android="", build="", select_id="", headline=""):
            opened.update(model=model, select_id=select_id, headline=headline)
            self.downloaded = None

        def exec(self):
            return 0

    monkeypatch.setattr(gui, "CatalogDialog", FakeCatalog)
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: self.defaultButton())  # "Download and install"
    win.check_for_update()
    settle(app)
    assert opened == {"model": "CPH2653", "select_id": "g3",
                      "headline": "Update for your phone: CPH2653_17.0.1.200(EX01)"}
