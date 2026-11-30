"""Grok TUI: every turn record says its numbering space, and the record file alone decides it.

A session's turns are numbered either by real turns (``turn_index_space: "eager"``) or by
Grok's own ``turnNumber`` (``"grok-turn-number"``, a producer-defined space). Each turn
record carries its space, so a re-run that has lost the session state (cleared, or another
``ALR_EMIT_HOME``) reads the numbering back from the records and gives every recorded turn
the request id it already has. Hand-built sessions: synthetic ids, no real capture.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui
from alr_emit.sink import JsonlSink

SID = "33333333-aaaa-7000-8000-000000000001"
CWD = "/work"
CWD_DIR = "%2Fwork"
USD = 10**10  # costUsdTicks per USD
GROK_SPACE = "grok-turn-number"


def _ts(seconds: float) -> str:
    whole = int(seconds)
    return f"2026-10-20T10:{whole // 60:02d}:{whole % 60:02d}.{int((seconds - whole) * 1000):03d}Z"


class Session:
    """A Grok session directory grown one submit at a time, as Grok writes it."""

    def __init__(self, home: Path) -> None:
        self.dir = home / "sessions" / CWD_DIR / SID
        self.dir.mkdir(parents=True, exist_ok=True)
        self.turns: list[dict] = []
        self.events: list[dict] = []
        (self.dir / "summary.json").write_text(json.dumps({"session_kind": "primary"}))
        self._write()

    def _write(self) -> None:
        (self.dir / "usage.json").write_text(json.dumps({"session": {}, "turns": self.turns}))
        (self.dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.events))

    def add(self, usd: float | None) -> None:
        """One submit: a real turn costing ``usd``, or (None) a prompt a hook blocked."""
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
        self._write()


def _submit(prompt: str, pid: str) -> str | None:
    return taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": prompt, "promptId": pid})


def _stop(home: Path, sink: Path, monkeypatch) -> int:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"])


def _backfill(home: Path, sink: Path) -> int:
    return grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)])


def _lines(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def _total(sink: Path) -> float:
    """The resolved total (openalr SPEC 4): every record no other record supersedes."""
    lines = _lines(sink)
    superseded = {x["supersedes"] for x in lines if x.get("supersedes")}
    return round(sum(x["cost_usd"] or 0 for x in lines
                     if x["alr_id"] not in superseded
                     and x.get("parent_inclusion") != "included_in_parent"), 6)


def _forget_state(tmp_path: Path, monkeypatch) -> None:
    """A re-run that does not see the session state: another state root."""
    other = tmp_path / "other-state"
    other.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(other))
    assert not taghook.context("grok-cli", SID, CWD).store().state_path.exists()


def _rerun(how: str, home: Path, sink: Path, monkeypatch) -> None:
    if how == "backfill":
        assert _backfill(home, sink) == 0
    else:
        assert _stop(home, sink, monkeypatch) == 0


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "grok-home"


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a user a mode-000 file refuses")
@pytest.mark.parametrize("how", ["backfill", "stop"])
def test_a_failed_first_read_then_a_stateless_rerun_keeps_one_id_per_turn(
        home, tmp_path, monkeypatch, capsys, how):
    """A new session whose first submit cannot read the record file: the tag hook no longer
    reads it, the ids are Grok's turn numbers whatever the numbering, and a re-run without the
    state keeps them."""
    sink = tmp_path / "records.jsonl"
    sink.write_text("")
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = Session(home)

    sink.chmod(0)
    try:
        assert _submit("first", "p1") is None
    finally:
        sink.chmod(0o644)
    sess.add(0.01)
    assert _stop(home, sink, monkeypatch) == 0
    assert json.loads(_submit("/alr-tag add probe:z", "c1"))["decision"] == "block"
    sess.add(None)
    assert _submit("second", "p2") is None
    sess.add(0.02)
    assert _stop(home, sink, monkeypatch) == 0

    first = _lines(sink)
    assert [x["request_id"] for x in first] == [f"{SID}:t0001", f"{SID}:t0003"]
    assert [x["x_grok_turn_number"] for x in first] == [1, 3]
    assert _total(sink) == 0.03

    assert _backfill(home, sink) == 0  # the state kept: nothing new
    assert _lines(sink) == first

    _forget_state(tmp_path, monkeypatch)
    _rerun(how, home, sink, monkeypatch)
    assert [x["request_id"] for x in _lines(sink)] == [f"{SID}:t0001", f"{SID}:t0003"]
    assert _total(sink) == 0.03  # $0.05 when the re-run renumbered the session
    assert _lines(sink) == first  # no second request id for recorded work
    assert [x["turn_index_space"] for x in first] == ["eager", "eager"]
    assert [x["turn_index"] for x in first] == [1, 2]


def _old_emission(sess: Session, sink: Path) -> None:
    """What the emitter wrote before records said their numbering: Grok's ``turnNumber`` as
    ``request_id`` / ``turn_index``, no ``turn_index_space`` and no turn identity."""
    records = []
    for turn in sess.turns:
        record = grok_tui._turn_record(
            turn, {}, request_prefix=SID, session_id=SID, agent_id="t", harness_version=None,
            cost_basis=None, cwd=CWD)
        if record is None:
            continue
        record.pop("x_grok_turn_number", None)
        records.append(record)
    out = JsonlSink(sink)
    with out.locked():
        grok_tui.emit_records(records, out, out.last_records("grok-cli"))


def test_a_sink_written_before_records_said_their_space_stays_on_grok_numbers(
        home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    sess = Session(home)
    for usd in (0.01, None, 0.02, 0.04):
        sess.add(usd)
    _old_emission(sess, sink)
    assert all("turn_index_space" not in x for x in _lines(sink))
    assert _total(sink) == 0.07

    sess.add(0.08)
    assert _stop(home, sink, monkeypatch) == 0
    lines = _lines(sink)
    assert [x["request_id"] for x in lines] == [
        f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004", f"{SID}:t0005"]
    assert lines[-1]["turn_index_space"] == GROK_SPACE
    assert "x_turn_index_space" not in lines[-1]

    _forget_state(tmp_path, monkeypatch)
    assert _backfill(home, sink) == 0
    assert _lines(sink) == lines
    assert _total(sink) == 0.15


def test_a_fresh_session_is_eager_and_a_stateless_rerun_keeps_its_ids(
        home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = Session(home)
    for prompt, pid, usd in (("one", "p1", 0.01), ("/alr-tag add probe:x", "c1", None),
                             ("two", "p2", 0.02), ("three", "p3", 0.04)):
        _submit(prompt, pid)
        sess.add(usd)
    assert _stop(home, sink, monkeypatch) == 0
    first = _lines(sink)
    assert [x["request_id"] for x in first] == [f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004"]
    assert [x["turn_index"] for x in first] == [1, 2, 3]
    assert [x["turn_index_space"] for x in first] == ["eager"] * 3
    state = json.loads(taghook.context("grok-cli", SID, CWD).store().state_path.read_text())
    assert state[commands.NUMBERING_KEY] == commands.NUMBERING_REAL_TURNS

    _forget_state(tmp_path, monkeypatch)
    assert _backfill(home, sink) == 0
    assert _lines(sink) == first
    assert _total(sink) == 0.07


def test_a_subagent_record_has_no_turn_index_and_states_no_space(home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    sess = Session(home)
    sess.add(0.01)
    child = sess.dir.parent / "child-1"
    child.mkdir()
    (child / "summary.json").write_text(json.dumps({"session_kind": "subagent"}))
    (child / "usage.json").write_text(json.dumps({"session": {}, "turns": [
        {"turnNumber": 1, "endedAt": _ts(4), "modelCalls": 1, "inputTokens": 10,
         "outputTokens": 1, "totalTokens": 11, "costUsdTicks": USD // 1000}]}))
    (child / "events.jsonl").write_text(json.dumps({"ts": _ts(2), "type": "turn_started"}) + "\n")
    meta = sess.dir / "subagents" / "child-1"
    meta.mkdir(parents=True)
    (meta / "meta.json").write_text(json.dumps({"child_session_id": "child-1",
                                                "started_at": _ts(2), "status": "completed"}))
    assert _backfill(home, sink) == 0
    by_id = {x["request_id"]: x for x in _lines(sink)}
    assert by_id[f"{SID}:t0001"]["turn_index_space"] == "eager"
    kid = by_id[f"{SID}:sub:child-1:t0001"]
    assert "turn_index" not in kid and "turn_index_space" not in kid
