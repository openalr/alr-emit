"""Hermes: a ``delegate_task`` subagent's turns never take one of the root's rows.

A subagent's record carries the root session's id and its own turn number, counted
within the subagent from 1, in the same index space as the root's turns. ``/alr-turns``
lists records by that number, so a subagent with N turns could take the rows for the
root's turns 1..N, and the readers that resolve a turn by number could meet it there.
Every reader now keeps the root session's own turns: a record that names a subagent
(``is_side_record``) is no turn of the session. The subagent's rows stay in ``alr
turns``, after the turn that spawned them.

Two sources: the real 0.21.6 capture (two children of one turn, one turn each), and a
built session whose one child has three turns, so it could take rows 1, 2 and 3.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from eager_index_support import with_pre_llm_calls
from test_hermes_hooks import _decode, _hook_table
from test_hermes_real_0216 import _real_doc

from alr_emit import commands
from alr_emit.adapters.hermes import EXTENSION_FIELD, AlrEmitObserver
from alr_emit.viewer import cli

REAL_ROOT = "20261012_123849_b68d71"
ROOT = "root-session-b"
CHILD = "child-session-b"


@pytest.fixture
def sink(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "sink" / "r.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(path))
    monkeypatch.setenv("ALR_GRADER", "tester")
    monkeypatch.setenv("ALR_TAGGER", "tester")
    return path


def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _turn_records(path: Path) -> list[dict]:
    return [r for r in _lines(path) if r.get("alr_schema") == "alr/0.1"]


def _grades(path: Path) -> list[dict]:
    return [r for r in _lines(path) if r.get("alr_schema") == "alr-grade/0.1"]


def _own_turns(path: Path, session: str) -> dict[int, dict]:
    """The session's own turn records by turn index (no subagent record)."""
    return {r["turn_index"]: r for r in _turn_records(path)
            if r.get("session_id") == session and EXTENSION_FIELD not in r
            and isinstance(r.get("turn_index"), int)}


def _rows(reply: str) -> list[str]:
    return [line.split("  ")[0] for line in reply.splitlines()[1:]
            if line and line[0].isdigit()]


def _row(reply: str, n: int) -> str:
    return next(line for line in reply.splitlines()[1:] if line.startswith(f"{n}  "))


# ------------------------------------------------------------------ a built session

def _turn(obs: AlrEmitObserver, session: str, turn_id: str, model: str, i: int, o: int,
          *, flush: bool = True) -> None:
    obs.start_turn(turn_id=turn_id, session_id=session)
    obs.capture_api_usage(turn_id=turn_id, session_id=session, model=model,
                          usage={"input_tokens": i, "output_tokens": o})
    if flush:
        obs.flush_turn(turn_id=turn_id, session_id=session)


def _delegating_session(*, child_turns: int = 3, finish_second: bool = True,
                        spawning_turn: str = "r2") -> AlrEmitObserver:
    """Root turn 1; root turn 2 delegates to one child that runs ``child_turns`` turns."""
    obs = AlrEmitObserver(agent_id="t")
    _turn(obs, ROOT, "r1", "root-model", 100, 10)
    _turn(obs, ROOT, "r2", "root-model", 200, 20, flush=False)
    obs.link_subagent(parent_session_id=ROOT, child_session_id=CHILD, parent_turn_id=spawning_turn)
    for k in range(1, child_turns + 1):
        _turn(obs, CHILD, f"c{k}", "child-model", 1000 + k, 50 + k)
    obs.close_subagent(child_session_id=CHILD)
    if finish_second:
        obs.flush_turn(turn_id="r2", session_id=ROOT)
    return obs


def test_the_built_session_has_a_child_in_the_roots_index_space(sink):
    _delegating_session()
    child = [r for r in _turn_records(sink) if EXTENSION_FIELD in r]
    assert [(r["turn_index"], r["turn_index_space"], r["session_id"]) for r in child] == [
        (1, "eager", ROOT), (2, "eager", ROOT), (3, "eager", ROOT)]
    assert sorted(_own_turns(sink, ROOT)) == [1, 2]


def test_alr_turns_lists_the_roots_turns_in_order_and_no_child_takes_a_row(sink):
    obs = _delegating_session()
    reply = obs.run_command("alr-turns", "9", session_id=ROOT)
    assert _rows(reply) == ["1", "2"], reply
    own = _own_turns(sink, ROOT)
    for n in (1, 2):
        tok = own[n]["tokens"]
        assert f"root-model  {tok['input']}/{tok['output']}" in _row(reply, n), reply
    assert "child-model" not in reply and "not yet emitted" not in reply


def test_a_child_record_never_fills_the_row_of_a_turn_still_open(sink):
    obs = _delegating_session(finish_second=False)
    reply = obs.run_command("alr-turns", "9", session_id=ROOT)
    assert _rows(reply) == ["1", "2"], reply
    assert "(not yet emitted)" in _row(reply, 2) and "turn 2 not yet emitted" in reply, reply
    assert "child-model" not in reply


def test_a_child_whose_spawning_turn_was_not_open_is_still_no_turn_of_the_root(sink):
    # the child is linked after every root turn has been emitted: the record names no parent
    obs = AlrEmitObserver(agent_id="t")
    _turn(obs, ROOT, "r1", "root-model", 100, 10)
    obs.link_subagent(parent_session_id=ROOT, child_session_id=CHILD, parent_turn_id="gone")
    _turn(obs, CHILD, "c1", "child-model", 1001, 51)
    _turn(obs, CHILD, "c2", "child-model", 1002, 52)
    obs.close_subagent(child_session_id=CHILD)
    _turn(obs, ROOT, "r2", "root-model", 200, 20)
    child = [r for r in _turn_records(sink) if EXTENSION_FIELD in r]
    assert len(child) == 2 and all("parent_request_id" not in r for r in child)
    reply = obs.run_command("alr-turns", "9", session_id=ROOT)
    assert _rows(reply) == ["1", "2"] and "child-model" not in reply, reply


def test_alr_grade_resolves_the_roots_turns_by_number_and_for_the_latest(sink):
    obs = _delegating_session()
    own = _own_turns(sink, ROOT)
    assert obs.run_command("alr-grade", "4", session_id=ROOT) == "alr grade: turn 2 graded 4/5"
    assert obs.run_command("alr-grade", "2 turn 1", session_id=ROOT) == "alr grade: turn 1 graded 2/5"
    assert [(g["request_id"], g["grade"]) for g in _grades(sink)] == [
        (own[2]["request_id"], 4), (own[1]["request_id"], 2)]
    # the child's turn 3 is no turn of the root's: nothing to grade
    reply = obs.run_command("alr-grade", "5 turn 3", session_id=ROOT)
    assert reply.startswith("alr grade: refused"), reply
    assert len(_grades(sink)) == 2


def test_alr_grade_last_and_alr_tag_last_take_the_roots_latest_turn(sink):
    _delegating_session()
    own = _own_turns(sink, ROOT)
    out = io.StringIO()
    assert cli.main(["grade", "last", "5", "--grader", "tester", "--file", str(sink)], out) == 0
    assert [g["request_id"] for g in _grades(sink)] == [own[2]["request_id"]], out.getvalue()
    out = io.StringIO()
    assert cli.main(["tag", "last", "review:done", "--by", "tester", "--file", str(sink)], out) == 0
    tags = [d for d in _lines(sink)
            if d.get("alr_schema", "").startswith("alr-tag") and d.get("tag") == "review:done"]
    assert [d["request_id"] for d in tags] == [own[2]["request_id"]], out.getvalue()


def test_alr_turns_the_shell_verb_still_lists_the_subagents_rows_after_their_parent(sink):
    _delegating_session()
    out = io.StringIO()
    assert cli.main(["turns", ROOT, "--json", "--tz", "utc", str(sink)], out=out) == 0
    rows = json.loads(out.getvalue())["turns"]
    assert [r["label"] for r in rows] == ["1", "2", "sub", "sub", "sub"]
    assert [":sub:" in r["request_id"] for r in rows] == [False, False, True, True, True]


def test_the_rule_names_a_subagent_record_by_its_marker_alone(sink):
    record = {"session_id": ROOT, "request_id": "x", "turn_index": 1,
              EXTENSION_FIELD: {"child_session_id": CHILD}}
    assert commands.is_side_record(record, ROOT)
    assert not commands.is_side_record({k: v for k, v in record.items() if k != EXTENSION_FIELD}, ROOT)


# ------------------------------------------------------------------ the real capture

def _replay_real() -> AlrEmitObserver:
    obs = AlrEmitObserver(agent_id="capture")
    table = _hook_table(obs)
    table["pre_llm_call"] = obs.start_turn
    for event in with_pre_llm_calls(_real_doc()["events"]):
        table[event["hook"]](**_decode(json.loads(json.dumps(event["kwargs"]))))
    obs.flush_all()
    return obs


@needs_real_captures
def test_the_real_capture_lists_the_roots_four_turns_with_no_child_row(sink):
    obs = _replay_real()
    children = [r for r in _turn_records(sink) if EXTENSION_FIELD in r]
    assert len(children) == 2 and {r["turn_index"] for r in children} == {1}
    own = _own_turns(sink, REAL_ROOT)
    assert sorted(own) == [1, 2, 3, 4]
    reply = obs.run_command("alr-turns", "9", session_id=REAL_ROOT)
    assert _rows(reply) == ["1", "2", "3", "4"], reply
    for n in (1, 2, 3, 4):
        tok = own[n]["tokens"]
        assert f"{tok['input']}/{tok['output']}" in _row(reply, n), reply
    for child in children:
        tok = child["tokens"]
        assert f"{tok['input']}/{tok['output']}" not in reply, reply


@needs_real_captures
def test_the_real_capture_resolves_turn_one_and_the_latest_to_the_roots_own(sink):
    obs = _replay_real()
    own = _own_turns(sink, REAL_ROOT)
    assert obs.run_command("alr-grade", "3 turn 1", session_id=REAL_ROOT) == (
        "alr grade: turn 1 graded 3/5")
    assert obs.run_command("alr-grade", "5", session_id=REAL_ROOT) == "alr grade: turn 4 graded 5/5"
    assert [(g["request_id"], g["grade"]) for g in _grades(sink)] == [
        (own[1]["request_id"], 3), (own[4]["request_id"], 5)]
