"""The phone report: battery health and charge cycles, temperatures, storage wear, crashes, sensors and the rest.

Read-only, for a phone running Android over adb, rooted or not. Everything comes from the phone's own meters and
Android's own services; a value the phone doesn't give is left out, never guessed, and when it only takes root the
report says so. The commands are fixed (remote.REPORT) and let only the named fields through: no serial number, app,
network name or address ends up in the terminal, the log or a saved report.

It can't look at what a phone doesn't measure: a cracked glass, burn-in, a dead speaker or button.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from opx import lockstate, phoneinfo
from opx.i18n import tr
from opx.remote import REPORT, REPORT_ROOT, STATUS, RemoteShell

GOOD, WATCH, BAD, INFO = "good", "warn", "bad", ""  # also the tones of the app's texts
ORDER = (GOOD, INFO, WATCH, BAD)  # from nothing to say to the worst

WORN, WORN_OUT = 80, 70  # percent of the design capacity
OLD_PATCH = 183  # days
LOW_SPACE = 10  # percent


class ReportError(RuntimeError):
    pass


class Cancelled(ReportError):
    pass


@dataclass
class Row:
    name: str
    value: str
    tone: str = INFO
    note: str = ""  # what it means, or where it's from


@dataclass
class Section:
    key: str
    title: str
    rows: list[Row] = field(default_factory=list)

    def add(self, name: str, value: str, tone: str = INFO, note: str = "") -> None:
        if value:
            self.rows.append(Row(name, value, tone, note))


@dataclass
class Card:
    key: str
    icon: str
    name: str
    value: str
    more: str = ""
    tone: str = INFO


@dataclass
class PhoneReport:
    title: str
    when: datetime
    rooted: bool
    sections: list[Section] = field(default_factory=list)
    cards: list[Card] = field(default_factory=list)
    needs_root: list[str] = field(default_factory=list)  # what root would add
    silent: list[str] = field(default_factory=list)  # what this phone doesn't tell at all

    @property
    def problems(self) -> list[Row]:
        found = [r for s in self.sections for r in s.rows if r.tone in (WATCH, BAD)]
        return sorted(found, key=lambda r: r.tone != BAD)

    @property
    def tone(self) -> str:
        return max((r.tone for r in self.problems), key=ORDER.index, default=GOOD)

    @property
    def verdict(self) -> str:
        n = len(self.problems)
        if self.tone == GOOD:
            return tr("Nothing stands out: everything the phone reports looks normal")
        if n == 1:
            return (tr("One thing needs attention:") if self.tone == BAD else tr("One thing to look at:")) + (
                f" {self.problems[0].name}")
        names = ", ".join(r.name for r in self.problems)
        return (tr("Needs attention:") if self.tone == BAD else tr("Worth a look:")) + f" {names}"

    def footnotes(self) -> list[str]:
        out = []
        if self.needs_root:
            out.append(tr("Only with root:") + f" {', '.join(self.needs_root)}.")
        if self.silent:
            out.append(tr("This phone doesn't tell:") + f" {', '.join(self.silent)}.")
        out.append(tr("The report shows what the phone measures itself. It can't see a damaged screen, speaker or "
                      "button."))
        return out

    def lines(self) -> list[str]:
        mark = {GOOD: "[ok] ", WATCH: "[!]  ", BAD: "[!!] ", INFO: "     "}
        out = [f"{tr('Phone report')}: {self.title}",
               f"{self.when:%Y-%m-%d %H:%M}, " + (tr("with root") if self.rooted else tr("without root")), "",
               self.verdict]
        for s in self.sections:
            out += ["", s.title]
            out += [f"  {mark[r.tone]}{r.name}: {r.value}" + (f" ({r.note})" if r.note else "") for r in s.rows]
        return out + ["", *self.footnotes()]


# --- reading the phone's answers ----------------------------------------------------


def fields(text: str) -> dict[str, int]:
    """`name: 123` pairs (the health service); the first one counts."""
    out: dict[str, int] = {}
    for name, value in re.findall(r"^(\w+): (\d+)\s*$", text, re.M):
        out.setdefault(name, int(value))
    return out


def files(text: str) -> dict[str, str]:
    """`grep -H` over sysfs files -> {file name: value}; the oplus and the standard names don't collide."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        path, colon, value = line.strip().partition(":")
        if colon and path.startswith("/sys/") and value.strip():
            out.setdefault(path.rsplit("/", 1)[1], value.strip())
    return out


def number(text: str | None) -> int | None:
    return int(text) if text is not None and re.fullmatch(r"-?\d{1,12}", text) else None


def mah(value: int | None) -> int | None:
    """Capacities come in mAh or in millionths of an Ah, whichever the driver's author liked."""
    if not value or value < 0:
        return None
    value = round(value / 1000) if value > 100_000 else value
    return value if 200 <= value <= 60_000 else None


def day(text: str | None) -> str:
    """'2025-06-01' from what a fuel gauge says; "" for its placeholders (0, 1970-01-01, 19700101 ...)."""
    m = re.match(r"(20[12]\d)[-/.]?(0[1-9]|1[0-2])[-/.]?(0[1-9]|[12]\d|3[01])\b", text or "")
    return "-".join(m.groups()) if m else ""


def day_of(seconds: int | None) -> str:
    try:
        return day(f"{datetime.fromtimestamp(seconds):%Y-%m-%d}") if seconds else ""
    except (OSError, OverflowError, ValueError):
        return ""


@dataclass
class Meter:
    """What the battery's own meter, the health service and Android's learning say, whichever of them answer."""

    cycles: int | None = None
    health: float | None = None  # percent of the design capacity
    source: str = ""  # where `health` is from
    estimate: bool = False
    full: int | None = None  # mAh a full charge holds now
    design: int | None = None  # mAh
    learned: int | None = None  # mAh, Android's own estimate
    made: str = ""
    first_used: str = ""
    genuine: bool | None = None
    deep: int | None = None
    kind: str = ""
    current: int | None = None  # mA, without its sign: phones don't agree on what minus means
    voltage: float | None = None


def _share(full: int | None, design: int | None) -> float | None:
    """Full / design in percent. Something outside 55-120 % is two figures that don't belong together (one cell of
    two, a leftover from another battery), not a health."""
    if not full or not design:
        return None
    share = full * 100 / design
    return min(share, 100.0) if 55 <= share <= 120 else None


def read_meter(gauge: dict[str, str], hal: dict[str, int], learned: str, oplus: bool) -> Meter:
    m = Meter()

    def g(name: str) -> int | None:
        return number(gauge.get(name))

    for value in (g("cycle_count"), g("battery_cc"), hal.get("batteryCycleCount")):
        if value is not None and 0 <= value < 20_000 and (m.cycles is None or m.cycles == 0):
            m.cycles = value
    pairs = [(mah(g("battery_fcc")), mah(g("design_capacity"))),
             (mah(g("charge_full")), mah(g("charge_full_design"))),
             (mah(hal.get("batteryFullChargeUah")), mah(hal.get("batteryFullChargeDesignCapacityUah")))]
    m.full, m.design = next(((f, d) for f, d in pairs if _share(f, d)), (None, None))
    found = {k: mah(int(v)) for k, v in re.findall(r"(Estimated|Last learned) battery capacity: (\d+) mAh", learned)}
    m.learned = found.get("Last learned")
    soh = g("battery_soh")
    said = hal.get("batteryStateOfHealth")
    if soh is not None and 1 <= soh <= 100:
        m.health, m.source = float(soh), tr("from the battery's own meter")
    elif said is not None and 1 <= said <= 100:
        m.health, m.source = float(said), tr("from Android's health service")
    elif _share(m.full, m.design):
        m.health, m.source = _share(m.full, m.design), tr("full charge now, compared with new")
    elif _share(m.learned, m.design or found.get("Estimated")):
        m.health = _share(m.learned, m.design or found.get("Estimated"))
        m.source, m.estimate = tr("Android's estimate from your last charges"), True
    m.made = day(gauge.get("battery_manu_date")) or day_of(hal.get("batteryManufacturingDateSeconds"))
    m.first_used = day(gauge.get("battery_first_usage_date")) or day_of(hal.get("batteryFirstUsageSeconds"))
    m.genuine = {"1": True, "0": False}.get(gauge.get("authenticate", ""))
    m.deep = g("deep_dischg_counts")
    kind = gauge.get("battery_type", "")
    m.kind = kind if re.fullmatch(r"[\w .+/-]{2,40}", kind) else ""
    current = g("current_now")
    if current:
        amount = abs(current)
        if not oplus or amount > 20_000:  # the standard is microamps; ColorOS says milliamps
            # below 20 mA in microamps it's more likely milliamps: which of the two can't be told
            amount = round(amount / 1000) if amount >= 20_000 else 0
        m.current = amount if 0 < amount < 20_000 else None
    volt = g("voltage_now")
    if volt and volt > 0:
        volt = volt / 1e6 if volt > 100_000 else volt / 1000
        m.voltage = volt if 2 < volt < 25 else None
    return m


# Android's names for what a sensor measures (hardware/thermal TemperatureType); the limits of current and voltage
# in the same list aren't temperatures
HEAT = {0: "CPU", 1: "GPU", 9: "NPU", 13: "SoC", 3: "skin", 2: "battery", 4: "USB port", 12: "modem", 11: "display",
        15: "camera", 14: "Wi-Fi", 5: "power amplifier"}
THROTTLING = ("no", "light", "moderate", "severe", "critical", "emergency", "shutdown")


def parse_thermal(text: str) -> tuple[int | None, dict[int, float]]:
    """(Android's throttling level, {type: hottest sensor of that type})."""
    m = re.search(r"^Thermal Status: (\d+)", text, re.M)
    level = int(m[1]) if m and int(m[1]) < len(THROTTLING) else None
    now = text.partition("Current temperatures from HAL:")[2].partition("Current cooling devices")[0]
    out: dict[int, float] = {}
    for value, kind in re.findall(r"mValue=(-?[\d.]+), mType=(\d+)", now if "mValue=" in now else text):
        try:
            t = float(value)
        except ValueError:
            continue
        if int(kind) in HEAT and -30 < t < 150 and t != 0:
            out[int(kind)] = max(t, out.get(int(kind), -99.0))
    return level, out


# Android's crash box. SYSTEM_LAST_KMSG isn't here: Android files it after every ordinary restart too.
CRASH_KINDS = (
    ("restarts", ("SYSTEM_RESTART",)),
    ("system", ("system_server_crash", "system_server_watchdog", "system_server_native_crash")),
    ("native", ("SYSTEM_TOMBSTONE",)),
    ("apps", ("data_app_crash", "system_app_crash", "data_app_native_crash", "system_app_native_crash")),
    ("hung", ("data_app_anr", "system_app_anr", "system_server_anr")),
)


def parse_crashes(text: str, today: datetime) -> tuple[dict[str, int], int] | None:
    """({kind: how many}, days they cover), or None when the phone doesn't say."""
    entries = re.findall(r"^(\d{4}-\d\d-\d\d) [\d:]{8} (\w+)\s*$", text, re.M)
    if not entries:
        return None
    count = dict.fromkeys((k for k, _ in CRASH_KINDS), 0)
    for _, tag in entries:
        for kind, tags in CRASH_KINDS:
            count[kind] += tag in tags
    try:
        days = (today - datetime.fromisoformat(min(d for d, _ in entries))).days
    except ValueError:
        days = 1
    return count, max(1, days)


def restart_reason(props: dict[str, str]) -> tuple[str, bool]:
    """Why the phone last restarted, and whether that was a crash. Android's own words (bootstat): the first is the
    kind of restart, the rest more about it."""
    reason = (props.get("sys.boot.reason") or props.get("ro.boot.bootreason") or "").strip().lower()
    reason = re.sub(r"[^\w,.\- ]", "", reason)[:60]
    crash = bool(re.search(r"panic|watchdog|(?<![a-z])wdt|thermal|undervoltage", reason))
    return reason.replace(",", ", "), crash


def parse_cpu(text: str) -> str:
    """'2 x 4.32 GHz + 6 x 3.53 GHz'"""
    speeds: dict[int, int] = {}
    for khz in re.findall(r"/cpuinfo_max_freq:(\d{5,8})\s*$", text, re.M):
        speeds[int(khz)] = speeds.get(int(khz), 0) + 1
    return " + ".join(f"{n} x {khz / 1e6:.2f} GHz" for khz, n in sorted(speeds.items(), reverse=True))


def parse_screen(text: str) -> str:
    size = (re.search(r"Override size: (\d+)x(\d+)", text) or re.search(r"Physical size: (\d+)x(\d+)", text))
    rates = [float(f) for f in re.findall(r"fps=(\d+(?:\.\d+)?)", text)]
    out = [f"{size[1]} x {size[2]}"] if size else []
    if rates and max(rates) < 1000:
        out.append(tr("up to") + f" {max(rates):.0f} Hz")
    return ", ".join(out)


SENSORS = {"accelerometer": "accelerometer", "gyroscope": "gyroscope", "magnetic_field": "compass", "light": "light",
           "proximity": "proximity"}
EVERY_PHONE_HAS = ("accelerometer", "light", "proximity")


def parse_wear(hal: dict[str, int], sysfs: dict[str, str]) -> tuple[int, int]:
    """(tenths of the storage's life used, end-of-life state), 0 = not said. JEDEC: 1 = up to 10 % ... 11 = past it."""
    def hexed(name: str) -> int:
        m = re.fullmatch(r"0x([0-9a-fA-F]{1,2})", sysfs.get(name, ""))
        return int(m[1], 16) if m else 0

    used = max(hal.get("lifetimeA", 0), hal.get("lifetimeB", 0), hexed("life_time_estimation_a"),
               hexed("life_time_estimation_b"))
    end = max(hal.get("eol", 0), hexed("eol_info"))
    return (used if used <= 11 else 0), (end if end <= 3 else 0)


# --- the report ---------------------------------------------------------------------


Progress = Callable[[str, int, int], None]


def read(session, progress: Progress | None = None, cancel: Callable[[], bool] | None = None,
         now: datetime | None = None) -> PhoneReport:
    """`session`: a phone in Android (rooted or not)."""
    from opx import plan as pn

    props, rooted = session.props, session.access.usable
    if pn.is_recovery(props):
        raise ReportError(tr("Start the phone in Android first, with USB debugging on: a recovery doesn't know most of "
                             "this."))
    now = now or datetime.now()
    plain = RemoteShell(session.adb)  # a shell of its own: root is only asked for what needs it
    steps = [tr("Battery"), tr("Temperatures"), tr("Storage and memory"), tr("Crashes"), tr("Sensors and cameras"),
             tr("Network and security")]
    at = [0]

    def step() -> None:
        if cancel is not None and cancel():
            raise Cancelled(tr("Stopped."))
        if progress is not None:
            progress(steps[at[0]], at[0], len(steps))
        at[0] += 1

    def ask(cmd: str, timeout: float = 20, root: bool = False) -> str:
        # grep says "failed" when one of several files is missing: what it printed still counts
        return (session.shell if root else plain).shell(cmd, timeout=timeout).stdout

    model = props.get("ro.product.model", "") or tr("phone")
    rep = PhoneReport(" ".join(x for x in (model, phoneinfo.os_name(props)) if x), now, rooted)

    step()
    raw = ask(STATUS["battery"])
    battery = phoneinfo.parse_battery(raw)
    if battery == phoneinfo.Battery() and not ask("id -u").strip():
        raise ReportError(tr("The phone stopped answering. Check the cable and try again."))
    hal = fields(ask(REPORT["health"]))
    gauge = files(ask(REPORT["gauge"]))
    if rooted:
        gauge = {**files(ask(REPORT_ROOT["gauge"], root=True)), **gauge}
    learned = ask(REPORT["learned"], timeout=60)
    oplus = bool(props.get("ro.build.version.oplusrom"))
    meter = read_meter(gauge, hal, learned, oplus)
    _battery(rep, raw, battery, meter, learned, gauge)

    step()
    _heat(rep, battery, *parse_thermal(ask(REPORT["thermal"])))

    step()
    wear = parse_wear(hal, files(ask(REPORT_ROOT["storage"], root=True)) if rooted else {})
    _storage(rep, phoneinfo.parse_storage(ask(STATUS["storage"])), wear)
    _memory(rep, phoneinfo.parse_memory(ask(STATUS["memory"])), ask(REPORT["swap"]))

    step()
    m = re.match(r"\s*(\d+)", ask(STATUS["uptime"]))
    dumps = [n for n in session.shell.list_pstore() if n.startswith("dmesg-")] if rooted else []
    _stability(rep, props, int(m[1]) if m else None, parse_crashes(ask(REPORT["crashes"], timeout=30), now), dumps)

    step()
    _hardware(rep, props, ask(REPORT["cpu"]), ask(REPORT["screen"], timeout=30), ask(REPORT["sensors"], timeout=30),
              ask(REPORT["cameras"], timeout=30))

    step()
    _network(rep, props, phoneinfo.mobile_text(ask("getprop gsm.operator.alpha"), ask("getprop gsm.network.type")),
             *phoneinfo.parse_wifi(ask(STATUS["wifi"])))
    _region(rep, props, session.serial)
    _software(rep, session, ask("uname -r").strip(), ask(REPORT["selinux"]).strip(), now)
    rep.sections = [s for s in rep.sections if s.rows]
    if progress is not None:
        progress("", len(steps), len(steps))
    return rep


ANDROID_HEALTH = {2: ("good", GOOD), 3: ("overheated", BAD), 4: ("dead", BAD), 5: ("over voltage", BAD),
                  6: ("failure", BAD), 7: ("too cold", WATCH), 8: ("fair", WATCH)}


def _battery(rep: PhoneReport, raw: str, b: phoneinfo.Battery, m: Meter, learned: str, gauge: dict[str, str]) -> None:
    s = Section("battery", tr("Battery"))
    rep.sections.append(s)
    if m.health is not None:
        tone = GOOD if m.health >= WORN else WATCH if m.health >= WORN_OUT else BAD
        if m.estimate and tone == BAD:
            tone = WATCH  # an estimate isn't enough to call a battery worn out
        value = ("~" if m.estimate else "") + f"{m.health:.0f}%"
        note = m.source
        if tone != GOOD:
            note += ". " + (tr("It runs clearly shorter than when it was new.") if tone == WATCH
                            else tr("Think about a new battery."))
        s.add(tr("Battery health"), value, tone, note)
        rep.cards.append(Card("health", "battery", tr("Battery health"), value, "", tone))
    elif not rep.rooted:
        rep.needs_root.append(tr("battery health"))
    else:
        rep.silent.append(tr("battery health"))
    if m.cycles is not None:
        s.add(tr("Charge cycles"), str(m.cycles), INFO, tr("one cycle = 100% used and charged again, in any steps"))
        rep.cards.append(Card("cycles", "recovery", tr("Charge cycles"), str(m.cycles)))
    elif not rep.rooted:
        rep.needs_root.append(tr("charge cycles"))
    else:
        rep.silent.append(tr("charge cycles"))
    if m.full and m.design:
        s.add(tr("Full charge now"), f"{m.full} mAh", INFO, tr("new:") + f" {m.design} mAh")
    if m.learned and not m.estimate:
        s.add(tr("Measured by Android"), f"~{m.learned} mAh", INFO, tr("estimated from your last charges"))
    code = re.search(r"^\s*health: (\d+)\s*$", raw, re.M)
    if code and int(code[1]) in ANDROID_HEALTH:
        word, tone = ANDROID_HEALTH[int(code[1])]
        s.add(tr("State"), tr(word), tone)
    if b.level is not None:
        state = tr("full") if b.full else tr("charging") if b.charging else tr("not charging")
        s.add(tr("Charge"), f"{b.level}%", INFO, state)
    if b.temperature is not None:
        t = b.temperature
        tone = BAD if t >= phoneinfo.HOT else WATCH if t >= phoneinfo.WARM else GOOD
        note = tr("Let it cool down before you charge or flash.") if tone != GOOD else ""
        s.add(tr("Battery temperature"), f"{t:.1f} °C", tone, note)
        rep.cards.append(Card("temperature", "heat", tr("Battery temperature"), f"{t:.0f} °C", "", tone))
    power = [f"{m.voltage:.2f} V"] if m.voltage else []
    power += [f"{m.current} mA"] if m.current else []
    s.add(tr("Right now"), ", ".join(power))
    s.add(tr("Made"), m.made)
    s.add(tr("First used"), m.first_used)
    if m.genuine is not None:
        s.add(tr("Genuine battery"), tr("yes") if m.genuine else tr("not confirmed"), GOOD if m.genuine else WATCH,
              "" if m.genuine else tr("The phone's own check says no: it may be a replacement from another maker."))
    if m.deep:
        s.add(tr("Deep discharges"), str(m.deep), INFO, tr("times it was run down completely"))
    s.add(tr("Cell type"), m.kind)
    used = re.search(r"Time on battery: ((?:\d+[dhms]\s)+)", learned)
    lit = re.search(r"Screen on: ((?:\d+[dhms]\s)+)", learned)
    if used:
        s.add(tr("Since the last full charge"), _short(used[1]),
              INFO, tr("screen on:") + f" {_short(lit[1])}" if lit else "")


def _short(duration: str) -> str:
    """'8h 22m 5s ' -> '8 h 22 m'"""
    return " ".join(f"{n} {u}" for n, u in re.findall(r"(\d+)([dhms])\b", duration)[:2])


def _heat(rep: PhoneReport, b: phoneinfo.Battery, level: int | None, temps: dict[int, float]) -> None:
    s = Section("heat", tr("Temperatures"))
    rep.sections.append(s)
    if level is not None:
        tone = GOOD if level <= 1 else WATCH if level == 2 else BAD
        s.add(tr("Slowed down by heat"), tr(THROTTLING[level]), tone,
              "" if tone == GOOD else tr("Android is holding the phone back until it cools down."))
    for kind, name in HEAT.items():
        if kind in temps and not (kind == 2 and b.temperature is not None):  # the battery has its own row
            s.add(tr(name)[:1].upper() + tr(name)[1:], f"{temps[kind]:.0f} °C")
    if not s.rows:
        rep.silent.append(tr("temperatures"))


def _storage(rep: PhoneReport, room: tuple[int, int] | None, wear: tuple[int, int]) -> None:
    s = Section("storage", tr("Storage and memory"))
    rep.sections.append(s)
    used, end = wear
    if used:
        tone = BAD if used > 10 or end == 3 else WATCH if used > 8 or end == 2 else GOOD
        value = tr("past its rated life") if used > 10 else f"{used * 10 - 10}-{used * 10}%"
        s.add(tr("Storage wear"), value, tone, tr("of its rated writes used") if tone == GOOD
              else tr("The storage chip is near its end: back up what matters."))
        rep.cards.append(Card("wear", "storage", tr("Storage wear"), value, "", tone))
    elif not rep.rooted:
        rep.needs_root.append(tr("storage wear"))
    else:
        rep.silent.append(tr("storage wear"))
    if room is not None:
        free, total = room
        share = free * 100 / total
        tone = WATCH if share < LOW_SPACE else GOOD
        s.add(tr("Free storage"), phoneinfo.size(free), tone, tr("of") + f" {phoneinfo.size(total)}"
              + (". " + tr("Nearly full: Android gets slow and updates fail.") if tone == WATCH else ""))
        rep.cards.append(Card("room", "folder", tr("Free storage"), phoneinfo.size(free),
                              tr("of") + f" {phoneinfo.size(total)}", tone if tone == WATCH else INFO))


def _memory(rep: PhoneReport, room: tuple[int, int] | None, swap: str) -> None:
    s = rep.sections[-1]
    if room is not None:
        s.add(tr("Free memory"), phoneinfo.size(room[0]), INFO, tr("of") + f" {phoneinfo.size(room[1])}")
    kb = {k: int(v) * 1024 for k, v in re.findall(r"^Swap(Total|Free):\s+(\d+) kB", swap, re.M)}
    if kb.get("Total") and "Free" in kb:
        s.add(tr("Extended memory in use"), phoneinfo.size(max(0, kb["Total"] - kb["Free"])), INFO,
              tr("of") + f" {phoneinfo.size(kb['Total'])}")


def own_count(props: dict[str, str]) -> tuple[str, str]:
    """ColorOS / OxygenOS keep count of restarts they call abnormal: ("34 (30 with a crash dump)", the last crash)."""
    text = ""
    m = re.fullmatch(r"total_(\d+)_dump_(\d+)_pmic_(\d+)", props.get("persist.sys.oplus.total_abnormalreboot_count", ""))
    if m and int(m[1]):
        text = m[1] + (f" ({m[2]} " + tr("with a crash dump") + ")" if int(m[2]) else "")
    last = re.fullmatch(r"(20\d\d-\d\d-\d\d \d\d:\d\d)(?::\d\d)?:([\w .,-]{3,60})",
                        props.get("persist.sys.system.abnormalboot", ""))
    return text, f"{last[1]}, {last[2]}" if last else ""


def _stability(rep: PhoneReport, props: dict[str, str], uptime: int | None, crashes, dumps: list[str]) -> None:
    s = Section("stability", tr("Crashes and restarts"))
    rep.sections.append(s)
    if uptime is not None:
        s.add(tr("Running for"), phoneinfo.duration(uptime))
    reason, crashed = restart_reason(props)
    if reason:
        s.add(tr("Last restart"), reason, WATCH if crashed else INFO,
              tr("It didn't restart on its own will. Diagnostics > Save phone logs has more.") if crashed else "")
    if dumps:
        s.add(tr("Kernel crash log"), tr("found"), WATCH, tr("From an earlier crash. Diagnostics > Save phone logs "
                                                             "saves it and looks for known causes."))
    count, last = own_count(props)
    s.add(tr("Abnormal restarts, counted by the phone"), count, INFO,
          tr("Its own counter, which only grows. Restarts from root tools and test kernels can count too."))
    s.add(tr("Last crash of Android itself"), last, INFO, tr("as the phone noted it"))
    if crashes is None:
        rep.silent.append(tr("crashes"))
        return
    count, days = crashes
    over = tr("in the last") + f" {days} " + (tr("day") if days == 1 else tr("days"))
    system = max(count["restarts"], count["system"])  # a crash of the system server is followed by its restart
    s.add(tr("Android restarted itself"), str(system), WATCH if system else GOOD,
          over + (". " + tr("Root managers do that too, when a module is applied without a full restart.")
                  if system else ""))
    s.add(tr("App crashes"), str(count["apps"]), INFO, over)
    s.add(tr("Apps that stopped answering"), str(count["hung"]), INFO, over)
    if count["native"]:
        s.add(tr("Crashes in system programs"), str(count["native"]), INFO, over)
    total = system + count["apps"] + count["hung"] + count["native"]
    rep.cards.append(Card("crashes", "diag", tr("Crashes"), str(total), over, WATCH if system else INFO))


def _hardware(rep: PhoneReport, props: dict[str, str], cpu: str, screen: str, sensors: str, cameras: str) -> None:
    s = Section("hardware", tr("Hardware"))
    rep.sections.append(s)
    s.add(tr("Chip"), phoneinfo.chip(props))
    s.add(tr("Processor cores"), parse_cpu(cpu))
    s.add(tr("Screen"), parse_screen(screen))
    m = re.search(r"Number of camera devices: (\d+)", cameras)
    if m:
        n = int(m[1])
        s.add(tr("Cameras Android sees"), str(n), GOOD if n else BAD,
              "" if n else tr("No camera answers: a restart may bring them back."))
    kinds = set(re.findall(r"android\.sensor\.(\w+)", sensors))
    if kinds:
        there = [tr(name) for key, name in SENSORS.items() if key in kinds]
        gone = [tr(SENSORS[key]) for key in EVERY_PHONE_HAS if key not in kinds]
        s.add(tr("Sensors"), ", ".join(there) or "-", WATCH if gone else GOOD,
              tr("not found:") + f" {', '.join(gone)}" if gone else "")


def _network(rep: PhoneReport, props: dict[str, str], mobile: str, wifi: str, signal: int | None) -> None:
    s = Section("network", tr("Network"))
    rep.sections.append(s)
    s.add(tr("Mobile network"), mobile or tr("none"))
    sims = [x.strip() for x in props.get("gsm.sim.state", "").split(",") if x.strip()]
    s.add(tr("SIM"), ", ".join(x.lower().replace("_", " ") for x in sims))
    words = {"connected": tr("connected"), "on": tr("not connected"), "off": tr("off")}
    s.add(tr("Wi-Fi"), words.get(wifi, ""), INFO, f"{signal} dBm" if signal is not None else "")
    s.add(tr("Modem"), phoneinfo.modem(props))


REGION_CODE = "*#*#3932433284#*#*"  # OPPO's own page about its region lock, typed on the phone


def region_settings(props: dict[str, str]) -> dict[str, str]:
    """Everything Android's settings say about the region lock, by its name after "radio.": {'globalregionlock': '0,0'}."""
    out = {}
    for key, value in sorted(props.items()):
        if re.search(r"region_?lock", key, re.I) and value.strip():
            out[key.rsplit("radio.", 1)[-1]] = value.strip()[:60]
    return out


def _region(rep: PhoneReport, props: dict[str, str], serial: str) -> None:
    """OPPO's lock of China hardware to China. Its state is in the modem, and Android hands it out only to its own
    parts: so what the phone's settings say, and where the owner sees the rest."""
    from opx import hardware, modemhold

    found = region_settings(props)
    if not found and not props.get("ro.build.version.oplusrom"):
        return
    s = Section("region", tr("Region lock"))
    rep.sections.append(s)
    code = hardware.get(serial)
    model = props.get("ro.product.model", "")
    china = code == "cn" or (not code and hardware.model_hint(model) == "cn")
    s.add(tr("Phone hardware"), hardware.label(code) if code else tr("China") if china else tr("not set"), INFO,
          tr("China hardware can have the lock, also after it was converted to Global.") if china
          else "" if code else tr("Choose it on the Phone page: a converted phone reports its new model."))
    on = props.get("ro.oplus.radio.global_regionlock.enabled", "").lower()
    s.add(tr("This firmware checks the region"), {"true": tr("yes"), "1": tr("yes"), "false": tr("no"), "0": tr("no")}.get(
        on, tr("it doesn't say")), INFO, "" if on else tr("Global builds don't have this setting. That says nothing about "
                                                         "the lock in the modem."))
    for key, value in found.items():
        if not key.endswith("global_regionlock.enabled"):
            s.add(key, value, INFO, tr("a setting of the phone, as it is"))
    kept = modemhold.kept(serial)
    if kept:
        s.add(tr("Modem kept"), kept, INFO, tr("OPxFlasher left this older modem in place"))
    s.add(tr("The lock's own state"), tr("on the phone, type") + f" {REGION_CODE}", INFO,
          tr("Look at \"state\": 1 or 3 = locked. 0, 2, 4 or 5 = unlocked. -1 = not active; a SIM from a country on "
             "the list can switch it on."))


def _software(rep: PhoneReport, session, kernel: str, selinux: str, now: datetime) -> None:
    props = session.props
    s = Section("software", tr("Software and security"))
    rep.sections.append(s)
    s.add(tr("Android"), props.get("ro.build.version.release", ""))
    s.add(tr("Build"), props.get("ro.build.display.id", ""))
    patch = day(props.get("ro.build.version.security_patch"))
    if patch:
        old = (now - datetime.fromisoformat(patch)).days > OLD_PATCH
        s.add(tr("Security patch"), patch, WATCH if old else GOOD,
              tr("More than half a year old: check for an update.") if old else "")
    s.add(tr("Kernel"), kernel)
    s.add(tr("Bootloader"), lockstate.label(session.lock_state, props, rep.rooted))
    s.add(tr("Root access"), tr("yes") if rep.rooted else tr("no"))
    if selinux in ("Enforcing", "Permissive"):
        s.add("SELinux", selinux.lower(), GOOD if selinux == "Enforcing" else WATCH,
              "" if selinux == "Enforcing" else tr("Android's app isolation is switched off."))
    if props.get("ro.crypto.state") in ("encrypted", "unencrypted"):
        on = props["ro.crypto.state"] == "encrypted"
        s.add(tr("Data encrypted"), tr("yes") if on else tr("no"), GOOD if on else WATCH)


# --- saving ---------------------------------------------------------------------------


_CSS = """
:root{color-scheme:light dark;--bg:#f5f5f7;--card:#fff;--line:#dfdfe4;--text:#1d1d1f;--muted:#66666d;--good:#1a7f37;
--warn:#8a5a00;--bad:#c0241c}
@media (prefers-color-scheme:dark){:root{--bg:#1c1c1f;--card:#28282c;--line:#38383d;--text:#f4f4f6;--muted:#a0a0a8;
--good:#4cd471;--warn:#f5c04a;--bad:#ff7a72}}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 Inter,"Segoe UI",system-ui,sans-serif}
main{max-width:1000px;margin:auto;padding:28px 20px 40px}h1{font-size:26px;margin:0}h2{font-size:15px;margin:0 0 6px}
p{margin:4px 0}.muted{color:var(--muted)}.good{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.verdict{font-weight:600;font-size:17px;margin:14px 0 18px}
.cards{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(140px,1fr))}
.parts{columns:2 400px;column-gap:12px;margin:12px 0 18px}.parts .box{break-inside:avoid;margin-bottom:12px}
.box{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
.big{font-size:24px;font-weight:650}dl{margin:0;display:grid;grid-template-columns:minmax(110px,2fr) 3fr;gap:7px 14px}
dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}dd small{color:var(--muted);display:block}
@media print{body{background:#fff}}
"""


def to_html(rep: PhoneReport) -> str:
    """One file that opens in any browser and prints well."""
    from opx import __version__

    e = html.escape

    def row(r: Row) -> str:
        note = f"<small>{e(r.note)}</small>" if r.note else ""
        return f'<dt>{e(r.name)}</dt><dd><span class="{r.tone}">{e(r.value)}</span>{note}</dd>'

    cards = "".join(f'<div class="box"><div class="big {c.tone}">{e(c.value)}</div><div class="muted">{e(c.name)}'
                    f'{" " + e(c.more) if c.more else ""}</div></div>' for c in rep.cards)
    parts = "".join(f'<section class="box"><h2>{e(s.title)}</h2><dl>{"".join(map(row, s.rows))}</dl></section>'
                    for s in rep.sections)
    how = tr("with root") if rep.rooted else tr("without root")
    return (f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<title>{e(tr('Phone report'))}: {e(rep.title)}</title><style>{_CSS}</style></head><body><main>"
            f'<h1>{e(rep.title)}</h1><p class="muted">{e(tr("Phone report"))}, {rep.when:%Y-%m-%d %H:%M}, {e(how)}</p>'
            f'<p class="verdict {rep.tone}">{e(rep.verdict)}</p><div class="cards">{cards}</div>'
            f'<div class="parts">{parts}</div>' + "".join(f'<p class="muted">{e(t)}</p>' for t in rep.footnotes())
            + f'<p class="muted">OPxFlasher {e(__version__)} by Ox1d3x3</p></main></body></html>\n')


def save(rep: PhoneReport, path) -> None:
    from pathlib import Path

    from opx import safefile

    path = Path(path)
    page = path.suffix.lower() in (".html", ".htm")
    safefile.write_text(path, to_html(rep) if page else "\n".join(rep.lines()) + "\n")


def file_name(rep: PhoneReport) -> str:
    return re.sub(r"[^\w.]+", "-", f"phone-report-{rep.title}-{rep.when:%Y-%m-%d}").strip("-")
