import os
import sys

import pytest

from opx import tools

EXE = tools._EXE


def release(folder, version, names=("adb", "fastboot")):
    folder.mkdir(parents=True)
    for n in names:
        (folder / f"{n}{EXE}").write_text(version)
    (folder / "source.properties").write_text(f"Pkg.UserSrc=false\nPkg.Revision={version}\n")
    return folder


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "user_tools_dir", lambda: tmp_path / "home" / "platform-tools")
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: None)  # adb kill-server
    return tmp_path / "home" / "platform-tools"


@pytest.fixture
def built_in(tmp_path):
    src = release(tmp_path / "app" / "platform-tools", "37.0.3")
    release(src / "tested", "35.0.2", ("fastboot",))
    return src


def test_built_in_tools_are_installed_and_kept_current(home, built_in):
    assert tools.install_bundled_tools(built_in) == "37.0.3"
    assert (home / f"adb{EXE}").read_text() == "37.0.3" and not (home / "tested").exists()
    assert (tools.tested_fastboot_dir() / f"fastboot{EXE}").read_text() == "35.0.2"
    if os.name != "nt":
        assert os.access(home / "adb", os.X_OK)
    assert tools.install_bundled_tools(built_in) == ""  # nothing to do the second time

    (home / "source.properties").write_text("Pkg.Revision=36.0.0\n")
    assert tools.install_bundled_tools(built_in) == "37.0.3"  # older: replaced
    (home / "source.properties").write_text("Pkg.Revision=38.0.0\n")
    assert tools.install_bundled_tools(built_in) == ""  # newer: left alone
    (home / f"adb{EXE}").unlink()
    assert tools.install_bundled_tools(built_in) == "37.0.3"  # incomplete: repaired


def test_a_release_the_owner_picked_stays(home, built_in):
    release(home, "35.0.2")
    (home / tools.CHOSEN).write_text("35.0.2\n")
    assert tools.install_bundled_tools(built_in) == ""
    assert (home / f"fastboot{EXE}").read_text() == "35.0.2"


def test_nothing_built_in(home, tmp_path):
    assert tools.install_bundled_tools(tmp_path / "none") == "" and not home.exists()


def test_tested_fastboot_is_offered_once(home, built_in):
    current = tools.Tool("fastboot", "SER", [sys.executable])
    assert tools.tested_fastboot(current) is None
    tools.install_bundled_tools(built_in)
    other = tools.tested_fastboot(current)
    assert other.serial == "SER" and other.prefix == [str(tools.tested_fastboot_dir() / f"fastboot{EXE}")]
    assert tools.tested_fastboot(other) is None
