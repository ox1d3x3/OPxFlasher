"""Windows keeps a file another program has open: wait and try again, don't stop a download or a flash."""

import os
import threading
import time

import pytest

from opx import safefile


@pytest.fixture
def held(monkeypatch):
    """The first `n` replacements are refused, as Windows does while a scanner reads the file."""
    monkeypatch.setattr(safefile, "WAIT", 5.0)
    real, left = os.replace, [0]

    def replace(src, dst):
        if left[0] > 0:
            left[0] -= 1
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(safefile.os, "replace", replace)
    return left


def test_a_file_held_for_a_moment(tmp_path, held):
    f = tmp_path / "x.json"
    f.write_text("old")
    held[0] = 4
    safefile.write_text(f, "new")
    assert f.read_text() == "new" and os.listdir(tmp_path) == ["x.json"]


def test_a_file_held_for_good(tmp_path, held):
    f = tmp_path / "x.json"
    f.write_text("old")
    held[0] = 10**6
    with pytest.raises(PermissionError):
        safefile.write_text(f, "new", wait=0.2)
    assert f.read_text() == "old" and os.listdir(tmp_path) == ["x.json"]


def test_a_download_goes_on_when_its_progress_cant_be_saved(tmp_path, monkeypatch):
    from opx import otadl

    def locked(*_a, **_k):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(otadl.safefile, "write_text", locked)
    job = otadl._Job.__new__(otadl._Job)
    job.target = type("T", (), {"ranges": True, "size": 10})()
    job.lock, job.segments, job.state_file = threading.Lock(), [[0, 10, 4]], tmp_path / "x"
    job._key = lambda: "k"
    job.save()  # no error: it's saved again in a moment


@pytest.mark.skipif(os.name != "nt", reason="Windows")
def test_windows_really_holds_it(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("old")
    fh = open(f)  # noqa: SIM115
    with pytest.raises(PermissionError):
        safefile.write_text(f, "no", wait=0.1)
    threading.Thread(target=lambda: (time.sleep(0.5), fh.close())).start()
    safefile.write_text(f, "new")
    assert f.read_text() == "new"
