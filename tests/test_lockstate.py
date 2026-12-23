"""Who is believed about the bootloader's lock."""

import subprocess

import pytest

from opx import lockstate as ls
from opx import remote

GREEN = {"ro.boot.verifiedbootstate": "green", "ro.boot.flash.locked": "1", "ro.boot.vbmeta.device_state": "locked"}
ORANGE = {"ro.boot.verifiedbootstate": "orange"}


@pytest.mark.parametrize("props, rooted, kernel, said, state, label", [
    (ORANGE, False, False, None, ls.UNLOCKED, "Unlocked"),
    (GREEN, False, False, None, ls.SAYS_LOCKED, "Locked"),
    (GREEN, True, False, None, ls.UNCLEAR, "Not sure (says locked, but rooted)"),  # hidden, or GhostLock
    (GREEN, True, True, None, ls.UNLOCKED, "Unlocked (hidden from apps)"),
    (GREEN, True, False, True, ls.UNLOCKED, "Unlocked (hidden from apps)"),
    (GREEN, True, False, False, ls.LOCKED, "Locked (temporary root)"),
    (GREEN, False, False, False, ls.LOCKED, "Locked"),
    ({"ro.boot.verifiedbootstate": "yellow"}, False, False, None, ls.SAYS_LOCKED, "Locked (custom key)"),
    ({"ro.boot.verifiedbootstate": "red"}, False, False, None, ls.UNKNOWN, "Verification failed"),
    ({}, True, False, None, ls.UNKNOWN, "Unknown"),
])
def test_judge(props, rooted, kernel, said, state, label):
    assert ls.judge(props, rooted, kernel, said) == state
    assert ls.label(state, props, rooted) == label
    text = ls.explain(state, props, rooted)
    assert text.startswith("Unlocked") == (state == ls.UNLOCKED)


@pytest.mark.parametrize("bootconfig, cmdline, unlocked", [
    ('androidboot.serialno = "SECRET1"\nandroidboot.verifiedbootstate = "orange"\n', "root=/dev/x", True),
    ("", "androidboot.serialno=SECRET1 androidboot.vbmeta.device_state=unlocked root=/dev/x\n", True),
    ('androidboot.serialno = "SECRET1"\nandroidboot.vbmeta.device_state = "locked"\n', "", False),
])
def test_only_the_lock_is_read_from_the_kernel(tmp_path, bootconfig, cmdline, unlocked):
    """The real command, run by a real shell on made-up files: serial numbers never come out."""
    (tmp_path / "bootconfig").write_text(bootconfig)
    (tmp_path / "cmdline").write_text(cmdline)
    remote._assert_read_only(remote.KERNEL_LOCK_COMMAND)
    cmd = remote.KERNEL_LOCK_COMMAND.replace("/proc/", f"{tmp_path.as_posix()}/")
    try:
        res = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        pytest.skip("no sh here")
    if res.returncode == 127:
        pytest.skip("no grep here")
    assert "SECRET" not in res.stdout and res.stdout

    class Shell:
        access = remote.Access("su")

        def shell(self, _cmd):
            return res

    assert ls.kernel_says_unlocked(Shell()) is unlocked
    Shell.access = remote.Access("none")
    assert ls.kernel_says_unlocked(Shell()) is False
