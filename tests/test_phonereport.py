"""The phone report: what the phone's meters say, what it means, and what stays out of it."""

import json
import subprocess
from datetime import datetime

import pytest

from opx import cli, remote
from opx import phonereport as pr
from opx.session import open_session

NOW = datetime(2026, 12, 26, 5, 0)


def report(monkeypatch, access="none", **kw):
    monkeypatch.setenv("FAKE_ACCESS", access)
    return pr.read(open_session("FAKE0001"), now=NOW, **kw)


def row(rep, name):
    return next((r for s in rep.sections for r in s.rows if r.name == name), None)


def props(device, **new):
    f = device / "props.json"
    f.write_text(json.dumps({**json.loads(f.read_text()), **new}))


def test_without_root(adb_env, monkeypatch, tmp_path):
    rep = report(monkeypatch)
    assert "su -c" not in (tmp_path / "commands.log").read_text().replace("su -c 'id -u'", "")
    assert row(rep, "Charge cycles").value == "212"
    health = row(rep, "Battery health")
    assert (health.value, health.tone, health.note) == ("97%", pr.GOOD, "full charge now, compared with new")
    assert row(rep, "Full charge now").value == "5820 mAh"
    assert row(rep, "Storage wear").value == "0-10%"
    assert row(rep, "CPU").value == "45 °C" and row(rep, "Skin").value == "33 °C"  # the live ones, the hottest of each
    assert row(rep, "Processor cores").value == "2 x 4.32 GHz + 6 x 3.53 GHz"
    assert row(rep, "Screen").value == "1440 x 3168, up to 120 Hz"
    assert row(rep, "Since the last full charge").value == "9 h 41 m"
    assert row(rep, "Since the last full charge").note == "screen on: 3 h 7 m"
    assert row(rep, "App crashes").value == "1" and row(rep, "Android restarted itself").tone == pr.GOOD
    assert rep.tone == pr.GOOD and not rep.rooted and not rep.needs_root


def test_root_adds_the_batterys_own_meter(adb_env, monkeypatch):
    props(adb_env, **{"ro.build.version.oplusrom": "V16.0.0"})
    rep = report(monkeypatch, "su")
    assert row(rep, "Battery health").note == "from the battery's own meter"
    assert row(rep, "Made").value == "2025-01-18" and row(rep, "First used") is None  # 1970 is a placeholder
    assert row(rep, "Genuine battery").value == "yes" and row(rep, "Deep discharges").value == "3"
    assert row(rep, "Right now").value == "4.21 V, 640 mA"  # ColorOS counts in mA


def test_says_what_only_root_would_tell(adb_env, monkeypatch):
    for name in ("health", "learned", "thermal", "crashes"):
        (adb_env / f"{name}.txt").write_text("")
    (adb_env / "gauge.json").write_text("{}")
    rep = report(monkeypatch)
    assert rep.needs_root == ["battery health", "charge cycles", "storage wear"]
    assert rep.silent == ["temperatures", "crashes"]
    assert "Only with root: battery health, charge cycles, storage wear." in rep.lines()
    (adb_env / "gauge-root.json").write_text("{}")
    rep = report(monkeypatch, "su")
    assert rep.needs_root == [] and "battery health" in rep.silent  # root was asked too: don't promise it again


def test_what_stands_out(adb_env, monkeypatch):
    (adb_env / "health.txt").write_text("batteryCycleCount: 1430\nbatteryStateOfHealth: 66\neol: 3\nlifetimeA: 11\n")
    (adb_env / "battery.txt").write_text("  status: 2\n  health: 3\n  level: 60\n  scale: 100\n  temperature: 471\n")
    (adb_env / "thermal.txt").write_text("Thermal Status: 3\n")
    (adb_env / "storage.txt").write_text("Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/x 480000000 1 9000000 98% /data\n")
    (adb_env / "crashes.txt").write_text("2026-12-20 08:00:01 system_server_watchdog\n2026-12-20 08:00:02 SYSTEM_RESTART\n")
    (adb_env / "selinux.txt").write_text("Permissive\n")
    (adb_env / "sensors.txt").write_text("type: android.sensor.accelerometer\n")
    props(adb_env, **{"sys.boot.reason": "kernel_panic,bug", "ro.build.version.security_patch": "2026-01-05"})
    rep = report(monkeypatch)
    tones = {r.name: r.tone for r in rep.problems}
    assert tones == {
        "Battery health": pr.BAD, "State": pr.BAD, "Battery temperature": pr.BAD, "Slowed down by heat": pr.BAD,
        "Storage wear": pr.BAD, "Free storage": pr.WATCH, "Last restart": pr.WATCH, "SELinux": pr.WATCH,
        "Android restarted itself": pr.WATCH, "Sensors": pr.WATCH, "Security patch": pr.WATCH}
    assert row(rep, "Android restarted itself").value == "1"  # the crash and the restart after it are one
    assert rep.problems[0].tone == pr.BAD and rep.tone == pr.BAD and rep.verdict.startswith("Needs attention:")


@pytest.mark.parametrize("gauge, hal, learned, health, estimate", [
    ({"battery_soh": "88", "battery_fcc": "5000", "design_capacity": "6000"}, {}, "", 88, False),
    ({"battery_soh": "0"}, {"batteryStateOfHealth": 91}, "", 91, False),
    ({"charge_full": "4500000", "charge_full_design": "5000000"}, {}, "", 90, False),
    ({"battery_fcc": "2900", "design_capacity": "6000",  # one cell of two
      "charge_full": "5400", "charge_full_design": "6000"}, {}, "", 90, False),
    ({"battery_fcc": "1000", "design_capacity": "6000"}, {}, "", None, False),  # not a pair: nothing is guessed
    ({}, {}, "Estimated battery capacity: 6000 mAh\nLast learned battery capacity: 5100 mAh\n", 85, True),
    ({"charge_full": "6100", "charge_full_design": "6000"}, {}, "", 100, False),
    ({"battery_soh": "n/a", "charge_full": "-1"}, {}, "garbage", None, False),
])
def test_battery_health(gauge, hal, learned, health, estimate):
    m = pr.read_meter(gauge, hal, learned, True)
    assert (m.health if m.health is None else round(m.health), m.estimate) == (health, estimate)


@pytest.mark.parametrize("oplus, raw, milliamps", [
    (True, "-1520", 1520), (True, "0", None), (False, "-450000", 450), (False, "900", None), (True, "2500000", 2500)])
def test_current_units(oplus, raw, milliamps):
    assert pr.read_meter({"current_now": raw}, {}, "", oplus).current == milliamps


def test_an_ordinary_restart_is_no_crash():
    kinds, days = pr.parse_crashes("2026-12-24 08:00:01 SYSTEM_BOOT\n2026-12-24 08:00:02 SYSTEM_LAST_KMSG\n", NOW)
    assert not any(kinds.values()) and days == 2
    assert pr.parse_crashes("Can't find service: dropbox\n", NOW) is None
    assert pr.restart_reason({"sys.boot.reason": "reboot,userrequested"}) == ("reboot, userrequested", False)
    assert pr.restart_reason({"ro.boot.bootreason": "kernel_panic"})[1] and pr.restart_reason({}) == ("", False)


def test_region_lock(adb_env, monkeypatch):
    from opx import hardware

    assert not any(s.key == "region" for s in report(monkeypatch).sections)  # not an OPPO / OnePlus system
    props(adb_env, **{"ro.build.version.oplusrom": "V17.0.0"})
    rep = report(monkeypatch)
    assert row(rep, "Phone hardware").value == "China" and row(rep, "This firmware checks the region").value == "it doesn't say"
    assert "3932433284" in row(rep, "The lock's own state").value
    props(adb_env, **{"ro.product.model": "CPH2653", "ro.oplus.radio.global_regionlock.enabled": "true",
                      "persist.sys.oplus.radio.globalregionlock": "0,0", "persist.sys.radio.global_regionlock.allcheck": "false"})
    rep = report(monkeypatch)
    assert row(rep, "Phone hardware").value == "not set"  # it may be a converted one: not called Global
    assert row(rep, "This firmware checks the region").value == "yes"
    assert row(rep, "globalregionlock").value == "0,0" and row(rep, "global_regionlock.allcheck").value == "false"
    hardware.put("FAKE0001", "cn")
    assert "converted" in row(report(monkeypatch), "Phone hardware").note
    assert not [r for r in rep.problems if "region" in r.name.lower()]  # information, never an alarm


def test_the_phones_own_restart_count(adb_env, monkeypatch):
    """As a real OnePlus 13 says it (17.0.2.300)."""
    assert row(report(monkeypatch), "Abnormal restarts, counted by the phone") is None
    props(adb_env, **{"persist.sys.oplus.total_abnormalreboot_count": "total_34_dump_30_pmic_4",
                      "persist.sys.system.abnormalboot": "2026-12-03 15:47:27:systemserver java crash"})
    rep = report(monkeypatch)
    assert row(rep, "Abnormal restarts, counted by the phone").value == "34 (30 with a crash dump)"
    assert row(rep, "Last crash of Android itself").value == "2026-12-03 15:47, systemserver java crash"
    assert rep.tone == pr.GOOD  # a counter that only grows is no alarm
    props(adb_env, **{"persist.sys.oplus.total_abnormalreboot_count": "x", "persist.sys.system.abnormalboot": "<b>"})
    assert row(report(monkeypatch), "Abnormal restarts, counted by the phone") is None


def test_garbage_doesnt_stop_it(adb_env, monkeypatch):
    from phone_adb import REPORT, STATUS

    for name, _ in (*REPORT.values(), *STATUS.values()):
        (adb_env / f"{name}.txt").write_text("Can't find service: \x00 <b>: -99999999999999999999\n")
    (adb_env / "gauge.json").write_text(json.dumps({"/sys/class/power_supply/battery/cycle_count": "<i>9</i>"}))
    rep = report(monkeypatch)
    assert rep.lines() and "<b>" not in pr.to_html(rep) and "<i>9" not in pr.to_html(rep)


def test_stop_and_the_wrong_place(adb_env, monkeypatch):
    with pytest.raises(pr.Cancelled):
        report(monkeypatch, cancel=lambda: True)
    props(adb_env, **{"ro.twrp.version": "3.7", "ro.product.model": ""})
    from opx import plan

    monkeypatch.setattr(plan, "is_recovery", lambda p: True)
    with pytest.raises(pr.ReportError, match="Android first"):
        report(monkeypatch)


def test_saved_reports_name_no_serial_number(adb_env, monkeypatch, tmp_path):
    rep = report(monkeypatch, "su")
    seen = []
    for name in ("r.html", "r.txt"):
        pr.save(rep, tmp_path / name)
        seen.append((tmp_path / name).read_text("utf-8"))
    assert all("212" in t and "97%" in t and "FAKE0001" not in t for t in seen)
    assert seen[0].startswith("<!DOCTYPE html>") and "http" not in seen[0]  # nothing is loaded from anywhere
    assert pr.file_name(rep) == "phone-report-PJZ110-ColorOS-16.0.3-2026-12-26"


def test_only_the_exact_commands_and_no_quotes_under_su():
    for cmd in (*remote.REPORT.values(), *remote.REPORT_ROOT.values()):
        remote._assert_read_only(cmd)
        with pytest.raises(remote.UnsafeCommand):
            remote._assert_read_only(cmd + " x")
    assert not any("'" in cmd for cmd in remote.REPORT_ROOT.values())


# what Android's services print (AIDL toString, SensorService::dump, CameraService::dump), with what must stay on the phone
DUMPS = {
    "health": ("ac: 0 usb: 1 wireless: 0 dock: 0 current_max: 500000\ncycle count: 212\n\ngetHealthInfo -> HealthInfo{"
               "chargerAcOnline: false, batteryLevel: 82, batteryCycleCount: 212, batteryFullChargeUah: 5820000, "
               "diskStats: [], storageInfos: [StorageInfo{eol: 1, lifetimeA: 2, lifetimeB: 1, version: ufs 400}], "
               "batteryFullChargeDesignCapacityUah: 6000000, batteryHealthData: BatteryHealthData{"
               "batteryManufacturingDateSeconds: 1737158400, batteryFirstUsageSeconds: 0, batteryStateOfHealth: 97, "
               "batterySerialNumber: SECRET123, batteryPartStatus: UNSUPPORTED}}\n"),
    "learned": ("  Estimated battery capacity: 6000 mAh\n  Last learned battery capacity: 5790 mAh\n"
                "  Time on battery: 9h 41m 12s 804ms (99.8%) realtime\n  Screen on: 3h 7m 40s 12ms (32%) 61x\n"
                "    UID u0a123: 88.1 fg: 3.1 (com.SECRET123.app)\n  Wake lock SECRET123: 3m\n"),
    "crashes": ("Drop box contents: 3 entries\nMax entries: 1000\n\n2026-12-24 21:10:00 data_app_crash (text, 812 bytes)\n"
                "    Process: com.SECRET123.app/PID: 1234\n2026-12-24 21:10:09 SYSTEM_TOMBSTONE (compressed text, 9 bytes)\n"),
    "sensors": ("Sensor List:\n0x00000001) lsm6dsv Accelerometer | STMicro | ver: 1 | type: android.sensor.accelerometer(1) | "
                "perm: n/a\n0x00000002) prox | SECRET123 | ver: 1 | type:  android.sensor.proximity(8) | perm: n/a\n"
                "Active sensors: SECRET123\n"),
    "cameras": "Number of camera devices: 6\n    Device 0 maps to \"0\"\nActive Camera Clients: SECRET123\n",
    "thermal": ("IsStatusOverride: false\nThermal Status: 1\nCurrent temperatures from HAL:\n"
                "\tTemperature{mValue=33.4, mType=3, mName=skin, mStatus=0}\nThermalEventListeners: SECRET123\n"),
}


@pytest.mark.parametrize("name", DUMPS)
def test_the_filters_keep_secrets_on_the_phone(name, tmp_path):
    """The real filters, run by a real shell on what Android prints."""
    (tmp_path / "dump").write_text(DUMPS[name])
    cmd = "cat dump |" + remote.REPORT[name].partition("|")[2]
    try:
        res = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=30, cwd=tmp_path)
    except FileNotFoundError:
        pytest.skip("no sh here")
    if res.returncode == 127:
        pytest.skip("no grep here")
    assert "SECRET" not in res.stdout and res.stdout.strip()
    if name == "health":
        found = pr.fields(res.stdout)
        assert pr.parse_wear(found, {}) == (2, 1)
        m = pr.read_meter({}, found, "", False)
        assert (m.cycles, m.health, m.made, m.first_used, m.design) == (212, 97, "2025-01-18", "", 6000)
    elif name == "crashes":
        assert pr.parse_crashes(res.stdout, NOW)[0] == {"restarts": 0, "system": 0, "native": 1, "apps": 1, "hung": 0}
    elif name == "sensors":
        assert "android.sensor.proximity" in res.stdout and "accelerometer" in res.stdout
    elif name == "thermal":
        assert pr.parse_thermal(res.stdout) == (1, {3: 33.4})


def test_cli(adb_env, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("FAKE_ACCESS", "none")
    assert cli.main(["report", "--save", str(tmp_path / "r.html")]) == 0
    out = capsys.readouterr().out
    assert "Battery health: 97%" in out and "Charge cycles: 212" in out and (tmp_path / "r.html").exists()
    (adb_env / "health.txt").write_text("batteryStateOfHealth: 60\n")
    assert cli.main(["report"]) == 1
