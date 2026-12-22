"""What OPxFlasher runs, as it runs: every adb and fastboot command with its live output.

`tools.Tool` reports here when somebody listens (the app's terminal). Commands arrive from several threads; one
is shown at a time and the others wait their turn, so their output never mixes. Questions asked over and over
while waiting for the phone (`fastboot devices`, `getvar is-userspace`) are shown once.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

# kinds of text: "cmd" the command, "out" its output, "end" how it ended, "note" OPxFlasher's own messages
Listener = Callable[[str, str], None]

MAX_LINES = 40  # of one command's output; the rest is counted (getprop alone is over a thousand lines)
ASKING = ("devices", "getvar", "shell", "get-state")  # commands that only ask, and can repeat
RECENT = 3


@dataclass
class _Command:
    line: str
    asks: bool
    started: float
    held: list[tuple[str, str]] = field(default_factory=list)  # not shown yet
    text: str = ""  # the whole output, to recognise the same answer (asking commands only)
    lines: int = 0
    dropped: int = 0
    ended: bool = False


def command_line(name: str, args) -> str:
    """The command as you'd type it. The serial is left out: it's private, and there's one phone."""
    words = [f'"{a}"' if (" " in a or not a) else a for a in map(str, args)]
    return " ".join([name, *words])


class Console:
    def __init__(self, listener: Listener):
        self.listener = listener
        self._lock = threading.RLock()
        self._running: OrderedDict[int, _Command] = OrderedDict()
        self._next = 0
        self._recent: OrderedDict[str, str] = OrderedDict()  # asked lately -> the answer
        self._at_line_start = True

    # --- called by tools.Tool -------------------------------------------------

    def start(self, name: str, args) -> int:
        with self._lock:
            self._next += 1
            args = [str(a) for a in args]
            cmd = _Command(command_line(name, args), bool(args) and args[0] in ASKING, time.monotonic())
            self._running[self._next] = cmd
            if not cmd.asks or cmd.line not in self._recent:
                self._show(cmd, "cmd", cmd.line)
            return self._next

    def output(self, key: int, data: bytes) -> None:
        text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        with self._lock:
            cmd = self._running.get(key)
            if cmd is None or not text:
                return
            if cmd.asks:
                cmd.text += text
                if cmd.line in self._recent:
                    return  # asked before: shown at the end, if the answer changed
            self._show(cmd, "out", self._limit(cmd, text))

    def end(self, key: int, code: int | None) -> None:
        with self._lock:
            cmd = self._running.get(key)
            if cmd is None or cmd.ended:
                return
            took = time.monotonic() - cmd.started
            if cmd.asks and cmd.line in self._recent:
                if self._recent[cmd.line] == cmd.text:
                    self._close(key, cmd)
                    return
                self._show(cmd, "cmd", cmd.line)
                self._show(cmd, "out", self._limit(cmd, cmd.text))
            if cmd.asks:
                self._recent[cmd.line] = cmd.text
                while len(self._recent) > RECENT:
                    self._recent.popitem(last=False)
            else:
                self._recent.clear()  # something was done: asking again is news
            if cmd.dropped:
                self._show(cmd, "end", f"({cmd.dropped} more lines)")
            if code or took >= 1:
                self._show(cmd, "end", (f"failed ({code}), " if code else "") + f"{took:.1f} s")
            self._close(key, cmd)

    # --- called by the app ----------------------------------------------------

    def note(self, text: str) -> None:
        """One of OPxFlasher's own messages, between the commands."""
        with self._lock:
            self._emit("note", text)

    def running(self) -> tuple[str, float] | None:
        """(the command shown now, seconds so far), None when nothing runs."""
        with self._lock:
            cmd = next(iter(self._running.values()), None)
            return (cmd.line, time.monotonic() - cmd.started) if cmd is not None else None

    # --- order ----------------------------------------------------------------

    @staticmethod
    def _limit(cmd: _Command, text: str) -> str:
        room = MAX_LINES - cmd.lines
        parts = text.splitlines(keepends=True)
        kept = parts[:max(0, room)]
        cmd.lines += sum(p.endswith("\n") for p in kept)
        cmd.dropped += sum(p.endswith("\n") for p in parts[len(kept):])
        return "".join(kept)

    def _show(self, cmd: _Command, kind: str, text: str) -> None:
        if not text:
            return
        if next(iter(self._running.values()), cmd) is cmd:
            self._emit(kind, text)
        else:
            cmd.held.append((kind, text))

    def _close(self, key: int, cmd: _Command) -> None:
        cmd.ended = True
        # the front of the queue is done: the next one takes over, with what it said meanwhile
        while self._running:
            first = next(iter(self._running))
            if not self._running[first].ended:
                break
            for kind, text in self._running.pop(first).held:
                self._emit(kind, text)
        front = next(iter(self._running.values()), None)
        if front is not None and front.held:
            held, front.held = front.held, []
            for kind, text in held:
                self._emit(kind, text)

    def _emit(self, kind: str, text: str) -> None:
        if kind == "out":
            self.listener("out", text)
            self._at_line_start = text.endswith("\n")
            return
        self.listener(kind, ("" if self._at_line_start else "\n") + text + "\n")
        self._at_line_start = True
