"""The debloat lists: OP Debloater's (github.com/ox1d3x3/op-debloat), one for China builds and one for Global builds.

The files in src/opx/debloat are copies (scripts/update_debloat.py). Each line says what an app is, how careful to be
with it (safe, caution, expert) and which lists it's in. Apps in no list are described only: removing them breaks
something. protected.txt names what is never removed on any phone.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "debloat"
ROMS = {"cn": "ColorOS (China)", "glo": "OxygenOS / ColorOS (Global, EU, India, NA)"}
FILES = {"cn": ("catalog-cn.tsv", "china-apps.tsv"), "glo": ("catalog-glo.tsv",)}
OUR_LISTS = {("cn", "cnpre"): ("China apps", "Douyin, Weibo, JD, Baidu and other apps China ROMs come with.")}


@dataclass(frozen=True)
class Entry:
    package: str
    risk: str  # safe, caution, expert
    category: str
    lists: frozenset[str]
    name: str
    what: str

    @property
    def careful(self) -> bool:
        return self.risk != "safe"


@dataclass(frozen=True)
class BuiltinList:
    rom: str
    id: str
    title: str
    about: str
    entries: tuple[Entry, ...]

    @property
    def packages(self) -> list[str]:
        return [e.package for e in self.entries]


def rom_of(props: dict[str, str]) -> str:
    """Which lists fit the installed system, not the hardware (a converted phone gets the Global ones). The same
    order as OP Debloater's detect_rom."""
    area = props.get("ro.oplus.image.system_ext.area", "")
    if area:
        return "cn" if area == "domestic" else "glo"
    build = props.get("ro.build.display.id", "")
    if "(CN" in build or "(EX" in build:
        return "cn" if "(CN" in build else "glo"
    keys = ("ro.vendor.oplus.regionmark", "ro.oplus.regionmark", "persist.sys.oplus.region", "ro.oplus.pipeline.region")
    return "cn" if next((props[k] for k in keys if props.get(k)), "").upper() == "CN" else "glo"


def _lines(name: str):
    for raw in (DATA / name).read_text("utf-8").splitlines():
        if raw.strip() and not raw.startswith("#"):
            yield raw


@lru_cache(maxsize=4)
def entries(rom: str) -> dict[str, Entry]:
    """package -> Entry for "cn" or "glo"."""
    out: dict[str, Entry] = {}
    for file in FILES[rom]:
        for raw in _lines(file):
            package, risk, category, lists, name, what = (f.strip() for f in raw.split("|"))
            known = out.get(package)
            wanted = frozenset(lists.split(",")) - {"-"}
            out[package] = Entry(package, known.risk, known.category, known.lists | wanted, known.name, known.what
                                 ) if known else Entry(package, risk, category, wanted, name, what)
    return out


@lru_cache(maxsize=1)
def protected() -> tuple[str, ...]:
    return tuple(line.strip() for line in _lines("protected.txt"))


@lru_cache(maxsize=1)
def _protected_re() -> re.Pattern:
    return re.compile("|".join(fnmatch.translate(p) for p in protected()))


def is_protected(package: str) -> bool:
    return bool(_protected_re().match(package))


@lru_cache(maxsize=4)
def builtin(rom: str) -> tuple[BuiltinList, ...]:
    """The lists for "cn" or "glo", from careful to thorough."""
    titles = {}
    for raw in _lines("profiles.conf"):
        where, lid, title, about = raw.split("|")
        if where == rom:
            titles[lid] = (title, about)
    titles.update({lid: text for (where, lid), text in OUR_LISTS.items() if where == rom})
    apps = sorted(entries(rom).values(), key=lambda e: (e.careful, e.category, e.name))
    return tuple(BuiltinList(rom, lid, title, about, tuple(e for e in apps if lid in e.lists))
                 for lid, (title, about) in titles.items())


def version() -> str:
    return (DATA / "VERSION.txt").read_text("utf-8").strip()
