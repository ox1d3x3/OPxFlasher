"""Putting a finished file in its place.

On Windows a file can't be replaced or renamed while another program has it open, and a virus scanner (or OneDrive)
opens every new file for a moment. That mustn't stop a download, or a flash that saves its journal: wait, try again.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

WAIT = 5.0 if os.name == "nt" else 0.0  # seconds; elsewhere "permission denied" means just that


def move(src: Path, dst: Path, wait: float | None = None) -> None:
    """os.replace(), patient on Windows."""
    until = time.monotonic() + (WAIT if wait is None or not WAIT else wait)
    pause = 0.02
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= until:
                raise
        time.sleep(pause)
        pause = min(pause * 2, 0.5)


def write_text(path: Path, text: str, wait: float | None = None) -> None:
    """The whole text or the file as it was: never half of it."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, "utf-8")
    try:
        move(tmp, path, wait)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        raise
