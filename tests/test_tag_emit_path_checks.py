"""The emit-path tag command (``tags.apply_command``, the per-session tag file the headless
Grok Build and Anthropic SDK adapters read) applies the journaled path's check
(``tagmodel.check_tag``): a malformed ``effort:`` tag and a ``task_class:`` tag are refused,
as ``/alr-tag add`` refuses them, and a session file that holds one does not stamp it."""

from __future__ import annotations

import pytest

from alr_emit import commands as cmd
from alr_emit import tags

MARKER = "zqxmarker"


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "ALR_EMIT_HOME": str(tmp_path / "emit"),
            "XDG_STATE_HOME": str(tmp_path / "state"), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}


@pytest.mark.parametrize("tag,code", [
    (f"effort:{MARKER}", "invalid_effort"),
    (f"task_class:{MARKER}", "task_class_is_a_field"),
])
def test_the_emit_path_command_refuses_what_alr_tag_add_refuses(env, tag, code):
    path = tags.session_file("claude-code", "s1", env)
    got, msg = tags.apply_command("claude-code", "s1", ["ok", tag], env=env)
    assert got == []
    assert msg.startswith(f"refused ({code}): 1 invalid tag (argument 2)"), msg
    assert msg.endswith("tags unchanged")
    assert MARKER not in msg
    assert not path.exists()            # nothing written
    # the journaled path refuses the same tag with the same code
    r = cmd.run(f"/alr-tag add ok {tag}", cmd.Context(harness="claude-code", session_id="s2", env=env))
    assert r.refused == code


def test_every_refused_add_is_counted_and_a_removal_is_not_checked(env):
    got, msg = tags.apply_command("claude-code", "s1",
                                  [f"effort:{MARKER}", "fine", f"task_class:{MARKER}"], env=env)
    assert msg.startswith("refused (invalid_effort, task_class_is_a_field): 2 invalid tags "
                          "(arguments 1, 3)"), msg
    # a removal of such a tag is a pattern check only, as /alr-tag rm
    got, msg = tags.apply_command("claude-code", "s1", ["fine", f"-effort:{MARKER}"], env=env)
    assert got == ["fine"] and msg == "now fine"


def test_a_well_formed_effort_tag_is_added(env):
    got, msg = tags.apply_command("claude-code", "s1", ["effort:overhead:review"], env=env)
    assert got == ["effort:overhead:review"] and msg == "now effort:overhead:review"


def test_a_session_file_holding_a_refused_tag_does_not_stamp_it(env, capsys):
    tags._NOTED.clear()
    path = tags.session_file("claude-code", "s1", env)
    path.parent.mkdir(parents=True)
    path.write_text(f"good\neffort:{MARKER}\ntask_class:{MARKER}\n", encoding="utf-8")
    assert tags.resolve_tags("claude-code", "s1", None, env) == ["good"]
    err = capsys.readouterr().err
    assert f"dropping 2 invalid tags from {path.name} (lines 2, 3)" in err
    assert MARKER not in err
