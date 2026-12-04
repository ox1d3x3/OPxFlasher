"""Stand-in images for partitions OPlus phones have in super but full OTA payloads leave out (README.md)."""

from __future__ import annotations

from importlib import resources

NAMES = ("my_company", "my_preload")


def stub_image(name: str) -> bytes | None:
    """The stand-in image for `name` (no slot suffix), or None if it has none."""
    if name not in NAMES:
        return None
    return resources.files(__package__).joinpath(f"{name}.img").read_bytes()


def is_oplus_firmware(names) -> bool:
    """ColorOS / OxygenOS / realme UI firmware: its super carries the my_* images, and its factory layout
    also has my_company and my_preload, which full OTA payloads leave out."""
    return any(n.startswith("my_") for n in names)
