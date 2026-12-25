"""What OPxFlasher's recovery zips show about themselves when the recovery starts them.

The name block is in the installer scripts (it shows even when the zip is damaged); these are the lines below it,
worked out on the PC and carried in the zip's list as ``info <text>``. Never anything that identifies the phone: people
post photos of this screen.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from opx import __version__


def made_with() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    return "Made with", f"OPxFlasher {__version__}, {now.day} {now:%b %Y}"


def info_lines(*pairs: tuple[str, str]) -> list[str]:
    """Lines for the zip's list; a pair without a text is left out. Plain characters only: the recovery's shell prints
    them with echo, and its font may have nothing else."""
    out = []
    for label, text in pairs:
        text = " ".join(re.sub(r"[^A-Za-z0-9 .,:()/+_-]", " ", str(text or "")).split())
        if text:
            out.append(f"info {label}: {text}")
    return out
