"""The live terminal's engine: what's shown, in which order, and that nothing about running commands changed."""

import subprocess
import sys
import threading
import time

import pytest

from opx import tools
from opx.console import MAX_LINES, Console


@pytest.fixture
def shown(monkeypatch):
    got = []
    monkeypatch.setattr(tools, "_console", Console(lambda kind, text: got.append((kind, text))))
    return got


def py(code, name="adb"):
    return tools.Tool(name, "SERIAL99", [sys.executable, "-u", "-c", "import sys\n" + code])


def text(shown, *kinds):
    return "".join(t for k, t in shown if not kinds or k in kinds)


def test_a_command_and_its_output(shown):
    res = py("print('hello'); print('oops', file=sys.stderr); sys.exit(3)").run("push", "my file.img", "/sdcard")
    assert (res.returncode, res.stdout.strip(), res.stderr.strip()) == (3, "hello", "oops")
    assert shown[0] == ("cmd", 'adb push "my file.img" /sdcard\n')
    assert "hello" in text(shown, "out") and "oops" in text(shown, "out")
    assert "failed (3)" in text(shown, "end")
    assert "SERIAL99" not in text(shown)  # private, and the same for every command


def test_output_is_shown_while_it_runs(shown):
    tool = py("import time\nsys.stderr.write('Sending boot_a '); time.sleep(3); sys.stderr.write('OKAY')", "fastboot")
    t = threading.Thread(target=tool.run, args=("flash", "boot_a", "x.img"))
    t.start()
    end = time.monotonic() + 2.5
    while "Sending" not in text(shown) and time.monotonic() < end:
        time.sleep(0.02)
    assert "Sending" in text(shown) and "OKAY" not in text(shown)
    t.join()
    assert text(shown, "out") == "Sending boot_a OKAY" and " s" in text(shown, "end")


def test_timeout_still_stops_the_command(shown):
    t0 = time.monotonic()
    res = py("import time\ntime.sleep(30)").run("shell", "x", timeout=0.5)
    assert res.returncode == 124 and "timed out" in res.stderr and time.monotonic() - t0 < 10
    assert "failed (124)" in text(shown, "end")


def test_the_same_question_is_shown_once_until_the_answer_changes(tmp_path, shown):
    f = tmp_path / "answer"
    f.write_text("nothing\n")
    tool = py(f"print(open({str(f)!r}).read())", "fastboot")
    for _ in range(4):
        tool.run("devices")
        tool.run("getvar", "is-userspace")
    assert text(shown, "cmd").count("fastboot devices") == 1
    f.write_text("FAKE fastboot\n")
    tool.run("devices")
    assert text(shown, "cmd").count("fastboot devices") == 2 and "FAKE" in text(shown, "out")
    tool.run("flash", "boot_a", "x.img")  # something was done: asking again is news
    tool.run("devices")
    assert text(shown, "cmd").count("fastboot devices") == 3


def test_a_long_answer_is_cut_and_counted(shown):
    res = py("print('\\n'.join(f'line {i}' for i in range(500)))").run("shell", "getprop")
    assert len(res.stdout.splitlines()) == 500  # OPxFlasher itself reads all of it
    assert text(shown, "out").count("\n") == MAX_LINES
    assert f"({500 - MAX_LINES} more lines)" in text(shown, "end")


def test_commands_at_the_same_time_dont_mix():
    got = []
    c = Console(lambda kind, t: got.append((kind, t)))
    a = c.start("fastboot", ("flash", "boot_a", "x.img"))
    b = c.start("adb", ("pull", "/x"))
    c.output(b, b"second\n")
    c.output(a, b"first\n")
    c.end(b, 0)
    assert "adb" not in text(got)
    c.end(a, 0)
    assert text(got) == "fastboot flash boot_a x.img\nfirst\nadb pull /x\nsecond\n"
    assert c.running() is None


def test_quiet_commands_and_streams(shown):
    with tools.quietly():
        py("print(1)").run("devices")
    assert shown == []
    proc = py("sys.stdout.write('DATA')").popen("exec-out", "dd if=/dev/block/x")
    out, _ = proc.communicate()
    assert out == b"DATA" and proc.poll() == 0
    assert text(shown, "cmd") == 'adb exec-out "dd if=/dev/block/x"\n'
    assert "DATA" not in text(shown)  # a partition's bytes aren't text
    assert tools._console.running() is None


def test_a_missing_program_leaves_nothing_running(shown):
    tool = tools.Tool("adb", prefix=["/no/such/adb"])
    for call in (tool.run, tool.popen):
        with pytest.raises(OSError):
            call("push", "a", "b")
    assert tools._console.running() is None


def test_nobody_listening(monkeypatch):
    monkeypatch.setattr(tools, "_console", None)
    assert py("print('x')").run("devices").stdout.strip() == "x"
    p = py("pass").popen("push")
    assert isinstance(p, subprocess.Popen) and p.wait() == 0


def test_a_command_is_over_when_it_ends(monkeypatch):
    """At once, not at the next look every 50 ms; and also when a server it started keeps its output open."""
    code = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)']); print('up')"
    t = time.monotonic()
    # (reading what's left has its own limit: the timeout)
    assert tools.Tool("adb", prefix=[sys.executable, "-c", code]).run(timeout=2).stdout.strip() == "up"
    assert time.monotonic() - t < 5
    r = tools.Tool("adb", prefix=[sys.executable, "-c", "import time; time.sleep(9)"]).run(timeout=0.5)
    assert r.returncode == 124
