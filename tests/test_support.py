"""Dashboard facts, log export and the update check."""

import io
import json
import zipfile

import pytest

from opx import support as sp


def manifest(folder, serial, mode="critical", created="2026-11-10T10:00:00+00:00", finished=True):
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(
        {"mode": mode, "created_utc": created, "finished": finished, "device": {"serial": serial}}))


def test_find_backups_for_this_phone_newest_first(tmp_path):
    manifest(tmp_path / "a", "S1", "critical", "2026-11-10T10:00:00+00:00")
    manifest(tmp_path / "b", "S1", "full", "2026-11-12T09:30:00+00:00")
    manifest(tmp_path / "c", "OTHER", "full", "2026-11-13T00:00:00+00:00")
    manifest(tmp_path / "d", "S1", "full", "2026-11-14T00:00:00+00:00", finished=False)
    (tmp_path / "junk").mkdir()
    (tmp_path / "junk" / "manifest.json").write_text("{not json")
    found = sp.find_backups(tmp_path, "S1")
    assert [b.folder.name for b in found] == ["d", "b", "a"]
    assert sp.last_backup_text(found) == "Full, 2026-11-12 09:30"  # unfinished one skipped
    assert sp.last_backup_text([]).startswith("None yet")
    assert sp.find_backups(tmp_path / "missing", "S1") == []


def test_mask_serials():
    assert sp.mask("phone 1a2b3c4d ok, again 1a2b3c4d", ["1a2b3c4d"]) == "phone 1a****4d ok, again 1a****4d"
    assert sp.mask("short ab", ["ab"]) == "short ab"


def test_export_log_hides_serials(tmp_path):
    j = tmp_path / "flash-1" / "journal.json"
    j.parent.mkdir()
    j.write_text('{"device": {"serial": "FAKE0001"}}')
    out = sp.export_log(tmp_path / "log.zip", "Connected FAKE0001\nflash boot_a", {"serial": "FAKE0001", "model": "PJZ110"},
                        ["FAKE0001"], [j])
    with zipfile.ZipFile(out) as z:
        text = "".join(z.read(n).decode() for n in z.namelist())
        assert "FAKE0001" not in text and "FA****01" in text
        about = json.loads(z.read("about.json"))
        assert about["phone"]["model"] == "PJZ110" and about["opxflasher"]
        assert "journals/flash-1-journal.json" in z.namelist()


@pytest.mark.parametrize("text, gone", [
    ('ssid: "MyHome5G" x MyHome5G,', "MyHome5G"), ("mWifiInfo SSID=\"Smith's\" ok", "Smith's"),
    ("account jane.doe+x@mail.example.com:", "jane.doe"), ("BSSID 3c:5a:b4:01:02:0F on", "01:02:0F"),
    ("addr 2001:db8:85a3::8a2e:370:7334 up", "370:7334"), ("from +61412345678 sms", "61412345678"),
    ("imei 490154203237518 ok", "490154203237518"), ("iccid 8961012345678901234 ok", "8961012345678901234"),
    ("imsi 505031234567890 ok", "505031234567890")])
def test_what_tells_who_the_owner_is_goes(text, gone):
    out = sp.scrub(text, [], ["50503"])
    assert gone not in out and "<" in out and sp.scrub(out, [], ["50503"]) == out


def test_the_rest_of_a_log_stays():
    log = ("12-26 09:04:36.717  4129  5039 D X: a=1.234567890123456 t=1796714816123 n=123456789012345\n"
           "SSID: <unknown ssid>, wifi 12:34:56 build 17.0.2.300 pkg com.oplus.x@1.0-service 0@com.google.android.gm u:r:init:s0 +19h15m41s\n"
           "sha 591ddb8b00000000000000000000000000000000 0x121a391e216 uuid f683e44a-f474-ff3e-d65f-d4b2634a7cc7\n")
    assert sp.scrub(log, ["FAKE0001"], ["50503"]) == log


def test_export_has_the_report_and_no_user_name(tmp_path, monkeypatch):
    from pathlib import PureWindowsPath

    monkeypatch.setattr(sp.Path, "home", lambda: PureWindowsPath("C:\\Users\\Jane"))
    j = tmp_path / "flash-1" / "journal.json"
    j.parent.mkdir()
    j.write_text(json.dumps({"rom_path": "C:\\Users\\Jane\\roms", "other": "C:/Users/Jane/x"}))
    out = sp.export_log(tmp_path / "log.zip", "saved C:\\Users\\Jane\\a.zip", {}, [], [j], report="Battery health: 97%")
    with zipfile.ZipFile(out) as z:
        assert z.read("phone-report.txt") == b"Battery health: 97%"
        assert "Jane" not in "".join(z.read(n).decode() for n in z.namelist())
        assert json.loads(z.read("journals/flash-1-journal.json"))["rom_path"] == "~\\roms"


@pytest.mark.parametrize("a,b", [
    ("0.7.0-rc.1", "0.7.0-rc.2"), ("0.7.0-rc.9", "0.7.0"), ("0.6.0", "0.7.0-rc.1"), ("v0.7.0", "0.7.1-rc.1"),
])
def test_version_order(a, b):
    assert sp.parse_version(a) < sp.parse_version(b)


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


RELEASES = [
    {"tag_name": "v0.7.0-rc.6", "prerelease": True, "html_url": "https://x/rc6"},
    {"tag_name": "v0.7.0-rc.5", "prerelease": True, "html_url": "https://x/rc5"},
    {"tag_name": "v0.6.0", "prerelease": True, "html_url": "https://x/060"},
    {"tag_name": "v0.8.0", "draft": True, "prerelease": False},
    {"tag_name": "nightly", "prerelease": True},
]


def opener(data):
    def open_(req, timeout=None):
        assert req.full_url == sp.RELEASES_API and req.get_header("User-agent").startswith("OPxFlasher/")
        return Resp(json.dumps(data).encode())
    return open_


def test_update_check():
    up = sp.check_for_update("0.7.0-rc.5", opener=opener(RELEASES))
    assert up.tag == "v0.7.0-rc.6" and up.prerelease and up.url == "https://x/rc6"
    assert sp.check_for_update("0.7.0-rc.6", opener=opener(RELEASES)) is None
    assert sp.check_for_update("0.7.0-rc.5", include_candidates=False, opener=opener(RELEASES)) is None
    assert sp.check_for_update("0.7.0", opener=opener(RELEASES)) is None  # a final is newer than its rcs


def test_update_check_offline():
    import urllib.error

    def boom(req, timeout=None):
        raise urllib.error.URLError("no network")
    with pytest.raises(OSError, match="Couldn't reach GitHub"):
        sp.check_for_update("0.7.0", opener=boom)


def test_about_details_and_cli(capsys):
    from opx import about, cli

    assert about.build_kind("0.7.0-rc.16") == "release candidate"
    assert about.build_kind("0.7.0") == "release"
    assert about.build_kind("0.7.0.dev3") == "development build"
    d = about.details("6.9.0")
    assert d["Qt"] == "6.9.0" and "Ox1d3x3" in d["Developer"] and d["Project"] == about.REPO_URL
    assert cli.main(["about"]) == 0
    out = capsys.readouterr().out
    assert "Ox1d3x3" in out and "Subhany" not in out.replace("mahabubsubhany", "") and "github.com/ox1d3x3/OPxFlasher" in out and "Ko-fi" in out


def test_fastboot_panel_texts():
    from opx import support

    info = {"product": "sun", "current-slot": "b", "unlocked": "yes", "is-userspace": "yes"}
    out = support.fastboot_panel(info)
    assert out["model"] == "board 'sun'" and out["slot_suffix"] == "_b" and out["bootloader"] == "Unlocked"
    assert out["access"].startswith("fastbootd")
    props = {"ro.product.model": "PJZ110", "ro.build.display.id": "PJZ110_16.0.10.501(CN01)",
             "ro.product.device": "OP5D0DL1", "ro.product.brand": "OnePlus"}
    out = support.fastboot_panel({"unlocked": "no"}, props)
    assert out["model"] == "PJZ110" and out["bootloader"] == "Locked"
    assert out["build"] == "PJZ110_16.0.10.501(CN01) (last seen in Android)"


def test_fastboot_info_asks_again_when_the_bootloader_is_slow(monkeypatch):
    # real OnePlus 13 on a second PC: right after rebooting, the bootloader left getvars unanswered
    from opx import support
    from opx.fastboot import Fastboot

    calls = {}

    def getvar(self, key):
        calls[key] = calls.get(key, 0) + 1
        return {"product": "dodge", "unlocked": "yes", "current-slot": "a"}.get(key) if calls[key] > 1 else None

    monkeypatch.setattr(Fastboot, "getvar", getvar)
    monkeypatch.setattr("opx.tools.find_tool", lambda name: [name])
    info = support.fastboot_info("SER1", delay=0)
    assert info["product"] == "dodge" and info["unlocked"] == "yes" and calls["product"] == 2
