"""Command Prompt / terminal window with adb and fastboot ready."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_flash import phone  # noqa: F401  (fixture)
from test_update import window  # noqa: F401  (fixture)

from opx import cmdwindow as cw
from opx import device as dev
from opx import tools

EXE = ".exe" if os.name == "nt" else ""


@pytest.fixture
def platform_tools(tmp_path, monkeypatch):
    """adb and fastboot in a folder with a space and an ampersand, as a user's name can have."""
    folder = tmp_path / "Tom & Ann" / "platform-tools"
    folder.mkdir(parents=True)
    for name in ("adb", "fastboot"):
        shutil.copy(sys.executable if os.name == "nt" else "/bin/echo", folder / f"{name}{EXE}")
        monkeypatch.setenv(f"OPX_{name.upper()}", f'"{folder / (name + EXE)}"')
    (folder / "source.properties").write_text("Pkg.Revision=37.0.0\n")
    return folder.resolve()


def test_it_finds_the_folder_the_app_uses(platform_tools):
    assert cw.tool_folders() == [platform_tools]
    assert "platform-tools 37.0.0." in cw.greeting([platform_tools])[0]


def test_environment_puts_the_tools_first_and_leaves_the_app_out(tmp_path, monkeypatch):
    app = str(tmp_path / "_MEI1")
    monkeypatch.setattr(sys, "_MEIPASS", app, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    tool = tmp_path / "pt"
    env = cw.environment([tool], {
        "PATH": os.pathsep.join([app, "/usr/bin", str(tool), "/bin"]), "LD_LIBRARY_PATH": app,
        "DYLD_LIBRARY_PATH": app, "DYLD_LIBRARY_PATH_ORIG": "/mine", "_PYI_ARCHIVE_FILE": "x", "HOME": "/h"})
    assert env == {"PATH": os.pathsep.join([str(tool), "/usr/bin", "/bin"]), "DYLD_LIBRARY_PATH": "/mine", "HOME": "/h"}


def test_the_words_shown_are_plain_for_cmd():
    for line in cw.greeting([]):
        assert line.isascii() and not set(line) & set('&|<>^%()"!'), line


@pytest.mark.skipif(os.name != "nt", reason="Windows")
def test_windows_runs_the_apps_tools(platform_tools):
    """The very command line and environment, with /c for /k so it ends by itself."""
    env = cw.environment(cw.tool_folders())
    out = subprocess.run(cw.windows_command([platform_tools], "/c") + "&where adb&where fastboot&cd", env=env, cwd=Path.home(),
                         capture_output=True, text=True, timeout=60).stdout
    lines = [x.strip() for x in out.splitlines()]
    assert lines[0].startswith("OPxFlasher by Ox1d3x3")
    found = [Path(x).resolve() for x in lines if x.lower().endswith((r"\adb.exe", r"\fastboot.exe"))]
    assert found[0] == platform_tools / "adb.exe" and platform_tools / "fastboot.exe" in found
    assert Path(lines[-1]) == Path.home()


@pytest.mark.skipif(os.name != "nt", reason="Windows")
def test_windows_opens_and_stays_open(platform_tools):
    win = cw.open_window()
    try:
        time.sleep(2)
        assert win.poll() is None
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(win.pid)], capture_output=True, timeout=30)


@pytest.mark.skipif(os.name == "nt", reason="not Windows")
def test_shell_runs_the_apps_tools(platform_tools, tmp_path):
    out = subprocess.run(["/bin/sh", "-c", cw.shell_script([platform_tools])], capture_output=True, text=True, timeout=30,
                         input="command -v adb; command -v fastboot; pwd\n",
                         env={"HOME": str(tmp_path), "SHELL": "/bin/sh", "PATH": "/usr/bin:/bin"}).stdout.splitlines()
    assert out[0].startswith("OPxFlasher by Ox1d3x3")
    assert out[-3:-1] == [str(platform_tools / "adb"), str(platform_tools / "fastboot")]
    assert Path(out[-1]).resolve() == tmp_path.resolve()


def test_linux_terminals(monkeypatch):
    monkeypatch.setattr(cw.shutil, "which", lambda n: f"/usr/bin/{n}" if n in ("gnome-terminal", "xterm") else None)
    assert cw.linux_command("x") == ["/usr/bin/gnome-terminal", "--", "/bin/sh", "-c", "x"]
    monkeypatch.setattr(cw.shutil, "which", lambda n: None)
    with pytest.raises(cw.NoTerminal):
        cw.linux_command("x")


def test_no_look_for_phones_while_someone_elses_fastboot_runs(tmp_path, adb, fastboot, phone, fb_state):  # noqa: F811
    assert not tools.fastboot_elsewhere()
    program = tmp_path / f"fastboot{EXE}"
    if os.name == "nt":
        shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", program)
        args = ["/k"]
    else:
        shutil.copy(shutil.which("sleep"), program)
        program.chmod(0o755)
        args = ["30"]
    proc = subprocess.Popen([str(program), *args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        if proc.poll() is not None:
            pytest.skip("this system's programs don't run under another name")
        assert tools.fastboot_elsewhere()
        with pytest.raises(tools.PhoneBusy):
            dev.quick_scan(adb, fastboot)
    finally:
        proc.kill()
        proc.communicate()
    assert dev.quick_scan(adb, fastboot)


def test_the_button(window, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox

    _app, win = window
    said, opened = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[-1]))

    class Open:
        def poll(self):
            return None

    monkeypatch.setattr(cw, "open_window", lambda: opened.append(1) or Open())
    nav = win.sidebar.nav
    row = nav.item(nav.count() - 1)
    assert row.text() == win.command_act.text() == cw.name() and "adb and fastboot" in row.toolTip()
    win.show()
    win.tabs.setCurrentWidget(win.root_tab)
    lit = nav.currentRow()

    def click(how=QTest.mouseClick):
        nav.scrollToItem(row)
        how(nav.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, nav.visualItemRect(row).center())

    click()
    click(QTest.mouseDClick)  # a double click opens one
    assert win.tabs.current_page() is win.root_tab  # it isn't a page: what's open stays open, and lit
    assert nav.currentRow() == lit and [i.row() for i in nav.selectedIndexes()] == [lit]
    nav.setCurrentRow(nav.count() - 1)  # the arrow keys pass over it
    assert nav.currentRow() == lit
    assert opened == [1] and len(win.command_windows) == 1 and "isn't checked or logged" in win.log.toPlainText()
    win._command_opened = 0
    win.writing = True
    win.command_act.trigger()
    win.writing = False
    assert opened == [1] and "being written" in said[0]

    def broken():
        raise cw.NoTerminal("No terminal program found on this PC.")

    monkeypatch.setattr(cw, "open_window", broken)
    win._command_opened = 0
    win.open_command_window()
    assert "No terminal program" in said[-1]
