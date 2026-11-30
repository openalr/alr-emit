"""The standard ``turn_index_space`` field; legacy extension still read."""

from __future__ import annotations

from alr_emit import commands as cmd

S = "5e551011-0000-4000-8000-0000000000e2"


def test_stamp_writes_standard_field_only():
    rec = cmd.stamp_eager({"x_turn_index_space": "eager"}, 4)
    assert rec["turn_index"] == 4 and rec["turn_index_space"] == "eager"
    assert "x_turn_index_space" not in rec


def test_alr_turns_reads_standard_and_legacy_records(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "s"),
           "XDG_CONFIG_HOME": str(tmp_path / "c")}
    ctx = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    cmd.turn_start(ctx, 1)
    cmd.turn_start(ctx, 2)
    ctx.records = [
        {"session_id": S, "turn_index": 1, "turn_index_space": "eager", "model": "m-new"},
        {"session_id": S, "turn_index": 2, "x_turn_index_space": "eager", "model": "m-old"},
    ]
    text = cmd.run("/alr-turns", ctx).text
    assert "m-new" in text and "m-old" in text
    assert "not yet emitted" not in text
