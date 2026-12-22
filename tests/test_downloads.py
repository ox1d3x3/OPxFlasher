"""ROM downloads in the background: the manager, the button and panel, and the Official ROMs page around them."""

import threading
from pathlib import Path

import pytest
from test_gui import rom_page, settle, until, window  # noqa: F401

from opx import catalog, otadl, settings
from opx.gui import downloads as dl
from opx.gui.catalog_page import smart_order


def rel(id_, version, region="GLO", model="CPH2653", built="", size=1000, latest=False):
    return catalog.Release(id_, "OP 13", region, model, version, build_timestamp=built, size=size, is_latest=latest,
                           source_url="https://example.invalid/x.zip")


ROMS = [
    rel("g3", "CPH2653_16.0.3.501(EX01)", built="2026-01-21"),
    rel("e2", "CPH2653_17.0.0.102(EX01)", "EU", built="2026-10-22", size=2000, latest=True),
    rel("g2", "CPH2653_17.0.0.102(EX01)", built="2026-10-21"),
    rel("g1", "CPH2653_17.0.1.202(EX01)", built="2026-11-13", size=3000, latest=True),
    rel("g10", "CPH2653_16.0.10.600(EX01)", built="2026-08-21"),
    rel("e10", "CPH2653_16.0.10.600(EX01)", "EU", built="2026-08-22"),
]


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "path", lambda: tmp_path / "settings.json")


class Server:
    """catalog.download, holding each download until it's let go."""

    def __init__(self, monkeypatch, fail=None):
        self.go = threading.Event()
        self.order: list[str] = []
        self.fail = fail
        monkeypatch.setattr(catalog, "download", self.download)

    def download(self, release, folder, progress=None, cancel=None, stage=None, android="", build=""):
        self.order.append(release.id)
        stage("Downloading over 4 connection(s)...")
        progress(release.size // 4, release.size)
        part = folder / (release.filename + ".part")
        part.write_bytes(b"part")
        while not self.go.wait(0.01):
            if cancel():
                raise catalog.DownloadPaused("Download paused at 1 of 4 MB. Start it again to resume.")
        if self.fail:
            raise catalog.CatalogError(self.fail)
        part.unlink()
        out = folder / release.filename
        out.write_bytes(b"x" * release.size)
        return out


@pytest.fixture
def page(window, monkeypatch, tmp_path):  # noqa: F811
    app, win = window
    monkeypatch.setattr(catalog, "for_phone", lambda model: list(ROMS))
    yield app, win, rom_page(app, win, tmp_path / "dl", "CPH2653")
    win.downloads.shutdown()


# --- sorting -----------------------------------------------------------------------------------


def test_smart_order_groups_regions_and_compares_versions_by_number():
    ids = [r.id for r in smart_order(ROMS, "CPH2653")]
    assert ids == ["g1", "g2", "g10", "g3", "e2", "e10"]  # 16.0.10 above 16.0.3; each region together
    ids = [r.id for r in smart_order(ROMS, "CPH2653", "EU")]
    assert ids == ["e2", "e10", "g1", "g2", "g10", "g3"]  # the phone's own region first
    china = rel("c1", "PJZ110_18.0.0.1(CN01)", "CN", "PJZ110")
    assert smart_order([china, *ROMS], "CPH2653")[-1] is china  # another model comes last, however new


def test_the_phones_region_is_picked_and_columns_sort(page):
    app, win, p = page
    assert [b.text() for b in p.region_btns.values()] == ["All  6", "Global  4", "Europe  2"]
    assert p.selected().id == "g1" and p.table.item(0, 6).text() == "Latest"
    p.open("CPH2653", region="EU")
    settle(app)
    assert [r.id for r in p.releases] == ["e2", "e10"] and p.selected().id == "e2"  # never the Global one by accident
    p.show_region("")
    assert [r.id for r in p.releases][:2] == ["e2", "e10"] and p.selected().id == "e2"  # the choice stays
    assert p.table.item(2, 6).text() == "Other region, latest"

    head = p.table.horizontalHeader()
    head.sectionClicked.emit(5)  # size: the biggest first, then the other way round
    assert p.releases[0].id == "g1" and p.selected().id == "e2"
    head.sectionClicked.emit(5)
    assert p.releases[-1].id == "g1"
    head.sectionClicked.emit(0)
    assert [r.version.split("_")[1][:9] for r in p.releases] == [
        "17.0.1.20", "17.0.0.10", "17.0.0.10", "16.0.10.6", "16.0.10.6", "16.0.3.50"]


def test_an_update_starts_by_itself_once(page, monkeypatch):
    app, win, p = page
    server = Server(monkeypatch)
    p.open("CPH2653", region="GLO", select_id="e2", headline="Update for your phone: X")
    settle(app)
    assert p.selected().id == "e2" and "Update for your phone" in p.status.text()  # though it's another region
    d = win.downloads.active
    assert d.is_update and not d.converts and "Check and install" in win.downloads_panel.cards[d].use_btn.text()
    win.downloads.remove(d)
    until(app, lambda: not win.downloads.items)
    p.load()  # the list again: not the download again
    settle(app)
    assert not win.downloads.items and server.order == ["e2"]


def test_a_late_answer_for_another_phone_is_ignored(page):
    app, win, p = page
    p._answered((p.loading - 1, []))
    assert len(p.releases) == 6


def test_the_model_can_be_typed_and_is_remembered(page):
    app, win, p = page
    p.model_edit.setText("pjz110")
    p.look_up()
    settle(app)
    assert p.model == "PJZ110" and settings.get("catalog_model") == "PJZ110"


# --- the queue ------------------------------------------------------------------------------------


def test_downloads_queue_and_the_app_stays_usable(page, monkeypatch, tmp_path):
    app, win, p = page
    server = Server(monkeypatch)
    p.download()
    first = win.downloads.active
    until(app, lambda: first.fraction == 0.25)
    assert not win.busy and win.start_btn.isEnabled()
    assert "25%" in win.downloads_btn.toolTip() and p.table.item(0, 6).text() in ("", "Latest")  # page not on screen
    assert not p.download_btn.isEnabled()  # that one is running
    p._select("g2")
    assert p.download_btn.isEnabled()
    p.download()
    second = win.downloads.items[1]
    assert second.state == "waiting" and server.order == ["g1"]
    assert win.downloads.add(dl.Download(ROMS[2], p.folder)) is second  # not twice

    chosen = win.rom_edit.text()
    server.go.set()
    until(app, lambda: second.state == "done")
    assert server.order == ["g1", "g2"] and first.state == "done"
    assert win.rom_edit.text() == chosen  # finishing in the background changes nothing under your hands
    assert "Ready" in win.downloads_btn.toolTip()
    win.show()
    win.tabs.setCurrentWidget(p)
    settle(app, 2)
    assert p.table.item(0, 6).text() == "Downloaded"
    win.downloads_panel.open()
    assert "Ready" not in win.downloads_btn.toolTip()  # seen
    log = win.log.toPlainText()
    assert "CPH2653_17.0.1.202(EX01): 20%" in log and "Done: CPH2653_17.0.1.202(EX01)" in log


def test_pause_frees_the_queue_and_cancel_deletes_the_part(page, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox

    app, win, p = page
    server = Server(monkeypatch)
    p.download()
    first = win.downloads.active
    until(app, lambda: first.fraction == 0.25)
    p._select("g2")
    p.download()
    second = win.downloads.items[1]
    win.downloads_panel.cards[first].pause_btn.click()
    until(app, lambda: first.state == "paused" and second.fraction == 0.25)
    part = p.folder / (first.release.filename + ".part")
    assert part.exists()

    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))
    win.downloads_panel.cards[first].remove_btn.click()
    assert first in win.downloads.items and part.exists()  # asked, and kept
    win.downloads_panel.cards[first].remove_btn.click()
    assert first not in win.downloads.items and not part.exists()

    win.downloads.remove(second)  # while it runs: stops first
    until(app, lambda: not win.downloads.items)
    assert win.downloads.active is None and not list(p.folder.glob("*.part"))
    assert server.order == ["g1", "g2"]


def test_a_failed_download_says_why_and_can_be_tried_again(page, monkeypatch):
    app, win, p = page
    server = Server(monkeypatch, fail="The official server keeps refusing the download link.")
    server.go.set()
    p.download()
    d = win.downloads.items[0]
    until(app, lambda: d.state == "failed")
    card = win.downloads_panel.cards[d]
    assert "keeps refusing" in card.line.text() and "Stopped" in win.downloads_btn.toolTip()
    server.fail = None
    card.resume_btn.click()
    until(app, lambda: d.state == "done")


def test_unfinished_downloads_come_back_paused_after_a_restart(page, monkeypatch):
    app, win, p = page
    Server(monkeypatch)
    p.for_recovery.setChecked(True)
    p.hw_cn.setChecked(True)
    p.download_and_convert()
    until(app, lambda: win.downloads.active.fraction == 0.25)
    win.downloads.shutdown()

    again = dl.DownloadManager()
    again.restore()
    (d,) = again.items
    assert d.state == "paused" and again.active is None  # nothing starts by itself
    assert (d.release.id, d.make_folder, d.make_zip, d.hardware) == ("g1", True, True, "cn")
    again.remove(d)
    assert settings.get("downloads") == []
    settings.put("downloads", ["nonsense", {"folder": "x"}])
    again.restore()  # a damaged settings file is no reason not to start
    assert again.items == []


def test_a_stopped_or_failed_build_keeps_the_download(page, monkeypatch):
    app, win, p = page
    Server(monkeypatch).go.set()
    calls = []

    def build(path, *a, **k):
        calls.append(path)
        if len(calls) == 1:
            raise RuntimeError("disk full")
        return {"folder": path.parent}

    monkeypatch.setattr(dl, "convert_download", build)
    p.download_and_convert()
    d = win.downloads.items[0]
    until(app, lambda: d.state == "failed")
    assert "disk full" in d.note and d.downloaded.exists()
    win.downloads.resume(d)
    until(app, lambda: d.state == "done")
    assert len(calls) == 2 and calls[0] == calls[1]  # built again, not downloaded again


# --- the window ----------------------------------------------------------------------------------


def test_quitting_asks_while_a_download_runs(page, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    app, win, p = page
    Server(monkeypatch)
    win.show()
    p.download()
    d = win.downloads.active
    until(app, lambda: d.fraction == 0.25)
    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Close]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))
    assert not win.close() and not d.cancel.is_set()
    assert win.close() and d.cancel.is_set() and not answers


def test_the_queue_does_not_go_on_after_quitting(page, monkeypatch):
    app, win, p = page
    server = Server(monkeypatch)
    p.download()
    until(app, lambda: win.downloads.active.fraction == 0.25)
    p._select("g2")
    p.download()
    win.downloads.shutdown()
    settle(app, 5)
    assert server.order == ["g1"] and len(settings.get("downloads")) == 2


def test_use_this_rom_waits_for_the_phone_and_only_an_update_goes_on_to_flashing(page, monkeypatch, tmp_path):
    app, win, p = page
    checked = []
    monkeypatch.setattr(win, "check_rom", lambda: checked.append(win.rom_edit.text()))
    d = dl.Download(ROMS[0], tmp_path, state=dl.DONE, downloaded=tmp_path / "a.zip")
    win.use_download(d)
    assert not checked  # the file is gone
    d.downloaded.write_bytes(b"PK")
    win.busy = True
    win.use_download(d)
    assert not checked  # a backup or flash is running
    win.busy = False
    win.use_download(d)
    assert checked == [str(d.downloaded)] and not win._flash_after_check
    assert win.tabs.current_page() is win.rom_tab
    d.is_update = True
    win.use_download(d)
    assert win._flash_after_check
    win._job_failed(RuntimeError("x"))
    assert not win._flash_after_check  # a failed check doesn't open the flash window for a later ROM


@pytest.mark.parametrize("points", [10, 14])
def test_no_download_is_wider_than_the_panel(page, monkeypatch, points):
    """Large text, and on Windows' CI a much wider font than ours."""
    from test_look import bigger, cut_off

    from opx.gui import theme

    app, win, p = page
    Server(monkeypatch)
    before = app.styleSheet()
    theme.apply(app, "dark")
    bigger(app, points)
    try:
        win.resize(900, 620)
        win.show()
        p.download()
        until(app, lambda: win.downloads.active.fraction == 0.25)
        for i, folder in enumerate((p.folder / ("a_long_folder_name" * 5),
                                    r"C:\Users\somebody\AppData\Local\Temp\folders\in\folders\Downloads\OPxFlasher")):
            win.downloads.items.append(dl.Download(ROMS[i], Path(folder), state=dl.DONE))
        win.downloads.changed.emit(None)
        win.downloads_panel.open()
        settle(app, 5)
        assert not cut_off(win.downloads_panel), cut_off(win.downloads_panel)
        assert win.rect().contains(win.downloads_panel.geometry())
    finally:
        app.setStyleSheet(before)


def test_the_panel_stays_inside_the_window_and_closes_on_a_click_elsewhere(page, monkeypatch):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from test_look import cut_off

    app, win, p = page
    Server(monkeypatch)
    win.resize(900, 620)
    win.show()
    p.download()
    p._select("g2")
    p.download()
    panel = win.downloads_panel
    panel.open()
    panel.cards[win.downloads.active].log_btn.setChecked(True)
    settle(app, 5)
    assert win.rect().contains(panel.geometry()) and not cut_off(panel)
    assert win.menuBar().isNativeMenuBar() or win.downloads_btn.width() == win.downloads_btn.sizeHint().width()
    QTest.mouseClick(panel.cards[win.downloads.active].title, Qt.MouseButton.LeftButton)
    assert panel.isVisible()
    QTest.mouseClick(win.tabs.currentWidget().viewport(), Qt.MouseButton.LeftButton, pos=QPoint(6, 6))
    assert not panel.isVisible() and not win.downloads_btn.isChecked()


def test_no_room_on_the_disk_is_said_before_it_starts(page, monkeypatch):
    from collections import namedtuple

    from PySide6.QtWidgets import QMessageBox

    from opx.gui import catalog_page

    app, win, p = page
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[2]))
    monkeypatch.setattr(catalog_page.shutil, "disk_usage", lambda _p: namedtuple("U", "free")(10))
    p.download()
    assert "Not enough space" in said[0] and not win.downloads.items

    # enough for the package but not for building from it as well: only a guess, so it asks
    monkeypatch.setattr(catalog_page.shutil, "disk_usage", lambda _p: namedtuple("U", "free")(4000))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: said.append(a[2]) or QMessageBox.StandardButton.Cancel)
    p.download_and_convert()
    assert "may not fit" in said[1] and not win.downloads.items


def test_the_terminal_opens_at_its_newest_line_and_gives_its_room_back(window):  # noqa: F811
    from PySide6.QtWidgets import QAbstractSlider

    app, win = window
    win.show()
    for i in range(200):
        win.say(f"line {i}, long enough to wrap when the terminal is narrow " * 3)
    win.log_drawer.open_terminal()
    settle(app, 5)
    bar = win.log_drawer.terminal.view.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()
    win.resize(900, 700)
    settle(app, 3)
    assert bar.value() == bar.maximum()
    bar.triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)  # the user reads something above
    win.say("a new line")
    until(app, lambda: "a new line" in win.log_drawer.terminal.view.toPlainText())
    assert bar.value() == 0
    split = win.log_drawer.parentWidget()
    win.log_drawer.toggle.setChecked(False)
    settle(app, 3)
    assert split.sizes()[1] <= win.log_drawer.bar.sizeHint().height()


# --- the download engine --------------------------------------------------------------------------


def test_a_package_that_is_there_already_is_checked_not_downloaded_again(tmp_path):
    import hashlib
    import zipfile

    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("payload.bin", b"p" * 5000)
    data = path.read_bytes()
    r = rel("r", "CPH2653_17.0.1.202(EX01)", size=len(data))
    r.md5 = hashlib.md5(data).hexdigest()
    path.rename(tmp_path / r.filename)

    def no_network(*a, **k):
        raise OSError("asked the network")

    stages = []
    assert catalog.download(r, tmp_path, stage=stages.append, opener=no_network) == tmp_path / r.filename
    assert "Already downloaded" in stages[0]
    (tmp_path / r.filename).write_bytes(b"\0" * len(data))  # the right size, damaged
    with pytest.raises(catalog.CatalogError):
        catalog.download(r, tmp_path, stage=stages.append, opener=no_network)
    assert "damaged" in stages[-2] or "damaged" in stages[-1]


def test_saved_progress(tmp_path):
    out = tmp_path / "a.zip"
    assert otadl.saved_progress(out) == (0, 0)
    (tmp_path / "a.zip.part.json").write_text('{"key": {"size": 100}, "segments": [[0, 49, 20], [50, 99, 5]]}')
    assert otadl.saved_progress(out) == (0, 0)  # nothing to resume without the file itself
    (tmp_path / "a.zip.part").write_bytes(b"")
    assert otadl.saved_progress(out) == (25, 100)


def test_pause_and_resume_with_the_real_download_engine(page, monkeypatch, tmp_path):
    import time

    import test_otadl as srv

    app, win, p = page
    monkeypatch.setattr(otadl, "SEGMENT_MIN", 64 * 1024)
    monkeypatch.setattr(otadl, "CHUNK", 16 * 1024)
    server = srv.OplusServer()
    slow = [True]

    def urlopen(req, timeout=None):
        resp = server(req, timeout)
        read = resp.read
        resp.read = lambda n=-1: (time.sleep(0.25 if slow[0] else 0), read(n))[1]
        return resp

    monkeypatch.setattr(otadl.urllib.request, "urlopen", urlopen)
    r = rel("r", "CPH2653_17.0.1.202(EX01)", size=len(srv.PKG))
    r.source_url, r.md5 = srv.CHECK, srv.MD5
    d = win.downloads.add(dl.Download(r, tmp_path / "dl"))
    until(app, lambda: d.done > 0)
    win.downloads.pause(d)
    until(app, lambda: d.state == "paused")
    kept = otadl.saved_progress(d.folder / r.filename)[0]
    assert 0 < kept < r.size

    again = dl.DownloadManager()  # the app was closed and started again
    again.restore()
    (d2,) = again.items
    assert d2.done == kept and d2.total == r.size
    slow[0] = False
    again.resume(d2)
    until(app, lambda: d2.state in ("done", "failed"))
    assert d2.state == "done", d2.note
    assert d2.downloaded.read_bytes() == srv.PKG and not list(d2.folder.glob("*.part*"))
    assert any("Resuming" in line for line in d2.log)
