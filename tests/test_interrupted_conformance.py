"""``outcome: interrupted`` (SPEC 2.1): the spec's examples, the emitter, the summary, the captures.

The spec: an ``interrupted`` turn is one the operator stopped before it finished, after it had
consumed resources. Its figures are what was consumed up to the stop and count like any other
record's, and it is never left without a record: with no usage reported it carries
``cost_usd: null``, ``cost_is_partial: true`` and tokens that are a lower bound.

No adapter maps a turn to ``interrupted`` yet, because no real capture these tests read shows an
operator interrupt: not Claude Code 2.1.296 (print or interactive), not Grok 1.0.50 (headless
or interactive) and not Hermes 0.21.6. Only a positive signal may map to ``interrupted``;
absence alone (no ``Stop``, no end event, a null ``stop_reason``) has other explanations, such
as a crash, a timeout or a turn still running. The real-capture tests below pin both halves:
every field an interrupt could show in reads "not interrupted" in these captures, and nothing
the adapters emit from them is ``interrupted``. A capture that does record an interrupt fails
them, and that is when its mapping is written.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from capture_support import needs_real_captures

from alr_emit import build_record
from alr_emit.adapters import grok_tui
from alr_emit.adapters.claude_code import record_from_print_result
from alr_emit.adapters.grok import record_from_grok_json
from alr_emit.validate import validate_record

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIX = ROOT / "fixtures"
EXAMPLES = HERE / "fixtures" / "openalr_examples"

CC_REAL = (FIX / "claude-code" / "real-2.1.296", FIX / "claude-code" / "real-tui-2.1.296")
CLAUDE_P_REAL = (FIX / "claude-p" / "result-2.1.296.json", FIX / "claude-p" / "result-2.1.296-subagent.json")
GROK_REAL = tuple(FIX / "grok" / n for n in (
    "result-cost-reported.json", "result-cost-reported-grok-4.6.json", "result-spawn-denied.json"))
GROK_TUI_REAL = FIX / "grok-tui" / "real-1.0.50"
GROK_TUI_SESSIONS = (  # (capture dir, parent session id)
    (GROK_TUI_REAL, "01a13077-b7a6-7582-91e6-8d92c182cc0c"),
    (GROK_TUI_REAL / "blocked-tag", "01a13f74-12f5-7841-b5c6-00675eac68c7"),
)
HERMES_REAL = FIX / "hermes" / "real-0.21.6"


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _example(name: str) -> list[dict]:
    doc = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
    return doc if isinstance(doc, list) else [doc]


# ------------------------------------------------------------ the spec's examples


def test_the_vendored_interrupted_examples_are_valid_records():
    turn = _example("interrupted-turn.json")
    no_usage = _example("interrupted-no-usage.json")
    for record in [*turn, *no_usage]:
        assert validate_record(record) == (True, ""), record["alr_id"]
    stopped = [r for r in turn if r["outcome"] == "interrupted"]
    assert len(stopped) == 1 and stopped[0]["cost_usd"] == 0.0363  # what was consumed, as reported
    assert stopped[0]["cost_is_partial"] is False and stopped[0]["tokens"] == {"input": 7300, "output": 960}
    (empty,) = no_usage
    assert empty["outcome"] == "interrupted"
    assert empty["cost_usd"] is None and empty["cost_is_partial"] is True
    assert empty["pricing_source"] == "unknown" and empty["tokens"] == {}


def test_the_emitter_builds_the_no_usage_interrupted_record():
    """The shape a producer owes an interrupted turn with no usage: null cost, partial, no tokens."""
    record = build_record(request_id="sess-1:t0003", agent_id="agent-h", outcome="interrupted",
                          finished_at="2026-10-20T15:02:30Z", cost_usd=None,
                          pricing_source="unknown", tokens={}, cost_is_partial=True)
    assert validate_record(record) == (True, "")
    assert record["outcome"] == "interrupted"
    assert record["cost_usd"] is None and record["cost_is_partial"] is True
    assert not any(record.get("tokens", {}).values())  # absent or zero: a lower bound


# ------------------------------------------------------------ the summary counts them


def _summary(tmp_path: Path, name: str) -> dict:
    sys.path.insert(0, str(HERE))
    import dashboard_sets
    import golden_summary_support

    book = golden_summary_support.write_book(tmp_path)
    path = dashboard_sets.examples_as_jsonl(EXAMPLES / name, tmp_path)
    return json.loads(golden_summary_support.summary_output([path], book, "harness", "json"))["total"]


def test_the_summary_counts_an_interrupted_record_like_any_other(tmp_path):
    total = _summary(tmp_path, "interrupted-turn.json")
    assert total["records"] == 2 and total["requests"] == 2
    assert total["reported"]["metered"] == {"complete": True, "cost_usd": 0.0579, "records": 2}  # 0.0216 + 0.0363
    assert (total["tokens"]["input"], total["tokens"]["output"]) == (5100 + 7300, 420 + 960)


def test_the_summary_counts_an_interrupted_record_with_no_usage_as_unknown_cost(tmp_path):
    total = _summary(tmp_path, "interrupted-no-usage.json")
    assert total["records"] == 1 and total["unknown_cost_records"] == 1
    assert total["reported"]["metered"] == {"complete": False, "cost_usd": None, "records": 1}  # never a zero
    assert total["estimate"]["no_token_records"] == 1


# ------------------------------------------------------------ the real captures show no interrupt


def _cc_transcripts() -> list[Path]:
    return [p for d in CC_REAL for p in sorted(d.rglob("*.jsonl")) if not p.name.startswith("records")]


@needs_real_captures
def test_no_real_claude_code_capture_records_an_interrupt():
    tool_flags, stop_reasons = [], set()
    for path in _cc_transcripts():
        for line in _jsonl(path):
            assert "Request interrupted" not in json.dumps(line), path.name
            result = line.get("toolUseResult")
            if isinstance(result, dict) and "interrupted" in result:
                tool_flags.append(result["interrupted"])
            if line.get("type") == "assistant":
                stop_reasons.add(line["message"].get("stop_reason"))
    assert tool_flags == [False, False, False]  # the field exists, and no tool was interrupted
    # a null stop_reason (two lines of the interactive subagent) is not an interrupt: absence only
    assert stop_reasons == {"end_turn", "tool_use", None}
    payloads = [json.loads(p.read_text(encoding="utf-8")) for d in CC_REAL for p in d.rglob("hook-payloads/*.json")]
    assert {p["reason"] for p in payloads if p["hook_event_name"] == "SessionEnd"} == {"prompt_input_exit"}
    for path in CLAUDE_P_REAL:
        result = json.loads(path.read_text(encoding="utf-8"))
        assert (result["subtype"], result["terminal_reason"], result["stop_reason"]) == (
            "success", "completed", "end_turn")


@needs_real_captures
def test_no_real_grok_capture_records_an_interrupt():
    ends = []
    for path in sorted(GROK_TUI_REAL.rglob("events.jsonl")):
        ends += [(e.get("outcome"), e.get("cancellation_category"))
                 for e in _jsonl(path) if e.get("type") == "turn_ended"]
    # the one cancellation captured is a prompt a hook blocked (no model call), not an operator stop
    assert set(ends) == {("completed", None), ("cancelled", "hook_denied")}
    stops = [json.loads(p.read_text(encoding="utf-8")) for p in GROK_TUI_REAL.rglob("hook-payloads/*.json")]
    assert {p["reason"] for p in stops if p["hook_event_name"] == "Stop"} == {"end_turn", "shutdown"}
    for path in GROK_REAL:
        assert json.loads(path.read_text(encoding="utf-8"))["stopReason"] == "end_turn"


@needs_real_captures
def test_no_real_hermes_capture_records_an_interrupt():
    events = json.loads((HERMES_REAL / "hook-sequence.json").read_text(encoding="utf-8"))["events"]
    assert [e["kwargs"]["child_status"] for e in events if e["hook"] == "subagent_stop"] == ["completed"] * 2
    assert [e["kwargs"]["reason"] for e in events if e["hook"] == "on_session_finalize"] == [
        "session_boundary", "shutdown"]
    assert sum(e["hook"] == "post_llm_call" for e in events) == 7  # every turn ended normally


# ------------------------------------------------------------ and nothing emitted from them is interrupted


@needs_real_captures
def test_the_records_written_at_capture_time_are_not_interrupted():
    emitted = [r for d in (*CC_REAL, GROK_TUI_REAL, HERMES_REAL) for p in sorted(d.rglob("records*.jsonl"))
               for r in _jsonl(p)]
    assert len(emitted) == 3 + 6 + 2 + 7 + 9
    assert {r["outcome"] for r in emitted} == {"ok"}


@needs_real_captures
def test_the_adapters_map_no_real_capture_to_interrupted(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    records = [record_from_print_result(json.loads(p.read_text(encoding="utf-8")), agent_id="t")
               for p in CLAUDE_P_REAL]
    records += [record_from_grok_json(json.loads(p.read_text(encoding="utf-8")), agent_id="t") for p in GROK_REAL]
    for n, (capture, sid) in enumerate(GROK_TUI_SESSIONS):
        home = tmp_path / f"grok-home-{n}"
        shutil.copytree(capture / "grok-home", home)
        records += grok_tui.session_records(home / "sessions" / "%2Fcapture%2Fcwd" / sid,
                                            children=True, agent_id="t")
    from test_claude_code_real_tui_296 import _replay as replay_claude_code
    from test_hermes_real_0216 import _replay_real as replay_hermes

    records += replay_claude_code(monkeypatch, tmp_path / "cc")
    records += replay_hermes()
    assert len(records) == 2 + 3 + (4 + 1) + (3 + 1) + 6 + 9
    assert {r["outcome"] for r in records} == {"ok"}
