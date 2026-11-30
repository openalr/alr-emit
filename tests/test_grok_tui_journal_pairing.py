"""Grok TUI: the journal's submits are paired with ``usage.json`` turns by identity.

``events.jsonl`` has one ``turn_started`` .. ``turn_ended`` span per submit (a blocked or a
cancelled one included), so the k-th span is the k-th journalled submit; a ``usage.json``
turn is matched to its span by its end instant. A turn the user cancelled before Grok wrote
any usage entry for it leaves a span with no ``usage.json`` entry: it must not shift every
later turn onto the previous submit. A pairing the emitter could not make cleanly is kept
where a reader of the journal or the records can see it. Hand-built sessions: synthetic ids,
no real capture.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui

SID = "33333333-aaaa-7000-8000-000000000001"
CWD = "/work"
CWD_DIR = "%2Fwork"
USD = 10**10


def _ts(seconds: int) -> str:
    return f"2026-10-20T10:{seconds // 60:02d}:{seconds % 60:02d}.000Z"


def _turn(number: int, end: int, usd: float) -> dict:
    return {"turnNumber": number, "endedAt": _ts(end), "modelCalls": 1, "inputTokens": 100,
            "outputTokens": 10, "totalTokens": 110, "costUsdTicks": round(usd * USD),
            "primaryModelId": "grok-test"}


def _empty(number: int, end: int) -> dict:
    return {"turnNumber": number, "endedAt": _ts(end), "modelCalls": 0, "inputTokens": 0,
            "outputTokens": 0, "totalTokens": 0}


def _span(start: int, end: int, category: str | None = None) -> list[dict]:
    ended = {"ts": _ts(end), "type": "turn_ended",
             "outcome": "cancelled" if category else "completed"}
    if category:
        ended["cancellation_category"] = category
    return [{"ts": _ts(start), "type": "turn_started"}, ended]


def _session(home: Path, turns: list[dict], events: list[dict]) -> None:
    sess = home / "sessions" / CWD_DIR / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "usage.json").write_text(json.dumps({"session": {}, "turns": turns}), encoding="utf-8")
    (sess / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events),
                                       encoding="utf-8")
    (sess / "summary.json").write_text(json.dumps({"session_kind": "primary"}), encoding="utf-8")


def _submit(prompt: str, pid: str) -> str | None:
    return taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": prompt, "promptId": pid})


def _stop(home: Path, sink: Path, monkeypatch) -> int:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"])


def _records(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def _journal() -> dict[int, dict]:
    lines = taghook.context("grok-cli", SID, CWD).store().turns()
    return {x["n"]: x for x in lines if isinstance(x.get("n"), int)}  # the last line wins


def test_a_turn_cancelled_mid_session_with_no_usage_entry_shifts_no_later_turn(
        tmp_path, monkeypatch):
    home, sink = tmp_path / "grok-home", tmp_path / "sink.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))  # the file /alr-turns reads
    _submit("one", "p1")
    _submit("two", "p2")                      # cancelled mid-turn: Grok writes no usage entry
    _submit("/alr-tag add probe:z", "c1")     # a command between: blocked, an empty entry
    _submit("three", "p3")
    _session(home, [_turn(1, 5, 0.01), _empty(2, 32), _turn(3, 45, 0.02)],
             _span(1, 5) + _span(10, 12, "mid_turn_abort") + _span(30, 32, "hook_denied")
             + _span(40, 45))
    assert _stop(home, sink, monkeypatch) == 0

    recs = _records(sink)
    assert [r["request_id"] for r in recs] == [f"{SID}:t0001", f"{SID}:t0003"]
    third = recs[1]
    assert third["cost_usd"] == 0.02
    assert third["started_at"] == "2026-10-20T10:00:40+00:00"  # its own span, not another submit's
    assert third["tags"] == ["probe:z"]       # the third prompt's journal line
    journal = _journal()
    assert journal[2].get("cancelled") == "mid_turn_abort"   # closed, not left pending
    assert "not yet emitted" not in commands.run("/alr-turns", taghook.context(
        "grok-cli", SID, CWD)).text


def test_a_turn_entry_where_the_journal_has_a_command_is_flagged_on_its_record(
        tmp_path, monkeypatch, capsys):
    home, sink = tmp_path / "grok-home", tmp_path / "sink.jsonl"
    _submit("one", "p1")
    _submit("/alr-tag add probe:z", "c1")
    _submit("two", "p2")
    # Grok reports usage at the command's place: the journal and usage.json disagree
    _session(home, [_turn(1, 5, 0.01), _turn(2, 15, 0.02), _turn(3, 25, 0.04)],
             _span(1, 5) + _span(10, 15) + _span(20, 25))
    assert _stop(home, sink, monkeypatch) == 0

    recs = _records(sink)
    flagged = [r for r in recs if r.get("x_grok_pairing")]
    assert [r["x_grok_turn_number"] for r in flagged] == [2]
    assert "command" in flagged[0]["x_grok_pairing"]
    assert sum(r["cost_usd"] for r in recs) == 0.07
    # a second Stop restates nothing over the flag
    assert _stop(home, sink, monkeypatch) == 0
    assert _records(sink) == recs


def test_a_submit_that_completed_with_no_usage_entry_is_noted_in_the_journal(
        tmp_path, monkeypatch):
    home, sink = tmp_path / "grok-home", tmp_path / "sink.jsonl"
    _submit("one", "p1")
    _submit("two", "p2")
    _submit("three", "p3")
    _session(home, [_turn(1, 5, 0.01), _turn(2, 45, 0.02)],
             _span(1, 5) + _span(10, 12) + _span(40, 45))
    assert _stop(home, sink, monkeypatch) == 0
    assert [r["request_id"] for r in _records(sink)] == [f"{SID}:t0001", f"{SID}:t0002"]
    journal = _journal()
    assert "no usage.json entry" in journal[2].get("pairing", "")
    lines = len(taghook.context("grok-cli", SID, CWD).store().turns())
    assert _stop(home, sink, monkeypatch) == 0
    assert len(taghook.context("grok-cli", SID, CWD).store().turns()) == lines  # noted once
    view = commands.run("/alr-turns", taghook.context("grok-cli", SID, CWD)).text
    assert "no usage.json entry" in view


def test_alr_turns_shows_a_pairing_problem_kept_on_a_record(tmp_path, monkeypatch):
    home, sink = tmp_path / "grok-home", tmp_path / "sink.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))  # the file /alr-turns reads
    _submit("one", "p1")
    _submit("/alr-tag add probe:z", "c1")
    _submit("two", "p2")
    _session(home, [_turn(1, 5, 0.01), _turn(2, 15, 0.02), _turn(3, 25, 0.04)],
             _span(1, 5) + _span(10, 15) + _span(20, 25))
    assert _stop(home, sink, monkeypatch) == 0
    flagged = [r for r in _records(sink) if r.get("x_grok_pairing")]
    assert len(flagged) == 1
    view = commands.run("/alr-turns", taghook.context("grok-cli", SID, CWD)).text
    row = next(x for x in view.splitlines() if x.startswith(f"{flagged[0]['turn_index']}  "))
    assert "$0.0200" in row
    assert f"(pairing: {flagged[0]['x_grok_pairing']})" in row
