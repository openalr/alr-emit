"""Claude Code turn grain: one record per user turn, plus a session cost record.

``fixtures/claude-code/multi-turn/`` is a synthetic five-turn session with
a subagent file. What it exercises, line by line:

- turn 1: a streamed duplicate id (the LAST occurrence wins), a cache
  write with a 5m/1h split, a tool_use, a tool_result-only user line (NOT
  a turn), two models;
- a custom-title line mid-session (never splits a turn);
- turn 2: a plain turn whose message id is REWRITTEN after turn 3 opened
  (the rewrite is dropped; turn 2 keeps its occurrence);
- turn 3: opened by a bare-string content element; a ``<synthetic>``
  message with all-zero usage (dropped) beside a ``<synthetic>`` message
  WITH usage (kept);
- turn 4: only a zero-usage ``<synthetic>`` message, so NO record (the
  turn still counts in ``turn_index``);
- turn 5: a plain turn;
- an assistant line before the first turn, which belongs to no turn;
- two ``cost-state`` lines (a resume); the last one wins.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import sys
import threading
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import validate_record
from alr_emit.adapters.claude_code import main

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures" / "claude-code"
# The spec's validator, totals consumer and schemas, vendored as sha-pinned test
# fixtures (tests/test_vendored_openalr_tools.py), so no spec checkout is needed.
SPEC_TOOLS = PACKAGE_ROOT / "tests" / "fixtures" / "openalr_tools"
MULTI = FIXTURES / "multi-turn"
REAL = FIXTURES / "real-2.1.296"

S = "5e551011-0000-4000-8000-000000000001"
AGENT = "a2222222222222222"
M = "claude-sonnet-5-5"
H = "claude-haiku-5"
FINAL_COST = 0.0275
FIRST_COST = 0.01


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(
        f"openalr_{name}", SPEC_TOOLS / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def spec_validate():
    return _load_tool("validate")


@pytest.fixture(scope="module")
def spec_totals():
    return _load_tool("totals")


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


@pytest.fixture
def tree(tmp_path) -> Path:
    """The multi-turn project, copied: <tmp>/projects/demo-project/..."""
    projects = tmp_path / "projects"
    shutil.copytree(MULTI, projects)
    return projects


def _project(tree: Path) -> Path:
    return tree / "demo-project"


def _transcript(tree: Path) -> Path:
    return _project(tree) / f"{S}.jsonl"


def _sink(tmp_path: Path) -> Path:
    return tmp_path / "sink" / "records.jsonl"


def _backfill(tree: Path, sink: Path, *extra: str) -> int:
    return main(["--sink", str(sink), "--agent-id", "a1", *extra, "backfill", str(tree)])


def _hook(monkeypatch, sink: Path, event_name: str, transcript: Path, *,
          extra: dict | None = None, events: tuple[str, ...] = ()) -> int:
    event = {
        "hook_event_name": event_name,
        "session_id": S,
        "transcript_path": str(transcript),
        "cwd": "/work/project",
    }
    event.update(extra or {})
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    argv = ["--sink", str(sink), "--agent-id", "a1"]
    for name in events or (event_name,):
        argv += ["--event", name]
    return main(argv)


def _by_request(records: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for record in records:
        out.setdefault(record["request_id"], []).append(record)
    return out


def _append(path: Path, *entries: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry) + "\n")


def _assistant(ts: str, mid: str, out: int, inp: int = 1) -> dict:
    return {
        "type": "assistant", "timestamp": ts, "sessionId": S,
        "message": {"id": mid, "model": M, "content": [{"type": "text", "text": "x"}],
                    "usage": {"input_tokens": inp, "output_tokens": out}},
    }


# ----------------------------------------------------------- the pins

TURN_PINS = {
    f"{S}:t0001": dict(
        turn_index=1, tokens={"input": 14, "output": 26, "cache_read": 100, "cache_write": 300},
        claude_code_usage={"cache_write_5m": 200, "cache_write_1h": 100},
        model=M, models=[M, H], llm_calls=2, tool_call_count=1,
        started_at="2026-03-01T10:00:00+00:00", finished_at="2026-03-01T10:00:09+00:00",
        wall_ms=9000),
    f"{S}:t0002": dict(
        turn_index=2, tokens={"input": 7, "output": 9},
        claude_code_usage={"cache_write_5m": 0, "cache_write_1h": 0},
        model=M, models=[M], llm_calls=1, tool_call_count=0,
        started_at="2026-03-01T10:01:00+00:00", finished_at="2026-03-01T10:01:05+00:00",
        wall_ms=5000),
    f"{S}:t0003": dict(
        turn_index=3, tokens={"input": 3, "output": 6},
        claude_code_usage={"cache_write_5m": 0, "cache_write_1h": 0},
        model=M, models=[M, "<synthetic>"], llm_calls=2, tool_call_count=0,
        started_at="2026-03-01T10:02:00+00:00", finished_at="2026-03-01T10:02:06+00:00",
        wall_ms=6000),
    f"{S}:t0005": dict(
        turn_index=5, tokens={"input": 1, "output": 1},
        claude_code_usage={"cache_write_5m": 0, "cache_write_1h": 0},
        model=M, models=[M], llm_calls=1, tool_call_count=0,
        started_at="2026-03-01T10:04:00+00:00", finished_at="2026-03-01T10:04:02+00:00",
        wall_ms=2000),
}
SUB_PINS = {
    f"{S}:sub:{AGENT}:t0001": dict(
        tokens={"input": 20, "output": 30}, llm_calls=1,
        started_at="2026-03-01T10:00:07+00:00", finished_at="2026-03-01T10:00:08+00:00",
        wall_ms=1000),
    f"{S}:sub:{AGENT}:t0002": dict(
        tokens={"input": 5, "output": 6}, llm_calls=1,
        started_at="2026-03-01T10:00:09+00:00", finished_at="2026-03-01T10:00:10+00:00",
        wall_ms=1000),
}


def _check_turn_records(records: dict[str, dict]) -> None:
    for rid, pin in TURN_PINS.items():
        record = records[rid]
        for key, value in pin.items():
            assert record[key] == value, (rid, key)
        assert record["session_id"] == S
        assert record["turns"] == 1
        assert record["cost_usd"] is None
        assert record["pricing_source"] == "unknown"
        assert record["parent_request_id"] == S
        assert record["parent_inclusion"] == "cost_in_parent"
        assert record["harness"] == "claude-code"
        assert record["harness_version"] == "2.1.296"
        assert record["attempt"] == 1 and "supersedes" not in record
        assert "reasoning" not in record["tokens"]
        assert not any(k.startswith("alr_") and k not in ("alr_id", "alr_schema")
                       for k in record)
    for rid, pin in SUB_PINS.items():
        record = records[rid]
        for key, value in pin.items():
            assert record[key] == value, (rid, key)
        assert record["session_id"] == S
        assert record["parent_request_id"] == f"{S}:t0001"
        assert record["parent_inclusion"] == "cost_in_parent"
        assert record["cost_usd"] is None
        assert "turn_index" not in record


def _check_session_record(record: dict, cost: float, partial: bool) -> None:
    assert record["request_id"] == S
    assert record["session_id"] == S
    assert record["tokens"] == {}
    assert record["turns"] == 4
    assert record["cost_usd"] == cost
    assert record["pricing_source"] == "harness_reported"
    assert record["cost_is_partial"] is partial
    assert "parent_request_id" not in record and "turn_index" not in record
    assert record["started_at"] == "2026-03-01T09:59:58+00:00"
    assert record["finished_at"] == "2026-03-01T10:04:02+00:00"


def _all_valid(records: list[dict], spec_validate) -> None:
    for record in records:
        assert validate_record(record) == (True, ""), record["request_id"]
    validators = spec_validate.load_validators(SPEC_TOOLS / "schema")
    out = io.StringIO()
    lines = [json.dumps(r) for r in records]
    assert spec_validate.validate_stream(lines, validators, "sink", out=out) == (
        len(records), 0), out.getvalue()
    collected: list = []
    spec_validate.validate_stream(lines, validators, "sink", out=io.StringIO(), collect=collected)
    assert spec_validate.check_record_set(collected, out=io.StringIO()) == 0


# ------------------------------------------------------------- backfill


def test_backfill_pins_every_record(tree, tmp_path, capsys, spec_validate):
    sink = _sink(tmp_path)
    assert _backfill(tree, sink) == 0
    records = _read(sink)
    by_rid = {r["request_id"]: r for r in records}
    # turn 4 (zero-usage placeholder only) has no record; the session and
    # its two subagent turns do
    assert set(by_rid) == {S, *TURN_PINS, *SUB_PINS}
    assert len(records) == len(by_rid)
    _check_turn_records(by_rid)
    _check_session_record(by_rid[S], FINAL_COST, True)
    _all_valid(records, spec_validate)
    # the assistant line before the first turn is counted in the note only
    err = capsys.readouterr().err
    assert "1 assistant message(s) before the first turn" in err
    assert not any("msg_pre" in json.dumps(r) for r in records)


def test_alr_ids_are_deterministic_and_unique(tree, tmp_path):
    first, second = _sink(tmp_path), tmp_path / "other" / "records.jsonl"
    _backfill(tree, first)
    _backfill(tree, second)
    ids = {r["request_id"]: r["alr_id"] for r in _read(first)}
    assert ids == {r["request_id"]: r["alr_id"] for r in _read(second)}
    assert len(set(ids.values())) == len(ids)


def test_backfill_twice_adds_nothing(tree, tmp_path, capsys):
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    before = sink.read_text()
    capsys.readouterr()
    _backfill(tree, sink)
    assert sink.read_text() == before
    assert "emitted 0 record(s)" in capsys.readouterr().out


def test_totals_count_tokens_over_turns_and_children_and_cost_once(
        tree, tmp_path, spec_totals):
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    records = _read(sink)
    totals = spec_totals.effective_costs(records, [])
    assert totals.overall_tokens() == {"input": 50, "output": 78, "cache_read": 100,
                                       "cache_write": 300, "reasoning": 0}
    cost = totals.overall_cost()
    assert [(basis, b.cost_usd) for basis, b in cost.items()] == [
        (None, pytest.approx(FINAL_COST))]


def test_custom_title_lines_never_split_turns(tree, tmp_path):
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    turns = [r for r in _read(sink) if r.get("turn_index") and ":sub:" not in r["request_id"]]
    assert [r["turn_index"] for r in turns] == [1, 2, 3, 5]


# --------------------------------------------------------- hook: Stop


def test_stop_emits_every_turn_then_is_idempotent(monkeypatch, tree, tmp_path):
    sink = _sink(tmp_path)
    transcript = _transcript(tree)
    assert _hook(monkeypatch, sink, "Stop", transcript) == 0
    first = _read(sink)
    by_rid = {r["request_id"]: r for r in first}
    assert {r for r in by_rid if ":sub:" not in r and r != S} == set(TURN_PINS)
    _check_turn_records({k: v for k, v in by_rid.items() if k in TURN_PINS} | {
        k: by_rid[k] for k in SUB_PINS})
    assert _hook(monkeypatch, sink, "Stop", transcript) == 0
    assert _read(sink) == first


def test_stop_grow_stop_supersedes_once_then_notes(monkeypatch, tree, tmp_path, capsys):
    sink = _sink(tmp_path)
    transcript = _transcript(tree)
    _hook(monkeypatch, sink, "Stop", transcript)
    n = len(_read(sink))
    original = _by_request(_read(sink))[f"{S}:t0005"][0]

    _append(transcript, _assistant("2026-03-01T10:04:09Z", "msg_e2", out=5))
    _hook(monkeypatch, sink, "Stop", transcript)
    records = _read(sink)
    assert len(records) == n + 1
    again = records[-1]
    assert again["request_id"] == f"{S}:t0005"
    assert again["supersedes"] == original["alr_id"] and again["attempt"] == 2
    assert again["turn_index"] == 5
    assert again["tokens"] == {"input": 2, "output": 6}
    assert again["llm_calls"] == 2
    assert again["finished_at"] == "2026-03-01T10:04:09+00:00"
    assert again["alr_id"] != original["alr_id"]

    # unchanged: nothing
    _hook(monkeypatch, sink, "Stop", transcript)
    assert len(_read(sink)) == n + 1

    # grew again: ONE line on stderr, no record
    capsys.readouterr()
    _append(transcript, _assistant("2026-03-01T10:04:20Z", "msg_e3", out=7))
    _hook(monkeypatch, sink, "Stop", transcript)
    assert len(_read(sink)) == n + 1
    err = capsys.readouterr().err
    assert err.count(f"{S}:t0005") == 1 and "grew" in err


def test_a_closed_turn_changes_nothing_when_a_new_turn_opens(monkeypatch, tree, tmp_path):
    sink = _sink(tmp_path)
    transcript = _transcript(tree)
    _hook(monkeypatch, sink, "Stop", transcript)
    n = len(_read(sink))
    _append(
        transcript,
        {"type": "user", "timestamp": "2026-03-01T10:05:00Z", "sessionId": S,
         "message": {"role": "user", "content": "sixth"}},
        _assistant("2026-03-01T10:05:03Z", "msg_f1", out=2),
    )
    _hook(monkeypatch, sink, "Stop", transcript)
    new = _read(sink)[n:]
    assert [r["request_id"] for r in new] == [f"{S}:t0006"]
    assert new[0]["turn_index"] == 6 and new[0]["attempt"] == 1


# ------------------------------------------------- hook: SessionEnd


def test_session_end_writes_the_session_cost_record(monkeypatch, tree, tmp_path, spec_validate):
    sink = _sink(tmp_path)
    assert _hook(monkeypatch, sink, "SessionEnd", _transcript(tree)) == 0
    records = _read(sink)
    by_rid = {r["request_id"]: r for r in records}
    assert set(by_rid) == {S, *TURN_PINS, *SUB_PINS}
    _check_session_record(by_rid[S], FINAL_COST, True)
    _check_turn_records(by_rid)
    _all_valid(records, spec_validate)
    # again: nothing new
    _hook(monkeypatch, sink, "SessionEnd", _transcript(tree))
    assert _read(sink) == records


def test_cost_basis_comes_from_the_flag_or_environment(monkeypatch, tree, tmp_path):
    sink = _sink(tmp_path)
    monkeypatch.setenv("ALR_EMIT_COST_BASIS", "api-equivalent")
    _hook(monkeypatch, sink, "SessionEnd", _transcript(tree))
    by_rid = {r["request_id"]: r for r in _read(sink)}
    assert by_rid[S]["cost_basis"] == "api-equivalent"
    assert "cost_basis" not in by_rid[f"{S}:t0001"]


def test_no_cost_state_means_no_session_record(monkeypatch, tree, tmp_path):
    transcript = _transcript(tree)
    kept = [x for x in transcript.read_text().splitlines()
            if json.loads(x).get("type") != "cost-state"]
    transcript.write_text("\n".join(kept) + "\n")
    sink = _sink(tmp_path)
    _hook(monkeypatch, sink, "SessionEnd", transcript)
    rids = {r["request_id"] for r in _read(sink)}
    assert S not in rids
    assert set(TURN_PINS) <= rids


# ------------------------------------------------- hook: SubagentStop


def test_subagent_stop_emits_that_childs_turns(monkeypatch, tree, tmp_path):
    sink = _sink(tmp_path)
    sub = _project(tree) / S / "subagents" / f"agent-{AGENT}.jsonl"
    rc = _hook(monkeypatch, sink, "SubagentStop", _transcript(tree), extra={
        "agent_id": AGENT, "agent_transcript_path": str(sub)})
    assert rc == 0
    by_rid = {r["request_id"]: r for r in _read(sink)}
    assert set(by_rid) == set(SUB_PINS)
    for rid, pin in SUB_PINS.items():
        assert by_rid[rid]["tokens"] == pin["tokens"]
        assert by_rid[rid]["parent_request_id"] == f"{S}:t0001"
        assert by_rid[rid]["parent_inclusion"] == "cost_in_parent"
    before = _read(sink)
    _hook(monkeypatch, sink, "SubagentStop", _transcript(tree), extra={
        "agent_id": AGENT, "agent_transcript_path": str(sub)})
    assert _read(sink) == before


def test_subagent_with_no_matching_turn_links_to_the_session(tree, tmp_path):
    sub = _project(tree) / S / "subagents" / f"agent-{AGENT}.jsonl"
    text = sub.read_text().replace("2026-03-01T10:00:07Z", "2026-03-01T09:00:00Z")
    sub.write_text(text)
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    by_rid = {r["request_id"]: r for r in _read(sink)}
    assert by_rid[f"{S}:sub:{AGENT}:t0001"]["parent_request_id"] == S


def test_foreign_subagent_session_is_refused(tree, tmp_path, capsys):
    sub = _project(tree) / S / "subagents" / f"agent-{AGENT}.jsonl"
    sub.write_text(sub.read_text().replace(S, "someone-else"))
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    assert not [r for r in _read(sink) if ":sub:" in r["request_id"]]
    assert f"(ForeignSubagentTranscript in ...ts{os.sep}agent-a" in capsys.readouterr().err


# -------------------------------------------------------- crash cases


def _drop_last_cost_state(transcript: Path) -> None:
    lines = transcript.read_text().splitlines()
    index = max(i for i, x in enumerate(lines) if json.loads(x).get("type") == "cost-state")
    del lines[index]
    transcript.write_text("\n".join(lines) + "\n")


def _cost_state(cost: float, partial: bool = False) -> dict:
    return {"type": "cost-state", "totalCostUSD": cost, "hasUnknownModelCost": partial}


def test_crash_without_session_end_backfill_yields_the_session_record(tree, tmp_path):
    _drop_last_cost_state(_transcript(tree))  # the session resumed once, then died
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    by_rid = {r["request_id"]: r for r in _read(sink)}
    _check_session_record(by_rid[S], FIRST_COST, False)
    assert set(TURN_PINS) <= set(by_rid)


def test_backfill_twice_after_a_crash_adds_nothing(tree, tmp_path):
    _drop_last_cost_state(_transcript(tree))
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    before = sink.read_text()
    _backfill(tree, sink)
    assert sink.read_text() == before


def test_resume_and_second_exit_restate_once_per_new_figure(
        monkeypatch, tree, tmp_path, spec_validate, spec_totals):
    transcript = _transcript(tree)
    _drop_last_cost_state(transcript)
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    first = {r["request_id"]: r for r in _read(sink)}[S]

    # the session resumed and exited again: a later, higher snapshot
    _append(transcript, _cost_state(FINAL_COST, True))
    _hook(monkeypatch, sink, "Stop", transcript)  # the next hook run on it
    sessions = [r for r in _read(sink) if r["request_id"] == S]
    assert len(sessions) == 2
    second = sessions[1]
    assert second["supersedes"] == first["alr_id"] and second["attempt"] == 2
    _check_session_record(second, FINAL_COST, True)

    # backfill and another hook add nothing for the same figure
    before = sink.read_text()
    _backfill(tree, sink)
    _hook(monkeypatch, sink, "SessionEnd", transcript)
    assert sink.read_text() == before

    # a third exit may restate again: more than once is allowed
    _append(transcript, _cost_state(0.04, True))
    _backfill(tree, sink)
    sessions = [r for r in _read(sink) if r["request_id"] == S]
    assert len(sessions) == 3
    assert sessions[2]["supersedes"] == second["alr_id"] and sessions[2]["attempt"] == 3
    assert sessions[2]["cost_usd"] == 0.04

    records = _read(sink)
    _all_valid(records, spec_validate)
    cost = spec_totals.effective_costs(records, []).overall_cost()
    assert [(b, t.cost_usd) for b, t in cost.items()] == [(None, pytest.approx(0.04))]


def test_crash_with_no_resume_leaves_turns_and_no_session_record(
        monkeypatch, tree, tmp_path, spec_totals):
    transcript = _transcript(tree)
    kept = [x for x in transcript.read_text().splitlines()
            if json.loads(x).get("type") != "cost-state"]
    transcript.write_text("\n".join(kept) + "\n")
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    records = _read(sink)
    assert S not in {r["request_id"] for r in records}
    assert all(r["cost_usd"] is None for r in records)
    assert {r["request_id"] for r in records} >= set(TURN_PINS)
    totals = spec_totals.effective_costs(records, [])
    assert totals.overall_tokens()["output"] == 78
    # The turns name a session parent that has no record. A parent that resolves to no record
    # reads as `separate` (SPEC section 4, "Unresolved parent"; section 3.2.1 step 5), so each
    # turn's null cost is counted and the basis total is unknown, never an empty total.
    assert totals.overall_cost() == {None: spec_totals.BasisTotal(cost_usd=0.0, complete=False)}
    assert totals.unresolved_parents


# -------------------------------------------------- real 2.1.296 fixtures


@needs_real_captures
def test_real_one_turn_sessions_give_a_turn_and_a_session_record(
        tmp_path, spec_validate, spec_totals):
    projects = tmp_path / "projects"
    shutil.copytree(REAL, projects / "p", ignore=shutil.ignore_patterns(
        "records-emitted-by-hook-mode.jsonl"))
    sink = _sink(tmp_path)
    assert main(["--sink", str(sink), "--agent-id", "a1", "backfill", str(projects)]) == 0
    records = _read(sink)
    _all_valid(records, spec_validate)
    by_rid = {r["request_id"]: r for r in records}
    plain = "186d4864-6b53-4682-afcf-ac30c82dda22"
    with_sub = "0826d736-3a8a-4a5d-8caf-3644acebf8e8"
    figures = {}
    for sid in (plain, with_sub):
        states = [json.loads(x) for x in (REAL / f"{sid}.jsonl").read_text().splitlines()
                  if '"cost-state"' in x]
        figures[sid] = states[-1]["totalCostUSD"]
        assert figures[sid] == pytest.approx(
            {plain: 0.0140292, with_sub: 0.0230513}[sid])
    for sid, cost in figures.items():
        assert by_rid[sid]["cost_usd"] == cost
        assert by_rid[sid]["tokens"] == {} and by_rid[sid]["turns"] == 1
        assert by_rid[f"{sid}:t0001"]["parent_request_id"] == sid
    sub = [r for r in records if ":sub:" in r["request_id"]]
    assert len(sub) >= 1
    assert all(r["parent_request_id"] == f"{with_sub}:t0001" for r in sub)
    cost_total = spec_totals.effective_costs(records, []).overall_cost()
    assert [t.cost_usd for t in cost_total.values()] == [pytest.approx(sum(figures.values()))]


# ------------------------------------------------------ session grain


def test_session_grain_is_still_available_behind_a_flag(tree, tmp_path):
    sink = _sink(tmp_path)
    assert _backfill(tree, sink, "--grain", "session") == 0
    by_rid = {r["request_id"]: r for r in _read(sink)}
    assert set(by_rid) == {S, f"{S}:sub:{AGENT}"}
    assert "turn_index" not in by_rid[S] and "parent_request_id" not in by_rid[S]


# ------------------------------------------------------ lock and flags


def test_turn_hooks_keep_the_bounded_lock_wait_and_exit_zero(
        monkeypatch, tree, tmp_path, capsys):
    from alr_emit.sink import JsonlSink

    sink = _sink(tmp_path)
    monkeypatch.setenv("ALR_EMIT_LOCK_TIMEOUT_S", "0")
    # Another writer holds the lock: a second thread (the lock re-enters at
    # once in the thread that already holds it).
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with JsonlSink(sink).locked():
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(10)
    try:
        for name, extra in (
            ("Stop", None),
            ("SubagentStop", {"agent_id": AGENT, "agent_transcript_path": str(
                _project(tree) / S / "subagents" / f"agent-{AGENT}.jsonl")}),
        ):
            assert _hook(monkeypatch, sink, name, _transcript(tree), extra=extra) == 0
    finally:
        release.set()
        holder.join(10)
    assert not holder.is_alive()
    assert _read(sink) == []
    assert "sink lock busy" in capsys.readouterr().err


def test_a_broken_turn_hook_still_exits_zero(monkeypatch, tmp_path, capsys):
    transcript = tmp_path / "gone.jsonl"
    assert _hook(monkeypatch, _sink(tmp_path), "Stop", transcript) == 0
    assert _read(_sink(tmp_path)) == []


def test_grain_flag_after_backfill_is_accepted(tree, tmp_path):
    sink = _sink(tmp_path)
    assert main(["--sink", str(sink), "backfill", str(tree), "--grain", "session"]) == 0
    assert {r["request_id"] for r in _read(sink)} == {S, f"{S}:sub:{AGENT}"}


# ------------------------------------------------------ pinning tests


def test_a_later_lower_cost_state_adds_no_record(tree, tmp_path):
    transcript = _transcript(tree)  # ends at FINAL_COST (0.0275)
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    before = sink.read_text()
    _append(transcript, _cost_state(0.005, False))
    _backfill(tree, sink)
    assert sink.read_text() == before
    sessions = [r for r in _read(sink) if r["request_id"] == S]
    assert [r["cost_usd"] for r in sessions] == [FINAL_COST]


def test_flat_cache_write_below_the_split_is_rewritten_to_the_split_sum():
    from alr_emit.adapters.claude_code import extract_usage

    usage = extract_usage({"usage": {
        "cache_creation_input_tokens": 50,
        "cache_creation": {"ephemeral_5m_input_tokens": 200,
                           "ephemeral_1h_input_tokens": 100}}})
    assert usage["cache_write"] == 300
    assert (usage["cache_write_5m"], usage["cache_write_1h"]) == (200, 100)
    # a flat total ABOVE the split keeps the residual in 5m
    usage = extract_usage({"usage": {
        "cache_creation_input_tokens": 350,
        "cache_creation": {"ephemeral_5m_input_tokens": 200,
                           "ephemeral_1h_input_tokens": 100}}})
    assert (usage["cache_write"], usage["cache_write_5m"]) == (350, 250)


def test_blank_bare_string_does_not_open_a_turn_but_non_blank_does():
    from alr_emit.adapters.claude_code import is_user_turn

    def line(content):
        return {"type": "user", "message": {"content": content}}

    assert not is_user_turn(line([" "]))
    assert not is_user_turn(line(["", "  "]))
    assert is_user_turn(line([" x "]))
    assert is_user_turn(line([{"type": "text", "text": "hi"}]))
    assert not is_user_turn(line([{"type": "tool_result", "content": "r"}]))


def test_blank_bare_string_in_a_transcript_opens_no_turn(tree, tmp_path):
    transcript = _transcript(tree)
    _append(
        transcript,
        {"type": "user", "timestamp": "2026-03-01T10:05:00Z", "sessionId": S,
         "message": {"role": "user", "content": [" "]}},
        _assistant("2026-03-01T10:05:03Z", "msg_blank", out=9),
    )
    sink = _sink(tmp_path)
    _backfill(tree, sink)
    assert f"{S}:t0006" not in {r["request_id"] for r in _read(sink)}


def test_backfill_waits_on_a_held_lock_and_is_bounded_by_it(tree, tmp_path):
    import threading
    import time

    from alr_emit.sink import JsonlSink

    sink = _sink(tmp_path)
    done = threading.Event()
    result: list[int] = []

    def run() -> None:
        result.append(_backfill(tree, sink))
        done.set()

    with JsonlSink(sink).locked():
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        time.sleep(0.5)
        assert not done.is_set(), "backfill must wait for the held lock"
        assert _read(sink) == []
    assert done.wait(60), "backfill must finish once the lock is released"
    worker.join()
    assert result == [0]
    assert S in {r["request_id"] for r in _read(sink)}
