"""Grok TUI: the journal is joined to Grok's turns by identity, never by a number across
numberings.

After the session state is lost the tag hook starts a new journal at ``n`` 1 while the record
file already holds the session's earlier turns. A turn's tags, its eager marker and its
``/alr-turns`` row must come from that turn's own journal line, and a record must never be
paired with a journal line that merely has the same number. Hand-built sessions: synthetic
ids, no real capture.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import sys
from pathlib import Path

import pytest

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui

SID = "66666666-aaaa-7000-8000-000000000001"
CWD = "/work"
CWD_DIR = "%2Fwork"
USD = 10**10  # costUsdTicks per USD


def _ts(seconds: int) -> str:
    return f"2026-10-20T10:{seconds // 60:02d}:{seconds % 60:02d}.000Z"


class Session:
    """A Grok session directory grown one submit at a time, as Grok writes it."""

    def __init__(self, home: Path) -> None:
        self.dir = home / "sessions" / CWD_DIR / SID
        self.dir.mkdir(parents=True, exist_ok=True)
        self.turns: list[dict] = []
        self.events: list[dict] = []
        (self.dir / "summary.json").write_text(json.dumps({"session_kind": "primary"}))

    def add(self, usd: float | None) -> None:
        i = len(self.turns)
        start, end = 10 * i + 1, 10 * i + 5
        turn = {"turnNumber": i + 1, "endedAt": _ts(end), "modelCalls": 0, "inputTokens": 0,
                "outputTokens": 0, "cachedReadTokens": 0, "totalTokens": 0}
        ended = {"ts": _ts(end), "type": "turn_ended", "outcome": "completed"}
        if usd is None:
            ended.update(outcome="cancelled", cancellation_category="hook_denied")
        else:
            turn.update(modelCalls=1, inputTokens=100, outputTokens=10, totalTokens=110,
                        costUsdTicks=round(usd * USD), primaryModelId="grok-test")
        self.turns.append(turn)
        self.events += [{"ts": _ts(start), "type": "turn_started"}, ended]
        (self.dir / "usage.json").write_text(json.dumps({"session": {}, "turns": self.turns}))
        (self.dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.events))


def _submit(prompt: str, pid: str) -> str | None:
    return taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": prompt, "promptId": pid})


def _stop(home: Path, sink: Path, monkeypatch) -> None:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _current(sink: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for line in sink.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        out[record["request_id"]] = record
    return out


def _by_cost(sink: Path) -> dict[float, dict]:
    return {r["cost_usd"]: r for r in _current(sink).values()}


def _turns_view(sink: Path) -> list[str]:
    ctx = taghook.context("grok-cli", SID, CWD)
    records = list(_current(sink).values())
    return commands.run("/alr-turns 10", dataclasses.replace(ctx, records=records)).text.splitlines()


def _lose_state(tmp_path: Path, monkeypatch) -> None:
    other = tmp_path / "state-after-loss"
    other.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(other))


def _pre_loss(home: Path, sink: Path, monkeypatch) -> Session:
    """Real $0.01, ``/alr-tag add a:1``, real $0.02, a Stop after each real turn."""
    sess = Session(home)
    _submit("first", "p1")
    sess.add(0.01)
    _stop(home, sink, monkeypatch)
    _submit("/alr-tag add a:1", "c1")
    sess.add(None)
    _submit("second", "p2")
    sess.add(0.02)
    _stop(home, sink, monkeypatch)
    return sess


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a user a mode-000 file refuses")
def test_after_a_state_loss_each_turn_takes_its_own_journal_lines_tags(
        home, tmp_path, monkeypatch):
    """The state is lost and the next submit cannot read the record file; then tags change
    before each later turn. Every turn's record and ``/alr-turns`` row carry its own tags."""
    sink = tmp_path / "records.jsonl"
    sink.write_text("")
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = _pre_loss(home, sink, monkeypatch)
    _lose_state(tmp_path, monkeypatch)
    sink.chmod(0)
    try:
        _submit("third", "p3")
    finally:
        sink.chmod(0o644)
    sess.add(0.04)
    _stop(home, sink, monkeypatch)
    _submit("/alr-tag add b:2", "c2")
    sess.add(None)
    _submit("fourth", "p4")
    sess.add(0.08)
    _stop(home, sink, monkeypatch)

    by_cost = _by_cost(sink)
    assert by_cost[0.04].get("tags") is None
    assert by_cost[0.08]["tags"] == ["b:2"]
    view = _turns_view(sink)
    row_04 = next(x for x in view if "$0.0400" in x)
    row_08 = next(x for x in view if "$0.0800" in x)
    assert "b:2" not in row_04  # the $0.04 turn started before b:2 was set
    assert row_08.endswith("b:2")
    assert "not yet emitted" not in "\n".join(view)


def test_alr_turns_never_pairs_a_record_with_a_journal_line_by_number(
        home, tmp_path, monkeypatch):
    """After the state loss the new journal's line 1 is a turn not yet emitted; the record
    file's turn 1 is the session's first turn. They are two rows, never one."""
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    _pre_loss(home, sink, monkeypatch)
    _lose_state(tmp_path, monkeypatch)
    assert json.loads(_submit("/alr-tag add z:9", "c3"))["decision"] == "block"
    _submit("third", "p3")  # journal line n 1, not yet in usage.json

    view = _turns_view(sink)
    first = [x for x in view if "$0.0100" in x]
    assert len(first) == 1 and "z:9" not in first[0]  # its own tags, not line 1's
    assert any("(not yet emitted)" in x and "z:9" in x for x in view)


def test_a_turn_the_new_journal_does_not_hold_states_the_eager_space_and_keeps_its_index(
        home, tmp_path, monkeypatch):
    """A turn the new journal does not hold (it started before the loss, and is written only
    after it) takes the tags in force at emission; like every turn record it states its
    numbering space, ``turn_index_space`` (``"eager"``: real turns)."""
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = Session(home)
    _submit("first", "p1")
    sess.add(0.01)
    _stop(home, sink, monkeypatch)
    _submit("/alr-tag add a:1", "c1")
    sess.add(None)
    _submit("second", "p2")  # its Stop is missed
    sess.add(0.02)
    _lose_state(tmp_path, monkeypatch)
    _submit("third", "p3")  # journal line n 1 of the new journal
    sess.add(0.04)
    _stop(home, sink, monkeypatch)

    by_cost = _by_cost(sink)
    assert by_cost[0.02]["turn_index_space"] == "eager"  # no line of this journal is its own
    assert by_cost[0.04]["turn_index_space"] == "eager"
    assert [by_cost[c]["turn_index"] for c in (0.01, 0.02, 0.04)] == [1, 2, 3]
    ctx = taghook.context("grok-cli", SID, CWD)
    assert commands.journal_bindings(ctx) == {1: by_cost[0.04]["request_id"]}


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "grok-home"
