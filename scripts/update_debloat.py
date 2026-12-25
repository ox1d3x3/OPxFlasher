"""Bring the debloat lists up to date with OP Debloater's (github.com/ox1d3x3/op-debloat, GPL-3.0, same author).

    git clone --depth 1 https://github.com/ox1d3x3/op-debloat
    python scripts/update_debloat.py op-debloat

Copies the lists for ColorOS / OxygenOS and the protected apps into src/opx/debloat. china-apps.tsv is our own.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "src" / "opx" / "debloat"
FILES = ("catalog-cn.tsv", "catalog-glo.tsv", "protected.txt", "profiles.conf")


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not (Path(argv[0]) / "module.prop").is_file():
        print(__doc__)
        return 2
    src = Path(argv[0])
    version = re.search(r"^version=(\S+)", (src / "module.prop").read_text("utf-8"), re.M)[1]
    for name in FILES:
        text = (src / "data" / name).read_text("utf-8").replace("\r\n", "\n")
        (DEST / name).write_text(text, "utf-8", newline="\n")
    (DEST / "VERSION.txt").write_text(f"{version}\n", "utf-8", newline="\n")
    sys.path.insert(0, str(DEST.parent.parent))
    from opx import debloatlists as dl

    print(f"OP Debloater {version}: " + ", ".join(f"{rom} {len(dl.entries(rom))} apps" for rom in dl.ROMS)
          + f", {len(dl.protected())} protected. Now run the tests.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
