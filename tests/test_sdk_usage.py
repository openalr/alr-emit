"""SDK adapter against the anthropic ``Usage`` / ``BetaUsage`` shape.

The fixtures are synthetic, shaped per the field set of ``anthropic``
1.13.0. Where the SDK is importable the fixtures are also parsed into
its models, so the attribute-shaped path is exercised on the real
classes and the fixtures cannot carry a field the SDK does not define.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alr_emit import validate_record
from alr_emit.adapters.sdk import EXTENSION_FIELD, record_from_sdk_usage

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sdk"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _Attrs:
    """Attribute-shaped stand-in, nested parts included."""

    def __init__(self, data: dict) -> None:
        for key, value in data.items():
            if isinstance(value, dict):
                value = _Attrs(value)
            elif isinstance(value, list):
                value = [_Attrs(v) if isinstance(v, dict) else v for v in value]
            setattr(self, key, value)


def _comparable(record: dict) -> dict:
    return {k: v for k, v in record.items() if k not in ("alr_id", "emitted_at", "finished_at")}


def test_full_usage_maps_every_billable_field():
    record = record_from_sdk_usage(
        _fixture("usage-full.json"), agent_id="test-agent", model="demo-model-large",
        request_id="req-1", session_id="loop-1",
    )
    ok, reason = validate_record(record)
    assert ok, reason
    assert record["tokens"] == {
        "input": 1800, "output": 640, "cache_read": 12000, "cache_write": 3000,
        "reasoning": 410,
    }
    assert record["session_id"] == "loop-1"
    assert record[EXTENSION_FIELD] == {
        "service_tier": "standard",
        "inference_geo": "demo-region",
        "cache_write_5m": 1000,
        "cache_write_1h": 2000,
        "server_tool_use": {"web_search_requests": 3, "web_fetch_requests": 1},
    }
    assert record["cost_usd"] is None  # per-request tool billing never becomes a cost
    assert record["pricing_source"] == "unknown"


def test_reasoning_is_a_breakdown_of_output_not_an_addition():
    record = record_from_sdk_usage(_fixture("usage-full.json"), agent_id="test-agent")
    assert record["tokens"]["output"] == 640  # thinking stays inside output
    assert record["tokens"]["reasoning"] <= record["tokens"]["output"]


def test_beta_iterations_add_compaction_and_advisor_tokens():
    record = record_from_sdk_usage(
        _fixture("usage-beta-iterations.json"), agent_id="test-agent",
        model="demo-model-large",
    )
    ok, reason = validate_record(record)
    assert ok, reason
    # top level + the compaction and advisor_message entries; message entries not added
    assert record["tokens"] == {"input": 2400 + 6000 + 1000, "output": 500 + 700 + 300, "cache_read": 9000}
    assert record["models"] == ["demo-model-large", "demo-model-advisor"]
    ext = record[EXTENSION_FIELD]
    assert ext["service_tier"] == "priority"
    assert ext["speed"] == "fast"
    assert ext["cache_write_5m"] == 0 and ext["cache_write_1h"] == 0
    assert [e["type"] for e in ext["iterations"]] == ["message", "compaction", "advisor_message"]
    assert ext["iterations"][2] == {
        "type": "advisor_message", "model": "demo-model-advisor",
        "input": 1000, "output": 300,
    }


def test_minimal_usage_has_no_extension_field():
    record = record_from_sdk_usage(_fixture("usage-object.json"), agent_id="test-agent")
    assert EXTENSION_FIELD not in record
    assert "models" not in record and "session_id" not in record


@pytest.mark.parametrize("name", ["usage-full.json", "usage-beta-iterations.json"])
def test_dict_and_attribute_shapes_map_identically(name):
    data = _fixture(name)
    from_dict = record_from_sdk_usage(data, agent_id="test-agent", request_id="r")
    from_attrs = record_from_sdk_usage(_Attrs(data), agent_id="test-agent", request_id="r")
    assert _comparable(from_dict) == _comparable(from_attrs)


def test_malformed_parts_are_ignored():
    usage = {
        "input_tokens": 5, "output_tokens": True, "output_tokens_details": "x",
        "cache_creation": {"ephemeral_5m_input_tokens": -1}, "server_tool_use": [],
        "service_tier": 3, "iterations": [{"input_tokens": 9}, "x", {"type": "compaction"}],
    }
    record = record_from_sdk_usage(usage, agent_id="test-agent")
    ok, reason = validate_record(record)
    assert ok, reason
    assert record["tokens"] == {"input": 5}
    assert record[EXTENSION_FIELD] == {"iterations": [{"type": "compaction"}]}


# ------------------------------------------------ anthropic 1.13.0 models

@pytest.mark.parametrize(
    "name, model_path",
    [
        ("usage-full.json", "anthropic.types:Usage"),
        ("usage-beta-iterations.json", "anthropic.types.beta:BetaUsage"),
    ],
)
def test_fixtures_parse_into_sdk_models_and_map_identically(name, model_path):
    module_name, cls_name = model_path.split(":")
    module = pytest.importorskip(module_name)
    cls = getattr(module, cls_name)
    data = _fixture(name)
    assert set(data) <= set(cls.model_fields), set(data) - set(cls.model_fields)
    parsed = cls.model_validate(data)
    from_model = record_from_sdk_usage(parsed, agent_id="test-agent", request_id="r")
    from_dict = record_from_sdk_usage(data, agent_id="test-agent", request_id="r")
    assert _comparable(from_model) == _comparable(from_dict)


def test_records_pass_the_frozen_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema_path = FIXTURES.parents[2] / "openalr" / "schema" / "alr-0.1.schema.json"
    if not schema_path.is_file():
        pytest.skip("frozen schemas from the OpenALR spec repo (openalr) not present")
    validator = jsonschema.Draft202012Validator(json.loads(schema_path.read_text()))
    for name in ("usage-full.json", "usage-beta-iterations.json", "usage-object.json"):
        validator.validate(record_from_sdk_usage(_fixture(name), agent_id="test-agent"))


def test_a_cost_in_parent_call_record_carries_the_figure_as_a_share():
    from alr_emit.adapters.sdk import record_from_sdk_usage

    rec = record_from_sdk_usage({"input_tokens": 3, "output_tokens": 2}, cost_usd=0.02,
                                parent_request_id="p", parent_inclusion="cost_in_parent")
    assert rec["cost_usd"] is None and rec["cost_share_usd"] == 0.02
    sep = record_from_sdk_usage({"input_tokens": 3, "output_tokens": 2}, cost_usd=0.02,
                                parent_request_id="p", parent_inclusion="separate")
    assert sep["cost_usd"] == 0.02 and "cost_share_usd" not in sep
