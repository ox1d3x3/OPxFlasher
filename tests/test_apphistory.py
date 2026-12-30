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
    assert "put back  com.heytap.browser" in text and "knows: 0" in text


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
