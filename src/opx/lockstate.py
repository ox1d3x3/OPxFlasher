"""Is the bootloader unlocked? Android's word alone doesn't settle it, and neither does root.

- Root modules make an unlocked phone report "locked" / "green", so that banking apps work.
- Kernel exploits (GhostLock, CVE-2026-43499) give temporary root on a phone whose bootloader is locked.

"Unlocked" is believed from anyone who says it: nobody fakes that. "Locked" is only sure from the bootloader itself.
"""

from __future__ import annotations

from opx.remote import KERNEL_LOCK_COMMAND, RemoteShell

UNLOCKED = "unlocked"
LOCKED = "locked"  # the bootloader itself said it
SAYS_LOCKED = "says-locked"  # Android says it, and there's no root that could tell more
UNCLEAR = "unclear"  # Android says locked, but there's root: hidden, or a temporary root on a locked phone
UNKNOWN = "unknown"

ASK = ("To find out, restart the phone to the bootloader (or fastbootd) once while OPxFlasher is open: it asks "
       "the phone itself.")


def _says(props: dict[str, str]) -> bool | None:
    """Unlocked, as the props say (None = they don't)."""
    locked, state = props.get("ro.boot.flash.locked"), props.get("ro.boot.verifiedbootstate")
    device = props.get("ro.boot.vbmeta.device_state")
    if locked == "0" or state == "orange" or device == "unlocked":
        return True
    return False if locked == "1" or state in ("green", "yellow") or device == "locked" else None


def kernel_says_unlocked(shell: RemoteShell) -> bool:
    """What the bootloader handed the kernel at startup (needs root). Modules that change Android's props usually
    leave it alone, but some hide it too: False doesn't mean locked."""
    if not shell.access.usable:
        return False
    out = shell.shell(KERNEL_LOCK_COMMAND).stdout
    values = {line.replace('"', " ").replace("=", " ").split()[-1] for line in out.splitlines() if line.strip()}
    return bool(values & {"orange", "unlocked"})


def judge(props: dict[str, str], rooted: bool, kernel: bool = False, bootloader: bool | None = None) -> str:
    """`bootloader`: what the bootloader / fastbootd said last (None = not asked)."""
    says = _says(props)
    if says or kernel or bootloader:
        return UNLOCKED
    if bootloader is False:
        return LOCKED
    if says is None:
        return UNKNOWN
    return UNCLEAR if rooted else SAYS_LOCKED


def label(state: str, props: dict[str, str], rooted: bool) -> str:
    """For the Phone page."""
    if state == UNLOCKED:
        return "Unlocked (hidden from apps)" if _says(props) is False or props.get(
            "ro.boot.verifiedbootstate") in ("green", "yellow") else "Unlocked"
    if state == LOCKED:
        return "Locked (temporary root)" if rooted else "Locked"
    if state == UNCLEAR:
        return "Not sure (says locked, but rooted)"
    return {"green": "Locked", "yellow": "Locked (custom key)", "red": "Verification failed"}.get(
        props.get("ro.boot.verifiedbootstate", ""), "Locked" if state == SAYS_LOCKED else "Unknown")


def explain(state: str, props: dict[str, str], rooted: bool) -> str:
    """The same in a sentence or two."""
    if state == UNLOCKED:
        return ("Unlocked. Android says it's locked: a root module hides it from apps."
                if _says(props) is False else "Unlocked.")
    if state == LOCKED:
        return ("Locked: the bootloader says so. The root on this phone is a temporary one (an exploit such as "
                "GhostLock) and is gone after a restart." if rooted else "Locked: the bootloader says so.")
    if state == UNCLEAR:
        return ("Not sure. Android says it's locked, but the phone has root. Either a root module hides that it's "
                "unlocked, or it is locked and the root is a temporary one (an exploit such as GhostLock). " + ASK)
    if state == SAYS_LOCKED:
        return ("Android says it's locked. Only the bootloader itself knows for sure: a root module can hide that "
                "it's unlocked.")
    return "The phone doesn't say whether it's unlocked. " + ASK
