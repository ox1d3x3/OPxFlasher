import json
import os
import shlex
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from opx.tools import Tool  # noqa: E402


def pytest_collection_modifyitems(config, items):
    """OPX_TEST_PART=2/3 runs every third test from the second on: the parts together are all of them."""
    part = os.environ.get("OPX_TEST_PART")
    if part:
        n, of = map(int, part.split("/"))
        assert 1 <= n <= of, part
        mine = set(sorted(t.nodeid for t in items)[n - 1::of])  # by name: the same split on every machine
        config.hook.pytest_deselected(items=[t for t in items if t.nodeid not in mine])
        items[:] = [t for t in items if t.nodeid in mine]


@pytest.fixture(autouse=True)
def _own_settings(tmp_path_factory, monkeypatch):
    """Every test gets its own settings.json (per-phone hardware, saved validations ...), never the real one."""
    from opx import settings

    f = tmp_path_factory.mktemp("settings") / "settings.json"
    monkeypatch.setattr(settings, "path", lambda: f)
    from opx import fixboot

    saves = tmp_path_factory.mktemp("fixboot-saves")
    monkeypatch.setattr(fixboot, "default_save_dir", lambda: saves)
    # nor the adb / fastboot a real OPxFlasher installed on this PC
    from opx import tools

    monkeypatch.setattr(tools, "tested_fastboot_dir", lambda: tools.user_tools_dir().parent / "none-in-tests")

FAKE = Path(__file__).with_name("fake_adb.py")
FAKE_FASTBOOT = Path(__file__).with_name("fake_fastboot.py")


def tool_cmd(*parts) -> str:
    """An OPX_ADB / OPX_FASTBOOT value that survives spaces in paths on both OSes."""
    parts = [str(p) for p in parts]
    if parts[1:2] and parts[1] in (str(FAKE), str(FAKE_FASTBOOT)):
        parts.insert(1, "-S")  # they need nothing that's installed: a third faster to start
    if os.name == "nt":
        return " ".join(f'"{p}"' for p in parts)
    return shlex.join(parts)

PROPS = {
    "ro.product.model": "PJZ110",
    "ro.product.device": "testdevice",
    "ro.product.name": "PJZ110",
    "ro.build.display.id": "PJZ110_16.0.3.501(CN01)",
    "ro.build.date.utc": "1780000000",
    "ro.build.fingerprint": "OnePlus/PJZ110/testdevice:16/test:user/release-keys",
    "ro.build.version.security_patch": "2026-09-01",
    "ro.build.version.release": "16",
    "ro.boot.slot_suffix": "_a",
    "ro.boot.verifiedbootstate": "orange",
    "ro.serialno": "FAKE0001",
}

PHYSICAL = {
    "oplusstanvbk_a": 4096 * 3,
    "oplusstanvbk_b": 4096 * 3,
    "persist": 8192,
    "modemst1": 4096,
    "modemst2": 4096,
    "fsg": 4096,
    "fsc": 512,
    "ocdt": 1024,
    "devinfo": 512,
    "oplusreserve1": 2048,
    "oplusreserve2": 2048,
    "boot_a": 65536,
    "boot_b": 65536,
    "super": 131072,
    "userdata": 262144,
    "metadata": 4096,
    "frp": 512,
}

LOGICAL = {"my_region_a": 16384, "system_a": 32768}


@pytest.fixture
def fake_device(tmp_path, monkeypatch):
    root = tmp_path / "phone"
    (root / "by-name").mkdir(parents=True)
    (root / "mapper").mkdir()
    for folder, table in (("by-name", PHYSICAL), ("mapper", LOGICAL)):
        for name, size in table.items():
            # distinct, deterministic content per partition
            seed = name.encode()
            data = (seed * (size // len(seed) + 1))[:size]
            (root / folder / name).write_bytes(data)
    (root / "mapper" / "control").write_bytes(b"")
    (root / "props.json").write_text(json.dumps(PROPS))
    monkeypatch.setenv("FAKE_DEVICE_DIR", str(root))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "commands.log"))
    monkeypatch.setenv("FAKE_ACCESS", "su")
    return root


@pytest.fixture
def adb(fake_device):
    return Tool("adb", prefix=[sys.executable, "-S", str(FAKE)])


@pytest.fixture
def adb_env(fake_device, monkeypatch):
    """Point opx.tools.find_tool at the fake adb via the environment."""
    monkeypatch.setenv("OPX_ADB", tool_cmd(sys.executable, FAKE))
    monkeypatch.setenv("OPX_FASTBOOT", tool_cmd(sys.executable, "-c", "pass"))
    return fake_device




@pytest.fixture
def fb_state(fake_device, monkeypatch):
    """Shared bootloader state for fake_adb / fake_fastboot (phone starts in Android)."""
    monkeypatch.setenv("OPX_POLL_SECONDS", "0.01")
    path = fake_device / "fastboot.json"

    def update(**changes):
        state = json.loads(path.read_text())
        state.update(changes)
        path.write_text(json.dumps(state))
        return state

    path.write_text(json.dumps({
        "mode": "android", "serial": "FAKE0001", "slot": "a", "unlocked": True,
        "super_size": 1 << 20, "fastbootd_broken": False, "fail_flash": None, "log": [],
    }))
    update.path = path
    update.read = lambda: json.loads(path.read_text())
    return update


@pytest.fixture
def fastboot(fb_state):
    return Tool("fastboot", prefix=[sys.executable, "-S", str(FAKE_FASTBOOT)])
