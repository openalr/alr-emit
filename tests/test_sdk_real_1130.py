"""anthropic SDK 1.13.0: the adapter against a REAL advisor-tool response (2026-10-12).

The recorded usage shows the top-level counters equal the two ``message``
iterations only; the ``advisor_message`` iteration (a different model) is
not included, so the adapter adds it. ``fallback_message`` is unverified.
"""

from __future__ import annotations

import json
from pathlib import Path

from capture_support import needs_real_captures

from alr_emit import validate_record
from alr_emit.adapters.sdk import EXTENSION_FIELD, record_from_sdk_usage

pytestmark = needs_real_captures

REAL = Path(__file__).resolve().parents[1] / "fixtures" / "sdk" / "real-1.13.0"


def _response() -> dict:
    return json.loads((REAL / "advisor-response.json").read_text(encoding="utf-8"))


def test_real_advisor_response_adds_advisor_iteration_tokens():
    response = _response()
    record = record_from_sdk_usage(
        response["usage"], agent_id="test-agent", model=response["model"]
    )
    ok, reason = validate_record(record)
    assert ok, reason
    assert record["tokens"] == {"input": 2215 + 2633, "output": 53 + 130}
    assert record["tokens"]["input"] == 4848 and record["tokens"]["output"] == 183
    assert record["models"] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    iterations = record[EXTENSION_FIELD]["iterations"]
    assert [e["type"] for e in iterations] == ["message", "advisor_message", "message"]
    assert iterations[1] == {
        "type": "advisor_message", "model": "claude-sonnet-5-5",
        "input": 2633, "output": 130,
    }


def test_message_only_iterations_are_not_added():
    response = _response()
    usage = dict(response["usage"])
    usage["iterations"] = [e for e in usage["iterations"] if e["type"] == "message"]
    record = record_from_sdk_usage(usage, agent_id="test-agent", model=response["model"])
    assert record["tokens"] == {"input": 2215, "output": 53}
