"""Eager turn index, Hermes.

The rule: a turn's index is assigned at its ``pre_llm_call`` (per session, the count of
``pre_llm_call`` events whose ``turn_id`` is new), replacing the lazy ``_take_turn_index`` that
numbers turns in EMISSION order. The captured fixtures predate the ``pre_llm_call`` registration, so
``eager_index_support.with_pre_llm_calls`` synthesizes one before each turn's first call.

- The property that an auxiliary call never takes a turn index passes today and stays pinned.
- The in-order agreement passes today (start order == emission order in the fixtures).
- The out-of-order case once failed (marked ``xfail(strict=True)``); the adapter now fixes the
  index at a turn's start (``pre_llm_call``, else its first API or tool call) and the marker is
  gone.
"""

from __future__ import annotations

import copy
import json

import pytest
from capture_support import needs_real_captures

from alr_emit.adapters.hermes import EXTENSION_FIELD, AlrEmitObserver
from eager_index_support import eager_hermes_indexes, with_pre_llm_calls
from test_hermes_hooks import ListSink, _decode, _hook_table, _sequence
from test_hermes_real_0216 import _real_doc

FIXTURES = {
    "synthetic-0.21.6": lambda: _sequence("hook-sequence-0.21.6.json")["events"],
    "real-0.21.6": lambda: _real_doc()["events"],
}
# the real capture is absent from an exported tree: its cases skip there
FIXTURE_PARAMS = [pytest.param(name, marks=needs_real_captures) if name.startswith("real-") else name
                  for name in sorted(FIXTURES)]


def _replay(events: list[dict]) -> list[dict]:
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="capture", record_sink=sink)
    table = _hook_table(obs)
    table["pre_llm_call"] = lambda **_: None  # the plugin does not register it yet
    for event in events:
        table[event["hook"]](**_decode(json.loads(json.dumps(event["kwargs"]))))
    obs.flush_all()
    return sink.records


def _key(record: dict) -> tuple[str, int]:
    ext = record.get(EXTENSION_FIELD)
    child = ext.get("child_session_id") if isinstance(ext, dict) else None
    return (child or record["session_id"], record["turn_index"])


@pytest.mark.parametrize("name", FIXTURE_PARAMS)
def test_aux_calls_never_take_a_turn_index(name):
    events = FIXTURES[name]()
    records = _replay(events)
    aux = [r for r in records if str(r.get("task_class", "")).startswith("aux")]
    turns = [r for r in records if "turn_index" in r]
    assert aux, "the fixture must exercise standalone auxiliary records"
    assert all("turn_index" not in r for r in aux)
    # in-turn aux (compression, titling) adds usage but no extra index: per session the indexes
    # are contiguous 1..n and n is the number of distinct non-aux turn ids
    expected: dict[str, set[str]] = {}
    for e in events:
        kw = e["kwargs"]
        if e["hook"] in ("post_api_request", "post_tool_call", "post_llm_call") and kw.get("turn_id"):
            expected.setdefault(kw["session_id"], set()).add(kw["turn_id"])
    per_session: dict[str, list[int]] = {}
    for r in turns:
        per_session.setdefault(_key(r)[0], []).append(r["turn_index"])
    assert {s: len(v) for s, v in per_session.items()} == {s: len(v) for s, v in expected.items()}
    for indexes in per_session.values():
        assert sorted(indexes) == list(range(1, len(indexes) + 1))


@pytest.mark.parametrize("name", FIXTURE_PARAMS)
def test_eager_rule_equals_todays_index_for_in_order_fixtures(name):
    events = FIXTURES[name]()
    eager = eager_hermes_indexes(with_pre_llm_calls(events))
    assert eager
    assert {i for i in eager.values()} >= {1}
    records = _replay(events)
    adapter = {_key(r) for r in records if "turn_index" in r}
    assert adapter == {(session, index) for (session, _turn), index in eager.items()}


@needs_real_captures
def test_the_pre_llm_call_insertion_is_a_real_change_and_leaves_other_events_alone():
    events = FIXTURES["real-0.21.6"]()
    rewritten = with_pre_llm_calls(events)
    starts = [e for e in rewritten if e["hook"] == "pre_llm_call"]
    assert starts and len(rewritten) == len(events) + len(starts)
    assert [e for e in rewritten if e["hook"] != "pre_llm_call"] == events


def _root_turn_events() -> tuple[list[dict], str, str]:
    """Two root-session turns, A then B, as captured in the real fixture."""
    events = _real_doc()["events"]
    root = events[0]["kwargs"]["session_id"]
    turn_a = events[0]["kwargs"]["turn_id"]
    turn_b = next(
        e["kwargs"]["turn_id"]
        for e in events
        if e["kwargs"].get("session_id") == root and e["kwargs"].get("turn_id") not in ("", None, turn_a)
    )
    keep = [
        e
        for e in events
        if e["hook"] in ("post_api_request", "post_llm_call")
        and e["kwargs"].get("turn_id") in (turn_a, turn_b)
    ]
    return keep, turn_a, turn_b


def _request_ids(events: list[dict]) -> list[dict]:
    """Name each flush by its turn id so the record can be traced to its turn (root, so honoured)."""
    out = copy.deepcopy(events)
    for e in out:
        if e["hook"] == "post_llm_call":
            e["kwargs"]["request_id"] = e["kwargs"]["turn_id"]
    return out


@needs_real_captures
def test_in_order_flush_numbers_a_then_b():
    keep, turn_a, turn_b = _root_turn_events()
    keep = _request_ids(keep)
    flushes = [e["kwargs"]["turn_id"] for e in keep if e["hook"] == "post_llm_call"]
    assert flushes == [turn_a, turn_b]
    got = {r["request_id"]: r["turn_index"] for r in _replay(keep)}
    assert got == {turn_a: 1, turn_b: 2}


@needs_real_captures
def test_turn_started_first_but_flushed_last_keeps_its_start_order_index():
    keep, turn_a, turn_b = _root_turn_events()
    api = {t: [e for e in keep if e["hook"] == "post_api_request" and e["kwargs"]["turn_id"] == t] for t in (turn_a, turn_b)}
    flush = {t: [e for e in keep if e["hook"] == "post_llm_call" and e["kwargs"]["turn_id"] == t] for t in (turn_a, turn_b)}
    # A starts, B starts, B is flushed, A is flushed
    reordered = _request_ids(api[turn_a] + api[turn_b] + flush[turn_b] + flush[turn_a])
    assert reordered != _request_ids(keep)  # the reorder really changed the sequence
    eager = eager_hermes_indexes(with_pre_llm_calls(reordered))
    root = reordered[0]["kwargs"]["session_id"]
    assert eager == {(root, turn_a): 1, (root, turn_b): 2}  # start order
    got = {r["request_id"]: r["turn_index"] for r in _replay(reordered)}
    assert got == {turn_a: 1, turn_b: 2}
