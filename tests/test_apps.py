"""Built-in debloat lists and the OPPO protected-app patterns."""

import pytest

from opx import apps as ap
from opx import debloatlists as dl


@pytest.mark.parametrize("rom, ids", [("cn", ["min", "rec", "max", "ai", "cn", "gapps", "cnpre"]),
                                      ("glo", ["min", "rec", "ai", "max", "cnpre", "gapps"])])
def test_builtin_lists(rom, ids):
    lists = {b.id: b for b in dl.builtin(rom)}
    assert list(lists) == ids
    for e in dl.entries(rom).values():
        assert ap.check_package(e.package) and e.risk in ("safe", "caution", "expert") and e.name and e.what and e.category
        assert e.lists <= set(ids), e  # every list an app names exists
        assert not dl.is_protected(e.package), e  # the lists and the protected apps don't contradict each other
    for b in lists.values():
        assert b.entries and b.title and b.about
        assert "expert" not in {e.risk for e in b.entries}  # apps that break something are described, never offered
    assert set(lists["min"].packages) <= set(lists["rec"].packages) <= set(lists["max"].packages)
    assert not any(e.careful for e in lists["min"].entries + lists["rec"].entries)


@pytest.mark.parametrize("props, rom", [
    ({"ro.oplus.image.system_ext.area": "domestic", "ro.build.display.id": "X(EX01)"}, "cn"),
    ({"ro.oplus.image.system_ext.area": "gdpr"}, "glo"),
    ({"ro.product.model": "PJZ110", "ro.build.display.id": "CPH2653_17.0.1.202(EX01)"}, "glo"),  # converted: by its system
    ({"ro.build.display.id": "PJZ110_16.0.3.501(CN01)"}, "cn"),
    ({"ro.vendor.oplus.regionmark": "CN"}, "cn"), ({"ro.vendor.oplus.regionmark": "IN"}, "glo"), ({}, "glo")])
def test_which_lists_fit_a_phone(props, rom):
    assert dl.rom_of(props) == rom


def test_protected_on_every_phone():
    for p in ("com.sukisu.ultra", "com.oplus.battery", "vendor.x_rro", "com.google.android.cellbroadcastreceiver",
              "com.android.emergency", "com.sec.phone", "com.miui.securitycenter"):
        assert ap.keep_reason(p) == "On the protected list", p
    assert not ap.keep_reason("com.heytap.browser") and not ap.keep_reason("xcom.sec.phone.y")


def test_cli_built_in_lists(adb_env, monkeypatch, tmp_path, capsys):
    import json

    from opx import cli

    monkeypatch.setattr(ap, "undo_dir", lambda: tmp_path / "debloat")
    assert cli.main(["apps", "lists"]) == 0
    assert "glo/rec" in capsys.readouterr().out
    assert cli.main(["apps", "remove", "--list", "nope"]) == 2
    assert cli.main(["apps", "remove", "--list", "max", "-y"]) == 0
    state = json.loads((adb_env / "packages.json").read_text())
    assert state["com.heytap.browser"]["removed"] and not state["com.oplus.games"]["removed"]  # careful: left out
    assert "--careful" in capsys.readouterr().out
    assert cli.main(["apps", "remove", "--list", "aggressive", "--careful", "-y"]) == 0
    assert json.loads((adb_env / "packages.json").read_text())["com.oplus.games"]["removed"]


@pytest.mark.parametrize(("pkg", "kept"), [
    ("com.oplus.athena", True), ("com.google.android.gms", True), ("com.android.webview", True),
    ("com.topjohnwu.magisk", True), ("com.oplus.framework.x", True),
    ("com.android.systemui.overlay.thing", True),  # *overlay*
    ("vendor.foo_rro", True),  # *_rro
    ("com.opos.ads", False), ("com.heytap.browser", False),
])
def test_oppo_protected_apps(pkg, kept):
    from opx import profile

    assert bool(ap.keep_reason(pkg, profile.load("oneplus-13").keep_apps)) == kept
