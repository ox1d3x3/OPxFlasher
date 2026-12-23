"""Fix bootloader fastboot (China hardware on ColorOS 17): Android 16's abl / engineering_cdt back."""

import hashlib
import json
import os

import pytest

from opx import fixboot as fx
from opx import profile as profiles

OP13 = profiles.load("oneplus-13")
ABL16 = b"\x7fELF" + b"abl-from-16.0.10.501" + os.urandom(8192)
CDT16 = b"CDT\x00" + os.urandom(4096)
ABL17 = b"\x7fELF" + b"abl-from-17.0.1.202-" + os.urandom(8192)


@pytest.fixture
def broken(fake_device, fb_state):
    """A China-hardware phone on 17: its 17 abl leaves the bootloader without fastboot."""
    for slot in ("a", "b"):
        (fake_device / "by-name" / f"abl_{slot}").write_bytes(ABL17 + b"\0" * 32768)
        (fake_device / "by-name" / f"engineering_cdt_{slot}").write_bytes(b"CDT\x00seventeen" + b"\0" * 16384)
    fb_state(abl_needed=b"\x7fELFabl-from-16".hex())
    return fake_device


def images(tmp_path, abl=ABL16, cdt=CDT16, name="PJZ110_16.0.10.501(CN01)"):
    (tmp_path / "abl.img").write_bytes(abl)
    (tmp_path / "engineering_cdt.img").write_bytes(cdt)
    fix = fx.from_files(tmp_path / "abl.img", tmp_path / "engineering_cdt.img")
    fix.version = fx.parse_version(name)
    return fix


def test_versions():
    assert fx.parse_version("CPH2653_16.0.7.201(EX01)") == (16, 0, 7, 201)
    assert fx.version_ok((16, 0, 10, 501)) and fx.version_ok((16, 0, 10, 600))  # the last China / Global 16
    assert not fx.version_ok((16, 0, 9, 402)) and not fx.version_ok((16, 0, 3, 501))  # earlier 16: doesn't work
    assert not fx.version_ok((16, 0, 2, 400)) and not fx.version_ok((17, 0, 0, 102))
    assert not fx.version_ok((15, 0, 0, 900)) and not fx.version_ok(None)


def test_checks(tmp_path):
    assert fx.check_images(images(tmp_path)) == []
    assert fx.check_images(images(tmp_path, name="CPH2653_16.0.10.600(EX01)")) == []  # Global 16 works too
    old = fx.check_images(images(tmp_path, name="PJZ110_16.0.9.402(CN01)"))
    assert any("16.0.10.501 (China, PJZ110) or 16.0.10.600 (Global)" in p for p in old)
    assert any("16.0.10.501" in p for p in fx.check_images(images(tmp_path, name="PJZ110_17.0.1.202(CN01)")))
    assert any("isn't a signed bootloader" in p for p in fx.check_images(images(tmp_path, abl=os.urandom(9000))))
    assert any("empty or blank" in p for p in fx.check_images(images(tmp_path, cdt=b"\0" * 8192)))
    assert any("bigger than abl" in p for p in fx.check_images(images(tmp_path), {"abl": 1000}))
    loose = images(tmp_path)
    loose.version = None
    assert any("confirm" in p for p in fx.check_images(loose))
    loose.confirmed = True
    assert fx.check_images(loose) == []


def test_eligibility():
    problems, warnings = fx.eligibility(OP13, "17", "cn")
    assert problems == [] and fx.RELOCK_WARNING in warnings and fx.HARDWARE_WARNING in warnings
    assert fx.eligibility(OP13, "16", "cn")[0]  # fastboot isn't broken on 16
    problems, warnings = fx.eligibility(OP13, "17", "glo")
    assert not problems and "Global hardware" in warnings[0]  # a warning, not a block: converted phones
    assert fx.eligibility(profiles.load("oneplus-15"), "17", "cn")[0]


def test_fix_through_fastbootd(adb, fastboot, broken, fb_state, tmp_path):
    fix = images(tmp_path)
    said = []
    assert fx.run_fastbootd(adb, fastboot, OP13, fix, said.append, wait=20)
    log = fb_state.read()["log"]
    writes = [e for e in log if e.startswith("flash ")]
    assert writes == ["flash abl_b", "flash engineering_cdt_b", "flash abl_a", "flash engineering_cdt_a"]
    assert log[0] == "adb reboot fastboot" and fb_state.read()["mode"] == "bootloader"
    for slot in ("a", "b"):
        assert (broken / "by-name" / f"abl_{slot}").read_bytes().startswith(ABL16)
        assert (broken / "by-name" / f"engineering_cdt_{slot}").read_bytes().startswith(CDT16)
    assert "Bootloader fastboot is back." in said


def test_fastbootd_refuses_a_locked_bootloader(adb, fastboot, broken, fb_state, tmp_path):
    fb_state(unlocked=False)
    with pytest.raises(fx.FixBootError, match="locked"):
        fx.run_fastbootd(adb, fastboot, OP13, images(tmp_path), lambda s: None, wait=20)
    assert not [e for e in fb_state.read()["log"] if e.startswith("flash")]


def test_fix_with_root(adb, fastboot, broken, fb_state, tmp_path):
    fix = images(tmp_path)
    said = []
    before = {f: (broken / "by-name" / f).read_bytes() for f in ("abl_a", "abl_b", "engineering_cdt_a",
                                                                  "engineering_cdt_b")}
    assert fx.run_root(adb, fastboot, OP13, fix, tmp_path / "saved", said.append, wait=20)
    for name, data in before.items():  # the phone's own copies were saved first
        assert (tmp_path / "saved" / f"{name}.img").read_bytes() == data
    for slot in ("a", "b"):
        assert (broken / "by-name" / f"abl_{slot}").read_bytes().startswith(ABL16)
        assert (broken / "by-name" / f"engineering_cdt_{slot}").read_bytes().startswith(CDT16)
    log = (tmp_path / "commands.log").read_text()
    assert log.index("of=/dev/block/by-name/abl_b") < log.index("of=/dev/block/by-name/abl_a")  # inactive first
    assert "rm -f /data/local/tmp/opx-fix-abl.img" in log
    assert not list((broken / "data-local-tmp").iterdir())
    assert fb_state.read()["log"][-1] == "adb reboot bootloader" and fb_state.read()["mode"] == "bootloader"
    assert "Bootloader fastboot is back." in said


def test_root_way_needs_an_unlocked_bootloader_and_root_is_no_proof(adb, fastboot, broken, fb_state, tmp_path):
    """GhostLock (CVE-2026-43499) and others root a locked phone: a wrong abl there can't be repaired."""
    f = broken / "props.json"
    f.write_text(json.dumps({**json.loads(f.read_text()), "ro.boot.verifiedbootstate": "green"}))
    before = (broken / "by-name" / "abl_a").read_bytes()
    with pytest.raises(fx.FixBootError, match="Nothing was written.*fastbootd way"):
        fx.run_root(adb, fastboot, OP13, images(tmp_path), tmp_path / "saved", lambda s: None, wait=20)
    log = (tmp_path / "commands.log").read_text()
    assert "of=" not in log and " push " not in log and (broken / "by-name" / "abl_a").read_bytes() == before
    (broken / "bootconfig").write_text('androidboot.vbmeta.device_state = "unlocked\n')  # only hidden from apps
    assert fx.run_root(adb, fastboot, OP13, images(tmp_path), tmp_path / "saved", lambda s: None, wait=20)


def test_root_write_that_doesnt_read_back_stops(adb, fastboot, broken, fb_state, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DD_CORRUPT", "abl_b")
    with pytest.raises(fx.FixBootError, match="doesn't read back"):
        fx.run_root(adb, fastboot, OP13, images(tmp_path), tmp_path / "saved", lambda s: None, wait=20)
    assert (broken / "by-name" / "abl_a").read_bytes().startswith(ABL17)  # the active slot wasn't touched
    assert fb_state.read()["mode"] == "android"  # and the phone wasn't restarted


def test_root_needs_root(adb, fastboot, broken, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_ACCESS", "none")
    with pytest.raises(fx.FixBootError, match="No root"):
        fx.run_root(adb, fastboot, OP13, images(tmp_path), tmp_path / "saved", lambda s: None)


def test_a_fix_that_doesnt_take_says_so(adb, fastboot, broken, fb_state, tmp_path):
    said = []
    fake17 = images(tmp_path, abl=ABL17)  # passes the checks, but it's not what the bootloader needs
    assert not fx.run_fastbootd(adb, fastboot, OP13, fake17, said.append, wait=3)
    assert any("didn't show up" in s for s in said)


def test_images_from_a_backup(tmp_path):
    folder = tmp_path / "backup"
    folder.mkdir()
    parts = []
    for name, data in (("abl_a", ABL16), ("engineering_cdt_a", CDT16), ("abl_b", b"old"), ("engineering_cdt_b", b"old")):
        (folder / f"{name}.img").write_bytes(data)
        parts.append({"file": f"{name}.img", "sha256": hashlib.sha256(data).hexdigest()})
    (folder / "manifest.json").write_text(json.dumps({
        "device": {"build": "PJZ110_16.0.10.501(CN01)", "slot_suffix": "_a"}, "partitions": parts}))
    fix = fx.from_backup(folder)
    assert fix.files["abl"].name == "abl_a.img" and fix.version == (16, 0, 10, 501)  # the running slot's
    assert fx.check_images(fix) == []
    (folder / "abl_a.img").write_bytes(ABL16[:-1] + bytes([ABL16[-1] ^ 0xFF]))  # always a different byte
    with pytest.raises(fx.FixBootError, match="damaged"):
        fx.from_backup(folder)


def test_images_from_a_rom(tmp_path):
    import romfactory as rf
    from test_convert import images as rom_images

    parts = {**rom_images(), "abl": ABL16, "engineering_cdt": CDT16}
    meta = rf.ota_metadata(product="PJZ110", android="16")
    meta["post-display-id"] = "PJZ110_16.0.10.501(CN01)"
    ota = rf.build_ota_zip(tmp_path / "PJZ110_16.zip", rf.build_payload(parts), meta)
    fix = fx.from_rom(ota, tmp_path / "work")
    assert fix.version == (16, 0, 10, 501)
    assert fix.files["abl"].read_bytes().startswith(ABL16)
    assert fx.check_images(fix) == []


def test_pick_the_newest_android_16_build():
    from opx import catalog

    rels = [catalog.Release(i, "", "CN", "PJZ110", v) for i, v in enumerate(
        ["PJZ110_17.0.1.202(CN01)", "PJZ110_16.0.10.501(CN01)", "PJZ110_16.0.9.402(CN01)", "PJZ110_16.0.2.400(CN01)"])]
    assert fx.pick_release(rels).version == "PJZ110_16.0.10.501(CN01)"
    assert fx.pick_release(rels[2:]) is None  # 16.0.9.402 and older: not confirmed

    glo = [catalog.Release("g1", "", "GLO", "CPH2653", "CPH2653_16.0.10.600(EX01)"),
           catalog.Release("g2", "", "GLO", "CPH2653", "CPH2653_17.0.1.202(EX01)")]
    seen = []

    def fetch(model):
        seen.append(model)
        return rels if model == "PJZ110" else glo

    assert fx.find_release("CPH2653", fetch).version == "PJZ110_16.0.10.501(CN01)" and seen == ["PJZ110"]
    assert fx.find_release("CPH2653", lambda m: [] if m == "PJZ110" else glo).version == "CPH2653_16.0.10.600(EX01)"
    assert fx.find_release("CPH2653", lambda m: []) is None


def test_images_from_the_official_server_without_the_whole_package(tmp_path):
    """Only the zip directory, the payload manifest and the two images are fetched; an expired link renews."""
    import romfactory as rf
    from test_convert import images as rom_images
    from test_otadl import CHECK, OplusServer

    from opx import catalog

    parts = {**rom_images(), "abl": ABL16, "engineering_cdt": CDT16, "big": os.urandom(3 << 20)}
    ota = rf.build_ota_zip(tmp_path / "pkg.zip", rf.build_payload(parts), rf.ota_metadata(product="PJZ110"))
    body = ota.read_bytes()
    srv = OplusServer(body=body, ttl=3)  # the signed link dies every 3 requests
    rel = catalog.Release("r", "OP 13", "CN", "PJZ110", "PJZ110_16.0.10.501(CN01)", source_url=CHECK)
    fix = fx.from_release(rel, tmp_path / "out", opener=srv)
    assert fix.version == (16, 0, 10, 501) and fx.check_images(fix) == []
    assert fix.files["abl"].read_bytes().startswith(ABL16)
    assert fix.files["engineering_cdt"].read_bytes().startswith(CDT16)
    fetched = 0
    for rng in srv.ranges_asked():
        start, _, end = rng.split("=")[1].partition("-")
        fetched += int(end) - int(start) + 1
    assert fetched < len(body) // 2  # not the whole package (the 3 MB "big" image is never read)


def test_fixboot_cli(adb_env, fb_state, monkeypatch, tmp_path, capsys):
    import sys

    from conftest import FAKE_FASTBOOT, tool_cmd

    from opx import cli
    from opx import hardware as hwm

    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, FAKE_FASTBOOT))
    props = json.loads((adb_env / "props.json").read_text())
    props["ro.build.version.release"] = "17"
    (adb_env / "props.json").write_text(json.dumps(props))
    for slot in ("a", "b"):
        (adb_env / "by-name" / f"abl_{slot}").write_bytes(ABL17 + b"\0" * 32768)
        (adb_env / "by-name" / f"engineering_cdt_{slot}").write_bytes(b"CDT\x00seventeen" + b"\0" * 16384)
    fb_state(abl_needed=b"\x7fELFabl-from-16".hex())
    hwm.put("FAKE0001", "cn")
    (tmp_path / "abl.img").write_bytes(ABL16)
    (tmp_path / "engineering_cdt.img").write_bytes(CDT16)
    files = ["fixboot", "--abl", str(tmp_path / "abl.img"), "--engineering-cdt", str(tmp_path / "engineering_cdt.img")]
    assert cli.main(files) == 3 and "confirm" in capsys.readouterr().err  # loose files: the build isn't known
    assert cli.main([*files, "--android16", "--dry-run"]) == 0
    monkeypatch.setattr("builtins.input", lambda *a: "FIX")
    assert cli.main([*files, "--android16", "--via", "root"]) == 0
    out = capsys.readouterr().out
    assert "Bootloader fastboot is back." in out and fx.RELOCK_WARNING in out
    assert (adb_env / "by-name" / "abl_a").read_bytes().startswith(ABL16)
