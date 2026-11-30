"""Claude Code 2.1.296: the adapter against REAL output (captured 2026-10-12).

``fixtures/claude-code/real-2.1.296/`` holds two real session transcripts
(one with a general-purpose subagent in the per-file layout) and the
records hook mode made from them BEFORE the cost-state fix (cost null);
``fixtures/claude-p/result-2.1.296*.json`` are the matching
``claude -p --output-format json`` result objects. Model:
claude-sonnet-5-5.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import validate_record
from alr_emit.adapters import claude_code
from alr_emit.adapters.claude_code import (
    main,
    parse_subagent_transcript,
    parse_transcript,
    record_from_print_result,
    record_from_transcript,
)

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures"
REAL = FIXTURES / "claude-code" / "real-2.1.296"
HOOK_RECORDS = REAL / "records-emitted-by-hook-mode.jsonl"
CLAUDE_P = FIXTURES / "claude-p"

PLAIN = "186d4864-6b53-4682-afcf-ac30c82dda22"
WITH_SUB = "0826d736-3a8a-4a5d-8caf-3644acebf8e8"
AGENT = "aa6e8fb9a5aec7ca1"
SUB_RID = f"{WITH_SUB}:sub:{AGENT}"
SUB_PATH = REAL / WITH_SUB / "subagents" / f"agent-{AGENT}.jsonl"
MODEL = "claude-sonnet-5-5"

# The harness-reported totals (cost-state totalCostUSD == the claude -p
# result's total_cost_usd, for both sessions).
PLAIN_COST = 0.0140292
WITH_SUB_COST = 0.0230513

# Line types 2.1.296 writes that carry no usage; the parser reads past them.
NEW_LINE_TYPES = {"queue-operation", "attachment", "atis-latch", "last-prompt", "cost-state"}

# claude -p result keys and usage keys new on 2.1.296; none is an alr/0.1
# field, except that modelUsage's ``provider`` maps onto the record's
# ``provider`` (``firstParty`` -> ``anthropic``).
NEW_RESULT_KEYS = {
    "subagent_stats", "permission_denials", "safety_stops", "terminal_reason",
    "fast_mode_state", "fast_mode_disabled_reason", "queued_turn_count",
    "result_index", "ttft_ms", "ttft_stream_ms", "time_to_request_ms",
    "first_content_frame_ms", "api_error_status", "uuid",
}
NEW_USAGE_KEYS = {
    "iterations", "output_tokens_details", "server_tool_use", "cache_creation",
    "service_tier", "speed", "inference_geo", "fallback_credit",
}
NEW_MODEL_USAGE_KEYS = {
    "canonicalModel", "provider", "costBasis", "contextWindow", "maxOutputTokens",
    "thinkingTokens", "webSearchRequests",
}

# Sonnet 5.5 list prices, USD per million tokens: the operator's pricing
# table row for claude-sonnet-5-5 effective 2026-10-07 (the provider's
# 2026-10-07 price change: cache read $0.20 -> $0.10). Cache write is the
# 5-minute rate; every cache write in this capture is ephemeral_5m.
SONNET_55_INPUT_PER_M = 2.00
SONNET_55_OUTPUT_PER_M = 10.00
SONNET_55_CACHE_READ_PER_M = 0.10
SONNET_55_CACHE_WRITE_5M_PER_M = 2.50
SONNET_55_CACHE_READ_PER_M_BEFORE = 0.20  # the pre-2026-10-07 rate


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _hook_records() -> dict[str, dict]:
    return {r["request_id"]: r for r in _lines(HOOK_RECORDS)}


def _projects(tmp_path: Path) -> Path:
    """The real transcripts in a project dir (the records fixture left out)."""
    project = tmp_path / "projects" / "-capture-cwd"
    shutil.copytree(REAL, project, ignore=shutil.ignore_patterns(HOOK_RECORDS.name))
    return project


def _session_end(monkeypatch, project: Path, session: str, sink_path: Path) -> int:
    event = json.loads((FIXTURES / "claude-code" / "hook-event-sessionend.json").read_text())
    event.update(session_id=session, transcript_path=str(project / f"{session}.jsonl"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    return main(["--sink", str(sink_path), "--agent-id", "a2-capture", "--grain", "session"])


def _emit_both(monkeypatch, tmp_path: Path) -> dict[str, dict]:
    project = _projects(tmp_path)
    sink_path = tmp_path / "records.jsonl"
    for session in (PLAIN, WITH_SUB):
        assert _session_end(monkeypatch, project, session, sink_path) == 0
    return {r["request_id"]: r for r in _lines(sink_path)}


def _usage_sum(path: Path) -> dict[str, int]:
    """Sum of every assistant message's usage in one transcript."""
    out = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
           "cache_creation_input_tokens": 0}
    for entry in _lines(path):
        if entry.get("type") == "assistant":
            for key in out:
                out[key] += entry["message"]["usage"][key]
    return out


def _last_cost_state(path: Path) -> dict:
    return [e for e in _lines(path) if e.get("type") == "cost-state"][-1]


# ----------------------------------------------- (1) hook mode on real output


@needs_real_captures
def test_real_296_hook_mode_records_match_the_capture_but_carry_the_cost(
        monkeypatch, tmp_path):
    """Everything hook mode recorded on the capture host is restated
    unchanged; only the cost is new: cost-state's harness total."""
    emitted = _emit_both(monkeypatch, tmp_path)
    before = _hook_records()
    assert set(emitted) == set(before) == {PLAIN, WITH_SUB, SUB_RID}
    for rid, record in emitted.items():
        assert validate_record(record) == (True, ""), rid
        old = before[rid]
        # the before-fix evidence: every real record had no cost
        assert old["cost_usd"] is None and old["pricing_source"] == "unknown"
        # provider is newer than the capture
        moving = {"alr_id", "emitted_at", "cost_usd", "pricing_source", "provider"}
        assert record["provider"] == "anthropic" and "provider" not in old
        assert {k: v for k, v in record.items() if k not in moving} == {
            k: v for k, v in old.items() if k not in moving}, rid

    assert emitted[PLAIN]["cost_usd"] == pytest.approx(PLAIN_COST, abs=1e-12)
    assert emitted[WITH_SUB]["cost_usd"] == pytest.approx(WITH_SUB_COST, abs=1e-12)
    for rid in (PLAIN, WITH_SUB):
        assert emitted[rid]["pricing_source"] == "harness_reported"
        assert emitted[rid]["cost_is_partial"] is False

    sub = emitted[SUB_RID]
    assert sub["session_id"] == WITH_SUB
    assert sub["cost_usd"] is None and sub["pricing_source"] == "unknown"
    assert sub["tokens"] == {"input": 2, "output": 4, "cache_write": 3181}
    assert emitted[WITH_SUB]["tokens"] == {"input": 4, "output": 141, "cache_read": 4868,
                                           "cache_write": 5260}
    assert emitted[WITH_SUB]["tool_call_count"] == 1  # the Agent call
    assert emitted[PLAIN]["tokens"] == {"input": 2, "output": 5, "cache_read": 11102,
                                        "cache_write": 5146}


@needs_real_captures
def test_real_296_cost_state_total_is_the_claude_p_total():
    """The cost-state figure the record carries IS the result object's."""
    for session, result_name in ((PLAIN, "result-2.1.296.json"),
                                 (WITH_SUB, "result-2.1.296-subagent.json")):
        result = json.loads((CLAUDE_P / result_name).read_text())
        state = _last_cost_state(REAL / f"{session}.jsonl")
        assert state["totalCostUSD"] == result["total_cost_usd"]
        assert state["hasUnknownModelCost"] is False
    # the subagent transcript carries no cost-state line at all
    assert not [e for e in _lines(SUB_PATH) if e.get("type") == "cost-state"]


@needs_real_captures
def test_real_296_harness_tokens_equal_the_transcripts_tokens():
    """The harness's own token totals (one model each) equal the summed
    assistant usage of the session's transcripts: nothing it counted is
    missing from what the adapter reads (README, auxiliary calls)."""
    for session, paths in ((PLAIN, [REAL / f"{PLAIN}.jsonl"]),
                           (WITH_SUB, [REAL / f"{WITH_SUB}.jsonl", SUB_PATH])):
        model_usage = _last_cost_state(REAL / f"{session}.jsonl")["modelUsage"]
        assert list(model_usage) == [MODEL]
        row = model_usage[MODEL]
        sums = [_usage_sum(p) for p in paths]
        assert (row["inputTokens"], row["outputTokens"], row["cacheReadInputTokens"],
                row["cacheCreationInputTokens"]) == tuple(
            sum(s[k] for s in sums) for k in ("input_tokens", "output_tokens",
                                              "cache_read_input_tokens",
                                              "cache_creation_input_tokens"))


# --------------------------------------------- (2) new line types parsed past


@needs_real_captures
def test_real_296_new_line_types_are_parsed_past():
    seen = {e.get("type") for path in (REAL / f"{PLAIN}.jsonl", REAL / f"{WITH_SUB}.jsonl")
            for e in _lines(path)}
    assert NEW_LINE_TYPES <= seen
    assert not [e for e in _lines(REAL / f"{PLAIN}.jsonl") if e.get("type") == "result"]

    parsed = parse_transcript(REAL / f"{PLAIN}.jsonl")
    assert parsed["session_id"] == PLAIN
    assert parsed["turns"] == 1 and parsed["tool_call_count"] == 0
    assert parsed["models"] == [MODEL] and parsed["harness_version"] == "2.1.296"
    record = record_from_transcript(parsed, agent_id="test-agent")
    text = json.dumps(record)
    for leak in ("atis", "lastPrompt", "modelUsage", "totalCostUSD", "queue-operation",
                 "hasUnknownModelCost", "iterations"):
        assert leak not in text


@needs_real_captures
def test_bookkeeping_lines_alone_parse_to_an_empty_session(tmp_path):
    """The new line types never raise and never count as turns or tokens."""
    path = tmp_path / "s.jsonl"
    keep = [e for e in _lines(REAL / f"{PLAIN}.jsonl")
            if e.get("type") in NEW_LINE_TYPES - {"cost-state"}]
    assert {e["type"] for e in keep} == NEW_LINE_TYPES - {"cost-state"}
    path.write_text("".join(json.dumps(e) + "\n" for e in keep))
    parsed = parse_transcript(path)
    assert parsed["session_id"] == PLAIN
    assert parsed["turns"] == 0 and parsed["tokens"] == {}
    assert parsed["total_cost_usd"] is None


# ------------------------------------------------------- (3) the branch is exercised


@needs_real_captures
def test_without_the_cost_state_branch_real_cost_is_null(monkeypatch):
    """With the cost-state branch disabled the real transcripts give the
    pre-fix result: no cost. So these fixtures exercise that branch."""
    monkeypatch.setattr(claude_code, "COST_STATE_TYPE", "cost-state-disabled")
    for session in (PLAIN, WITH_SUB):
        record = record_from_transcript(parse_transcript(REAL / f"{session}.jsonl"),
                                        agent_id="test-agent")
        assert record["cost_usd"] is None and record["pricing_source"] == "unknown"
    monkeypatch.undo()
    record = record_from_transcript(parse_transcript(REAL / f"{PLAIN}.jsonl"),
                                    agent_id="test-agent")
    assert record["cost_usd"] == pytest.approx(PLAIN_COST, abs=1e-12)


def _write(path: Path, entries: list[dict]) -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return path


def _cost_state(total: float, unknown: bool = False) -> dict:
    return {"type": "cost-state", "sessionId": PLAIN, "totalCostUSD": total,
            "hasUnknownModelCost": unknown}


def test_cost_state_is_a_snapshot_the_last_wins_never_summed(tmp_path):
    path = _write(tmp_path / "s.jsonl", [_cost_state(0.01), _cost_state(0.03),
                                          _cost_state(0.03)])
    assert parse_transcript(path)["total_cost_usd"] == pytest.approx(0.03)


def test_cost_state_wins_over_result_lines(tmp_path):
    result = {"type": "result", "total_cost_usd": 0.5}
    for entries in ([result, _cost_state(0.02)], [_cost_state(0.02), result]):
        path = _write(tmp_path / "s.jsonl", entries)
        assert parse_transcript(path)["total_cost_usd"] == pytest.approx(0.02)
    # without a cost-state line the result path still holds (the traps fixture)
    path = _write(tmp_path / "s.jsonl", [result, result])
    assert parse_transcript(path)["total_cost_usd"] == pytest.approx(1.0)


def test_unknown_model_cost_marks_the_record_partial(tmp_path):
    path = _write(tmp_path / "s.jsonl", [_cost_state(0.02, unknown=True)])
    record = record_from_transcript(parse_transcript(path), agent_id="test-agent")
    assert record["cost_is_partial"] is True
    assert record["cost_usd"] == pytest.approx(0.02)
    assert validate_record(record) == (True, "")
    # the LAST snapshot's flag is the session's
    path = _write(tmp_path / "s.jsonl", [_cost_state(0.01, unknown=True), _cost_state(0.02)])
    assert parse_transcript(path)["cost_is_partial"] is False


@needs_real_captures
def test_subagent_cost_stays_null_even_with_a_cost_state_line(tmp_path):
    path = tmp_path / f"agent-{AGENT}.jsonl"
    shutil.copy(SUB_PATH, path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({**_cost_state(0.9, unknown=True), "sessionId": WITH_SUB}) + "\n")
    parsed = parse_subagent_transcript(path, WITH_SUB, AGENT)
    record = record_from_transcript(parsed, agent_id="test-agent")
    assert record["cost_usd"] is None and record["pricing_source"] == "unknown"
    assert record["cost_is_partial"] is False


# ---------------------------------------------------- (4) claude -p mapping


@pytest.mark.parametrize("name, session, cost, turns, tokens", [
    ("result-2.1.296.json", PLAIN, PLAIN_COST, 1,
     {"input": 2, "output": 5, "cache_read": 11102, "cache_write": 5146}),
    ("result-2.1.296-subagent.json", WITH_SUB, WITH_SUB_COST, 2,
     {"input": 4, "output": 141, "cache_read": 4868, "cache_write": 5260}),
])
@needs_real_captures
def test_claude_p_296_result_maps_the_fields_it_reads(name, session, cost, turns, tokens):
    result = json.loads((CLAUDE_P / name).read_text())
    assert NEW_RESULT_KEYS <= set(result)
    assert NEW_USAGE_KEYS <= set(result["usage"])
    assert NEW_MODEL_USAGE_KEYS <= set(result["modelUsage"][MODEL])
    record = record_from_print_result(result, agent_id="test-agent")
    assert validate_record(record) == (True, "")
    assert record["request_id"] == record["session_id"] == session
    assert record["cost_usd"] == pytest.approx(cost, abs=1e-12)
    assert record["pricing_source"] == "harness_reported"
    assert record["cost_is_partial"] is False
    assert record["model"] == MODEL and record["models"] == [MODEL]
    assert record["turns"] == turns
    assert record["tokens"] == tokens
    assert "llm_calls" not in record  # no explicit modelCalls in a 2.1.296 result
    harness_only = (NEW_RESULT_KEYS | NEW_USAGE_KEYS | NEW_MODEL_USAGE_KEYS) - {"provider"}
    assert not harness_only & set(record)
    assert result["modelUsage"][MODEL]["provider"] == "firstParty"
    assert record["provider"] == "anthropic"
    text = json.dumps(record)
    for leak in ("iterations", "subagent_stats", "canonicalModel", "ttft", "fast_mode"):
        assert leak not in text


@needs_real_captures
def test_claude_p_296_iterations_are_never_added_to_usage():
    """The top-level usage is the figure; ``iterations`` (here only the
    LAST iteration: input 2) is never added to it (that would read 6)."""
    result = json.loads((CLAUDE_P / "result-2.1.296-subagent.json").read_text())
    iterations = result["usage"]["iterations"]
    assert [i["input_tokens"] for i in iterations] == [2]
    assert result["usage"]["input_tokens"] == 4
    record = record_from_print_result(result, agent_id="test-agent")
    assert record["tokens"]["input"] == 4


# ------------------------------------------------------- (5) the .296 price


def _priced(row: dict, cache_read_per_m: float) -> float:
    return (row["inputTokens"] * SONNET_55_INPUT_PER_M
            + row["outputTokens"] * SONNET_55_OUTPUT_PER_M
            + row["cacheReadInputTokens"] * cache_read_per_m
            + row["cacheCreationInputTokens"] * SONNET_55_CACHE_WRITE_5M_PER_M) / 1_000_000


@pytest.mark.parametrize("session", [PLAIN, WITH_SUB])
@needs_real_captures
def test_296_costs_at_the_2026_10_07_cache_read_price(session):
    """6 in, 145 out, 4868 cache read, 8441 cache write (the subagent
    session) = 0.000012 + 0.00145 + 0.0004868 + 0.0211025 = 0.0230513: the
    harness prices cache reads at $0.10/M, not the earlier $0.20/M."""
    state = _last_cost_state(REAL / f"{session}.jsonl")
    row = state["modelUsage"][MODEL]
    assert row["thinkingTokens"] == 0 and row["webSearchRequests"] == 0
    assert row["cacheReadInputTokens"] > 0
    assert _priced(row, SONNET_55_CACHE_READ_PER_M) == pytest.approx(
        state["totalCostUSD"], abs=1e-12)
    assert _priced(row, SONNET_55_CACHE_READ_PER_M_BEFORE) != pytest.approx(
        state["totalCostUSD"], abs=1e-9)


@needs_real_captures
def test_296_subagent_session_arithmetic_term_by_term():
    row = _last_cost_state(REAL / f"{WITH_SUB}.jsonl")["modelUsage"][MODEL]
    assert (row["inputTokens"], row["outputTokens"], row["cacheReadInputTokens"],
            row["cacheCreationInputTokens"]) == (6, 145, 4868, 8441)
    terms = [6 * SONNET_55_INPUT_PER_M, 145 * SONNET_55_OUTPUT_PER_M,
             4868 * SONNET_55_CACHE_READ_PER_M, 8441 * SONNET_55_CACHE_WRITE_5M_PER_M]
    assert [t / 1_000_000 for t in terms] == pytest.approx(
        [0.000012, 0.00145, 0.0004868, 0.0211025], abs=1e-15)
    assert sum(terms) / 1_000_000 == pytest.approx(WITH_SUB_COST, abs=1e-12)


# ------------------------------- (6) does claude -p usage include the subagent?


@needs_real_captures
def test_claude_p_usage_is_the_parent_only_model_usage_includes_the_subagent():
    """Observed in 2.1.296: the result object's top-level ``usage`` equals the
    PARENT transcript's assistant usage alone; the subagent's tokens are
    NOT in it. ``modelUsage`` (and so ``total_cost_usd``) is parent PLUS
    subagent. A claude -p record therefore pairs a whole-session cost with
    parent-only tokens."""
    result = json.loads((CLAUDE_P / "result-2.1.296-subagent.json").read_text())
    parent = _usage_sum(REAL / f"{WITH_SUB}.jsonl")
    sub = _usage_sum(SUB_PATH)
    usage = {k: result["usage"][k] for k in parent}
    assert usage == parent
    assert usage != {k: parent[k] + sub[k] for k in parent}
    row = result["modelUsage"][MODEL]
    assert (row["inputTokens"], row["outputTokens"], row["cacheReadInputTokens"],
            row["cacheCreationInputTokens"]) == (
        parent["input_tokens"] + sub["input_tokens"],
        parent["output_tokens"] + sub["output_tokens"],
        parent["cache_read_input_tokens"] + sub["cache_read_input_tokens"],
        parent["cache_creation_input_tokens"] + sub["cache_creation_input_tokens"])
