"""Connecting OPxFlasher to an AI program: where each one keeps its MCP servers, and how to add ours.

One click for the programs with a simple settings file (the old file is kept as .bak); for the others the command
of their own that adds a server. Nothing here talks to the AI: the program starts `OPxFlasher mcp` itself.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from opx import safefile
from opx.mcp_server import server_command

NAME = "opxflasher"
START_SECONDS = 60  # the one-file .exe unpacks itself first; Codex gives a server 10 s otherwise
TOOL_SECONDS = 600


@dataclass(frozen=True)
class Client:
    key: str
    title: str
    how: str  # "json", "toml": we add the entry; "command": the user pastes a command
    after: str  # what to do once it's added
    asks: bool = True  # the user is asked in the program itself; False: OPxFlasher shows its own window
    local: bool = False  # runs models on this PC


CLIENTS = [
    Client("claude", "Claude Desktop", "json", "Close Claude completely (also in the system tray) and open it again."),
    Client("claude-code", "Claude Code", "command", "Start claude again; /mcp shows opxflasher."),
    Client("codex", "Codex / ChatGPT desktop app", "toml", "Start Codex again, or restart the extension in the ChatGPT "
                                                           "app. The app, the command line and the editor extension "
                                                           "share this setting."),
    Client("lmstudio", "LM Studio", "json", "Turn on opxflasher under Program > Integrations and pick a model that can "
                                            "use tools.", asks=False, local=True),
    Client("anythingllm", "AnythingLLM", "json", "Open Agent Skills and press Refresh. In a chat, start with @agent.",
           asks=False, local=True),
    Client("hermes", "Hermes Agent", "command", "Say yes to the tools it finds, then /reload-mcp in Hermes.",
           asks=False, local=True),
    Client("openclaw", "OpenClaw", "command", "It's there from the next message on; openclaw mcp doctor opxflasher "
                                              "--probe checks it.", asks=False, local=True),
    Client("cursor", "Cursor", "json", "Turn on opxflasher under Settings > MCP."),
]


def client(key: str) -> Client:
    for c in CLIENTS:
        if c.key == key:
            return c
    raise ValueError(f"Unknown program {key!r}. Known: {', '.join(c.key for c in CLIENTS)}")


def _roaming() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))


def _claude_desktop() -> Path:
    plain = _roaming() / "Claude" / "claude_desktop_config.json"
    if os.name == "nt":  # installed as a Store package, Claude gets a private copy of AppData
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        for folder in sorted((local / "Packages").glob("Claude_*/LocalCache/Roaming/Claude")):
            if (folder / plain.name).exists() or not plain.exists():
                return folder / plain.name
    return plain


def config_path(c: Client) -> Path | None:
    """The settings file the entry goes in (None: the program has a command for it)."""
    return {
        "claude": _claude_desktop,
        "codex": lambda: Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml",
        "lmstudio": lambda: Path.home() / ".lmstudio" / "mcp.json",
        "anythingllm": lambda: _roaming() / "anythingllm-desktop" / "storage" / "plugins" /
        "anythingllm_mcp_servers.json",
        "cursor": lambda: Path.home() / ".cursor" / "mcp.json",
    }.get(c.key, lambda: None)()


def installed(c: Client) -> bool:
    """Does this program seem to be on this PC?"""
    import shutil

    if c.key == "hermes":
        home = Path(os.environ.get("HERMES_HOME") or (Path(os.environ.get("LOCALAPPDATA", "")) / "hermes"
                                                      if os.name == "nt" else Path.home() / ".hermes"))
        return home.is_dir() or bool(shutil.which("hermes"))
    if c.key == "openclaw":
        return (Path.home() / ".openclaw").is_dir() or bool(shutil.which("openclaw"))
    if c.key == "claude-code":
        return bool(shutil.which("claude")) or (Path.home() / ".claude.json").exists()
    if c.key == "anythingllm":
        return (_roaming() / "anythingllm-desktop").is_dir()
    return config_path(c).parent.is_dir()


def entry(c: Client) -> dict:
    """command + args. --confirm: OPxFlasher shows the apps and asks. For programs that run tools without asking, and
    for local models: LM Studio does ask, but shows only the call, and a small model may not have shown the list."""
    cmd = server_command()
    return {"command": cmd["command"], "args": cmd["args"] + ([] if c.asks else ["--confirm"])}


def _quoted(text: str) -> str:
    """One argument for PowerShell, cmd and sh alike."""
    return f'"{text}"' if re.search(r"[^\w.:/\\=-]", text) else text


def snippet(c: Client) -> str:
    """What to paste: the program's own command, or the entry for its settings file."""
    e = entry(c)
    words = [_quoted(w) for w in (e["command"], *e["args"])]
    if c.key == "claude-code":
        return f"claude mcp add --scope user {NAME} -- {' '.join(words)}"
    if c.key == "hermes":  # --args takes the rest of the line
        return (f"hermes mcp add {NAME} --connect-timeout {START_SECONDS} --command {words[0]} "
                f"--args {' '.join(words[1:])}")
    if c.key == "openclaw":
        return (f"openclaw mcp add {NAME} --command {words[0]} " + " ".join(f"--arg={w}" for w in words[1:])
                + f" --connect-timeout {START_SECONDS} --timeout {TOOL_SECONDS} --approval prompt")
    if c.how == "toml":
        return _toml(e)
    return json.dumps({"mcpServers": {NAME: e}}, indent=2)


def _toml(e: dict) -> str:
    # a JSON string is a valid TOML basic string: backslashes in a Windows path are doubled in both
    ask = "".join(f'\n[mcp_servers.{NAME}.tools.{t}]\napproval_mode = "prompt"\n'
                  for t in ("debloat_apply", "send_to_op_debloater"))
    return (f"[mcp_servers.{NAME}]\ncommand = {json.dumps(e['command'], ensure_ascii=False)}\n"
            f"args = {json.dumps(e['args'])}\nstartup_timeout_sec = {START_SECONDS}\n"
            f"tool_timeout_sec = {TOOL_SECONDS}\n{ask}")


def _read_json(path: Path) -> dict:
    text = path.read_text("utf-8-sig")
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise ValueError(f"{path} isn't valid JSON ({e}); fix it or add the entry by hand.") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} doesn't hold a JSON object; add the entry by hand.")
    return data


def _with_toml(text: str, e: dict) -> str:
    """The file with our tables in it, everything else untouched."""
    kept, ours = [], False
    for line in text.splitlines(keepends=True):
        if re.match(r"\s*\[", line):
            ours = bool(re.match(rf'\s*\[\s*mcp_servers\s*\.\s*"?{NAME}"?\s*[.\]]', line))
        if not ours:
            kept.append(line)
    rest = "".join(kept).rstrip("\n")
    new = (rest + "\n\n" if rest else "") + _toml(e)
    try:
        import tomllib
    except ImportError:  # Python 3.10; the portable builds have it
        if re.search(r"^\s*mcp_servers\s*[.=]", rest, re.M):
            raise ValueError("its MCP servers are written in a way OPxFlasher doesn't change") from None
        return new
    before, after = tomllib.loads(text), tomllib.loads(new)
    before.setdefault("mcp_servers", {}).pop(NAME, None)
    after["mcp_servers"].pop(NAME)
    if before != after:
        raise ValueError("other settings would have changed")
    return new


def add(c: Client) -> tuple[Path, Path | None]:
    """Add (or update) our entry. The old file is kept as .bak. Returns (file, backup or None)."""
    path = config_path(c)
    if path is None:
        raise ValueError(f"{c.title} adds servers with a command: {snippet(c)}")
    old = path.read_text("utf-8-sig") if path.exists() else None
    if c.how == "toml":
        try:
            new = _with_toml(old or "", entry(c))
        except ValueError as e:
            raise ValueError(f"Couldn't change {path} ({e}). Nothing was changed; add the entry by hand.") from e
    else:
        data = _read_json(path) if old is not None else {}
        servers = data.get("mcpServers")
        servers = dict(servers) if isinstance(servers, dict) else {}
        had = servers.get(NAME) if isinstance(servers.get(NAME), dict) else {}
        servers[NAME] = {**had, **entry(c)}  # keeps what the program or the user added (disabled tools ...)
        data["mcpServers"] = servers
        new = json.dumps(data, indent=2, ensure_ascii=False)
    backup = None
    if old is not None:
        backup = path.with_name(path.name + ".bak")
        backup.write_text(old, "utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, "utf-8")
    safefile.move(tmp, path)
    return path, backup


def state(c: Client) -> str:
    """"connected", "old" (starts another or a deleted OPxFlasher), "ready" (installed, not connected), "missing",
    or "" for programs whose settings we don't read."""
    path = config_path(c)
    if path is not None and path.exists():
        try:
            if c.how == "toml":
                text = path.read_text("utf-8-sig")
                m = re.search(rf'^\s*\[\s*mcp_servers\s*\.\s*"?{NAME}"?\s*\]\s*$(.*?)(?=^\s*\[|\Z)', text, re.M | re.S)
                m = m and re.search(r'^\s*command\s*=\s*("(?:[^"\\]|\\.)*")', m[1], re.M)
                command = json.loads(m[1]) if m else ""
            else:
                servers = _read_json(path).get("mcpServers")
                have = servers.get(NAME) if isinstance(servers, dict) else None
                command = have.get("command", "") if isinstance(have, dict) else ""
        except (OSError, ValueError):
            command = ""
        if command:
            return "connected" if command == entry(c)["command"] else "old"
    if not installed(c):
        return "missing"
    return "ready" if path is not None else ""


def outdated() -> list[Client]:
    """Programs that start an OPxFlasher that's gone: the portable .exe has its version in its name."""
    return [c for c in CLIENTS if c.how != "command" and state(c) == "old"]
