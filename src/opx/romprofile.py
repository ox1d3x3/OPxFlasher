"""Saved download settings: what to build from an official ROM, for which hardware, what stays on the phone, where it goes.

A profile has a name and can belong to phones (by serial), so the next update of a phone starts with what its owner
chose last time. One JSON file next to the app's settings, on this PC only; it never goes into an exported log.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from opx import safefile, settings

NAME_MAX = 40
_lock = threading.Lock()


@dataclass
class RomProfile:
    make_folder: bool = True
    make_zip: bool = False
    hardware: str = ""  # "cn" / "global": what the ROM is built for
    keep_recovery: bool = False
    keep_logo: bool = False
    folder: str = ""  # where ROMs are saved


def path() -> Path:
    return settings.path().with_name("rom-profiles.json")


def _load() -> dict:
    try:
        data = json.loads(path().read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {k: data[k] if isinstance(data.get(k), dict) else {} for k in ("profiles", "phones")}


def _store(data: dict) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
    safefile.move(tmp, p)


def clean_name(name: str) -> str:
    return " ".join(name.split())[:NAME_MAX]


def names() -> list[str]:
    return sorted(_load()["profiles"], key=str.casefold)


def get(name: str) -> RomProfile | None:
    raw = _load()["profiles"].get(name)
    if not isinstance(raw, dict):
        return None
    out = RomProfile()  # the file can be edited by hand: only what makes sense is taken
    for key, default in asdict(out).items():
        if type(raw.get(key)) is type(default):
            setattr(out, key, raw[key])
    if out.hardware not in ("", "cn", "global"):
        out.hardware = ""
    return out


def for_phone(serial: str) -> tuple[str, RomProfile | None]:
    name = _load()["phones"].get(serial, "") if serial else ""
    prof = get(name) if isinstance(name, str) else None
    return (name, prof) if prof is not None else ("", None)


def save(name: str, profile: RomProfile, serial: str = "") -> None:
    name = clean_name(name)
    if not name:
        raise ValueError("A profile needs a name.")
    with _lock:
        data = _load()
        data["profiles"][name] = asdict(profile)
        if serial:
            data["phones"][serial] = name
        _store(data)


def delete(name: str) -> None:
    with _lock:
        data = _load()
        data["profiles"].pop(name, None)
        data["phones"] = {s: n for s, n in data["phones"].items() if n != name}
        _store(data)
