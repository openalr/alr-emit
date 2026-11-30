"""Grok TUI: a session recorded under Grok's own ``turnNumber`` keeps that numbering.

The emitter numbers a NEW session's real turns 1..n (a command takes no number). A session
the sink or the turn journal already holds under Grok's ``turnNumber`` ids (written before
that scheme) must keep them: renumbering it would add a second request id for work already
recorded, and restate one turn's record with another turn's figures. Hand-built sessions:
synthetic ids, no real capture.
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

SID = "22222222-aaaa-7000-8000-000000000001"
CWD = "/work"
CWD_DIR = "%2Fwork"
USD = 10**10  # costUsdTicks per USD
TURN_KEY = "x_grok_turn_number"  # a record's Grok turn identity


def _ts(seconds: float) -> str:
    whole = int(seconds)
    return f"2026-10-20T10:{whole // 60:02d}:{whole % 60:02d}.{int((seconds - whole) * 1000):03d}Z"


def _turn(number: int, end: float, usd: float | None) -> dict:
    turn = {"turnNumber": number, "endedAt": _ts(end), "modelCalls": 0, "turnCount": 1,
            "inputTokens": 0, "outputTokens": 0, "cachedReadTokens": 0,
            "cacheCreationTokens": 0, "reasoningTokens": 0, "totalTokens": 0}
    if usd is not None:
        turn.update(modelCalls=1, inputTokens=100, outputTokens=10, totalTokens=110,
                    costUsdTicks=round(usd * USD), primaryModelId="grok-test",
                    modelUsage={"grok-test": {}})
    return turn


def _span(start: float, end: float, category: str | None = None) -> list[dict]:
    ended = {"ts": _ts(end), "type": "turn_ended",
             "outcome": "cancelled" if category else "completed"}
    if category:
        ended["cancellation_category"] = category
    return [{"ts": _ts(start), "type": "turn_started"}, ended]


# real $0.01, a blocked /alr-tag command, real $0.02, real $0.04: $0.07 of work
TURNS = [_turn(1, 5, 0.01), _turn(2, 7, None), _turn(3, 15, 0.02), _turn(4, 25, 0.04)]
EVENTS = _span(1, 5) + _span(6, 7, "hook_denied") + _span(10, 15) + _span(20, 25)


def _write_session(home: Path, turns: list[dict], events: list[dict]) -> Path:
    sess = home / "sessions" / CWD_DIR / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "usage.json").write_text(json.dumps({"session": {}, "turns": turns}), encoding="utf-8")
    (sess / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events),
                                       encoding="utf-8")
    (sess / "summary.json").write_text(json.dumps({"session_kind": "primary"}), encoding="utf-8")
    return sess


def _old_emission(sess: Path, sink: Path, *, journal: bool) -> None:
    """What the emitter wrote before the real-turn numbering: one record per turn with
    activity, ``request_id`` / ``turn_index`` = Grok's ``turnNumber``, and no turn identity."""
    usage = json.loads((sess / "usage.json").read_text(encoding="utf-8"))
    records = []
    for turn in usage["turns"]:
        number = turn["turnNumber"]
        stamp = (taghook.turn_stamp("grok-cli", SID, number, cwd=CWD) if journal
                 else taghook.TurnStamp(None, False, "emit"))
        record = grok_tui._turn_record(
            turn, {}, request_prefix=SID, session_id=SID, agent_id="t", harness_version=None,
            cost_basis=None, tags=stamp.tags, cwd=CWD)
        if record is None:
            continue
        record.pop(TURN_KEY, None)
        taghook.apply_stamp(record, stamp)
        records.append(record)
    out = JsonlSink(sink)
    with out.locked():
        grok_tui.emit_records(records, out, out.last_records("grok-cli"))


def _old_hook_journal() -> None:
    """The tag hook's journal before the real-turn numbering: every submit, a blocked
    command included, took Grok's next ``turnNumber``."""
    ctx = taghook.context("grok-cli", SID, CWD)
    commands.turn_start(ctx, None, "p1")                                   # turn 1
    commands.run("/alr-tag add probe:x", ctx, current_turn=2)              # consumed 2
    commands.turn_start(ctx, None, "p2")                                   # turn 3
    commands.turn_start(ctx, None, "p3")                                   # turn 4


def _lines(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def _total(sink: Path) -> float:
    """The resolved total (openalr SPEC 4): every record no other record supersedes."""
    lines = _lines(sink)
    superseded = {x["supersedes"] for x in lines if x.get("supersedes")}
    return round(sum(x["cost_usd"] or 0 for x in lines
                     if x["alr_id"] not in superseded
                     and x.get("parent_inclusion") != "included_in_parent"), 6)


def _stop(home: Path, sink: Path, monkeypatch) -> int:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"])


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "grok-home"


@pytest.fixture
def sink(tmp_path) -> Path:
    return tmp_path / "sink.jsonl"


def test_a_backfill_over_an_old_sink_adds_nothing_and_keeps_the_total(home, sink, capsys):
    sess = _write_session(home, TURNS, EVENTS)
    _old_emission(sess, sink, journal=False)
    before = _lines(sink)
    assert [x["request_id"] for x in before] == [f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004"]
    assert _total(sink) == 0.07

    argv = ["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]
    assert grok_tui.main(argv) == 0
    assert _total(sink) == 0.07  # $0.11 when the old session was renumbered
    after = _lines(sink)
    assert {x["request_id"] for x in after} == {x["request_id"] for x in before}  # no new id
    assert not [x for x in after if x.get("supersedes")]  # nothing restated onto another turn


def test_one_stop_on_a_session_the_old_hook_journalled_keeps_its_numbering(home, sink, monkeypatch):
    _old_hook_journal()
    sess = _write_session(home, TURNS, EVENTS)
    _old_emission(sess, sink, journal=True)
    assert _total(sink) == 0.07

    # the session goes on after the upgrade: one more real turn ($0.08), journalled by the new hook
    assert taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": "go on", "promptId": "p4"}) is None
    _write_session(home, TURNS + [_turn(5, 35, 0.08)], EVENTS + _span(30, 35))
    assert _stop(home, sink, monkeypatch) == 0

    assert _total(sink) == 0.15  # $0.07 + $0.08; renumbering the old session double-counted
    lines = _lines(sink)
    assert [x["request_id"] for x in lines] == [
        f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004", f"{SID}:t0005"]
    assert not [x for x in lines if x.get("supersedes")]
    new = lines[-1]
    assert new["turn_index"] == 5 and new["tags"] == ["probe:x"]
    assert new[TURN_KEY] == 5


def test_a_command_in_a_session_kept_on_grok_numbers_still_consumes_its_number(home, sink):
    _old_hook_journal()
    reply = taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                   "cwd": CWD, "prompt": "/alr-tag add probe:y",
                                   "promptId": "c2"})
    assert json.loads(reply)["decision"] == "block"
    assert taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": "go on", "promptId": "p4"}) is None
    journal = [x["n"] for x in taghook.context("grok-cli", SID, CWD).store().turns()]
    assert journal == [1, 3, 4, 6]  # the command took Grok's turnNumber 5, as before


def test_a_new_session_is_numbered_by_real_turns_and_stays_so(home, sink):
    _write_session(home, TURNS, EVENTS)
    argv = ["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]
    assert grok_tui.main(argv) == 0
    first = _lines(sink)
    assert [x["request_id"] for x in first] == [f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004"]
    assert [x[TURN_KEY] for x in first] == [1, 3, 4]
    assert [x["turn_index"] for x in first] == [1, 2, 3]
    assert grok_tui.main(argv) == 0
    assert _lines(sink) == first  # a re-run reads its own records as real-turn numbered
    assert _total(sink) == 0.07


def test_a_new_session_journalled_by_the_hook_is_pinned_to_real_turns(home, sink, monkeypatch):
    for prompt, pid in (("one", "p1"), ("/alr-tag add probe:x", "c1"), ("two", "p2"),
                        ("three", "p3")):
        taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                               "cwd": CWD, "prompt": prompt, "promptId": pid})
    _write_session(home, TURNS, EVENTS)
    assert _stop(home, sink, monkeypatch) == 0
    lines = _lines(sink)
    assert [x["request_id"] for x in lines] == [f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004"]
    assert [x["turn_index"] for x in lines] == [1, 2, 3]
    assert [x.get("tags") for x in lines] == [None, ["probe:x"], ["probe:x"]]


def test_a_restatement_never_supersedes_a_different_turn(home, sink, capsys):
    """The guard under the numbering: same request id, different work, no ``supersedes``."""
    sess = _write_session(home, TURNS, EVENTS)
    _old_emission(sess, sink, journal=False)  # t0003 is Grok turn 3 ($0.02)
    other = grok_tui._turn_record(
        TURNS[3], {}, request_prefix=SID, session_id=SID, agent_id="t", harness_version=None,
        cost_basis=None, cwd=CWD, request_id=f"{SID}:t0003")  # Grok turn 4 ($0.04) as t0003
    out = JsonlSink(sink)
    with out.locked():
        assert grok_tui.emit_records([other], out, out.last_records("grok-cli")) == 0
    assert not [x for x in _lines(sink) if x.get("supersedes")]
    assert "different turn" in capsys.readouterr().err
    assert _total(sink) == 0.07


def _assert_one_id_per_turn_and_the_total(sink: Path, err: str) -> None:
    lines = _lines(sink)
    current = {}
    for x in lines:
        current[x["request_id"]] = x
    turns = [x.get(TURN_KEY) or grok_tui._number_of(x["request_id"]) for x in current.values()]
    assert sorted(turns) == [1, 3, 4, 5]  # every recorded turn once: no second request id
    assert len(set(turns)) == len(turns)
    assert not [x for x in lines if x.get("supersedes")]
    assert "different turn" not in err  # no new turn's record refused
    assert _total(sink) == 0.15  # $0.07 + $0.08


def test_the_emitters_own_record_file_decides_when_the_tag_hook_reads_another(
        home, tmp_path, monkeypatch, capsys):
    """The Stop hook writes to ``--sink A``; the tag hook resolves ``$ALR_EMIT_SINK`` = B,
    sees no old record there and pins real turns. The emitter's own file wins."""
    sink_a = tmp_path / "a.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "b.jsonl"))
    sess = _write_session(home, TURNS, EVENTS)
    _old_emission(sess, sink_a, journal=False)
    assert _total(sink_a) == 0.07

    assert taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": "go on", "promptId": "p5"}) is None
    _write_session(home, TURNS + [_turn(5, 35, 0.08)], EVENTS + _span(30, 35))
    assert _stop(home, sink_a, monkeypatch) == 0

    _assert_one_id_per_turn_and_the_total(sink_a, capsys.readouterr().err)
    assert [x["request_id"] for x in _lines(sink_a)][-1] == f"{SID}:t0005"
    # the journal numbers only itself: its line for the submit is bound to Grok's turn 5
    ctx = taghook.context("grok-cli", SID, CWD)
    assert commands.journal_bindings(ctx) == {1: f"{SID}:t0005"}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a user a mode-000 file refuses")
def test_an_unreadable_record_file_at_the_first_submit_pins_nothing(
        home, tmp_path, monkeypatch, capsys):
    """One shared record file, unreadable only while the first submit after the upgrade runs:
    the tag hook does not read it, and the emitter's own read decides."""
    sink = tmp_path / "records.jsonl"
    link = tmp_path / "shared.jsonl"
    link.symlink_to(sink)
    monkeypatch.setenv("ALR_EMIT_SINK", str(link))
    sess = _write_session(home, TURNS, EVENTS)
    _old_emission(sess, sink, journal=False)
    assert _total(sink) == 0.07

    sink.chmod(0)
    try:
        assert taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                      "cwd": CWD, "prompt": "go on", "promptId": "p5"}) is None
    finally:
        sink.chmod(0o644)

    _write_session(home, TURNS + [_turn(5, 35, 0.08)], EVENTS + _span(30, 35))
    assert _stop(home, sink, monkeypatch) == 0
    _assert_one_id_per_turn_and_the_total(sink, capsys.readouterr().err)
    assert _lines(sink)[-1]["turn_index_space"] == "grok-turn-number"
