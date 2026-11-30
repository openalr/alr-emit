"""Session events are ``alr-session/0.1`` (SPEC 3.4, 3.4.1)."""

from __future__ import annotations

import json
import re

import pytest

from alr_emit import commands as cmd

S = "5e551011-0000-4000-8000-0000000000e3"
REQUIRED = ("alr_schema", "session_id", "agent_id", "harness", "seq", "prev_seq",
            "effective_from_turn", "from", "to", "cause", "changed_at")
TAG = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")


@pytest.fixture
def ctx(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "s"),
           "XDG_CONFIG_HOME": str(tmp_path / "c")}
    return cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path),
                       agent_id="agent-x", who="tester")


def check_event(ev):
    for key in REQUIRED:
        assert key in ev, key
    assert ev["alr_schema"] == "alr-session/0.1"
    assert isinstance(ev["seq"], int) and ev["seq"] >= 1
    assert ev["prev_seq"] is None or ev["prev_seq"] < ev["seq"]
    assert isinstance(ev["effective_from_turn"], int) and ev["effective_from_turn"] >= 1
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:\d\d)", ev["changed_at"])
    for state in (ev["from"], ev["to"]):
        assert isinstance(state["emitting"], bool)
        assert all(TAG.fullmatch(t) for t in state["tags"])
        assert len(set(state["tags"])) == len(state["tags"])
    for legacy in ("schema", "who", "at", "command"):
        assert legacy not in ev


def test_events_are_alr_session_with_whole_states(ctx):
    cmd.turn_start(ctx, 1)
    cmd.turn_start(ctx, 2)
    a = cmd.run("/alr-tag add one", ctx).records[0]
    b = cmd.run("/alr-ctl stop lunch", ctx).records[0]
    for ev in (a, b):
        check_event(ev)
        assert ev["agent_id"] == "agent-x" and ev["harness"] == "claude-code"
    assert (a["seq"], a["prev_seq"], a["effective_from_turn"]) == (1, None, 3)
    assert (b["seq"], b["prev_seq"]) == (2, 1)
    assert a["from"]["emitting"] is True and b["to"]["emitting"] is False
    assert b["to"]["tags"] == a["to"]["tags"] and "one" in b["to"]["tags"]  # whole set
    assert b["reason"] == "lunch" and b["cause"] == "command"


def test_resend_keeps_identity_and_content(ctx):
    cmd.run("/alr-tag add one", ctx)
    cmd.run("/alr-tag add two", ctx)
    got = []
    cmd.flush(ctx, got.append)
    assert [e["seq"] for e in got] == [1, 2]
    assert cmd.flush(ctx, got.append) == 0
    assert ctx.store().changes() == got


def test_a_crash_residue_seq_is_never_reused_by_a_different_event(ctx):
    cmd.run("/alr-tag add one", ctx)
    # crash after the outbox append, before the state save: state.seq is behind
    st = json.loads(ctx.store().state_path.read_text(encoding="utf-8"))
    st["seq"] = 0
    ctx.store().state_path.write_text(json.dumps(st), encoding="utf-8")
    ev = cmd.run("/alr-tag add two", ctx).records[0]
    assert (ev["seq"], ev["prev_seq"]) == (2, 1)
    seqs = [e["seq"] for e in ctx.store().changes()]
    assert seqs == [1, 2]


def test_the_tag_hooks_agent_id_flag_joins_events_to_records(tmp_path, monkeypatch):
    """The Claude Code tag hook given ``--agent-id`` (as the emitter is) stamps it on
    the session event, so the event joins the records by ``agent_id``."""
    import io

    from alr_emit import taghook
    from alr_emit.session import SessionStore

    monkeypatch.delenv("ALR_EMIT_AGENT_ID", raising=False)
    t = tmp_path / "t.jsonl"
    t.write_text("", encoding="utf-8")
    event = {"hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
             "cwd": str(tmp_path), "prompt": "/alr-tag add one", "prompt_id": "c1"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert taghook.claude_main(["--agent-id", "agent-a1"]) == 0
    assert SessionStore("claude-code", S).changes()[-1]["agent_id"] == "agent-a1"
    assert taghook._RUN_AGENT_ID is None  # not kept past the hook


def test_hermes_events_carry_the_observers_agent_id(tmp_path, monkeypatch):
    from alr_emit.adapters.hermes import AlrEmitObserver
    from alr_emit.session import SessionStore

    monkeypatch.delenv("ALR_EMIT_AGENT_ID", raising=False)
    monkeypatch.setenv("ALR_EMIT_PROJECT_DIR", str(tmp_path))
    obs = AlrEmitObserver(agent_id="gw-7", record_sink=lambda r: None)
    obs.start_turn(turn_id="t1", session_id="h1")
    obs.run_command("alr-tag", "add one", session_id="h1")
    assert SessionStore("hermes", "h1").changes()[-1]["agent_id"] == "gw-7"
