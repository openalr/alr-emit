"""Hermes / grok / sdk adapter tests: oracle extension, per-turn
observer semantics, cost-honesty triples, duck-typed sdk mapping."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import validate_record
from alr_emit.adapters.grok import main as grok_main
from alr_emit.adapters.grok import record_from_grok_json
from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.adapters.sdk import record_from_sdk_usage

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures"
SCHEMA_DIR = PACKAGE_ROOT.parent / "openalr" / "schema"

def _spec_tree_absent() -> bool:
    return not (SCHEMA_DIR / "alr-0.1.schema.json").is_file()


spec_present = pytest.mark.skipif(
    _spec_tree_absent(),
    reason="frozen schemas from the OpenALR spec repo (openalr) not present "
    "as a sibling checkout; package validators still cover these records",
)


def _grok(name: str) -> dict:
    return json.loads((FIXTURES / "grok" / name).read_text())


class ListSink:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def __call__(self, record: dict) -> None:
        self.records.append(record)


class _AttrUsage:
    """Attribute-shaped stand-in for an SDK response usage object."""

    def __init__(self, data: dict) -> None:
        for key, value in data.items():
            setattr(self, key, value)


def _hermes_records(cost_usd=None) -> list[dict]:
    """Drive two synthetic turns through one observer; return the records."""
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    for turn_id in ("turn-1", "turn-2"):
        obs.capture_api_usage(
            turn_id=turn_id,
            session_id="sess-1",
            usage={"input_tokens": 100, "output_tokens": 20},
            model="demo-model-large",
            started_at=1000.0,
            ended_at=1001.5,
        )
        obs.capture_tool_call(turn_id=turn_id, session_id="sess-1", tool_name="demo_tool")
        obs.flush_turn(turn_id=turn_id, session_id="sess-1", cost_usd=cost_usd)
    return sink.records


def all_hermes_grok_sdk_records() -> list[dict]:
    records = _hermes_records(cost_usd=0.02)
    records += _hermes_records()  # the null-cost path
    for name in (
        "result-cost-reported.json",
        "result-cost-reported-grok-4.6.json",
        "result-cost-zero.json",
        "result-cost-partial.json",
        "result-usage-incomplete.json",
    ):
        records.append(record_from_grok_json(_grok(name), agent_id="test-agent"))
    sdk_fixture = json.loads((FIXTURES / "sdk" / "usage-object.json").read_text())
    records.append(record_from_sdk_usage(sdk_fixture, agent_id="test-agent"))
    records.append(record_from_sdk_usage(_AttrUsage(sdk_fixture), agent_id="test-agent"))
    return records


# ---------------------------------------------------------------- oracle

@spec_present
@needs_real_captures
def test_oracle_hermes_grok_sdk_records_pass_both_validators():
    import jsonschema

    schema = json.loads((SCHEMA_DIR / "alr-0.1.schema.json").read_text())
    validator = jsonschema.Draft202012Validator(schema)
    records = all_hermes_grok_sdk_records()
    assert len(records) == 11
    for record in records:
        validator.validate(record)  # frozen schema
        ok, reason = validate_record(record)  # package validator
        assert ok, reason


@needs_real_captures
def test_hermes_grok_sdk_records_pass_package_validator():
    for record in all_hermes_grok_sdk_records():
        ok, reason = validate_record(record)
        assert ok, reason


def test_oracle_skip_guard_skips_when_spec_tree_absent(monkeypatch, tmp_path):
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "SCHEMA_DIR", tmp_path / "openalr" / "schema")
    assert _spec_tree_absent()  # no sibling checkout → oracle skips
    schema_dir = tmp_path / "openalr" / "schema"
    schema_dir.mkdir(parents=True)
    (schema_dir / "alr-0.1.schema.json").write_text("{}")
    assert not _spec_tree_absent()


# ---------------------------------------------------------------- hermes

def test_hermes_two_turns_two_records_distinct_request_ids():
    records = _hermes_records()
    assert len(records) == 2
    assert records[0]["request_id"] != records[1]["request_id"]
    for record in records:
        assert record["harness"] == "hermes"
        assert record["runtime"] == "gateway"
        assert record["origin_kind"] == "human"
        assert record["turns"] == 1
        assert record["session_id"] == "sess-1"


def test_hermes_cost_honesty():
    reported = _hermes_records(cost_usd=0.02)[0]
    assert reported["cost_usd"] == pytest.approx(0.02)
    assert reported["pricing_source"] == "harness_reported"

    for record in (_hermes_records()[0], _hermes_records(cost_usd=0.0)[0]):
        assert record["cost_usd"] is None
        assert record["pricing_source"] == "unknown"


def test_hermes_accumulates_usage_and_tools_within_turn():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    obs.capture_api_usage(
        turn_id="t1",
        session_id="s1",
        usage={"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 50},
        model="demo-model-large",
        started_at=10.0,
        ended_at=11.0,
    )
    obs.capture_api_usage(
        turn_id="t1",
        usage={"input_tokens": 40, "output_tokens": 5, "cost_usd": 0.01},
        ended_at=12.0,
    )
    obs.capture_tool_call(turn_id="t1", tool_name="alpha_tool")
    obs.capture_tool_call(turn_id="t1", tool_name="alpha_tool")
    obs.capture_tool_call(turn_id="t1", tool_name="beta_tool")
    obs.flush_turn(turn_id="t1", request_id="req-42")
    (record,) = sink.records
    assert record["request_id"] == "req-42"
    assert record["tokens"] == {"input": 140, "output": 15, "cache_read": 50}
    assert record["llm_calls"] == 2
    assert record["tool_call_count"] == 3
    assert record["tool_calls"] == [
        {"name": "alpha_tool", "count": 2},
        {"name": "beta_tool", "count": 1},
    ]
    assert record["wall_ms"] == 2000
    # per-call reported cost accumulated under the turn
    assert record["cost_usd"] == pytest.approx(0.01)
    assert record["pricing_source"] == "harness_reported"


def test_hermes_raising_sink_never_escapes(capsys):
    def broken_sink(record):
        raise RuntimeError("sink down")

    obs = AlrEmitObserver(agent_id="test-agent", record_sink=broken_sink)
    obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 1})
    obs.flush_turn(turn_id="t1")  # must not raise
    err = capsys.readouterr().err
    assert "alr-emit-hermes" in err
    assert "sink failed" in err


def test_hermes_finalize_session_flushes_leftovers():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 1})
    obs.capture_api_usage(turn_id="t2", session_id="s2", usage={"input_tokens": 2})
    obs.finalize_session(session_id="s1")
    assert len(sink.records) == 1
    assert sink.records[0]["session_id"] == "s1"


def test_hermes_module_imports_only_alr_emit_and_stdlib():
    # Leak fence: the extracted adapter must carry no gateway/broker deps.
    import alr_emit.adapters.hermes as hermes_module

    tree = ast.parse(Path(hermes_module.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            tops = {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            tops = {(node.module or "").split(".")[0]}
        else:
            continue
        for top in tops:
            assert top == "alr_emit" or top in sys.stdlib_module_names, top


# ------------------------------------------------------------------ grok

@needs_real_captures
def test_grok_cost_honesty_triple_via_adapter():
    # result-cost-reported.json is a REAL grok-cli 1.0.50 headless result
    # (grok-4.5, API-key run), byte-for-byte as captured.
    reported = record_from_grok_json(
        _grok("result-cost-reported.json"), agent_id="test-agent"
    )
    assert reported["cost_usd"] == pytest.approx(0.0370252)
    assert reported["pricing_source"] == "harness_reported"
    assert reported["llm_calls"] == 4  # explicit modelCalls only
    assert reported["model"] == "grok-4.5"
    assert reported["models"] == ["grok-4.5"]

    zero = record_from_grok_json(_grok("result-cost-zero.json"), agent_id="test-agent")
    assert zero["cost_usd"] is None
    assert zero["pricing_source"] == "unknown"
    assert "llm_calls" not in zero  # no explicit modelCalls → absent

    partial = record_from_grok_json(
        _grok("result-cost-partial.json"), agent_id="test-agent"
    )
    assert partial["cost_usd"] is None
    assert partial["pricing_source"] == "unknown"
    assert partial["cost_is_partial"] is True
    assert partial["tokens"]["input"] == 1500  # known counters still carried


# Real grok-cli 1.0.50 headless results (one per model the managed install runs),
# committed byte-for-byte: (fixture, model, cost, tokens, turns, calls).
REAL_GROK = [
    (
        "result-cost-reported.json",
        "grok-4.5",
        0.0370252,
        {"input": 12383, "output": 168 + 70, "cache_read": 37504, "reasoning": 70},
        4,
        4,
    ),
    (
        "result-cost-reported-grok-4.6.json",
        "grok-4.6",
        0.045072,
        {"input": 12400, "output": 200 + 94, "cache_read": 38144, "reasoning": 94},
        4,
        4,
    ),
]


@pytest.mark.parametrize("name,model,cost,tokens,turns,calls", REAL_GROK)
@needs_real_captures
def test_grok_real_1_0_50_result_maps_every_read_field(
    name, model, cost, tokens, turns, calls
):
    payload = _grok(name)
    # The real shape: the answer is under "text" (never "result"); the
    # 4.6 capture also carries "thought". Neither is read or emitted.
    assert "text" in payload and "result" not in payload
    assert payload["total_cost_usd_ticks"] == round(cost * 10**10)
    assert "usage_is_incomplete" not in payload and "cost_is_partial" not in payload
    record = record_from_grok_json(payload, agent_id="test-agent")
    assert record["request_id"] == payload["sessionId"]
    assert record["session_id"] == payload["sessionId"]
    assert record["cost_usd"] == pytest.approx(cost)
    assert record["pricing_source"] == "harness_reported"
    assert record["cost_is_partial"] is False
    assert record["tokens"] == tokens  # a zero cache_creation bucket stays absent
    assert record["model"] == model
    assert record["models"] == [model]
    assert record["turns"] == turns
    assert record["llm_calls"] == calls
    for key in ("text", "thought", "requestId", "total_cost_usd_ticks"):  # read, never copied
        assert key not in record
    assert payload["text"] not in json.dumps(record)
    ok, reason = validate_record(record)
    assert ok, reason


@needs_real_captures
def test_grok_real_spawn_denied_result_maps_as_one_unpartial_record():
    # result-spawn-denied.json is a REAL grok-cli 1.0.50 headless result
    # (grok-4.5, API-key run) with subagents ENABLED, kept byte for byte:
    # the model called spawn_subagent and Grok's dontAsk permission mode
    # denied it ("denied by prompt policy (tool not pre-approved)"), so no
    # subagent ran. The result carries no trace of the attempt beyond the
    # answer and `thought` (neither read): one modelUsage row, modelCalls
    # == num_turns, no partial flags. It is NOT a subagent capture: how the
    # adapter reads a Grok subagent result stays unmeasured until one exists.
    payload = _grok("result-spawn-denied.json")
    assert "text" in payload and "thought" in payload and "result" not in payload
    assert list(payload["modelUsage"]) == ["grok-4.5"]
    assert payload["modelUsage"]["grok-4.5"]["modelCalls"] == payload["num_turns"] == 3
    assert payload["total_cost_usd"] == 0.0368588
    assert payload["total_cost_usd_ticks"] == 368588000 == round(0.0368588 * 10**10)
    assert "usage_is_incomplete" not in payload and "cost_is_partial" not in payload
    record = record_from_grok_json(payload, agent_id="test-agent")
    assert record["request_id"] == record["session_id"] == payload["sessionId"]
    assert record["llm_calls"] == 3
    assert record["turns"] == 3
    assert record["cost_usd"] == pytest.approx(0.0368588)
    assert record["pricing_source"] == "harness_reported"
    assert record["cost_is_partial"] is False
    assert record["model"] == "grok-4.5" and record["models"] == ["grok-4.5"]
    # xAI reports reasoning beside output: output is 736 completion + 426 reasoning
    assert record["tokens"] == {"input": 12439, "output": 736 + 426, "cache_read": 25216,
                                "reasoning": 426}
    for key in ("text", "thought", "requestId", "total_cost_usd_ticks"):  # read, never copied
        assert key not in record
    assert payload["text"] not in json.dumps(record)
    assert payload["thought"] not in json.dumps(record)
    ok, reason = validate_record(record)
    assert ok, reason


@pytest.mark.parametrize(
    "name",
    ["result-cost-zero.json", "result-cost-partial.json", "result-usage-incomplete.json"],
)
def test_grok_synthetic_fixtures_say_so_and_follow_the_real_shape(name):
    payload = _grok(name)
    assert payload["_fixture_note"].startswith("SYNTHETIC:")
    assert "text" in payload and "requestId" in payload and "result" not in payload
    assert "_fixture_note" not in record_from_grok_json(payload, agent_id="test-agent")


def test_grok_usage_is_incomplete_marks_the_record_partial():
    # grok headless doc: usage_is_incomplete => token totals may under-count
    # subagents and every cost float is omitted. alr/0.1's only completeness
    # marker is cost_is_partial, so the flag lands there.
    record = record_from_grok_json(
        _grok("result-usage-incomplete.json"), agent_id="test-agent"
    )
    assert record["cost_usd"] is None
    assert record["pricing_source"] == "unknown"
    assert record["cost_is_partial"] is True
    assert record["tokens"] == {"input": 1200, "output": 340, "cache_read": 800}
    assert record["llm_calls"] == 2
    ok, reason = validate_record(record)
    assert ok, reason


def test_grok_usage_is_incomplete_with_no_usage_object():
    # "Incomplete with no recorded tokens emits only usage_is_incomplete
    # (no zero usage object)" — no tokens, no cost, still a valid record.
    record = record_from_grok_json(
        {"sessionId": "sess-incomplete", "usage_is_incomplete": True},
        agent_id="test-agent",
    )
    assert record["cost_usd"] is None
    assert record["pricing_source"] == "unknown"
    assert record["cost_is_partial"] is True
    assert record["tokens"] == {}
    ok, reason = validate_record(record)
    assert ok, reason


@needs_real_captures
def test_grok_usage_is_incomplete_keeps_a_present_figure_flagged_partial():
    # Defensive: grok omits cost floats under the flag, but a figure that
    # does arrive is known to under-count, so it ships flagged partial.
    payload = _grok("result-cost-reported.json")
    payload["usage_is_incomplete"] = True
    record = record_from_grok_json(payload, agent_id="test-agent")
    assert record["cost_usd"] == pytest.approx(0.0370252)
    assert record["pricing_source"] == "harness_reported"
    assert record["cost_is_partial"] is True


@pytest.mark.parametrize("value", [False, None, "true", 1])
@needs_real_captures
def test_grok_completeness_flags_need_a_literal_true(value):
    payload = _grok("result-cost-reported.json")
    payload["usage_is_incomplete"] = value
    payload["cost_is_partial"] = value
    record = record_from_grok_json(payload, agent_id="test-agent")
    assert record["cost_is_partial"] is False


@needs_real_captures
def test_grok_cost_as_string_stays_valid():
    payload = _grok("result-cost-reported.json")
    payload["total_cost_usd"] = "0.0123"  # a cost given as a string
    del payload["total_cost_usd_ticks"]  # (the ticks figure, when present, is read first)
    record = record_from_grok_json(payload, agent_id="test-agent")
    assert record["cost_usd"] is None
    assert record["pricing_source"] == "unknown"
    ok, reason = validate_record(record)
    assert ok, reason


@needs_real_captures
def test_grok_request_id_defaults_to_session_id():
    record = record_from_grok_json(
        _grok("result-cost-reported.json"), agent_id="test-agent"
    )
    assert record["request_id"] == record["session_id"]
    override = record_from_grok_json(
        _grok("result-cost-reported.json"), agent_id="test-agent", request_id="req-9"
    )
    assert override["request_id"] == "req-9"


@needs_real_captures
def test_grok_cli_reads_file_and_appends(tmp_path):
    src = tmp_path / "result.json"
    src.write_text((FIXTURES / "grok" / "result-cost-reported.json").read_text())
    sink_path = tmp_path / "records.jsonl"
    assert grok_main([str(src), "--sink", str(sink_path), "--agent-id", "test-agent"]) == 0
    (line,) = sink_path.read_text().splitlines()
    record = json.loads(line)
    assert record["harness"] == "grok-cli"
    assert record["cost_usd"] == pytest.approx(0.0370252)


def test_grok_cli_bad_input_exits_zero(tmp_path, capsys):
    src = tmp_path / "bad.json"
    src.write_text("not json")
    assert grok_main([str(src), "--sink", str(tmp_path / "r.jsonl")]) == 0
    assert "skipping" in capsys.readouterr().err


# ------------------------------------------------------------------- sdk

def test_sdk_dict_and_attribute_inputs_map_identically():
    data = json.loads((FIXTURES / "sdk" / "usage-object.json").read_text())
    from_dict = record_from_sdk_usage(data, agent_id="test-agent")
    from_attrs = record_from_sdk_usage(_AttrUsage(data), agent_id="test-agent")
    for record in (from_dict, from_attrs):
        assert record["tokens"] == {"input": 900, "output": 210}
        assert record["model"] == "demo-model-large"
        assert record["harness"] == "anthropic-sdk"
        assert record["cost_usd"] is None
        assert record["pricing_source"] == "unknown"


def test_sdk_request_id_generated_vs_supplied():
    data = {"input_tokens": 1, "output_tokens": 1}
    first = record_from_sdk_usage(data, agent_id="test-agent")
    second = record_from_sdk_usage(data, agent_id="test-agent")
    assert first["request_id"] != second["request_id"]  # generated uuid4s
    supplied = record_from_sdk_usage(data, agent_id="test-agent", request_id="req-7")
    assert supplied["request_id"] == "req-7"


def test_sdk_reported_cost_and_sink():
    sink = ListSink()
    record = record_from_sdk_usage(
        {"input_tokens": 5}, agent_id="test-agent", model="demo-model-small",
        cost_usd=0.5, sink=sink,
    )
    assert record["cost_usd"] == pytest.approx(0.5)
    assert record["pricing_source"] == "harness_reported"
    assert record["model"] == "demo-model-small"
    assert sink.records == [record]


# -------------------------- pre-publication amendment: cost_basis, attempt


@needs_real_captures
def test_grok_cost_basis_arg_flag_and_default(tmp_path, monkeypatch):
    payload = _grok("result-cost-reported.json")
    assert "cost_basis" not in record_from_grok_json(payload, agent_id="test-agent")
    assert (
        record_from_grok_json(payload, agent_id="test-agent", cost_basis="metered")[
            "cost_basis"
        ]
        == "metered"
    )
    src = tmp_path / "result.json"
    src.write_text(json.dumps(payload))
    sink_path = tmp_path / "records.jsonl"
    assert grok_main([str(src), "--sink", str(sink_path), "--cost-basis", "metered"]) == 0
    monkeypatch.setenv("ALR_EMIT_COST_BASIS", "api-equivalent")
    assert grok_main([str(src), "--sink", str(sink_path)]) == 0
    first, second = (json.loads(line) for line in sink_path.read_text().splitlines())
    assert first["cost_basis"] == "metered"
    assert second["cost_basis"] == "api-equivalent"
    for record in (first, second):
        assert "supersedes" not in record  # grok never replaces a record
        assert validate_record(record) == (True, "")


def test_hermes_cost_basis_from_constructor_or_env(monkeypatch):
    def one_record(**kwargs):
        sink = ListSink()
        obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink, **kwargs)
        obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"cost_usd": 0.1})
        obs.flush_turn(turn_id="t1", request_id="req-1")
        return sink.records[0]

    assert "cost_basis" not in one_record()
    assert one_record(cost_basis="metered")["cost_basis"] == "metered"
    monkeypatch.setenv("ALR_EMIT_COST_BASIS", "api-equivalent")
    record = one_record()
    assert record["cost_basis"] == "api-equivalent"
    # one record per turn, each distinct work: never a supersede
    assert "supersedes" not in record
    assert "permission_denials" not in record


def test_sdk_cost_basis_and_attempt():
    data = {"input_tokens": 5}
    record = record_from_sdk_usage(
        data, agent_id="test-agent", cost_usd=0.5, cost_basis="metered",
        request_id="req-3", attempt=2,
    )
    assert record["cost_basis"] == "metered"
    assert record["attempt"] == 2
    assert "supersedes" not in record
    assert validate_record(record) == (True, "")
    bare = record_from_sdk_usage(data, agent_id="test-agent")
    assert "cost_basis" not in bare
    assert "attempt" not in bare
