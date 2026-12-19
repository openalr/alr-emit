"""The ``alr trust`` question (and ``alr check``'s copy of it) shows only the ``default_tags``
a trusted project file would apply. A tag a repository may not set (an ``effort:`` tag, say)
is listed as refused, by its entry number, as the load refuses it after trust."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit import sink
from alr_emit.viewer import cli as viewer_cli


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
    proj.write_bytes(b'project = "repo-proj"\n'
                     b'default_tags = ["effort:overhead:low", "ok", "work_type:x", "client:c1"]\n')
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    monkeypatch.chdir(clone)
    sink._SESSION_NOTED.clear()
    return env, clone, proj.resolve()


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def test_the_question_shows_only_the_tags_it_would_apply(where):
    env, clone, proj = where
    code, text = _alr("trust", "--yes")
    assert code == 0
    lines = text.splitlines()
    assert lines[1] == "  project = 'repo-proj'; default_tags = ['ok', 'client:c1']"
    assert lines[2] == "  refused (a repository may not set these): default_tags entries 1 3"
    assert "effort:" not in text and "work_type:" not in text
    # what the question showed is what the load applies after trust
    c = cf.load_config(clone, env)
    assert c.project_tags == ["ok", "client:c1"]
    assert [(k, v) for k, v, _s in c.refused] == [("default_tags", "effort:overhead:low"),
                                                   ("default_tags", "work_type:x")]


def test_alr_check_shows_the_same_question(where):
    _env, _clone, proj = where
    lines = viewer_cli._config_refused_lines()
    assert "    project = 'repo-proj'; default_tags = ['ok', 'client:c1']" in lines
    assert "    refused (a repository may not set these): default_tags entries 1 3" in lines


def test_a_file_whose_every_default_tag_is_refused_shows_none(where):
    _env, _clone, proj = where
    proj.write_bytes(b'project = "repo-proj"\ndefault_tags = "effort:overhead:low"\n')
    code, text = _alr("trust", "--yes")
    assert code == 0
    assert text.splitlines()[1:3] == [
        "  project = 'repo-proj'",
        "  refused (a repository may not set these): default_tags entry 1"]


def test_a_malformed_default_tags_is_shown_as_it_is(where):
    _env, _clone, proj = where
    proj.write_bytes(b'default_tags = 5\n')
    code, text = _alr("trust", "--yes")
    assert code == 0
    assert text.splitlines()[1] == "  default_tags = 5"


def test_a_tag_that_fails_the_tag_pattern_is_refused_in_the_preview_too(where):
    env, clone, proj = where
    proj.write_bytes(b'default_tags = ["has space", "effort:overhead:low", "good"]\n')
    code, text = _alr("trust", "--yes")
    assert code == 0
    lines = text.splitlines()
    assert lines[1] == "  default_tags = ['good']"
    assert lines[2] == "  refused (a repository may not set these): default_tags entries 1 2"
    # what the question showed is what the load applies after trust
    assert cf.load_config(clone, env).project_tags == ["good"]
