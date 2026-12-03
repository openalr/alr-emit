"""The shipped tree uses the word for a paid plan only in the one phrase ``KEPT`` names."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from checkout_support import (
    NO_CHECKOUT,
    assert_git_is_this_tree,
    has_git_at_or_above,
    needs_checkout,
)

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = ["alr_emit", "kit", "plugins", "fixtures", "README.md", "MANUAL.md"]
# one tracked file under each shipped root, so a listing that names nothing fails
KNOWN = {
    "alr_emit": "alr_emit/paths.py",
    "kit": "kit/TRY.md",
    "plugins": "plugins/claude-code/commands/alr-ctl.md",
    "fixtures": "fixtures/README.md",
    "README.md": "README.md",
    "MANUAL.md": "MANUAL.md",
}
# built from parts so this file never spells the word it looks for
WORD = re.compile(r"\b" + "se" + "ats?" + r"\b", re.IGNORECASE)
KEPT = "subscription " + "se" + "at"


def _git(*args: str, root: Path = ROOT) -> bytes:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=60,
                          stdin=subprocess.DEVNULL, check=True).stdout


def _tracked(root: Path = ROOT) -> list[str]:
    out = _git("ls-files", "-z", "--", *SHIPPED, root=root)
    return [p for p in out.decode().split("\0") if p]


def _assert_listing_is_this_tree(files: list[str], root: Path = ROOT) -> None:
    """The listing is this repo's own and names every shipped root, or the scan proves nothing."""
    assert_git_is_this_tree(root)
    assert files, "git lists no shipped file"
    assert set(KNOWN) == set(SHIPPED)
    for shipped, known in KNOWN.items():
        under = [f for f in files if f == shipped or f.startswith(shipped + "/")]
        assert under, f"nothing tracked under {shipped}"
        assert known in files, f"{known} is not in the listing"


def _scan(root: Path = ROOT) -> list[str]:
    files = _tracked(root)
    _assert_listing_is_this_tree(files, root)
    hits = []
    for rel in files:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if WORD.search(line) and not (rel in ("README.md", "MANUAL.md") and KEPT in line):
                hits.append(f"{rel}:{n}")
    return hits


@needs_checkout
def test_shipped_files_use_only_the_one_kept_phrase():
    assert _scan() == []


def test_the_kept_phrase_is_still_in_the_readme():
    assert KEPT in (ROOT / "MANUAL.md").read_text(encoding="utf-8")


def _export_into(dest: Path) -> None:
    import io
    import tarfile

    data = _git("archive", "HEAD")
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tf.extractall(dest)


@needs_checkout
def test_an_unpacked_export_skips_the_scan_visibly(tmp_path):
    import sys

    assert not has_git_at_or_above(tmp_path), "tmp_path sits inside a checkout; the skip cannot be shown"
    out = tmp_path / "export"
    out.mkdir()
    _export_into(out)
    r = subprocess.run([sys.executable, "-m", "pytest", "tests/test_shipped_vocabulary.py", "-rs", "-q",
                        "-p", "no:cacheprovider"], cwd=out, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SKIPPED" in r.stdout and NO_CHECKOUT in r.stdout, r.stdout
    assert "failed" not in r.stdout and "passed" in r.stdout  # the kept-phrase test still runs and passes


@needs_checkout
def test_a_listing_from_a_foreign_repo_fails(tmp_path):
    outer = tmp_path / "outer"
    inner = outer / "tree"
    inner.mkdir(parents=True)
    _export_into(inner)
    (outer / "other.txt").write_text("x\n")
    for cmd in (["init", "-q"], ["add", "."],
                ["-c", "user.name=t", "-c", "user.email=nobody", "commit", "-q", "-m", "x"]):
        _git(*cmd, root=outer)
    # inner is an unpacked tree sitting inside somebody else's repo: git answers, but not for this tree
    with pytest.raises(AssertionError, match="not this tree"):
        _assert_listing_is_this_tree(_tracked(inner), inner)


@needs_checkout
def test_an_empty_listing_fails():
    with pytest.raises(AssertionError, match="no shipped file"):
        _assert_listing_is_this_tree([])


@needs_checkout
def test_a_listing_missing_a_shipped_root_or_a_known_file_fails():
    files = _tracked()
    no_root = [f for f in files if not f.startswith("kit/")]
    with pytest.raises(AssertionError, match="nothing tracked under kit"):
        _assert_listing_is_this_tree(no_root)
    no_known = [f for f in files if f != KNOWN["alr_emit"]]
    with pytest.raises(AssertionError, match="is not in the listing"):
        _assert_listing_is_this_tree(no_known)


# The spec repository's own tools are not part of this tree, and their public path is
# not fixed: a shipped text that named one would point at nothing.
SPEC_TOOL = "tools/" + "totals.py"


def test_no_shipped_text_points_at_a_spec_tool_this_tree_lacks():
    assert not (ROOT / SPEC_TOOL).exists()
    texts = [ROOT / "README.md", ROOT / "MANUAL.md", *sorted((ROOT / "alr_emit").rglob("*.py")),
             *sorted((ROOT / "alr_emit").rglob("*.md"))]
    hits = [f"{p.relative_to(ROOT)}:{n}" for p in texts
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if SPEC_TOOL in line]
    assert hits == []
