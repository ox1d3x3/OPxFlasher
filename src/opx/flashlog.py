"""What OPxFlasher itself wrote to each phone last: the SHA-256 of every image of the newest complete ROM flash, and
what was changed after it. Kept in the settings, per phone. Used by the lock check (lockcheck.py).

Every way of writing to the phone goes through here. A ROM flash replaces the record, and until it's complete there is
only "unfinished". Any other write is added to it before it starts. One whose result isn't known here (a recovery's
own installer) removes it. The hashes are those of the files that were written, not what a ROM says about itself."""

from __future__ import annotations

import time

from opx import settings

KEY = "flashed"


def rom_hashes(rom) -> dict[str, str]:
    """{partition: SHA-256} a full OTA's payload records."""
    return {p.name: p.sha256.hex() for p in rom.payload.partitions if p.sha256} if rom.payload is not None else {}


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


def began(serial: str | None, plan, resumed: bool = False) -> None:
    """A write starts. A ROM flash: the phone is in between until it's finished. Anything else: those partitions
    aren't the ROM's any more, whether it succeeds or not."""
    if not serial:
        forget_all()
        return
    other = {s.partition for s in plan.steps if s.partition and s.source != "rom"}
    rec = get(serial)
    if any(s.partition and s.source == "rom" for s in plan.steps):
        # what was written between a stopped flash and its resuming isn't undone by the steps that were done before
        before = rec.get("changed", []) if resumed and rec else []
        _put(serial, {"unfinished": True, "changed": sorted({*before})})
    elif rec is not None and other:
        _put(serial, {**rec, "changed": sorted({*rec.get("changed", []), *other})})


def finished(serial: str | None, plan, rom, written: dict[str, str]) -> None:
    """A ROM flash is complete: remember it. `written`: SHA-256 of each image file it wrote ({} when not known)."""
    if not serial or rom is None:
        return
    done = [s for s in plan.steps if s.status == "done" and s.partition]
    images = {s.partition: written[s.partition] for s in done if s.source == "rom" and s.partition in written}
    if not images:
        if any(s.source == "rom" for s in done):
            forget(serial)  # loose images or a backup: nothing to compare with later
        return
    other = {s.partition for s in done if s.source != "rom"}
    before = (get(serial) or {}).get("changed", [])
    _put(serial, {
        "rom": rom.path.name, "version": rom.metadata.get("post-display-id", ""),
        "stamp": rom.metadata.get("post-timestamp", ""), "when": int(time.time()), "images": images,
        "changed": sorted({*before, *other}),
    })
