"""The emitter's own validator agrees with the shipped JSON Schemas.

``alr_emit/validate.py`` restates the schema rules in plain Python (the runtime
has no dependencies). This runs it and the schemas the wheel ships (``spec/``,
judged by the spec's reference validator, which also asserts ``date-time``, the
one-value rule for reserved tag keys and a record's ``supersedes`` naming
itself) over the same documents, and asserts that they accept and refuse the
same ones: the cost fields (``cost_usd``, ``cost_share_usd`` with
``cost_in_parent``, ``cost_allocation``), reserved-key tag combinations, the
timestamps (including the coarsened rank form of every width), the enums, the
token counts, the credential, the other record fields, the amendment events and
the session events. The spec's own examples and the records this emitter wrote
in its fixtures are accepted by both.

The cross-item rules (SPEC 3.4: a session event's ``prev_seq`` is less than its
``seq``; SPEC 9.1: no two tasks of one plan carry the same task, and a task's
``planned_finish`` is not before its ``planned_start``) are each refused by the
emitter's validators, and each is shown to be the only fault of the document
refused.
"""

from __future__ import annotations

import importlib.util
import io
import itertools
import json
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import build_record
from alr_emit.plans import validate_plan
from alr_emit.validate import (
    validate_cost_correction,
    validate_grade,
    validate_record,
    validate_session_event,
    validate_tag_event,
)

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = ROOT / "spec" / "schema"
TOOLS = ROOT / "tests" / "fixtures" / "openalr_tools"
EXAMPLES = ROOT / "tests" / "fixtures" / "openalr_examples"
EMITTED = sorted((ROOT / "fixtures").rglob("records*.jsonl"))

EVENT_VALIDATORS = {
    "alr/0.1": validate_record,
    "alr-grade/0.1": validate_grade,
    "alr-cost/0.1": validate_cost_correction,
    "alr-tag/0.1": validate_tag_event,
    "alr-session/0.1": validate_session_event,
}
RESERVED_KEYS = ("project", "task", "client", "cost_center", "work_type")

_ABSENT = object()


@pytest.fixture(scope="module")
def spec_tool():
    """The spec's reference validator, with the schemas the wheel ships."""
    spec = importlib.util.spec_from_file_location("openalr_validate_conformance", TOOLS / "validate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module, module.load_validators(SHIPPED)


NO_UTC_FORM = frozenset({"0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"})


def _strings(value):
    """Every string inside a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _spec_accepts(spec_tool, doc) -> bool:
    """The reference validator's verdict on one document (one JSON Lines line)."""
    module, validators = spec_tool
    try:
        valid, _ = module.validate_stream([json.dumps(doc)], validators, out=io.StringIO())
    except OverflowError:
        # A spec-tool defect, carried to the openalr errata list: its RFC 3339
        # check converts the time to UTC and lets the OverflowError escape for a
        # time that has no UTC form (0001-01-01T00:00:00+14:00,
        # 9999-12-31T23:59:59-14:00), where it should report the document
        # invalid. Such a time is no valid timestamp (SPEC 2), so the escape
        # counts as a refusal here, for those two times only: any other
        # overflow fails the test.
        if not NO_UTC_FORM & set(_strings(doc)):
            raise
        return False
    return valid == 1


def _record(**fields):
    record = build_record(
        request_id="sess:t1", agent_id="agent-h", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z",
        cost_usd=0.5, pricing_source="harness_reported", cost_basis="metered")
    record.update(fields)
    return {k: v for k, v in record.items() if v is not _ABSENT}


def _verdicts(spec_tool, doc):
    """(spec verdict, emitter verdict) for one document."""
    return _spec_accepts(spec_tool, doc), EVENT_VALIDATORS[doc["alr_schema"]](doc)[0]


def _assert_agree(spec_tool, docs):
    bad = []
    for doc in docs:
        spec, emitter = _verdicts(spec_tool, doc)
        if spec != emitter:
            bad.append((json.dumps(doc, sort_keys=True), spec, emitter))
    assert not bad, (f"{len(bad)} of {len(docs)} disagree "
                     f"(document, spec accepts, emitter accepts): {bad[:5]}")


def _both_ways(spec_tool, docs):
    """The corpus holds documents both validators accept and both refuse."""
    verdicts = {_spec_accepts(spec_tool, d) for d in docs}
    assert verdicts == {True, False}


# --------------------------------------------------------------- cost fields

def _cost_field_corpus():
    costs = [0.5, 0, None, "0.5", True, -1]
    shares = [_ABSENT, None, 0.02, 0, -0.01, "0.02", True]
    allocations = [_ABSENT, None, "token-weighted", "", 1, True]
    inclusions = [_ABSENT, None, "separate", "cost_in_parent", "included_in_parent", "other"]
    parents = [_ABSENT, "sess"]
    docs = []
    for cost, share, allocation, inclusion, parent in itertools.product(
            costs, shares, allocations, inclusions, parents):
        docs.append(_record(cost_usd=cost, cost_share_usd=share, cost_allocation=allocation,
                            parent_inclusion=inclusion, parent_request_id=parent))
    return docs


def test_the_cost_fields_are_accepted_and_refused_alike(spec_tool):
    docs = _cost_field_corpus()
    assert len(docs) > 3000
    _both_ways(spec_tool, docs)
    _assert_agree(spec_tool, docs)


@pytest.mark.parametrize("fields, valid", [
    ({"cost_allocation": ""}, False),
    ({"cost_usd": None, "cost_allocation": "token-weighted"}, False),
    ({"cost_usd": None, "cost_allocation": "token-weighted", "parent_request_id": "sess",
      "parent_inclusion": "cost_in_parent", "cost_share_usd": 0.02}, True),
    ({"cost_share_usd": 0.02}, False),
    ({"cost_share_usd": 0.02, "parent_request_id": "sess", "parent_inclusion": "separate"}, False),
    ({"cost_usd": None, "cost_share_usd": 0.02, "parent_request_id": "sess",
      "parent_inclusion": "cost_in_parent"}, True),
])
def test_the_cost_field_cases_the_schema_decides(spec_tool, fields, valid):
    doc = _record(**fields)
    assert _verdicts(spec_tool, doc) == (valid, valid)


# ---------------------------------------------------------- reserved-key tags

def _reserved_tag_corpus():
    lists = [
        [], ["project"], ["project", "project:a"], ["Project:a", "Project:b"],
        ["projectx:a", "projectx:b"], ["effort:ACME-26-C-1201", "effort:ACME-26-C-1202"],
        ["project:a", "task:b", "client:c", "cost_center:d"], ["a:project:b", "a:project:c"],
        ["free", "free"],
    ]
    for key in RESERVED_KEYS:
        lists += [
            [f"{key}:a"], [f"{key}:"], [f"{key}:a", f"{key}:b"], [f"{key}:a", f"{key}:a"],
            [f"{key}:", f"{key}:a"], [f"{key}:a:b", f"{key}:c"], [f"{key}:a", "free", f"{key}:b"],
            [f"{key}:a", f"{key}:b", f"{key}:c"],
        ]
    for first, second in itertools.combinations(RESERVED_KEYS, 2):
        lists += [[f"{first}:a", f"{second}:a"], [f"{first}:a", f"{second}:a", f"{second}:b"]]
    return [_record(tags=tags) for tags in lists]


def test_reserved_key_tag_combinations_are_accepted_and_refused_alike(spec_tool):
    docs = _reserved_tag_corpus()
    _both_ways(spec_tool, docs)
    _assert_agree(spec_tool, docs)


@pytest.mark.parametrize("key", RESERVED_KEYS)
def test_two_tags_with_one_reserved_key_are_refused_by_both(spec_tool, key):
    doc = _record(tags=[f"{key}:alpha", f"{key}:beta"])
    assert _verdicts(spec_tool, doc) == (False, False)


# ---------------------------------------------------------------- timestamps

def _timestamp_corpus():
    stamps = [
        "2026-10-23T10:20:00Z", "2026-10-23T10:20:00.5Z", "2026-10-23T10:20:00+05:30",
        "2026-10-23T10:20:00-00:00", "2026-10-23t10:20:00z", "2026-10-23T23:59:60Z",
        "2026-10-23T24:00:00Z", "2026-02-30T10:20:00Z", "2026-02-29T10:20:00Z",
        "2024-02-29T10:20:00Z", "2026-10-23T10:20:00", "2026-10-23 10:20:00Z", "2026-10-23",
        "2026-10-23T10:20Z", "2026-10-23T10:20:00.Z", "2026-10-23T10:20:00+24:00",
        "2026-10-23T10:20:00+05:60", "2026-10-23T10:20:00+0530", "0001-01-01T00:00:00Z",
        "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "9999-12-31T23:59:59Z",
        "", 1760000000, None, True,
    ]
    # The coarsened form (SPEC 6): a UTC date with the order of instants kept as
    # a rank in the fractional seconds, one fixed width per set; any width
    # validates, and an exact midnight is rank 0.
    for width in (1, 2, 3, 6, 9, 12, 16, 20, 32):
        stamps += [f"2026-10-23T00:00:00.{0:0{width}d}Z", f"2026-10-23T00:00:00.{7:0{width}d}Z",
                   f"2026-10-23T00:00:00.{'9' * width}Z"]
    docs = []
    for stamp in stamps:
        for field in ("emitted_at", "finished_at", "started_at", "assigned_at"):
            docs.append(_record(**{field: stamp}))
    return docs


def test_the_timestamps_are_accepted_and_refused_alike(spec_tool):
    docs = _timestamp_corpus()
    _both_ways(spec_tool, docs)
    _assert_agree(spec_tool, docs)


@pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"])
def test_a_time_with_no_utc_form_is_refused_by_both(spec_tool, stamp):
    assert _verdicts(spec_tool, _record(emitted_at=stamp)) == (False, False)


def test_only_the_two_named_times_turn_an_overflow_into_a_refusal(spec_tool, monkeypatch):
    module, _ = spec_tool

    def overflow(*args, **kwargs):
        raise OverflowError("date value out of range")

    monkeypatch.setattr(module, "validate_stream", overflow)
    for stamp in sorted(NO_UTC_FORM):
        assert _spec_accepts(spec_tool, _record(started_at=stamp)) is False
    with pytest.raises(OverflowError):
        _spec_accepts(spec_tool, _record())
    with pytest.raises(OverflowError):
        _spec_accepts(spec_tool, _record(started_at="0001-01-01T00:00:00+13:59"))


# -------------------------------------------------- enums and the other fields

def _field_corpus():
    base = _record()
    cases = {
        "outcome": ["ok", "failed", "interrupted", "bogus", None, 1],
        "pricing_source": ["harness_reported", "unknown", "estimated", None],
        "cost_basis": ["metered", "api-equivalent", "other", None, 3],
        "origin_kind": ["human", "agent", "schedule", "other", None],
        "cost_is_partial": [True, False, None, "no", 0],
        "synthetic": [True, False, None, "no"],
        "tokens": [{}, {"input": 1}, {"input": -1}, {"input": 1.5}, {"input": True}, {"other": 1},
                   {"output": 2, "reasoning": 1, "cache_read": 0, "cache_write": 3}, None, []],
        "attempt": [1, 2, 0, -1, None, 1.5, True],
        "turn_index": [1, 0, None, "1", True],
        "turn_index_space": [None, "eager", "", 1],
        "supersedes": [None, "", "x", base["alr_id"]],
        "parent_request_id": [None, "", "p"],
        "parent_inclusion": ["separate", "cost_in_parent", "included_in_parent", "x", "", None],
        "provider": [None, "", "x", 1],
        "credential": [None, {}, {"kind": "api_key", "id": "k"}, {"kind": "x", "id": "k"},
                       {"label": "l"}, {"kind": "other"}, {"id": ""}, {"id": "k", "label": ""},
                       {"kind": None, "id": "k"}, {"id": 1}, [], "k"],
        "task_class": [None, "batch:writer", "Bad Class", "", "x" * 64, "x" * 65],
        "tags": [None, [], ["effort:ACME-26-C-1201"], ["Bad Tag"], [1], "x", ["x" * 128], ["x" * 129]],
        "models": [None, [], ["m"], [1], "m"],
        "wall_ms": [None, 0, -1, 1.5, True],
        "llm_calls": [None, 0, -1, 1.5],
        "notional_value_usd": [None, 0, 1.5, "1", True],
        "tool_calls": [None, [], {}, "x"],
        "runtime": [None, "x", 1],
    }
    docs = [base]
    for field, values in cases.items():
        docs.extend(_record(**{field: value}) for value in values)
    for field in ("alr_id", "request_id", "agent_id", "outcome", "emitted_at", "finished_at",
                  "tokens", "cost_usd", "cost_is_partial", "pricing_source", "synthetic"):
        docs.append({k: v for k, v in base.items() if k != field})
    return docs


def test_the_other_record_fields_are_accepted_and_refused_alike(spec_tool):
    docs = _field_corpus()
    _both_ways(spec_tool, docs)
    _assert_agree(spec_tool, docs)


# ---------------------------------------------------------- amendment events

def _event_corpus():
    grade = {"alr_schema": "alr-grade/0.1", "grade_id": "g1", "request_id": "sess:t1", "grade": 4,
             "grader": "human:pat", "graded_at": "2026-10-23T10:20:00Z"}
    cost = {"alr_schema": "alr-cost/0.1", "correction_id": "c1", "request_id": "sess:t1",
            "cost_usd": 0.25, "reason": "invoice", "occurred_at": "2026-10-23T10:20:00Z"}
    tag = {"alr_schema": "alr-tag/0.1", "tag_id": "t1", "tag": "project:a", "action": "add",
           "request_id": "sess:t1", "tagged_by": "human:pat", "tagged_at": "2026-10-23T10:20:00Z"}
    cases = [
        (grade, {"grade": [1, 5, 0, 6, 1.5, True, "4"], "graded_at": ["2026-10-23", None],
                 "comment": [None, "ok", 1], "grader": [1]}),
        (cost, {"cost_usd": [0, -1, None, "1", True], "occurred_at": ["2026-10-23T10:20:00"],
                "alr_id": [None, "", "a"], "cost_basis": [None, "metered", "x"], "source": [None, 1]}),
        (tag, {"action": ["remove", "bogus", None], "tag": ["project:", "Bad Tag", "", 1],
               "tagged_at": ["0001-01-01T00:00:00+14:00", "2026-10-23T00:00:00.000007Z"],
               "alr_id": [None, "", "a"], "reason": [None, "r", 1]}),
    ]
    docs = []
    for base, fields in cases:
        docs.append(dict(base))
        for field, values in fields.items():
            docs.extend(base | {field: value} for value in values)
        for field in base:
            if field != "alr_schema":
                docs.append({k: v for k, v in base.items() if k != field})
    return docs


def test_the_amendment_events_are_accepted_and_refused_alike(spec_tool):
    docs = _event_corpus()
    _both_ways(spec_tool, docs)
    _assert_agree(spec_tool, docs)


# ---------------------------------- the spec's examples and the emitter's own

def _example_documents():
    for path in sorted(EXAMPLES.glob("*.json")):
        if path.name == "SOURCE.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for doc in data if isinstance(data, list) else [data]:
            if isinstance(doc, dict) and doc.get("alr_schema") in EVENT_VALIDATORS:
                yield path.name, doc


def test_the_spec_examples_are_accepted_by_both(spec_tool):
    seen = list(_example_documents())
    assert len(seen) > 20
    refused = [(name, _verdicts(spec_tool, doc)) for name, doc in seen
               if _verdicts(spec_tool, doc) != (True, True)]
    assert refused == []


def _emitted_documents():
    for path in EMITTED:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                yield f"{path.relative_to(ROOT).as_posix()}:{n}", json.loads(line)


@needs_real_captures
def test_the_records_the_emitter_wrote_are_accepted_by_the_shipped_schemas(spec_tool):
    seen = list(_emitted_documents())
    assert len(EMITTED) >= 5 and sum(d.get("alr_schema") == "alr/0.1" for _, d in seen) > 20
    refused = [where for where, doc in seen if not _spec_accepts(spec_tool, doc)]
    assert refused == []
    refused = [where for where, doc in seen if doc.get("alr_schema") in EVENT_VALIDATORS
               and not EVENT_VALIDATORS[doc["alr_schema"]](doc)[0]]
    assert refused == []


# ------------------------------------------------------------ session events

def _session_event(**fields):
    event = {
        "alr_schema": "alr-session/0.1", "session_id": "sess-a", "agent_id": "agent-a",
        "harness": "example-cli", "seq": 3, "prev_seq": 2, "effective_from_turn": 4,
        "from": {"tags": ["project:p1"], "task_class": None, "emitting": True},
        "to": {"tags": ["project:p1", "task:p1:t1"], "task_class": "interactive",
               "emitting": True},
        "cause": "command", "changed_by": "operator-a",
        "changed_at": "2026-10-23T10:20:00Z", "reason": "example change",
    }
    event.update(fields)
    return {k: v for k, v in event.items() if v is not _ABSENT}


def _session_corpus():
    state = {"tags": [], "emitting": False}
    cases = {
        "seq": [1, 2, 4, 0, -1, 1.5, True, "3", None],
        "prev_seq": [None, 1, 2, 3, 4, 0, -2, 1.5, True, "2", _ABSENT],
        "effective_from_turn": [1, 0, True, None],
        "session_id": ["", 1, None], "agent_id": [""], "harness": [None], "cause": ["", "other"],
        "changed_at": ["2026-10-23T10:20:00", "2026-10-23", None],
        "changed_by": [None, 1, _ABSENT], "reason": [None, 2, _ABSENT],
        "from": [state, None, [], {"tags": []}, {"emitting": True}],
        "to": [state | {"tags": ["project:a", "project:b"]}, state | {"tags": ["a", "a"]},
               state | {"tags": ["bad tag"]}, state | {"tags": [1]}, state | {"tags": None},
               state | {"emitting": "yes"}, state | {"task_class": "Bad"},
               state | {"task_class": 1}, state | {"task_class": "batch"},
               state | {"x_extra": 1}],
    }
    docs = [_session_event()]
    for field, values in cases.items():
        docs.extend(_session_event(**{field: value}) for value in values)
    for field in ("session_id", "agent_id", "harness", "seq", "prev_seq", "effective_from_turn",
                  "from", "to", "cause", "changed_at"):
        docs.append(_session_event(**{field: _ABSENT}))
    return docs


def test_the_session_events_are_accepted_and_refused_alike(spec_tool):
    docs = _session_corpus()
    _both_ways(spec_tool, docs)
    _assert_agree(spec_tool, docs)
    # another schema's name is refused (the spec tool picks its schema by that name)
    assert validate_session_event(_session_event(alr_schema="alr-session/0.2"))[0] is False
    assert validate_session_event([_session_event()])[0] is False


# ------------------------------------------------------------ cross-item rules

@pytest.mark.parametrize("seq, prev_seq, valid", [
    (1, None, True), (2, 1, True), (9, 3, True),       # a gap is surfaced, never refused
    (2, 2, False), (2, 3, False), (1, 1, False),
])
def test_a_prev_seq_not_below_seq_is_refused_by_both(spec_tool, seq, prev_seq, valid):
    event = _session_event(seq=seq, prev_seq=prev_seq)
    assert _verdicts(spec_tool, event) == (valid, valid)
    if not valid:
        assert validate_session_event(event) == (False, "prev_seq must be less than seq")


def _plan():
    data = json.loads((EXAMPLES / "plan-accepted.json").read_text(encoding="utf-8"))
    plan = next(d for d in data if d.get("alr_schema") == "alr-plan/0.1" and d["plan_version"] == 1)
    return json.loads(json.dumps(plan))


def _repeat_a_task(plan):
    plan["tasks"].append(dict(plan["tasks"][0]))


def _same_name_new_content(plan):
    plan["tasks"].append(dict(plan["tasks"][1], task=plan["tasks"][0]["task"]))


def _finish_a_day_early(plan):
    plan["tasks"][0].update(planned_start="2026-10-24", planned_finish="2026-10-23")


def _finish_a_second_early(plan):
    plan["tasks"][0].update(planned_start="2026-10-24T09:00:00Z",
                            planned_finish="2026-10-24T08:59:59Z")


def _finish_the_same_day(plan):
    plan["tasks"][0].update(planned_start="2026-10-24", planned_finish="2026-10-24")


@pytest.mark.parametrize("mutate, reason", [
    (_repeat_a_task, "two tasks carry the same task"),
    (_same_name_new_content, "two tasks carry the same task"),
    (_finish_a_day_early, "is before planned_start"),
    (_finish_a_second_early, "is before planned_start"),
    (_finish_the_same_day, None),
])
def test_a_plan_breaking_a_cross_item_rule_is_refused(spec_tool, mutate, reason):
    plan = _plan()
    assert _spec_accepts(spec_tool, plan) and validate_plan(plan) == (True, "")
    mutate(plan)
    # The schema cannot state these rules (its $comment says so), so the
    # document is otherwise valid: the rule is the only reason it is refused.
    assert _spec_accepts(spec_tool, plan)
    ok, why = validate_plan(plan)
    if reason is None:
        assert (ok, why) == (True, "")
    else:
        assert not ok and reason in why, why
