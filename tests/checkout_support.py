"""Tests that read this repo's git listing: skip visibly outside a checkout, fail in a foreign one."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def has_git_at_or_above(root: Path) -> bool:
    """True when `root` or a parent holds a .git (a checkout); false for an unpacked archive or sdist."""
    return any((d / ".git").exists() for d in (root, *root.parents))


NO_CHECKOUT = "no .git at or above the repo root: an unpacked archive or sdist has no file listing to scan"
needs_checkout = pytest.mark.skipif(not has_git_at_or_above(ROOT), reason=NO_CHECKOUT)


def assert_git_is_this_tree(root: Path = ROOT) -> None:
    """git answers for `root` itself, not for a repo it happens to sit inside; a git error fails too."""
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True, timeout=60,
                         stdin=subprocess.DEVNULL, check=True).stdout.decode().strip()
    top_path = Path(top).resolve()
    assert top_path == root.resolve(), f"git lists {top_path}, not this tree {root}"
