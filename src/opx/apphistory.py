"""What was removed and put back on this phone, when, and by whom: the app's window, the command line or an AI.

An AI works through its own OPxFlasher process, so nothing it does is in the window's log. Every process adds its
lines to one file per phone on this PC; Export log puts it into the zip. Apps the owner installed are never named there.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from opx import safefile

MAX_BYTES = 400_000  # some thousand lines; then the older half goes
OWN = "<an app the owner installed>"
WORDS = {"removed": "removed", "restored": "put back", "failed": "FAILED", "sent": "list sent to OP Debloater"}


def file_for(serial: str) -> Path:
    from opx import apps

    f = apps._undo_file(serial)
    return f.with_name(f.stem + ".history.jsonl")


def note(serial: str, what: str, package: str = "", detail: str = "", by: str = "", own: bool = False) -> None:
    """One line. Never the reason a removal or a restore fails."""
    entry = {"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "what": what, "package": package,
             "detail": detail[:300], "by": by, **({"own": True} if own else {})}
    try:
        f = file_for(serial)
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists() and f.stat().st_size > MAX_BYTES:
            lines = f.read_text("utf-8", "replace").splitlines()
            safefile.write_text(f, "\n".join(lines[len(lines) // 2:]) + "\n")
        with f.open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def read(serial: str) -> list[dict]:
    try:
        lines = file_for(serial).read_text("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:  # cut off by a power cut
            continue
        if isinstance(entry, dict) and isinstance(entry.get("when"), str):
            out.append(entry)
    return out


def own_apps(serial: str) -> list[str]:
    return sorted({str(e.get("package")) for e in read(serial) if e.get("own") and e.get("package")}, key=len, reverse=True)


def hide(text: str, own: list[str]) -> str:
    """Without the names of the owner's own apps, wherever they turn up."""
    for name in own:
        text = re.sub(rf"(?<![\w.]){re.escape(name)}(?![\w]|\.\w)", OWN, text)
    return text


def _time(iso: str) -> str:
    return iso[:19].replace("T", " ")


def report(serial: str, back: list[str] | None = None) -> str:
    """The history as text ("" = nothing was ever removed with OPxFlasher). `back`: what the phone says is active
    again (None: it couldn't be asked)."""
    from opx import advice
    from opx import apps as ap

    if not serial:
        return ""
    entries, gone = read(serial), ap.removed_by_us(serial)
    start = entries[0]["when"] if entries else "9"
    earlier = [r for r in ap.runs(serial) if str(r.get("when", "")) < start]  # from before there was a history
    if not (entries or earlier or gone):
        return ""
    known = advice.catalog()
    own = set(own_apps(serial))
    noted = {e.get("package") for e in entries}

    def name(p: str) -> str:
        if p in own:
            return OWN
        return p if p in known or p in noted else "<an app that isn't in OPxFlasher's lists>"

    out = ["Debloat history of this phone (times in UTC)", ""]
    for r in earlier:
        out.append(f"{_time(str(r.get('when', '')))}  removed together, by {r.get('source') or 'OPxFlasher'}:")
        out += [f"    {name(str(p))}" for p in r["packages"]]
    last = None
    for e in entries:
        if e.get("by") != last:
            last = e.get("by")
            out.append(f"--- {last or 'OPxFlasher'}")
        what = WORDS.get(str(e.get("what")), str(e.get("what")))
        package, detail = str(e.get("package") or ""), str(e.get("detail") or "")
        out.append(f"{_time(e['when'])}  {what}  {name(package) if package else ''}".rstrip()
                   + (f"  ({detail})" if detail else ""))
    if back is None:
        out += ["", f"On the list of removed apps (not compared with the phone): {len(gone)}"]
    else:
        out += ["", f"Removed before, but active again on the phone: {len(back)}"] + [f"    {name(p)}" for p in back]
        gone = [p for p in gone if p not in back]
        out += ["", f"Removed right now, checked on the phone: {len(gone)}"]
    out += [f"    {name(p)}" for p in gone]
    return hide("\n".join(out), list(own)) + "\n"
