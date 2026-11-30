"""Grok TUI: an own turn whose ``usage.json`` entry is read before its ``events.jsonl``
``turn_started`` (Grok writes usage first, so a hook can see it in between).

What this pins is the CURRENT behaviour: the turn is booked once, with the right cost and
tokens but no timing (``started_at``, ``wall_ms`` and ``tool_call_count`` are null), and a
later pass that can see its ``turn_started`` does not restate it, because a restatement
is for changed figures and timing is not one of them. Whether the timing should be
restated (a superseding record, which takes the turn's one restatement and a new
``alr_id``) is a design choice not made here. Hand-built session: synthetic ids.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from alr_emit.adapters import grok_tui

SID = "77777777-bbbb-7000-8000-000000000002"
CWD = "/work"
USD = 10**10  # costUsdTicks per USD


def _ts(seconds: int) -> str:
    return f"2026-10-20T10:{seconds // 60:02d}:{seconds % 60:02d}.000Z"


def _turn(number: int, end: int, usd: float) -> dict:
    return {"turnNumber": number, "endedAt": _ts(end), "modelCalls": 1, "inputTokens": 100,
            "outputTokens": 10, "cachedReadTokens": 0, "totalTokens": 110,
            "costUsdTicks": round(usd * USD), "primaryModelId": "grok-test"}


def _span(start: int, end: int, tools: int = 0) -> list[dict]:
    return ([{"ts": _ts(start), "type": "turn_started"}]
            + [{"ts": _ts(start + 1), "type": "tool_started"}] * tools
            + [{"ts": _ts(end), "type": "turn_ended", "outcome": "completed"}])


def _write(sess: Path, turns: list[dict], events: list[dict]) -> None:
    (sess / "usage.json").write_text(json.dumps({"session": {}, "turns": turns}))
    (sess / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


def _stop(home: Path, sink: Path, monkeypatch) -> None:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _of(sink: Path, rid: str) -> list[dict]:
    lines = [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]
    return [x for x in lines if x["request_id"] == rid]


def test_a_turn_read_before_its_turn_started_books_once_with_null_timing(tmp_path, monkeypatch):
    home = tmp_path / "grok-home"
    sess = home / "sessions" / "%2Fwork" / SID
    sess.mkdir(parents=True)
    (sess / "summary.json").write_text(json.dumps({"session_kind": "primary"}))
    sink = tmp_path / "records.jsonl"
    first, second = _turn(1, 5, 0.25), _turn(2, 15, 0.5)

    # turn 2's usage is on disk, its events.jsonl span is not yet
    _write(sess, [first, second], _span(1, 5))
    _stop(home, sink, monkeypatch)
    (booked,) = _of(sink, f"{SID}:t0002")
    assert booked["cost_usd"] == 0.5 and booked["tokens"]["input"] == 100
    assert booked.get("started_at") is None and booked.get("wall_ms") is None
    assert booked.get("tool_call_count") is None
    assert booked["attempt"] == 1

    # the span lands; the next pass sees it and leaves the record as it is
    _write(sess, [first, second], _span(1, 5) + _span(11, 15, tools=2))
    _stop(home, sink, monkeypatch)
    assert _of(sink, f"{SID}:t0002") == [booked]
    fresh = {r["request_id"]: r for r in grok_tui.session_records(sess, agent_id="t")}
    assert fresh[f"{SID}:t0002"]["wall_ms"] == 4000      # what a restatement would say
    assert fresh[f"{SID}:t0002"]["tool_call_count"] == 2
    (one,) = _of(sink, f"{SID}:t0001")
    assert one["wall_ms"] == 4000 and one["cost_usd"] == 0.25
