"""The guided update: the steps follow what's really there, and one page leads through them."""

import json
import os

import pytest

from opx import guide, settings
from opx.guide import DONE, LATER, NOW, PROBLEM, WAIT, Guide, Now, Phone

OLD, NEW = "CPH2653_17.0.1.202(EX01)", "CPH2653_17.0.2.300(EX01)"


class Release:
    id, version, ota_version = "77", NEW, ""


def states(g, **now):
    phone = now.pop("phone", Phone())
    return {s.key: s.state for s in guide.steps(g, Now(phone=phone, **now))}


def test_the_way_from_download_to_root():
    g = Guide("S", NEW, rom="/roms/x", rooted=True)
    old, new, rooted = Phone(True, OLD, True), Phone(True, NEW, False), Phone(True, NEW, True)
    assert states(g, phone=old, working="40%") == {"get": WAIT, "flash": LATER, "start": LATER, "root": LATER, "look": LATER}
    assert states(g, phone=old, stopped="no space")["get"] == PROBLEM
    assert states(g, phone=old)["get"] == PROBLEM  # the file is gone
    assert states(g, phone=old, rom_there=True)["flash"] == NOW
    assert states(g, rom_there=True)["flash"] == WAIT  # no phone
    assert states(g, phone=old, rom_there=True, writing=True)["flash"] == WAIT
    g.flashed = 1
    assert states(g, rom_there=True) == {"get": DONE, "flash": DONE, "start": WAIT, "root": LATER, "look": LATER}
    assert states(g, phone=old, rom_there=True)["start"] == PROBLEM  # it started, and still runs the old build
    assert states(g, phone=new) == {"get": DONE, "flash": DONE, "start": DONE, "root": NOW, "look": LATER}
    assert states(g, phone=rooted)["look"] == NOW
    g.skip_root = True
    assert states(g, phone=new)["root"] == DONE


def test_done_some_other_way_counts_too():
    g = Guide("S", NEW, rooted=False)  # never flashed from here, the file is gone, but the phone runs it
    assert states(g, phone=Phone(True, NEW, False)) == {"get": DONE, "flash": DONE, "start": DONE, "look": NOW}
    assert guide.updated(g, "CPH2653_17.0.3.100(EX01)") and not guide.updated(g, OLD) and not guide.updated(g, "")


def test_root_offers_what_this_owner_has():
    g, new = Guide("S", NEW, rooted=True, flashed=1), Phone(True, NEW, False)

    def keys(**now):
        return [k for k, _ in next(s for s in guide.steps(g, Now(phone=new, **now)) if s.key == "root").buttons]

    assert keys() == ["root", "refresh", "skip_root"]
    assert keys(recovery="AERA") == ["root", "recovery", "refresh", "skip_root"]
    assert keys(kernel="my-kernel.img", recovery="AERA") == ["reroot", "refresh", "skip_root"]


@pytest.mark.parametrize("path, its", [
    ("/r/CPH2653-17-0-2-300-fullrom-GLO", True), ("/r/CPH2653_17.0.2.300(EX01).zip", True), ("/mine/renamed", True),
    ("/r/CPH2653-17-0-2-3001.zip", False), ("/r/CPH2653-17-0-1-202-fullrom-GLO", False), ("", False)])
def test_which_flash_was_the_updates(path, its):
    assert guide.is_of(Guide("S", NEW, rom="/mine/renamed"), path) == its


def test_remembered_per_phone_and_garbage_is_no_guide():
    a = guide.begin("A", Release, "/roms", OLD, True)
    assert guide.load("A") == a and guide.load("B") is None and guide.load("") is None
    assert guide.flashed("A", "/roms/other.zip") is None and guide.load("A").flashed == 0
    assert guide.flashed("A", "/roms/CPH2653-17-0-2-300.zip").flashed
    b = guide.begin("B", Release, "/roms", OLD, False)
    b.started += 5
    guide.save(b)
    assert guide.latest().serial == "B"
    guide.end("B")
    assert guide.latest().serial == "A"
    settings.put(guide.KEY, {"A": {"serial": "A"}, "C": "x", "D": {"serial": "D", "version": "no numbers"}, "E": {
        "serial": "E", "version": 5}})
    assert guide.latest() is None


pytest.importorskip("PySide6")
from test_gui import settle, window  # noqa: E402,F401


def test_the_page_leads_through_it(window, adb_env, monkeypatch, tmp_path):  # noqa: F811
    app, win = window
    page = win.guide_page
    win.show()
    win.tabs.setCurrentWidget(page)
    assert "PJZ110_16.0.3.501" in page.head.text() and not page.check_btn.isHidden() and page.cards[0].isHidden()

    def phone(build, root):
        f = adb_env / "props.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "ro.build.display.id": build}))
        monkeypatch.setitem(os.environ, "FAKE_ACCESS", "su" if root else "none")
        win.refresh_devices()
        settle(app)

    phone(OLD, True)
    rom = tmp_path / "CPH2653-17-0-2-300-fullrom-GLO"
    rom.mkdir()
    g = guide.begin(win.session.serial, Release, tmp_path, OLD, True)
    g.rom = str(rom)
    guide.save(g)
    page.refresh()
    checked = []
    monkeypatch.setattr(win, "check_rom", lambda: checked.append((win.rom_edit.text(), win._flash_after_check)))
    flash = page.cards[1].buttons[0]
    assert flash.text() == "Check and flash..." and flash.isEnabled()
    flash.click()
    assert checked == [(str(rom), True)] and win.tabs.current_page() is win.rom_tab

    win._guide_goes_on(g.serial, str(rom))  # what a finished flash calls
    assert win.tabs.current_page() is page and "still runs" in page.cards[2].text.text()
    phone(NEW, False)
    assert page.cards[2].mark.text() == "✓" and page.cards[3].title.text() == "Get root back"
    page.cards[3].buttons[0].click()
    assert win.tabs.current_page() is win.root_tab and win.root_tab.rom_edit.text() == str(rom)
    monkeypatch.setitem(os.environ, "FAKE_ACCESS", "su")
    page.act("refresh")
    settle(app)
    assert "Updated to" in page.head.text()
    page.act("finish")
    assert guide.load(g.serial) is None and page.cards[0].isHidden()


def test_the_page_follows_the_download(window, tmp_path, monkeypatch):  # noqa: F811
    from opx import catalog
    from opx.gui.downloads import DONE as FINISHED
    from opx.gui.downloads import FAILED, Download

    app, win = window
    monkeypatch.setattr(win.downloads, "go_on", lambda: None)
    rel = catalog.Release("77", "OP 13", "GLO", "CPH2653", NEW, "5", "2026-12-01 01:00", "2026-12-01", "", 8_000_000_000,
                          source_url="https://x")
    d = win.downloads.add(Download(rel, tmp_path, make_zip=True, is_update=True))
    guide.begin(win.session.serial, rel, tmp_path, OLD, False)
    page = win.guide_page
    page.refresh()
    assert page.steps[0].state == WAIT and [s.key for s in page.steps] == ["get", "flash", "start", "look"]
    d.state, d.note = FAILED, "The disk is full."
    page.refresh()
    assert page.steps[0].state == PROBLEM and "disk is full" in page.steps[0].text
    page.act("resume")
    assert d.state == "waiting"
    made = tmp_path / "x.zip"
    made.write_bytes(b"z")
    d.state, d.converted = FINISHED, {"zip": made}
    page.refresh()
    win.downloads.clear_finished()  # the list is cleared: the file still counts
    page.refresh()
    assert page.steps[0].state == DONE and page.steps[1].state == NOW
    made.unlink()
    page.refresh()
    assert page.steps[0].state == PROBLEM and page.steps[0].buttons[0][0] == "check"
