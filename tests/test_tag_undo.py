"""``/alr-tag undo``: the tags in force before the last change, back.

The tag set comes from that change's session event, its whole ``from`` state (the
tags in force, not a difference). There is no confirm prompt: a hook answers the
command before any model turn, so it cannot ask. The undo is itself a session event
that names the event it undid, so a second undo walks back the change before it.
With nothing to undo the command says so and writes nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from alr_emit import commands as cmd

S = "5e551011-0000-4000-8000-0000000000d1"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "ALR_EMIT_HOME": str(tmp_path / "emit")}


@pytest.fixture
def ctx(env, tmp_path):
    return cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path), who="tester")


def _user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(text, encoding="utf-8")


def _in_force(ctx):
    return cmd.run("/alr-tag list", ctx).text


def test_undo_with_nothing_to_undo_says_so_and_writes_nothing(ctx):
    r = cmd.run("/alr-tag undo", ctx)
    assert r.text == "alr tags: nothing to undo; unchanged ((none))"
    assert r.records == [] and not r.changed and r.refused is None
    assert ctx.store().changes() == []
    # nothing at all: no reply-journal line either
    assert not ctx.store().replies_path.exists() and ctx.store().replies() == []


def test_an_undo_with_nothing_left_appends_nothing_to_the_reply_journal(ctx):
    cmd.run("/alr-tag add a", ctx)
    cmd.run("/alr-tag undo", ctx)                    # undoes the add: an event and a reply
    events, replies = len(ctx.store().changes()), len(ctx.store().replies())
    assert (events, replies) == (2, 2)
    r = cmd.run("/alr-tag undo", ctx)
    assert r.text.startswith("alr tags: nothing to undo")
    assert len(ctx.store().changes()) == events and len(ctx.store().replies()) == replies
    cmd.run("/alr-tag list", ctx)                    # any other command is still journalled
    assert len(ctx.store().replies()) == replies + 1


def test_undo_restores_the_whole_before_state_of_the_last_change(ctx):
    cmd.run("/alr-tag add project:p work_type:plan", ctx)
    cmd.run("/alr-tag set project:q task:q:one work_type:build", ctx)
    r = cmd.run("/alr-tag undo", ctx)
    assert r.changed and len(r.records) == 1
    event = r.records[0]
    assert sorted(event["to"]["tags"]) == ["project:p", "work_type:plan"]
    assert sorted(event["from"]["tags"]) == ["project:q", "task:q:one", "work_type:build"]
    assert event["x_command"] == "undo" and event["x_undoes"] == 2
    assert event["alr_schema"] == "alr-session/0.1" and event["seq"] == 3
    assert "(undo: the tags in force before change 2 are back)" in r.text
    assert ctx.store().changes()[-1] == event


def test_undo_twice_walks_back_two_changes_then_has_nothing_left(ctx):
    cmd.run("/alr-tag add a", ctx)
    cmd.run("/alr-tag add b", ctx)
    cmd.run("/alr-tag rm a", ctx)
    assert cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"] == ["a", "b"]
    assert cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"] == ["a"]
    assert cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"] == []
    written = len(ctx.store().changes())
    r = cmd.run("/alr-tag undo", ctx)
    assert r.text.startswith("alr tags: nothing to undo") and r.records == []
    assert len(ctx.store().changes()) == written


def test_a_change_after_an_undo_is_the_next_one_undone(ctx):
    cmd.run("/alr-tag add a", ctx)
    cmd.run("/alr-tag add b", ctx)
    cmd.run("/alr-tag undo", ctx)                  # back to [a]
    cmd.run("/alr-tag add c", ctx)                 # [a, c]
    assert cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"] == ["a"]
    assert cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"] == []


def test_undo_restores_tags_over_the_configured_layers(ctx, env):
    _user_config(env, 'default_tags = ["team:alpha", "project:base"]\n')
    cmd.run("/alr-tag rm team:", ctx)
    cmd.run("/alr-tag add project:other", ctx)
    assert cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"] == ["project:base"]
    assert sorted(cmd.run("/alr-tag undo", ctx).records[0]["to"]["tags"]) == [
        "project:base", "team:alpha"]
    assert "config: " in _in_force(ctx)          # the configured tags read as configured again


def test_a_metering_change_is_not_a_tag_change_to_undo(ctx):
    cmd.run("/alr-tag add a", ctx)
    cmd.run("/alr-ctl stop lunch", ctx)
    r = cmd.run("/alr-tag undo", ctx)
    assert r.records[0]["to"]["tags"] == [] and r.records[0]["x_undoes"] == 1
    assert r.records[0]["to"]["emitting"] is False      # metering is not touched


def test_undo_takes_no_arguments(ctx):
    cmd.run("/alr-tag add a", ctx)
    r = cmd.run("/alr-tag undo a", ctx)
    assert r.refused == "usage" and r.records == []
    assert len(ctx.store().changes()) == 1


@pytest.mark.parametrize("profile", ["personal", "managed"])
def test_undo_is_in_the_text_of_an_existing_help_row_and_install_stays(profile):
    # The screen is 24 rows: undo (and clear) take no row of their own (a shell verb
    # would give way), their help is in the text of the /alr-tag rm row.
    assert "undo" in cmd.TAG_VERBS and "clear" in cmd.TAG_VERBS
    lines = cmd.help_screen(profile, True).splitlines()
    assert not any(line.startswith(("/alr-tag undo", "/alr-tag clear")) for line in lines)
    assert [line for line in lines if "undo" in line] == [
        line for line in lines if line.startswith("/alr-tag rm ")]
    assert any(line.startswith("alr install ") for line in lines)
    assert len(lines) <= 24 and max(len(line) for line in lines) <= 80


def test_undo_is_dispatched_and_journaled_as_a_verb(ctx):
    cmd.run("/alr-tag add a", ctx)
    assert cmd.run("/alr-tag undo", ctx).records[0]["x_command"] == "undo"
    assert cmd._journal_command("alr-tag", "undo") == "/alr-tag undo"


def test_undo_is_named_in_the_command_stub():
    stub = (ROOT / "plugins" / "claude-code" / "commands" / "alr-tag.md").read_text(encoding="utf-8")
    assert "undo" in stub.split("---")[1]
