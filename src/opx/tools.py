"""Locating and running adb / fastboot.

Lookup order for each tool:
  1. OPX_ADB / OPX_FASTBOOT environment variables (a path, or a command
     line such as "python fake_adb.py" for testing)
  2. a ``platform-tools`` folder next to the application
  3. the per-user tools folder filled by ``opx tools fetch``
  4. the system PATH

Commands are always passed as argument lists, never through a local shell.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

GOOGLE_PLATFORM_TOOLS = {
    "win32": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
    "darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
}
# Google keeps every release at platform-tools_r<version>-<os>.zip. 35.0.2 flashed the OnePlus 13 end to end;
# a 37.0.3 fastboot was seen asking its bootloader for `fetch` before every write (refused, nothing written).
KNOWN_GOOD_PLATFORM_TOOLS = "35.0.2"
_OS_NAME = {"win32": "windows", "linux": "linux", "darwin": "darwin"}


def platform_tools_url(key: str, version: str | None = None) -> str:
    if not version:
        return GOOGLE_PLATFORM_TOOLS[key]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"Not a platform-tools version: {version}")
    return f"https://dl.google.com/android/repository/platform-tools_r{version}-{_OS_NAME[key]}.zip"

_EXE = ".exe" if os.name == "nt" else ""


class ToolNotFound(RuntimeError):
    pass


class PhoneBusy(RuntimeError):
    """Another part of OPxFlasher is flashing the phone: no other fastboot commands meanwhile."""


# One fastboot command at a time, and none from other threads while a flash runs. A second fastboot
# process asking the bootloader questions in the middle of a transfer (the phone panel filling in its
# details, say) is exactly what a flaky USB link doesn't survive.
_FASTBOOT_IO = threading.RLock()
_flash_owner: int | None = None


@contextmanager
def exclusive_fastboot():
    """While this is held, only the holding thread may run fastboot; the others get PhoneBusy."""
    global _flash_owner
    with _FASTBOOT_IO:  # wait for a command another thread already started
        previous, _flash_owner = _flash_owner, threading.get_ident()
    try:
        yield
    finally:
        _flash_owner = previous


def user_tools_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "OPxFlasher" / "platform-tools"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):  # packaged build
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def bundled_tools_dir() -> Path:
    """adb and fastboot inside the portable builds (packaging/build.py puts them there)."""
    return Path(__file__).resolve().parent / "platform-tools"


def tested_fastboot_dir() -> Path:
    """The known-good fastboot, kept next to the current one for when a bootloader can't work with that."""
    return user_tools_dir().parent / f"fastboot-{KNOWN_GOOD_PLATFORM_TOOLS}"


def tools_version(folder: Path) -> str:
    """The release a platform-tools folder holds, from Google's source.properties ("" when unknown)."""
    try:
        text = (folder / "source.properties").read_text("utf-8", "replace")
    except OSError:
        return ""
    m = re.search(r"^Pkg\.Revision\s*=\s*([\d.]+)", text, re.M)
    return m[1] if m else ""


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split(".") if x.isdigit())


CHOSEN = "opx-chosen"  # marks a release the owner picked in "Replace platform-tools": never swapped for ours


def install_bundled_tools(source: Path | None = None) -> str:
    """Put the built-in adb and fastboot in the per-user folder when it has none, or an older release.

    They run from there, not from inside the app: the one-file .exe unpacks to a temporary folder that couldn't
    be cleaned up while the adb server runs from it. Returns the release installed, "" when nothing changed.
    """
    source = source or bundled_tools_dir()
    if not (source / f"fastboot{_EXE}").is_file():
        return ""
    tested = source / "tested"
    if tested.is_dir() and not (tested_fastboot_dir() / f"fastboot{_EXE}").is_file():
        _install_folder(tested, tested_fastboot_dir())
    dest, new = user_tools_dir(), tools_version(source)
    complete = all((dest / f"{n}{_EXE}").is_file() for n in ("adb", "fastboot"))
    if complete and ((dest / CHOSEN).exists() or _numbers(tools_version(dest)) >= _numbers(new)):
        return ""
    _install_folder(source, dest, skip=("tested",))
    return new


def tested_fastboot(current: Tool) -> Tool | None:
    """The known-good fastboot, unless it's missing or already the one in use."""
    path = tested_fastboot_dir() / f"fastboot{_EXE}"
    if not path.is_file() or current.prefix == [str(path)]:
        return None
    return Tool("fastboot", current.serial, [str(path)])


def _install_folder(src: Path, dest: Path, skip: tuple[str, ...] = ()) -> None:
    """Copy a tools folder into place whole: a failed copy never leaves half of one behind."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fresh = dest.with_name(dest.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copytree(src, fresh, ignore=shutil.ignore_patterns(*skip) if skip else None)
    if os.name != "nt":
        for name in ("adb", "fastboot"):
            if (fresh / name).exists():
                (fresh / name).chmod(0o755)
    if dest.exists():
        # an adb server started from this folder keeps adb.exe locked on Windows: stop it first
        old_adb = dest / f"adb{_EXE}"
        if old_adb.is_file():
            try:
                subprocess.run([str(old_adb), "kill-server"], stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                               **no_window())
            except (OSError, subprocess.SubprocessError):
                pass
        shutil.rmtree(dest)
    fresh.replace(dest)


def _candidates(name: str) -> list[Path]:
    dirs = [app_dir() / "platform-tools"]
    # An AppImage runs from a read-only mount; look next to the .AppImage file instead.
    if os.environ.get("APPIMAGE"):
        dirs.append(Path(os.environ["APPIMAGE"]).resolve().parent / "platform-tools")
    dirs.append(user_tools_dir())
    return [d / f"{name}{_EXE}" for d in dirs]


def missing_tools(names: tuple[str, ...] = ("adb", "fastboot")) -> list[str]:
    """Which of adb / fastboot can't be found (checked at start-up)."""
    out = []
    for name in names:
        try:
            find_tool(name)
        except ToolNotFound:
            out.append(name)
    return out


def find_tool(name: str) -> list[str]:
    """Return the command prefix for ``adb`` or ``fastboot``."""
    env = os.environ.get(f"OPX_{name.upper()}")
    if env:
        if os.name == "nt":  # posix=False keeps quotes around paths; drop them
            return [part.strip('"') for part in shlex.split(env, posix=False)]
        return shlex.split(env)
    for path in _candidates(name):
        if path.is_file():
            return [str(path)]
    found = shutil.which(name)
    if found:
        return [found]
    raise ToolNotFound(
        f"{name} not found. Run 'opx tools fetch' to download Google's platform-tools, "
        f"or put {name} on your PATH."
    )


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class Tool:
    """A thin wrapper around adb or fastboot, optionally bound to one serial."""

    def __init__(self, name: str, serial: str | None = None, prefix: list[str] | None = None):
        self.name = name
        self.serial = serial
        self.prefix = prefix if prefix is not None else find_tool(name)

    def bind(self, serial: str) -> Tool:
        return Tool(self.name, serial, self.prefix)

    def argv(self, *args: str) -> list[str]:
        cmd = list(self.prefix)
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd + list(args)

    def run(self, *args: str, timeout: float = 30) -> Result:
        if self.name != "fastboot":
            return self._run(args, timeout)
        if _flash_owner not in (None, threading.get_ident()):
            raise PhoneBusy("the phone is being flashed")
        with _FASTBOOT_IO:
            return self._run(args, timeout)

    def _run(self, args: tuple[str, ...], timeout: float) -> Result:
        """Run to the end. The output is read as it comes, so the terminal can show it live."""
        console, key = _console_for(self.name, args)
        try:
            # `adb shell` reads its stdin: as an MCP server ours is the AI program talking to us
            proc = subprocess.Popen(self.argv(*args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, **no_window())
        except OSError:
            if console is not None:
                console.end(key, -1)
            raise
        parts: tuple[list[bytes], list[bytes]] = ([], [])

        def read(pipe, into: list[bytes]) -> None:
            with pipe:
                while data := pipe.read1(65536):
                    into.append(data)
                    if console is not None:
                        console.output(key, data)

        readers = [threading.Thread(target=read, args=(pipe, into), daemon=True)
                   for pipe, into in zip((proc.stdout, proc.stderr), parts, strict=True)]
        deadline = time.monotonic() + timeout
        try:
            for t in readers:
                t.start()
            try:
                _ended(proc, readers[0], deadline)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                if console is not None:
                    console.end(key, 124)
                return Result(124, "", f"{self.name} timed out after {timeout}s")
            for t in readers:  # it ended; an adb server it started can keep the pipes open, so not for ever
                t.join(max(1.0, deadline - time.monotonic()))
        except BaseException:
            proc.kill()
            if console is not None:
                console.end(key, -1)
            raise
        if console is not None:
            console.end(key, proc.returncode)
        out, err = (b"".join(p).decode("utf-8", "replace") for p in parts)
        return Result(proc.returncode, out, err)

    def popen(self, *args: str) -> subprocess.Popen:
        console, key = _console_for(self.name, args)
        return _Watched(console, key, self.argv(*args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, **no_window())


_console = None  # opx.console.Console while something shows the commands (the app's terminal)
_quietly = threading.local()


def show_commands(console) -> None:
    """Report every command and its output to `console` from now on (None: to nobody)."""
    global _console
    _console = console


def fastboot_elsewhere() -> bool:
    """Is a fastboot running that OPxFlasher didn't start (a flash typed in a command window, say)? Asking the
    bootloader questions in the middle of that is what a flaky USB link doesn't survive."""
    with _FASTBOOT_IO:  # none of ours while this is held
        try:
            return f"fastboot{_EXE}" in _running_programs()
        except (OSError, subprocess.SubprocessError, ValueError):
            return False


def _running_programs() -> set[str]:
    if os.name == "nt":
        return _windows_programs()
    if sys.platform == "darwin":
        out = subprocess.run(["/bin/ps", "-axco", "command"], capture_output=True, text=True, timeout=5).stdout
        return {line.strip() for line in out.splitlines()}
    names = set()
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            names.add(comm.read_text("utf-8", "replace").strip())
        except OSError:
            continue  # it ended meanwhile
    return names


def _windows_programs() -> set[str]:
    """Names of the running programs, from Windows itself (tasklist would take a second every time)."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    for step in (k32.Process32FirstW, k32.Process32NextW):
        step.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        step.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, wintypes.HANDLE(-1).value):
        raise OSError("no process list")
    try:
        entry, names = Entry(), set()
        entry.dwSize = ctypes.sizeof(Entry)
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            names.add(entry.szExeFile.lower())
            more = k32.Process32NextW(snap, ctypes.byref(entry))
        return names
    finally:
        k32.CloseHandle(snap)


@contextmanager
def quietly():
    """Commands of this thread aren't shown: the look for phones every few seconds."""
    before, _quietly.on = getattr(_quietly, "on", False), True
    try:
        yield
    finally:
        _quietly.on = before


def _console_for(name: str, args):
    if _console is None or getattr(_quietly, "on", False):
        return None, 0
    return _console, _console.start(name, args)


class _Watched(subprocess.Popen):
    """A command whose output goes to the caller (a partition being read, a copy); the terminal hears when it ends."""

    def __init__(self, console, key, *args, **kwargs):
        self._opx = (console, key)
        try:
            super().__init__(*args, **kwargs)
        except BaseException:
            if console is not None:
                console.end(key, -1)
            raise

    def _report(self, code):
        if code is not None and self._opx[0] is not None:
            (console, key), self._opx = self._opx, (None, 0)
            console.end(key, code)
        return code

    def poll(self):
        return self._report(super().poll())

    def wait(self, timeout=None):
        return self._report(super().wait(timeout))


def _ended(proc: subprocess.Popen, reader: threading.Thread, deadline: float) -> None:
    """Wait for the command to end. Outside Windows, Popen.wait(timeout) looks only every 50 ms, which doubles the time
    of a short command; its output ends at the same moment as the command, so that's what is waited for. Not only that:
    an adb server it started can keep the output open after the command itself is gone."""
    while os.name != "nt" and reader.is_alive() and proc.poll() is None and time.monotonic() < deadline:
        reader.join(0.05)
    proc.wait(timeout=max(0.001, deadline - time.monotonic()))


def no_window() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def fetch_platform_tools(dest: Path | None = None, progress=None, version: str | None = None) -> Path:
    """Download Google's official platform-tools into the per-user folder.

    The portable builds bring adb and fastboot with them; this is for the pipx install, and for changing
    to another release.
    """
    if sys.platform.startswith("win"):
        key = "win32"
    elif sys.platform == "darwin":
        key = "darwin"
    elif sys.platform.startswith("linux"):
        key = "linux"
    else:
        raise RuntimeError("Automatic download supports Windows, Linux and macOS only.")
    url = platform_tools_url(key, version)
    dest = dest or user_tools_dir()
    dest.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "platform-tools.zip"
        with urllib.request.urlopen(url, timeout=60) as resp, open(zip_path, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while chunk := resp.read(1 << 20):
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.namelist():
                target = (Path(tmp) / member).resolve()
                if not target.is_relative_to(Path(tmp).resolve()):
                    raise RuntimeError(f"Unsafe path in archive: {member}")
            zf.extractall(tmp)
        src = Path(tmp) / "platform-tools"
        if not (src / f"fastboot{_EXE}").is_file():
            raise RuntimeError(f"The download from {url} has no fastboot in it.")
        if version:
            (src / CHOSEN).write_text(f"{version}\n", "utf-8")
        _install_folder(src, dest)
    return dest
