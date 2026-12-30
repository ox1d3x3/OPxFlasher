"""What makes the MCP server work with any AI: the advice, small answers, forgiving arguments, resumed work,
OPxFlasher's own question, and connecting each program."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FAKE, tool_cmd

from opx import advice, ai_clients
from opx import apps as ap
from opx import mcp_server as mcp

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture
def undo(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "undo_dir", lambda: tmp_path / "debloat")


@pytest.fixture
def coloros(fake_device, undo):
    """A ColorOS phone with every app of our lists, and 280 nobody has described."""
    pk = {p: {"removed": False, "disabled": False} for p in ("android", "com.android.systemui", "com.other.launcher")}
    pk["com.other.launcher"]["role"] = "HOME"
    for p, k in advice.catalog().items():
        pk[p] = {"removed": False, "disabled": False, "path": f"/my_stock/app/{p}/{p}.apk", "user": False}
        if "china_apps" in k.groups:
            pk[p].update(user=True, path=None)
    pk["com.baidu.input_oppo"]["role"], pk["com.heytap.browser"]["role"] = "KEYBOARD", "BROWSER"
    for i in range(280):
        pk[f"com.oplus.unknown{i}.service"] = {"removed": False, "disabled": False, "uid": 1000 if i % 2 else 10200}
    f = fake_device / "packages.json"
    f.write_text(json.dumps(pk))
    return f


def call(server, name, args=None, **kw):
    r = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": kw if args is None else args}})["result"]
    text = r["content"][0]["text"]
    return text if r["isError"] else json.loads(text)


def packages(out: dict) -> set[str]:
    return {line.split(" = ")[0] for group in out["apps"].values() for line in group}


# --- the advice ---------------------------------------------------------------------------------------


def test_every_app_in_our_lists_says_what_it_is():
    cat = advice.catalog()
    assert len(cat) > 220 and set(cat) == set(advice.catalog("glo"))  # the same apps are known, the advice differs
    for p, k in (*cat.items(), *advice.catalog("glo").items()):
        assert k.name != p and k.what and k.category, p
    assert cat["com.opos.ads"].level == "safe" and cat["com.oplus.games"].caution


def test_words_find_the_app_the_user_means():
    assert advice.matches("com.finshell.wallet", ["the wallet app"])
    assert advice.matches("com.heytap.health", ["OPPO watch"])
    assert not advice.matches("com.heytap.health", ["wallet", "", "app"])
    assert not advice.matches("com.heytap.health", ["watch"], names_only=True)


def test_one_call_is_all_an_ai_needs(adb, coloros):
    srv = mcp.Server(adb)
    out = call(srv, "debloat_start")
    got = packages(out)
    assert "com.opos.ads" in got and "com.oplus.games" not in got  # recommended, not aggressive
    assert out["can_go"] == len(got) and "STOP" in out["next"]
    # in use now: the keyboard is never offered, the browser only as a question
    assert "com.baidu.input_oppo" not in got and "keyboard" in out["kept_in_use"][0]
    assert "com.heytap.browser" not in got and out["ask_first"][0].startswith("com.heytap.browser")
    assert packages(call(srv, "debloat_start", level="safe")) < got < packages(call(srv, "debloat_start", level="full"))
    out = call(srv, "debloat_start", keep=["wallet"], include=["china_apps", "nonsense"])
    assert "com.finshell.wallet" not in packages(out) and out["kept_for_user"] == ["Wallet"]
    assert any("from a store" in a for a in out["ask_first"])  # installed apps can't be put back by us


def test_answers_fit_in_a_small_model(adb, coloros):
    srv = mcp.Server(adb)
    size = {}
    for name, args in (("debloat_start", {}), ("debloat_start", {"level": "aggressive"}), ("scan_apps", {})):
        size[name, bool(args)] = len(json.dumps(call(srv, name, args))) // 4  # about 4 characters a token
    assert max(size.values()) < 3000, size
    assert len(json.dumps(mcp.TOOLS)) // 4 < 2200
    out = call(srv, "scan_apps", show="unknown")
    assert out["found"] == 280 and out["pages"] == 5 and "page=2" in out["next"]
    seen = {a for n in range(1, 6) for a in call(srv, "scan_apps", show="unknown", page=n)["apps"]}
    assert len(seen) == 280


def test_the_workflow_reaches_every_program():
    # Codex decides from the first 512 characters, OpenClaw passes on 2,000, Hermes and AnythingLLM pass on none
    first = mcp.INSTRUCTIONS[:512]
    assert all(w in first for w in ("debloat_start", "debloat_apply", "restore_apps", "agree"))
    assert len(mcp.INSTRUCTIONS) <= 2000
    tools = {t["name"]: t for t in mcp.TOOLS}
    assert "START HERE" in tools["debloat_start"]["description"] and "debloat_apply" in tools["debloat_start"]["description"]
    assert "agreed" in tools["debloat_apply"]["description"] and "call it again" in tools["debloat_apply"]["description"]
    for t in mcp.TOOLS:  # flat schemas: no unions, no nested objects
        for prop in t["inputSchema"]["properties"].values():
            assert prop["type"] in ("string", "boolean", "integer", "array")
            assert prop.get("items", {}).get("type", "string") == "string"
        assert set(t["inputSchema"]["required"]) <= set(t["inputSchema"]["properties"])


@pytest.mark.parametrize("sent", [
    '{"preview_id": "PID", "user_agreed": "true", "except": "wallet, browser"}',
    {"preview_id": "PID", "user_agreed": True, "except": '["wallet", "browser"]', "reason": "made up", "also": None},
])
def test_arguments_the_way_small_models_send_them(adb, coloros, sent):
    srv = mcp.Server(adb)
    pid = call(srv, "debloat_start")["preview_id"]
    sent = sent.replace("PID", pid) if isinstance(sent, str) else {**sent, "preview_id": pid}
    out = call(srv, "debloat_apply", sent)
    assert out["status"] == "done" and "com.opos.ads" in out["removed"]
    assert not {"com.finshell.wallet", "com.android.browser"} & set(out["removed"])


def test_wrong_calls_say_what_to_do(adb, coloros):
    srv = mcp.Server(adb)
    assert "preview_id" in call(srv, "debloat_apply", {})
    assert "safe, recommended, aggressive" in call(srv, "debloat_start", level="everything")
    assert "debloat_start" in call(srv, "remove_bloat", {})
    pid = call(srv, "debloat_start")["preview_id"]
    err = call(srv, "debloat_apply", preview_id=pid, user_agreed=True, **{"except": ["whatsapp"]})
    assert "Nothing was removed" in err and "whatsapp" in err  # never remove when we didn't understand what to keep
    assert not call(srv, "scan_apps", show="removed")["found"]
    out = call(srv, "debloat_preview", packages="browser")
    assert "com.heytap.browser" in str(out["not_a_package_name"]) and "preview_id" not in out


def test_an_ai_cant_take_apps_nobody_checked_out_of_android(adb, coloros):
    srv = mcp.Server(adb)
    out = call(srv, "debloat_preview", packages=["com.oplus.unknown1.service", "com.oplus.unknown2.service",
                                                 "com.other.launcher", "com.baidu.input_oppo"])
    assert out["will_remove"] == ["com.oplus.unknown2.service"] == out["not_in_our_lists"]
    assert "Android itself" in out["not_removed"]["com.oplus.unknown1.service"]
    assert "home screen" in out["not_removed"]["com.other.launcher"]
    assert "keyboard" in out["not_removed"]["com.baidu.input_oppo"]
    facts = call(srv, "explain_apps", packages=["com.oplus.unknown1.service"])["apps"]["com.oplus.unknown1.service"]
    assert any("risky" in f for f in facts["facts"])


def test_no_phone_says_how_to_connect_one(adb, coloros, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "unauthorized")
    assert "Allow USB debugging" in call(mcp.Server(adb), "debloat_start")


# --- long jobs and restarted servers ---------------------------------------------------------------------


def test_a_long_run_goes_on_where_it_stopped_in_another_server(adb, coloros, monkeypatch):
    pid = call(mcp.Server(adb), "debloat_start")["preview_id"]
    monkeypatch.setattr(mcp, "WORK_SECONDS", 0.3)
    done, parts = {}, 0
    while done.get("status") != "done":
        done = call(mcp.Server(adb), "debloat_apply", preview_id=pid, user_agreed=True)  # a new server every time
        parts += 1
        if parts == 3:
            monkeypatch.setattr(mcp, "WORK_SECONDS", 20)  # shown often enough: the rest in one go
        assert parts < 200 and done["status"] in ("partial", "done")
    assert parts > 1 and len(done["removed"]) > 40 and not done["problems"]
    runs = ap.runs("FAKE0001")
    assert len(runs) == 1 and set(runs[0]["packages"]) == set(done["removed"])  # one run: one undo
    back, n = {}, 0
    monkeypatch.setattr(mcp, "WORK_SECONDS", 0.3)
    while back.get("status") != "done":
        back = call(mcp.Server(adb), "restore_apps", last_run=True)
        n += 1
        if n == 3:
            monkeypatch.setattr(mcp, "WORK_SECONDS", 20)
        assert n < 200
    assert not [p for p, st in json.loads(coloros.read_text()).items() if st["removed"]]


# --- OPxFlasher's own question ------------------------------------------------------------------------------


def _ask(monkeypatch, code: str):
    monkeypatch.setattr(mcp, "server_command", lambda: {"command": sys.executable, "args": ["-c", code, "mcp"]})


def test_confirm_asks_in_a_window_and_no_means_no(adb, coloros, monkeypatch, tmp_path):
    srv = mcp.Server(adb, confirm=True)
    pid = call(srv, "debloat_start")["preview_id"]
    seen = tmp_path / "question.json"
    read = f"import sys; open({str(seen)!r}, 'wb').write(sys.stdin.buffer.read()); "
    _ask(monkeypatch, read + "sys.exit(1)")
    out = call(srv, "debloat_apply", preview_id=pid, user_agreed=True)
    assert out["status"] == "declined" and not call(srv, "scan_apps", show="removed")["found"]
    q = json.loads(seen.read_text())
    assert q["model"] == "PJZ110" and any(a.startswith("com.opos.ads = ") for a in q["apps"])
    _ask(monkeypatch, "import sys; sys.exit(3)")
    assert "nothing was removed" in call(srv, "debloat_apply", preview_id=pid, user_agreed=True)
    _ask(monkeypatch, "import sys, time; time.sleep(1.5); sys.exit(0)")
    monkeypatch.setattr(mcp, "WORK_SECONDS", 0.2)
    assert call(srv, "debloat_apply", preview_id=pid, user_agreed=True)["status"] == "waiting"  # not a time-out
    monkeypatch.setattr(mcp, "WORK_SECONDS", 40)
    assert call(srv, "debloat_apply", preview_id=pid, user_agreed=True)["status"] == "done"


def _talk(adb_env, tmp_path, answer, *extra):
    """The real server as a program, and a client that can put questions to its user."""
    env = {**os.environ, "PYTHONPATH": SRC, "OPX_ADB": tool_cmd(sys.executable, FAKE),
           "XDG_DATA_HOME": str(tmp_path / "data"), "LOCALAPPDATA": str(tmp_path / "data")}
    p = subprocess.Popen([sys.executable, "-m", "opx.cli", "mcp", *extra], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, env=env)
    questions = []

    def rpc(method, **params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).encode() + b"\n")
        p.stdin.flush()
        while True:
            msg = json.loads(p.stdout.readline())  # every line is JSON-RPC, or this fails
            assert msg["jsonrpc"] == "2.0"
            if msg.get("method") == "elicitation/create":
                questions.append(msg["params"])
                p.stdin.write(b'{"jsonrpc": "2.0", "id": 8, "method": "ping"}\n')  # something else in between
                p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"action": answer}}).encode() + b"\n")
                p.stdin.flush()
            elif msg.get("id") == 7:
                return msg["result"]

    try:
        rpc("initialize", protocolVersion="2025-11-25", capabilities={"elicitation": {}},
            clientInfo={"name": "hermes", "version": "1"})
        start = json.loads(rpc("tools/call", name="debloat_start", arguments={})["content"][0]["text"])
        out = rpc("tools/call", name="debloat_apply", arguments={"preview_id": start["preview_id"], "user_agreed": True})
        return questions, json.loads(out["content"][0]["text"])
    finally:
        p.stdin.close()
        assert p.wait(20) == 0  # ends when the program that started it goes
        p.stdout.close()


def test_messages_sent_during_a_call_arent_eaten_by_adb(adb_env, coloros, tmp_path):
    env = {**os.environ, "PYTHONPATH": SRC, "FAKE_READS_STDIN": "1"}
    p = subprocess.Popen([sys.executable, "-m", "opx.cli", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    try:
        for i in range(12):  # an AI program may send several calls at once
            msg = {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "phone_info", "arguments": {}}} \
                if i % 4 == 0 else {"jsonrpc": "2.0", "id": i, "method": "ping"}
            p.stdin.write(json.dumps(msg).encode() + b"\n")
            p.stdin.flush()
            time.sleep(0.15)
        p.stdin.close()
        assert [json.loads(line)["id"] for line in p.stdout] == list(range(12))
    finally:
        p.kill()
        p.stdout.close()
        p.wait()


@pytest.mark.parametrize("answer, status", [("accept", "done"), ("decline", "declined")])
def test_confirm_asks_through_the_program_when_it_can(adb_env, coloros, tmp_path, answer, status):
    questions, out = _talk(adb_env, tmp_path, answer, "--confirm")
    assert len(questions) == 1 and "PJZ110" in questions[0]["message"] and out["status"] == status


def test_the_question_with_the_list_comes_even_without_confirm(adb_env, coloros, tmp_path):
    # "allow debloat_apply?" with an id in it tells nobody what's going to be removed
    questions, out = _talk(adb_env, tmp_path, "decline")
    assert "OPPO Ads Service" in questions[0]["message"] and out["status"] == "declined"


def test_a_phone_that_doesnt_answer_is_not_a_yes(adb, coloros, monkeypatch):
    monkeypatch.setenv("FAKE_SILENT", "1")
    srv = mcp.Server(adb)
    out = call(srv, "debloat_start")
    assert "keyboard" in out["not_checked"] and "may not fit" in out["about_the_lists"]
    out = call(srv, "debloat_preview", packages=["com.oplus.unknown2.service", "com.opos.ads"])
    assert len(out["will_remove"]) == 1 and "didn't say" in out["not_removed"]["com.oplus.unknown2.service"]


def test_a_global_phone_gets_the_global_list(adb, coloros, fake_device):
    f = fake_device / "props.json"
    f.write_text(json.dumps({**json.loads(f.read_text()), "ro.build.display.id": "CPH2653_17.0.1.202(EX01)",
                             "ro.build.version.oplusrom": "V17.0.0"}))
    srv = mcp.Server(adb)
    out = call(srv, "debloat_start", include=["china_apps"])
    assert "Global" in out["about_the_lists"] and "may not fit" not in out["about_the_lists"]
    got = packages(out)
    assert {"com.oplus.contentportal", "com.facebook.services"} <= got and "com.oppo.market" not in got
    assert any(a.startswith("com.taobao.taobao") for a in [*got, *out.get("ask_first", [])])
    assert "System Update" in call(srv, "explain_apps", packages=["com.oplus.ota"])["apps"]["com.oplus.ota"]["about"]


# --- connecting the programs ------------------------------------------------------------------------------------


@pytest.fixture
def pc(tmp_path, monkeypatch):
    exe = "C:\\Users\\Me\\My Tools\\OPxFlasher-0.8.0.exe"
    monkeypatch.setattr(ai_clients, "server_command", lambda: {"command": exe, "args": ["mcp"]})
    monkeypatch.setattr(ai_clients, "config_path", lambda c: {
        "json": tmp_path / c.key / "mcp.json", "toml": tmp_path / c.key / "config.toml"}.get(c.how))
    return exe


def test_json_programs_keep_everything_else(pc, tmp_path):
    for c in (c for c in ai_clients.CLIENTS if c.how == "json"):
        f = ai_clients.config_path(c)
        f.parent.mkdir()
        assert ai_clients.state(c) == "ready" or c.key == "anythingllm"
        f.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}, "opxflasher": {
            "command": "C:\\old.exe", "args": ["mcp"], "disabledTools": ["phone_info"]}}, "theme": "dark"}))
        assert ai_clients.state(c) == "old"
        path, backup = ai_clients.add(c)
        data = json.loads(path.read_text("utf-8"))
        ours = data["mcpServers"]["opxflasher"]
        assert data["theme"] == "dark" and data["mcpServers"]["other"] == {"command": "x"}
        assert ours["command"] == pc and ours["disabledTools"] == ["phone_info"]
        assert ours["args"][-1] == "--confirm"  # OPxFlasher itself asks, whatever the program does
        assert "old.exe" in backup.read_text() and ai_clients.state(c) == "connected"
        path.write_text("{broken")
        with pytest.raises(ValueError, match="valid JSON"):
            ai_clients.add(c)
        assert path.read_text() == "{broken"


def test_codex_settings_keep_everything_else(pc):
    codex = ai_clients.client("codex")
    path, backup = ai_clients.add(codex)  # no file yet
    assert backup is None and ai_clients.state(codex) == "connected"
    before = '# my notes\nmodel = "gpt"\n\n[mcp_servers.opxflasher]\ncommand = "old"\n\n[mcp_servers.opxflasher.env]\n' \
             'A = "1"\n\n[mcp_servers.other]\ncommand = "x"  # keep\n'
    path.write_text(before)
    assert ai_clients.state(codex) == "old"
    for _ in range(2):  # adding twice is the same as once
        ai_clients.add(codex)
    text = path.read_text("utf-8")
    assert text.startswith('# my notes\nmodel = "gpt"\n') and 'command = "x"  # keep' in text
    assert text.count("[mcp_servers.opxflasher]") == 1 and '"old"' not in text
    if sys.version_info >= (3, 11):
        import tomllib

        ours = tomllib.loads(text)["mcp_servers"]["opxflasher"]
        assert ours["command"] == pc and ours["startup_timeout_sec"] >= 60
        assert ours["tools"]["debloat_apply"]["approval_mode"] == "prompt"
    path.write_text('mcp_servers = {other = {command = "x"}}\n')  # can't take a table after that
    with pytest.raises(ValueError, match="Nothing was changed"):
        ai_clients.add(codex)
    assert path.read_text() == 'mcp_servers = {other = {command = "x"}}\n'


def test_commands_quote_the_path(pc):
    for key in ("claude-code", "hermes", "openclaw"):
        line = ai_clients.snippet(ai_clients.client(key))
        assert f'"{pc}"' in line and re.search(r"\bmcp\b", line)
        assert "--confirm" in line
        with pytest.raises(ValueError):
            ai_clients.add(ai_clients.client(key))


def test_an_appimage_is_started_by_its_own_file(monkeypatch):
    monkeypatch.setenv("APPIMAGE", "/home/me/OPxFlasher.AppImage")
    assert mcp.server_command() == {"command": "/home/me/OPxFlasher.AppImage", "args": ["mcp"]}


def test_a_new_pc_gets_the_built_in_adb(monkeypatch):
    from opx import tools

    made = []

    def tool(name):
        if not made:
            raise tools.ToolNotFound("no adb")
        return "adb!"

    monkeypatch.setattr(tools, "Tool", tool)
    monkeypatch.setattr(tools, "install_bundled_tools", lambda: made.append(1) or "37.0.3")
    assert mcp.Server().adb() == "adb!"


def test_cli_lists_and_prints(pc, capsys):
    from opx.cli import main

    assert main(["mcp", "--clients"]) == 0
    assert "LM Studio" in capsys.readouterr().out
    assert main(["mcp", "--print-config", "openclaw"]) == 0
    assert capsys.readouterr().out.startswith("openclaw mcp add opxflasher")
    assert main(["mcp", "--install", "nope"]) == 2
