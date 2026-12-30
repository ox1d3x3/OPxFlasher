"""OPxFlasher as an MCP server: any AI assistant that speaks MCP (Claude, Codex, or a local model in LM Studio,
AnythingLLM, Hermes, OpenClaw ...) can debloat the phone, with the same guard rails as the Apps page.

Start it with `opx mcp` (or `OPxFlasher.exe mcp`). It speaks MCP over stdio: JSON-RPC 2.0, one message per line.
No network, no other tools: only listing phones, reading apps, and removing / restoring apps for the phone's user
(reversible). Nothing here flashes, wipes or reboots anything.

What makes it work for small local models too:
- debloat_start is one call that returns the finished advice from OPxFlasher's own lists; the AI doesn't have to
  know a single package name.
- Answers are short (a phone has 400+ apps; the raw list alone fills a small model's memory) and every answer
  says what to do next. Some programs pass nothing but tools to the model: no instructions, no prompts.
- Arguments are read generously: "true", "a, b" and JSON in a string all work.

What it never leaves to the AI: protected apps, the keyboard / home screen / phone / messages app in use, and
apps that run as Android itself and that nobody has checked. Before removing, OPxFlasher asks the user itself, with
the list of apps: through the program when that can pass on a question, with --confirm else in a window of its own.
"""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time

from opx import __version__, advice, debloatlists, safefile
from opx import apps as ap

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PREVIEW_SECONDS = 24 * 3600  # a chat over Telegram may get its answer hours later; apply checks the phone again
WORK_SECONDS = 40  # most programs give up on a tool after 60 s: long jobs answer in parts
ASK_SECONDS = 280  # how long a question asked through the program itself may stay open
PAGE = 60

# Codex decides from the first 512 characters, OpenClaw passes on 2,000: the whole job comes first.
INSTRUCTIONS = (
    "Debloats an Android phone (OnePlus / OPPO / realme) connected by USB. To debloat: 1) call debloat_start; it "
    "returns the apps worth removing on THIS phone, with what each one does, and a preview_id. 2) Show the user that "
    "list and ask what they use. 3) After they agree call debloat_apply with the preview_id; put what they want to "
    "keep in except. To undo: restore_apps. Never remove anything the user hasn't agreed to.\n\n"
    "Good to know:\n"
    "- Apps are removed only for the phone's user: reversible, nothing on the system partitions changes. It can't "
    "flash, wipe or reboot.\n"
    "- Use the advice from debloat_start instead of guessing from package names. For anything it doesn't cover: "
    "scan_apps to look, explain_apps for the facts, debloat_preview for your own list. When unsure, keep the app and "
    "say so.\n"
    "- Every answer has a next field: follow it. If status is \"partial\" or \"waiting\", make the same call again.\n"
    "- Explain apps by name and in plain words, in the user's language. Say what stops working.\n"
    "- Protected apps are refused whatever you ask."
)


def _tool(name: str, title: str, description: str, props: dict | None = None, required: list[str] | None = None,
          **hints) -> dict:
    return {"name": name, "title": title, "description": description,
            "inputSchema": {"type": "object", "properties": props or {}, "required": required or [],
                            "additionalProperties": False},
            "annotations": {"title": title, "openWorldHint": False, **hints}}


def _words(about: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": about}


SERIAL = {"type": "string", "description": "only needed when more than one phone is connected"}
PREVIEW_ID = {"type": "string", "description": "from debloat_start or debloat_preview"}
AGREED = {"type": "boolean", "description": "true only after the user has seen the list and said yes"}
SHOW = ("removable", "unknown", "known", "removed", "user", "protected", "all")

TOOLS = [
    _tool("debloat_start", "Debloat: start here",
          "START HERE when the user wants to debloat, clean up or speed up the phone, or remove bloatware or ads. "
          "Checks the phone and returns which apps can go, what each one does, what to ask the user about, and a "
          "preview_id. Changes nothing. Then show the user the list; only after they agree call debloat_apply.",
          {"level": {"type": "string", "enum": list(advice.LEVELS),
                     "description": "safe = ads and tracking only; recommended = also common bloat (default); "
                                    "aggressive = also apps some people use"},
           "include": {"type": "array", "items": {"type": "string", "enum": list(advice.GROUPS)},
                       "description": "extra groups, only if the user wants them gone: "
                                      + "; ".join(f"{k} = {v}" for k, v in advice.GROUPS.items())},
           "keep": _words("what the user wants to keep, in plain words or package names: wallet, browser, watch"),
           "serial": SERIAL}, readOnlyHint=True),
    _tool("debloat_apply", "Remove the apps",
          "Remove the apps of a preview from the phone. ONLY after the user has seen the list and agreed. "
          "Reversible with restore_apps. If the answer says partial or waiting, call it again the same way.",
          {"preview_id": PREVIEW_ID, "user_agreed": AGREED,
           "except": _words("apps from the list the user wants to keep (words or package names)"),
           "also": _words("apps from ask_first the user agreed to remove as well")},
          ["preview_id", "user_agreed"], destructiveHint=True, idempotentHint=True),
    _tool("restore_apps", "Put apps back",
          "Undo: put removed apps back. Name them (words or package names), or last_run=true for everything the last "
          "debloat removed, or all=true.",
          {"packages": _words("apps to put back: weather, com.heytap.browser"),
           "last_run": {"type": "boolean"}, "all": {"type": "boolean"}, "serial": SERIAL},
          destructiveHint=False, idempotentHint=True),
    _tool("scan_apps", "Look through the apps",
          f"Look through the phone's apps, {PAGE} at a time. show: removable (default), unknown = removable and not in "
          "OPxFlasher's lists, known = in the lists, removed, user = installed by the user, protected, all.",
          {"show": {"type": "string", "enum": list(SHOW)},
           "filter": {"type": "string", "description": "only apps with this text in the package or name"},
           "page": {"type": "integer", "description": "1, 2, 3 ..."}, "serial": SERIAL}, readOnlyHint=True),
    _tool("explain_apps", "Explain apps",
          "Facts about up to 15 apps before you judge them: what OPxFlasher knows, whether they have an icon, always "
          "run, or are part of Android itself. Use it for apps debloat_start doesn't cover.",
          {"packages": _words("package names"), "serial": SERIAL}, ["packages"], readOnlyHint=True),
    _tool("debloat_preview", "Check your own list",
          "Check your own list of packages against the phone before removing: what would go, what's refused and why. "
          "Returns a preview_id for debloat_apply. Changes nothing. For normal debloating use debloat_start instead.",
          {"packages": _words("package names"), "serial": SERIAL}, ["packages"], readOnlyHint=True),
    _tool("list_removed", "What was removed",
          "Apps OPxFlasher removed on this phone, and each debloat run.", {"serial": SERIAL}, readOnlyHint=True),
    _tool("list_phones", "Connected phones", "Phones connected over USB, and whether they're ready.",
          readOnlyHint=True),
    _tool("phone_info", "About the phone", "Model, build, Android version and root access of the phone.",
          {"serial": SERIAL}, readOnlyHint=True),
    _tool("send_to_op_debloater", "Hand over to OP Debloater",
          "Only for rooted phones with the OP Debloater module: copy a preview's apps to the phone as its list. With "
          "run=true the module removes them now and again after every system update. run needs the user's agreement.",
          {"preview_id": PREVIEW_ID, "run": {"type": "boolean", "description": "remove now with the module"},
           "user_agreed": AGREED, "label": {"type": "string"}}, ["preview_id"], destructiveHint=True),
]
SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}

PROMPTS = {
    "debloat": ("Debloat my phone", "Debloat my phone with OPxFlasher. Call debloat_start, show me what can go in "
                "plain words, ask me what I use, and remove the rest only after I say yes."),
    "undo_debloat": ("Undo the last debloat", "Put back the apps the last OPxFlasher debloat removed from my phone "
                     "(restore_apps with last_run=true), then tell me which ones are back."),
}

NO_PHONE = ("No phone is ready. Tell the user: unlock the phone, plug it in with a USB cable, turn on USB debugging "
            "(Settings > About phone > tap the build number 7 times, then Developer options > USB debugging) and "
            "accept the question on the phone's screen. Then try again.")
LEVEL_WORDS = {"minimal": "safe", "light": "safe", "low": "safe", "normal": "recommended", "default": "recommended",
               "medium": "recommended", "full": "aggressive", "max": "aggressive", "high": "aggressive"}


class ToolError(Exception):
    pass


def tidy(args: object, schema: dict) -> dict:
    """The arguments as the tool wants them. Small models send "true", "a, b", JSON inside a string or null."""
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            args = {}
    out = {}
    for key, value in (args if isinstance(args, dict) else {}).items():
        want = schema["properties"].get(key)
        if want is None or value is None:
            continue
        kind = want["type"]
        if isinstance(value, str) and kind != "string":
            text = value.strip()
            try:
                value = json.loads(text)
            except ValueError:
                value = text
        if kind == "boolean":
            value = value if isinstance(value, bool) else str(value).strip().lower() in ("true", "yes", "1", "y")
        elif kind == "integer":
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
        elif kind == "array":
            if isinstance(value, dict) or not isinstance(value, (list, str)):
                value = [value]
            elif isinstance(value, str):
                value = [w.strip() for w in re.split(r"[,;\n]", value)]
            value = [v if isinstance(v, dict) else str(v).strip() for v in value if v not in (None, "")]
            if allowed := want["items"].get("enum"):
                value = [v for v in (str(v).lower() for v in value) if v in allowed]
        else:
            value = str(value).strip()
            if not value:
                continue
            if "enum" in want:
                value = LEVEL_WORDS.get(value.lower(), value.lower())
                if value not in want["enum"]:
                    raise ToolError(f"{key} must be one of: {', '.join(want['enum'])}.")
        out[key] = value
    if missing := [k for k in schema["required"] if k not in out]:
        raise ToolError(f"Missing: {', '.join(missing)}. Call the tool again with it.")
    return out


# --- previews: kept in a file, because some programs start the server anew for every message -----------------


def _previews_file():
    return ap.undo_dir() / "ai-previews.json"


def load_previews() -> dict[str, dict]:
    try:
        data = json.loads(_previews_file().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: v for k, v in data.items() if isinstance(v, dict) and 0 <= now - v.get("when", 0) < PREVIEW_SECONDS} \
        if isinstance(data, dict) else {}


def save_preview(pid: str, entry: dict) -> None:
    data = load_previews()
    data[pid] = entry
    data = dict(sorted(data.items(), key=lambda kv: kv[1].get("when", 0))[-20:])
    f = _previews_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), "utf-8")
    safefile.move(tmp, f)


class Server:
    def __init__(self, adb=None, confirm: bool = False):
        self._adb = adb
        self.confirm = confirm  # ask the user ourselves before removing anything
        self.client = "AI"  # the program's own name, from initialize
        self.can_ask = False  # the program can put a question to its user (elicitation)
        self.request = None  # serve() sets it: send the program a request, wait for its answer
        self.windows: dict[str, subprocess.Popen] = {}

    # --- phone access ---------------------------------------------------------------

    def adb(self):
        from opx.tools import Tool, ToolNotFound, install_bundled_tools

        if self._adb is None:
            try:
                self._adb = Tool("adb")
            except ToolNotFound:  # the window was never opened on this PC: put the built-in adb in place
                if not install_bundled_tools():
                    raise
                self._adb = Tool("adb")
        return self._adb

    def phones(self) -> list[dict]:
        from opx.device import parse_adb_devices

        res = self.adb().run("devices", "-l", timeout=30)
        return [{"serial": d.serial, "state": d.state, "model": d.model}
                for d in parse_adb_devices(res.stdout) if d.transport == "adb"]

    def session(self, serial: str | None):
        from opx.session import open_session

        phones = self.phones()
        ready = [p for p in phones if p["state"] == "device"]
        if serial and any(p["serial"] == serial for p in ready):
            pass
        elif serial and len(ready) > 1:
            raise ToolError(f"Phone {serial} isn't connected. Connected: {', '.join(p['serial'] for p in ready)}.")
        elif len(ready) == 1:  # a serial a model made up doesn't matter when there's one phone
            serial = ready[0]["serial"]
        elif not ready:
            if any(p["state"] == "unauthorized" for p in phones):
                raise ToolError("The phone is connected but hasn't allowed this PC yet. Ask the user to unlock it and "
                                "accept \"Allow USB debugging?\" on its screen, then try again.")
            raise ToolError(NO_PHONE)
        else:
            raise ToolError("More than one phone is connected. Ask the user which, then pass its serial: "
                            + ", ".join(f"{p['serial']} ({p['model'] or '?'})" for p in ready))
        return open_session(serial, self.adb())

    # --- tools ----------------------------------------------------------------------------

    def call(self, name: str, args: object) -> object:
        handler = getattr(self, "t_" + name, None)
        if handler is None or name not in SCHEMAS:
            raise ToolError(f"Unknown tool {name!r}. The tools are: {', '.join(SCHEMAS)}.")
        args = tidy(args, SCHEMAS[name])
        if "except" in args:
            args["keep"] = args.pop("except")
        return handler(**args)

    def t_list_phones(self) -> object:
        phones = self.phones()
        return {"phones": phones, **({} if any(p["state"] == "device" for p in phones) else {"next": NO_PHONE})}

    def _phone(self, s) -> dict:
        p = s.props
        return {"model": p.get("ro.product.model", ""), "build": p.get("ro.build.display.id", ""),
                "android": p.get("ro.build.version.release", ""), "root": s.access.kind}

    def t_phone_info(self, serial: str | None = None) -> object:
        s = self.session(serial)
        return {"serial": s.serial, **self._phone(s), "profile": s.profile.name}

    def t_debloat_start(self, level: str = "recommended", include: list | None = None, keep: list | None = None,
                        serial: str | None = None) -> object:
        s = self.session(serial)
        used = ap.default_apps(s.adb)
        apps = ap.scan_apps(s.adb, s.profile.keep_apps)
        rom = debloatlists.rom_of(s.props)
        a = advice.advise(apps, level, include, keep, used, rom)
        out: dict = {"phone": self._phone(s), "level": level, "can_go": len(a.remove),
                     "apps": advice.by_category(a.remove)}
        if a.ask_first:
            out["ask_first"] = [f"{k.line()} ({why})" for k, why in a.ask_first]
        if a.kept:
            out["kept_for_user"] = [k.name for k in a.kept]
        if a.in_use:
            out["kept_in_use"] = [f"{k.name}: {why}" for k, why in a.in_use]
        out["already_gone"] = a.gone
        back = set(ap.came_back(s.adb, s.serial))
        if again := [k.name for k in a.remove if k.package in back]:
            out["came_back"] = again
            out["came_back_means"] = ("Removed with OPxFlasher before, and active again (a reset, an update or another "
                                      "tool put them back). Tell the user.")
        out["protected"] = a.protected
        out["not_in_our_lists"] = len(a.unknown)
        if not a.remove and not a.ask_first:
            out["next"] = ("Nothing left to remove at this level. Tell the user. A higher level or include may find "
                           "more; scan_apps show=unknown lists apps OPxFlasher has no opinion on.")
            return out
        out["preview_id"] = self._new_preview(s, [k.package for k in a.remove], [k.package for k, _ in a.ask_first],
                                             [x.package for x in apps if x.user_app])
        out["next"] = ("Nothing is removed yet. Show the user the apps by category in plain words, point out the "
                       "[careful] ones" + (" and ask about each in ask_first" if a.ask_first else "")
                       + ", and ask what they use and want to keep. STOP and wait for their answer. After a yes: "
                         "debloat_apply with this preview_id, user_agreed=true, and what they keep in except.")
        if s.access.usable and ap.op_debloater_status(s.adb) == "ready":
            out["op_debloater"] = ("Installed on this phone. Offer it: send_to_op_debloater with run=true removes them "
                                   "with the module, so they stay gone after system updates.")
        out["about_the_lists"] = f"OP Debloater's list for {debloatlists.ROMS[rom]}" + (
            "." if s.props.get("ro.build.version.oplusrom")
            else ". This phone doesn't look like ColorOS or OxygenOS: tell the user the list may not fit.")
        if not used:
            out["not_checked"] = ("The phone didn't say which keyboard, home screen, phone and messages app it uses. If "
                                  "one of those is in the list, ask the user whether they use it.")
        return out

    def _new_preview(self, s, todo: list[str], optional: list[str] | None = None,
                     own: list[str] | None = None) -> str:
        pid = secrets.token_hex(3)  # short: a model has to repeat it
        save_preview(pid, {"when": time.time(), "serial": s.serial, "model": s.props.get("ro.product.model", ""),
                           "todo": todo, "optional": optional or [], "own": own or [], "done": {}, "problems": [], "finished": False})
        return pid

    def t_scan_apps(self, serial: str | None = None, show: str = "removable", filter: str = "",
                    page: int = 1) -> object:  # noqa: A002 (the tool's own argument name)
        s = self.session(serial)
        rom = debloatlists.rom_of(s.props)
        known = advice.catalog(rom)
        tests = {
            "removable": lambda a: not a.keep and not a.removed,
            "unknown": lambda a: not a.keep and not a.removed and not a.user_app and a.package not in known,
            "known": lambda a: a.package in known, "removed": lambda a: a.gone, "user": lambda a: a.user_app,
            "protected": lambda a: bool(a.keep), "all": lambda a: True}
        found = [a for a in ap.scan_apps(s.adb, s.profile.keep_apps) if tests[show](a)
                 and filter.lower() in f"{a.package} {known[a.package].name if a.package in known else ''}".lower()]
        pages = max(1, -(-len(found) // PAGE))
        page = min(max(page, 1), pages)
        lines = []
        for a in found[(page - 1) * PAGE:page * PAGE]:
            state = [w for w, on in (("removed", a.removed), ("disabled", a.disabled), ("paused", a.suspended), ("installed by the user",
                     a.user_app), (f"protected: {a.keep}", a.keep)) if on]
            lines.append(advice.describe(a.package, rom) + (f" ({', '.join(state)})" if state else ""))
        out = {"show": show, "found": len(found), "page": page, "pages": pages, "apps": lines}
        if page < pages:
            out["next"] = f"More: same call with page={page + 1}. Or narrow it with filter."
        return out

    def t_explain_apps(self, packages: list, serial: str | None = None) -> object:
        s = self.session(serial)
        apps = {a.package: a for a in ap.scan_apps(s.adb, s.profile.keep_apps)}
        core = ap.android_uid_apps(s.adb)
        out = {}
        for p in dict.fromkeys(str(x.get("package", "") if isinstance(x, dict) else x) for x in packages[:15]):
            a = apps.get(p)
            if a is None:
                out[p] = "not on this phone"
                continue
            k = advice.catalog(debloatlists.rom_of(s.props)).get(p)
            res = s.adb.run("shell", f"dumpsys package {p} | grep -E 'versionName=|flags=\\[' | head -4; cmd package "
                                     f"resolve-activity --brief -c android.intent.category.LAUNCHER {p} | tail -1",
                            timeout=30)
            facts = [f"from {a.location or '?'}" + (" (installed by the user)" if a.user_app else " (part of the ROM)")]
            if m := re.search(r"versionName=(\S+)", res.stdout):
                facts.append(f"version {m[1]}")
            facts.append("has an app icon" if f"{p}/" in res.stdout else "no app icon: works in the background")
            if re.search(r"flags=\[[^\]]*\bPERSISTENT\b", res.stdout):
                facts.append("always running")
            if p in core:
                facts.append("runs as Android itself: removing it is risky")
            if a.keep:
                facts.append(f"protected, can't be removed: {a.keep}")
            facts += ["already removed"] * a.removed + ["disabled"] * a.disabled + ["paused"] * a.suspended
            out[p] = {"about": (f"{k.name}: {k.what}" + (" [careful]" if k.caution else "")) if k
                      else "not in OPxFlasher's lists: say so, and keep it when you aren't sure what it does",
                      "facts": facts}
        return {"apps": out, "next": "To remove some of them: debloat_preview with the package names, then ask the "
                                     "user."}

    def t_debloat_preview(self, packages: list, serial: str | None = None) -> object:
        s = self.session(serial)
        apps = ap.scan_apps(s.adb, s.profile.keep_apps)
        core = ap.android_uid_apps(s.adb)
        here = {a.package for a in apps}
        recs, guesses = [], {}
        for e in packages:
            e = dict(e) if isinstance(e, dict) else {"package": e}
            name, level = str(e.get("package", "")).strip(), str(e.get("level", "recommended")).lower()
            try:
                recs.append(ap.Recommendation(ap.check_package(name), level if level in ap.LEVELS else "keep",
                                              str(e.get("reason", ""))))
            except ap.AppError:  # a word, not a package: say what it may have meant
                guesses[name[:60]] = [advice.describe(p) for p in sorted(here) if advice.matches(p, [name])][:8]
        plan = ap.plan_recommendations(recs, apps)
        refused = {p.package: p.note or p.status for p in plan if not p.removable}
        todo = []
        for p in plan:
            if p.removable and p.package in core and p.package not in advice.catalog():
                refused[p.package] = "runs as Android itself and isn't in OPxFlasher's lists: too risky"
            elif p.removable and not core and p.package not in advice.catalog():
                refused[p.package] = "not in OPxFlasher's lists, and the phone didn't say whether it's part of Android"
            elif p.removable:
                todo.append(p.package)
        out: dict = {"phone": s.props.get("ro.product.model", ""), "will_remove": [
            advice.describe(p, debloatlists.rom_of(s.props)) for p in todo]}
        if refused:
            out["not_removed"] = refused
        if guesses:
            out["not_a_package_name"] = {k: v or "nothing like it on this phone" for k, v in guesses.items()}
        own = [a.package for a in apps if a.user_app and a.package in todo]
        if own:
            out["no_undo"] = {"apps": own, "why": "normal installed apps: to have them back the user installs them "
                                                  "again from a store. Tell the user before removing."}
        unchecked = [p for p in todo if p not in advice.catalog()]
        if unchecked:
            out["not_in_our_lists"] = unchecked
        if todo:
            out["preview_id"] = self._new_preview(s, todo, own=own)
            out["next"] = ("Nothing is removed yet. Show the user this list, what each app does and what stops working"
                           + (" (nobody has checked the ones in not_in_our_lists: say so)" if unchecked else "")
                           + ". STOP and wait. After a yes: debloat_apply with this preview_id and user_agreed=true.")
        else:
            out["next"] = "Nothing in that list can be removed. For OPxFlasher's own advice call debloat_start."
        return out

    def _preview(self, preview_id: str) -> dict:
        entry = load_previews().get(preview_id)
        if entry is None:
            raise ToolError("Unknown or expired preview_id. Call debloat_start (or debloat_preview) again and use the "
                            "preview_id it returns.")
        return entry

    # --- the user's own yes, for programs that run tools without asking ---------------------------------------

    def _own_window(self) -> bool:
        """Claude Desktop also works for chats on another device, where its question may never be seen on this PC."""
        name = self.client.lower()
        return self.confirm and "claude" in name and "code" not in name

    def _ask_user(self, pid: str, model: str, packages: list[str], own: list[str]) -> str:
        """"yes", "no" or "waiting"."""
        if self.can_ask and self.request and not self._own_window():
            names = [k.name if (k := advice.catalog().get(p)) else p for p in packages]
            back = "You can put them back later." if not own else (
                f"You can put them back later, except {', '.join(own)}: those you'd install again from a store.")
            answer = self.request("elicitation/create", {
                "message": f"Remove {len(packages)} app(s) from {model or 'the phone'}? {back}\n"
                           + ", ".join(names), "requestedSchema": {"type": "object", "properties": {}}}, ASK_SECONDS)
            return "yes" if (answer or {}).get("action") == "accept" else "no"
        window = self.windows.get(pid)
        if window is None:
            cmd = server_command()
            window = self.windows[pid] = subprocess.Popen(
                [cmd["command"], *cmd["args"][:-1], "mcp-ask"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            question = {"client": self.client, "model": model, "apps": [advice.describe(p) for p in packages],
                        "no_undo": own}
            try:
                window.stdin.write(json.dumps(question).encode("utf-8"))
                window.stdin.close()
            except OSError:
                pass
        try:
            code = window.wait(WORK_SECONDS)
        except subprocess.TimeoutExpired:
            return "waiting"
        del self.windows[pid]
        if code not in (0, 1):
            raise ToolError("OPxFlasher couldn't show its question on this PC, so nothing was removed. The user can "
                            "open OPxFlasher > Apps, or put --no-confirm in this program's OPxFlasher entry.")
        return "yes" if code == 0 else "no"

    def close(self) -> None:
        for w in self.windows.values():
            w.terminate()
        self.windows.clear()

    def _agreed(self, pid: str, entry: dict, packages: list[str], user_agreed: bool) -> dict | None:
        """None when the removal may go ahead, else the answer for the AI."""
        if not user_agreed:
            raise ToolError("The user has to agree first: show them the list, wait for a yes, then call this again with "
                            "user_agreed=true.")
        # a program's own "allow this tool?" shows a preview_id, not the apps: where it can pass on a question, we ask
        if not (self.confirm or self.can_ask and self.request) or entry.get("approved") == sorted(packages):
            return None
        answer = self._ask_user(pid, entry.get("model", ""), packages, [p for p in packages if p in entry["own"]])
        if answer == "yes":
            entry["approved"] = sorted(packages)
            save_preview(pid, entry)
            return None
        if answer == "waiting":
            return {"status": "waiting", "next": "OPxFlasher is asking the user in a window on the PC. Tell them to "
                                                 "answer it, then make the same call again."}
        return {"status": "declined", "removed": [], "next": "The user said no in OPxFlasher. Nothing was removed. Ask "
                                                             "what they'd like to change."}

    def t_debloat_apply(self, preview_id: str, user_agreed: bool = False, keep: list | None = None,
                        also: list | None = None) -> object:
        entry = self._preview(preview_id)
        if entry["finished"]:
            return {"status": "done", "removed": list(entry["done"]), "problems": entry["problems"],
                    "next": "This preview was applied before; nothing was changed now."}
        everything = entry["todo"] + entry["optional"]
        if lost := [w for w in keep or [] if "." not in w and not any(advice.matches(p, [w]) for p in everything)]:
            raise ToolError(f"Nothing was removed: {', '.join(map(repr, lost))} in except matches no app in this list. "
                            "If the user means an app in the list, use its package name; if it isn't in the list it "
                            "stays anyway: leave it out. Then call this again.")
        todo = [p for p in entry["todo"] if not advice.matches(p, keep or [])]
        todo += [p for p in entry["optional"] if advice.matches(p, also or [], names_only=True)
                 and not advice.matches(p, keep or []) and p not in todo]
        if not todo:
            raise ToolError("Nothing is left to remove with those exceptions.")
        if answer := self._agreed(preview_id, entry, todo, user_agreed):
            return answer
        s = self.session(entry["serial"])
        if s.serial != entry["serial"]:
            raise ToolError("Another phone is connected than the one in this preview. Call debloat_start again.")
        used = ap.default_apps(s.adb)
        end = time.monotonic() + WORK_SECONDS
        failed = dict(entry["problems"])
        for p in todo:
            if p in entry["done"] or p in failed:
                continue
            if time.monotonic() > end:
                break
            try:
                if used.get(p) in ap._IN_USE.values():
                    raise ap.AppError(f"it's {used[p]} now")
                entry["done"][p] = ap.remove(s.adb, s.serial, p, s.profile.keep_apps, f"AI: {self.client}")
                ap.record_run(s.serial, [p], f"AI: {self.client}", preview_id)
            except ap.AppError as e:
                failed[p] = str(e)
            entry["problems"] = list(failed.items())
            save_preview(preview_id, entry)  # every app: a program that gives up on us loses nothing
        left = [p for p in todo if p not in entry["done"] and p not in failed]
        if left:
            return {"status": "partial", "removed_so_far": len(entry["done"]), "left": len(left),
                    "next": "Not finished. Make the same call again now to go on; don't ask the user again."}
        there = ap._packages(s.adb, "-e")  # what the phone says, not what the commands said
        for p, how in list(entry["done"].items()):
            if how == "uninstalled" and p in there:
                failed[p] = "still there after removing it"
                del entry["done"][p]
        entry.update(problems=list(failed.items()), finished=True)
        save_preview(preview_id, entry)
        return {"status": "done", "removed": list(entry["done"]), "problems": entry["problems"],
                "checked": "the phone confirms these are gone or switched off",
                "undo": "restore_apps with last_run=true puts these back (normal installed apps: from a store)",
                "next": "Tell the user how many are gone and how to undo it. Suggest one restart, then a quick try of "
                        "calls, camera, notifications and the apps they use most. If something is missing, put back "
                        "just that app with restore_apps."}

    def t_send_to_op_debloater(self, preview_id: str, run: bool = False, user_agreed: bool = False,
                               label: str = "AI picks") -> object:
        import tempfile
        from pathlib import Path

        entry = self._preview(preview_id)
        todo = [p for p in entry["todo"] if p not in entry["done"]]
        if not todo:
            raise ToolError("Nothing is left in this preview.")
        s = self.session(entry["serial"])
        if run:
            status = ap.op_debloater_status(s.adb)
            if status != "ready":
                raise ToolError(ap.OP_STATUS_TEXT[status] + " Send without run, or use debloat_apply.")
            if answer := self._agreed(preview_id, entry, todo, user_agreed):
                return answer
        out = ap.send_to_op_debloat(s.adb, todo, label, s.props, Path(tempfile.mkdtemp(prefix="opx-mcp-")), run,
                                    s.serial, f"AI: {self.client}")
        if run:
            entry.update(done={p: "module" for p in out.get("removed", [])}, finished=True)
            save_preview(preview_id, entry)
            out.pop("results", None)  # removed / skipped / failed say it per app
            out.pop("output", None)
            out["undo"] = "OP Debloater's WebUI > Undo, or: " + ap.OP_DEBLOAT_UNDO
        return out

    def t_list_removed(self, serial: str | None = None) -> object:
        s = self.session(serial)
        rom = debloatlists.rom_of(s.props)
        back = ap.came_back(s.adb, s.serial)
        return {"removed_by_opxflasher": [advice.describe(p, rom) for p in ap.removed_by_us(s.serial) if p not in back],
                **({"came_back": [advice.describe(p, rom) for p in back]} if back else {}),
                "runs": [{"when": r.get("when"), "by": r.get("source", ""), "apps": len(r["packages"])}
                         for r in ap.runs(s.serial)[-10:]],
                "next": "restore_apps puts them back: some by name, last_run=true, or all=true."}

    def t_restore_apps(self, serial: str | None = None, packages: list | None = None, last_run: bool = False,
                       all: bool = False) -> object:  # noqa: A002 (the tool's own argument name)
        s = self.session(serial)
        ours = ap.removed_by_us(s.serial)
        if all:
            todo = ours
        elif last_run:
            r = ap.runs(s.serial)
            todo = [p for p in (r[-1]["packages"] if r else []) if p in ours]
        else:
            names = [str(p.get("package", "") if isinstance(p, dict) else p) for p in packages or []]
            exact = [n for n in names if "." in n]
            words = [n for n in names if "." not in n]
            todo = list(dict.fromkeys(exact + [p for p in ours if words and advice.matches(p, words)]))
        if not todo:
            raise ToolError("Nothing to restore. " + ("Removed by OPxFlasher: " + ", ".join(
                advice.describe(p) for p in ours[:40]) if ours else "OPxFlasher hasn't removed anything on this phone."))
        done, problems = [], []
        end = time.monotonic() + WORK_SECONDS
        for i, p in enumerate(todo):
            if time.monotonic() > end:
                return {"status": "partial", "restored": done, "problems": problems, "left": len(todo) - i,
                        "next": "Not finished. " + ("Make the same call again now." if all or last_run else
                                "Call restore_apps again with packages=" + json.dumps(todo[i:]))}
            try:
                ap.restore(s.adb, s.serial, p, f"AI: {self.client}")
                done.append(p)
            except ap.AppError as e:
                problems.append(str(e))
        return {"status": "done", "restored": done, "problems": problems}

    # --- JSON-RPC ---------------------------------------------------------------------------

    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None or method is None:  # a notification (initialized, cancelled ...), or a late answer: no reply
            return None
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                asked = params.get("protocolVersion")
                info = params.get("clientInfo") or {}
                self.client = str(info.get("title") or info.get("name") or "AI")[:40]
                self.can_ask = isinstance((params.get("capabilities") or {}).get("elicitation"), dict)
                result = {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                          "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
                          "serverInfo": {"name": "opxflasher", "title": "OPxFlasher", "version": __version__},
                          "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "prompts/list":
                result = {"prompts": [{"name": n, "title": t, "description": t} for n, (t, _) in PROMPTS.items()]}
            elif method == "prompts/get" and params.get("name") in PROMPTS:
                title, text = PROMPTS[params["name"]]
                result = {"description": title,
                          "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
            elif method == "tools/call":
                try:
                    value = self.call(str(params.get("name")), params.get("arguments"))
                    text, bad = json.dumps(value, ensure_ascii=False, separators=(",", ":")), False
                except (ToolError, ap.AppError, OSError) as e:
                    text, bad = str(e), True
                except Exception as e:  # noqa: BLE001  a tool error, not a dead server
                    text, bad = f"{type(e).__name__}: {e}", True
                # text only: some programs hand structuredContent to the model as well, the same answer twice
                result = {"content": [{"type": "text", "text": text}], "isError": bad}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
        except Exception as e:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}


def _stdio():
    """Binary stdin / stdout. The Windows build is a GUI app: when Claude Desktop starts it with pipes,
    Python may still have set sys.stdin / sys.stdout to None, so fall back to the raw handles."""
    try:
        return sys.stdin.buffer, sys.stdout.buffer
    except AttributeError:
        pass
    if os.name == "nt":
        import ctypes
        import msvcrt

        k = ctypes.windll.kernel32
        fds = [msvcrt.open_osfhandle(k.GetStdHandle(h), 0) for h in (-10, -11)]
        return os.fdopen(fds[0], "rb", buffering=0), os.fdopen(fds[1], "wb", buffering=0)
    return os.fdopen(0, "rb", buffering=0), os.fdopen(1, "wb", buffering=0)


def serve(stdin=None, stdout=None, server: Server | None = None, confirm: bool = False) -> int:
    if stdin is None or stdout is None:
        stdin, stdout = _stdio()
        # nothing but MCP may reach the program: a stray print would end the connection
        sys.stdout = sys.stderr or open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 (for the whole run)
    server = server or Server(confirm=confirm)
    inbox: queue.Queue = queue.Queue()

    def read() -> None:
        try:
            for raw in iter(stdin.readline, b""):
                if raw.strip():
                    inbox.put(raw)
        except (OSError, ValueError):
            pass
        inbox.put(None)

    def send(msg: dict) -> None:
        stdout.write(json.dumps(msg).encode("utf-8") + b"\n")
        stdout.flush()

    held: list = []  # what came in while we were waiting for an answer

    def request(method: str, params: dict, timeout: float) -> dict | None:
        rid, end = "opx-" + secrets.token_hex(4), time.monotonic() + timeout
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while (left := end - time.monotonic()) > 0:
            try:
                raw = inbox.get(timeout=left)
            except queue.Empty:
                break
            try:
                msg = json.loads(raw) if raw is not None else None
            except ValueError:
                msg = {}
            if isinstance(msg, dict) and msg.get("id") == rid and "method" not in msg:
                return msg.get("result")
            held.append(raw)
            if raw is None:  # the program is gone
                break
        return None

    server.request = request
    threading.Thread(target=read, daemon=True).start()
    try:
        while (raw := held.pop(0) if held else inbox.get()) is not None:
            try:
                msg = json.loads(raw)
            except ValueError:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            reply = server.handle(msg) if isinstance(msg, dict) else None
            if reply is not None:
                send(reply)
    except BrokenPipeError:
        pass
    finally:
        server.close()
    return 0


def server_command() -> dict:
    """How a program starts this server: the app itself with `mcp`, or the opx command."""
    import shutil

    if os.environ.get("APPIMAGE"):  # sys.executable is inside a mount that's gone once the app closes
        return {"command": os.environ["APPIMAGE"], "args": ["mcp"]}
    if getattr(sys, "frozen", False):
        return {"command": sys.executable, "args": ["mcp"]}
    opx = shutil.which("opx")
    if opx:
        return {"command": opx, "args": ["mcp"]}
    return {"command": sys.executable, "args": ["-m", "opx.cli", "mcp"]}
