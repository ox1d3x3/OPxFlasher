"""Small per-user app settings (a JSON file next to the profiles folder)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from opx import safefile

_lock = threading.Lock()  # a flash or download thread and the window may save something at the same moment


def path() -> Path:
    from opx.tools import user_tools_dir

    return user_tools_dir().parent / "settings.json"


_read: tuple = ()  # (path, time and size of the file, its text): the window asks for settings all the time


def load() -> dict:
    """What's saved now, also by another OPxFlasher; read again only when the file has changed."""
    global _read
    p = path()
    try:
        st = p.stat()
        stamp = (p, st.st_mtime_ns, st.st_size, st.st_ino)
        if not _read or _read[0] != stamp:
            _read = (stamp, p.read_text("utf-8"))
        data = json.loads(_read[1])  # a dict of its own for everyone: they may change it
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def get(key: str, default=None):
    return load().get(key, default)


def put(key: str, value) -> None:
    with _lock:
        data = load()
        data[key] = value
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2), "utf-8")
        safefile.move(tmp, p, wait=2)
        global _read
        _read = ()
