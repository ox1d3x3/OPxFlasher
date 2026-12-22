"""Keep my boot logo: splash stays the phone's own on every route."""

import json
import zipfile

import pytest
import romfactory as rf
from test_convert import images, make_ota
from test_flash import ALLOW, ROM_PARTS, backup_of, phone, setup  # noqa: F401  (fixture)
from test_inrecovery import aera_phone  # noqa: F401  (fixture)
from test_plan import put
from test_verify import boot_set

from opx import convert as cv
from opx import flash as fl
from opx import inrecovery as ir
from opx import plan as pn
from opx import single as sg
from opx.profile import load
from opx.rom.ota import open_rom
from opx.session import open_session

LOGO = b"\0" * 16384 + b"SPLASH LOGO!" + b"L" * 4084


def ota_with_logo(tmp_path):
    return make_ota(tmp_path, parts={**images(), **boot_set(), "splash": LOGO,
                                     "recovery": rf.build_boot_image(b"rec", size=4096)})[0]


def test_zip_leaves_the_logo_out_and_the_folder_keeps_it(tmp_path):
    said = []
    made = cv.convert(open_rom(ota_with_logo(tmp_path)), tmp_path / "o", make_folder=True, keep_splash=True,
                      keep_recovery_zip=True, stage=said.append)
    assert made["zip"].name.endswith("-keeprec-keeplogo.zip") and "keeplogo" not in made["folder"].name
    with zipfile.ZipFile(made["zip"]) as zf:
        lines = zf.read("opx/rom.list").decode().splitlines()
        assert "keeplogo" in lines and not any(" splash " in ln for ln in lines)
        assert not any("splash" in n for n in zf.namelist())
        assert json.loads(zf.read("opxflasher-rom.json"))["logo_kept"] is True
    assert (made["folder"] / "splash.img").read_bytes()[:len(LOGO)] == LOGO
    assert any("yours stays" in s for s in said) and any("flash window" in s for s in said)
    assert not ir.zip_writes_logo(made["zip"])
    # made again: that very zip is reused; without the option it's another one
    again = cv.convert_or_reuse(open_rom(ota_with_logo(tmp_path)), tmp_path / "o", keep_splash=True, keep_recovery_zip=True)
    assert again["zip"] == made["zip"]
    plain = cv.convert(open_rom(ota_with_logo(tmp_path)), tmp_path / "o")["zip"]
    assert plain != made["zip"] and ir.zip_writes_logo(plain)
    # a converted zip converted again keeps one suffix
    assert "keeplogo" not in cv.output_name(open_rom(made["zip"]))


def test_a_rom_without_a_logo_and_a_folder_only(tmp_path):
    said = []
    ota, _ = make_ota(tmp_path)
    cv.convert(open_rom(ota), tmp_path / "o", keep_splash=True, stage=said.append)
    assert any("no boot logo" in s for s in said)
    with pytest.raises(cv.ConvertError, match="recovery zip options"):
        cv.convert(open_rom(ota), tmp_path / "o2", make_zip=False, make_folder=True, keep_splash=True)


def test_relock_warning_when_vbmeta_checks_the_logo(tmp_path):
    parts = {**images(), **boot_set(), "splash": rf.pad(LOGO)}
    parts["vbmeta"] = rf.build_vbmeta(1, hashes=[("splash", parts["splash"])])
    said = []
    ota, _ = make_ota(tmp_path, parts=parts)
    cv.convert(open_rom(ota), tmp_path / "o", keep_splash=True, stage=said.append)
    assert any("never relock" in s for s in said)


@pytest.mark.parametrize("keep", [True, False])
def test_pc_flash(adb, fastboot, phone, fb_state, tmp_path, monkeypatch, keep):  # noqa: F811
    for slot in ("_a", "_b"):
        put(phone, f"splash{slot}", b"M" * len(LOGO))
    monkeypatch.setitem(ROM_PARTS, "splash", LOGO)
    plan, runner = setup(adb, fastboot, tmp_path, fl.FlashOptions(**ALLOW, keep_splash=keep))
    assert plan.ok, plan.problems
    assert any(s.partition == "splash" for s in plan.steps) != keep
    assert any("boot logo stays" in w for w in plan.warnings) == keep
    runner.run()
    for slot in ("_a", "_b"):
        assert (phone / "by-name" / f"splash{slot}").read_bytes().startswith(b"M" if keep else LOGO)


def test_the_recovery_route_makes_a_zip_that_keeps_it(adb, aera_phone, tmp_path):  # noqa: F811
    events = []
    ota = ota_with_logo(tmp_path)
    run = ir.Runner(open_rom(ota), adb, "FAKE0001", tmp_path / "out", tmp_path / "work",
                    ir.Options(keep_splash=True), on_event=events.append)
    first = run.make_zip()
    assert "-keeprec-keeplogo" in first.name and any(e["type"] == "transfer" for e in events)  # and its progress shows

    def again(path, keep):
        return ir.Runner(open_rom(path), adb, "FAKE0001", tmp_path / "out2", tmp_path / "work",
                         ir.Options(keep_splash=keep)).make_zip()
    assert again(first, True) == first  # already leaves both alone
    keeps_recovery = cv.convert(open_rom(ota), tmp_path / "o3", keep_recovery_zip=True)["zip"]
    assert again(keeps_recovery, False) == keeps_recovery
    other = again(keeps_recovery, True)  # it would write the logo: made without
    assert other != keeps_recovery and not ir.zip_writes_logo(other) and ir.zip_keeps_recovery(other)[0]


@pytest.mark.parametrize("partition, data", [("splash", LOGO), ("oplusstanvbk", b"O" * 4096)])
def test_one_image_the_bootloader_refuses_goes_in_from_fastbootd(adb, fastboot, phone, fb_state, tmp_path,  # noqa: F811
                                                                partition, data):
    """OnePlus 13: its bootloader takes boot, recovery, vbmeta ...; the rest only fastbootd writes."""
    for slot in ("_a", "_b"):
        put(phone, f"{partition}{slot}", b"\0" * (1 << 16))
    fb_state(refuse={"bootloader": [partition]})
    device = pn.device_from_session(open_session("FAKE0001", adb))
    device.profile = load("oneplus-13")
    (tmp_path / "x.img").write_bytes(data)
    plan, warnings = sg.prepare_image_flash(device, backup_of(adb, tmp_path), partition, tmp_path / "x.img", "both")
    assert plan.ok, plan.problems
    assert [s.kind for s in plan.steps] == ["to-bootloader", "preflight", "to-fastbootd", "flash-image-fw",
                                            "reboot-from-fastbootd"]
    assert "in fastbootd" in plan.steps[3].label
    fl.Runner(plan, None, device.profile, adb, fastboot, tmp_path / "j.json", tmp_path / "w", wait_timeout=5).run()
    for slot in ("_a", "_b"):
        assert (phone / "by-name" / f"{partition}{slot}").read_bytes().startswith(data)
    # what the bootloader does take still goes the short way
    (tmp_path / "b.img").write_bytes(rf.build_boot_image(b"k", header_version=4))
    short, _ = sg.prepare_image_flash(device, None, "boot", tmp_path / "b.img", skip_backup=True)
    assert "to-fastbootd" not in [s.kind for s in short.steps]


def test_not_a_logo_is_said(tmp_path):
    (tmp_path / "splash.img").write_bytes(b"x" * 4096)
    problems, warnings = sg.check_image("splash", tmp_path / "splash.img")
    assert not problems and any("boot logo image" in w for w in warnings)
    (tmp_path / "splash.img").write_bytes(LOGO)
    assert sg.check_image("splash", tmp_path / "splash.img") == ([], [])
