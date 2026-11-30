"""Hermes observer against a REAL Hermes 0.21.6 capture (2026-10-12).

``fixtures/hermes/real-0.21.6/hook-sequence.json`` is the shim's seven hooks
as a plugin host (``plugins.isolation: host``) delivered them in a real
run; ``records-emitted-by-shim.jsonl`` is what the shim wrote in that same
run. Replaying the first through a fresh observer must reproduce the second.
"""

from __future__ import annotations

import json
from pathlib import Path

from alr_emit import validate_record
from alr_emit.record import TOKEN_KEYS

from capture_support import needs_real_captures
from test_hermes_hooks import (
    ListSink,
    _fixture_token_total,
    _hook_table,
    _record_token_total,
    _decode,
)
from alr_emit.adapters.hermes import AlrEmitObserver

pytestmark = needs_real_captures


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REAL = PACKAGE_ROOT / "fixtures" / "hermes" / "real-0.21.6"
SYNTHETIC = PACKAGE_ROOT / "fixtures" / "hermes" / "hook-sequence-0.21.6.json"

# Fields that legitimately differ between the real run and a replay:
#   alr_id       fresh uuid4 per record
#   emitted_at   wall clock at emission
#   agent_id     redacted in the fixture ("capture"); the replay passes its own
#   request_id   a fresh uuid4 for turn records (hermes gives none); for
#                aux-* and ``<session>:sub:<child>:tNNNN`` ids it is derived
#                from the payload and compared exactly (see _request_key)
# The old shim wrote no turn grain, so the fields it added are dropped before
# comparing: turn_index, parent_request_id, parent_inclusion (and the
# extension's parent_turn note), and the old child records' attempt number
# (it numbered a child's turns); the child id's ":tNNNN" suffix is stripped.
# started_at / finished_at / wall_ms come from the payload timestamps and
# are compared exactly.
VOLATILE = {"alr_id", "emitted_at", "agent_id", "request_id"}
TURN_GRAIN = {"turn_index", "parent_request_id", "parent_inclusion"}


def _real_doc() -> dict:
    return json.loads((REAL / "hook-sequence.json").read_text(encoding="utf-8"))


def _real_records() -> list[dict]:
    """The records the shim emitted, read under today's xAI rule: every call of the capture
    named Hermes's ``xai``, and xAI reports reasoning beside the output tokens, so each
    record's ``output`` now holds its ``reasoning`` too (the capture predates the rule)."""
    lines = (REAL / "records-emitted-by-shim.jsonl").read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        if line.strip():
            record = json.loads(line)
            tokens = record.get("tokens") or {}
            if tokens.get("reasoning"):
                tokens["output"] = tokens.get("output", 0) + tokens["reasoning"]
            out.append(record)
    return out


def _replay_real() -> list[dict]:
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="capture", record_sink=sink)
    table = _hook_table(obs)
    for event in _real_doc()["events"]:
        kwargs = _decode(json.loads(json.dumps(event["kwargs"])))  # the JSON wire
        table[event["hook"]](**kwargs)
    obs.flush_all()
    return sink.records


def _request_key(record: dict) -> str:
    rid = record["request_id"]
    if rid.startswith("aux-"):
        return rid
    if ":sub:" in rid:
        return rid.rsplit(":t", 1)[0]  # the old shim's id: no turn suffix
    return "turn"  # uuid4; matched by the stable fields below


def _stable(record: dict) -> dict:
    out = {k: v for k, v in record.items() if k not in VOLATILE | TURN_GRAIN}
    if "hermes_subagent" in out:
        out.pop("attempt", None)
        out["hermes_subagent"] = {
            k: v for k, v in out["hermes_subagent"].items() if k != "parent_turn"
        }
    return out


def _canon(records: list[dict]) -> list[tuple]:
    rows = [(_request_key(r), json.dumps(_stable(r), sort_keys=True)) for r in records]
    return sorted(rows)


def test_replay_reproduces_what_the_shim_emitted():
    real, replayed = _real_records(), _replay_real()
    assert len(real) == len(replayed) == 9
    # provider is newer than the capture: every call named Hermes's "xai"
    assert {r.get("provider") for r in replayed} == {"x_ai"}
    assert all("provider" not in r for r in real)
    replayed = [{k: v for k, v in r.items() if k != "provider"} for r in replayed]
    assert _canon(replayed) == _canon(real)
    for r in replayed:
        ok, reason = validate_record(r)
        assert ok, reason


def test_per_record_headline_fields_match():
    real = {(_request_key(r), json.dumps(r["tokens"], sort_keys=True)): r for r in _real_records()}
    for r in _replay_real():
        twin = real[(_request_key(r), json.dumps(r["tokens"], sort_keys=True))]
        for key in ("tokens", "model", "llm_calls", "session_id"):
            assert r.get(key) == twin.get(key), key


def test_tokens_neither_missed_nor_double_counted():
    doc = _real_doc()
    expected = _fixture_token_total(doc)
    expected["output"] += expected["reasoning"]  # xAI: reasoning is reported beside output
    assert _record_token_total(_replay_real()) == expected
    assert _record_token_total(_real_records()) == expected
    assert set(expected) == set(TOKEN_KEYS)


def test_children_carry_the_root_session_as_parent():
    records = _replay_real()
    children = [r for r in records if ":sub:" in r["request_id"]]
    assert len(children) == 2
    root = next(r for r in records if r.get("tool_calls") == [{"name": "delegate_task", "count": 1}])
    for child in children:
        assert child["session_id"] == root["session_id"]
        assert child["hermes_subagent"]["parent_session_id"] == root["session_id"]
        child_id = child["hermes_subagent"]["child_session_id"]
        assert child["request_id"] == f"{root['session_id']}:sub:{child_id}:t0001"
    assert all("hermes_subagent" not in r for r in records if ":sub:" not in r["request_id"])


def test_subagent_start_precedes_each_childs_first_api_request():
    """(a) the link is known before the child's usage arrives."""
    events = _real_doc()["events"]
    starts = {
        e["kwargs"]["child_session_id"]: i
        for i, e in enumerate(events) if e["hook"] == "subagent_start"
    }
    assert len(starts) == 2
    for child, start_at in starts.items():
        first = next(
            i for i, e in enumerate(events)
            if e["hook"] == "post_api_request" and e["kwargs"].get("session_id") == child
        )
        assert start_at < first


def test_real_usage_keys_equal_the_synthetic_fixtures():
    """(b) the synthetic 0.21.6 sequence models the usage dict faithfully."""
    synthetic = json.loads(SYNTHETIC.read_text(encoding="utf-8"))

    def keys(doc: dict) -> set[str]:
        return {
            k for e in doc["events"]
            if e["hook"] in ("post_api_request", "post_auxiliary_call")
            for k in (e["kwargs"].get("usage") or {})
        }

    assert keys(_real_doc()) == keys(synthetic)


def test_no_record_carries_a_cost():
    for r in _replay_real() + _real_records():
        assert r["cost_usd"] is None
        assert r["pricing_source"] == "unknown"
