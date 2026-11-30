"""Grok TUI: a cancelled turn is closed, a subagent names the turn that spawned it and is
written when it finishes (hand-built sessions: synthetic ids, no real capture).
"""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from reserved_key_support import (
    assert_one_value_per_reserved_key,
    assert_shipped_schemas_accept,
    journal_two_values,
)

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui

SID = "11111111-aaaa-7000-8000-000000000001"
CHILD = "11111111-bbbb-7000-8000-000000000002"
CWD = "/work"
CWD_DIR = "%2Fwork"
T0 = "2026-10-20T10:00:00"


def _ts(seconds: float) -> str:
    whole = int(seconds)
    return f"2026-10-20T10:{whole // 60:02d}:{whole % 60:02d}.{int((seconds - whole) * 1000):03d}Z"


def _turn(number: int, end: float, *, calls: int = 1, ticks: int | None = 10**8) -> dict:
    base = {"turnNumber": number, "endedAt": _ts(end), "modelCalls": calls, "turnCount": 1,
            "inputTokens": 0, "outputTokens": 0, "cachedReadTokens": 0, "cacheCreationTokens": 0,
            "reasoningTokens": 0, "totalTokens": 0}
    if calls:
        base.update(inputTokens=100, outputTokens=10, totalTokens=110, costUsdTicks=ticks,
                    primaryModelId="grok-test", modelUsage={"grok-test": {}})
    return base


def _events(*spans: tuple[float, float, str | None, str | None]) -> list[dict]:
    out: list[dict] = []
    for start, end, outcome, category in spans:
        out.append({"ts": _ts(start), "type": "turn_started"})
        ended = {"ts": _ts(end), "type": "turn_ended", "outcome": outcome or "completed"}
        if category:
            ended["cancellation_category"] = category
        out.append(ended)
    return out


def _write_session(home: Path, sid: str, turns: list[dict], events: list[dict],
                   *, subagent: bool = False) -> Path:
    sess = home / "sessions" / CWD_DIR / sid
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "usage.json").write_text(json.dumps({"session": {}, "turns": turns}), encoding="utf-8")
    # A stream that pairs no turn still holds the session's first turn_started, as Grok writes
    # it (with none, the emitter holds every turn: it cannot rule out a copied one).
    events = events or [{"ts": _ts(0), "type": "turn_started"}]
    (sess / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    summary = {"session_kind": "subagent"} if subagent else {"session_kind": "primary"}
    (sess / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return sess


def _register_child(parent_sess: Path, child: str, started: float, status: str = "completed") -> None:
    meta = parent_sess / "subagents" / child
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "meta.json").write_text(json.dumps({
        "child_session_id": child, "parent_session_id": parent_sess.name,
        "started_at": _ts(started), "status": status}), encoding="utf-8")


def _submit(prompt_id: str, prompt: str = "do the thing", sid: str = SID) -> None:
    out = taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": sid, "cwd": CWD,
        "prompt": prompt, "promptId": prompt_id})
    assert out is None


def _hook(event: dict, home: Path, sink: Path, monkeypatch) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"])


def _stop(home, sink, monkeypatch, sid: str = SID) -> int:
    return _hook({"hook_event_name": "Stop", "session_id": sid, "cwd": CWD}, home, sink, monkeypatch)


def _records(sink: Path) -> dict[str, dict]:
    if not sink.exists():
        return {}
    out: dict[str, dict] = {}
    for line in sink.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        out[record["request_id"]] = record  # the current record per request
    return out


def _view(command: str, sink: Path) -> str:
    parsed = commands.recognize(command)
    return taghook.answer("grok-cli", SID, parsed, cwd=CWD, records=list(_records(sink).values()))


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "grok-home"


@pytest.fixture
def sink(tmp_path) -> Path:
    return tmp_path / "sink.jsonl"


# ------------------------------------------------------------ a cancelled turn

def test_a_cancelled_turn_with_no_usage_is_closed_not_left_pending(home, sink, monkeypatch):
    _submit("p1")
    _submit("p2")  # the user cancelled this turn mid-way: Grok reported no usage for it
    _write_session(home, SID, [_turn(1, 5), _turn(2, 9, calls=0)],
                   _events((1, 5, None, None), (6, 9, "cancelled", "mid_turn_abort")))
    assert _stop(home, sink, monkeypatch) == 0
    assert set(_records(sink)) == {f"{SID}:t0001"}  # no cost-less record for the cancelled turn
    turns = _view("/alr-turns", sink)
    row = next(line for line in turns.splitlines() if line.startswith("2  "))
    assert "cancelled" in row and "not yet emitted" not in turns
    # the status names an open turn as ", <n> open"; the text also quotes file paths,
    # which may hold "open" (pytest-xdist's popen-gw0 temp dirs), so only that form counts
    status = _view("/alr-ctl status", sink)
    assert "last turn 1 emitted" in status and not re.search(r"\d+ open\b", status), status


def test_a_cancelled_turn_with_no_usage_entry_at_all_is_closed_too(home, sink, monkeypatch):
    _submit("p1")
    _submit("p2")
    _write_session(home, SID, [_turn(1, 5)],
                   _events((1, 5, None, None), (6, 9, "cancelled", "mid_turn_abort")))
    assert _stop(home, sink, monkeypatch) == 0
    assert set(_records(sink)) == {f"{SID}:t0001"}
    turns = _view("/alr-turns", sink)
    assert "cancelled" in next(line for line in turns.splitlines() if line.startswith("2  "))
    assert "not yet emitted" not in turns


def test_a_turn_not_yet_emitted_is_still_pending(home, sink, monkeypatch):
    """Only a turn the stream shows cancelled is closed; a lagging one stays open."""
    _submit("p1")
    _submit("p2")
    _write_session(home, SID, [_turn(1, 5)], _events((1, 5, None, None), (6, 9, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    assert "(not yet emitted)" in _view("/alr-turns", sink)


def test_a_cancelled_turn_that_reported_usage_is_closed_and_its_spend_kept(home, sink, monkeypatch):
    """No record of its own while a next turn may carry its usage; with none by the session
    end it is booked ``interrupted``, with no turn index (test_grok_tui_cancel_index)."""
    _submit("p1")
    _write_session(home, SID, [_turn(1, 5)], _events((1, 5, "cancelled", "mid_turn_abort")))
    assert _stop(home, sink, monkeypatch) == 0
    assert set(_records(sink)) == set()
    assert "cancelled" in _view("/alr-turns", sink)
    _hook({"hook_event_name": "SessionEnd", "session_id": SID, "cwd": CWD}, home, sink,
          monkeypatch)
    rec = _records(sink)[f"{SID}:t0001"]
    assert rec["outcome"] == "interrupted" and "turn_index" not in rec


# ------------------------------------------------------------ the spawning turn

CHILD_RID = f"{SID}:sub:{CHILD}:t0001"


def _spawn_hook() -> None:
    assert taghook.grok_response({
        "hook_event_name": "SubagentStart", "sessionId": SID, "subagentId": CHILD, "cwd": CWD}) is None


def _parent_with_child(home: Path, *, events: list[dict] | None) -> Path:
    """Two parent turns (2-12 s and 20-30 s); the child ran 22-25 s, inside turn 2."""
    parent = _write_session(home, SID, [_turn(1, 12), _turn(2, 30)], events or [])
    _write_session(home, CHILD, [_turn(1, 25)], [], subagent=True)
    _register_child(parent, CHILD, 22)
    return parent


def test_the_child_names_the_turn_the_spawn_hook_fired_in(home, sink, monkeypatch):
    """No measured window (the stream does not pair): the SubagentStart hook still saw turn 2."""
    _submit("p1")
    _submit("p2")
    _spawn_hook()
    _parent_with_child(home, events=None)
    assert _hook({"hook_event_name": "SessionEnd", "session_id": SID, "cwd": CWD}, home, sink,
                 monkeypatch) == 0
    child = _records(sink)[CHILD_RID]
    assert child["parent_request_id"] == f"{SID}:t0002" != SID
    assert child["parent_inclusion"] == "included_in_parent"
    assert child["parent_request_id"] in _records(sink)  # it points at a record that exists


def test_the_child_names_the_turn_that_ended_after_it_started_without_any_hook(home, sink, monkeypatch):
    _parent_with_child(home, events=None)
    assert _hook({"hook_event_name": "SessionEnd", "session_id": SID, "cwd": CWD}, home, sink,
                 monkeypatch) == 0
    assert _records(sink)[CHILD_RID]["parent_request_id"] == f"{SID}:t0002"


def test_a_measured_window_wins_over_the_hook(home, sink, monkeypatch):
    _submit("p1")
    _submit("p2")
    _submit("p3")  # the hook's note is stale (turn 3): the measured window says turn 2
    _spawn_hook()
    _parent_with_child(home, events=_events((2, 12, None, None), (20, 30, None, None)))
    assert _hook({"hook_event_name": "SessionEnd", "session_id": SID, "cwd": CWD}, home, sink,
                 monkeypatch) == 0
    assert _records(sink)[CHILD_RID]["parent_request_id"] == f"{SID}:t0002"


# ------------------------------------------------------------ subagent timing

def _stop_event(child: str = CHILD, **extra) -> dict:
    return {"hook_event_name": "SubagentStop", "session_id": child, "subagentId": child,
            "subagentType": "general-purpose", "cwd": CWD, **extra}


_JOURNAL_FALLBACK = "the journal has a command there"  # the note of the inference fallback
_BLOCKED = _turn(2, 14, calls=0)  # the /alr-tag command's own entry (Grok's turnNumber 2)


def _tagged_parent_in_turn_two(home: Path) -> Path:
    """Turn 1 done; turn 2 (tagged) in progress and has spawned the child, which is still 'running' on disk."""
    _submit("p1")
    assert json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": SID, "cwd": CWD,
        "prompt": "/alr-tag add probe:e6", "promptId": "c1"}))["decision"] == "block"
    _submit("p2")
    _spawn_hook()
    # Grok keeps an empty turns[] entry for the blocked command; real turn 2 is not in it yet
    parent = _write_session(home, SID, [_turn(1, 12), _BLOCKED], [])
    _write_session(home, CHILD, [_turn(1, 25)], [], subagent=True)
    _register_child(parent, CHILD, 22, status="running")
    return parent


def test_a_subagent_is_written_when_it_stops_with_its_parents_tags(home, sink, monkeypatch,
                                                                   capsys):
    parent = _tagged_parent_in_turn_two(home)
    assert _hook(_stop_event(), home, sink, monkeypatch) == 0
    records = _records(sink)
    assert set(records) == {CHILD_RID}  # the parent's turns wait for its own Stop
    child = records[CHILD_RID]
    assert child["tags"] == ["probe:e6"]
    # the parent turn in progress has no entry yet: it will be Grok's turn 3
    assert child["parent_request_id"] == f"{SID}:t0003"
    assert child["parent_inclusion"] == "included_in_parent"
    assert not child.get("cost_is_partial")  # it stopped: the hook says it is finished

    # the parent's turn 2 ends and Stop arrives: its records are written, the child is not restated
    _write_session(home, SID, [_turn(1, 12), _BLOCKED, _turn(3, 30)], [])
    _register_child(parent, CHILD, 22, status="completed")
    assert _stop(home, sink, monkeypatch) == 0
    assert set(_records(sink)) == {f"{SID}:t0001", f"{SID}:t0003", CHILD_RID}
    assert _records(sink)[f"{SID}:t0003"]["turn_index"] == 2
    lines = [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]
    assert [x["attempt"] for x in lines if x["request_id"] == CHILD_RID] == [1]
    assert _JOURNAL_FALLBACK not in capsys.readouterr().err  # the journal path, not the fallback


def test_without_a_subagent_stop_the_parents_next_stop_writes_the_child(home, sink, monkeypatch,
                                                                        capsys):
    parent = _tagged_parent_in_turn_two(home)
    _write_session(home, SID, [_turn(1, 12), _BLOCKED, _turn(3, 30)], [])
    _register_child(parent, CHILD, 22, status="completed")
    assert _stop(home, sink, monkeypatch) == 0  # a Stop, not a SessionEnd
    child = _records(sink)[CHILD_RID]
    assert child["tags"] == ["probe:e6"] and child["parent_request_id"] == f"{SID}:t0003"
    assert _JOURNAL_FALLBACK not in capsys.readouterr().err


@needs_real_captures
def test_turns_journalled_with_two_values_of_a_reserved_key_are_emitted_with_the_later(
        home, sink, monkeypatch, capsys):
    """Journal lines from an older release hold two ``project:`` values: a child with no
    state of its own (it takes its parent turn's journal line) and the parent's own turns
    carry the later one (SPEC 2.3), and the shipped schemas accept every record."""
    journal_two_values(monkeypatch)
    payload = json.loads((REAL_PAYLOADS / "session-end-subagent.json").read_text(encoding="utf-8"))
    child = payload["session_id"]
    _submit("p1")
    assert json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": SID, "cwd": CWD,
        "prompt": "/alr-tag add probe:e6", "promptId": "c1"}))["decision"] == "block"
    _submit("p2")
    parent = _write_session(home, SID, [_turn(1, 12), _BLOCKED, _turn(3, 30)], [])
    _write_session(home, child, [_turn(1, 25)], [], subagent=True)
    _register_child(parent, child, 22, status="running")
    assert _hook(payload, home, sink, monkeypatch) == 0           # the child, from the journal
    child_rid = f"{SID}:sub:{child}:t0001"
    assert _records(sink)[child_rid]["tags"] == ["probe:e6", "project:beta"]
    assert _stop(home, sink, monkeypatch) == 0                    # the parent's own turns
    records = _records(sink)
    assert records[f"{SID}:t0001"]["tags"] == ["project:beta"]
    assert records[f"{SID}:t0003"]["tags"] == ["probe:e6", "project:beta"]
    for record in records.values():
        assert_one_value_per_reserved_key(record)
    assert_shipped_schemas_accept(
        json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines() if x.strip())
    assert "project: holds one value; 'project:beta' replaces 'project:alpha'" in capsys.readouterr().err


def test_a_subagent_stop_with_no_registered_parent_writes_nothing(home, sink, monkeypatch, capsys):
    _write_session(home, CHILD, [_turn(1, 25)], [], subagent=True)
    assert _hook(_stop_event(), home, sink, monkeypatch) == 0
    assert _records(sink) == {}
    assert "no parent session" in capsys.readouterr().err


def test_a_child_written_complete_at_its_stop_is_not_restated_partial_when_meta_lags(
        home, sink, monkeypatch, capsys):
    parent = _tagged_parent_in_turn_two(home)  # meta.json says 'running'
    assert _hook(_stop_event(), home, sink, monkeypatch) == 0  # SubagentStop: complete
    # the parent's Stop arrives while meta.json still says 'running'
    _write_session(home, SID, [_turn(1, 12), _BLOCKED, _turn(3, 30)], [])
    assert _stop(home, sink, monkeypatch) == 0
    # meta.json catches up; a later Stop
    _register_child(parent, CHILD, 22, status="completed")
    assert _stop(home, sink, monkeypatch) == 0
    lines = [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]
    child = [x for x in lines if x["request_id"] == CHILD_RID]
    assert [x["attempt"] for x in child] == [1]
    assert not child[0].get("cost_is_partial")
    assert _JOURNAL_FALLBACK not in capsys.readouterr().err


REAL_PAYLOADS = Path(__file__).resolve().parents[1] / "fixtures" / "grok-tui" / "real-1.0.50" / "hook-payloads"


@needs_real_captures
def test_the_childs_own_session_end_writes_it_and_a_later_subagent_stop_adds_nothing(
        home, sink, monkeypatch):
    """Grok 1.0.50's real payload: SessionEnd in the child's session, with its subagentType."""
    payload = json.loads((REAL_PAYLOADS / "session-end-subagent.json").read_text(encoding="utf-8"))
    child = payload["session_id"]
    _submit("p1")
    parent = _write_session(home, SID, [_turn(1, 30)], [])
    _write_session(home, child, [_turn(1, 25)], [], subagent=True)
    _register_child(parent, child, 22, status="running")  # meta.json not caught up yet

    assert _hook(payload, home, sink, monkeypatch) == 0
    rid = f"{SID}:sub:{child}:t0001"
    records = _records(sink)
    assert set(records) == {rid}  # the parent's own turn waits for its Stop
    assert records[rid]["parent_request_id"] == f"{SID}:t0001"
    assert not records[rid].get("cost_is_partial")

    assert _hook(_stop_event(child), home, sink, monkeypatch) == 0  # SubagentStop as well
    lines = [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]
    assert [x["request_id"] for x in lines] == [rid]


# ------------------------------------------------------------ the journal gives tags, not the index

def test_a_failed_turn_with_no_end_keeps_the_journals_tags_and_is_noted(home, sink, monkeypatch,
                                                                        capsys):
    """A real prompt that failed with no model call and no turn_ended looks like a blocked
    command. The journal's line for the next real prompt still gives that turn its tags; its
    index counts the real turns Grok recorded (the failed one wrote no record)."""
    _submit("p1")
    _submit("p2")  # fails: no call, no turn_ended
    assert json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": SID, "cwd": CWD,
        "prompt": "/alr-tag add probe:z", "promptId": "c1"}))["decision"] == "block"
    _submit("p3")
    events = (_events((1, 5, None, None))
              + [{"ts": _ts(6), "type": "turn_started"}]  # p2: never ended
              + _events((8, 9, "cancelled", "hook_denied"), (10, 15, None, None)))
    _write_session(home, SID, [_turn(1, 5), _turn(2, 7, calls=0), _turn(3, 9, calls=0),
                               _turn(4, 15)], events)
    assert _stop(home, sink, monkeypatch) == 0
    records = _records(sink)
    assert set(records) == {f"{SID}:t0001", f"{SID}:t0004"}
    third = records[f"{SID}:t0004"]
    assert third["turn_index"] == 2 and third["tags"] == ["probe:z"]
    assert "journalled it as turn 2" in capsys.readouterr().err
