"""The real captures: kept in the repository and read by its tests, left out of the export.

Every fixture that ``fixtures/README.md`` marks REAL records a real session or a real
result of one. Whether they ship publicly is not decided, so until it is they fail closed:
``.gitattributes`` (export-ignore) and the sdist excludes in ``pyproject.toml`` leave each
path below out of the exported tree (``tests/test_export_definition.py`` pins all three
lists together), and every test that reads one skips, with ``NO_REAL_CAPTURES`` as its
reason, when they are absent.

A path ending in ``/`` is a directory, everything under it included.

The release notes (``RELEASE-rc-*.md``) are left out the same way, and are read through
``release_notes()`` below: it skips, naming the file, only in a tree with no release notes at
all (an export); in a tree that holds other notes but not the named one it fails, naming it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

REAL_CAPTURES = (
    "fixtures/claude-code/real-2.1.296/",
    "fixtures/claude-code/real-tui-2.1.296/",
    "fixtures/claude-p/result-2.1.296.json",
    "fixtures/claude-p/result-2.1.296-subagent.json",
    "fixtures/grok/result-cost-reported.json",
    "fixtures/grok/result-cost-reported-grok-4.6.json",
    "fixtures/grok/result-spawn-denied.json",
    "fixtures/grok-tui/real-1.0.50/",
    "fixtures/hermes/real-0.21.6/",
    "fixtures/sdk/real-1.13.0/",
)

NO_REAL_CAPTURES = ("the real captures are not in this tree (" + ", ".join(REAL_CAPTURES)
                    + "): the export leaves them out (.gitattributes export-ignore, the sdist excludes)")


def is_real_capture(rel: str) -> bool:
    """``rel`` (a path relative to the repository root, with ``/``) is a real capture."""
    return any(rel.startswith(p) if p.endswith("/") else rel == p for p in REAL_CAPTURES)


def real_captures_present(root: Path = ROOT) -> bool:
    """Every real capture is in this tree (a checkout); none is (an exported tree).

    A tree holding only some of them is neither, and fails loudly rather than letting the
    tests that read them half-skip."""
    present = [(root / p.rstrip("/")).exists() for p in REAL_CAPTURES]
    if all(present):
        return True
    if not any(present):
        return False
    missing = [p for p, here in zip(REAL_CAPTURES, present) if not here]
    raise AssertionError(f"only some real captures are in this tree; missing: {missing}")


needs_real_captures = pytest.mark.skipif(not real_captures_present(), reason=NO_REAL_CAPTURES)


# The release notes: export-ignored (``RELEASE-rc-*.md`` in .gitattributes and the sdist
# excludes). A test reads them only through ``release_notes``; a tree with no notes at all skips, a missing one among others fails.
CURRENT_NOTES = "RELEASE-rc-0.1i.md"
PREVIOUS_NOTES = "RELEASE-rc-0.1h.md"

def has_release_notes(root: Path = ROOT) -> bool:
    """Some release notes (``RELEASE-rc-*.md``) are in the tree: a checkout, not an export."""
    return any(root.glob("RELEASE-rc-*.md"))


needs_release_notes = pytest.mark.skipif(
    not has_release_notes(),
    reason="no RELEASE-rc-*.md is in this tree: the published source leaves the release notes out")


def release_notes(name: str = CURRENT_NOTES, root: Path = ROOT) -> Path:
    """The path of the release notes ``name``.

    The export leaves out every RELEASE-rc-*.md, so a tree with none of them skips the
    test. A tree with some but not ``name`` is a checkout missing a file it should hold:
    the test fails, naming it."""
    path = root / name
    if path.is_file():
        return path
    if has_release_notes(root):
        pytest.fail(f"{name} is missing from this tree, which holds other RELEASE-rc-*.md notes")
    pytest.skip(f"{name} is not in this tree: the export leaves it out "
                "(.gitattributes export-ignore, the sdist excludes)")


def doc_path(name: str, root: Path = ROOT) -> Path:
    """A top-level document of the tree: the release notes through ``release_notes``, any
    other document as it is."""
    return release_notes(name, root) if name.startswith("RELEASE-rc-") else root / name
