"""No test reads a file the export leaves out except through the helpers that skip.

In this repository every export-ignored file is present, so a test that opens one directly
passes here and fails in the exported tree (the public CI). This static check closes that:

* the release notes (``RELEASE-rc-*.md``) are named only in ``tests/capture_support.py``
  (``release_notes``, ``doc_path``); a test takes them from there;
* the private lock (``uv.lock``) is named by no test;
* the internal hygiene tooling and ``docs/qa/`` are named by no test that is itself exported;
* every test function that names a real capture carries the ``needs_real_captures`` mark
  (or its class or module does), or skips in its body on ``real_captures_present()``.

The two files that pin the export definition itself name the patterns without reading the
files, and are the only exceptions.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from capture_support import REAL_CAPTURES, release_notes

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

# They name the export patterns to pin them; neither reads an ignored file's content.
NAMES_PATTERNS_ONLY = frozenset({"test_export_definition.py", "test_no_internal_labels.py"})
HELPER = "capture_support.py"
INTERNAL_PATHS = ("docs/qa", "hygiene_scan", "hygiene_allowlist")


def _test_files() -> list[Path]:
    skip = NAMES_PATTERNS_ONLY | {HELPER, Path(__file__).name, "test_hygiene.py"}
    return sorted(p for p in TESTS.glob("*.py") if p.name not in skip)


def _code(path: Path) -> str:
    """The file without its comment-only lines."""
    return "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("#"))


def _capture_names() -> list[str]:
    """The tail of each real-capture path: the name a test spells to reach it."""
    return [p.rstrip("/").rsplit("/", 1)[-1] for p in REAL_CAPTURES]


def test_the_release_notes_are_named_only_in_the_helper():
    bad = [p.name for p in _test_files() if re.search(r"RELEASE-rc-", _code(p))]
    assert bad == [], f"read the release notes through capture_support.release_notes: {bad}"


def test_no_exported_test_names_the_internal_tooling_or_docs_qa():
    bad = [(p.name, w) for p in _test_files() for w in INTERNAL_PATHS if w in _code(p)]
    assert bad == [], f"an exported test names an export-ignored path: {bad}"


GUARD_NAMES = ("needs_real_captures", "real_captures_present", "NO_REAL_CAPTURES")


def _mentions(node: ast.AST, words: tuple[str, ...]) -> bool:
    text = ast.unparse(node)
    return any(w in text for w in words)


def _names_a_capture(node: ast.AST, tails: list[str], aliases: set[str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and any(t in sub.value for t in tails):
            return True
        if isinstance(sub, ast.Name) and sub.id in aliases:
            return True
    return False


def unguarded_capture_tests(source: str, tails: list[str]) -> list[str]:
    """The test functions of ``source`` that name a real capture (by a string, or through a
    module constant or a module-level helper function that does) with no guard: the ``needs_real_captures`` mark on the test,
    its class or the module (``pytestmark``), or a ``real_captures_present()`` /
    ``NO_REAL_CAPTURES`` skip in its body."""
    tree = ast.parse(source)
    aliases = {t.id for n in tree.body if isinstance(n, ast.Assign)
               and _names_a_capture(n.value, tails, set())
               for t in n.targets if isinstance(t, ast.Name)}
    # one level of helper: a module-level function (not a test) that names a capture, with no guard of
    # its own, makes each test that calls it need the guard
    helpers = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and not n.name.startswith("test") and _names_a_capture(n, tails, aliases)
               and not _mentions(n, GUARD_NAMES)}
    aliases |= helpers
    # a module constant built with the mark (``pytest.param(..., marks=needs_real_captures)``)
    # guards the tests that take it in a decorator
    guards = GUARD_NAMES + tuple(t.id for n in tree.body if isinstance(n, ast.Assign)
                                 and _mentions(n.value, GUARD_NAMES)
                                 for t in n.targets if isinstance(t, ast.Name) and t.id != "pytestmark")
    module_marked = any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark"
                                                           for t in n.targets) and _mentions(n.value, GUARD_NAMES)
                        for n in tree.body)
    bad: list[str] = []

    def visit(body: list[ast.stmt], class_marked: bool, prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                marked = class_marked or any(_mentions(d, guards) for d in node.decorator_list)
                visit(node.body, marked, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                everything = ast.Module(body=[node], type_ignores=[])
                if not _names_a_capture(everything, tails, aliases):
                    continue
                if module_marked or class_marked or _mentions(everything, guards):
                    continue
                bad.append(f"{prefix}{node.name}")

    visit(tree.body, False, "")
    return bad


FILE_GUARD_WORDS = ("capture_support", *GUARD_NAMES)


def capture_file_without_guard_import(source: str, tails: list[str]) -> bool:
    """A file that names a real capture anywhere in its code and mentions no guard word at all
    (the check the per-test walk replaced, kept beside it: a new file needs no helper to be caught)."""
    code = "\n".join(ln for ln in source.splitlines() if not ln.lstrip().startswith("#"))
    return any(t in code for t in tails) and not any(w in code for w in FILE_GUARD_WORDS)


def test_every_file_that_names_a_real_capture_mentions_the_guard():
    tails = _capture_names()
    bad = [p.name for p in _test_files() if capture_file_without_guard_import(p.read_text(encoding="utf-8"), tails)]
    assert bad == [], f"names a real capture and mentions no capture_support guard: {bad}"


def test_the_file_check_and_the_helper_walk_catch_what_the_per_test_walk_alone_missed():
    tails = _capture_names()
    unguarded_file = "def _read():\n    return open('fixtures/grok/result-spawn-denied.json').read()\n"
    assert capture_file_without_guard_import(unguarded_file, tails)
    assert not capture_file_without_guard_import("from capture_support import needs_real_captures\n" + unguarded_file,
                                                 tails)
    via_helper = unguarded_file + "def test_h():\n    assert _read()\n"
    assert unguarded_capture_tests(via_helper, tails) == ["test_h"]
    marked = "from capture_support import needs_real_captures\n" + unguarded_file \
        + "@needs_real_captures\ndef test_h():\n    assert _read()\n"
    assert unguarded_capture_tests(marked, tails) == []
    self_guarded = ("def _read():\n    if not real_captures_present():\n        return None\n"
                    "    return open('result-spawn-denied.json')\ndef test_h():\n    assert _read() is None\n")
    assert unguarded_capture_tests(self_guarded, tails) == []


def test_every_test_that_names_a_real_capture_is_guarded_itself():
    tails = _capture_names()
    bad = {p.name: found for p in _test_files()
           if (found := unguarded_capture_tests(p.read_text(encoding="utf-8"), tails))}
    assert bad == {}, f"names a real capture without the needs_real_captures guard: {bad}"


def test_the_capture_check_works_per_test_not_per_file():
    tails = _capture_names()
    guarded = (
        "from capture_support import needs_real_captures\n"
        "@needs_real_captures\ndef test_a():\n    open('fixtures/grok/result-cost-reported.json')\n")
    assert unguarded_capture_tests(guarded, tails) == []
    unguarded_next_to_it = guarded + "def test_b():\n    open('fixtures/grok/result-cost-reported.json')\n"
    assert unguarded_capture_tests(unguarded_next_to_it, tails) == ["test_b"]
    param_constant = ("PARAMS = [pytest.param('real-1', marks=needs_real_captures)]\n"
                      "@pytest.mark.parametrize('n', PARAMS)\ndef test_e(n):\n    open('result-spawn-denied.json')\n")
    assert unguarded_capture_tests(param_constant, tails) == []
    via_constant = "NAME = 'result-spawn-denied.json'\ndef test_c():\n    return NAME\n"
    assert unguarded_capture_tests(via_constant, tails) == ["test_c"]
    marked_module = "pytestmark = needs_real_captures\n" + via_constant
    assert unguarded_capture_tests(marked_module, tails) == []
    in_body = ("def test_d():\n    if not real_captures_present():\n        pytest.skip('x')\n"
               "    open('result-spawn-denied.json')\n")
    assert unguarded_capture_tests(in_body, tails) == []


def test_no_test_opens_the_private_lock():
    # uv.lock is tracked here for the publish gate and left out of the export, with no
    # skip helper: a test that names it fails the public run, so none may.
    # built from parts so this file is not itself a mention
    name = "uv" + ".lock"
    bad = [p.name for p in _test_files() if name in _code(p)]
    assert bad == [], f"a test names the private lock: {bad}"


def test_the_gitattributes_ignores_what_this_check_assumes():
    text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    ignored = {ln.split()[0] for ln in text.splitlines() if ln.endswith("export-ignore")}
    assert "RELEASE-rc-*.md" in ignored and "docs/qa/" in ignored and "uv.lock" in ignored
    assert set(REAL_CAPTURES) <= ignored


def _outcome(name: str, root: Path) -> str:
    try:
        release_notes(name, root)
    except pytest.fail.Exception as e:
        return f"failed: {e}"
    except pytest.skip.Exception as e:
        return f"skipped: {e}"
    return "read"


def test_a_missing_notes_file_among_other_notes_fails_and_an_export_skips(tmp_path):
    (tmp_path / "RELEASE-rc-other.md").write_text("x\n")
    assert _outcome("RELEASE-rc-other.md", tmp_path) == "read"
    assert _outcome("RELEASE-rc-gone.md", tmp_path).startswith("failed: RELEASE-rc-gone.md is missing")
    export = tmp_path / "export"
    export.mkdir()
    assert _outcome("RELEASE-rc-gone.md", export).startswith("skipped: RELEASE-rc-gone.md")
