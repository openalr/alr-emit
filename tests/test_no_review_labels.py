"""The shipped tree names behaviour, never a work-tracking id in text or a test file name."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("alr_emit", "tests", "kit", "plugins", "fixtures", "tools", "README.md", "MANUAL.md")

# A work-tracking id ("F-R" + two digits + "-" + a number) and a work label in a test
# file name ("_s" + digits + a letter, then "_", "." or the end). Built in pieces so this file
# does not match itself.
FINDING_ID = re.compile("F" + r"-R\d{2}-\d+")
SLICE_NAME = re.compile(r"_s\d+[a-z]" + r"(?:[_.]|$)")


def _shipped_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "--", *SHIPPED], cwd=ROOT, check=True,
                             capture_output=True, text=True, encoding="utf-8").stdout.split("\n")
        files = [ROOT / name for name in out if name]
    except (OSError, subprocess.CalledProcessError):  # not a git checkout: walk the tree
        files = [p for top in SHIPPED for p in ([ROOT / top] if (ROOT / top).is_file()
                                                else (ROOT / top).rglob("*")) if p.is_file()]
    return [p for p in files if p.is_file() and "__pycache__" not in p.parts]


def test_no_work_tracking_ids_in_shipped_files():
    hits = []
    for path in _shipped_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if FINDING_ID.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{number}")
    assert hits == []


def test_no_work_labels_in_test_file_names():
    names = [p.name for p in (ROOT / "tests").glob("test_*.py") if SLICE_NAME.search(p.stem + ".")]
    assert names == []
