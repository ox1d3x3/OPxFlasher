"""The Command Prompt page: what may be typed, how it's run, and how it looks on the screen."""

import sys
import time

import pytest
from conftest import FAKE_FASTBOOT, tool_cmd
from test_flash import phone  # noqa: F401  (fixture)
from test_gui import window  # noqa: F401  (fixture)

from opx import tools
from opx import usershell as us
from opx.profile import load


def never(partition):
    return load("oplus-generic").is_never_flash(partition)


@pytest.mark.parametrize("line, words", [
    (r"fastboot flash boot C:\ROMs\boot.img", ["fastboot", "flash", "boot", r"C:\ROMs\boot.img"]),
    (r'fastboot flash boot "C:\My ROMs\boot.img"', ["fastboot", "flash", "boot", r"C:\My ROMs\boot.img"]),
    (r'adb shell "echo \"a b\""', ["adb", "shell", 'echo "a b"']),
    ("adb  shell 'ls /sdcard'  ", ["adb", "shell", "ls /sdcard"]), ('adb push "" x', ["adb", "push", "", "x"])])
def test_words(line, words):
    assert [w for w, _ in us.split(line)] == words


@pytest.mark.parametrize("line", [
    "dir", "del C:\\x", "format C:", "powershell adb devices", "adbx devices", "cmd /c adb devices", r"C:\evil\adb devices",
    "adb devices && del x", "adb devices | findstr x", "fastboot devices > x.txt", "adb exec-out screencap -p > x.png",
    'adb push "x', "& adb devices", "sqlite3 x.db"])
def test_nothing_else_runs(line):
    with pytest.raises(us.NotRecognised):
        us.parse(line)


@pytest.mark.parametrize("line, tool, args", [
    ("ADB.exe devices", "adb", ["devices"]), (r".\fastboot devices", "fastboot", ["devices"]),
    ("adb shell getprop | grep model", "adb", ["shell", "getprop", "|", "grep", "model"]),
    ("adb -s X shell ls && pwd", "adb", ["-s", "X", "shell", "ls", "&&", "pwd"]),
    ("fastboot oem 'a|b'", "fastboot", ["oem", "a|b"])])
def test_what_runs(line, tool, args):
    cmd = us.parse(line)
    assert (cmd.tool, cmd.args) == (tool, args)


def test_empty_and_own():
    assert us.parse("   ") is None
    assert us.parse(r"cd C:\My ROMs").rest == r"C:\My ROMs" and us.parse("CLS").tool == "cls"


@pytest.mark.parametrize("line", [
    "fastboot flashing lock", "fastboot -s X flashing lock_critical", "fastboot oem lock", "fastboot OEM device-lock",
    "fastboot reboot flashing lock", "fastboot flash persist x.img", "fastboot erase modemst1", "fastboot erase ocdt_a",
    "fastboot flash --slot a persist x.img", "fastboot --slot=all flash oplusreserve1 x.img", "fastboot erase frp",
    "fastboot flash boot x.img erase persist", "fastboot flash userdata x.img", "fastboot flash metadata x.img",
    "fastboot flash:raw persist x"])
def test_refused(line):
    assert us.check(us.parse(line), never).refuse


@pytest.mark.parametrize("line, words", [
    ("fastboot -w", "erases everything"), ("fastboot flashing unlock", "erases everything"),
    ("fastboot erase userdata", "photos"), ("fastboot format:ext4 metadata", "photos"),
    ("fastboot flash abl_a x.img", "service centre"), ("fastboot flash xbl_config x.img", "service centre"),
    ("fastboot erase boot", "erases boot"), ("fastboot flashall", "Flash ROM page"), ("fastboot wipe-super x", "no system"),
    ("fastboot delete-logical-partition system_a", "system partitions")])
def test_asked_first(line, words):
    v = us.check(us.parse(line), never)
    assert not v.refuse and words in v.ask


@pytest.mark.parametrize("line", [
    "fastboot devices", "fastboot flash boot boot.img", "fastboot --slot all flash init_boot x.img", "fastboot getvar all",
    "fastboot oem device-info", "fastboot reboot fastboot", "adb shell rm x", "adb reboot bootloader"])
def test_runs_at_once(line):
    assert us.check(us.parse(line), never) == us.Verdict()


def test_shell_gets_a_terminal(adb_env):
    a = us.argv(us.parse("adb -s X shell"), 90)
    assert a[-7:-1] == ["-s", "X", "shell", "-e", "none", "-tt"] and "cols 90" in a[-1]
    assert us.argv(us.parse("adb shell -t top"))[-3:] == ["shell", "-tt", "top"]
    assert us.argv(us.parse("adb shell ls"))[-2:] == ["shell", "ls"]
    assert not us.parse("adb shell ls").shell and us.parse("adb -d shell").shell


def test_screen():
    s = us.Screen()
    assert s.feed("one\r\ntw") == ["one"] and s.line == "tw"
    assert s.feed("o\r\n") == ["two"]
    assert s.feed("10%\r20%\r100% done\n") == ["100% done"]
    assert s.feed("\x1b[1;32mgreen\x1b[0m \x1b]0;title\x07x\n") == ["green x"]
    assert s.feed("ab\x1b[") == [] and s.feed("31mc\n") == ["abc"]  # a code cut in two
    assert s.feed("lss\b \b\n") == ["ls"] and s.feed("long line\rnew\x1b[K\n") == ["new"]
    assert s.feed("a\tb\n") == ["a       b"]
    assert len(s.feed("x" * 40000)) == 1  # a file without lines doesn't grow for ever


def run(line, cwd, send=None, until=None):
    s = us.Session(us.parse(line), cwd, lambda: None)
    out, end = "", time.monotonic() + 20
    while not s.done and time.monotonic() < end:
        out += s.take()
        if send and until in out:
            s.send(send)
            send = None
        time.sleep(0.01)
    return s, out + s.take()


def test_a_command_runs(adb_env, tmp_path):
    s, out = run("adb devices", tmp_path)
    assert s.code == 0 and "FAKE0001" in out


def test_a_flood_doesnt_fill_the_memory(monkeypatch, tmp_path):
    monkeypatch.setenv("OPX_ADB", tool_cmd(sys.executable, "-c", "print('x' * 99 + chr(10), end='') or [print('x' * 99) for _ in range(60000)]"))
    monkeypatch.setattr(us.Session, "FULL", 100_000)
    s = us.Session(us.parse("adb logcat"), tmp_path, lambda: None)
    time.sleep(1)
    assert len(s._data) < 200_000 and not s.done
    n = 0
    end = time.monotonic() + 30
    while not s.done and time.monotonic() < end:
        n += s.take().count("\n")
    assert n == 60001


def test_the_end_doesnt_wait_for_a_server_that_keeps_the_output_open(monkeypatch, tmp_path):
    code = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)']); print('started')")
    monkeypatch.setenv("OPX_ADB", tool_cmd(sys.executable, "-c", code))
    t = time.monotonic()
    s, out = run("adb start-server", tmp_path)
    assert s.done and "started" in out and time.monotonic() - t < 7


def test_fastboot_keeps_others_out(fb_state, monkeypatch, tmp_path):
    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, "-c", "input()"))
    s = us.Session(us.parse("fastboot flash boot x.img"), tmp_path, lambda: None)
    with pytest.raises(tools.PhoneBusy):
        tools.Tool("fastboot").run("devices")
    s.send("\n")
    end = time.monotonic() + 10
    while not s.done and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(0.1)
    assert tools.Tool("fastboot", prefix=[sys.executable, "-c", "pass"]).run("devices").ok


# --- the page ---------------------------------------------------------------------------------


@pytest.fixture
def page(window, fb_state, monkeypatch):  # noqa: F811
    app, win = window
    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, str(FAKE_FASTBOOT)))
    win.resize(1300, 800)
    win.show()
    p = win.console_page
    win.tabs.setCurrentWidget(p)

    def wait(what, seconds=15):
        end = time.monotonic() + seconds
        while not what() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)
        assert what(), p.view.toPlainText()[-1500:]

    def enter(text):
        p.line.setText(text)
        p.line.returnPressed.emit()

    wait(lambda: p._began)
    wait(lambda: not win.busy)
    yield p, enter, wait
    p.close_down()
    wait(lambda: p.session is None)


def text(p):
    return p.view.toPlainText()


def test_page_starts_with_the_logo_and_runs_commands(page):
    p, enter, wait = page
    assert "by Ox1d3x3" in text(p) and ("██████╗" in text(p) or "|_____|__|" in text(p))
    enter("adb devices")
    wait(lambda: p.session is None and "FAKE0001" in text(p))
    enter("dir")
    assert "'dir' is not recognised" in text(p)
    enter("help")
    assert "fastboot flash boot boot.img" in text(p)
    enter("cls")
    assert text(p) == ""
    assert "FAKE0001  " not in p.win.log.toPlainText()  # not in the log that's exported


def test_page_phone_shell(page):
    p, enter, wait = page
    enter("adb shell")
    wait(lambda: p.prompt.text() == "PJZ110:/ $")
    enter("su")
    wait(lambda: p.prompt.text() == "PJZ110:/ #")
    enter("id")
    wait(lambda: "ran id" in text(p))
    assert "PJZ110:/ # id" in text(p) and "\x1b" not in text(p)
    p.interrupt()
    wait(lambda: "^C" in text(p))
    assert p.session is not None  # Ctrl+C is for the phone
    enter("exit")
    wait(lambda: p.prompt.text() == "PJZ110:/ $")
    enter("exit")
    wait(lambda: p.session is None)
    assert "shell is closed" in text(p) and p.prompt.text().endswith(">")


def test_page_asks_and_refuses(page, fb_state):
    p, enter, wait = page
    fb_state(mode="bootloader")
    enter("fastboot flashing lock")
    assert "doesn't lock bootloaders" in text(p) and p.session is None
    for answer in ("no", ""):
        enter("fastboot erase userdata")
        assert "Type yes" in p.prompt.text() and p.session is None
        enter(answer)
        assert p.session is None and "Nothing was done" in text(p)
    assert not [x for x in fb_state.read()["log"] if "erase" in str(x)]
    enter("fastboot erase userdata")
    enter("yes")
    assert p.session is not None and p.win.busy  # the rest of the app waits
    wait(lambda: p.session is None)
    assert not p.win.busy


def test_page_stays_out_of_a_flash(page):
    p, enter, _wait = page
    p.win.writing = True
    enter("adb devices")
    p.win.writing = False
    assert p.session is None and "working with the phone" in text(p)
    p.win.busy = True  # a backup, or an install in the recovery: a reboot would cut it off
    enter("fastboot devices")
    enter("adb reboot")
    p.win.busy = False
    assert p.session is None


def test_an_open_phone_shell_is_held_while_the_app_works(page):
    p, enter, wait = page
    enter("adb shell")
    wait(lambda: p.prompt.text() == "PJZ110:/ $")
    p.win.busy = True
    enter("reboot")
    p.win.busy = False
    enter("id")
    wait(lambda: "ran id" in text(p))
    assert "ran reboot" not in text(p)


def test_a_question_to_the_bootloader_stops_at_once(page, monkeypatch):
    """`fastboot getvar all` without a phone in fastboot waits for ever: nothing is being written."""
    p, enter, wait = page
    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, "-c", "input()"))
    enter("fastboot getvar all")
    assert p.session is not None and not p.flashing
    p.interrupt()
    wait(lambda: p.session is None)
    assert "half written" not in text(p)


def test_stopping_a_flash_asks_twice(page, monkeypatch):
    p, enter, wait = page
    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, "-c", "input()"))
    enter("fastboot flash boot x.img")
    p.interrupt()
    assert p.session is not None and p.session.code is None and "half written" in text(p)
    p.interrupt()
    wait(lambda: p.session is None)
    assert not p.win.busy


def test_history_files_and_folder(page, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    p, enter, _wait = page
    enter("one")
    enter("two")
    p.line.setText("draft")
    for key, want in ((Qt.Key.Key_Up, "two"), (Qt.Key.Key_Up, "one"), (Qt.Key.Key_Up, "one"), (Qt.Key.Key_Down, "two"),
                      (Qt.Key.Key_Down, "draft")):
        QTest.keyClick(p.line, key)
        assert p.line.text() == want
    folder = tmp_path / "My ROMs"
    folder.mkdir()
    enter(f"cd {folder}")
    assert p.folder == folder.resolve()
    enter("cd nowhere")
    assert "No such folder" in text(p) and p.folder == folder.resolve()
    p.line.setText("fastboot flash boot")
    p.insert_files([str(folder / "boot.img")])
    assert us.parse(p.line.text()).args == ["flash", "boot", str(folder / "boot.img")]
    p.line.clear()
    QTest.keyClicks(p.view, "adb")  # typed on the screen: it goes to the line
    assert p.line.text() == "adb"


def test_the_live_terminal_folds_on_this_page(page):
    p, _enter, wait = page
    win = p.win
    win.resize(1700, 900)
    wait(lambda: not win.log_drawer.toggle.isChecked())
    win.tabs.setCurrentWidget(win.root_tab)
    wait(lambda: win.log_drawer.toggle.isChecked())
