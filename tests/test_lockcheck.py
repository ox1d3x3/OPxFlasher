"""The lock check: it may only say "nothing custom found" when every partition is proved to be the ROM's."""

import hashlib
import json
import os

import pytest
import romfactory as rf

from opx import flash as fl
from opx import flashlog, lockcheck
from opx import plan as pn
from opx.rom import avb
from opx.rom.ota import open_rom
from opx.session import open_session

BUILD = "PJZ110_16.0.3.501(CN01)"
BOARD = {"ro.boot.prjname": "23893"}
SYSTEM_VBMETA = rf.build_vbmeta(1)


def kernel_boot(release: str) -> bytes:
    return rf.pad(rf.build_kernel_boot(b"MZ" + b"\0" * 62 + f"Linux version {release} (x@y)\n".encode()))


BOOT = kernel_boot("6.6.89-android15-8-official")
PARTS = {
    "boot": BOOT,
    "init_boot": b"I" * 4096,
    "vbmeta": rf.build_vbmeta(2, hashes=[("boot", BOOT)], chains=[("vbmeta_system", 2)]),
    "vbmeta_system": SYSTEM_VBMETA,
    "abl": rf.build_qcom_elf(1),
    "system": b"S" * 8192,
    "my_region": b"R" * 4096,
}


def make_rom(tmp_path, parts=PARTS, display=BUILD, name="official.zip", product="PJZ110", **meta):
    payload = rf.build_payload(parts, groups={"main": ["system", "my_region"]})
    meta = rf.ota_metadata(product=product, **{"post-display-id": display, "oplus_project_numbers": "23893", **meta})
    return open_rom(rf.build_ota_zip(tmp_path / name, payload, meta))


def props(phone, **changes):
    f = phone / "props.json"
    f.write_text(json.dumps({**json.loads(f.read_text()), **BOARD, **changes}))


@pytest.fixture
def phone(fake_device):
    """Runs exactly the ROM's images: system partitions bigger than their images, as on a real phone."""
    props(fake_device)
    for name, data in PARTS.items():
        data = rf.pad(data)
        if name in ("system", "my_region"):
            (fake_device / "mapper" / f"{name}_a").write_bytes(data)
        else:
            for slot in "ab":
                (fake_device / "by-name" / f"{name}_{slot}").write_bytes(data + b"\0" * 4096)
    (fake_device / "uname").write_text("6.6.89-android15-8-official\n")
    return fake_device


@pytest.fixture(autouse=True)
def catalog_knows(monkeypatch, tmp_path):
    """The OTA catalog lists every package the test made."""
    from opx import catalog

    def releases(model):
        return [catalog.Release(p.name, "OP 13", "CN", model, BUILD, size=p.stat().st_size,
                                md5=hashlib.md5(p.read_bytes()).hexdigest()) for p in tmp_path.glob("*.zip")]
    monkeypatch.setattr(catalog, "for_phone", releases)


def no_root(monkeypatch):
    monkeypatch.setenv("FAKE_ACCESS", "none")


def run(adb, rom, **kw):
    return lockcheck.check(open_session("FAKE0001", adb), rom, **kw)


def record(rom, **changes):
    return {"rom": rom.path.name, "version": BUILD, "stamp": rom.metadata["post-timestamp"], "images": flashlog.rom_hashes(rom), "changed": [], **changes}


def text(rep):
    return "\n".join(rep.lines())


# --- with root: the partitions themselves -----------------------------------------------------------------


def test_a_rooted_phone_is_never_ready_and_the_list_says_what_differs(adb, phone, tmp_path):
    rom = make_rom(tmp_path)
    rep = run(adb, rom)
    assert rep.verdict == lockcheck.NOT_READY and rep.custom == [] and len(rep.proved) == len(PARTS)
    assert "Root has to go" in text(rep)

    (phone / "by-name" / "init_boot_a").write_bytes(b"MAGISK" + b"I" * 8186)
    (phone / "mapper" / "my_region_a").write_bytes(b"other region" * 400)
    (phone / "by-name" / "abl_a").unlink()
    rep = run(adb, rom)
    assert sorted(rep.custom) == ["init_boot", "my_region"] and rep.unproved == ["abl"]


def test_what_android_says_about_the_bootloader_isnt_the_truth():
    says = {"ro.boot.flash.locked": "1", "ro.boot.vbmeta.device_state": "locked"}
    for rooted, words in ((True, "Unlocked. Android says it's locked"), (False, "Only the bootloader itself knows")):
        rep = lockcheck.LockReport("rom.zip")
        lockcheck._state(rep, says, rooted)
        assert words in rep.findings[0].text


def test_nothing_is_written_while_checking(adb, phone, tmp_path):
    before = {p: p.read_bytes() for d in ("by-name", "mapper") for p in (phone / d).iterdir()}
    run(adb, make_rom(tmp_path))
    assert before == {p: p.read_bytes() for p in before}


# --- without root ---------------------------------------------------------------------------------------------


def test_without_root_or_a_record_it_cant_tell(adb, phone, tmp_path, monkeypatch):
    no_root(monkeypatch)
    rep = run(adb, make_rom(tmp_path))
    assert rep.verdict == lockcheck.CANT_TELL and sorted(rep.unproved) == sorted(PARTS)


def test_a_matching_digest_is_no_proof(adb, phone, tmp_path, monkeypatch):
    """An unlocked phone with a patched init_boot reports the official digest."""
    no_root(monkeypatch)
    rom = make_rom(tmp_path)
    props(phone, **{"ro.boot.vbmeta.digest": lockcheck.vbmeta_digest(rom)})
    rep = run(adb, rom)
    assert rep.verdict == lockcheck.CANT_TELL and "no proof" in text(rep)


def test_a_complete_record_of_this_rom_finds_nothing_custom(adb, phone, tmp_path, monkeypatch):
    no_root(monkeypatch)
    rom = make_rom(tmp_path)
    rep = run(adb, rom, record=record(rom))
    assert rep.verdict == lockcheck.NOTHING_FOUND, text(rep)
    assert "not a promise" in text(rep) and "safe to lock" not in text(rep).lower()


def test_a_changed_rom_file_cant_vouch_for_itself(adb, phone, tmp_path, monkeypatch):
    from opx import catalog

    no_root(monkeypatch)
    rom = make_rom(tmp_path)
    listed = catalog.for_phone("PJZ110")
    listed[0].md5 = "0" * 32  # the same size, another content
    monkeypatch.setattr(catalog, "for_phone", lambda model: listed)
    rep = run(adb, rom, record=record(rom))
    assert rep.verdict == lockcheck.CANT_TELL and "may have been changed" in text(rep)

    def offline(model):
        raise catalog.CatalogError("no internet")
    monkeypatch.setattr(catalog, "for_phone", offline)
    assert run(adb, rom, record=record(rom)).verdict == lockcheck.CANT_TELL


@pytest.mark.parametrize("change,verdict,words", [
    ({"unfinished": True}, lockcheck.CANT_TELL, "wasn't finished"),
    ({"stamp": "1780000000"}, lockcheck.CANT_TELL, "updated some other way"),
    ({"stamp": ""}, lockcheck.CANT_TELL, "updated some other way"),
    ({"changed": ["init_boot"]}, lockcheck.NOT_READY, "init_boot"),
    ({"changed": ["splash"]}, lockcheck.NOT_READY, "splash"),
    ({"images": {}}, lockcheck.CANT_TELL, "no record"),
])
def test_a_record_with_anything_missing_isnt_enough(adb, phone, tmp_path, monkeypatch, change, verdict, words):
    no_root(monkeypatch)
    rom = make_rom(tmp_path)
    rep = run(adb, rom, record=record(rom, **change))
    assert rep.verdict == verdict and words in text(rep)


def test_an_image_that_was_kept_or_differs_counts(adb, phone, tmp_path, monkeypatch):
    no_root(monkeypatch)
    rom = make_rom(tmp_path)
    kept = record(rom)
    del kept["images"]["my_region"]
    rep = run(adb, rom, record=kept)
    assert rep.verdict == lockcheck.CANT_TELL and rep.unproved == ["my_region"]
    other = record(rom)
    other["images"]["abl"] = "0" * 64
    rep = run(adb, rom, record=other)
    assert rep.verdict == lockcheck.NOT_READY and rep.custom == ["abl"]


def test_a_custom_kernel_recovery_or_signature_shows(adb, phone, tmp_path, monkeypatch):
    no_root(monkeypatch)
    rom = make_rom(tmp_path)
    (phone / "uname").write_text("6.6.89-android15-8-Ox1d3x3-V10\n")
    rep = run(adb, rom, record=record(rom))
    assert rep.verdict == lockcheck.NOT_READY and "Ox1d3x3-V10" in text(rep)
    (phone / "uname").write_text("6.6.89-android15-8-official\n")
    rep = run(adb, rom, record=record(rom), recovery="AERA")
    assert rep.verdict == lockcheck.NOT_READY and "AERA" in text(rep)
    props(phone, **{"ro.boot.vbmeta.digest": "ab" * 32})
    assert run(adb, rom, record=record(rom)).verdict == lockcheck.CANT_TELL


# --- the wrong ROM, the wrong hardware ----------------------------------------------------------------------


def test_a_cross_flashed_phone_is_never_ready(adb, phone, tmp_path, monkeypatch):
    no_root(monkeypatch)
    rom = make_rom(tmp_path, oplus_project_numbers="24875")
    rep = run(adb, rom, record=record(rom))
    assert rep.verdict == lockcheck.NOT_READY and "cross-flashed" in text(rep)
    assert "Don't lock it with this firmware" in rep.next_step

    # no project numbers: the hardware the owner chose decides
    rom = make_rom(tmp_path, name="b.zip", display="CPH2653_16.0.3.501(EX01)", product="CPH2653", oplus_project_numbers="")
    props(phone, **{"ro.product.name": "CPH2653", "ro.build.display.id": "CPH2653_16.0.3.501(EX01)"})
    rec = record(rom, version="CPH2653_16.0.3.501(EX01)")
    assert run(adb, rom, record=rec, hardware_code="cn").verdict == lockcheck.NOT_READY
    assert run(adb, rom, record=rec).verdict == lockcheck.CANT_TELL
    assert run(adb, rom, record=rec, hardware_code="glo").verdict == lockcheck.NOTHING_FOUND


def test_another_build_or_variant_is_not_compared(adb, phone, tmp_path, monkeypatch):
    no_root(monkeypatch)
    for rom in (make_rom(tmp_path, display="PJZ110_16.0.4.100(CN01)", name="1.zip"),
                make_rom(tmp_path, product="CPH2653", name="2.zip")):
        rep = run(adb, rom, record=record(rom))
        assert rep.verdict == lockcheck.CANT_TELL and not rep.proved and not rep.custom
        assert "Choose the official ROM of exactly" in text(rep)


def test_only_an_official_full_ota_and_android(adb, phone, tmp_path):
    folder = tmp_path / "loose"
    folder.mkdir()
    (folder / "boot.img").write_bytes(BOOT)
    with pytest.raises(lockcheck.LockCheckError, match="official full OTA"):
        run(adb, open_rom(folder))
    props(phone, **{"ro.build.display.id": "twrp_dodge-eng", "ro.product.name": "twrp_dodge", "ro.build.flavor": "twrp"})
    with pytest.raises(lockcheck.LockCheckError, match="Android first"):
        run(adb, make_rom(tmp_path))


def test_it_can_be_stopped(adb, phone, tmp_path):
    with pytest.raises(lockcheck.Cancelled):
        run(adb, make_rom(tmp_path), cancel=lambda: True)


def test_the_vbmeta_digest_is_the_structures_in_order(tmp_path):
    rom = make_rom(tmp_path)
    top = PARTS["vbmeta"]
    size = 256 + int.from_bytes(top[12:20], "big") + int.from_bytes(top[20:28], "big")
    sub = 256 + int.from_bytes(SYSTEM_VBMETA[12:20], "big") + int.from_bytes(SYSTEM_VBMETA[20:28], "big")
    assert lockcheck.vbmeta_digest(rom) == hashlib.sha256(top[:size] + SYSTEM_VBMETA[:sub]).hexdigest()
    image = rf.with_footer(b"D" * 4096, SYSTEM_VBMETA[:sub])
    assert lockcheck.vbmeta_blob(image) == SYSTEM_VBMETA[:sub]
    with pytest.raises(avb.AvbError):
        lockcheck.vbmeta_blob(os.urandom(4096))


# --- what OPxFlasher remembers about its own flashes ----------------------------------------------------------


def flash(adb, fastboot, tmp_path, rom, **options):
    s = open_session("FAKE0001", adb)
    device = pn.device_from_session(s)
    opts = fl.FlashOptions(overrides=[fl.OVERRIDE_QCOM_UNVALIDATED], allow_fastbootd=True, no_backup=True, **options)
    plan = fl.prepare(rom, pn.build_report(rom, device), device, opts, None)
    assert plan.ok, plan.problems
    return plan, fl.Runner(plan, rom, s.profile, adb, fastboot, tmp_path / "j.json", tmp_path / "work", wait_timeout=5)


def test_a_flash_is_remembered_with_what_it_left_out(adb, fastboot, phone, fb_state, tmp_path):
    rom = make_rom(tmp_path)
    _plan, runner = flash(adb, fastboot, tmp_path, rom)
    runner.run()
    rec = flashlog.get("FAKE0001")
    assert rec["version"] == BUILD and "unfinished" not in rec
    assert "my_region" not in rec["images"]  # the phone kept its own
    assert rec["images"]["boot"] == flashlog.rom_hashes(rom)["boot"]


STOCK = {"include_optional": ["my_region"]}


def after(adb, fb_state, rom, monkeypatch):
    """The phone starts again, without root, and is checked."""
    fb_state(mode="android")
    monkeypatch.setenv("FAKE_ACCESS", "none")
    rep = run(adb, rom, record=flashlog.get("FAKE0001"))
    monkeypatch.setenv("FAKE_ACCESS", "su")
    return rep


def image_plan(partition):
    return fl.FlashPlan("", {}, fl.FlashOptions(), [fl.Step("flash-image", partition, source="file", image="x.img")], [],
                        [], None)


def test_a_full_stock_flash_then_the_check(adb, fastboot, phone, fb_state, tmp_path, monkeypatch):
    rom = make_rom(tmp_path)
    flash(adb, fastboot, tmp_path, rom, **STOCK)[1].run()
    rep = after(adb, fb_state, rom, monkeypatch)
    assert rep.verdict == lockcheck.NOTHING_FOUND, text(rep)
    flashlog.began("FAKE0001", image_plan("init_boot"))  # a root flash starts; how it ends doesn't matter
    assert after(adb, fb_state, rom, monkeypatch).custom == ["init_boot"]


def test_flashing_the_built_folder_counts_and_a_changed_image_in_it_shows(adb, fastboot, phone, fb_state, tmp_path,
                                                                         monkeypatch):
    """The usual way: Official ROMs makes an image folder, and that is what's flashed."""
    from opx import convert as cv

    rom = make_rom(tmp_path)
    folder = cv.convert(rom, tmp_path, make_zip=False, make_folder=True)["folder"]
    flash(adb, fastboot, tmp_path, open_rom(folder), **STOCK)[1].run()
    rep = after(adb, fb_state, rom, monkeypatch)
    assert rep.verdict == lockcheck.NOTHING_FOUND, text(rep)

    (folder / "init_boot.img").write_bytes(b"MAGISK" + b"I" * 4090)  # patched, put into the folder by hand
    said = []
    _plan, runner = flash(adb, fastboot, tmp_path, open_rom(folder), **STOCK)
    runner.emit = said.append
    runner.run()
    assert any("init_boot.img was changed" in str(e.get("message", "")) for e in said)
    rep = after(adb, fb_state, rom, monkeypatch)
    assert rep.verdict == lockcheck.NOT_READY and rep.custom == ["init_boot"]


def test_a_stopped_flash_stays_unfinished_whatever_comes_after_it(adb, fastboot, phone, fb_state, tmp_path, monkeypatch):
    rom = make_rom(tmp_path)
    flashlog._put("FAKE0001", record(rom))
    fb_state(fail_flash="boot_a")
    _plan, runner = flash(adb, fastboot, tmp_path, rom, **STOCK)
    with pytest.raises(fl.FlashError):
        runner.run()
    assert flashlog.get("FAKE0001")["unfinished"] and "images" not in flashlog.get("FAKE0001")
    flashlog.began("FAKE0001", image_plan("vbmeta"))
    flashlog.finished("FAKE0001", image_plan("vbmeta"), None, {})
    assert flashlog.get("FAKE0001")["unfinished"]
    assert after(adb, fb_state, rom, monkeypatch).verdict == lockcheck.CANT_TELL

    fb_state(fail_flash=None, mode="bootloader")  # resumed: complete, but vbmeta was written in between
    fl.resume_runner(tmp_path / "j.json", runner.profile, adb, fastboot, wait_timeout=5).run()
    rec = flashlog.get("FAKE0001")
    assert "unfinished" not in rec and rec["changed"] == ["vbmeta"]
    assert after(adb, fb_state, rom, monkeypatch).custom == ["vbmeta"]


def test_writes_that_cant_be_followed_clear_the_record():
    flashlog._put("A", {"images": {"boot": "x"}})
    flashlog._put("B", {"images": {"boot": "x"}})
    flashlog.forget("A")
    assert flashlog.get("A") is None and flashlog.get("B")
    flashlog.began(None, image_plan("boot"))  # which phone isn't known
    assert flashlog.get("B") is None
    assert flashlog.serial_of({"ro.serialno": "REAL"}, "192.168.1.5:5555") == "REAL"


def test_settings_from_two_threads_dont_lose_each_other():
    import threading

    from opx import settings

    def save(name):
        for n in range(60):
            settings.put(f"{name}{n % 6}", n)
    threads = [threading.Thread(target=save, args=(c,)) for c in "abcd"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(settings.get(f"{c}{k}") == 54 + k for c in "abcd" for k in range(6))


def test_cli_lock_check(adb_env, phone, tmp_path, monkeypatch, capsys):
    from opx import cli

    rom = make_rom(tmp_path)
    assert cli.main(["lock-check", str(rom.path)]) == 1
    assert "NOT READY" in capsys.readouterr().out
    no_root(monkeypatch)
    assert cli.main(["lock-check", str(rom.path)]) == 3
    flashlog._put("FAKE0001", record(rom))
    assert cli.main(["lock-check", str(rom.path)]) == 0
    assert "NOTHING CUSTOM FOUND" in capsys.readouterr().out


# --- the page -------------------------------------------------------------------------------------------------


def test_gui_lock_check_page(adb_env, phone, tmp_path, monkeypatch, request):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from test_gui import settle, until
    from test_look import bigger, cut_off

    from opx import settings
    from opx.gui import theme
    from opx.gui.app import MainWindow

    no_root(monkeypatch)
    rom = make_rom(tmp_path, name=f"{BUILD}.zip")
    settings.put("download_folder", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    before = app.styleSheet()
    theme.apply(app, "dark")
    bigger(app, 14)
    win = MainWindow()
    try:
        win.resize(900, 620)
        win.show()
        win.refresh_devices()
        until(app, lambda: win.session is not None and not win.busy)
        win.open_lock_check()
        page = win.lock_page
        assert win.tabs.current_page() is page and win.sidebar.nav.currentRow() == -1  # belongs to the phone's page
        assert page.rom_edit.text() == str(rom.path)  # the downloaded package of the installed build
        assert "doesn't lock" in page.warning.text()

        page.check_btn.click()
        assert win.busy and page.stop_btn.isVisibleTo(page.footer)
        until(app, lambda: page.report is not None)
        assert page.report.verdict == lockcheck.CANT_TELL and not win.busy
        settle(app, 3)
        assert not cut_off(win), cut_off(win)

        flashlog._put("FAKE0001", record(rom))
        page.check_btn.click()
        until(app, lambda: page.report is not None)
        assert page.verdict.text() == "NOTHING CUSTOM FOUND"
        assert page.verdict.property("fill") == "info"  # never green
        assert not any("lock" == b.text().lower() for b in page.findChildren(type(page.check_btn)))
        settle(app, 3)
        assert not cut_off(win), cut_off(win)

        page.rom_edit.setText(str(tmp_path / "gone.zip"))
        page.check_btn.click()
        until(app, lambda: not page.running)
        assert page.report is None and page.verdict.property("fill") == "warn"
    finally:
        app.setStyleSheet(before)
        win.downloads.shutdown()
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
