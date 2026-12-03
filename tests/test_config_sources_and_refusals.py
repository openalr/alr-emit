"""A refused key in a project file is refused key by key and said loudly: one
warning line in ``alr check`` (which stays usable), the same line under the
source column of ``/alr-ctl config``, and one stderr line per session from
the emitters. Both show each value with its source (``default``,
``repo (trusted)``, ``user``, ``env``, ``flag``, ``session``), the project
file's path and its trust state.

Everything runs in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import display, sink
from alr_emit.viewer import cli as viewer_cli

S = "5e551011-0000-4000-8000-0000000000e3"


@pytest.fixture
def where(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    proj = clone / ".alr" / "config.toml"
    proj.write_bytes(b'task_class = "batch"\nlog_dir = "inside"\ncredential_id = "repo-id"\n')
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_bytes(b'provider = "acme"\n')
    records = Path(env["ALR_EMIT_HOME"]) / "records.jsonl"
    records.parent.mkdir(parents=True)
    records.write_bytes(b"")
    os.chmod(records, 0o600)          # as alr makes it (a looser one is reported)
    monkeypatch.chdir(clone)
    sink._SESSION_NOTED.clear()
    return env, clone, user, proj.resolve()


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def _config_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(("config: ", "warning: "))]


def test_alr_check_lists_the_refusal_once_and_each_value_with_its_source(where):
    env, clone, user, proj = where
    _alr("trust", "--yes")
    code, text = _alr("check")
    assert code == 0, text                      # a warning, never a failed check
    assert _config_lines(text) == [
        f"config: project file {proj}: repo (trusted)",
        f"warning: project config {proj}: refused log_dir, credential_id (a repository may "
        "not set these); see Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration",
        "config: task_class = 'batch'  (repo (trusted))",
        "config: provider = 'acme'  (user)",
    ]
    assert json.loads(_alr("check", "--json")[1])["config"]["lines"] == _config_lines(text)


def test_the_source_of_each_layer_is_named(where, monkeypatch):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\nprovider = "acme"\n')
    monkeypatch.setenv("ALR_DESTINATION", "env-destination")
    lines = viewer_cli._config_refused_lines()
    assert "config: task_class = 'batch'  (repo (trusted by repo_settings))" in lines
    assert "config: destination = 'env-destination'  (env)" in lines
    assert "config: repo_settings = 'trusted'  (user)" in lines
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=dict(os.environ),
                      cwd=str(clone), who="tester", flags={"credential_label": "flagged"})
    text = cmd.run("/alr-ctl config", ctx).text
    assert "task_class = 'batch'  (repo (trusted by repo_settings))" in text
    assert "credential_label = 'flagged'  (flag)" in text
    assert "transmit = False  (default)" in text
    cmd.run("/alr-ctl config task_class review", ctx)
    assert "task_class = 'review'  (session)" in cmd.run("/alr-ctl config", ctx).text


def test_the_config_listing_shows_the_file_its_state_and_the_refusal(where):
    env, clone, user, proj = where
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=dict(os.environ),
                      cwd=str(clone), who="tester")
    text = cmd.run("/alr-ctl config", ctx).text
    assert f"  project file {proj}: untrusted" in text.splitlines()
    assert "task_class = 'interactive'  (default)" in text
    _alr("trust", "--yes")
    lines = cmd.run("/alr-ctl config", ctx).text.splitlines()
    assert f"  project file {proj}: trusted" in lines
    assert (f"  project config {proj}: refused log_dir, credential_id (a repository may not "
            "set these); see Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration") in lines
    assert "task_class = 'batch'  (repo (trusted))" in lines


def test_the_emitter_writes_the_refusal_once_per_session(where, capsys):
    env, clone, user, proj = where
    _alr("trust", "--yes")
    capsys.readouterr()
    for _ in range(3):
        sink.resolve_sink_path(cwd=clone)
    assert capsys.readouterr().err.splitlines() == [
        f"alr-emit: project config {proj}: refused log_dir, credential_id (a repository may "
        "not set these); see Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration"]


def test_hostile_key_names_are_cleaned_and_capped(where):
    env, clone, user, proj = where
    names = [f'"k\\u001b[2J{i}"' for i in range(40)]      # TOML escapes: ESC in each key
    proj.write_bytes(("\n".join(f"{n} = 1" for n in names) + "\n").encode("utf-8"))
    user.write_bytes(b'repo_settings = "trusted"\n')
    line = cf.project_refusal_line(cf.load_config(clone, env))
    assert line is not None and line.endswith(" and 16 more (a repository may not set these); "
                                              "see Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration")
    shown = display.clean(line)
    assert chr(0x1B) not in shown and all(ch.isprintable() for ch in shown)
    warning = [x for x in viewer_cli._config_refused_lines() if x.startswith("warning: ")]
    assert len(warning) == 1 and chr(0x1B) not in warning[0]
