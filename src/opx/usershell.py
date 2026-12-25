"""The Command Prompt page: adb and fastboot commands the user types, run inside the app.

Nothing typed goes to a shell of the PC. The line is split here and only adb and fastboot are started, directly, so
`del`, `format C:` or `&& something` can't do anything. Before a command runs, `check` says no to the few that this
app never does (locking the bootloader, writing the phone's identity partitions) and asks about those that erase the
phone or can leave it dead. That goes for fastboot. adb commands aren't checked: `adb shell` with root can do anything.

No Qt in here: gui/console_page.py shows it.
"""

from __future__ import annotations

import codecs
import os
import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from opx import cmdwindow, tools

OWN = ("help", "cls", "clear", "cd")  # what the page does itself

# fastboot partitions that decide whether the phone starts at all: a wrong one leaves nothing to repair it with
BOOT_CHAIN = re.compile(r"(xbl|abl|tz|hyp|devcfg|keymaster|uefi|cpucp|aop|shrm|qupfw|imagefv|pvmfw|featenabler|multiimgoem)"
                        r"[a-z_]*", re.I)
WIPES = ("userdata", "metadata", "cache")


class NotRecognised(ValueError):
    pass


@dataclass
class Command:
    tool: str  # "adb", "fastboot" or one of OWN
    args: list[str]
    rest: str = ""  # everything after the first word, as typed

    @property
    def shell(self) -> bool:
        """`adb shell` with nothing to run: a shell on the phone, to type in."""
        return self.tool == "adb" and _after_options(self.args) == ["shell"]


def split(line: str) -> list[tuple[str, bool]]:
    """Words, and whether one was quoted. As Windows does it: a backslash is just that (C:\\ROMs\\boot.img), except
    before a double quote."""
    words, word, quote, quoted, started = [], "", "", False, False
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\" and quote == '"' and line[i + 1:i + 2] == '"':
                word += '"'
                i += 1
            elif c == quote:
                quote = ""
            else:
                word += c
        elif c in "\"'":
            quote, quoted, started = c, True, True
        elif c.isspace():
            if started:
                words.append((word, quoted))
            word, quoted, started = "", False, False
        else:
            word += c
            started = True
        i += 1
    if quote:
        raise NotRecognised(f"A closing {quote} is missing.")
    if started:
        words.append((word, quoted))
    return words


def parse(line: str) -> Command | None:
    """None for an empty line; NotRecognised says what's wrong with one that can't run here."""
    words = split(line)
    if not words:
        return None
    first = words[0][0]
    name = re.sub(r"^\.[\\/]", "", first).lower().removesuffix(".exe")
    rest = line.strip()[len(first):].strip() if not words[0][1] else " ".join(w for w, _ in words[1:])
    if name in OWN:
        return Command(name, [w for w, _ in words[1:]], rest)
    if name not in ("adb", "fastboot"):
        raise NotRecognised(f"'{first}' is not recognised as a command. Only adb and fastboot work here. Type help.")
    args = [w for w, _ in words[1:]]
    if _after_options(args)[:1] != ["shell"]:  # there, the phone's shell knows what to do with them
        odd = next((w for w, quoted in words[1:] if not quoted and re.search(r"[|<>;]|&&|^&$", w)), None)
        if odd:
            raise NotRecognised(f"'{odd}' doesn't work here: one adb or fastboot command at a time, without | > < or &&.")
    return Command(name, args, rest)


def _after_options(args: list[str]) -> list[str]:
    """adb's arguments without its own options in front (-s SERIAL, -d, -e ...)."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-s", "-t", "-H", "-P", "-L", "--one-device") else 1
    return args[i:]


# --- what may run -------------------------------------------------------------------------


@dataclass
class Verdict:
    refuse: str = ""
    ask: str = ""


def writes(cmd: Command) -> bool:
    """May this fastboot command be in the middle of a write? (getvar, devices, reboot aren't.)"""
    return cmd.tool == "fastboot" and any(
        a in ("flash", "flash:raw", "erase", "format", "-w", "update", "flashall", "wipe-super", "flashing", "oem")
        or a.startswith("format:") or a.endswith("-logical-partition") for a in _commands(cmd.args))


def _partition(name: str) -> str:
    return re.sub(r"_[ab]$", "", name.split(":")[0].lower())


def _commands(args: list[str]) -> list[str]:
    """fastboot's words in lower case without its options, which may stand anywhere (flash --slot a boot x.img)."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "-w" or not a.startswith("-"):
            out.append(a.lower())
        elif a in ("-s", "-S", "-b", "-n", "-c", "-t", "--slot", "--fs-options", "--base", "--cmdline", "--kernel-offset",
                   "--ramdisk-offset", "--tags-offset", "--dtb", "--dtb-offset", "--page-size", "--header-version",
                   "--os-version", "--os-patch-level"):
            i += 1
        i += 1
    return out


def check(cmd: Command, never_flash: Callable[[str], bool]) -> Verdict:
    if cmd.tool != "fastboot":
        return Verdict()
    args = _commands(cmd.args)
    asks: list[str] = []
    for i, a in enumerate(args):  # several commands may follow each other in one line
        follow = args[i + 1:i + 2]
        if (a == "flashing" and follow and follow[0].startswith("lock")) or (
                a == "oem" and any("lock" in x and "unlock" not in x for x in args[i + 1:])):
            return Verdict(refuse="OPxFlasher doesn't lock bootloaders: with anything custom left on it, the phone won't "
                                  "start again, and it can't be repaired from here.")
        if (a == "flashing" and follow and follow[0].startswith("unlock")) or (
                a == "oem" and any("unlock" in x for x in args[i + 1:])):
            asks.append("Unlocking the bootloader erases everything on the phone.")
        writes = a in ("flash", "erase", "format", "flash:raw") or a.startswith("format:")
        if writes and follow:
            part = _partition(follow[0])
            if part in WIPES and a in ("flash", "flash:raw") and never_flash(part):
                return Verdict(refuse=f"OPxFlasher never writes {part}: that's the data on the phone.")
            if part in WIPES:
                asks.append(f"This erases {part}: apps, photos and files on the phone are lost.")
            elif never_flash(part):
                return Verdict(refuse=f"OPxFlasher never writes or erases {part}: it holds what makes this phone itself "
                                      "(IMEI, calibration, serial), and nobody else's copy fits.")
            elif BOOT_CHAIN.fullmatch(part):
                asks.append(f"{part} starts the phone. A wrong image, or none, leaves it dead: only a service centre can "
                            "repair that.")
            elif a != "flash" and a != "flash:raw":
                asks.append(f"This erases {part}.")
        if a in ("-w", "wipe-super", "update", "flashall"):
            asks.append({"-w": "-w erases everything on the phone: apps, photos and files.",
                         "wipe-super": "This empties super: the phone has no system until a whole ROM is flashed."}.get(
                a, f"{a} writes a whole ROM without OPxFlasher's checks. The Flash ROM page does that with them."))
        if a in ("delete-logical-partition", "resize-logical-partition"):
            asks.append("This changes the system partitions: the phone may not start until a whole ROM is flashed.")
    return Verdict(ask="\n".join(dict.fromkeys(asks)))


def argv(cmd: Command, columns: int = 100) -> list[str]:
    """What's really started. `adb shell` gets a terminal on the phone (-tt: ours isn't one), so that the prompt, su
    and Ctrl+C work, and is told how wide the page is."""
    prefix = tools.find_tool(cmd.tool)
    args = list(cmd.args)
    if cmd.shell:
        args += ["-e", "none", "-tt", f"stty cols {columns} rows 40 2>/dev/null; exec sh -i"]
    elif cmd.tool == "adb" and _after_options(args)[:1] == ["shell"]:
        at = len(args) - len(_after_options(args)) + 1
        if args[at:at + 1] == ["-t"]:
            args[at] = "-tt"
    return [*prefix, *args]


# --- the running command --------------------------------------------------------------------


class Session:
    """One command, running. `arrived` is called from a thread of its own when there's something to `take()`, also at
    the end; `done` says whether it is over and everything was taken."""

    FULL = 512 * 1024  # a flood (logcat) waits in the pipe instead of in memory until the page has shown the rest

    def __init__(self, cmd: Command, cwd: Path, arrived: Callable[[], None], columns: int = 100):
        self.cmd = cmd
        self.arrived = arrived
        self._free = threading.Event()
        if cmd.tool == "fastboot":  # as a flash does: no other fastboot of this app gets in between
            held = threading.Event()
            threading.Thread(target=self._hold, args=(held,), daemon=True).start()
            if not held.wait(4):
                self._free.set()
                raise tools.PhoneBusy("OPxFlasher is talking to the phone. Try again in a moment.")
        env = cmdwindow.environment(cmdwindow.tool_folders())
        env["TERM"] = "dumb"  # the phone's shell gets it: no colours or cursor tricks, please
        try:
            self.proc = subprocess.Popen(argv(cmd, columns), cwd=cwd, env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **tools.no_window())
        except BaseException:
            self._free.set()
            raise
        self._room = threading.Condition()
        self._data = bytearray()
        self._over = False
        self._decode = codecs.getincrementaldecoder("utf-8")("replace")
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._wait, daemon=True).start()

    def _hold(self, held: threading.Event) -> None:
        with tools.exclusive_fastboot():
            held.set()
            self._free.wait()

    def _read(self) -> None:
        fd = self.proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 65536)
            except (OSError, ValueError):
                chunk = b""
            with self._room:
                if not chunk:
                    self._over = True
                    break
                self._data += chunk
                full = len(self._data) >= self.FULL
            self.arrived()
            if full:
                with self._room:
                    self._room.wait_for(lambda: len(self._data) < self.FULL)
        self.arrived()

    def _wait(self) -> None:
        """The end of the command, not of its output: an adb server it started may keep that open for ever."""
        self.proc.wait()
        self._free.set()
        with self._room:
            self._room.wait_for(lambda: self._over, timeout=1.5)
            self._over = True
        self.arrived()

    def take(self) -> str:
        with self._room:
            data = bytes(self._data)
            self._data.clear()
            self._room.notify_all()
        return self._decode.decode(data)

    @property
    def done(self) -> bool:
        with self._room:
            return self._over and not self._data and self.proc.poll() is not None

    @property
    def code(self) -> int | None:
        return self.proc.poll()

    def send(self, text: str) -> None:
        try:
            self.proc.stdin.write(text.encode("utf-8"))
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass  # it ended meanwhile

    def end_input(self) -> None:
        """Ctrl+D."""
        if self.cmd.shell:
            self.send("\x04")
        else:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def interrupt(self) -> None:
        """Ctrl+C: for the program on the phone when a shell is open there, else for the command itself."""
        if self.cmd.shell:
            self.send("\x03")
        else:
            self.stop()

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()


class Screen:
    """Turns what a terminal would get into lines: \\r goes back to the start, \\b one to the left, escape codes for
    colours are dropped. Programs that draw the whole screen (vi, top) aren't for this."""

    TOKENS = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[^\[\]()]"
                        r"|[^\x00-\x1f\x7f]+|[\x00-\x1a\x1c-\x1f\x7f]")
    HALF = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[()])?$")
    LONGEST = 16_000

    def __init__(self):
        self.line = ""
        self._at = 0
        self._rest = ""

    def feed(self, text: str) -> list[str]:
        """The lines that are finished now. What isn't is in `line`."""
        text = self._rest + text
        half = self.HALF.search(text)
        self._rest = text[half.start():] if half and len(text) - half.start() < 200 else ""
        if self._rest:
            text = text[:half.start()]
        out: list[str] = []
        for m in self.TOKENS.finditer(text):
            t = m[0]
            if t >= " " and t != "\x7f":
                self.line = self.line[:self._at].ljust(self._at) + t + self.line[self._at + len(t):]
                self._at += len(t)
                if len(self.line) < self.LONGEST:
                    continue
                t = "\n"
            if t == "\n":
                out.append(self.line.rstrip())
                self.line, self._at = "", 0
            elif t == "\r":
                self._at = 0
            elif t == "\b":
                self._at = max(0, self._at - 1)
            elif t == "\t":
                self._at += 8 - self._at % 8
                self.line = self.line.ljust(self._at)
            elif t.startswith("\x1b["):
                n = int(re.sub(r"\D.*", "", t[2:]) or 0)
                if t[-1] == "K":
                    self.line = self.line[:self._at] if n == 0 else "" if n == 2 else self.line
                elif t[-1] == "C":
                    self._at = min(self._at + max(1, n), self.LONGEST)
                elif t[-1] == "D":
                    self._at = max(0, self._at - max(1, n))
        return out
