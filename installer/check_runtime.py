"""Check a private Velvi environment before reusing it, without importing the app."""

import csv
from importlib import metadata
from io import StringIO
import json
from pathlib import Path
import re
import sys


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirements(lock):
    pins = {}
    for line in lock.splitlines():
        if not line.strip() or line.startswith((" ", "#")):
            continue
        match = re.fullmatch(r"([\w.-]+)(==| @ )(\S+)", line.rstrip(" \\"))
        if not match or canonical(match[1]) in pins:
            raise ValueError(f"Unexpected lock entry {line}")
        pins[canonical(match[1])] = (match[2], match[3])
    if not pins:
        raise ValueError("Empty Windows lock")
    return pins


def check_packages(lock, installed):
    pins = requirements(lock)
    total = len(pins)
    for number, dist in enumerate(installed, 1):
        name = canonical(dist.name)
        if name not in pins:
            raise ValueError(f"Unexpected or duplicate package {name}")
        kind, expected = pins.pop(name)
        actual = dist.version if kind == "==" else json.loads(dist.read_text("direct_url.json") or "{}").get("url")
        if actual != expected:
            raise ValueError(f"Different package {name}")
        print("COUNT", number, total, name, flush=True)
        # metadata.files() can silently omit missing paths on recent Python.
        record = dist.read_text("RECORD")
        if not record:
            raise ValueError(f"Missing file list for {name}")
        for entry, _, expected_size in csv.reader(StringIO(record)):
            if entry.endswith(".pyc"):
                continue
            size = dist.locate_file(entry).stat().st_size
            if expected_size and int(expected_size) != size:
                raise ValueError(f"Damaged package file {entry}")
    if pins:
        raise ValueError(f"Missing package {next(iter(pins))}")
    print(f"Verified {total} installed packages.")


def main():
    runtime = Path(sys.argv[1]).resolve()
    if (sys.version_info[:3] != (3, 12, 13) or sys.maxsize <= 2**32
            or Path(sys.prefix).resolve() != runtime / "env"
            or Path(sys.base_prefix).resolve().parent != runtime / "python"
            or not (runtime / "env/Scripts/pythonw.exe").is_file()):
        raise ValueError("Incompatible private Python environment")
    lock = Path(__file__).with_name("windows.lock").read_text(encoding="utf-8")
    check_packages(lock, metadata.distributions(path=[str(runtime / "env/Lib/site-packages")]))


if __name__ == "__main__":
    main()
