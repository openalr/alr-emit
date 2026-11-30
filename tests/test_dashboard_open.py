"""``--open``: the built page is handed to Python's webbrowser, after success only, no server."""

from __future__ import annotations

import ast
import socket
import webbrowser
from pathlib import Path

import pytest
from dashboard_page_support import plain_records, run, write_jsonl


@pytest.fixture
def records(tmp_path):
    return write_jsonl(tmp_path / "records.jsonl", plain_records())


@pytest.fixture
def opened(monkeypatch):
    """Replace the browser launcher; nothing in these tests can start a real browser."""
    calls = []

    def fake(url, *args, **kwargs):
        calls.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", fake)
    for name in ("open_new", "open_new_tab", "get"):
        monkeypatch.setattr(webbrowser, name, lambda *a, **k: pytest.fail("unexpected browser call"))
    return calls


def test_a_successful_build_opens_index_html_as_a_file_url(tmp_path, records, opened):
    out = tmp_path / "site"
    code, _ = run("dashboard", "--out", out, "--open", records)
    assert code == 0
    assert opened == [(out / "index.html").resolve().as_uri()]
    assert opened[0].startswith("file:///") and opened[0].endswith("/site/index.html")
    assert (out / "index.html").is_file()


def test_without_the_flag_nothing_is_opened(tmp_path, records, opened):
    assert run("dashboard", "--out", tmp_path / "site", records)[0] == 0
    assert opened == []


def test_the_page_is_written_before_it_is_opened(tmp_path, records, monkeypatch):
    out = tmp_path / "site"
    seen = []
    monkeypatch.setattr(webbrowser, "open",
                        lambda url, *a, **k: seen.append(sorted(p.name for p in out.iterdir())) or True)
    run("dashboard", "--out", out, "--open", records)
    assert seen == [["dashboard.css", "dashboard.js", "data.js", "index.html"]]


def test_a_refused_build_never_opens(tmp_path, records, opened, capsys):
    held = tmp_path / "busy"
    held.mkdir()
    (held / "other.txt").write_text("x")
    assert run("dashboard", "--out", held, "--open", records)[0] == 1
    missing = tmp_path / "nope.jsonl"
    assert run("dashboard", "--out", tmp_path / "o2", "--open", "--redact",
               "--redact-key-file", tmp_path / "no-key", missing)[0] == 1
    assert run("dashboard", "--out", tmp_path / "o3", "--open", "--price-book",
               tmp_path / "no-book.json", records)[0] == 1
    assert opened == []
    assert not (tmp_path / "o2").exists() and not (tmp_path / "o3").exists()
    capsys.readouterr()


def test_an_unreadable_environment_is_a_note_not_a_failure(tmp_path, records, monkeypatch):
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: False)
    code, text = run("dashboard", "--out", tmp_path / "a", "--open", records)
    assert code == 0 and "could not open a browser" in text and "index.html" in text

    def boom(*a, **k):
        raise webbrowser.Error("no runnable browser")

    monkeypatch.setattr(webbrowser, "open", boom)
    code, text = run("dashboard", "--out", tmp_path / "b", "--open", records)
    assert code == 0 and "could not open a browser (Error)" in text
    assert "no runnable browser" not in text   # the message is never shown
    assert (tmp_path / "b" / "index.html").is_file()


def test_opening_starts_no_server_and_no_connection(tmp_path, records, opened, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a socket was created")

    monkeypatch.setattr(socket, "socket", refuse)
    assert run("dashboard", "--out", tmp_path / "site", "--open", records)[0] == 0


def test_open_works_with_redact(tmp_path, records, opened):
    assert run("dashboard", "--out", tmp_path / "site", "--open", "--redact", records)[0] == 0
    assert len(opened) == 1


CLI_SOURCE = Path(__file__).resolve().parents[1] / "alr_emit" / "viewer" / "cli.py"
OPENER = "_open_in_browser"
ALLOWED_ATTRS = {"open", "Error"}
_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def webbrowser_uses(source: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Every use of webbrowser in a module, and every way it escapes the pin.

    The whole module is walked (module level, classes, async functions, lambdas). The
    one allowed shape is a plain module-level ``import webbrowser`` and, inside the
    module-level function ``_open_in_browser`` only, ``webbrowser.open`` and
    ``webbrowser.Error``. An alias, a from-import, a submodule, a bare reference, a
    rebinding or the module's name as a string (``importlib``, ``sys.modules``) is a
    violation.
    """
    tree = ast.parse(source)
    parent = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node

    def where(node):
        up = parent.get(node)
        while up is not None and not isinstance(up, _FUNCTION_NODES):
            up = parent.get(up)
        if up is None:
            return "<module>"
        if isinstance(up, ast.FunctionDef) and up.name == OPENER and parent.get(up) is tree:
            return OPENER
        return getattr(up, "name", "<lambda>")

    uses, bad = [], []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            for alias in node.names:
                ours = alias.name == "webbrowser" or alias.name.startswith("webbrowser.")
                plain = alias.name == "webbrowser" and not alias.asname and parent.get(node) is tree
                if ours and not plain:
                    bad.append(f"line {line}: import {alias.name} as {alias.asname}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "webbrowser" or any(
                    a.name == "webbrowser" for a in node.names):
                bad.append(f"line {line}: from {node.module} import ...")
        elif isinstance(node, ast.Constant) and node.value == "webbrowser":
            bad.append(f"line {line}: the module named as a string")
        elif isinstance(node, ast.Name) and node.id == "webbrowser":
            up = parent.get(node)
            if not (isinstance(node.ctx, ast.Load) and isinstance(up, ast.Attribute)
                    and up.value is node):
                bad.append(f"line {line}: webbrowser used bare")
                continue
            scope = where(node)
            uses.append((scope, up.attr))
            if scope != OPENER or up.attr not in ALLOWED_ATTRS:
                bad.append(f"line {line}: webbrowser.{up.attr} in {scope}")
    return sorted(set(uses)), bad


def test_webbrowser_is_used_in_one_function_and_only_to_open():
    uses, bad = webbrowser_uses(CLI_SOURCE.read_text(encoding="utf-8"))
    assert bad == []
    assert uses == [(OPENER, "Error"), (OPENER, "open")]


_PINNED = (
    "import webbrowser\n"
    "def _open_in_browser(u):\n"
    "    try:\n"
    "        return webbrowser.open(u)\n"
    "    except webbrowser.Error:\n"
    "        return False\n"
)


@pytest.mark.parametrize("extra", [
    "webbrowser.open_new_tab('x')\n",
    "webbrowser.open('x')\n",
    "import webbrowser as wb\n",
    "from webbrowser import open_new_tab\n",
    "from webbrowser import open\n",
    "import webbrowser.foo\n",
    "def other(u):\n    return webbrowser.open(u)\n",
    "async def other(u):\n    return webbrowser.open(u)\n",
    "class C:\n    go = webbrowser.open\n",
    "go = lambda u: webbrowser.open(u)\n",
    "def f():\n    import webbrowser\n",
    "opener = webbrowser\n",
    "def f():\n    return getattr(webbrowser, 'open_new')\n",
    "import importlib\nimportlib.import_module('webbrowser')\n",
    "import sys\nsys.modules['webbrowser']\n",
    "def _open_in_browser2(u):\n    return webbrowser.open(u)\n",
])
def test_the_pin_refuses_every_way_around_it(extra):
    assert webbrowser_uses(_PINNED)[1] == []
    assert webbrowser_uses(_PINNED + extra)[1] != []


@pytest.mark.parametrize("body", [
    "    return webbrowser.open_new_tab(u)\n",
    "    return webbrowser.get().open(u)\n",
    "    def inner():\n        return webbrowser.open(u)\n    return inner()\n",
])
def test_inside_the_opener_only_open_and_error_are_allowed(body):
    assert webbrowser_uses("import webbrowser\ndef _open_in_browser(u):\n" + body)[1] != []
