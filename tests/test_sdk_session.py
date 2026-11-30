"""SdkSession: turn grain for a caller-run agent loop."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alr_emit import validate_record
from alr_emit.adapters.sdk import EXTENSION_FIELD, SdkSession, record_from_sdk_usage

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sdk"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _u(i: int, o: int, **extra) -> dict:
    return {"input_tokens": i, "output_tokens": o, **extra}


def _valid(record: dict) -> None:
    ok, reason = validate_record(record)
    assert ok, reason


def _one_turn(session: SdkSession, *usages, model="m-a", cost=None):
    turn = session.turn()
    for usage in usages:
        turn.add(usage, model=model)
    return turn, turn.end(cost_usd=cost)


def test_turn_indexes_and_ids():
    s = SdkSession("agent", "sess")
    recs = [_one_turn(s, _u(1, 1))[1] for _ in range(3)]
    assert [r["turn_index"] for r in recs] == [1, 2, 3]
    assert [r["request_id"] for r in recs] == ["sess:t0001", "sess:t0002", "sess:t0003"]
    assert all(r["session_id"] == "sess" and r["turns"] == 1 for r in recs)
    assert s.records == recs
    for r in recs:
        _valid(r)
        assert "parent_request_id" not in r and "parent_inclusion" not in r


def test_default_session_id_is_uuid():
    assert len(SdkSession("a").session_id) == 36


def test_two_call_turn_is_one_record_with_summed_tokens():
    s = SdkSession("agent", "sess")
    turn = s.turn()
    turn.add(_u(10, 5, cache_read_input_tokens=100), model="m-a")
    turn.add(_u(20, 7, cache_creation_input_tokens=3), model="m-b")
    rec = turn.end()
    _valid(rec)
    assert len(s.records) == 1
    assert rec["llm_calls"] == 2
    assert rec["tokens"] == {"input": 30, "output": 12, "cache_read": 100, "cache_write": 3}
    assert rec["model"] == "m-b"  # most output tokens
    assert rec["models"] == ["m-a", "m-b"]
    assert rec["started_at"] and rec["wall_ms"] >= 0
    assert [c["model"] for c in rec[EXTENSION_FIELD]["calls"]] == ["m-a", "m-b"]


def test_primary_model_tie_goes_to_first_seen():
    s = SdkSession("agent", "sess")
    turn = s.turn()
    turn.add(_u(1, 4), model="first")
    turn.add(_u(1, 4), model="second")
    assert turn.end()["model"] == "first"


def test_single_model_has_no_models_list():
    _, rec = _one_turn(SdkSession("a", "s"), _u(1, 1), _u(1, 1))
    assert "models" not in rec and rec["model"] == "m-a"


def test_usage_model_attribute_is_the_fallback():
    s = SdkSession("a", "s")
    turn = s.turn()
    turn.add({**_u(1, 1), "model": "from-usage"})
    assert turn.end()["model"] == "from-usage"


def test_iterations_apply_per_call():
    s = SdkSession("a", "s")
    turn = s.turn()
    additive = _fixture("usage-beta-iterations.json")
    plain = _u(5, 5)
    turn.add(additive, model="demo-model-large")
    turn.add(plain, model="demo-model-large")
    rec = turn.end()
    _valid(rec)
    single = record_from_sdk_usage(additive, agent_id="a", model="demo-model-large")
    assert rec["tokens"]["input"] == single["tokens"]["input"] + 5
    assert rec["tokens"]["output"] == single["tokens"]["output"] + 5
    assert rec["models"] == ["demo-model-large", "demo-model-advisor"]
    calls = rec[EXTENSION_FIELD]["calls"]
    assert calls[0]["iterations"] == single[EXTENSION_FIELD]["iterations"]
    assert calls[0]["service_tier"] == "priority"
    assert calls[1] == {"model": "demo-model-large"}


def test_fallback_iteration_is_not_added():
    usage = _u(10, 10, iterations=[
        {"type": "message", "model": "m", "input_tokens": 10, "output_tokens": 10},
        {"type": "fallback_message", "model": "fb", "input_tokens": 99, "output_tokens": 99},
    ])
    _, rec = _one_turn(SdkSession("a", "s"), usage)
    assert rec["tokens"] == {"input": 10, "output": 10}
    assert rec["models"] == ["m-a", "m", "fb"]


def test_cost_mapping_and_null_when_absent():
    s = SdkSession("a", "s")
    _, none = _one_turn(s, _u(1, 1))
    _, some = _one_turn(s, _u(1, 1), cost=0.25)
    _, zero = _one_turn(s, _u(1, 1), cost=0.0)
    assert none["cost_usd"] is None and none["pricing_source"] == "unknown"
    assert some["cost_usd"] == 0.25 and some["pricing_source"] == "harness_reported"
    assert zero["cost_usd"] is None and zero["pricing_source"] == "unknown"
    for r in (none, some, zero):
        _valid(r)


def test_sink_and_cost_basis_and_version():
    seen: list[dict] = []
    s = SdkSession("a", "s", sink=seen.append, harness_version="9.9", cost_basis="metered")
    _, rec = _one_turn(s, _u(1, 1))
    assert seen == [rec]
    assert rec["harness_version"] == "9.9" and rec["cost_basis"] == "metered"
    assert rec["harness"] == "anthropic-sdk"


@pytest.mark.parametrize("inclusion", ["separate", "cost_in_parent", "included_in_parent"])
def test_child_links_to_spawning_turn(inclusion):
    seen: list[dict] = []
    s = SdkSession("a", "sess", sink=seen.append)
    parent = s.turn()
    parent.add(_u(1, 1), model="m")
    kid = s.child(parent=parent, inclusion=inclusion)
    assert kid.session_id == "sess:sub:1"
    _, krec = _one_turn(kid, _u(2, 2))
    parent.end()
    _valid(krec)
    assert krec["parent_request_id"] == "sess:t0001"
    assert krec["parent_inclusion"] == inclusion
    assert krec["request_id"] == "sess:sub:1:t0001" and krec["turn_index"] == 1
    assert krec["session_id"] == "sess:sub:1"
    assert len(seen) == 2 and s.records == seen  # shared sink and record list
    assert s.child(parent=parent).session_id == "sess:sub:2"


def test_child_default_is_separate_and_refusals():
    s = SdkSession("a", "sess")
    turn = s.turn()
    other = SdkSession("a", "o").turn()
    assert s.child(parent=turn)._link_inclusion == "separate"
    with pytest.raises(ValueError):
        s.child(parent=turn, inclusion="bogus")
    with pytest.raises(ValueError):
        s.child(parent=other)
    with pytest.raises(ValueError):
        s.child(parent="sess:t0001")  # type: ignore[arg-type]


def test_cost_in_session_with_close():
    s = SdkSession("a", "sess", cost_in_session=True)
    _, t1 = _one_turn(s, _u(3, 3))
    _, t2 = _one_turn(s, _u(4, 4))
    rec = s.close(cost_usd=1.5)
    for t in (t1, t2):
        _valid(t)
        assert t["parent_request_id"] == "sess" and t["parent_inclusion"] == "cost_in_parent"
        assert t["cost_usd"] is None
    _valid(rec)
    assert rec["request_id"] == "sess" and rec["session_id"] == "sess"
    assert rec["tokens"] == {} and rec["cost_usd"] == 1.5
    assert rec["pricing_source"] == "harness_reported" and rec["turns"] == 2
    assert s.records == [t1, t2, rec]


def test_close_without_figure_is_unknown():
    s = SdkSession("a", "sess", cost_in_session=True)
    assert s.close()["cost_usd"] is None


def test_children_of_cost_in_session_are_cost_in_parent():
    s = SdkSession("a", "sess", cost_in_session=True)
    parent = s.turn()
    parent.add(_u(1, 1))
    kid = s.child(parent=parent)
    _, krec = _one_turn(kid, _u(2, 2))
    parent.end()
    _valid(krec)
    assert krec["parent_request_id"] == "sess:t0001"
    assert krec["parent_inclusion"] == "cost_in_parent" and krec["cost_usd"] is None
    with pytest.raises(ValueError):
        s.child(parent=parent, inclusion="separate")
    with pytest.raises(ValueError):
        kid.close()


def test_refusals():
    s = SdkSession("a", "sess")
    turn = s.turn()
    turn.add(_u(1, 1))
    turn.end()
    with pytest.raises(ValueError):
        turn.end()
    with pytest.raises(ValueError):
        turn.add(_u(1, 1))
    with pytest.raises(ValueError):
        s.close(cost_usd=1.0)

    c = SdkSession("a", "c", cost_in_session=True)
    t = c.turn()
    t.add(_u(1, 1))
    with pytest.raises(ValueError):
        t.end(cost_usd=0.5)
    t.end()                                  # the refused end() left the turn open
    c.close(cost_usd=1.0)
    with pytest.raises(ValueError):
        c.close(cost_usd=1.0)
    with pytest.raises(ValueError):
        c.turn()


def test_a_turn_without_calls_still_emits_so_indexes_and_links_hold():
    seen: list[dict] = []
    s = SdkSession("a", "sess", sink=seen.append)
    parent = s.turn()
    child = s.child(parent)
    kid = child.turn()
    kid.add(_u(3, 1))
    kid.end()
    rec = parent.end()                       # the parent made no call of its own
    assert rec["llm_calls"] == 0 and rec["turn_index"] == 1
    assert all(v == 0 for v in rec["tokens"].values())
    assert seen[0]["parent_request_id"] == rec["request_id"]
    assert s.turn().end()["turn_index"] == 2
    for r in seen:
        assert validate_record(r)[0], r
    with pytest.raises(ValueError):
        t = s.turn()
        t.end()
        t.end()


def test_record_from_sdk_usage_turn_fields():
    rec = record_from_sdk_usage(
        _u(1, 1), agent_id="a", turn_index=2, session_id="s",
        parent_request_id="p", parent_inclusion="cost_in_parent",
    )
    _valid(rec)
    assert (rec["turn_index"], rec["parent_request_id"], rec["parent_inclusion"]) == (
        2, "p", "cost_in_parent")
    with pytest.raises(ValueError):
        record_from_sdk_usage(_u(1, 1), agent_id="a", parent_inclusion="separate")
    with pytest.raises(ValueError):
        record_from_sdk_usage(
            _u(1, 1), agent_id="a", parent_request_id="p", parent_inclusion="nope")
    with pytest.raises(ValueError):
        record_from_sdk_usage(_u(1, 1), agent_id="a", turn_index=0)


def test_close_refuses_while_a_turn_is_open():
    s = SdkSession("a", "sess", cost_in_session=True)
    t = s.turn()
    t.add(_u(1, 1))
    with pytest.raises(ValueError, match="still open"):
        s.close(cost_usd=1.0)
    t.end()
    assert s.close(cost_usd=1.0)["cost_usd"] == 1.0


class _Clock:
    """A controllable stand-in for the module's ``datetime``."""

    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self, tz=None) -> datetime:
        return self.t

    def tick(self, ms: int) -> None:
        self.t += timedelta(milliseconds=ms)


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr("alr_emit.adapters.sdk.datetime", c)
    return c


def test_turn_clock_starts_at_turn_not_at_first_add(clock):
    s = SdkSession("a", "s")
    t0 = clock.t
    turn = s.turn()
    clock.tick(300)  # the first API call runs before add()
    turn.add(_u(1, 1))
    clock.tick(200)  # the second call
    turn.add(_u(1, 1))
    rec = turn.end()
    assert rec["started_at"] == t0.isoformat()
    assert rec["wall_ms"] == 500


def test_one_call_turn_wall_covers_the_call(clock):
    s = SdkSession("a", "s")
    turn = s.turn()
    clock.tick(400)
    turn.add(_u(1, 1))
    assert turn.end()["wall_ms"] == 400


def test_zero_call_turn_clock_runs_from_turn(clock):
    s = SdkSession("a", "s")
    t0 = clock.t
    turn = s.turn()
    clock.tick(70)
    rec = turn.end()
    assert rec["started_at"] == t0.isoformat() and rec["wall_ms"] == 70


def test_child_turn_clock_starts_at_its_turn(clock):
    s = SdkSession("a", "s")
    parent = s.turn()
    clock.tick(50)
    kid = s.child(parent)
    kid_turn = kid.turn()
    t1 = clock.t
    clock.tick(250)
    kid_turn.add(_u(1, 1))
    rec = kid_turn.end()
    assert rec["started_at"] == t1.isoformat() and rec["wall_ms"] == 250
