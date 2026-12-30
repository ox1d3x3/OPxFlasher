"""The full-ROM installer (opx/recovery/rom-install.sh) run under a POSIX shell
against a simulated phone: partition files for /dev/block/by-name, a mapper
folder for logical partitions, a fake lptools and the installed build.prop."""

import os
import shutil
import subprocess
import zipfile

import pytest
from test_convert import LOGICAL, make_ota, padded

from opx import convert as cv
from opx.rom.ota import open_rom

MB = 1 << 20
SH = shutil.which("dash") or shutil.which("sh")
pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("unzip"),
                                reason="needs a POSIX shell and unzip")

INSTALLED = {"ro.system.build.fingerprint": "OnePlus/PJZ110/dodge:16/BP2A.250605.015/U.0:user/release-keys",
             "ro.system.build.date.utc": "1780000000", "ro.build.version.security_patch": "2026-07-01"}


@pytest.fixture
def rom_zip(tmp_path):
    ota, parts = make_ota(tmp_path)
    z = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB)["zip"]
    return z, parts


class Phone:
    def __init__(self, tmp_path, parts, installed=None, props=None, lptools=True, physical_slack=4096):
        self.root = tmp_path / "phone"
        self.block, self.mapper = self.root / "by-name", self.root / "mapper"
        self.block.mkdir(parents=True)
        self.mapper.mkdir()
        for name, data in parts.items():
            if name in LOGICAL:
                (self.mapper / f"{name}_a").write_bytes(b"\xee" * 4096)  # old, smaller
            elif name != "persist":
                for s in ("_a", "_b"):
                    (self.block / f"{name}{s}").write_bytes(b"\xee" * (len(padded(data)) + physical_slack))
        (self.block / "persist").write_bytes(b"P" * 4096)
        values = {"ro.product.device": "dodge", "ro.boot.slot_suffix": "_a"}
        values.update(props or {})
        self.getprop = self.root / "getprop"
        self.getprop.write_text("#!/bin/sh\ncase \"$1\" in\n" + "".join(
            f"  {k}) echo '{v}' ;;\n" for k, v in values.items()) + "esac\n")
        self.getprop.chmod(0o755)
        self.buildprop = self.root / "build.prop"
        inst = dict(INSTALLED)
        inst.update(installed or {})
        self.buildprop.write_text("".join(f"{k}={v}\n" for k, v in inst.items() if v is not None))
        self.log = self.root / "lptools.log"
        self.lptools = self.root / "lptools"
        self.lptools.write_text(f"""#!/bin/sh
echo "$@" >> {self.log}
case "$1" in
  resize) [ -e "{self.mapper}/$2" ] || exit 1; truncate -s "$3" "{self.mapper}/$2" ;;
  create) [ -e "{self.mapper}/$2" ] && exit 1; truncate -s "$3" "{self.mapper}/$2" ;;
  map|unmap) ;;
  remove) [ -e "{self.mapper}/$2" ] || exit 1; rm "{self.mapper}/$2" ;;
  free) [ -n "$OPX_FAKE_FREE" ] || exit 1; echo "Free space: $OPX_FAKE_FREE" ;;
  *) exit 1 ;;
esac
""")
        self.lptools.chmod(0o755)
        self.has_lptools = lptools

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for d in (self.block, self.mapper) for p in sorted(d.iterdir())}

    def install(self, zip_path, extra_env=None):
        tmp = self.root.parent
        script = tmp / "rom-install.sh"
        with zipfile.ZipFile(zip_path) as z:
            script.write_bytes(z.read("META-INF/com/google/android/update-binary"))
        env = dict(os.environ, OPX_BLOCK_DIR=str(self.block), OPX_MAPPER_DIR=str(self.mapper),
                   OPX_GETPROP=str(self.getprop), OPX_METADATA=str(tmp / "metadata"), OPX_TMP=str(tmp / "rtmp"),
                   OPX_SYSTEM_PROP=str(self.buildprop),
                   OPX_LPTOOLS=str(self.lptools) if self.has_lptools else "no-lptools-here")
        env.update(extra_env or {})
        res = subprocess.run([SH, str(script), "3", "", str(zip_path)], env=env, capture_output=True, text=True)
        return res.returncode, res.stdout + res.stderr


def test_installs_the_rom(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    code, out = phone.install(z)
    assert code == 0, out
    assert "Done: PJZ110" in out and "Same variant: PJZ110" in out and "Not older" in out
    for name, data in parts.items():
        if name == "persist":
            continue
        if name == "my_region":  # network file not checked by this ROM's vbmeta: the phone keeps its own
            assert (phone.mapper / "my_region_a").read_bytes() == b"\xee" * 4096
            assert "  my_region" not in out  # not written
            assert "Mobile network: kept your phone's own my_region." in out
            continue
        if name in LOGICAL:
            assert (phone.mapper / f"{name}_a").read_bytes() == padded(data), name
        else:
            got = (phone.block / f"{name}_a").read_bytes()
            assert got[: len(padded(data))] == padded(data), name
            # firmware on both slots, as a fastboot flash does
            assert (phone.block / f"{name}_b").read_bytes()[: len(padded(data))] == padded(data), name
    assert (phone.block / "persist").read_bytes() == b"P" * 4096  # never written
    log = phone.log.read_text()
    assert f"resize system_a {len(padded(parts['system']))}" in log
    lines = out.splitlines()
    assert lines.index("  vbmeta") > lines.index("  system")  # AVB last
    assert not (tmp_path / "rtmp" / "opx-rom").exists()  # its work folder is cleaned up
    assert (tmp_path / "rtmp" / "opx-install.result").read_text() == "ok\n"  # what OPxFlasher reads over adb


LOGO = [" _____ _____     _____ _         _",
        "|     |  _  |_ _|   __| |___ ___| |_ ___ ___",
        "|  |  |   __|_'_|   __| | .'|_ -|   | -_|  _|",
        "|_____|__|  |_,_|__|  |_|__,|___|_|_|___|_|"]


def test_the_logo_is_the_same_in_both_installers_and_survives_any_echo():
    for script in ("rom-install.sh", "update-binary.sh"):
        text = (cv.SCRIPT.parent / script).read_text("utf-8")
        assert "\n".join(f'ui "{x}"' for x in LOGO) in text, script
    assert all(len(x) <= 45 and not set(x) & set("\\`$\"") for x in LOGO)


def test_the_recovery_shows_what_the_zip_is(rom_zip, tmp_path):
    """The first lines on the phone's screen: the name, which ROM, what made the zip."""
    from opx import __version__, about

    z, parts = rom_zip
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SECRET99"})
    code, out = phone.install(z)
    lines = out.splitlines()
    assert code == 0 and lines[6].strip() == f"{about.APP} by {about.DEVELOPER}" and lines[9] == "Full ROM installer"
    assert lines[:4] == LOGO  # arrives as it is, spaces included
    head = lines[:lines.index(next(x for x in lines if x.startswith("- Phone")))]
    assert "Phone: OnePlus 13 PJZ110" in head
    assert any(x.startswith("ROM: ") and x.endswith(" CN") for x in head), head
    assert any(x.startswith(f"Made with: OPxFlasher {__version__}, ") for x in head)
    assert all(len(x) <= 60 and x.isascii() for x in head), head
    assert "SECRET99" not in out  # people post photos of this screen
    assert (tmp_path / "rtmp" / "opx-install.log").read_text().splitlines()[:4] == LOGO


def test_the_header_shows_even_when_the_zip_is_damaged(rom_zip, tmp_path):
    z, parts = rom_zip
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(z) as a, zipfile.ZipFile(bad, "w") as b:
        b.writestr("META-INF/com/google/android/update-binary", a.read("META-INF/com/google/android/update-binary"))
    code, out = Phone(tmp_path, parts).install(bad)
    assert code != 0 and "OPxFlasher by Ox1d3x3" in out and "no ROM list" in out


def test_info_lines_are_plain_text():
    from opx.zipheader import info_lines

    assert info_lines(("ROM", "17.0 `id` $(x) \\n é"), ("None", ""), ("Slot", None)) == ["info ROM: 17.0 id (x) n"]


def test_reinstalling_the_same_build_is_fine(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts, installed={"ro.system.build.date.utc": "1790000000"})
    code, out = phone.install(z)
    assert code == 0, out


@pytest.mark.parametrize("change, message", [
    ({"installed": {"ro.system.build.date.utc": "1795000000"}}, "OLDER than the installed Android"),
    ({"installed": {"ro.system.build.fingerprint": "OnePlus/CPH2653/dodge:16/X/U.0:user/release-keys"}},
     "the phone runs CPH2653"),
    ({"props": {"ro.product.device": "kiwi"}}, "this phone is 'kiwi'"),
    ({"props": {"ro.boot.slot_suffix": ""}}, "which slot is active"),
    ({"lptools": False}, "no lptools"),
    ({"physical_slack": -4096}, "doesn't fit this phone's partition"),
])
def test_refuses_and_writes_nothing(rom_zip, tmp_path, change, message):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts, **change)
    before = phone.snapshot()
    code, out = phone.install(z)
    assert code == 1 and message in out and "Nothing was written." in out, out
    assert phone.snapshot() == before
    assert not phone.log.exists()
    assert (tmp_path / "rtmp" / "opx-install.result").read_text().startswith("fail nothing-written: ")


def test_unreadable_installed_build_is_refused(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    phone.buildprop.unlink()
    before = phone.snapshot()
    code, out = phone.install(z)
    assert code == 1 and "downgrade can't be ruled out" in out
    assert phone.snapshot() == before


def test_merge_in_progress_is_refused(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    snaps = tmp_path / "metadata" / "ota" / "snapshots"
    snaps.mkdir(parents=True)
    (snaps / "system_b").write_text("x")
    code, out = phone.install(z)
    assert code == 1 and "merge in progress" in out


def test_damaged_zip_is_refused(rom_zip, tmp_path):
    z, parts = rom_zip
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(z) as src, zipfile.ZipFile(bad, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "images/system.img.001":
                data = data[:-1] + bytes([data[-1] ^ 0xFF])  # always a different byte
            dst.writestr(info, data)
    phone = Phone(tmp_path, parts)
    before = phone.snapshot()
    code, out = phone.install(bad)
    assert code == 1 and "system.img.001 in the zip is damaged" in out
    assert phone.snapshot() == before


def test_security_patch_comparison_when_no_dates(tmp_path):
    """A ROM without a build date (image kit): newer patch passes, same patch needs the same build."""
    import romfactory as rf

    fp = "OnePlus/PJZ110/dodge:16/BP2A.250605.015/U.1:user/release-keys"
    src = tmp_path / "kit"
    src.mkdir()
    (src / "boot.img").write_bytes(os.urandom(4096))
    (src / "system.img").write_bytes(os.urandom(4096))
    (src / "vbmeta_system.img").write_bytes(rf.build_vbmeta(1, props={
        "com.android.build.system.fingerprint": fp, "com.android.build.system.security_patch": "2026-08-01"}))
    z = cv.convert(open_rom(src), tmp_path / "out")["zip"]
    parts = {"boot": b"x" * 4096, "system": b"x" * 4096, "vbmeta_system": b"x" * 4096}

    for installed, ok in ((("2026-07-01", "other"), True), (("2026-08-01", fp), True),
                          (("2026-08-01", "OnePlus/PJZ110/dodge:16/X/U.0:user/release-keys"), False),
                          (("2026-09-01", "other"), False)):  # a newer, different build is installed
        case = tmp_path / f"case-{installed[0]}-{ok}-{len(installed[1])}"
        case.mkdir()
        fp_installed = installed[1] if "/" in installed[1] else "OnePlus/PJZ110/dodge:16/X/U.0:user/release-keys"
        phone = Phone(case, parts, installed={"ro.system.build.date.utc": None,
                                              "ro.build.version.security_patch": installed[0],
                                              "ro.system.build.fingerprint": fp_installed})
        code, out = phone.install(z)
        assert (code == 0) == ok, (installed, out)
        if ok:  # 'auto' images: boot found as a physical partition, system inside super
            assert "resize system_a 4096" in phone.log.read_text()
            assert (phone.block / "boot_a").read_bytes().startswith((src / "boot.img").read_bytes())


# --- OPPO's real layout: system carries the chip platform's generic build ------------------

ROM_FP = "OnePlus/PJZ110/dodge:16/BP2A.250605.015/U.1:user/release-keys"
GENERIC = {"ro.system.build.fingerprint": "qti/sun/sun:16/BP2A.250605.015/1:user/release-keys",
           "ro.system.build.date.utc": "1780000000"}


@pytest.mark.parametrize("installed, ok, message", [
    # my_manifest / odm say which phone it is
    ({**GENERIC, "ro.build.fingerprint": "OnePlus/PJZ110/dodge:16/X/U.0:user/release-keys"}, True, None),
    ({**GENERIC, "ro.product.model": "PJZ110"}, True, None),
    # ColorOS / OxygenOS 17: OPPO's shared images say "ossi", not the model (real GLO 17 phone, 27 Nov 2026)
    ({**GENERIC, "ro.product.model": "PJZ110",
      "ro.product.build.fingerprint": "OnePlus/ossi/ossi:17/CP2A.260605.016/V.1:user/release-keys"}, True, None),
    ({**GENERIC, "ro.system_ext.build.fingerprint": "oplus/ossi/ossi:17/X/V.1:user/release-keys"},
     False, "Can't confirm the phone runs PJZ110"),
    # only the chip platform: can't tell the variant
    (GENERIC, False, "Can't confirm the phone runs PJZ110"),
    # another variant anywhere -> no
    ({**GENERIC, "ro.product.model": "PJZ110", "ro.odm.build.fingerprint": "OnePlus/CPH2653/x:16/X/U:user/k"},
     False, "the phone runs CPH2653"),
    # newest installed partition decides the age
    ({**GENERIC, "ro.product.model": "PJZ110", "ro.vendor.build.date.utc": "1795000000"},
     False, "OLDER than the installed Android"),
    # the same build again, even with a partition dated after the ROM's own date
    ({**GENERIC, "ro.build.fingerprint": ROM_FP, "ro.vendor.build.date.utc": "1795000000"}, True, None),
])
def test_oppo_layout(rom_zip, tmp_path, installed, ok, message):
    z, parts = rom_zip
    base = {k: None for k in INSTALLED}
    phone = Phone(tmp_path, parts, installed={**base, **installed})
    before = phone.snapshot()
    code, out = phone.install(z)
    assert (code == 0) == ok, out
    if not ok:
        assert message in out and "Nothing was written." in out
        assert phone.snapshot() == before


def test_chip_platform_board_is_not_the_phone(rom_zip, tmp_path):
    z, parts = rom_zip
    # a different phone with the same chip: only ro.product.board would have matched
    phone = Phone(tmp_path, parts, props={"ro.product.device": "OP5D2BL1", "ro.product.board": "dodge"})
    code, out = phone.install(z)
    assert code == 1 and "this phone is 'OP5D2BL1'" in out


# --- convert ready (region change in recovery) and keeping the custom recovery --------------

def backup_with_region(tmp_path, serial="SER123", model="PJZ110"):
    import hashlib
    import json

    folder = tmp_path / "backup"
    folder.mkdir()
    own = b"\xab" * 4096  # the phone's own my_region
    (folder / "my_region_a.img").write_bytes(own)
    (folder / "manifest.json").write_text(json.dumps({
        "mode": "critical", "device": {"serial": serial, "model": model, "slot_suffix": "_a"},
        "partitions": [{"name": "my_region_a", "file": "my_region_a.img", "size": len(own), "source": "mapper",
                        "sha256": hashlib.sha256(own).hexdigest(), "status": "ok"}]}))
    return folder, own


GLOBAL_PHONE = {"installed": {"ro.system.build.fingerprint": "OnePlus/PJZ110/OP5D0DL1:16/X/U.0:user/release-keys"}}


def global_ready_zip(tmp_path, serial="SER123"):
    ota, parts = make_ota(tmp_path, product="CPH2653")
    backup, own = backup_with_region(tmp_path, serial)
    z = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB, ready_backup=backup)["zip"]
    return z, parts, own


def keys(tmp_path, *answers, wait="5"):
    """A fake getevent that answers with the given volume keys, one per question ('up' / 'down' / 'none')."""
    seq = tmp_path / "keys.txt"
    seq.write_text("\n".join(answers) + "\n")
    g = tmp_path / "getevent"
    g.write_text(f"""#!/bin/sh
k=$(head -n 1 {seq}); tail -n +2 {seq} > {seq}.n; mv {seq}.n {seq}
case "$k" in
  up) echo "/dev/input/event0: EV_KEY KEY_VOLUMEUP DOWN" ;;
  down) echo "/dev/input/event0: EV_KEY KEY_VOLUMEDOWN DOWN" ;;
  *) exec sleep 60 ;;
esac
""")
    g.chmod(0o755)
    # a portable `timeout` (macOS has none; recoveries have toybox's)
    t = tmp_path / "timeout"
    t.write_text("""#!/bin/sh
t=$1; shift
"$@" & pid=$!
( sleep "$t"; kill $pid 2>/dev/null ) >/dev/null 2>&1 & w=$!
wait $pid; rc=$?
kill $w 2>/dev/null
exit $rc
""")
    t.chmod(0o755)
    return {"OPX_GETEVENT": str(g), "OPX_KEY_WAIT": wait, "OPX_TIMEOUT": str(t)}


def fake_twrp(tmp_path, ok=True):
    t = tmp_path / "twrp"
    t.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path / 'twrp.log'}\nexit {0 if ok else 1}\n")
    t.chmod(0o755)
    return t


def test_plain_zip_still_refuses_a_region_change(tmp_path):
    ota, parts = make_ota(tmp_path, product="CPH2653")
    z = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB)["zip"]
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path))})
    assert code == 1 and "convert ready zip" in out and "Nothing was written." in out


def test_convert_ready_zip_changes_region_in_one_flash(tmp_path):
    z, parts, own = global_ready_zip(tmp_path)
    assert z.name.endswith("-ready-PJZ110.zip")
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path)), **keys(tmp_path, "up", "up")})
    assert code == 0, out
    assert "MODEL CHANGE" in out and "not responsible" in out
    assert "Convert ready: made for this phone (PJZ110)" in out and "Region change: PJZ110 -> CPH2653" in out
    assert (phone.mapper / "my_region_a").read_bytes() == own  # the phone's own, from the backup
    assert (phone.mapper / "system_a").read_bytes() == padded(parts["system"])
    assert "format data" in (tmp_path / "twrp.log").read_text()
    assert "wrote your own my_region from your backup" in out


@pytest.mark.parametrize("props, env, message", [
    ({"ro.serialno": "OTHER"}, {}, "made from another phone's backup"),
    ({}, {}, "Can't read this phone's serial number"),
    ({"ro.serialno": "SER123"}, {"OPX_TWRP": "no-twrp-here"}, "no 'twrp' command"),
])
def test_convert_ready_refusals_write_nothing(tmp_path, props, env, message):
    z, parts, _ = global_ready_zip(tmp_path)
    phone = Phone(tmp_path, parts, props=props, **GLOBAL_PHONE)
    before = phone.snapshot()
    env = {"OPX_TWRP": str(fake_twrp(tmp_path)), **env}
    code, out = phone.install(z, env)
    assert code == 1 and message in out and "Nothing was written." in out, out
    assert phone.snapshot() == before


def test_convert_ready_format_failure_is_loud(tmp_path):
    z, parts, _ = global_ready_zip(tmp_path)
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path, ok=False)), **keys(tmp_path, "up", "up")})
    assert code == 1 and "BEFORE rebooting: Wipe > Format data" in out


def test_keep_custom_recovery(tmp_path):
    parts = {**__import__("test_convert").images(), "recovery": os.urandom(8192)}
    ota, parts = make_ota(tmp_path, parts=parts)
    z = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB, keep_recovery_zip=True)["zip"]
    with zipfile.ZipFile(z) as zf:
        assert not any("recovery" in n for n in zf.namelist() if n.startswith("images/"))
    phone = Phone(tmp_path, parts)
    code, out = phone.install(z)
    assert code == 0, out
    assert (phone.block / "recovery_a").read_bytes().startswith(b"\xee")  # AERA / OrangeFox untouched
    assert "custom recovery stays" in out



@pytest.mark.parametrize("answer", ["down", "none"])
def test_model_change_not_confirmed_writes_nothing(tmp_path, answer):
    z, parts, _ = global_ready_zip(tmp_path)
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    before = phone.snapshot()
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path)), **keys(tmp_path, answer, wait="2")})
    assert code == 1 and "Cancelled: you chose not to flash." in out and "Nothing was written." in out, out
    assert phone.snapshot() == before and not (tmp_path / "twrp.log").exists()


def test_network_files_skipped_when_not_wanted(tmp_path):
    z, parts, own = global_ready_zip(tmp_path)
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path)), **keys(tmp_path, "up", "none", wait="2")})
    assert code == 0, out
    assert (phone.mapper / "system_a").read_bytes() == padded(parts["system"])
    assert (phone.mapper / "my_region_a").read_bytes() != own  # left as it was
    assert "you chose not to write your my_region" in out and "format data" in (tmp_path / "twrp.log").read_text()


def test_no_key_input_means_no(tmp_path):
    z, parts, _ = global_ready_zip(tmp_path)
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path)), "OPX_GETEVENT": "no-getevent-here"})
    assert code == 1 and "can't read the volume keys" in out and "Nothing was written." in out


def test_earlier_zip_becomes_convert_ready(tmp_path):
    ota, parts = make_ota(tmp_path, product="CPH2653")
    plain = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB)["zip"]
    backup, own = backup_with_region(tmp_path)
    z = cv.convert(open_rom(plain), tmp_path / "out2", chunk=MB, ready_backup=backup)["zip"]
    assert z.name.endswith("-ready-PJZ110.zip") and z.name.count("fullrom") == 1
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    code, out = phone.install(z, {"OPX_TWRP": str(fake_twrp(tmp_path)), **keys(tmp_path, "up", "up")})
    assert code == 0, out
    assert (phone.mapper / "my_region_a").read_bytes() == own


def test_partition_held_by_the_recovery_writes_nothing(rom_zip, tmp_path):
    # AERA keeps odm busy: lptools can't unmap it, so nothing may be written at all
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    (phone.mapper / "odm_a.held").write_bytes(b"")
    before = phone.snapshot()
    code, out = phone.install(z)
    assert code != 0
    assert "In use by this recovery, so it can't be resized safely: odm." in out
    assert "Nothing was written." in out and "half flashed" not in out
    assert phone.snapshot() == before


def test_install_keeps_a_log_and_names_the_phone(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    code, out = phone.install(z)
    assert code == 0, out
    log = (tmp_path / "rtmp" / "opx-install.log").read_text()
    assert "lptools unmap odm_a" in log and "lptools resize odm_a" in log and "read back odm" in log
    assert "Done: PJZ110" in log


def test_mismatch_after_writing_is_explained_in_the_log(rom_zip, tmp_path):
    # something changes odm between writing and reading it back: stop, and say which piece differs
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sync = bin_dir / "sync"
    # always a change: odm is random, so writing "X" over a first byte that already is "X" changed nothing
    odm = phone.mapper / "odm_a"
    fake_sync.write_text(f"#!/bin/sh\n[ -s {odm} ] || exit 0\nc=X; [ \"$(head -c 1 {odm})\" = X ] && c=Y\n"
                         f"printf $c | dd of={odm} conv=notrunc 2>/dev/null\nexit 0\n")
    fake_sync.chmod(0o755)
    code, out = phone.install(z, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
    assert code != 0 and "odm doesn't match right after writing it" in out
    log = (tmp_path / "rtmp" / "opx-install.log").read_text()
    assert "piece 0 DIFFERS" in log
    assert (tmp_path / "rtmp" / "opx-install.result").read_text().startswith("fail half-written: odm")


def test_sizes_come_from_the_list_not_shell_maths(rom_zip, tmp_path):
    # a recovery's shell may only count to 2^31 (odm is 2.5 GB): MiB and sector counts are
    # worked out on the PC and the installer uses those
    z, parts = rom_zip
    with zipfile.ZipFile(z) as zf:
        listing = zf.read("opx/rom.list").decode()
    for name, data in parts.items():
        size = len(padded(data)) if name in LOGICAL else None
        if size and f"image logical {name} {size} " in listing:
            assert f"blocks {name} {-(-size // MB)} {-(-size // 512)}\n" in listing
    # proof the installer reads them: a wrong MiB count for odm makes its read-back fail
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(z) as src, zipfile.ZipFile(bad, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "opx/rom.list":
                data = "".join(("blocks odm 0 " + ln.split()[3] + "\n") if ln.startswith("blocks odm ") else ln + "\n"
                               for ln in data.decode().splitlines()).encode()
            dst.writestr(info, data)
    code, out = Phone(tmp_path, parts).install(bad)
    assert code != 0 and "odm doesn't match right after writing it" in out


def test_convert_ready_leaves_the_backup_alone(tmp_path):
    # the network files are packed from the backup itself: they must still be there afterwards,
    # so the same backup can make the next zip
    ota, _parts = make_ota(tmp_path, product="CPH2653")
    backup, own = backup_with_region(tmp_path)
    before = {p.name: p.read_bytes() for p in backup.iterdir()}
    cv.convert(open_rom(ota), tmp_path / "out", chunk=MB, ready_backup=backup)
    assert {p.name: p.read_bytes() for p in backup.iterdir()} == before
    again = cv.convert(open_rom(ota), tmp_path / "out2", chunk=MB, ready_backup=backup)["zip"]
    assert again.exists()


def test_convert_ready_from_internal_storage_asks_for_a_manual_format(tmp_path):
    # internal storage is inside data: the zip can't format data while it's read from there
    z, parts, _ = global_ready_zip(tmp_path)
    phone = Phone(tmp_path, parts, props={"ro.serialno": "SER123"}, **GLOBAL_PHONE)
    twrp_log = tmp_path / "twrp.log"
    twrp = tmp_path / "twrp-spy"
    twrp.write_text(f"#!/bin/sh\necho \"$@\" >> {twrp_log}\n")
    twrp.chmod(0o755)
    script = tmp_path / "rom-install.sh"
    with zipfile.ZipFile(z) as zf:
        script.write_bytes(zf.read("META-INF/com/google/android/update-binary"))
    env = dict(os.environ, OPX_BLOCK_DIR=str(phone.block), OPX_MAPPER_DIR=str(phone.mapper),
               OPX_GETPROP=str(phone.getprop), OPX_METADATA=str(tmp_path / "metadata"), OPX_TMP=str(tmp_path / "rtmp"),
               OPX_SYSTEM_PROP=str(phone.buildprop), OPX_LPTOOLS=str(phone.lptools), OPX_TWRP=str(twrp),
               OPX_INTERNAL=f"{z.parent}/", **keys(tmp_path, "up", "up"))  # "internal storage" for this test
    res = subprocess.run([SH, str(script), "3", "", str(z)], env=env, capture_output=True, text=True)
    out = res.stdout + res.stderr
    assert res.returncode == 0, out
    assert "ONE MORE STEP before rebooting: Wipe > Format data > type yes." in out
    assert not twrp_log.exists()  # didn't even try
    assert (tmp_path / "rtmp" / "opx-install.result").read_text() == "ok format-data\n"


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="the recovery's output pipe is found via /proc (Linux/Android)")
def test_progress_bar_moves(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    script = tmp_path / "rom-install.sh"
    with zipfile.ZipFile(z) as zf:
        script.write_bytes(zf.read("META-INF/com/google/android/update-binary"))
    env = dict(os.environ, OPX_BLOCK_DIR=str(phone.block), OPX_MAPPER_DIR=str(phone.mapper),
               OPX_GETPROP=str(phone.getprop), OPX_METADATA=str(tmp_path / "metadata"), OPX_TMP=str(tmp_path / "rtmp"),
               OPX_SYSTEM_PROP=str(phone.buildprop), OPX_LPTOOLS=str(phone.lptools))
    res = subprocess.run([SH, str(script), "3", "1", str(z)], env=env, capture_output=True, text=True)  # outfd 1
    assert res.returncode == 0, res.stdout + res.stderr
    steps = [float(ln.split()[1]) for ln in res.stdout.splitlines() if ln.startswith("set_progress ")]
    assert steps and steps == sorted(steps) and steps[-1] == 1.0 and 0.2 <= steps[len(steps) // 2] <= 1.0
    assert "ui_print Done: PJZ110" in res.stdout


def _ota17(tmp_path, product="CPH2653"):
    import romfactory as rf
    from test_convert import images

    parts = {**images(), "engineering_cdt": os.urandom(4096)}
    payload = rf.build_payload(parts, groups={"qti_dynamic_partitions": LOGICAL})
    meta = rf.ota_metadata(codename="dodge", product=product, android="17")
    meta["post-timestamp"] = "1795000000"
    return rf.build_ota_zip(tmp_path / f"{product}_17.zip", payload, meta), parts


def test_android_17_zip_for_a_oneplus_13_needs_the_hardware(tmp_path):
    ota, _ = _ota17(tmp_path)
    rom = open_rom(ota)
    assert cv.hardware_needed(rom)
    with pytest.raises(cv.ConvertError, match="China or Global hardware"):
        cv.convert(rom, tmp_path / "out", chunk=MB)
    # the image folder doesn't: the hardware is asked when flashing it
    made = cv.convert(rom, tmp_path / "f", make_zip=False, make_folder=True, chunk=MB)
    assert (made["folder"] / "abl.img").exists()
    g = cv.convert(rom, tmp_path / "g", chunk=MB, hardware="global")["zip"]
    with zipfile.ZipFile(g) as zf:
        assert "images/abl.img" in zf.namelist()


def test_china_hardware_zip_leaves_abl_and_cdt_to_the_phone(tmp_path):
    # PJZ110 converted to Global, GLO 17 in recovery: 17's abl / engineering_cdt break fastboot on it
    ota, parts = _ota17(tmp_path)
    z = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB, hardware="cn")["zip"]
    assert z.name.endswith("-cnhw.zip")
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
        assert not any(n.startswith(("images/abl", "images/engineering_cdt")) for n in names)
        assert "images/boot.img" in names and "images/xbl_config.img" in names
        rom_list = zf.read("opx/rom.list").decode()
    assert "cnkeep abl" in rom_list and "cnkeep engineering_cdt" in rom_list
    phone = Phone(tmp_path, parts, installed={**INSTALLED,
                                               "ro.system.build.fingerprint":
                                               "OnePlus/CPH2653/dodge:16/BP2A.250605.015/U.0:user/release-keys",
                                               "ro.product.model": "CPH2653"})
    abl_before = (phone.block / "abl_a").read_bytes()
    code, out = phone.install(z)
    assert code == 0, out
    assert (phone.block / "abl_a").read_bytes() == abl_before  # the phone's own 16 abl stays
    assert (phone.block / "abl_b").read_bytes() == abl_before
    assert (phone.block / "xbl_config_a").read_bytes().startswith(parts["xbl_config"])
    assert "China hardware: kept the phone's own abl engineering_cdt" in out


def test_ready_zip_from_a_pjz_backup_is_always_china_hardware(tmp_path):
    ota, _ = _ota17(tmp_path)
    backup, _ = backup_with_region(tmp_path)  # model PJZ110
    with pytest.raises(cv.ConvertError, match="China hardware, also after a conversion"):
        cv.convert(open_rom(ota), tmp_path / "x", chunk=MB, ready_backup=backup, hardware="global")
    z = cv.convert(open_rom(ota), tmp_path / "out", chunk=MB, ready_backup=backup)["zip"]
    assert z.name.endswith("-ready-PJZ110-cnhw.zip")
    with zipfile.ZipFile(z) as zf:
        assert "images/abl.img" not in zf.namelist()


def test_leftover_update_partitions_are_removed_before_writing(rom_zip, tmp_path):
    """A finished update left its -cow partitions in super (OnePlus 13: 4.5 GiB, super full)."""
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    for n in ("system_a-cow", "odm_b-cow"):
        (phone.mapper / n).write_bytes(b"c" * 4096)
    code, out = phone.install(z, {"OPX_FAKE_FREE": str(1 << 40)})
    assert code == 0, out
    removed = next(line for line in out.splitlines() if "Removed leftover update partitions" in line)
    assert "system_a-cow" in removed and "odm_b-cow" in removed
    assert not (phone.mapper / "system_a-cow").exists() and not (phone.mapper / "odm_b-cow").exists()
    assert "Room inside super: enough" in out
    log = phone.log.read_text()
    assert log.index("remove system_a-cow") < log.index("resize system_a")  # before anything inside super


def test_not_enough_room_in_super_stops_before_writing(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    before = phone.snapshot()
    code, out = phone.install(z, {"OPX_FAKE_FREE": "4096"})
    assert code != 0
    assert "Not enough room inside super" in out and "Nothing was written." in out
    assert phone.snapshot() == before


def test_an_update_in_progress_stops_before_writing(rom_zip, tmp_path):
    z, parts = rom_zip
    phone = Phone(tmp_path, parts)
    (phone.mapper / "system_a-base").write_bytes(b"b" * 4096)
    before = phone.snapshot()
    code, out = phone.install(z)
    assert code != 0 and "still being applied (system_a-base)" in out
    assert phone.snapshot() == before
