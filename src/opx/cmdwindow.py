"""A real command window with adb and fastboot ready: Windows' Command Prompt, or the system's terminal elsewhere.

It uses the adb and fastboot OPxFlasher uses, by putting their folder first on that window's PATH only (nothing is
changed on the PC) and starts in the user's home folder. Not in the platform-tools folder: a window that sits in it
would stop "Replace platform-tools", and `adb pull` would drop files there.

What's typed there goes straight to the phone. OPxFlasher doesn't see it, log it or check it.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from opx.i18n import tr
from opx.tools import ToolNotFound, find_tool, tools_version, user_tools_dir


def name() -> str:
    return tr("Command Prompt") if os.name == "nt" else tr("Terminal window")


class NoTerminal(RuntimeError):
    pass


def tool_folders() -> list[Path]:
    """Where adb and fastboot are. A fake one of the tests ("python fake_adb.py") has no folder of its own."""
    out: list[Path] = []
    for name in ("adb", "fastboot"):
        try:
            prefix = find_tool(name)
        except ToolNotFound:
            continue
        folder = Path(prefix[0]).resolve().parent
        if len(prefix) == 1 and folder not in out:
            out.append(folder)
    return out


def greeting(folders: list[Path]) -> list[str]:
    """Plain words only: cmd's echo gives & | < > ^ % and ( ) a meaning."""
    release = next((v for v in map(tools_version, folders) if v), "")
    return ["OPxFlasher by Ox1d3x3: adb and fastboot are ready here" + (f", platform-tools {release}." if release else "."),
            "For example: adb devices, adb shell, fastboot devices",
            "Commands go straight to the phone, without OPxFlasher's checks.",
            "Don't use adb or fastboot here while OPxFlasher is flashing."]


def environment(folders: list[Path], base: dict[str, str] | None = None) -> dict[str, str]:
    """This process's, without what the packaged app added for itself, and with the tools first on PATH."""
    env = dict(os.environ if base is None else base)
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):  # PyInstaller points these into the app and keeps the old
        original = env.pop(name + "_ORIG", None)
        if original is not None:
            env[name] = original
        elif getattr(sys, "frozen", False):
            env.pop(name, None)
    for name in [n for n in env if n.startswith(("_PYI_", "_MEIPASS")) or n in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH")]:
        del env[name]
    inside = getattr(sys, "_MEIPASS", "")
    path = [p for p in env.get("PATH", "").split(os.pathsep) if p and not (inside and p.startswith(inside))]
    env["PATH"] = os.pathsep.join([str(f) for f in folders] + [p for p in path if Path(p) not in folders])
    return env


def windows_command(folders: list[Path], keep: str = "/k") -> str:
    cmd = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
    say = "&".join(f"echo {line}" for line in greeting(folders))
    return f'"{cmd}" {keep} title OPxFlasher: adb and fastboot&{say}&echo.'


def shell_script(folders: list[Path]) -> str:
    """For Linux and macOS: a terminal may be opened by a program that's running already, without our environment."""
    path = ":".join(shlex.quote(str(f)) for f in folders)
    lines = [f'PATH={path}:"$PATH"; export PATH'] if path else []
    lines += ['cd "$HOME"'] + [f"echo {shlex.quote(x)}" for x in greeting(folders)] + ["echo", 'exec "${SHELL:-/bin/sh}"']
    return "\n".join(lines) + "\n"


# terminal -> what comes before the command it should run
LINUX = (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("kgx", "--"), ("ptyxis", "--"), ("konsole", "-e"),
         ("xfce4-terminal", "-x"), ("mate-terminal", "-x"), ("kitty", ""), ("alacritty", "-e"), ("foot", ""),
         ("xterm", "-e"))


def linux_command(script: str) -> list[str]:
    for name, flag in LINUX:
        if found := shutil.which(name):
            return [found, *([flag] if flag else []), "/bin/sh", "-c", script]
    raise NoTerminal("No terminal program found on this PC.")


def open_window() -> subprocess.Popen | None:
    """Open it. On Windows the result is the window's process; elsewhere the terminal may live on without it."""
    folders = tool_folders()
    if os.name == "nt":
        return _open_windows(folders)
    env = environment(folders)
    if sys.platform == "darwin":
        file = user_tools_dir().parent / "OPxFlasher terminal.command"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("#!/bin/sh\n" + shell_script(folders), "utf-8")
        file.chmod(0o755)
        argv = ["/usr/bin/open", "-a", "Terminal", str(file)]
    else:
        argv = linux_command(shell_script(folders))
    subprocess.Popen(argv, env=env, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return None


def _open_windows(folders: list[Path]) -> subprocess.Popen:
    import ctypes

    inside = getattr(sys, "_MEIPASS", None)
    dll_folder = ctypes.windll.kernel32.SetDllDirectoryW
    if inside:  # a new process takes over the app's DLL folder: programs started there would load the app's DLLs
        dll_folder(None)
    try:
        return subprocess.Popen(windows_command(folders), env=environment(folders), cwd=Path.home(),
                                creationflags=subprocess.CREATE_NEW_CONSOLE)
    finally:
        if inside:
            dll_folder(inside)
