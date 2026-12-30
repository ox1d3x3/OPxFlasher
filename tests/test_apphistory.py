"""The debloat history in the exported log: what an AI, the app or the command line did, without private app names."""

import json
import os
import zipfile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from test_ai_debloat import call, rpc, undo, with_user_app  # noqa: E402, F401
from test_flash import phone  # noqa: E402, F401
from test_gui import window  # noqa: E402, F401

from opx import apphistory  # noqa: E402
from opx import apps as ap  # noqa: E402
from opx import mcp_server as mcp  # noqa: E402
from opx import support as sp  # noqa: E402
from opx.session import open_session  # noqa: E402


@pytest.fixture(autouse=True)
def fresh():
    ap._system.clear()
    yield
    ap._system.clear()


def ai(adb, name="LM Studio"):
    srv = mcp.Server(adb)
    rpc(srv, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": name}})
    return srv


def test_what_an_ai_does_is_in_the_history(adb, phone, undo, with_user_app):  # noqa: F811
    srv = ai(adb)
    _, prev = call(srv, "debloat_preview", packages=[{"package": "com.heytap.browser", "level": "safe"}])
    call(srv, "debloat_apply", preview_id=prev["preview_id"], user_agreed=True)
    call(srv, "restore_apps", packages=["com.heytap.browser"])
    assert [(e["what"], e["package"], e["by"]) for e in apphistory.read("FAKE0001")] == [
        ("removed", "com.heytap.browser", "AI: LM Studio"), ("restored", "com.heytap.browser", "AI: LM Studio")]
    text = apphistory.report("FAKE0001")
    assert text.count("--- AI: LM Studio") == 1 and "removed  com.heytap.browser  (uninstalled)" in text
    assert "put back  com.heytap.browser" in text and "not compared with the phone): 0" in text


def test_failures_and_op_debloater_are_there(adb, phone, undo, with_user_app, tmp_path, monkeypatch):  # noqa: F811
    s = open_session("FAKE0001", adb)
    with pytest.raises(ap.AppError):
        ap.remove(s.adb, s.serial, "com.not.there", by="command line")
    monkeypatch.setenv("FAKE_OP_DEBLOAT", "1")
    ap.send_to_op_debloat(s.adb, ["com.heytap.browser"], "picks", s.props, tmp_path, True, s.serial, "Apps page")
    text = apphistory.report(s.serial)
    assert "FAILED" in text and "not installed" in text and "com.not.there" not in text  # not a system app: no name
    assert "list sent to OP Debloater  (1 apps, picks)" in text and "removed  com.heytap.browser  (OP Debloater" in text


def test_the_owners_own_apps_are_never_named(adb, phone, undo, with_user_app, tmp_path):  # noqa: F811
    s = open_session("FAKE0001", adb)
    ap.remove(s.adb, s.serial, "com.whatsapp", by="Apps page")
    ap.remove(s.adb, s.serial, "com.oplus.games", by="Apps page")
    out = sp.export_log(tmp_path / "log.zip", "Removed com.whatsapp for your user\nkept com.whatsapp.w4b", {}, [],
                        terminal="$ adb shell pm uninstall -k --user 0 com.whatsapp",
                        history=apphistory.report(s.serial), own_apps=apphistory.own_apps(s.serial))
    with zipfile.ZipFile(out) as z:
        history = z.read("debloat-history.txt").decode()
        assert apphistory.OWN in history and "com.oplus.games" in history and "FAKE0001" not in history
        assert "com.whatsapp" not in history + z.read("terminal.txt").decode()
        assert z.read("log.txt").decode() == f"Removed {apphistory.OWN} for your user\nkept com.whatsapp.w4b"


def test_runs_from_before_the_history_are_listed(undo):  # noqa: F811
    ap.record_run("S1", ["com.heytap.browser", "com.my.bank"], "AI: Claude")
    text = apphistory.report("S1")
    assert "removed together, by AI: Claude" in text and "com.heytap.browser" in text
    assert "com.my.bank" not in text  # nobody noted whose app that was
    assert apphistory.report("other") == "" and apphistory.report("") == ""


def test_a_damaged_or_full_history_stops_nothing(undo, monkeypatch):  # noqa: F811
    apphistory.note("S1", "removed", "com.a.one")
    f = apphistory.file_for("S1")
    f.write_text(f.read_text() + '{"when": "2026-\n[1]\n')
    apphistory.note("S1", "removed", "com.a.two")
    assert [e["package"] for e in apphistory.read("S1")] == ["com.a.one", "com.a.two"]
    monkeypatch.setattr(apphistory, "MAX_BYTES", 2000)
    for i in range(60):
        apphistory.note("S1", "removed", f"com.a.n{i}")
    got = apphistory.read("S1")
    assert f.stat().st_size < 2300 and got[-1]["package"] == "com.a.n59"
    assert all(json.loads(x) for x in f.read_text().splitlines())
    f.unlink()
    f.mkdir()  # can't be written
    apphistory.note("S1", "removed", "com.a.one")
    assert apphistory.read("S1") == []


def test_export_log_of_the_window_has_it(window, undo, tmp_path, monkeypatch):  # noqa: F811
    from opx.gui import app as gui

    _app, win = window
    ap.remove(win.session.adb, win.session.serial, "com.heytap.browser", by="AI: LM Studio")
    dest = tmp_path / "out.zip"
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", lambda *a, **k: (str(dest), ""))
    win.export_log()
    with zipfile.ZipFile(dest) as z:
        text = z.read("debloat-history.txt").decode()
    assert "AI: LM Studio" in text and "com.heytap.browser" in text and "FAKE0001" not in text


def test_what_came_back_is_told_from_what_is_gone(adb, phone, undo, with_user_app, monkeypatch):  # noqa: F811
    s = open_session("FAKE0001", adb)
    for p in ("com.heytap.browser", "com.oplus.games", "com.coloros.weather2"):
        if p == "com.oplus.games":  # only pausing works for this one
            monkeypatch.setenv("FAKE_UNINSTALL_REFUSED", p)
            monkeypatch.setenv("FAKE_DISABLE_REFUSED", p)
        ap.remove(s.adb, s.serial, p)
    assert ap.suspended_apps(s.adb) == {"com.oplus.games"} and ap.came_back(s.adb, s.serial) == []
    s.adb.run("shell", "cmd package install-existing --user 0 com.heytap.browser")  # another tool puts it back
    assert ap.came_back(s.adb, s.serial) == ["com.heytap.browser"]
    apps = {a.package: a for a in ap.scan_apps(s.adb)}
    assert apps["com.oplus.games"].gone and apps["com.oplus.games"].suspended and not apps["com.heytap.browser"].gone
    srv = ai(adb)
    _, out = call(srv, "list_removed")
    assert [x.split(" = ")[0] for x in out["came_back"]] == ["com.heytap.browser"]
    assert len(out["removed_by_opxflasher"]) == 2
    _, start = call(srv, "debloat_start")
    text = json.dumps(start["apps"])
    assert "com.heytap.browser" in text and "com.oplus.games" not in text and start["came_back"]
    history = apphistory.report(s.serial, ap.came_back(s.adb, s.serial))
    assert "active again on the phone: 1" in history and "checked on the phone: 2" in history


@pytest.mark.parametrize("client, window_first", [("claude-ai", True), ("Claude Desktop", True), ("claude-code", False),
                                                  ("codex", False)])
def test_claude_desktop_gets_opxflashers_own_window(adb, client, window_first):
    srv = mcp.Server(adb, confirm=True)
    rpc(srv, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {"elicitation": {}},
                            "clientInfo": {"name": client}})
    assert srv._own_window() is window_first


def test_opxflasher_asks_unless_told_not_to(monkeypatch):
    from opx import cli

    seen = []
    monkeypatch.setattr(mcp, "serve", lambda confirm: seen.append(confirm) or 0)
    for args in (["mcp"], ["mcp", "--confirm"], ["mcp", "--no-confirm"]):
        assert cli.main(args) == 0
    assert seen == [True, True, False]
