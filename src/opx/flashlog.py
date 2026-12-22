"""What OPxFlasher itself wrote to each phone last: the SHA-256 of every image of the newest complete ROM flash, and
what was changed after it. Kept in the settings, per phone. Used by the lock check (lockcheck.py).

Every way of writing to the phone goes through here: a write that isn't a ROM flash is added to the record, one whose
result isn't known here (a recovery's own installer) removes it. A record never says more than what was written."""

from __future__ import annotations

import time

from opx import settings

KEY = "flashed"


def rom_hashes(rom) -> dict[str, str]:
    """{image: SHA-256} the ROM itself records ({} for the ones it has none for)."""
    if rom is None:
        return {}
    if rom.payload is not None:
        return {p.name: p.sha256.hex() for p in rom.payload.partitions if p.sha256}
    return {i.name: i.sha256 for i in rom.images if getattr(i, "sha256", "")}


def _all() -> dict:
    data = settings.get(KEY, {})
    return dict(data) if isinstance(data, dict) else {}


def get(serial: str | None) -> dict | None:
    rec = _all().get(serial or "")
    return rec if isinstance(rec, dict) else None


def _put(serial: str, rec: dict | None) -> None:
    data = _all()
    if rec is None:
        if data.pop(serial, None) is None:
            return
    else:
        data[serial] = rec
    settings.put(KEY, data)


def serial_of(props: dict[str, str], fallback: str = "") -> str:
    """The phone's own serial: over Wi-Fi adb calls it by its address instead."""
    return props.get("ro.serialno", "").strip() or fallback


def forget(serial: str) -> None:
    _put(serial, None)


def forget_all() -> None:
    """Something is written outside a flash, or to a phone that can't be told apart: no record can be trusted, and
    losing one only means the lock check says that it can't tell."""
    if settings.get(KEY):
        settings.put(KEY, {})


def began(serial: str | None) -> None:
    """A write starts: until it's finished, the record isn't worth anything."""
    if serial:
        _put(serial, {**(get(serial) or {}), "unfinished": True})
    else:
        forget_all()


def changed(serial: str | None, partitions) -> None:
    """These partitions were written by something other than a ROM flash."""
    rec = get(serial)
    if rec is not None:
        rec["changed"] = sorted({*rec.get("changed", []), *partitions})
        rec.pop("unfinished", None)
        _put(serial, rec)


def finished(serial: str | None, plan, rom) -> None:
    """A flash is complete: remember the ROM's images it wrote, or add what it changed to the ROM before it."""
    if not serial:
        return
    done = [s for s in plan.steps if s.status == "done" and s.partition]
    from_rom = {s.partition for s in done if s.source == "rom" and s.kind not in ("wipe",)}
    other = {s.partition for s in done if s.source != "rom"}
    hashes = rom_hashes(rom)
    if not from_rom or not hashes:
        if from_rom:
            forget(serial)  # a ROM without hashes, or a backup: nothing to compare with later
        elif other:
            rec = get(serial)
            if rec is not None and "images" not in rec:
                forget(serial)
            else:
                changed(serial, other)
        else:
            rec = get(serial)
            if rec is not None:
                rec.pop("unfinished", None)
                _put(serial, rec if "images" in rec else None)
        return
    if "super" in from_rom:
        from_rom |= {i.name for i in rom.images if i.logical}
    _put(serial, {
        "rom": rom.path.name, "version": rom.metadata.get("post-display-id", ""), "patch": rom.security_patch,
        "when": int(time.time()), "images": {n: h for n, h in hashes.items() if n in from_rom},
        "changed": sorted(other),
    })
