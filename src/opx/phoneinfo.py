"""What the Phone page shows about a phone running Android: battery, temperature, network, storage, memory.

Read-only, over adb, without root, and only in Android: a bootloader, fastbootd or recovery is never asked. The
commands are fixed (remote.STATUS). None of them prints a Wi-Fi name, an address, a phone number or an IMEI, because
what they print is in the terminal and in an exported log.

Every value can be missing: a phone that doesn't answer one question still shows the rest.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from opx.i18n import tr
from opx.remote import STATUS, RemoteShell
from opx.tools import Tool

LOW_BATTERY = 50  # percent: below this, charge before flashing a ROM
WARM, HOT = 40.0, 45.0  # battery, in degrees Celsius
CHARGING, FULL = 2, 5  # BatteryManager.BATTERY_STATUS_*
NO_WIFI_SIGNAL = -127


@dataclass
class Battery:
    level: int | None = None  # percent; None = the phone didn't say
    charging: bool = False
    full: bool = False
    temperature: float | None = None  # degrees Celsius

    @property
    def low(self) -> bool:
        return self.level is not None and self.level < LOW_BATTERY


@dataclass
class Status:
    battery: Battery
    mobile: str = ""  # "5G, Telstra"
    wifi: str = ""  # "connected" | "on" | "off" | "" (unknown)
    wifi_signal: int | None = None  # dBm
    storage: tuple[int, int] | None = None  # bytes: free, total
    memory: tuple[int, int] | None = None  # bytes: free, total
    uptime: int | None = None  # seconds since the last start
    kernel: str = ""


# --- reading ----------------------------------------------------------------------


def parse_battery(text: str) -> Battery:
    def number(key: str) -> int | None:
        m = re.search(rf"^\s*{key}: (-?\d+)\s*$", text, re.M)
        return int(m[1]) if m else None

    level, scale, status, temp = number("level"), number("scale"), number("status"), number("temperature")
    if level is not None:
        scale = 100 if scale is None else scale
        level = round(level * 100 / scale) if scale > 0 else None
    if level is not None and not 0 <= level <= 100:
        level = None
    # tenths of a degree; 0 is what a phone without the sensor says
    warm = temp / 10 if temp and -400 < temp < 1500 else None
    return Battery(level, status == CHARGING, status == FULL, warm)


def parse_wifi(text: str) -> tuple[str, int | None]:
    low = text.lower()
    if "wifi is connected" in low:
        m = re.search(r"rssi: (-\d+)", low)
        signal = int(m[1]) if m else None
        return "connected", signal if signal != NO_WIFI_SIGNAL else None
    if "wifi is disabled" in low:
        return "off", None
    return ("on", None) if "wifi is enabled" in low or "wifi is not connected" in low else ("", None)


def parse_storage(text: str) -> tuple[int, int] | None:
    """`df -k /data` -> (free, total) in bytes."""
    row = " ".join(ln for ln in text.strip().splitlines()[1:]).split()  # a long name wraps onto a second line
    try:
        total, free = int(row[1]) * 1024, int(row[3]) * 1024
    except (IndexError, ValueError):
        return None
    return (free, total) if 0 <= free <= total and total else None


def parse_memory(text: str) -> tuple[int, int] | None:
    kb = {m[1]: int(m[2]) * 1024 for m in re.finditer(r"^(\w+):\s+(\d+) kB", text, re.M)}
    if not kb.get("MemTotal") or "MemAvailable" not in kb:
        return None
    return kb["MemAvailable"], kb["MemTotal"]


def generation(kind: str) -> str:
    """'LTE_CA' -> '4G'. "" for anything that isn't a mobile network."""
    kind = kind.strip().upper()
    if kind.startswith("NR"):
        return "5G"
    if kind.startswith("LTE"):
        return "4G"
    if kind.startswith(("HS", "UMTS", "EVDO", "EHRPD", "TD-SCDMA", "TD_SCDMA")):
        return "3G"
    return "2G" if kind in ("GSM", "GPRS", "EDGE", "CDMA", "1XRTT") else ""


def mobile_text(operators: str, kinds: str) -> str:
    """Both SIMs: ('Telstra,Optus', 'NR,LTE') -> '5G Telstra, 4G Optus'."""
    names, types = operators.strip().split(","), kinds.strip().split(",")
    out = []
    for i in range(max(len(names), len(types))):
        name = names[i].strip() if i < len(names) else ""
        gen = generation(types[i]) if i < len(types) else ""
        if name or gen:
            out.append(f"{gen} {name}".strip())
    return ", ".join(out)


def read_battery(adb: Tool) -> Battery:
    res = RemoteShell(adb).shell(STATUS["battery"], timeout=8)  # a shell of its own: never through su
    return parse_battery(res.stdout if res.ok else "")


def read(adb: Tool) -> Status:
    shell = RemoteShell(adb)

    def ask(cmd: str) -> str:
        res = shell.shell(cmd, timeout=8)
        return res.stdout if res.ok else ""

    status = Status(read_battery(adb))
    if status.battery == Battery() and not ask("id -u").strip():
        return status  # the phone is gone: don't wait for every other question
    status.mobile = mobile_text(ask("getprop gsm.operator.alpha"), ask("getprop gsm.network.type"))
    status.wifi, status.wifi_signal = parse_wifi(ask(STATUS["wifi"]))
    status.storage = parse_storage(ask(STATUS["storage"]))
    status.memory = parse_memory(ask(STATUS["memory"]))
    m = re.match(r"\s*(\d+)", ask(STATUS["uptime"]))
    status.uptime = int(m[1]) if m else None
    status.kernel = ask("uname -r").strip()
    return status


# --- what Android's own properties say ------------------------------------------------


def os_name(props: dict[str, str]) -> str:
    """'OxygenOS 17.0.1', 'ColorOS 16.0.3', 'realme UI' ("" = another brand)."""
    from opx.plan import os_version

    model, build = props.get("ro.product.model", "").upper(), props.get("ro.build.display.id", "")
    brand = (props.get("ro.product.brand") or props.get("ro.product.manufacturer") or "").lower()
    if brand == "realme" or model.startswith("RMX"):
        return "realme UI"  # has version numbers of its own, which the build doesn't say
    if brand == "oppo" or re.fullmatch(r"P[A-Z]{2}\d{3}", model) or "(CN" in build:  # China builds of both brands
        name = "ColorOS"
    elif brand == "oneplus":
        name = "OxygenOS"
    else:
        return ""
    version = os_version(build)
    return f"{name} {'.'.join(map(str, version[:3]))}" if version else name


def chip(props: dict[str, str]) -> str:
    maker = props.get("ro.soc.manufacturer", "")
    maker = {"QTI": "Qualcomm", "MTK": "MediaTek"}.get(maker.upper(), maker)
    return f"{maker} {props.get('ro.soc.model', '')}".strip()


def modem(props: dict[str, str]) -> str:
    """The modem firmware; both SIMs report the same one."""
    return ", ".join(dict.fromkeys(v.strip() for v in props.get("gsm.version.baseband", "").split(",") if v.strip()))


# --- texts for the page's cards: (value, what it is, tone, tooltip) ----------------------


def size(n: int) -> str:
    return f"{n / 1e9:.0f} GB" if n >= 1e10 else f"{n / 1e9:.1f} GB"


def duration(seconds: int) -> str:
    days, hours, minutes = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    return f"{days} d {hours} h" if days else f"{hours} h {minutes} min" if hours else f"{minutes} min"


def cards(s: Status) -> dict[str, tuple]:
    return {"battery": _battery(s.battery), "temperature": _temperature(s.battery), "network": _network(s),
            "storage": _room(s.storage, tr("storage")), "memory": _room(s.memory, tr("memory")),
            "uptime": _uptime(s.uptime)}


def _battery(b: Battery) -> tuple:
    if b.level is None:
        return ("-",)
    state = tr("Battery: full") if b.full else tr("Battery: charging") if b.charging else tr("Battery: not charging")
    if not b.low:
        return f"{b.level}%", state
    return f"{b.level}%", tr("Charge before flashing"), "bad" if b.level < 20 else "warn", state


def _temperature(b: Battery) -> tuple:
    if b.temperature is None:
        return ("-",)
    t = b.temperature
    more, tone = ((tr("Battery is hot"), "bad") if t >= HOT else (tr("Battery is warm"), "warn") if t >= WARM
                  else (tr("Battery temperature"), ""))
    return f"{t:.0f} °C", more, tone


def _network(s: Status) -> tuple:
    wifi = {"connected": tr("Wi-Fi connected"), "on": tr("Wi-Fi not connected"), "off": tr("Wi-Fi off")}.get(s.wifi, "")
    tip = f"{wifi} ({s.wifi_signal} dBm)" if s.wifi == "connected" and s.wifi_signal is not None else ""
    if s.mobile:
        return s.mobile, wifi, "", tip
    return (wifi, tr("No mobile network"), "", tip) if wifi else ("-",)


def _room(room: tuple[int, int] | None, what: str) -> tuple:
    if room is None:
        return ("-",)
    free, total = room
    return size(free) + " " + tr("free"), f"{tr('of')} {size(total)} {what}"


def _uptime(seconds: int | None) -> tuple:
    if seconds is None:
        return ("-",)
    return duration(seconds), tr("since its last start")


def low_battery_text(b: Battery) -> str:
    text = tr("The battery is at") + f" {b.level}%. " + tr(
        "Charge the phone to at least 50% before you flash a ROM: if it runs out in the middle, it may not start "
        "again.")
    if b.charging:
        text += " " + tr("It's charging now. A computer's USB port is slow; the phone's own charger is much faster.")
    return text
