"""``alr send``'s network code is reached only by ``alr send`` itself, and never by ``--dry-run``."""

from __future__ import annotations

import ast
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from ingest_stub import rec, run, write

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
NETWORK = ("alr_emit.send", "alr_emit.https_clock")
SEND_MODULES = ("send.py", "send_plan.py", "https_clock.py")


def _imports(path: Path) -> list[tuple[str, bool]]:
    """(module, at_top_level) for every import in a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = set(map(id, tree.body))
    found = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            names = [base + "." + a.name for a in node.names] + [base]
        found.extend((n, id(node) in top) for n in names)
    return found


def _is_send_module(module: str) -> bool:
    return any(module == f"alr_emit.{m}" or module.startswith(f"alr_emit.{m}.")
               or module == m for m in ("send", "send_plan", "https_clock"))


def test_hook_and_emit_paths_import_no_send_module():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "import alr_emit.kit, alr_emit.taghook, alr_emit.sink, alr_emit.session\n"
        "import alr_emit.viewer.cli\n"
        "import alr_emit.adapters.claude_code, alr_emit.adapters.grok, alr_emit.adapters.grok_tui\n"
        "bad = sorted(m for m in sys.modules if m in ('alr_emit.send', 'alr_emit.send_plan',\n"
        "             'alr_emit.https_clock'))\n"
        "print(bad)\n"
        "sys.exit(1 if bad else 0)\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code, str(PACKAGE_ROOT)],
                          check=False, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60, cwd=str(PACKAGE_ROOT.parent))
    assert done.returncode == 0, done.stdout + done.stderr


def test_only_the_send_command_and_the_price_update_import_them_inside_a_function():
    for path in (PACKAGE_ROOT / "alr_emit").rglob("*.py"):
        rel = path.relative_to(PACKAGE_ROOT / "alr_emit").as_posix()
        if rel in SEND_MODULES:
            continue
        for module, top in _imports(path):
            if not _is_send_module(module):
                continue
            if module.startswith("alr_emit.https_clock"):
                # the price update's own clock, lifted out of it
                assert rel == "viewer/prices_update.py", (rel, module)
                continue
            assert rel == "viewer/cli.py" and not top, (rel, module)


def test_the_plan_half_imports_no_network_module():
    imported = {m.split(".")[0] for m, _ in _imports(PACKAGE_ROOT / "alr_emit" / "send_plan.py")}
    assert not imported & {"socket", "ssl", "http", "select", "selectors", "asyncio"}
    names = {m for m, _ in _imports(PACKAGE_ROOT / "alr_emit" / "send_plan.py")}
    assert not {m for m in names if _is_send_module(m) and "send_plan" not in m}
    assert "urllib.request" not in names


def test_the_command_imports_the_network_half_only_when_it_sends():
    source = (PACKAGE_ROOT / "alr_emit" / "viewer" / "cli.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                and n.name == "cmd_send")
    body = ast.unparse(func)
    assert body.index("if args.dry_run") < body.index("from alr_emit import send\n")


def test_a_dry_run_opens_no_socket_and_imports_no_network_module(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    import alr_emit

    for name in NETWORK:
        monkeypatch.delitem(sys.modules, name, raising=False)
        monkeypatch.delattr(alr_emit, name.rpartition(".")[2], raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, out, err = run(["--destination", "https://ingest.example.test", "--dry-run", str(f)],
                         capsys)
    assert code == 0 and "nothing sent" in err and out.startswith("batch 1:")
    assert not [name for name in NETWORK if name in sys.modules]
    assert list(home.iterdir()) == []


def test_a_send_does_import_the_network_half(tmp_path, monkeypatch, capsys):
    """The negative case's other side: without --dry-run the network module is loaded
    (here it stops at the missing token, before any connection)."""
    import alr_emit

    # forgotten whole (the module and the package's attribute), so the import below is
    # seen even when an earlier test in this process loaded it
    monkeypatch.delitem(sys.modules, "alr_emit.send", raising=False)
    monkeypatch.delattr(alr_emit, "send", raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path))
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--destination", "https://ingest.example.test", str(f)], capsys)
    assert code == 1 and "no token" in err and "alr_emit.send" in sys.modules


@pytest.mark.parametrize("module", ["send.py", "https_clock.py"])
def test_the_network_modules_are_named_by_the_package_network_guard(module):
    tree = ast.parse((PACKAGE_ROOT / "tests" / "test_viewer.py").read_text(encoding="utf-8"))
    exempt = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                  and getattr(n.targets[0], "id", "") == "NETWORK_EXEMPT")
    assert f"alr_emit/{module}" in ast.literal_eval(exempt)
