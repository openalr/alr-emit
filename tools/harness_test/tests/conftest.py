"""Put the tool's package on the path and provide the fake TUI and a private socket."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from alr_harness_test.terminal import real_tmux_allowed, tmux_usable

_USABLE: list[tuple[bool, str]] = []  # the probe's answer, once real tmux is allowed


@pytest.fixture(autouse=True)
def no_bytecode(monkeypatch):
    """Every process a test starts from this environment writes no bytecode
    into the checkout (the fake harness imports alr_emit). A test that builds
    an environment of its own sets the same variable in it."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")


@pytest.fixture
def require_tmux(tmp_path_factory):
    """Skip a test, with the reason, unless ALR_HARNESS_REAL_TMUX=1 is set and
    tmux answers the capture-free probe. Unset, nothing runs tmux, whether or
    not a tmux is on PATH."""
    allowed, why = real_tmux_allowed()
    if not allowed:
        pytest.skip(why)
    if not _USABLE:
        _USABLE.append(tmux_usable(tmp_path_factory.mktemp("probe") / "p.sock"))
    ok, why = _USABLE[0]
    if not ok:
        pytest.skip(why)


@pytest.fixture
def fake_tui(tmp_path) -> Path:
    """The fake TUI script, written into tmp_path."""
    path = tmp_path / "fake_tui.py"
    path.write_text((HERE / "fake_tui.py").read_text(encoding="utf-8"), encoding="utf-8")
    return path


@pytest.fixture
def sock(tmp_path_factory) -> Path:
    """A short socket path under a pytest temp directory (never the shared tmux directory)."""
    return tmp_path_factory.mktemp("s") / "t.sock"


@pytest.fixture
def fake_tmux(tmp_path, monkeypatch):
    """A fake tmux: .exe, .state (its directory), .screens(*texts) to script it, .calls() to read the log."""
    state = tmp_path / "fake-tmux-state"
    (state / "screens").mkdir(parents=True)
    exe = tmp_path / "bin" / "tmux"
    exe.parent.mkdir()
    exe.write_text(f"#!{sys.executable}\n" + (HERE / "fake_tmux.py").read_text(encoding="utf-8"), encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("FAKE_TMUX_DIR", str(state))

    def screens(*texts):
        for old in (state / "screens").iterdir():
            old.unlink()
        for i, text in enumerate(texts):
            (state / "screens" / f"{i:03d}.txt").write_text(text, encoding="utf-8")
        (state / "n").write_text("0")

    def calls():
        import json
        return [json.loads(x) for x in (state / "calls.jsonl").read_text().splitlines()]

    screens("fake> ")
    return SimpleNamespace(exe=exe, state=state, screens=screens, calls=calls)
