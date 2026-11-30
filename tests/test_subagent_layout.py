"""Claude Code per-file subagent layout: one record per subagent transcript.

A subagent transcript lives at
``<project>/<session>/subagents/[<subdir>/...]agent-<agentId>.jsonl`` and
its lines carry the PARENT's ``sessionId``. Each one is its own record,
``request_id`` = ``<parent session id>:sub:<agentId>``, ``session_id`` =
the parent session, and its re-emits chain only among themselves.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from alr_emit import JsonlSink, validate_record
from alr_emit.adapters import claude_code
from alr_emit.adapters.claude_code import main, parse_transcript, record_from_transcript

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures" / "claude-code"
LAYOUT = FIXTURES / "subagent-layout"
TRAPS = FIXTURES / "transcript-traps.jsonl"
SPEC_TOOLS = PACKAGE_ROOT.parent / "openalr" / "tools"

PARENT = "c0ffee00-1111-2222-3333-444444444444"
SUB1 = "a1111111111111111"
SUB2 = "a2222222222222222"
SUB1_RID = f"{PARENT}:sub:{SUB1}"
SUB2_RID = f"{PARENT}:sub:{SUB2}"
SUB1_REL = Path(PARENT) / "subagents" / f"agent-{SUB1}.jsonl"
SUB2_REL = Path(PARENT) / "subagents" / "workflows" / "run-0001" / f"agent-{SUB2}.jsonl"

spec_tools_present = pytest.mark.skipif(
    not (SPEC_TOOLS / "totals.py").is_file(),
    reason="OpenALR spec repo (openalr) not present as a sibling checkout",
)


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"openalr_{name}", SPEC_TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def _projects(tmp_path: Path) -> Path:
    """A copy of the layout fixture: ``<root>/demo-project/...``."""
    root = tmp_path / "projects"
    shutil.copytree(LAYOUT, root)
    return root


def _records(sink_path: Path) -> list[dict]:
    return [json.loads(line) for line in sink_path.read_text().splitlines()]


def _backfill(root: Path, sink_path: Path) -> int:
    return main(["--sink", str(sink_path), "--agent-id", "test-agent", "--grain", "session", "backfill", str(root)])


def _hook(monkeypatch, root: Path, sink_path: Path, *extra: str) -> int:
    transcript = root / "demo-project" / f"{PARENT}.jsonl"
    event = json.loads((FIXTURES / "hook-event-sessionend.json").read_text())
    event.update(session_id=PARENT, transcript_path=str(transcript))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    return main(["--sink", str(sink_path), "--agent-id", "test-agent", "--grain", "session", *extra])


def _rewrite_session(path: Path, session_id: str) -> None:
    lines = []
    for line in path.read_text().splitlines():
        entry = json.loads(line)
        entry["sessionId"] = session_id
        lines.append(json.dumps(entry))
    path.write_text("\n".join(lines) + "\n")


# ------------------------------------------- (a) backfill: distinct records


def test_backfill_one_record_per_transcript_distinct_request_ids(tmp_path, capsys):
    """REGRESSION PIN: the per-file layout used to collapse into the parent's
    request_id (every subagent line carries the parent's sessionId)."""
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    records = _records(sink_path)
    assert len(records) == 3  # the .meta.json sidecar is not a transcript
    assert sorted(r["request_id"] for r in records) == sorted([PARENT, SUB1_RID, SUB2_RID])
    assert {r["session_id"] for r in records} == {PARENT}
    assert {r["agent_id"] for r in records} == {"test-agent"}
    assert all(r["attempt"] == 1 and "supersedes" not in r for r in records)
    assert "emitted 3 record(s) from 3 transcript(s)" in capsys.readouterr().out

    by_rid = {r["request_id"]: r for r in records}
    sub1, sub2 = by_rid[SUB1_RID], by_rid[SUB2_RID]
    # everything else comes from the subagent's own transcript
    assert sub1["tokens"] == {"input": 340, "output": 145, "cache_read": 700,
                              "cache_write": 700}
    assert sub1["turns"] == 1 and sub1["tool_call_count"] == 1
    assert sub1["started_at"] == "2026-01-07T14:00:05+00:00"
    assert sub1["finished_at"] == "2026-01-07T14:01:31+00:00"
    assert sub2["model"] == "demo-model-small"
    assert sub2["tokens"] == {"input": 80, "output": 15}
    # a subagent record never carries a cost (the session total is inclusive)
    for sub in (sub1, sub2):
        assert sub["cost_usd"] is None and sub["pricing_source"] == "unknown"


def test_backfill_rerun_chains_each_request_separately(tmp_path):
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    assert _backfill(root, sink_path) == 0
    records = _records(sink_path)
    first, rerun = records[:3], records[3:]
    previous = {r["request_id"]: r["alr_id"] for r in first}
    assert len(rerun) == 3
    for record in rerun:
        assert record["attempt"] == 2
        assert record["supersedes"] == previous[record["request_id"]]


def test_backfill_root_may_be_the_project_or_session_dir(tmp_path):
    root = _projects(tmp_path)
    for i, sub_root in enumerate((root / "demo-project", root / "demo-project" / PARENT)):
        sink_path = tmp_path / f"records-{i}.jsonl"
        assert _backfill(sub_root, sink_path) == 0
        rids = {r["request_id"] for r in _records(sink_path)}
        assert {SUB1_RID, SUB2_RID} <= rids


def test_backfill_skips_unrecognised_jsonl_under_subagents(tmp_path, capsys):
    root = _projects(tmp_path)
    stray = root / "demo-project" / PARENT / "subagents" / "workflows" / "journal.jsonl"
    shutil.copy(root / "demo-project" / SUB2_REL, stray)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    assert sorted(r["request_id"] for r in _records(sink_path)) == sorted(
        [PARENT, SUB1_RID, SUB2_RID])
    assert "not a subagent transcript" in capsys.readouterr().err


# --------------------------------------------- (b) SPEC §4.1 totals over the sink


def _current_tokens(totals, records: list[dict]) -> dict[str, int]:
    current = totals.resolve(records).current
    out: dict[str, int] = {}
    for record in records:
        if record["alr_id"] in current:
            for key, value in record["tokens"].items():
                out[key] = out.get(key, 0) + value
    return out


@spec_tools_present
def test_totals_count_parent_plus_both_subagents(tmp_path):
    totals = _load_tool("totals")
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    assert _backfill(root, sink_path) == 0  # superseding re-run: still once each
    records = _records(sink_path)
    result = totals.effective_costs(records)
    assert not result.ignored_links
    assert set(result.by_request) == {PARENT, SUB1_RID, SUB2_RID}
    # the session's harness total is the whole cost; subagents add none
    assert result.by_request[PARENT][None].cost_usd == pytest.approx(0.02)
    for rid in (SUB1_RID, SUB2_RID):
        bucket = result.by_request[rid][None]
        assert bucket.cost_usd == 0 and bucket.complete is False
    # tokens: parent + both subagents, each counted once
    assert _current_tokens(totals, records) == {
        "input": 260 + 340 + 80, "output": 130 + 145 + 15,
        "cache_read": 2500 + 700, "cache_write": 500 + 700}


# --------------------------------------------------------------- (c) hook mode


def test_hook_emits_parent_and_subagents_then_only_changed(monkeypatch, tmp_path):
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    first = _records(sink_path)
    assert [r["request_id"] for r in first] == [PARENT, SUB1_RID, SUB2_RID]
    assert all(r["attempt"] == 1 and "supersedes" not in r for r in first)

    # an identical second run re-emits only the parent
    assert _hook(monkeypatch, root, sink_path) == 0
    second = _records(sink_path)[3:]
    assert [r["request_id"] for r in second] == [PARENT]
    assert second[0]["attempt"] == 2
    assert second[0]["supersedes"] == first[0]["alr_id"]

    # a subagent that grew is re-emitted, chained to ITS previous record
    sub2 = root / "demo-project" / SUB2_REL
    with sub2.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "type": "assistant", "sessionId": PARENT, "isSidechain": True,
            "timestamp": "2026-01-07T14:02:30.000Z",
            "message": {"id": "msg_sub2_002", "model": "demo-model-small",
                        "usage": {"input_tokens": 5, "output_tokens": 5}},
        }) + "\n")
    assert _hook(monkeypatch, root, sink_path, "--event", "SessionEnd", "--event", "Stop") == 0
    third = _records(sink_path)[4:]
    assert [r["request_id"] for r in third] == [PARENT, SUB2_RID]
    assert third[0]["attempt"] == 3 and third[0]["supersedes"] == second[0]["alr_id"]
    assert third[1]["attempt"] == 2 and third[1]["supersedes"] == first[2]["alr_id"]
    assert third[1]["tokens"] == {"input": 85, "output": 20}


def test_hook_parent_record_is_unchanged_by_the_layout(monkeypatch, tmp_path):
    """The PARENT's record and lineage are exactly what they were before
    subagents were emitted (pinned field by field)."""
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    assert _hook(monkeypatch, root, sink_path) == 0
    parents = [r for r in _records(sink_path) if r["request_id"] == PARENT]
    assert len(parents) == 2
    expected = {
        "alr_schema": "alr/0.1", "request_id": PARENT, "agent_id": "test-agent",
        "outcome": "ok", "finished_at": "2026-01-07T14:03:06+00:00",
        "tokens": {"input": 260, "output": 130, "cache_read": 2500, "cache_write": 500},
        "cost_usd": 0.02, "cost_is_partial": False, "pricing_source": "harness_reported",
        "synthetic": False, "runtime": "cli", "model": "demo-model-large",
        "models": ["demo-model-large"], "harness": "claude-code", "harness_version": "2.1.0",
        "started_at": "2026-01-07T14:00:00+00:00", "wall_ms": 186000, "turns": 1,
        "tool_call_count": 1, "session_id": PARENT, "origin_kind": "human", "attempt": 1,
        "provider": "anthropic",  # hook mode, no CLAUDE_CODE_USE_* switch
    }
    for record, attempt in zip(parents, (1, 2)):
        body = {k: v for k, v in record.items() if k not in ("alr_id", "emitted_at",
                                                               "supersedes")}
        assert body == {**expected, "attempt": attempt}
    assert "supersedes" not in parents[0]
    assert parents[1]["supersedes"] == parents[0]["alr_id"]
    # no link ever crosses between the parent's series and a subagent's
    parent_ids = {r["alr_id"] for r in parents}
    for record in _records(sink_path):
        if record["request_id"] != PARENT:
            assert record.get("supersedes") not in parent_ids


def test_hook_subagents_guarded_separately(monkeypatch, tmp_path, capsys):
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    real_parse = claude_code.parse_subagent_transcript

    def flaky(path, parent, agent, **kwargs):
        if agent == SUB1:
            raise RuntimeError("simulated read failure")
        return real_parse(path, parent, agent, **kwargs)

    monkeypatch.setattr(claude_code, "parse_subagent_transcript", flaky)
    assert _hook(monkeypatch, root, sink_path) == 0
    assert [r["request_id"] for r in _records(sink_path)] == [PARENT, SUB2_RID]
    err = capsys.readouterr().err
    assert "(RuntimeError); skipping" in err and "simulated read failure" not in err


def test_hook_without_subagents_dir_emits_only_the_parent(monkeypatch, tmp_path):
    root = _projects(tmp_path)
    shutil.rmtree(root / "demo-project" / PARENT)
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    assert [r["request_id"] for r in _records(sink_path)] == [PARENT]


def test_sink_last_records_index(tmp_path):
    from alr_emit import JsonlSink, build_record

    base = dict(agent_id="a", outcome="ok", finished_at="2026-01-06T00:00:00+00:00",
                cost_usd=None, pricing_source="unknown")
    sink = JsonlSink(tmp_path / "records.jsonl")
    assert sink.last_records() == {}  # missing file is an empty index
    first = build_record(request_id="r-1", alr_id="x1", harness="h", **base)
    second = build_record(request_id="r-1", alr_id="x2", harness="h", **base)
    other = build_record(request_id="r-2", alr_id="y1", harness="g", **base)
    for document in (first, second, other):
        sink(document)
    sink({"alr_schema": "alr-grade/0.1", "request_id": "r-1"})  # not a record
    assert sink.last_records() == {"r-1": second, "r-2": other}
    assert sink.last_records("h") == {"r-1": second}


# ------------------------------------------------- (d) foreign sessionId skip


def test_foreign_session_subagent_is_skipped(monkeypatch, tmp_path, capsys):
    root = _projects(tmp_path)
    _rewrite_session(root / "demo-project" / SUB1_REL, "99999999-8888-7777-6666-555555555555")

    sink_path = tmp_path / "backfill.jsonl"
    assert _backfill(root, sink_path) == 0
    rids = sorted(r["request_id"] for r in _records(sink_path))
    assert rids == sorted([PARENT, SUB2_RID])  # booked under NEITHER id
    assert f"(ForeignSubagentTranscript in ...ts{os.sep}agent-a" in capsys.readouterr().err

    sink_path = tmp_path / "hook.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    assert [r["request_id"] for r in _records(sink_path)] == [PARENT, SUB2_RID]
    assert f"(ForeignSubagentTranscript in ...ts{os.sep}agent-a" in capsys.readouterr().err


# ------------------------------------------ (e) legacy inline sidechain layout


def test_inline_sidechain_still_counted(tmp_path):
    root = tmp_path / "projects" / "demo"
    root.mkdir(parents=True)
    shutil.copy(TRAPS, root / "bbbbbbbb-cccc-dddd-eeee-ffffffffffff.jsonl")
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(tmp_path / "projects", sink_path) == 0
    (record,) = _records(sink_path)
    assert record["request_id"] == "11111111-2222-3333-4444-555555555555"
    assert record["tokens"]["output"] == 20 + 8 + 33  # sidechain message included
    assert set(record["models"]) == {"demo-model-large", "demo-model-small"}
    direct = record_from_transcript(parse_transcript(TRAPS), agent_id="test-agent")
    assert direct["request_id"] == record["request_id"]
    assert direct["tokens"] == record["tokens"]


# ---------------------------------------------- (f) every record validates


@spec_tools_present
def test_every_emitted_record_validates_as_a_set(monkeypatch, tmp_path):
    pytest.importorskip("jsonschema")
    validate = _load_tool("validate")
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    assert _hook(monkeypatch, root, sink_path) == 0
    assert _backfill(root, sink_path) == 0
    records = _records(sink_path)
    assert len(records) == 3 + 1 + 3
    for record in records:
        assert validate_record(record) == (True, "")
    out = io.StringIO()
    assert validate.main([str(sink_path)], out=out) == 0, out.getvalue()
    assert out.getvalue().strip().splitlines()[-1] == f"{len(records)} valid, 0 invalid"


# =================================================================== subagent layouts
# Dedup against the parent, cost, backfill routing, the first-emit race, an
# unparseable parent and SubagentStop.

PROJECT = "demo-project"


def _sub_path(root: Path, rel: Path) -> Path:
    return root / PROJECT / rel


def _line(**fields) -> str:
    base = {"sessionId": PARENT, "isSidechain": True, "version": "2.1.0"}
    base.update(fields)
    return json.dumps(base)


def _write_sub(path: Path, messages, ts0="2026-01-07T14:00:20.000Z") -> None:
    """A synthetic subagent transcript: one prompt, then (id, input, output) messages."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [_line(type="user", timestamp=ts0,
                  message={"role": "user", "content": "probe task placeholder"})]
    for i, (mid, inp, out) in enumerate(messages):
        rows.append(_line(type="assistant", timestamp=f"2026-01-07T14:00:{30 + i}.000Z",
                          message={"id": mid, "model": "demo-model-small",
                                   "usage": {"input_tokens": inp, "output_tokens": out}}))
    path.write_text("\n".join(rows) + "\n")


def _inline_into_parent(root: Path, mids: set[str], parent_cost=None) -> None:
    """Older builds: the subagent's messages ALSO inline in the parent."""
    ppath = root / PROJECT / f"{PARENT}.jsonl"
    spath = _sub_path(root, SUB1_REL)
    sub_lines = [json.loads(x) for x in spath.read_text().splitlines()]
    plines = [json.loads(x) for x in ppath.read_text().splitlines()]
    extra = [x for x in sub_lines
             if x.get("type") == "assistant" and x["message"]["id"] in mids]
    if parent_cost is not None:
        for x in plines:
            if x.get("type") == "result":
                x["total_cost_usd"] = parent_cost
    ppath.write_text("\n".join(json.dumps(x) for x in plines[:2] + extra + plines[2:]) + "\n")


# ------------------------------------------------- dedup against the parent


def test_backfill_drops_messages_the_parent_carries(tmp_path, capsys):
    root = _projects(tmp_path)
    _inline_into_parent(root, {"msg_sub1_001"})
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    by_rid = {r["request_id"]: r for r in _records(sink_path)}
    sub1 = by_rid[SUB1_RID]
    assert sub1["tokens"] == {"input": 40, "output": 120, "cache_read": 700}
    assert sub1["tool_call_count"] == 0  # the tool_use was in msg_sub1_001
    assert sub1["turns"] == 1  # its turn still has a kept reply
    assert by_rid[SUB2_RID]["tokens"] == {"input": 80, "output": 15}
    assert "1 message(s) already in the parent transcript dropped" in capsys.readouterr().err


@spec_tools_present
def test_each_message_id_counted_once_across_records(tmp_path):
    totals = _load_tool("totals")
    root = _projects(tmp_path)
    _inline_into_parent(root, {"msg_sub1_001"})
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    assert _current_tokens(totals, _records(sink_path)) == {
        "input": 680, "output": 290, "cache_read": 3200, "cache_write": 1200}


def test_hook_dedups_against_the_parsed_parent(monkeypatch, tmp_path, capsys):
    root = _projects(tmp_path)
    _inline_into_parent(root, {"msg_sub1_001", "msg_sub1_002"})
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    by_rid = {r["request_id"]: r for r in _records(sink_path)}
    sub1 = by_rid[SUB1_RID]
    # fully inline: nothing left to count, and its only turn had no kept reply
    assert sub1["tokens"] == {}
    assert sub1["turns"] == 0 and sub1["tool_call_count"] == 0
    assert "model" not in sub1 and "models" not in sub1
    assert "2 message(s) already in the parent transcript dropped" in capsys.readouterr().err


def test_backfill_without_parent_transcript_drops_nothing(tmp_path):
    root = _projects(tmp_path)
    _inline_into_parent(root, {"msg_sub1_001"})
    (root / PROJECT / f"{PARENT}.jsonl").unlink()
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    by_rid = {r["request_id"]: r for r in _records(sink_path)}
    assert set(by_rid) == {SUB1_RID, SUB2_RID}
    assert by_rid[SUB1_RID]["tokens"] == {"input": 340, "output": 145, "cache_read": 700,
                                          "cache_write": 700}


# ---------------------------------- subagent records never carry a cost


def test_subagent_result_line_cost_is_ignored(tmp_path):
    # the sub1 fixture keeps a result line (total_cost_usd 0.005) to prove this
    assert '"total_cost_usd":0.005' in _sub_path(LAYOUT, SUB1_REL).read_text()
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    sub1 = {r["request_id"]: r for r in _records(sink_path)}[SUB1_RID]
    assert sub1["cost_usd"] is None
    assert sub1["pricing_source"] == "unknown"
    assert sub1["tokens"]["output"] == 145  # its labor still counts


@spec_tools_present
@pytest.mark.parametrize("case", ["inclusive-parent", "inline-and-inclusive"])
def test_cost_total_is_the_parent_figure(tmp_path, case):
    """Whatever the layout, the session total is counted once."""
    totals = _load_tool("totals")
    root = _projects(tmp_path)
    if case == "inclusive-parent":
        _inline_into_parent(root, set(), parent_cost=0.028)
        expected = 0.028
    else:
        _inline_into_parent(root, {"msg_sub1_001", "msg_sub1_002"}, parent_cost=0.025)
        expected = 0.025
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    result = totals.effective_costs(_records(sink_path))
    total = sum(b.cost_usd for buckets in result.by_request.values() for b in buckets.values())
    assert total == pytest.approx(expected)


# ------------------------------------------- backfill routing by path


def test_root_above_a_dir_named_subagents(tmp_path):
    """A backup root holding <...>/subagents/.claude/projects/."""
    scan = tmp_path / "scan"
    projects = scan / "subagents" / ".claude" / "projects"
    projects.parent.mkdir(parents=True)
    shutil.copytree(LAYOUT, projects)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(scan, sink_path) == 0
    assert sorted(r["request_id"] for r in _records(sink_path)) == sorted(
        [PARENT, SUB1_RID, SUB2_RID])
    # and rooted at the projects dir under it
    sink_path = tmp_path / "records-a.jsonl"
    assert _backfill(projects, sink_path) == 0
    assert len(_records(sink_path)) == 3


def test_root_below_a_sessions_subagents_dir(tmp_path):
    """The layout is still seen when the root is inside subagents/."""
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root / PROJECT / PARENT / "subagents" / "workflows", sink_path) == 0
    assert [r["request_id"] for r in _records(sink_path)] == [SUB2_RID]


def test_nested_and_stray_subagent_paths(tmp_path, capsys):
    root = _projects(tmp_path)
    session = root / PROJECT / PARENT
    # a subagent's own subagents/ dir, and a deep workflow path
    _write_sub(session / "subagents" / f"agent-{SUB1}" / "subagents" / "agent-n1.jsonl",
               [("msg_n1", 10, 1)])
    _write_sub(session / "subagents" / "workflows" / "run-0002" / "inner" / "agent-n2.jsonl",
               [("msg_n2", 20, 2)])
    # a subagents/ dir at project level has no session: skipped
    _write_sub(root / PROJECT / "subagents" / "agent-stray.jsonl", [("m_stray", 1, 1)])
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    assert sorted(r["request_id"] for r in _records(sink_path)) == sorted(
        [PARENT, SUB1_RID, SUB2_RID, f"{PARENT}:sub:n1", f"{PARENT}:sub:n2"])
    assert "agent-stray.jsonl" in capsys.readouterr().err


# ------------------------------------------------ the first-emit race


class _FixedStdin:
    """A stdin every thread can read the same hook event from."""

    def __init__(self, text: str) -> None:
        self.text = text

    def read(self, *_args) -> str:
        return self.text


def _race_hooks(monkeypatch, root: Path, sink_path: Path, threads: int) -> list[int]:
    """Run ``threads`` hook emits at once; each pauses after reading the lineage
    so that, without a lock, all of them read the sink before any writes."""
    barrier = threading.Barrier(threads)
    real_lineage = JsonlSink.lineage

    def paused_lineage(self, harness=None):
        index = real_lineage(self, harness)
        try:
            barrier.wait(timeout=0.5)
        except threading.BrokenBarrierError:
            pass
        return index

    monkeypatch.setattr(JsonlSink, "lineage", paused_lineage)
    event = json.loads((FIXTURES / "hook-event-sessionend.json").read_text())
    event.update(session_id=PARENT, transcript_path=str(root / PROJECT / f"{PARENT}.jsonl"))
    monkeypatch.setattr("sys.stdin", _FixedStdin(json.dumps(event)))
    codes: list[int] = []

    def run() -> None:
        codes.append(main(["--sink", str(sink_path), "--agent-id", "test-agent", "--grain", "session"]))

    workers = [threading.Thread(target=run) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    return codes


@spec_tools_present
@pytest.mark.parametrize("threads", [2, 8])
def test_concurrent_first_emits_are_counted_once(monkeypatch, tmp_path, threads):
    from alr_emit import sink as sink_module

    if not getattr(sink_module, "LOCK_AVAILABLE", True):
        pytest.skip("no advisory file lock on this platform")
    totals = _load_tool("totals")
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    assert _race_hooks(monkeypatch, root, sink_path, threads) == [0] * threads
    records = _records(sink_path)
    current = totals.resolve(records).current
    per_request: dict[str, int] = {}
    for record in records:
        if record["alr_id"] in current:
            per_request[record["request_id"]] = per_request.get(record["request_id"], 0) + 1
    assert per_request == {PARENT: 1, SUB1_RID: 1, SUB2_RID: 1}
    parents = [r for r in records if r["request_id"] == PARENT]
    assert [r["attempt"] for r in parents] == list(range(1, threads + 1))
    assert sum(1 for r in records if r["request_id"] != PARENT) == 2  # once each
    total = sum(b.cost_usd for bs in totals.effective_costs(records).by_request.values()
                for b in bs.values())
    assert total == pytest.approx(0.02)


def _hold_sink_lock(sink_path: Path):
    """Take the sink's sidecar lock from outside the emitter (as a backfill would)."""
    fcntl = pytest.importorskip("fcntl")
    sink_path.parent.mkdir(parents=True, exist_ok=True)
    fh = (sink_path.parent / (sink_path.name + ".lock")).open("a", encoding="utf-8")
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
    return fh


@pytest.mark.parametrize("event", ["SessionEnd", "SubagentStop"])
def test_hook_lock_wait_is_bounded(monkeypatch, tmp_path, capsys, event):
    """A hook that meets a held lock (a long backfill) gives up after
    $ALR_EMIT_LOCK_TIMEOUT_S, emits nothing, notes it and exits 0; it
    never stalls the session and never emits unlocked."""
    import time

    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    sink_path.write_text("")
    monkeypatch.setenv("ALR_EMIT_LOCK_TIMEOUT_S", "0.3")

    def fire() -> int:
        if event == "SessionEnd":
            return _hook(monkeypatch, root, sink_path)
        return _subagent_stop(monkeypatch, root, sink_path, SUB1, SUB1_REL)

    held = _hold_sink_lock(sink_path)
    codes: list[int] = []
    worker = threading.Thread(target=lambda: codes.append(fire()), daemon=True)
    started = time.monotonic()
    try:
        worker.start()
        worker.join(timeout=3.0)
        elapsed = time.monotonic() - started
        assert not worker.is_alive(), "hook blocked on the sink lock"
    finally:
        held.close()  # releases the lock (and frees a blocked old-code hook)
        worker.join(timeout=5.0)
    assert codes == [0]
    assert 0.25 <= elapsed < 3.0
    assert sink_path.read_text() == ""  # nothing emitted, locked or not
    err = capsys.readouterr().err
    assert "sink lock busy" in err and PARENT in err

    # lock free again: the same hook emits
    assert fire() == 0
    expected = [PARENT, SUB1_RID, SUB2_RID] if event == "SessionEnd" else [SUB1_RID]
    assert [r["request_id"] for r in _records(sink_path)] == expected


def test_lock_timeout_env_parsing(monkeypatch):
    from alr_emit.adapters.claude_code import hook_lock_timeout

    for value, expected in (("0.3", 0.3), ("5", 5.0), ("junk", 10.0), ("-1", 10.0),
                            ("nan", 10.0), ("", 10.0)):
        monkeypatch.setenv("ALR_EMIT_LOCK_TIMEOUT_S", value)
        assert hook_lock_timeout() == expected
    monkeypatch.delenv("ALR_EMIT_LOCK_TIMEOUT_S")
    assert hook_lock_timeout() == 10.0


# =================================================================== the hook lock
# The transcript is parsed at lock time; without fcntl the lock is a no-op; a
# multi-process first-emit race counts once; a timeout of 0 is one attempt.
# Child processes are bounded.

needs_flock = pytest.mark.skipif(
    importlib.util.find_spec("fcntl") is None, reason="no advisory file lock (fcntl)"
)

# A hook process. It writes READY just before it asks for the sink lock and
# then waits for GO, so the test sequences hooks deterministically. With
# DELAY > 0 it also sleeps after reading the lineage (widens a race window).
_HOOK_CHILD = r"""
import io, os, sys, time
emit, sink, event, ready, go, delay = sys.argv[1:7]
sys.path.insert(0, emit)
from alr_emit import sink as S
from alr_emit.adapters.claude_code import main
real_locked, real_lineage = S.JsonlSink.locked, S.JsonlSink.lineage
def gated(self, timeout=None):
    with open(ready, "w") as fh:
        fh.write("waiting")
    while not os.path.exists(go):
        time.sleep(0.005)
    return real_locked(self, timeout)
def slow(self, harness=None):
    index = real_lineage(self, harness)
    time.sleep(float(delay))
    return index
S.JsonlSink.locked = gated
S.JsonlSink.lineage = slow
sys.stdin = io.StringIO(event)
sys.exit(main(["--sink", sink, "--agent-id", "test-agent", "--grain", "session",
               "--event", "SessionEnd", "--event", "Stop"]))
"""


def _spawn_hook(root: Path, sink_path: Path, tag: str, go: Path, delay: float = 0.0):
    event = json.loads((FIXTURES / "hook-event-sessionend.json").read_text())
    event.update(session_id=PARENT, transcript_path=str(root / PROJECT / f"{PARENT}.jsonl"),
                 hook_event_name="Stop")
    ready = sink_path.parent / f"ready-{tag}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("ALR_EMIT_")}
    env["ALR_EMIT_LOCK_TIMEOUT_S"] = "30"
    # The test home guard starts no child without these (each a fresh scratch place;
    # the hook writes to --sink).
    env["ALR_EMIT_HOME"] = str(sink_path.parent / f"emit-home-{tag}")
    env["ALR_EMIT_SINK"] = str(sink_path)
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOOK_CHILD, str(PACKAGE_ROOT), str(sink_path),
         json.dumps(event), str(ready), str(go), str(delay)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env)
    return proc, ready


def _wait_for(path: Path, procs, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > deadline or any(p.poll() is not None for p in procs):
            _kill(procs)
            pytest.fail(f"child never reached {path.name}")
        time.sleep(0.01)


def _kill(procs) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()


def _finish(procs, seconds: float = 60.0) -> list[int]:
    codes = []
    try:
        for proc in procs:
            proc.communicate(timeout=seconds)
            codes.append(proc.returncode)
    except subprocess.TimeoutExpired:
        _kill(procs)
        pytest.fail("hook process did not finish")
    return codes


def _append_parent_turn(root: Path) -> None:
    with (root / PROJECT / f"{PARENT}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "type": "assistant", "sessionId": PARENT, "timestamp": "2026-01-07T14:04:00.000Z",
            "message": {"id": "msg_parent_new", "model": "demo-model-large",
                        "usage": {"input_tokens": 1000, "output_tokens": 1000}},
        }) + "\n")


@needs_flock
def test_last_hook_to_hold_the_lock_states_the_freshest_transcript(tmp_path):
    """Made deterministic: hook A starts, a turn is appended, hook B
    starts, the lock is released, B then A take it. A holds the lock last,
    so A's record is current, and it must be the post-turn one."""
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    held = _hold_sink_lock(sink_path)
    procs = []
    try:
        proc_a, ready_a = _spawn_hook(root, sink_path, "a", tmp_path / "go-a")
        procs.append(proc_a)
        _wait_for(ready_a, procs)  # A is about to take the lock
        _append_parent_turn(root)  # a new turn lands
        proc_b, ready_b = _spawn_hook(root, sink_path, "b", tmp_path / "go-b")
        procs.append(proc_b)
        _wait_for(ready_b, procs)
    finally:
        held.close()  # release the lock
    (tmp_path / "go-b").write_text("go")
    assert _finish([proc_b]) == [0]
    (tmp_path / "go-a").write_text("go")
    assert _finish([proc_a]) == [0]

    parents = [r for r in _records(sink_path) if r["request_id"] == PARENT]
    assert len(parents) == 2
    current = parents[-1]  # A's, superseding B's
    assert current["supersedes"] == parents[0]["alr_id"]
    assert current["tokens"]["output"] == 130 + 1000  # post-turn, never 130
    assert current["finished_at"] == "2026-01-07T14:04:00+00:00"


def test_older_restatement_never_supersedes(monkeypatch, tmp_path, capsys):
    """Defence in depth: under the lock, a transcript that ends EARLIER than
    the current record for its request_id is not emitted."""
    root = _projects(tmp_path)
    parent_path = root / PROJECT / f"{PARENT}.jsonl"
    sub2_path = _sub_path(root, SUB2_REL)
    old_parent, old_sub2 = parent_path.read_text(), sub2_path.read_text()
    _append_parent_turn(root)
    with sub2_path.open("a", encoding="utf-8") as fh:
        fh.write(_line(type="assistant", timestamp="2026-01-07T14:02:30.000Z",
                       message={"id": "msg_sub2_002", "model": "demo-model-small",
                                "usage": {"input_tokens": 5, "output_tokens": 5}}) + "\n")
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    assert len(_records(sink_path)) == 3
    before = sink_path.read_text()
    parent_path.write_text(old_parent)  # stale copies of both transcripts
    sub2_path.write_text(old_sub2)
    capsys.readouterr()
    assert _hook(monkeypatch, root, sink_path) == 0
    assert sink_path.read_text() == before  # neither stale restatement written
    err = capsys.readouterr().err
    assert err.count("older than its current record") == 2


def test_without_fcntl_lock_is_a_noop_and_emits(monkeypatch, tmp_path):
    """The no-fcntl fallback (Windows): locked() does nothing and the hook
    still emits. Kills the mutant that deletes the fallback."""
    from alr_emit import sink as sink_module

    monkeypatch.setattr(sink_module, "fcntl", None)
    monkeypatch.setattr(sink_module, "LOCK_AVAILABLE", False)
    sink_path = tmp_path / "records.jsonl"
    with JsonlSink(sink_path).locked():
        pass
    with JsonlSink(sink_path).locked(timeout=0):
        pass
    assert not (tmp_path / "records.jsonl.lock").exists()
    root = _projects(tmp_path)
    assert _hook(monkeypatch, root, sink_path) == 0
    assert [r["request_id"] for r in _records(sink_path)] == [PARENT, SUB1_RID, SUB2_RID]


@needs_flock
@spec_tools_present
@pytest.mark.parametrize("processes", [2, 8])
def test_multiprocess_first_emit_race_counted_once(tmp_path, processes):
    """Real processes released together on a first emit, each slowed
    after its lineage read. With the lock, every request is current once."""
    totals = _load_tool("totals")
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    go = tmp_path / "go"
    procs, readies = [], []
    for i in range(processes):
        proc, ready = _spawn_hook(root, sink_path, str(i), go, delay=0.3)
        procs.append(proc)
        readies.append(ready)
    for ready in readies:
        _wait_for(ready, procs)
    go.write_text("go")
    assert _finish(procs) == [0] * processes
    records = _records(sink_path)
    current = totals.resolve(records).current
    per_request: dict[str, int] = {}
    for record in records:
        if record["alr_id"] in current:
            per_request[record["request_id"]] = per_request.get(record["request_id"], 0) + 1
    assert per_request == {PARENT: 1, SUB1_RID: 1, SUB2_RID: 1}
    assert sorted(r["attempt"] for r in records if r["request_id"] == PARENT) == list(
        range(1, processes + 1))
    cost = sum(b.cost_usd for bs in totals.effective_costs(records).by_request.values()
               for b in bs.values())
    assert cost == pytest.approx(0.02)
    assert _current_tokens(totals, records) == {
        "input": 680, "output": 290, "cache_read": 3200, "cache_write": 1200}


@needs_flock
def test_zero_timeout_is_exactly_one_attempt(monkeypatch, tmp_path, capsys):
    import types

    from alr_emit import sink as sink_module
    from alr_emit.sink import SinkLockTimeout

    real = sink_module.fcntl
    attempts: list[int] = []

    def counting_flock(fd, op):
        if op & real.LOCK_NB:
            attempts.append(op)
        return real.flock(fd, op)

    monkeypatch.setattr(sink_module, "fcntl", types.SimpleNamespace(
        LOCK_EX=real.LOCK_EX, LOCK_NB=real.LOCK_NB, LOCK_UN=real.LOCK_UN, flock=counting_flock))
    sink_path = tmp_path / "records.jsonl"
    held = _hold_sink_lock(sink_path)
    try:
        started = time.monotonic()
        with pytest.raises(SinkLockTimeout):
            with JsonlSink(sink_path).locked(timeout=0):
                pytest.fail("entered the block without the lock")
        assert time.monotonic() - started < 0.04  # no poll sleep
        assert len(attempts) == 1
        # the same through the hook and the environment
        monkeypatch.setenv("ALR_EMIT_LOCK_TIMEOUT_S", "0")
        attempts.clear()
        assert _hook(monkeypatch, _projects(tmp_path), sink_path) == 0
        assert len(attempts) == 1
        assert not sink_path.exists()
        assert "sink lock busy" in capsys.readouterr().err
    finally:
        held.close()


# =================================================================== older restatements
# Backfill applies the older-restatement guard, against the sink and against
# its own run, and only a transcript-derived end can block a restatement.


def _current_parent(sink_path: Path) -> dict:
    """The parent's current record: the last in file order (all writes are locked)."""
    return [r for r in _records(sink_path) if r["request_id"] == PARENT][-1]


def test_backfill_of_a_restored_backup_never_supersedes(monkeypatch, tmp_path, capsys):
    """A hook records the fresh session; the transcripts are then
    restored from an older backup and backfilled."""
    root = _projects(tmp_path)
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)  # the backup predates the next turn
    _append_parent_turn(root)
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    assert _current_parent(sink_path)["tokens"]["output"] == 1130
    shutil.rmtree(root)
    shutil.copytree(backup, root)  # disk loss: restored from the backup
    capsys.readouterr()
    assert _backfill(root, sink_path) == 0
    assert _current_parent(sink_path)["tokens"]["output"] == 1130
    captured = capsys.readouterr()
    assert "older than its current record" in captured.err
    assert "1 older restatement(s) refused" in captured.out


def test_backfill_refuses_an_older_duplicate_in_the_same_run(tmp_path, capsys):
    """One backfill meets a fresh copy, then (sorting later) an older
    duplicate of the same session."""
    root = tmp_path / "projects"
    shutil.copytree(LAYOUT / PROJECT, root / "a-project")
    with (root / "a-project" / f"{PARENT}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "type": "assistant", "sessionId": PARENT, "timestamp": "2026-01-07T14:04:00.000Z",
            "message": {"id": "msg_parent_new", "model": "demo-model-large",
                        "usage": {"input_tokens": 1000, "output_tokens": 1000}},
        }) + "\n")
    (root / "b-project-copy").mkdir()
    shutil.copy(LAYOUT / PROJECT / f"{PARENT}.jsonl", root / "b-project-copy")
    sink_path = tmp_path / "records.jsonl"
    assert _backfill(root, sink_path) == 0
    parents = [r for r in _records(sink_path) if r["request_id"] == PARENT]
    assert len(parents) == 1  # the older duplicate is not written
    assert parents[0]["tokens"]["output"] == 1130
    captured = capsys.readouterr()
    assert captured.err.count("older than its current record") == 1
    assert "emitted 3 record(s) from 4 transcript(s)" in captured.out
    assert "1 older restatement(s) refused" in captured.out


def test_an_emission_time_end_never_blocks_a_restatement(monkeypatch, tmp_path):
    """The first emit sees no timestamped line, so its finished_at is
    the emission time; the full transcript (real, earlier times) must still
    restate it."""
    root = _projects(tmp_path)
    parent_path = root / PROJECT / f"{PARENT}.jsonl"
    full = parent_path.read_text()
    first_two = [json.loads(x) for x in full.splitlines()[:2]]
    parent_path.write_text("\n".join(
        json.dumps({k: v for k, v in x.items() if k != "timestamp"}) for x in first_two) + "\n")
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    first = _current_parent(sink_path)
    assert "started_at" not in first and first["tokens"]["output"] == 40
    parent_path.write_text(full)  # the rest of the session, timestamps 2026-01-07
    assert _hook(monkeypatch, root, sink_path) == 0
    current = _current_parent(sink_path)
    assert current["tokens"]["output"] == 130
    assert current["supersedes"] == first["alr_id"]


# --------------------------------------------- an unparseable parent


def test_unparseable_parent_still_emits_subagents(monkeypatch, tmp_path, capsys):
    root = _projects(tmp_path)
    (root / PROJECT / f"{PARENT}.jsonl").write_text("not json\n")
    sink_path = tmp_path / "records.jsonl"
    assert _hook(monkeypatch, root, sink_path) == 0
    records = _records(sink_path)
    assert [r["request_id"] for r in records] == [SUB1_RID, SUB2_RID]
    assert records[0]["tokens"]["input"] == 340  # nothing dropped
    assert "no parseable session" in capsys.readouterr().err


# ------------------------------------------------------- SubagentStop


def _subagent_stop(monkeypatch, root: Path, sink_path: Path, agent: str, rel: Path,
                   events=("SubagentStop",)) -> int:
    event = {
        "session_id": PARENT,
        "transcript_path": str(root / PROJECT / f"{PARENT}.jsonl"),
        "cwd": "/tmp/demo-project",
        "hook_event_name": "SubagentStop",
        "stop_hook_active": False,
        "agent_id": agent,
        "agent_transcript_path": str(_sub_path(root, rel)),
        "agent_type": "general-purpose",
        "last_assistant_message": "last message placeholder",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    flags = [arg for name in events for arg in ("--event", name)]
    return main(["--sink", str(sink_path), "--agent-id", "test-agent", "--grain", "session", *flags])


def test_subagent_stop_emits_one_subagent_record(monkeypatch, tmp_path):
    root = _projects(tmp_path)
    _inline_into_parent(root, {"msg_sub1_001"})
    sink_path = tmp_path / "records.jsonl"
    assert _subagent_stop(monkeypatch, root, sink_path, SUB1, SUB1_REL) == 0
    (record,) = _records(sink_path)
    assert record["request_id"] == SUB1_RID and record["session_id"] == PARENT
    assert record["tokens"] == {"input": 40, "output": 120, "cache_read": 700}
    assert record["cost_usd"] is None and record["pricing_source"] == "unknown"
    text = sink_path.read_text()
    assert "general-purpose" not in text and "last message placeholder" not in text
    assert validate_record(record) == (True, "")
    # unchanged: a repeat is not re-emitted
    assert _subagent_stop(monkeypatch, root, sink_path, SUB1, SUB1_REL) == 0
    assert len(_records(sink_path)) == 1


def test_subagent_stop_skips_mismatch_foreign_and_unconfigured(monkeypatch, tmp_path,
                                                                capsys):
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    # agent_id disagrees with the file's agent-<id> name
    assert _subagent_stop(monkeypatch, root, sink_path, SUB2, SUB1_REL) == 0
    assert "does not match" in capsys.readouterr().err
    # foreign sessionId
    _rewrite_session(_sub_path(root, SUB1_REL), "99999999-8888-7777-6666-555555555555")
    assert _subagent_stop(monkeypatch, root, sink_path, SUB1, SUB1_REL) == 0
    assert f"(ForeignSubagentTranscript in ...ts{os.sep}agent-a" in capsys.readouterr().err
    # not configured: SessionEnd-only ignores the event
    assert _subagent_stop(monkeypatch, root, sink_path, SUB2, SUB2_REL,
                          events=("SessionEnd",)) == 0
    assert not sink_path.exists()


def test_subagent_stop_and_session_end_are_idempotent(monkeypatch, tmp_path):
    root = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    both = ("SessionEnd", "SubagentStop")
    assert _subagent_stop(monkeypatch, root, sink_path, SUB1, SUB1_REL, both) == 0
    assert _hook(monkeypatch, root, sink_path, "--event", "SessionEnd",
                 "--event", "SubagentStop") == 0
    # SessionEnd's sweep skips the subagent SubagentStop already emitted
    assert [r["request_id"] for r in _records(sink_path)] == [SUB1_RID, PARENT, SUB2_RID]
    assert _subagent_stop(monkeypatch, root, sink_path, SUB2, SUB2_REL, both) == 0
    assert len(_records(sink_path)) == 3
    assert all(r["attempt"] == 1 for r in _records(sink_path))
