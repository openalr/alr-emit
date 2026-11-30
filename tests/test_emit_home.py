"""``ALR_EMIT_HOME``: one variable relocates alr's whole state directory.

Unset, every path resolves as it always did; set, the session state, the
default record file, the kit's state and the stored price books live under it.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from cc_support import S, assistant, user, write

from alr_emit import kit, paths, taghook
from alr_emit.adapters.claude_code import main
from alr_emit.config import load_config, record_file
from alr_emit.paths import state_root
from alr_emit.session import SessionStore
from alr_emit.sink import DEFAULT_SINK, resolve_sink_path
from alr_emit.viewer import pricebook


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


@pytest.fixture
def unset(monkeypatch, tmp_path):
    """No relocation: the default resolution, with HOME and XDG roots in tmp_path."""
    for name in ("ALR_EMIT_HOME", "ALR_EMIT_SINK", "ALR_LOG_DIR", "ALR_EMIT_PRICES_DIR"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    return home


def test_unset_every_path_resolves_as_before(unset, tmp_path):
    env = {"HOME": str(unset), "XDG_STATE_HOME": str(tmp_path / "xs")}
    assert paths.emit_home_override(env) is None
    assert state_root(env) == tmp_path / "xs" / "openalr"
    assert state_root({"HOME": str(unset)}) == unset / ".local" / "state" / "openalr"
    assert paths.emit_home(env, unset) == unset / ".alr-emit"
    assert paths.default_records_path(env, unset) == unset / ".alr-emit" / "records.jsonl"
    assert paths.kit_dir(unset, env) == unset / ".alr-emit" / "kit"
    assert resolve_sink_path(cwd=tmp_path) == DEFAULT_SINK
    assert pricebook.prices_dir() == unset / ".alr-emit" / "prices"    # HOME, as paths.home_dir
    cfg = load_config(None, {"HOME": str(unset), "XDG_CONFIG_HOME": str(tmp_path / "c")})
    assert record_file(cfg, {"HOME": str(unset)}) == unset / ".alr-emit" / "records.jsonl"


def test_set_every_path_resolves_under_it(unset, tmp_path, monkeypatch):
    target = tmp_path / "relocated"
    env = {"HOME": str(unset), "XDG_STATE_HOME": str(tmp_path / "xs"),
           "ALR_EMIT_HOME": str(target)}
    assert state_root(env) == target / "state"
    assert paths.default_records_path(env, unset) == target / "records.jsonl"
    assert paths.kit_dir(unset, env).parent == target / "kit"
    monkeypatch.setenv("ALR_EMIT_HOME", str(target))
    assert resolve_sink_path(cwd=tmp_path) == target / "records.jsonl"
    assert pricebook.prices_dir() == target / "prices"
    cfg = load_config(None, {"HOME": str(unset), "XDG_CONFIG_HOME": str(tmp_path / "c")})
    assert record_file(cfg, env) == target / "records.jsonl"
    assert SessionStore("claude-code", "s1", env).dir == target / "state" / "sessions" / "claude-code" / "s1"


def test_an_explicit_setting_still_beats_the_relocated_default(unset, tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "relocated"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "chosen.jsonl"))
    assert resolve_sink_path(cwd=tmp_path) == tmp_path / "chosen.jsonl"
    monkeypatch.delenv("ALR_EMIT_SINK")
    monkeypatch.setenv("ALR_LOG_DIR", str(tmp_path / "logs"))
    assert resolve_sink_path(cwd=tmp_path) == tmp_path / "logs" / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(tmp_path / "pb"))
    assert pricebook.prices_dir() == tmp_path / "pb"


def test_the_kit_keeps_its_state_under_the_variable(unset, tmp_path, monkeypatch):
    target = tmp_path / "relocated"
    monkeypatch.setenv("ALR_EMIT_HOME", str(target))
    kit.save_state(unset, {"k": 1})
    assert kit.load_state(unset) == {"k": 1}
    assert (paths.kit_dir(unset) / "state.json").is_file()
    assert paths.kit_dir(unset).parent == target / "kit"
    assert _tree(unset) == []  # the harness home gained nothing
    kit.save_state(unset, {})
    assert target.is_dir() and not (target / "kit").exists()  # a named directory is never pruned


def test_the_kit_state_default_is_unchanged(unset):
    kit.save_state(unset, {"k": 1})
    assert (unset / ".alr-emit" / "kit" / "state.json").is_file()
    kit.save_state(unset, {})
    assert not (unset / ".alr-emit").exists()


def test_a_full_emit_cycle_writes_nothing_outside_the_variable(unset, tmp_path, monkeypatch):
    """Prompt hook, command, turn hook and stop hook, with every other root a tripwire."""
    target = tmp_path / "relocated"
    xdg = {"XDG_STATE_HOME": tmp_path / "xdg-state", "XDG_CONFIG_HOME": tmp_path / "xdg-config",
           "XDG_DATA_HOME": tmp_path / "xdg-data"}
    for name, directory in xdg.items():
        directory.mkdir()
        monkeypatch.setenv(name, str(directory))
    monkeypatch.setenv("ALR_EMIT_HOME", str(target))
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    watched = [unset, workdir, *xdg.values()]
    before = {str(d): _tree(d) for d in watched}

    transcript = tmp_path / "projects" / "p" / f"{S}.jsonl"
    write(transcript, user(1, "p-1", "hello"), assistant(2, "m-1", "hi", 5))

    def fire(name: str, **extra) -> None:
        event = {"hook_event_name": name, "session_id": S, "transcript_path": str(transcript),
                 "cwd": str(workdir), **extra}
        if name == "UserPromptSubmit":
            taghook.claude_response(event)
        else:
            monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
            assert main(["--agent-id", "a1", "--event", name]) == 0

    fire("UserPromptSubmit", prompt="hello", prompt_id="p-1")
    fire("UserPromptSubmit", prompt="/alr-tag add project:x", prompt_id="p-2")
    fire("Stop", prompt_id="p-1")
    fire("SessionEnd")

    after = {str(d): _tree(d) for d in watched}
    assert after == before, "something was written outside ALR_EMIT_HOME"
    assert (target / "records.jsonl").is_file()
    assert (target / "state" / "sessions" / "claude-code" / S / "turns.jsonl").is_file()
    assert (target / "state" / "sessions" / "claude-code" / S / "changes.jsonl").is_file()
    assert not (tmp_path / "projects" / "p" / "state").exists()


# ----------------------------------------------- an older layout left outside the variable

@pytest.fixture
def older(unset, monkeypatch, tmp_path):
    """Files an older alr kept at the defaults, then ALR_EMIT_HOME set."""
    from alr_emit import sink

    old = unset / ".alr-emit"
    (old / "kit").mkdir(parents=True)
    (old / "prices").mkdir()
    (old / "records.jsonl").write_text("{}\n", encoding="utf-8")
    (old / "kit" / "state.json").write_text("{}\n", encoding="utf-8")
    sessions = tmp_path / "xdg-state" / "openalr" / "sessions"
    sessions.mkdir(parents=True)
    emit = tmp_path / "relocated"
    emit.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(emit))
    monkeypatch.setattr(sink, "_older_layout_noted", False)
    monkeypatch.chdir(tmp_path)
    return old, sessions, emit


def test_an_older_layout_outside_the_variable_is_listed(older):
    old, sessions, _ = older
    assert paths.older_layout() == [old / "records.jsonl", old / "kit" / "state.json",
                                    old / "prices", sessions]


def test_an_older_layout_is_noted_once_on_stderr(older, capsys):
    old, _, emit = older
    assert resolve_sink_path() == emit / "records.jsonl"
    err = capsys.readouterr().err
    assert err.count("older layout") == 1
    assert str(old / "records.jsonl") in err and "unset ALR_EMIT_HOME" in err
    resolve_sink_path()
    assert capsys.readouterr().err == ""  # once per process


def test_nothing_is_said_when_the_variable_is_unset_or_the_new_place_has_the_files(
        older, monkeypatch, capsys):
    _, _, emit = older
    (emit / "records.jsonl").write_text("", encoding="utf-8")
    # the home alr reads (HOME, as the product does), not Path.home(): on Windows that is
    # USERPROFILE, which this test does not move
    home = Path(os.environ["HOME"])
    paths.kit_dir(home).mkdir(parents=True)
    (paths.kit_dir(home) / "state.json").write_text("{}", encoding="utf-8")
    (emit / "prices").mkdir()
    (emit / "state" / "sessions").mkdir(parents=True)
    assert paths.older_layout() == []
    resolve_sink_path()
    assert capsys.readouterr().err == ""
    monkeypatch.delenv("ALR_EMIT_HOME")
    assert paths.older_layout() == []
    resolve_sink_path()
    assert "older layout" not in capsys.readouterr().err


# ------------------------------------------------ two named homes never share one kit state

def test_two_homes_under_the_variable_keep_separate_kit_state(unset, tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "relocated"))
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    assert paths.kit_dir(one) != paths.kit_dir(two)
    assert paths.kit_dir(one) == paths.kit_dir(one / ".." / "one")  # the resolved home names it
    kit.save_state(one, {"claude-code:.claude/settings.json": {"created": True}})
    assert kit.load_state(two) == {}
    kit.save_state(two, {"claude-code:.claude/settings.json": {"created": False}})
    assert kit.load_state(one)["claude-code:.claude/settings.json"] == {"created": True}
    kit.save_state(one, {})
    assert kit.load_state(one) == {}
    assert kit.load_state(two)["claude-code:.claude/settings.json"] == {"created": False}
    assert (paths.kit_dir(two) / "state.json").is_file()


def test_uninstalling_one_home_leaves_the_other_homes_install_and_state_alone(
        unset, tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "relocated"))
    harness = kit.HARNESSES["claude-code"]
    one, two = tmp_path / "one", tmp_path / "two"
    for target in (one, two):
        target.mkdir()
        kit.apply(harness.install(target))
    settings_two = (two / ".claude" / "settings.json").read_bytes()
    state_two = (paths.kit_dir(two) / "state.json").read_bytes()
    kit.apply(harness.uninstall(one))
    assert not (one / ".claude" / "settings.json").exists()
    assert (two / ".claude" / "settings.json").read_bytes() == settings_two
    assert (paths.kit_dir(two) / "state.json").read_bytes() == state_two
    kit.apply(harness.uninstall(two))
    assert not (two / ".claude" / "settings.json").exists()
    assert not (tmp_path / "relocated" / "kit").exists()


def test_readme_kit_state_digest_rule_matches_paths(tmp_path):
    """The upgrade note's rule and portable command name the directory paths.kit_dir uses."""
    import re
    import subprocess
    import sys

    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    assert "first 16\nhex characters of the sha256 of the resolved `--home` path" in readme
    cmd = re.search(r"```sh\n(python3 -c '.*?' \"\$HOME\")\n```", readme).group(1)
    argv = [sys.executable, "-c", re.search(r"-c '(.*)' \"\$HOME\"", cmd).group(1), str(tmp_path)]
    out = subprocess.run(argv, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                         stdin=subprocess.DEVNULL)
    assert out.returncode == 0, out.stderr
    override = tmp_path / "override"
    assert paths.kit_dir(tmp_path, {"ALR_EMIT_HOME": str(override)}) == (
        override / "kit" / out.stdout.strip()
    )


def test_the_kit_state_digest_is_of_the_resolved_home(tmp_path):
    """A symlinked or un-normalized --home gets the digest of the directory it names."""
    import re
    import subprocess
    import sys

    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    code = re.search(r"python3 -c '(.*?)' \"\$HOME\"", readme).group(1)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    messy = tmp_path / "real" / ".." / "real"
    override = tmp_path / "override"
    env = {"ALR_EMIT_HOME": str(override)}
    want = paths.kit_dir(real, env)
    for home in (link, messy):
        out = subprocess.run([sys.executable, "-c", code, str(home)], check=False,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)
        assert out.returncode == 0, out.stderr
        assert paths.kit_dir(home, env) == want == override / "kit" / out.stdout.strip()


# Windows: Path.home() raises when no home can be found (USERPROFILE and
# HOMEDRIVE/HOMEPATH unset; HOME is not read there). The child stands for that
# process by making Path.home() raise, as it does on Windows.
_NO_HOME_CHILD = """
import io, pathlib, sys
sys.path.insert(0, sys.argv[1])

def no_home(cls=None):
    raise RuntimeError("Could not determine home directory.")

pathlib.Path.home = classmethod(no_home)
import alr_emit
from alr_emit import sink
from alr_emit.viewer import cli

out = io.StringIO()
code = cli.main(["summary", sys.argv[2]], out=out)
print("summary", code)
import os
os.environ.pop("HOME", None)          # and now no home variable either (paths.home_dir)
os.environ.pop("USERPROFILE", None)
try:
    sink.default_sink()
except RuntimeError as exc:
    print("default sink:", exc)
"""


def test_the_package_imports_and_runs_a_command_where_no_home_can_be_found(tmp_path):
    """sink.DEFAULT_SINK is resolved where the default record file is needed, never
    at import: with no home (as on Windows with USERPROFILE unset) the package
    imports and a command that names its file runs; only the default itself
    raises."""
    import subprocess
    import sys

    records = tmp_path / "records.jsonl"
    records.write_text("", encoding="utf-8")
    script = tmp_path / "no_home_child.py"
    script.write_text(_NO_HOME_CHILD, encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, str(script), str(root), str(records)], check=False,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=60, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["summary 0",
                                        "default sink: Could not determine home directory."]


def test_the_default_sink_with_a_home_is_the_same_path_as_before():
    """With a home, the default is ``<home>/.alr-emit/records.jsonl`` as before, and it
    is resolved once and kept (as the import-time constant was), whatever HOME
    says later."""
    from alr_emit import sink

    first = sink.default_sink()
    assert first.parts[-2:] == (".alr-emit", "records.jsonl")
    assert DEFAULT_SINK == sink.DEFAULT_SINK == first and sink.default_sink() is first
