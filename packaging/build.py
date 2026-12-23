"""Build the portable, one-file OPxFlasher apps.

    python packaging/build.py            # on Windows -> dist/OPxFlasher-<ver>-windows-x64.exe
                                         #               + dist/OPxFlasher-<ver>-windows-x64.zip (portable folder)
                                         # on Linux   -> dist/OPxFlasher-<ver>-linux-x86_64.AppImage
    python packaging/build.py --smoke    # also start the built app once with --smoke-test

Needs: pip install ".[gui,zstd]" pyinstaller. The Linux build also downloads
appimagetool from github.com/AppImage/appimagetool unless APPIMAGETOOL points
to one.

adb and fastboot are built in: Google's current release, plus the fastboot of an
older one that's known to flash the OnePlus 13 (see tools.tested_fastboot). Both
come straight from dl.google.com and must match the SHA-256 below. Only these
programs, the two USB libraries they need on Windows and Google's NOTICE.txt are
taken: they're open source (Apache 2.0), which is what allows passing them on
(Android SDK terms, 3.5).

Windows antivirus false positives: one-file PyInstaller apps are often flagged
by machine-learning detection because the stock launcher ("bootloader") is
shared with malware. The release build therefore compiles PyInstaller's
bootloader from source (PYINSTALLER_COMPILE_BOOTLOADER=1, see build.yml), never
packs with UPX, and embeds full Windows version information. The zip (a
normal folder, nothing unpacked at start) is offered as a fallback.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
WORK = ROOT / "build" / "pyinstaller"
APPIMAGETOOL_URL = (
    "https://github.com/AppImage/appimagetool/releases/download/continuous/"
    "appimagetool-x86_64.AppImage"
)

PLATFORM_TOOLS = "37.0.3"
TESTED_FASTBOOT = "35.0.2"  # tools.KNOWN_GOOD_PLATFORM_TOOLS
# (release, system) -> SHA-256 of Google's zip
TOOLS_SHA256 = {
    (PLATFORM_TOOLS, "windows"): "89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d",
    (PLATFORM_TOOLS, "linux"): "214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1",
    (TESTED_FASTBOOT, "windows"): "2975a3eac0b19182748d64195375ad056986561d994fffbdc64332a516300bb9",
    (TESTED_FASTBOOT, "linux"): "acfdcccb123a8718c46c46c059b2f621140194e5ec1ac9d81715be3d6ab6cd0a",
}

# Qt pieces the app doesn't use; leaving them out keeps the download smaller.
EXCLUDES = [
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf",
    "PySide6.QtOpenGL", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtDBus",
    "PySide6.QtConcurrent", "PySide6.QtXml", "PySide6.QtHelp",
    "tkinter", "unittest", "pydoc",
]


BUILD_INFO = ROOT / "src" / "opx" / "_build.py"


def version() -> str:
    """OPX_VERSION_LABEL (set by the release workflow, e.g. 0.7.0-rc.3) or the package version.
    The label is written into the app so its title shows the exact build."""
    label = os.environ.get("OPX_VERSION_LABEL", "").strip()
    if label:
        BUILD_INFO.write_text(f'VERSION = "{label}"\n', encoding="utf-8")
        return label
    BUILD_INFO.unlink(missing_ok=True)
    sys.path.insert(0, str(ROOT / "src"))
    from opx import __version__

    return __version__


def run(cmd: list[str], **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def version_numbers(ver: str) -> tuple[int, int, int, int]:
    """'0.7.0-rc.14' -> (0, 7, 0, 14); a final '0.7.0' -> (0, 7, 0, 0)."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?", ver)
    if not m:
        return (0, 0, 0, 0)
    return tuple(int(x or 0) for x in m.groups())  # type: ignore[return-value]


def version_info(ver: str) -> str:
    """PyInstaller --version-file contents: the details Windows shows under Properties > Details."""
    nums = version_numbers(ver)
    strings = {
        "CompanyName": "Mahabub Subhany (Ox1d3x3)",
        "FileDescription": "OPxFlasher - AIO tool for OnePlus / OPPO devices",
        "FileVersion": ver,
        "InternalName": "OPxFlasher",
        "LegalCopyright": "Copyright (C) 2026 Mahabub Subhany. Free software, GPL-3.0-or-later.",
        "OriginalFilename": "OPxFlasher.exe",
        "ProductName": "OPxFlasher",
        "ProductVersion": ver,
        "Comments": "https://github.com/ox1d3x3/OPxFlasher",
    }
    table = ",\n        ".join(f"StringStruct({k!r}, {v!r})" for k, v in strings.items())
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
        {table}])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def google_tools(release: str, system: str) -> Path:
    """Google's platform-tools of one release, checked and unpacked."""
    folder = WORK / f"platform-tools-{release}-{system}"
    if (folder / "platform-tools").is_dir():
        return folder / "platform-tools"
    data, tried = b"", []
    for name in (system, "win" if system == "windows" else system):  # Google has used both names
        url = f"https://dl.google.com/android/repository/platform-tools_r{release}-{name}.zip"
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                data = resp.read()
            break
        except urllib.error.HTTPError as e:
            tried.append(f"{url}: {e}")
    if not data:
        sys.exit("platform-tools not found: " + "; ".join(tried))
    found = hashlib.sha256(data).hexdigest()
    print(f"platform-tools {release} {system}: sha256 {found}", flush=True)
    if found != TOOLS_SHA256[release, system]:
        sys.exit(f"platform-tools {release} for {system} isn't the file it should be (sha256 {found})")
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        zf.extractall(folder)
    return folder / "platform-tools"


def bundled_tools() -> Path:
    """The folder that goes into the app: adb, fastboot, and tested/fastboot."""
    system = "windows" if sys.platform.startswith("win") else "linux"
    exe = ".exe" if system == "windows" else ""
    libs = ("AdbWinApi.dll", "AdbWinUsbApi.dll") if system == "windows" else ()
    out = WORK / "bundled-tools"
    shutil.rmtree(out, ignore_errors=True)
    for release, dest, programs in ((PLATFORM_TOOLS, out, ("adb", "fastboot")),
                                    (TESTED_FASTBOOT, out / "tested", ("fastboot",))):
        src = google_tools(release, system)
        dest.mkdir(parents=True)
        for name in (*(p + exe for p in programs), *libs, "NOTICE.txt", "source.properties"):
            shutil.copy2(src / name, dest / name)
            if name in programs:
                (dest / name).chmod(0o755)
    return out


def pyinstaller(onefile: bool, icon: Path, ver: str = "") -> Path:
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--name", "OPxFlasher", "--windowed", "--noupx",
        "--onefile" if onefile else "--onedir",
        "--icon", icon,
        "--paths", ROOT / "src",
        "--collect-data", "opx",
        "--add-data", f"{bundled_tools()}{os.pathsep}opx/platform-tools",
        "--hidden-import", "serial.tools.list_ports",
        "--distpath", WORK / "dist", "--workpath", WORK / "work", "--specpath", WORK,
    ]
    for mod in EXCLUDES:
        cmd += ["--exclude-module", mod]
    if sys.platform.startswith("win"):
        vfile = WORK / "version_info.txt"
        vfile.parent.mkdir(parents=True, exist_ok=True)
        vfile.write_text(version_info(ver or version()), encoding="utf-8")
        cmd += ["--version-file", vfile]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")])))
    run(cmd + [ROOT / "packaging" / "launcher.py"], env=env)
    return WORK / "dist" / ("OPxFlasher.exe" if onefile else "OPxFlasher")


def build_windows(ver: str) -> list[Path]:
    icon = ROOT / "assets" / "brand" / "opxflasher.ico"
    DIST.mkdir(exist_ok=True)
    out = DIST / f"OPxFlasher-{ver}-windows-x64.exe"
    shutil.copy2(pyinstaller(True, icon, ver), out)
    # fallback: the same app as a normal folder, zipped (nothing is unpacked at start)
    folder = pyinstaller(False, icon, ver)
    archive = DIST / f"OPxFlasher-{ver}-windows-x64"
    zipped = Path(shutil.make_archive(str(archive), "zip", root_dir=folder.parent, base_dir=folder.name))
    return [out, zipped]


def appimagetool() -> Path:
    if os.environ.get("APPIMAGETOOL"):
        return Path(os.environ["APPIMAGETOOL"])
    tool = WORK / "appimagetool-x86_64.AppImage"
    if not tool.exists():
        tool.parent.mkdir(parents=True, exist_ok=True)
        print("downloading appimagetool", flush=True)
        urllib.request.urlretrieve(APPIMAGETOOL_URL, tool)
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    return tool


def build_linux(ver: str) -> Path:
    bundle = pyinstaller(False, ROOT / "assets" / "brand" / "opxflasher-512.png")
    appdir = WORK / "OPxFlasher.AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(bundle, appdir / "usr" / "lib" / "opxflasher")
    shutil.copy2(ROOT / "assets" / "brand" / "opxflasher-512.png", appdir / "opxflasher.png")
    icons = appdir / "usr" / "share" / "icons" / "hicolor" / "512x512" / "apps"
    icons.mkdir(parents=True)
    shutil.copy2(ROOT / "assets" / "brand" / "opxflasher-512.png", icons / "opxflasher.png")
    shutil.copy2(ROOT / "packaging" / "linux" / "opxflasher.desktop", appdir / "opxflasher.desktop")
    apprun = appdir / "AppRun"
    apprun.write_text(
        '#!/bin/sh\nHERE="$(dirname "$(readlink -f "$0")")"\n'
        'exec "$HERE/usr/lib/opxflasher/OPxFlasher" "$@"\n',
        encoding="utf-8",
    )
    apprun.chmod(0o755)

    DIST.mkdir(exist_ok=True)
    out = DIST / f"OPxFlasher-{ver}-linux-x86_64.AppImage"
    env = dict(os.environ, ARCH="x86_64", APPIMAGE_EXTRACT_AND_RUN="1")
    run([appimagetool(), "--no-appstream", appdir, out], env=env)
    return out


def smoke(app: Path) -> None:
    home = tempfile.mkdtemp(prefix="opx-smoke-")  # a new user: the built-in adb / fastboot get installed there
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", APPIMAGE_EXTRACT_AND_RUN="1", LOCALAPPDATA=home,
               XDG_DATA_HOME=home)
    proc = subprocess.run([str(app), "--smoke-test"], env=env, capture_output=True,
                          text=True, timeout=300)
    print(proc.stdout, proc.stderr, sep="\n")
    if proc.returncode != 0:
        sys.exit(f"smoke test failed with exit code {proc.returncode}")
    fresh = tempfile.mkdtemp(prefix="opx-smoke-ai-")  # a PC where only the AI program has started OPxFlasher
    smoke_mcp(app, dict(env, LOCALAPPDATA=fresh, XDG_DATA_HOME=fresh))
    print("smoke test passed", flush=True)


def smoke_mcp(app: Path, env: dict) -> None:
    """Talk to the built app the way an AI program does. The Windows build is a windowed program, so its stdin and
    stdout are the part that can break without anyone noticing."""
    ask = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "1"}}},
           {"jsonrpc": "2.0", "method": "notifications/initialized"},
           {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
           {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_phones", "arguments": {}}}]
    lines = "".join(json.dumps(m) + "\n" for m in ask).encode()
    proc = subprocess.run([str(app), "mcp"], env=env, input=lines, capture_output=True, timeout=300)
    print(proc.stdout.decode("utf-8", "replace")[:300], proc.stderr.decode("utf-8", "replace")[-2000:], flush=True)
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    tools = [t["name"] for t in replies[1]["result"]["tools"]]
    if [r["id"] for r in replies] != [1, 2, 3] or "debloat_start" not in tools:
        sys.exit("the built app doesn't answer as an MCP server")
    if replies[2]["result"]["isError"]:  # the built-in adb has to be found without the window ever having been open
        sys.exit("the MCP server can't run adb: " + replies[2]["result"]["content"][0]["text"])
    # the question window starts too (without apps to ask about it ends at once, with 2)
    if subprocess.run([str(app), "mcp-ask"], env=env, input=b"{}", capture_output=True, timeout=300).returncode != 2:
        sys.exit("the question window doesn't start")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the portable OPxFlasher app")
    ap.add_argument("--smoke", action="store_true", help="run the built app once with --smoke-test")
    args = ap.parse_args()
    ver = version()
    if sys.platform.startswith("win"):
        outputs = build_windows(ver)
        to_smoke = [outputs[0], WORK / "dist" / "OPxFlasher" / "OPxFlasher.exe"]  # one file + the zipped folder
    elif sys.platform.startswith("linux"):
        outputs = [build_linux(ver)]
        to_smoke = outputs
    else:
        sys.exit("Portable builds are made on Windows (.exe) and Linux (.AppImage). "
                 "On macOS, install with pipx; see the README.")
    for out in outputs:
        print(f"built {out} ({out.stat().st_size / 1e6:.1f} MB)", flush=True)
    if args.smoke:
        for app in to_smoke:
            smoke(app)
    return 0


if __name__ == "__main__":
    sys.exit(main())
