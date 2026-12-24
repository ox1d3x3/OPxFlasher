"""Battery, temperature, network, storage and memory of a phone in Android."""

import subprocess

import pytest

from opx import phoneinfo as pi
from opx import remote
from opx.tools import Tool

BATTERY = ("Current Battery Service state:\n  AC powered: false\n  status: {status}\n  level: {level}\n  scale: 100\n"
           "  temperature: {temp}\n")


@pytest.mark.parametrize("text, level, low, charging, temp", [
    (BATTERY.format(status=2, level=49, temp=312), 49, True, True, 31.2),
    (BATTERY.format(status=3, level=50, temp=0), 50, False, False, None),
    ("  level: 5\n  scale: 10\n", 50, False, False, None),
    ("  level: 80\n  scale: 0\n", None, False, False, None),
    ("  level: 180\n", None, False, False, None),
    ("  level: lots\n", None, False, False, None),
    ("Can't find service: battery\n", None, False, False, None),
    ("", None, False, False, None),
])
def test_battery(text, level, low, charging, temp):
    b = pi.parse_battery(text)
    assert (b.level, b.low, b.charging, b.temperature) == (level, low, charging, temp)  # unknown is never "low"


def test_reads_everything_without_root(adb_env, monkeypatch):
    sent, run = [], Tool.run
    monkeypatch.setattr(Tool, "run", lambda self, *a, **k: sent.append(" ".join(a)) or run(self, *a, **k))
    s = pi.read(Tool("adb"))
    assert len(sent) == 8 and all(c.startswith("shell ") and "su -c" not in c for c in sent)
    assert s.battery == pi.Battery(82, True, False, 31.2)
    assert (s.wifi, s.wifi_signal) == ("connected", -54) and s.kernel.startswith("6.6.")
    assert s.storage == (230000000 * 1024, 480000000 * 1024) and s.memory == (7400000 * 1024, 15600000 * 1024)
    assert pi.cards(s)["uptime"][0] == "2 d 3 h"


def test_a_phone_that_says_nothing_useful(adb_env):
    for name in ("battery", "wifi", "storage", "memory", "uptime"):
        (adb_env / f"{name}.txt").write_text("garbage\n")
    s = pi.read(Tool("adb"))
    assert (s.battery, s.wifi, s.storage, s.memory, s.uptime) == (pi.Battery(), "", None, None, None)
    assert set(pi.cards(s).values()) == {("-",)}


def test_only_these_exact_commands_are_allowed():
    for cmd in remote.STATUS.values():
        remote._assert_read_only(cmd)
        with pytest.raises(remote.UnsafeCommand):
            remote._assert_read_only(cmd + " x")
    for cmd in ("dumpsys battery set level 5", "dumpsys battery unplug", "dumpsys wifi", "cmd wifi status", "ip addr"):
        with pytest.raises(remote.UnsafeCommand):
            remote._assert_read_only(cmd)


def test_the_wifi_answer_never_names_the_network():
    """The real filter, run by a real shell on what Android prints."""
    status = ('Wifi is enabled\\nWifi scanning is always available\\nWifi is connected to "HomeNet"\\n'
              'WifiInfo: SSID: "HomeNet", BSSID: aa:bb:cc:dd:ee:ff, IP: /192.168.1.20, RSSI: -48, Link speed: 866Mbps\\n')
    cmd = remote.STATUS["wifi"].replace("cmd wifi status", f"printf '{status}'")
    try:
        res = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        pytest.skip("no sh here")
    if res.returncode == 127:
        pytest.skip("no grep here")
    assert pi.parse_wifi(res.stdout) == ("connected", -48)
    assert not any(secret in res.stdout for secret in ("HomeNet", "aa:bb", "192.168"))
    assert pi.parse_wifi("Wifi is disabled\n") == ("off", None)
    assert pi.parse_wifi("Wifi is enabled\nWifi is not connected\n") == ("on", None)


@pytest.mark.parametrize("operators, kinds, text", [
    ("Telstra,Optus", "NR,LTE", "5G Telstra, 4G Optus"), ("Telstra,", "LTE_CA,Unknown", "4G Telstra"),
    (",", ",", ""), ("", "", ""), ("Vodafone", "HSPA", "3G Vodafone"), ("X", "IWLAN", "X"),
])
def test_mobile(operators, kinds, text):
    assert pi.mobile_text(operators, kinds) == text


@pytest.mark.parametrize("model, brand, build, text", [
    ("CPH2653", "OnePlus", "CPH2653_17.0.1.202(EX01)", "OxygenOS 17.0.1"),  # also a converted China phone
    ("PJZ110", "OnePlus", "PJZ110_16.0.3.501(CN01)", "ColorOS 16.0.3"),
    ("CPH2791", "OPPO", "CPH2791_16.0.2.400(EX01)", "ColorOS 16.0.2"),
    ("RMX5010", "realme", "RMX5010_16.0.1.300(EX01)", "realme UI"),
    ("Pixel 9", "google", "BP1A.250305.019", ""), ("", "", "", ""),
])
def test_os_name(model, brand, build, text):
    assert pi.os_name({"ro.product.model": model, "ro.product.brand": brand, "ro.build.display.id": build}) == text


def test_cli_asks_before_a_low_battery(adb_env, monkeypatch, capsys):
    from opx import cli

    adb = Tool("adb")
    asked = []
    monkeypatch.setattr("builtins.input", lambda p: asked.append(p) or "")
    assert cli._charged(adb) and not asked
    (adb_env / "battery.txt").write_text(BATTERY.format(status=3, level=49, temp=300))
    assert not cli._charged(adb) and "49%" in asked[0] and "Nothing was written" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda p: "LOW BATTERY")
    assert cli._charged(adb)
    (adb_env / "battery.txt").write_text("")
    monkeypatch.setattr("builtins.input", lambda p: pytest.fail("an unknown battery must not ask"))
    assert cli._charged(adb)


def test_props_that_the_details_use():
    props = {"ro.soc.manufacturer": "QTI", "ro.soc.model": "SM8750", "gsm.version.baseband": "Q_V1_P14,Q_V1_P14"}
    assert pi.chip(props) == "Qualcomm SM8750" and pi.modem(props) == "Q_V1_P14"
    assert pi.chip({}) == pi.modem({}) == ""
