"""Grok TUI: a journal numbered otherwise than the record file is joined to it by identity.

The tag hook resolves another record file than the Stop hook writes, finds no record of an
older session there and pins real turns: its journal line for the next submit says turn 1.
The emitter's own file holds the session under Grok's ``turnNumber``, so the turn is recorded
as Grok's turn 5. The journal line is bound to that record, so it is never left 'not yet
emitted', and ``/alr-turns`` never pairs it with another turn's record by its number.
Hand-built sessions: synthetic ids, no real capture.
"""

from __future__ import annotations

import dataclasses
import io
import json
import sys
from pathlib import Path

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui
from alr_emit.sink import JsonlSink

SID = "44444444-aaaa-7000-8000-000000000001"
CWD = "/work"
CWD_DIR = "%2Fwork"
USD = 10**10  # costUsdTicks per USD


def _ts(seconds: float) -> str:
    whole = int(seconds)
    return f"2026-10-20T10:{whole // 60:02d}:{whole % 60:02d}.{int((seconds - whole) * 1000):03d}Z"


def _turn(number: int, end: float, usd: float | None) -> dict:
    turn = {"turnNumber": number, "endedAt": _ts(end), "modelCalls": 0, "inputTokens": 0,
            "outputTokens": 0, "cachedReadTokens": 0, "totalTokens": 0}
    if usd is not None:
        turn.update(modelCalls=1, inputTokens=100, outputTokens=10, totalTokens=110,
                    costUsdTicks=round(usd * USD), primaryModelId="grok-test")
    return turn


def _span(start: float, end: float, category: str | None = None) -> list[dict]:
    ended = {"ts": _ts(end), "type": "turn_ended",
             "outcome": "cancelled" if category else "completed"}
    if category:
        ended["cancellation_category"] = category
    return [{"ts": _ts(start), "type": "turn_started"}, ended]


TURNS = [_turn(1, 5, 0.01), _turn(2, 7, None), _turn(3, 15, 0.02), _turn(4, 25, 0.04)]
EVENTS = _span(1, 5) + _span(6, 7, "hook_denied") + _span(10, 15) + _span(20, 25)


def _write_session(home: Path, turns: list[dict], events: list[dict]) -> Path:
    sess = home / "sessions" / CWD_DIR / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "usage.json").write_text(json.dumps({"session": {}, "turns": turns}))
    (sess / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (sess / "summary.json").write_text(json.dumps({"session_kind": "primary"}))
    return sess


def _old_emission(sess: Path, sink: Path) -> None:
    """Records written before the real-turn numbering: Grok's ``turnNumber`` ids, no space."""
    usage = json.loads((sess / "usage.json").read_text())
    records = []
    for turn in usage["turns"]:
        record = grok_tui._turn_record(
            turn, {}, request_prefix=SID, session_id=SID, agent_id="t", harness_version=None,
            cost_basis=None, cwd=CWD)
        if record is not None:
            record.pop("x_grok_turn_number", None)
            records.append(record)
    out = JsonlSink(sink)
    with out.locked():
        grok_tui.emit_records(records, out, out.last_records("grok-cli"))


def _stop(home: Path, sink: Path, monkeypatch) -> None:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _submit(prompt: str, pid: str) -> None:
    taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID, "cwd": CWD,
                           "prompt": prompt, "promptId": pid})


def _turns_view(sink: Path) -> str:
    ctx = taghook.context("grok-cli", SID, CWD)
    lines = [json.loads(x) for x in sink.read_text().splitlines()]
    return commands.run("/alr-turns 10", dataclasses.replace(ctx, records=lines)).text


def test_a_journal_line_under_real_turns_is_bound_to_the_grok_numbered_record(
        tmp_path, monkeypatch):
    home, sink_a = tmp_path / "grok-home", tmp_path / "a.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "b.jsonl"))  # the tag hook's file
    sess = _write_session(home, TURNS, EVENTS)
    _old_emission(sess, sink_a)

    _submit("go on", "p5")  # pins real turns (b.jsonl holds nothing): journal line n 1
    ctx = taghook.context("grok-cli", SID, CWD)
    assert [x["n"] for x in ctx.store().turns()] == [1]
    _write_session(home, TURNS + [_turn(5, 35, 0.08)], EVENTS + _span(30, 35))
    _stop(home, sink_a, monkeypatch)  # the record file holds Grok's numbers: Grok's turn 5

    assert [json.loads(x)["request_id"] for x in sink_a.read_text().splitlines()][-1] == \
        f"{SID}:t0005"
    view = _turns_view(sink_a)
    assert "not yet emitted" not in view
    row_5 = next(x for x in view.splitlines() if x.startswith("5  "))
    assert "$0.0800" in row_5
    assert not any(x.startswith("1  ") and "$0.0800" in x for x in view.splitlines())
    assert commands.journal_bindings(ctx) == {1: f"{SID}:t0005"}

    # the session goes on under Grok's numbers: nothing is left pending
    _submit("more", "p6")
    _write_session(home, TURNS + [_turn(5, 35, 0.08), _turn(6, 45, 0.16)],
                   EVENTS + _span(30, 35) + _span(40, 45))
    _stop(home, sink_a, monkeypatch)
    view = _turns_view(sink_a)
    assert "not yet emitted" not in view
    assert any(x.startswith("6  ") and "$0.1600" in x for x in view.splitlines())


def test_a_pin_the_record_file_agrees_with_closes_nothing(tmp_path, monkeypatch):
    home, sink = tmp_path / "grok-home", tmp_path / "a.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    for prompt, pid in (("one", "p1"), ("two", "p2")):
        _submit(prompt, pid)
    _write_session(home, [_turn(1, 5, 0.01), _turn(2, 15, 0.02)], _span(1, 5) + _span(10, 15))
    _stop(home, sink, monkeypatch)
    ctx = taghook.context("grok-cli", SID, CWD)
    assert commands.journal_line(ctx, 2)["n"] == 2
    assert commands.journal_bindings(ctx) == {1: f"{SID}:t0001", 2: f"{SID}:t0002"}
