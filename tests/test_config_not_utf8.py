"""A config file that is not UTF-8 is unreadable exactly as a config file
that is not TOML is: the same error on the same path, never an uncaught
error, never a weaker profile, and never a broken hook."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from test_viewer import rec, run, write_jsonl

from alr_emit import billing, paths
from alr_emit import commands as cmd
from alr_emit import config as cf

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
S = "5e551011-0000-4000-8000-0000000000f8"

NOT_TOML = b'profile = "managed"\nlog_dir = [broken\n'
NOT_UTF8 = b'profile = "managed"\nlog_dir = "' + bytes([0xFF, 0xFE]) + b'"\n'
BROKEN = {"not TOML": NOT_TOML, "not UTF-8": NOT_UTF8}


def _user_config(root: Path, data: bytes) -> None:
    path = root / "xdg" / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_bytes(data)


def test_load_toml_refuses_a_file_that_is_not_utf8(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(NOT_UTF8)
    with pytest.raises(cf.ConfigError, match="config.toml"):
        cf.load_toml(path)


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_load_config_refuses_it_as_a_config_error(tmp_path, name):
    _user_config(tmp_path, BROKEN[name])
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    with pytest.raises(cf.ConfigError):
        cf.load_config(tmp_path, env)


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_it_never_lowers_a_managed_profile(tmp_path, name):
    _user_config(tmp_path, BROKEN[name])
    env = {"HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    ctx = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    for line in ("/alr-ctl stop now", "/alr-ctl config transmit true", "/alr-ctl status"):
        result = cmd.run(line, ctx)
        assert result.refused == "config_error" and not result.changed and result.records == []
    assert not ctx.store().state_path.exists()


# ------------------------------------------------------------ the alr commands

COMMANDS = {
    "summary": ["summary"],
    "turns": ["turns", "last"],
    "report": ["report", "--html", "{root}/r.html"],
    "check": ["check", "--home", "{root}"],
    "tail": ["tail"],
    "grade": ["grade", "last", "3", "--grader", "tester"],
    "tag": ["tag", "last", "team:alpha", "--by", "tester"],
    "uninstall --purge": ["uninstall", "claude-code", "--purge", "--home", "{root}"],
}


def _alr(root: Path, monkeypatch, data: bytes, argv: list[str]):
    """``alr <argv>`` with the user config ``data`` and no ``$ALR_EMIT_SINK``;
    its exit status and its output with ``root`` and each error's detail
    replaced, so two configs that are unreadable for different reasons compare."""
    root.mkdir()
    _user_config(root, data)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "xdg"))
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("ALR_EMIT_HOME", str(root / "emit"))
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.chdir(root)
    sink = paths.default_records_path()
    sink.parent.mkdir(parents=True, exist_ok=True)
    write_jsonl(sink, [rec(alr_id="a1", request_id="5e551011-0000-4000-8000-0000000000f9",
                           cost_usd=1.0, tags=[])])
    code, out = run(*[a.format(root=root) for a in argv])
    return code, out.replace(str(root), "<root>")


def _shape(err: str, root: Path) -> list[str]:
    err = err.replace(str(root), "<root>")
    # The shell's config_error also gives the reason (the parser's own sentence), which
    # differs between two configs that are unreadable for different reasons: shape only.
    lines = [re.sub(r"^(alr: config_error: config unreadable)(?: \(.*?\))?: .*(; nothing was written)$",
                    r"\1: <reason>\2", line) for line in err.splitlines()]
    return [re.sub(r"\(.*\)", "(...)", line) for line in lines]


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_each_alr_command_treats_it_as_it_treats_a_config_that_is_not_toml(
        tmp_path, monkeypatch, capsys, name):
    seen = {}
    _alr_err = {}
    for kind, data in BROKEN.items():
        root = tmp_path / kind.replace(" ", "-")
        code, out = _alr(root, monkeypatch, data, COMMANDS[name])
        err = capsys.readouterr().err
        _alr_err[kind] = err.splitlines()
        assert "Traceback" not in err
        seen[kind] = (code, out, _shape(err, root))
    assert seen["not UTF-8"] == seen["not TOML"]
    if name == "tag":
        # the refusal names the reason, not only the file, and the two reasons differ
        reasons = {kind: [ln for ln in _alr_err[kind] if "config_error" in ln] for kind in seen}
        assert all(len(found) == 1 for found in reasons.values()), reasons
        assert "<reason>" in " ".join(seen["not UTF-8"][2])
        assert "utf-8" in reasons["not UTF-8"][0].lower()
        assert "utf-8" not in reasons["not TOML"][0].lower()
        # the parser's sentence starts with the file, so the file is named once, not twice
        for kind, found in reasons.items():
            assert found[0].count("config.toml") == 1, (kind, found)
    if name != "uninstall --purge":     # --purge then lists only the default file, silently
        assert any("config unreadable" in line for line in seen["not UTF-8"][2])


# ------------------------------------------------------------ the hook

def _hook(root: Path, monkeypatch, data: bytes):
    root.mkdir()
    _user_config(root, data)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "xdg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(root / "state"))
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("ALR_EMIT_HOME", str(root / "emit"))
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)  # found through the config
    sink = paths.default_records_path()
    transcript = min((PACKAGE_ROOT / "fixtures" / "claude-code" / "multi-turn").glob("*/*.jsonl"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
        "hook_event_name": "Stop", "session_id": transcript.stem,
        "transcript_path": str(transcript), "cwd": str(root)})))
    code, _ = run("hook", "claude-code", "--event", "Stop")
    lines = sink.read_text(encoding="utf-8").splitlines() if sink.exists() else []
    return code, [json.loads(line) for line in lines]


def test_alr_hook_claude_code_carries_on_as_it_does_for_a_config_that_is_not_toml(
        tmp_path, monkeypatch, capsys):
    pytest.importorskip("alr_emit.taghook")
    seen = {}
    for kind, data in BROKEN.items():
        root = tmp_path / kind.replace(" ", "-")
        monkeypatch.setattr(billing, "_warned", set())     # it warns once per process
        code, records = _hook(root, monkeypatch, data)
        err = capsys.readouterr().err
        assert code == 0 and "Traceback" not in err
        assert "config unreadable" in err and "record left untagged" in err
        seen[kind] = (len(records), [sorted(r) for r in records],
                      [(r.get("provider"), r.get("harness")) for r in records],
                      _shape(err, root))
    assert seen["not UTF-8"] == seen["not TOML"]
    assert seen["not UTF-8"][0] >= 1
