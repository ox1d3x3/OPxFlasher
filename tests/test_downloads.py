"""Jobs in the background (downloads, builds, checks): the manager, the button and panel, the pages around them."""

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


def test_the_page_starts_with_the_phones_saved_profile(page, tmp_path):
    from opx import romprofile as rp

    app, win, p = page
    mine = rp.RomProfile(make_folder=False, make_zip=True, hardware="cn", keep_recovery=True, keep_logo=True,
                         folder=str(tmp_path / "roms"))
    rp.save("Mine", mine, "S1")
    p.open("CPH2653", region="GLO", serial="S1")
    settle(app)
    now = (p.for_opx.isChecked(), p.for_recovery.isChecked(), p.hardware, p.keep_recovery.isChecked(),
           p.keep_logo.isChecked(), p.folder)
    assert now == (False, True, "cn", True, True, tmp_path / "roms") and "Mine" in p.status.text()
    p.for_opx.setChecked(True)
    p.open("CPH2653", region="GLO", serial="S1")  # back on the page: what was changed here stays
    assert p.for_opx.isChecked()
    p.open("CPH2653", region="GLO", hardware="global", serial="S1")  # set on the Phone page: that wins
    assert p.hardware == "global"
    settle(app)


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
    assert first.state == "cleaning"  # at once; the file goes in the background
    until(app, lambda: first not in win.downloads.items)
    assert not part.exists()

    win.downloads.remove(second)  # while it runs: stops first
    until(app, lambda: not win.downloads.items)
    assert win.downloads.active is None and not list(p.folder.glob("*.part"))
    assert server.order == ["g1", "g2"]


class SlowDisk:
    """Deleting takes as long as Windows needs for gigabytes: until it's let go."""

    def __init__(self, monkeypatch):
        self.go, self.at_it = threading.Event(), threading.Event()
        real = catalog.discard_partial

        def discard(folder, release, progress=None):
            progress(1000, 3000)
            self.at_it.set()
            assert self.go.wait(30)
            real(folder, release, progress)

        monkeypatch.setattr(catalog, "discard_partial", discard)


def test_cancelling_shows_each_step_and_never_holds_up_the_window(page, monkeypatch):
    import time

    from PySide6.QtWidgets import QMessageBox

    app, win, p = page
    Server(monkeypatch)
    disk = SlowDisk(monkeypatch)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    win.show()
    win.tabs.setCurrentWidget(p)
    p.download()
    d = win.downloads.active
    until(app, lambda: d.fraction == 0.25)
    win.downloads_panel.open()
    card = win.downloads_panel.cards[d]
    card.remove_btn.click()
    assert "Cancelling" in card.state.text() and "Cancelling" in win.downloads_btn.toolTip()  # before anything else
    until(app, lambda: d.state == "cleaning" and d.done == 1000)
    assert "Cleaning up 33%" in card.state.text() and "0 of 0 MB" in card.line.text() and card.bar.isVisible()
    assert not card.remove_btn.isVisible() and not card.resume_btn.isVisible() and not card.pause_btn.isVisible()
    worst, end = 0.0, time.monotonic() + 0.6
    while time.monotonic() < end:  # the disk is busy all this time
        start = time.perf_counter()
        app.processEvents()
        worst = max(worst, time.perf_counter() - start)
    assert worst < 0.4 and win.downloads.active is None and not win.busy

    # the same ROM again meanwhile: it waits until the old file is gone, and isn't deleted with it
    assert p.download_btn.isEnabled()
    p.download()
    new = win.downloads.items[-1]
    settle(app, 5)
    assert new is not d and new.state == "waiting" and win.downloads.active is None
    disk.go.set()
    until(app, lambda: d not in win.downloads.items and new.fraction == 0.25)
    assert win.downloads.active is new and (p.folder / (new.release.filename + ".part")).exists()
    log = win.log.toPlainText()
    assert "Download cancelled" in log and "Removed the unfinished download" in log and "to resume" not in log


def test_a_file_that_cant_be_deleted_is_said_and_can_be_tried_again(page, monkeypatch):
    app, win, p = page
    Server(monkeypatch)
    p.download()
    d = win.downloads.active
    until(app, lambda: d.fraction == 0.25)
    real = catalog.discard_partial

    def locked(*_a):
        raise PermissionError(13, "used by another program")

    monkeypatch.setattr(catalog, "discard_partial", locked)
    win.downloads.remove(d)
    until(app, lambda: d.state == "failed")
    assert "couldn't be deleted" in win.downloads_panel.cards[d].d.note and d in win.downloads.items
    monkeypatch.setattr(catalog, "discard_partial", real)
    win.downloads.remove(d)
    until(app, lambda: not win.downloads.items)
    assert not list(p.folder.glob("*.part"))


def test_closing_the_app_while_it_cleans_up_finishes_next_time(page, monkeypatch):
    app, win, p = page
    Server(monkeypatch)
    disk = SlowDisk(monkeypatch)
    p.download()
    d = win.downloads.active
    until(app, lambda: d.fraction == 0.25)
    win.downloads.remove(d)
    until(app, disk.at_it.is_set)
    saved = settings.get("downloads")
    win.downloads.shutdown(wait=0.1)
    assert saved[0]["delete"] is True and list(p.folder.glob("*.part"))
    disk.go.set()
    settings.put("downloads", saved)  # as a killed app leaves it
    again = dl.DownloadManager()
    again.restore()
    until(app, lambda: not again.items)
    assert not list(p.folder.glob("*.part")) and settings.get("downloads") == []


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
    until(app, lambda: not again.items)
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
    from PySide6.QtWidgets import QScrollArea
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
    QTest.mouseClick(win.tabs.currentWidget().findChild(QScrollArea).viewport(), Qt.MouseButton.LeftButton, pos=QPoint(6, 6))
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
    split = win.log_drawer.split
    win.log_drawer.toggle.setChecked(False)
    settle(app, 3)
    assert split.sizes()[1] <= win.log_drawer.bar.sizeHint().height()


# --- builds and checks -------------------------------------------------------------------------------


class Disk:
    """opx.convert and opx.rom.verify, holding each job until it's let go."""

    def __init__(self, monkeypatch):
        from opx import convert as cv
        from opx.rom import verify as vf

        self.go = threading.Event()
        self.order, self.together, self.now = [], 0, 0
        monkeypatch.setattr(cv, "convert", lambda rom, out, **k: self.run("replace", out, **k))
        monkeypatch.setattr(cv, "convert_or_reuse", lambda rom, out, **k: self.run("build", out, **k))
        monkeypatch.setattr(dl, "convert_download", lambda path, *a, **k: self.run("after download", path.parent, **k))
        monkeypatch.setattr(vf, "verify", self.verify)

    def run(self, name, out, progress=None, cancel=None, **k):
        self.order.append(name)
        self.now += 1
        self.together = max(self.together, self.now)
        try:
            progress("boot", 1, 4)
            while not self.go.wait(0.01):
                if cancel():
                    raise RuntimeError("Cancelled; nothing was kept.")
            return {"folder": out}
        finally:
            self.now -= 1

    def verify(self, path, deep=True, progress=None, cancel=None):
        from types import SimpleNamespace as NS

        from opx.rom import verify as vf

        self.order.append("verify")
        progress("boot", 1, 4)
        while not self.go.wait(0.01):
            if cancel():
                raise vf.VerifyCancelled()
        bad = vf.Finding(vf.FAIL, "Integrity", "boot is damaged")
        d = NS(ok=True, convertible=(True, ""), label="Full OTA zip", total_size=1)
        return NS(verdict="FAILED", deep=deep, sorted_findings=lambda: [bad], targets=[], needs_conversion=False,
                  detection=d, failed=True, images=[], lines=lambda: ["FAIL Integrity: boot is damaged"])


def a_build(folder, **more):
    from types import SimpleNamespace as NS

    return dl.Build(NS(path=folder / "rom.zip"), folder, {"make_folder": True}, **more)


def test_a_check_runs_next_to_a_download_and_shows_its_result(page, monkeypatch, tmp_path):
    app, win, p = page
    Server(monkeypatch)
    disk = Disk(monkeypatch)
    p.download()
    rom = tmp_path / "C_rom.zip"
    rom.write_bytes(b"PK")
    win.rom_edit.setText(str(rom))
    win.open_verify()
    job = win.verify_page.job
    until(app, lambda: job.fraction == 0.25 and win.downloads.active.fraction == 0.25)
    assert len(win.downloads.running) == 2 and "+1" in win.downloads_btn.toolTip() and not win.busy
    assert "Checking boot" in job.note
    win.tabs.setCurrentIndex(1)  # off to another page
    disk.go.set()
    until(app, lambda: job.state == "done")
    card = win.downloads_panel.cards[job]
    assert card.state.text() == "Damaged" and "Don't flash" in card.line.text() and not card.folder_btn.isVisibleTo(card)
    assert "FAIL Integrity: boot is damaged" in win.log.toPlainText()
    card.use_btn.click()  # Show result
    assert win.tabs.current_page() is win.verify_page and "don't flash" in win.verify_page.verdict.text()
    assert win.verify_page.table.rowCount() == 1 and not win.verify_page.build_btn.isVisibleTo(win.verify_page.footer)


def test_a_check_can_be_stopped_from_its_page(page, monkeypatch, tmp_path):
    app, win, p = page
    Disk(monkeypatch)
    rom = tmp_path / "rom.zip"
    rom.write_bytes(b"PK")
    win.rom_edit.setText(str(rom))
    win.open_verify()
    v = win.verify_page
    until(app, lambda: v.job.fraction == 0.25)
    assert v.stop_btn.isVisibleTo(v.footer) and not v.verify_btn.isVisibleTo(v.footer)
    v.stop_btn.click()
    until(app, lambda: not win.downloads.items)
    assert v.verify_btn.isVisibleTo(v.footer) and "Stopped" in v.verdict.text()


def test_only_one_build_at_a_time_also_after_a_download(page, monkeypatch, tmp_path):
    app, win, p = page
    Server(monkeypatch).go.set()
    disk = Disk(monkeypatch)
    build = win.downloads.start(a_build(tmp_path))
    until(app, lambda: build.fraction == 0.25)
    p.download_and_convert()
    d = win.downloads.active
    until(app, lambda: "Waiting for the other build" in d.note)
    assert disk.order == ["build"]
    disk.go.set()
    until(app, lambda: d.state == "done" and build.state == "done")
    assert disk.order == ["build", "after download"] and disk.together == 1


def test_a_build_never_replaces_files_a_flash_may_need(page, monkeypatch, tmp_path):
    """Replacing deletes the old image folder: the window that used to block everything is gone, so this must hold."""
    from PySide6.QtWidgets import QMessageBox

    app, win, p = page
    disk = Disk(monkeypatch)
    old = tmp_path / "rom-fullrom-CN"
    win.writing = True  # a flash
    win._set_busy(True)
    build = win.downloads.start(a_build(tmp_path, replaces=(old,), fresh=True))
    settle(app, 5)
    assert build.state == "waiting" and "a flash may still need" in win.downloads_panel.cards[build].line.text()
    other = win.downloads.start(a_build(tmp_path))  # deletes nothing: goes on
    disk.go.set()
    until(app, lambda: other.state == "done")
    assert build.state == "waiting" and disk.order == ["build"]

    win._set_busy(False)  # another job ended (verifying a backup, say): the flash still runs
    settle(app, 5)
    assert build.state == "waiting"

    win.writing = False
    win.unfinished_rom = old / "images"  # the flash stopped halfway: Resume needs these files
    win._set_busy(False)
    settle(app, 5)
    assert build.state == "waiting"
    disk.go.clear()
    win.unfinished_rom = None
    win._set_busy(False)
    until(app, lambda: build.fraction == 0.25)
    assert disk.order[-1] == "replace"

    said = []  # and the other way round: no flash from a folder that's being rewritten
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: said.append(a[2]))
    assert win._being_replaced(old) and win._being_replaced(old / "boot.img") and "built again" in said[0]
    assert not win._being_replaced(tmp_path / "another-rom.zip")
    disk.go.set()
    until(app, lambda: build.state == "done")
    assert not win._being_replaced(old)


def test_replacing_what_a_stopped_flash_needs_asks_first(page, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    from test_convert import make_ota
    from test_gui import build_page

    app, win, p = page
    ota, _ = make_ota(tmp_path)
    b = build_page(app, win, ota)
    b.start()
    until(app, lambda: bool(b.made))
    made, first = b.made["folder"], b.job
    win.unfinished_rom = made
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(x for x in self.buttons() if x.text() == "Replace"))
    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))
    b.start()
    assert b.job is first and first in win.downloads.items and win.unfinished_rom == made and made.is_dir()
    b.start()
    assert win.unfinished_rom is None and b.job is not first and b.job.touches(made / "boot.img")
    until(app, lambda: bool(b.made))
    assert made.is_dir() and win.downloads.items == [b.job]


@pytest.mark.parametrize("points", [10, 14])
def test_the_verify_and_build_pages_fit_with_results_in_them(page, monkeypatch, tmp_path, points):
    from test_convert import make_ota
    from test_look import bigger, cut_off

    from opx.gui import theme

    app, win, p = page
    ota, _ = make_ota(tmp_path)
    ota = ota.rename(tmp_path / ("PJZ110_11.F.07_2070_202610080010-17-0-1-202" + "_a_very_long_name" * 6 + ".zip"))
    before = app.styleSheet()
    theme.apply(app, "dark")
    bigger(app, points)
    try:
        win.resize(900, 620)
        win.show()
        win.rom_edit.setText(str(ota))
        win.open_verify()
        until(app, lambda: win.verify_page.report is not None)
        settle(app, 3)
        assert not cut_off(win), cut_off(win)
        win.open_convert()
        until(app, lambda: win.build_page.detection is not None)
        win.build_page.want_zip.setChecked(True)
        win.build_page.start()
        until(app, lambda: bool(win.build_page.made))
        settle(app, 3)
        assert not cut_off(win), cut_off(win)
        for page_, job in ((win.verify_page, win.verify_page.job), (win.build_page, win.build_page.job)):
            job.state = dl.FAILED
            job.note = r"No space left: C:\Users\somebody\AppData\Local\Temp\folders\in\folders\in\folders\Downloads\rom.part"
            win.downloads.changed.emit(job)
            win.tabs.setCurrentWidget(page_)
            settle(app, 3)
            assert not cut_off(win), cut_off(win)
    finally:
        app.setStyleSheet(before)


def test_a_failed_build_can_be_started_again_and_isnt_remembered(page, monkeypatch, tmp_path):
    app, win, p = page
    disk = Disk(monkeypatch)
    disk.go.set()
    monkeypatch.setattr(disk, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    build = win.downloads.start(a_build(tmp_path))
    until(app, lambda: build.state == "failed")
    card = win.downloads_panel.cards[build]
    assert "disk full" in card.line.text() and card.resume_btn.text() == "Try again"
    assert not settings.get("downloads")  # only downloads come back after a restart
    monkeypatch.undo()


def test_never_quit_while_the_phone_is_written(page, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    app, win, p = page
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: said.append(a[2]))
    win.show()
    win.writing = True
    assert not win.close() and "being written" in said[0]
    win._set_busy(False)  # some other job's end
    assert not win.close()
    win.writing = False
    assert win.close()


# --- notifications ---------------------------------------------------------------------------------


def test_notifications_come_only_when_the_window_isnt_in_use(page, monkeypatch, tmp_path):
    from opx.gui import notify

    app, win, p = page
    shown = []

    class Tray(notify.QSystemTrayIcon):
        def showMessage(self, title, text, *_a):  # noqa: N802 (Qt)
            shown.append((title, text))

    monkeypatch.setattr(Tray, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(notify, "QSystemTrayIcon", Tray)
    from PySide6.QtCore import Qt

    active = [True]
    monkeypatch.setattr(notify.QApplication, "applicationState", staticmethod(
        lambda: Qt.ApplicationState.ApplicationActive if active[0] else Qt.ApplicationState.ApplicationInactive))
    Server(monkeypatch).go.set()
    p.download()
    until(app, lambda: win.downloads.items[-1].state == "done")
    assert not shown  # you're looking at it
    active[0] = False
    p._select("g2")
    p.download()
    until(app, lambda: bool(shown))
    assert shown == [("The ROM is downloaded", "CPH2653_17.0.0.102(EX01)")]
    win.notifier._clicked()
    assert not win.downloads_panel.isHidden() and not win.notifier.tray.isVisible()  # no icon stays behind
    win.notify_act.setChecked(False)
    assert settings.get("notify") is False and not win.notifier.tell("x")
    assert len(shown) == 1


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
