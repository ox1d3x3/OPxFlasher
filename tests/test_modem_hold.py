"""Keep my phone's modem: OnePlus 13 from 17.0.2.300 on (the new region lock in its modem), on every route."""

import json
import os
import zipfile

import pytest
import romfactory as rf
from test_convert import LOGICAL, images
from test_flash import ALLOW, CN_PARTS, backup_of, phone  # noqa: F401  (fixture)
from test_plan import put
from test_rom_install import MB, Phone
from test_rom_install import pytestmark as posix_shell
from test_update import op13, props, rel, window, wizard  # noqa: F401  (fixtures)
from test_verify import boot_set

from opx import convert as cv
from opx import flash as fl
from opx import inrecovery as ir
from opx import modemhold as mh
from opx import plan as pn
from opx.profile import load
from opx.rom.ota import open_rom
from opx.session import open_session

BUILT = 1794230563  # Global 17.0.1.202 on a phone
MODEM = b"\x7fNEW MODEM" + b"m" * 5000


def rom17(folder, version="17.0.2.300", product="CPH2653", ts=BUILT + 40 * 86400, name="ota", **more):
    folder.mkdir(parents=True, exist_ok=True)
    parts = {**images(), **boot_set(), "recovery": rf.build_boot_image(b"rec", size=4096), "engineering_cdt": os.urandom(4096), "modem": MODEM, **more}
    meta = rf.ota_metadata(codename="dodge", product=product, android="17")
    meta["post-timestamp"] = str(ts)
    if version:
        meta["post-display-id"] = f"{product}_{version}(EX01)"
    payload = rf.build_payload(parts, groups={"qti_dynamic_partitions": LOGICAL})
    return open_rom(rf.build_ota_zip(folder / f"{name}.zip", payload, meta)), parts


def test_which_roms_it_is_about(tmp_path):
    p = op13()
    for i, (version, product, ts, yes) in enumerate((
            ("17.0.2.300", "CPH2653", BUILT, True), ("17.0.3.100", "CPH2649IN", BUILT, True),
            ("17.0.1.202", "CPH2653", BUILT + 99 * 86400, False),  # the version decides, not the date
            ("17.0.2.300", "PJZ110", BUILT, False),  # China's own build
            ("17.0.2.300", "CPH2655", BUILT, False),  # nobody looked at that one's modem
            ("", "CPH2653", BUILT + 40 * 86400, True), ("", "CPH2653", BUILT, False))):
        assert mh.concerns_rom(p, rom17(tmp_path / str(i), version, product, ts)[0]) is yes, (version, product)
    # the very same modem in another region's build
    rom, _ = rom17(tmp_path / "na", "17.0.2.300", "CPH2655")
    next(i for i in rom.images if i.name == "modem").sha256 = "591ddb8b" + "0" * 56
    assert mh.concerns_rom(p, rom)
    assert not mh.concerns_rom(load("oneplus-13t"), rom)
    assert mh.concerns_release(op13(), rel("x", "CPH2653", "GLO", "CPH2653_17.0.2.300(EX01)"))
    assert not mh.concerns_release(op13(), rel("x", "CPH2653", "GLO", "CPH2653_17.0.1.202(EX01)"))
    assert not mh.concerns_release(op13(), rel("x", "PJZ110", "CN", "PJZ110_17.0.2.300(CN01)"))


def test_a_real_download_and_what_is_built_from_it(tmp_path):
    """Named as the catalog downloads them, with nothing in the package about its version."""
    p = op13()
    name = catalog_name("CPH2653_17.0.2.300(EX01)")
    rom, _ = rom17(tmp_path, "", name=name, ts=BUILT)
    assert "17-0-2-300" in rom.path.name and mh.rom_version(rom) == (17, 0, 2, 300) and mh.concerns_rom(p, rom)
    how = dict(make_folder=True, keep_recovery_zip=True, hardware="cn", keep_modem=True)
    made = cv.convert_or_reuse(rom, tmp_path / "out", **how)
    assert made["zip"].name.endswith("-17-0-2-300-fullrom-GLO-keeprec-keepmodem-cnhw.zip")
    assert cv.convert_or_reuse(rom, tmp_path / "out", **how) == made  # checked in full, without a modem in it
    for path in made.values():
        assert mh.concerns_rom(p, open_rom(path)), path.name
    old, _ = rom17(tmp_path / "old", "", name=catalog_name("CPH2653_17.0.1.202(EX01)"), ts=BUILT + 99 * 86400)
    assert mh.rom_version(old) == (17, 0, 1, 202) and not mh.concerns_rom(p, old)


def catalog_name(version):
    r = rel("x", "CPH2653", "GLO", version)
    r.ota_version = "CPH2653_11.F.08_3080_202612150000"
    return r.filename[:-len(".zip")]


def test_the_command_line_says_so(tmp_path, capsys):
    from opx import cli

    rom, _ = rom17(tmp_path)
    assert cli.main(["rom", "convert", str(rom.path), "--out", str(tmp_path / "a"), "--hardware", "cn"]) == 0
    out = capsys.readouterr().out
    assert "writes the ROM's modem" in out and "--keep-modem" in out
    assert cli.main(["rom", "convert", str(rom.path), "--out", str(tmp_path / "b"), "--hardware", "cn", "--keep-modem"]) == 0
    assert "writes the ROM's modem" not in capsys.readouterr().out


@pytest.mark.parametrize("installed, status, possible, advised", [
    ("CPH2653_17.0.1.202(EX01)", mh.KEEP, True, True), ("CPH2653_17.0.1.102(EX01)", mh.OLD, False, False),
    ("CPH2653_16.0.10.600(EX01)", mh.OLD, False, False), ("PJZ110_17.0.1.202(CN01)", mh.OTHER, False, False),
    ("CPH2653_17.0.2.300(EX01)", mh.HAS, True, False), ("", mh.UNKNOWN, True, False)])
def test_what_is_advised(installed, status, possible, advised):
    c = mh.choice(op13(), installed, "S1", "CPH2653")
    assert (c.status, c.possible, c.advised) == (status, possible, advised) and "One developer" in c.text


def test_a_kept_modem_is_remembered_and_forgotten():
    p, now = op13(), "CPH2653_17.0.2.300(EX01)"
    mh.remember("S1", p, True)
    assert mh.choice(p, now, "S1").status == mh.KEPT and mh.choice(p, now, "S2").status == mh.HAS
    mh.remember("S1", p, False)
    assert mh.choice(p, now, "S1").status == mh.HAS


def installed(version="17.0.1.202", ts=BUILT, product="CPH2653"):
    out = {"ro.system.build.fingerprint": f"OnePlus/{product}/dodge:17/BP2A.250605.015/U.0:user/release-keys",
           "ro.product.model": product, "ro.system.build.date.utc": str(ts)}
    if version:
        out["ro.build.display.id"] = f"{product}_{version}(EX01)"
    return out


def keep_zip(tmp_path):
    rom, parts = rom17(tmp_path)
    return cv.convert(rom, tmp_path / "out", chunk=MB, hardware="cn", keep_modem=True, keep_recovery_zip=True)["zip"], parts


@posix_shell
def test_the_recovery_zip_leaves_both_modems_alone(tmp_path):
    z, parts = keep_zip(tmp_path)
    assert z.name.endswith("-keeprec-keepmodem-cnhw.zip") and not mh.zip_writes_modem(z)
    with zipfile.ZipFile(z) as zf:
        assert not any("modem" in n for n in zf.namelist())
        assert f"keepmodem 17.0.1.202 {BUILT}" in zf.read("opx/rom.list").decode().splitlines()
        assert json.loads(zf.read("opxflasher-rom.json"))["modem_kept"] == "17.0.1.202"
    p = Phone(tmp_path, parts, installed=installed())
    before = [(p.block / f"modem{s}").read_bytes() for s in ("_a", "_b")]
    code, out = p.install(z)
    assert code == 0, out
    assert [(p.block / f"modem{s}").read_bytes() for s in ("_a", "_b")] == before
    assert (p.block / "boot_a").read_bytes().startswith(parts["boot"])
    assert "- The phone runs 17.0.1.202 now" in out
    assert "Your phone keeps its: custom recovery, modem, fastboot files (China hardware)" in out
    assert "Keeps the phone's modem: it runs 17.0.1.202" in out and "Modem: left alone" in out


@posix_shell
@pytest.mark.parametrize("have, words", [
    (installed("17.0.1.102"), "The phone runs 17.0.1.102"), (installed("16.0.10.600"), "The phone runs 16.0.10.600"),
    (installed("", BUILT - 1), "installed Android is older"), (installed("", BUILT), ""),
    (installed("17.0.2.300", BUILT + 86400), ""), (installed("17.0.1.1000"), "")])
def test_the_installer_refuses_a_modem_that_is_too_old(tmp_path, have, words):
    z, parts = keep_zip(tmp_path)
    p = Phone(tmp_path, parts, installed=have)
    before = p.snapshot()
    code, out = p.install(z)
    assert (code != 0) == bool(words), out
    if words:
        assert words in out and p.snapshot() == before  # nothing written


@posix_shell
def test_an_india_zip_needs_the_version(tmp_path):
    """When India's 17.0.1.202 was built isn't known, so the date can't stand in for a missing version."""
    rom, parts = rom17(tmp_path, product="CPH2649")
    z = cv.convert(rom, tmp_path / "out", chunk=MB, hardware="cn", keep_modem=True)["zip"]
    p = Phone(tmp_path, parts, installed=installed("", BUILT + 86400, "CPH2649"))
    code, out = p.install(z)
    assert code != 0 and "Can't tell which build the phone runs" in out


def test_convert_without_it_and_refusals(tmp_path):
    rom, _ = rom17(tmp_path)
    z = cv.convert(rom, tmp_path / "a", chunk=MB, hardware="cn")["zip"]
    assert mh.zip_writes_modem(z) and "keepmodem" not in z.name
    with pytest.raises(cv.ConvertError, match="only for China hardware"):
        cv.convert(rom, tmp_path / "b", chunk=MB, hardware="global", keep_modem=True)
    old, _ = rom17(tmp_path / "old", "17.0.1.202")
    with pytest.raises(cv.ConvertError, match="only for China hardware"):
        cv.convert(old, tmp_path / "c", chunk=MB, hardware="cn", keep_modem=True)
    with pytest.raises(cv.ConvertError, match="recovery zip"):
        cv.convert(rom, tmp_path / "d", make_zip=False, make_folder=True, keep_modem=True)
    # a folder made from it has the ROM's own modem: the flash window asks
    assert (cv.convert(rom, tmp_path / "e", chunk=MB, make_folder=True, hardware="cn", keep_modem=True)["folder"]
            / "modem.img").exists()
    assert cv.output_name(open_rom(keep_zip(tmp_path / "k")[0])).count("fullrom") == 0


def test_recovery_route_never_reuses_a_zip_that_writes_it(tmp_path, adb):
    rom, _ = rom17(tmp_path)
    plain = cv.convert(rom, tmp_path / "o", chunk=MB, hardware="cn", keep_recovery_zip=True)["zip"]

    def made(path, keep):
        return ir.Runner(open_rom(path), adb, "FAKE0001", tmp_path / "o2", tmp_path / "w",
                         ir.Options(keep_modem=keep, hardware="cn")).make_zip()
    assert made(plain, False) == plain
    other = made(plain, True)
    assert other != plain and not mh.zip_writes_modem(other)
    assert made(other, True) == other
    run = ir.Runner(rom, adb, "S9", tmp_path / "o2", tmp_path / "w", ir.Options(keep_modem=True, hardware="cn"))
    run._note_modem(other)
    assert mh.kept("S9") == "17.0.1.202"
    run._note_modem(plain)
    assert mh.kept("S9") == ""


# --- from the PC ----------------------------------------------------------------------------


@pytest.fixture
def pc(adb, fastboot, phone, fb_state, tmp_path):  # noqa: F811
    for slot in ("_a", "_b"):
        for name in ("abl", "engineering_cdt", "modem"):
            put(phone, f"{name}{slot}", b"\x16" * 8192)
    payload = rf.build_payload({**CN_PARTS, "modem": MODEM}, groups={"main": ["system", "my_region"]})
    meta = rf.ota_metadata(product="CPH2653", android="17", **{"post-display-id": "CPH2653_17.0.2.300(EX01)"})
    rom = open_rom(rf.build_ota_zip(tmp_path / "rom.zip", payload, meta))

    def plan(build="CPH2653_17.0.1.202(EX01)", **options):
        s = open_session("FAKE0001", adb)
        device = pn.device_from_session(s)
        device.facts["build"] = build
        made = fl.prepare(rom, pn.build_report(rom, device), device, fl.FlashOptions(**options, **ALLOW),
                          backup_of(adb, tmp_path))
        return made, fl.Runner(made, rom, s.profile, adb, fastboot, tmp_path / "j.json", tmp_path / "w", wait_timeout=5)
    return plan


def modem_steps(plan):
    return [s for s in plan.steps if s.partition == "modem"]


def test_pc_flash_leaves_it_out(pc):
    plan, _ = pc(hardware="cn", keep_modem=True)
    assert not any("modem" in p for p in plan.problems) and not modem_steps(plan)
    assert any("own modem stays" in w for w in plan.warnings) and any("Custom kernel" in w for w in plan.warnings)
    plan, _ = pc(hardware="cn")
    assert modem_steps(plan) and any("This ROM's modem is written" in w for w in plan.warnings)


def test_flashing_a_modem_ends_the_kept_one(adb, fastboot, phone, fb_state, tmp_path):  # noqa: F811
    from opx import single as sg

    put(phone, "modem_a", b"\x16" * 8192)
    device = pn.device_from_session(open_session("FAKE0001", adb))
    device.profile = op13()
    mh.remember("FAKE0001", device.profile, True)
    (tmp_path / "modem.img").write_bytes(MODEM[:5000] + b"m" * 3192)
    plan, _ = sg.prepare_image_flash(device, None, "modem", tmp_path / "modem.img", skip_backup=True)
    assert plan.ok, plan.problems  # the way back the texts name: Flash image > modem
    fl.Runner(plan, None, device.profile, adb, fastboot, tmp_path / "j.json", tmp_path / "w", wait_timeout=5).run()
    assert (phone / "by-name" / "modem_a").read_bytes().startswith(MODEM[:5000]) and not mh.kept("FAKE0001")


def test_pc_flash_refuses_a_modem_that_cant_stay(pc):
    for build, words in (("CPH2653_17.0.1.102(EX01)", "too old"), ("PJZ110_17.0.1.202(CN01)", "another region")):
        plan, _ = pc(build, hardware="cn", keep_modem=True)
        assert any("can't stay" in p and words in p for p in plan.problems), plan.problems
    plan, _ = pc("", hardware="cn", keep_modem=True)
    assert not any("modem" in p for p in plan.problems)
    assert any("doesn't know what your phone runs" in w for w in plan.warnings)
    plan, _ = pc(hardware="global", keep_modem=True)
    assert any("only for China hardware" in p for p in plan.problems)


# --- the windows ------------------------------------------------------------------------------


def test_update_window_keeps_it_by_itself(wizard):  # noqa: F811
    from opx import hardware as hwm
    from opx import update as up
    from opx.gui.update_dialog import UpdateDialog

    win, _make = wizard
    new = rel("g9", "CPH2653", "GLO", "CPH2653_17.0.2.300(EX01)")

    def open_for(build):
        d = UpdateDialog(win, up.Result(installed=up.installed(props(display=build), op13()), candidates=[new], update=new))
        d.next()
        d.hw_global.click()
        d.for_recovery.setChecked(True)
        assert d.keep_modem.isHidden() and d.modem_note.isHidden()
        d.hw_cn.click()
        assert not d.keep_modem.isHidden() and "region lock" in d.modem_note.text()
        return d

    d = open_for("CPH2653_17.0.1.202(EX01)")
    assert d.new_modem and d.keep_modem.isChecked()
    d.next()
    assert "modem" in d.summary.text() and "The zip writes this ROM's modem" not in d.summary.text()
    d.previous()
    d.keep_modem.click()
    d.next()
    assert "The zip writes this ROM's modem" in d.summary.text()
    d.previous()
    d.keep_modem.click()
    d.next()
    d.next()
    assert win.downloads.items[0].keep_modem and win.downloads.items[0].hardware == "cn"
    d.deleteLater()
    win.downloads.items.clear()
    hwm.put(win.session.serial, "")
    d = open_for("CPH2653_17.0.1.102(EX01)")
    assert not d.keep_modem.isEnabled() and not d.keep_modem.isChecked() and "17.0.1.202" in d.modem_note.text()
    d.deleteLater()


def test_pages_offer_it_for_china_hardware_only(window, tmp_path):  # noqa: F811
    from PySide6.QtWidgets import QApplication

    _app, win = window
    page = win.build_page
    rom, _ = rom17(tmp_path)
    page.open(str(rom.path), "cn", "CPH2653_17.0.1.202(EX01)", "S1")
    for _ in range(100):
        QApplication.processEvents()
        if page.detection is not None:
            break
        import time
        time.sleep(0.02)
    page.want_zip.setChecked(True)
    assert not page.keep_modem.isHidden() and page.keep_modem.isChecked()
    page.hw_global.click()
    assert page.keep_modem.isHidden()

    cat = win.catalog_page
    cat.model, cat.serial, cat.installed = "CPH2653", "S1", "CPH2653_17.0.1.202(EX01)"
    cat.selected = lambda: rel("g9", "CPH2653", "GLO", "CPH2653_17.0.2.300(EX01)")
    cat.for_recovery.setChecked(True)
    cat._set_hardware("cn")
    cat._update_buttons()
    assert not cat.keep_modem.isHidden() and cat.keep_modem.isChecked()
    cat._set_hardware("global")
    cat._update_buttons()
    assert cat.keep_modem.isHidden()
