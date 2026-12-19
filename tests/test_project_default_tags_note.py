"""A tag a repository may not set (an ``effort:`` tag, say) in a trusted project config's
``default_tags`` is dropped with ONE stderr note naming its entry number, never its text,
on both tag paths (a record built at emission and a session's tags in force), as an invalid
tag is (the manual's Tagging at emit)."""

from __future__ import annotations

import os

import pytest

from alr_emit import commands as cmd
from alr_emit import tags

MARKER = "zqxmarker"
NOTE = ("alr-emit: refusing {n} tag{s} from project config default_tags ({units} {nums}): "
        "a repository may set only project:, task:, client:, cost_center: and free tags")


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
    user = tmp_path / "cfg" / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_text('repo_settings = "trusted"\n', encoding="utf-8")
    tags._NOTED.clear()
    return env, clone


def _project(clone, body: str) -> None:
    (clone / ".alr" / "config.toml").write_text(body, encoding="utf-8")


def test_a_dropped_effort_default_tag_gets_its_one_note_at_emission(where, capsys):
    env, clone = where
    _project(clone, f'default_tags = ["effort:overhead:{MARKER}", "p"]\n')
    assert tags.resolve_tags("claude-sdk", "s1", str(clone), env) == ["p"]
    assert tags.resolve_tags("claude-sdk", "s1", str(clone), env) == ["p"]
    err = capsys.readouterr().err
    assert err.count(NOTE.format(n=1, s="", units="entry", nums="1")) == 1, err
    assert MARKER not in err


def test_the_journaled_path_names_them_the_same_way(where, capsys):
    env, clone = where
    _project(clone, f'default_tags = ["a", "effort:overhead:{MARKER}", "work_type:{MARKER}"]\n')
    r = cmd.run("/alr-tag list", cmd.Context(harness="claude-code", session_id="s1", env=env,
                                              cwd=str(clone)))
    assert "a" in r.text and MARKER not in r.text
    err = capsys.readouterr().err
    assert NOTE.format(n=2, s="s", units="entries", nums="2, 3") in err, err
    assert MARKER not in err


def test_a_project_file_with_only_scoped_tags_says_nothing(where, capsys):
    env, clone = where
    _project(clone, 'default_tags = ["p", "client:c1"]\n')
    assert tags.resolve_tags("claude-sdk", "s1", str(clone), env) == ["p", "client:c1"]
    assert "refusing" not in capsys.readouterr().err


def test_each_note_numbers_an_entry_by_its_place_in_the_file(where, capsys):
    env, clone = where
    _project(clone, f'default_tags = ["effort:overhead:{MARKER}", "has space", "ok"]\n')
    assert tags.resolve_tags("claude-sdk", "s1", str(clone), env) == ["ok"]
    err = capsys.readouterr().err
    assert NOTE.format(n=1, s="", units="entry", nums="1") in err, err
    assert "dropping 1 invalid tag from project config (entry 2)" in err, err
    assert MARKER not in err
