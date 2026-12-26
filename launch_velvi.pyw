"""Silent launcher for Velvi (used by pythonw.exe and Windows startup)."""

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from velvi.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
