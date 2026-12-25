"""The pretend adb the tests start: what it does is in phone_adb.py. Python keeps a compiled copy of a module but not of
the script it's started with, and the tests start this thousands of times."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from phone_adb import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
