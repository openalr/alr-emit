"""A refused or dropped tag is reported by count and position, never by its
text: the session tag file's note names line numbers, and an /alr-tag
refusal names how many typed tokens were refused and where."""

from __future__ import annotations

import pytest

from alr_emit import commands as cmd
from alr_emit import tags

MARKER = "zqx-marker-do-not-echo"


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "ALR_EMIT_HOME": str(tmp_path / "emit"),
            "XDG_STATE_HOME": str(tmp_path / "state"), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}


def test_a_session_file_note_names_line_numbers_not_text(env, capsys):
    tags._NOTED.clear()
    path = tags.session_file("claude-code", "s1", env)
    path.parent.mkdir(parents=True)
    path.write_text(f"good\n# a comment\n{MARKER} here\n\n-{MARKER}!\nother\n", encoding="utf-8")
    assert tags.resolve_tags("claude-code", "s1", None, env) == ["good", "other"]
    err = capsys.readouterr().err
    assert f"dropping 2 invalid tags from {path.name} (lines 3, 5)" in err
    assert MARKER not in err


def test_the_tag_command_refusal_names_count_and_positions(env):
    got, msg = tags.apply_command("claude-code", "s1", ["ok", f"{MARKER}!", "fine", "-", "x y"],
                                  env=env)
    assert got == [] and msg.startswith("refused: 3 invalid tags (arguments 2, 4, 5)")
    assert MARKER not in msg


@pytest.mark.parametrize("line,where", [
    (f"/alr-tag add ok {MARKER}! fine", "1 invalid tag (argument 2)"),
    (f"/alr-tag set {MARKER}? b {MARKER}%", "2 invalid tags (arguments 1, 3)"),
    (f"/alr-tag rm phase: {MARKER}!", "1 invalid tag (argument 2)"),
    (f"/alr-tag ok -{MARKER}!", "1 invalid tag (argument 2)"),
])
def test_the_command_core_refusal_names_count_and_positions(env, line, where):
    r = cmd.run(line, cmd.Context(harness="claude-code", session_id="s1", env=env))
    assert r.refused == "invalid_tag"
    assert where in r.text and where in r.journal
    assert MARKER not in r.text and MARKER not in r.journal
