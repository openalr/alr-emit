"""Earned value (SPEC §9.3): ``viewer.ev.report``, one hand-computed fixture per rule.

Each test names the step of SPEC §9.3 it pins. Every figure below is worked out by
hand in the comment beside it; money is an exact decimal string, a ratio has
``ev.PLACES`` places. The spec's own examples (``plan-accepted.json``,
``replan-withdrawal.json``, ``plan-no-human-effort.json``) are checked against the
figures their README states.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from dashboard_page_support import rec, write_jsonl

from alr_emit.viewer import corpus as corpus_mod
from alr_emit.viewer import ev

EXAMPLES = Path(__file__).resolve().parent / "fixtures" / "openalr_examples"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def plan(version=1, *, project="P1", basis="metered", issued_at="2026-10-01T00:00:00Z",
         tasks=None, dropped=None):
    doc = {"alr_schema": "alr-plan/0.1", "project": project, "cost_basis": basis,
           "plan_version": version, "issued_at": issued_at, "issued_by": "owner-1",
           "tasks": tasks or [{"task": "a", "budget_usd": 10}]}
    if dropped is not None:
        doc["dropped_tasks"] = dropped
    return doc


def acc(task, seq, accepted_at, *, withdrawn=False, project="P1", by="reviewer-1"):
    return {"alr_schema": "alr-acceptance/0.1", "project": project, "task": task, "seq": seq,
            "accepted_at": accepted_at, "accepted_by": by, "withdrawn": withdrawn}


def spend(cost, project="P1", task=None, basis="metered", emitted="2026-10-02T00:00:00Z",
          **kw):
    tags = [f"project:{project}"] if isinstance(project, str) else [
        f"project:{p}" for p in project or []]
    tags += [f"task:{task}"] if isinstance(task, str) else [f"task:{t}" for t in task or []]
    return rec(cost_usd=cost, cost_basis=basis, tags=tags, emitted_at=emitted,
               finished_at=emitted, **kw)


def report(tmp_path, docs, as_of="2026-11-01T00:00:00Z", **kw):
    path = write_jsonl(tmp_path / f"{uuid.uuid4().hex}.jsonl", docs)
    return ev.report(corpus_mod.load([path]), at(as_of), **kw)


def only(doc, project="P1", basis="metered"):
    [entry] = [p for p in doc["plans"] if (p["project"], p["cost_basis"]) == (project, basis)]
    return entry


def example(name, tmp_path):
    docs = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
    return write_jsonl(tmp_path / (name + "l"), docs)


# ------------------------------------------------------------------ the report's shape

def test_the_report_is_plain_json_with_money_as_exact_decimal_strings(tmp_path):
    doc = report(tmp_path, [plan(tasks=[{"task": "a", "budget_usd": 0.1},
                                        {"task": "b", "budget_usd": 0.2}]),
                            spend(0.1, task="a"), spend(0.2, task="b")])
    assert json.loads(json.dumps(doc)) == doc
    entry = only(doc)
    # 0.1 + 0.2 is 0.3 exactly, never 0.30000000000000004
    assert (entry["bac"], entry["ac"]["cost_usd"]) == ("0.3", "0.3")
    assert doc["ev_version"] == ev.EV_VERSION and doc["places"] == ev.PLACES


def test_as_of_is_required_to_carry_an_offset():
    with pytest.raises(ValueError):
        ev.report(corpus_mod.Corpus(), datetime(2026, 10, 1))


# ------------------------------------------------------------------ step 1: BAC

def test_step1_bac_is_the_budget_of_the_version_in_force_at_t(tmp_path):
    v1 = plan(1, tasks=[{"task": "a", "budget_usd": 10}, {"task": "b", "budget_usd": 5}])
    v2 = plan(2, issued_at="2026-10-10T00:00:00Z",
              tasks=[{"task": "a", "budget_usd": 12, "change": "re_estimate"},
                     {"task": "b", "budget_usd": 5}, {"task": "c", "budget_usd": 3,
                                                      "change": "scope"}])
    assert only(report(tmp_path, [v1, v2], "2026-10-05T00:00:00Z"))["bac"] == "15"   # 10 + 5
    # at or before T: the instant v2 is issued it is in force; 12 + 5 + 3
    assert only(report(tmp_path, [v1, v2], "2026-10-10T00:00:00Z"))["bac"] == "20"
    before = only(report(tmp_path, [v1, v2], "2026-09-30T00:00:00Z"))
    assert before["status"] == ev.NOT_ISSUED and before["bac"] is None and before["ev"] is None


def test_step1_versions_are_ordered_by_plan_version_never_by_issued_at(tmp_path):
    v1 = plan(1, issued_at="2026-10-05T00:00:00Z", tasks=[{"task": "a", "budget_usd": 10}])
    v2 = plan(2, issued_at="2026-10-03T00:00:00Z",
              tasks=[{"task": "a", "budget_usd": 7, "change": "re_estimate"}])
    # at T both are issued; the greatest plan_version is in force although it was issued first
    assert only(report(tmp_path, [v1, v2], "2026-10-06T00:00:00Z"))["bac"] == "7"
    # between the two issued_at, only version 2 is issued: it is in force
    assert only(report(tmp_path, [v1, v2], "2026-10-04T00:00:00Z"))["plan_version"] == 2


def test_step1_a_version_in_conflict_is_missing(tmp_path):
    v1 = plan(1, tasks=[{"task": "a", "budget_usd": 10}])
    v2a = plan(2, tasks=[{"task": "a", "budget_usd": 11, "change": "re_estimate"}])
    v2b = plan(2, tasks=[{"task": "a", "budget_usd": 12, "change": "re_estimate"}])
    entry = only(report(tmp_path, [v1, v2a, v2b, v2a]))
    assert (entry["plan_version"], entry["bac"], entry["versions_in_conflict"]) == (1, "10", [2])


def test_step1_a_gap_in_versions_is_surfaced_not_refused(tmp_path):
    v1 = plan(1, tasks=[{"task": "a", "budget_usd": 10}])
    v3 = plan(3, tasks=[{"task": "a", "budget_usd": 9, "change": "re_estimate"}])
    entry = only(report(tmp_path, [v1, v3]))
    assert (entry["plan_version"], entry["versions_missing"]) == (3, [[2, 2]])


def test_invalid_plans_and_acceptances_are_left_out_as_the_engine_leaves_them(tmp_path):
    v1 = plan(1, tasks=[{"task": "a", "budget_usd": 10}])
    bad_v2 = plan(2, tasks=[{"task": "a", "budget_usd": 1}, {"task": "a", "budget_usd": 2}])
    bad_acc = {**acc("a", 1, "2026-10-02T00:00:00Z"), "grade": 9}
    path = write_jsonl(tmp_path / "bad.jsonl", [v1, bad_v2, bad_acc])
    corpus = corpus_mod.load([path])
    assert len(corpus.plan_problems) == 2
    entry = only(ev.report(corpus, at("2026-11-01T00:00:00Z")))
    assert (entry["plan_version"], entry["ev"], entry["versions_held"]) == (1, "0", [1])


# ------------------------------------------------------------------ step 2: EV, 0/100

def test_step2_a_task_earns_its_whole_budget_only_once_accepted_as_of_t(tmp_path):
    docs = [plan(tasks=[{"task": "a", "budget_usd": 10}, {"task": "b", "budget_usd": 4}]),
            acc("a", 1, "2026-10-05T00:00:00Z")]
    assert only(report(tmp_path, docs, "2026-10-04T00:00:00Z"))["ev"] == "0"
    entry = only(report(tmp_path, docs, "2026-10-05T00:00:00Z"))
    assert entry["ev"] == "10"          # a: 10; b is not accepted, and earns no part of 4
    assert [t["accepted"] for t in entry["tasks"]] == [True, False]
    assert entry["tasks"][0]["acceptance"]["accepted_by"] == "reviewer-1"


def test_step2_acceptance_is_decided_by_seq_not_accepted_at(tmp_path):
    # seq 2 (a withdrawal) is stamped BEFORE seq 1: seq decides, so the task is not accepted
    docs = [plan(), acc("a", 1, "2026-10-04T12:00:00Z"),
            acc("a", 2, "2026-10-04T11:59:00Z", withdrawn=True)]
    entry = only(report(tmp_path, docs, "2026-10-05T00:00:00Z"))
    assert (entry["ev"], entry["tasks"][0]["acceptance"]["seq"]) == ("0", 2)


def test_step2_a_withdrawal_un_accepts_and_a_later_acceptance_re_accepts(tmp_path):
    docs = [plan(), acc("a", 1, "2026-10-02T00:00:00Z"),
            acc("a", 2, "2026-10-03T00:00:00Z", withdrawn=True),
            acc("a", 3, "2026-10-04T00:00:00Z")]
    assert only(report(tmp_path, docs, "2026-10-02T12:00:00Z"))["ev"] == "10"
    assert only(report(tmp_path, docs, "2026-10-03T12:00:00Z"))["ev"] == "0"
    assert only(report(tmp_path, docs, "2026-10-04T12:00:00Z"))["ev"] == "10"


def test_step2_a_seq_in_conflict_is_missing_and_the_one_below_decides(tmp_path):
    docs = [plan(), acc("a", 1, "2026-10-02T00:00:00Z"),
            acc("a", 2, "2026-10-03T00:00:00Z", withdrawn=True),
            acc("a", 2, "2026-10-03T00:00:00Z", withdrawn=True, by="reviewer-2")]
    assert only(report(tmp_path, docs))["ev"] == "10"       # seq 1 decides: accepted


def test_step2_a_re_plan_re_prices_an_accepted_task(tmp_path):
    docs = [plan(1, tasks=[{"task": "a", "budget_usd": 10}]),
            plan(2, issued_at="2026-10-10T00:00:00Z",
                 tasks=[{"task": "a", "budget_usd": 12, "change": "re_estimate"}]),
            acc("a", 1, "2026-10-02T00:00:00Z")]
    assert only(report(tmp_path, docs, "2026-10-09T00:00:00Z"))["ev"] == "10"
    assert only(report(tmp_path, docs, "2026-10-11T00:00:00Z"))["ev"] == "12"


def test_step2_a_dropped_task_earns_nothing_and_its_acceptance_is_unplanned(tmp_path):
    docs = [plan(1, tasks=[{"task": "a", "budget_usd": 10}, {"task": "b", "budget_usd": 3}]),
            plan(2, issued_at="2026-10-10T00:00:00Z", tasks=[{"task": "a", "budget_usd": 10}],
                 dropped=[{"task": "b", "change": "scope"}]),
            acc("b", 1, "2026-10-02T00:00:00Z"), acc("x", 1, "2026-10-02T00:00:00Z")]
    entry = only(report(tmp_path, docs, "2026-10-11T00:00:00Z"))
    assert entry["ev"] == "0"
    assert [(u["task"], u["accepted"]) for u in entry["unplanned_acceptances"]] == [
        ("b", True), ("x", True)]
    assert only(report(tmp_path, docs, "2026-10-09T00:00:00Z"))["ev"] == "3"   # v1: b holds 3


# ------------------------------------------------------------------ step 3: AC

def ac_corpus():
    correct_me = spend(0.5, emitted="2026-10-03T00:00:00Z")              # no task: tag
    correction = {"alr_schema": "alr-cost/0.1", "correction_id": "c1",
                  "request_id": correct_me["request_id"], "alr_id": correct_me["alr_id"],
                  "cost_usd": 0.6, "reason": "rebilled", "occurred_at": "2026-10-04T00:00:00Z",
                  "cost_basis": "metered"}
    return [
        plan(1, issued_at="2026-10-05T00:00:00Z",
             tasks=[{"task": "a", "budget_usd": 10}, {"task": "b", "budget_usd": 2}]),
        plan(2, issued_at="2026-10-06T00:00:00Z", tasks=[{"task": "a", "budget_usd": 10}],
             dropped=[{"task": "b", "change": "re_estimate"}]),
        acc("a", 1, "2026-10-07T00:00:00Z"),
        spend(2.5, task="a", emitted="2026-10-01T00:00:00Z"),   # before the plan: still counts
        spend(None, task="a"),                                  # null: AC is a lower bound
        spend(7, task="a", basis="api-equivalent"),             # the other basis: not part of it
        spend(1.25, task="a", basis=None),                      # unstated: beside, not in
        spend(100, task="a", synthetic=True),                   # synthetic: not part of it
        correct_me, correction,                                 # unassigned, corrected to 0.6
        spend(0.75, task="b"),                                  # unplanned: b was dropped
        spend(0.25, task=["a", "b"]),                           # ambiguous: two task values
        spend(3, project=["P1", "P2"], task="a"),               # two projects: no plan's AC
        spend(4, project=None),                                 # no project: unplanned spend
        spend(9, task="a", emitted="2026-11-02T00:00:00Z"),     # after T: not yet
    ]


def test_step3_ac_is_the_effective_cost_in_the_plans_basis_as_of_t(tmp_path):
    entry = only(report(tmp_path, ac_corpus()))
    # 2.5 (a) + 0.6 (corrected, unassigned) + 0.75 (b, unplanned) + 0.25 (ambiguous) = 4.10
    assert entry["ac"] == {"cost_usd": "4.10", "lower_bound": True, "records": 5}
    assert entry["tasks"][0]["ac"] == {"cost_usd": "2.5", "lower_bound": True, "records": 2}
    assert entry["ac_unstated_basis"] == {"cost_usd": "1.25", "lower_bound": False, "records": 1}


def test_step3_the_rest_of_the_ac_is_split_by_why_it_is_in_no_task(tmp_path):
    split = only(report(tmp_path, ac_corpus()))["ac_split"]
    assert split["unassigned"]["cost_usd"] == "0.6"
    assert split["ambiguous"]["cost_usd"] == "0.25"
    assert split["unplanned"] == [{"task": "b", "cost_usd": "0.75", "lower_bound": False,
                                   "records": 1,
                                   "dropped": {"plan_version": 2, "change": "re_estimate"}}]


def test_step3_spend_in_no_plan_is_reported_beside_the_plans(tmp_path):
    doc = report(tmp_path, ac_corpus())
    assert doc["ambiguous_project_spend"] == {
        "metered": {"cost_usd": "3", "lower_bound": False, "records": 1}}
    assert doc["unplanned_spend"] == {
        "metered": {"cost_usd": "4", "lower_bound": False, "records": 1}}


def test_step3_and_5_a_cpi_over_a_lower_bound_ac_is_an_upper_bound(tmp_path):
    entry = only(report(tmp_path, ac_corpus()))
    assert (entry["ev"], entry["cpi"], entry["cpi_upper_bound"]) == ("10", "2.439024", True)
    # 10 / 4.10 = 2.4390243902...: half-even to 6 places


def test_step3_and_5_a_partial_cost_makes_ac_a_lower_bound_and_cpi_an_upper_bound(tmp_path):
    # cost_is_partial with a number: the figure is a lower bound (SPEC 2.1), so is the AC
    docs = [plan(), acc("a", 1, "2026-10-02T00:00:00Z"),
            spend(2, task="a", cost_is_partial=True), spend(2, task="b")]
    entry = only(report(tmp_path, docs))
    assert entry["ac"] == {"cost_usd": "4", "lower_bound": True, "records": 2}
    assert entry["tasks"][0]["ac"]["lower_bound"] is True
    assert entry["ac_split"]["unplanned"][0]["lower_bound"] is False
    assert (entry["cpi"], entry["cpi_upper_bound"]) == ("2.500000", True)       # 10 / 4
    # a correction replaces the partial figure: no longer a lower bound
    partial = spend(2, task="a", cost_is_partial=True)
    fixed = {"alr_schema": "alr-cost/0.1", "correction_id": "c2",
             "request_id": partial["request_id"], "alr_id": partial["alr_id"], "cost_usd": 3,
             "reason": "final bill", "occurred_at": "2026-10-03T00:00:00Z"}
    entry = only(report(tmp_path, [plan(), acc("a", 1, "2026-10-02T00:00:00Z"), partial, fixed]))
    assert (entry["ac"]["cost_usd"], entry["ac"]["lower_bound"], entry["cpi_upper_bound"]) == (
        "3", False, False)


def straddle_corpus(*extra):
    """$1 emitted 10-12 and $1 emitted 10-25 in one request; a request correction to $3
    issued 10-26 takes both, so it is booked on the record after a T of 10-20."""
    first = spend(1, task="a", emitted="2026-10-12T00:00:00Z")
    second = spend(1, task="a", emitted="2026-10-25T00:00:00Z", request_id=first["request_id"])
    correction = {"alr_schema": "alr-cost/0.1", "correction_id": "c-req",
                  "request_id": first["request_id"], "cost_usd": 3, "reason": "rebilled",
                  "occurred_at": "2026-10-26T00:00:00Z", "cost_basis": "metered"}
    return [plan(), first, second, correction, *extra], first["request_id"]


def test_step3_a_request_correction_straddling_t_makes_ac_a_lower_bound_and_is_reported(
        tmp_path):
    docs, rid = straddle_corpus()
    entry = only(report(tmp_path, docs, "2026-10-20T00:00:00Z"))
    # the 10-12 record's spend is inside the correction booked after T: unknown as of T
    assert entry["ac"] == {"cost_usd": "0", "lower_bound": True, "records": 1}
    assert entry["tasks"][0]["ac"] == {"cost_usd": "0", "lower_bound": True, "records": 1}
    assert entry["ac_straddling_corrections"] == {"count": 1, "request_ids": [rid]}
    # with an earned task and other spend, the CPI over that AC is an upper bound
    docs, rid = straddle_corpus(acc("a", 1, "2026-10-13T00:00:00Z"),
                                spend(2, task="a", emitted="2026-10-05T00:00:00Z"))
    entry = only(report(tmp_path, docs, "2026-10-20T00:00:00Z"))
    assert entry["ac"] == {"cost_usd": "2", "lower_bound": True, "records": 2}
    assert (entry["cpi"], entry["cpi_upper_bound"]) == ("5.000000", True)        # 10 / 2
    assert entry["first_plan"]["cpi_upper_bound"] is True
    # once every target is at or before T the correction is the figure, and nothing is marked
    entry = only(report(tmp_path, docs, "2026-10-30T00:00:00Z"))
    # 2 + 3; the correction is booked on its latest target only, as alr summary books it
    assert entry["ac"] == {"cost_usd": "5", "lower_bound": False, "records": 2}
    assert entry["ac_straddling_corrections"] == {"count": 0, "request_ids": []}
    # before the first target no record of the request is read at all
    entry = only(report(tmp_path, docs, "2026-10-11T00:00:00Z"))
    assert entry["ac"]["lower_bound"] is False
    assert entry["ac_straddling_corrections"]["count"] == 0
    # the plain text says so, with the request id
    text = "\n".join(ev.lines(report(tmp_path, docs, "2026-10-20T00:00:00Z")))
    assert "AC is a lower bound: 1 correction issued after T" in text and rid in text


def test_step3_a_record_superseded_after_t_counts_in_neither_at_t(tmp_path):
    # literal SPEC 9.3 item 3: the current records of the final set; DATA_CONTRACT says so
    old = spend(2, task="a", emitted="2026-10-12T00:00:00Z")
    new = spend(2.5, task="a", emitted="2026-10-25T00:00:00Z", request_id=old["request_id"],
                supersedes=old["alr_id"])
    entry = only(report(tmp_path, [plan(), old, new], "2026-10-20T00:00:00Z"))
    assert entry["ac"] == {"cost_usd": "0", "lower_bound": False, "records": 0}


def test_step3_a_project_with_no_plan_in_force_is_reported_as_no_plan_on_record(tmp_path):
    docs = [plan(project="P1"),                                       # in force: not listed
            plan(project="P2", issued_at="2026-12-01T00:00:00Z"),    # not yet issued as of T
            spend(1, project="P1"), spend(1, project="P2"),
            spend(2, project="Q"), spend(None, project="Q", basis="api-equivalent"),
            acc("x", 1, "2026-10-02T00:00:00Z", project="Q"),
            acc("y", 1, "2026-12-02T00:00:00Z", project="Q"),         # after T: not counted
            acc("z", 1, "2026-10-02T00:00:00Z", project="R"),         # acceptances only
            spend(5, project="")]                                     # project: names none
    doc = report(tmp_path, docs)
    assert doc["no_plan"] == [
        {"project": "P2", "spend": {"metered": {"cost_usd": "1", "lower_bound": False,
                                                "records": 1}}, "acceptances": 0},
        {"project": "Q", "spend": {
            "metered": {"cost_usd": "2", "lower_bound": False, "records": 1},
            "api-equivalent": {"cost_usd": "0", "lower_bound": True, "records": 1}},
         "acceptances": 1},
        {"project": "R", "spend": {}, "acceptances": 1},
    ]
    # an empty project: value is no-project spend, never a project of its own
    assert doc["unplanned_spend"] == {
        "metered": {"cost_usd": "5", "lower_bound": False, "records": 1}}
    assert [e["project"] for e in report(tmp_path, docs, project="Q")["no_plan"]] == ["Q"]


def test_step3_an_empty_project_value_beside_a_named_one_is_ambiguous(tmp_path):
    # project: and project:P1 are two values (SPEC 2.3): ambiguous, in no plan's AC,
    # and not no-project spend; an empty value alone is no-project spend
    docs = [plan(), spend(5, project=["", "P1"], task="a"), spend(1, project="")]
    doc = report(tmp_path, docs)
    assert only(doc)["ac"] == {"cost_usd": "0", "lower_bound": False, "records": 0}
    assert doc["ambiguous_project_spend"] == {
        "metered": {"cost_usd": "5", "lower_bound": False, "records": 1}}
    assert doc["unplanned_spend"] == {
        "metered": {"cost_usd": "1", "lower_bound": False, "records": 1}}
    assert doc["no_plan"] == []


def test_step3_a_cost_in_parent_child_adds_no_cost_and_no_lower_bound(tmp_path):
    parent = spend(2, task="a")
    child = spend(None, task="a", parent_request_id=parent["request_id"],
                  parent_inclusion="cost_in_parent")
    entry = only(report(tmp_path, [plan(), parent, child]))
    assert entry["ac"] == {"cost_usd": "2", "lower_bound": False, "records": 1}


# ------------------------------------------------------------------ two bases

def test_two_bases_are_two_plans_and_no_figure_adds_them(tmp_path):
    docs = [plan(basis="metered", tasks=[{"task": "a", "budget_usd": 10}]),
            plan(basis="api-equivalent", tasks=[{"task": "a", "budget_usd": 30}]),
            spend(1, task="a", basis="metered"), spend(5, task="a", basis="api-equivalent"),
            acc("a", 1, "2026-10-02T00:00:00Z")]
    doc = report(tmp_path, docs)
    assert [(p["cost_basis"], p["bac"], p["ev"], p["ac"]["cost_usd"]) for p in doc["plans"]] == [
        ("api-equivalent", "30", "30", "5"), ("metered", "10", "10", "1")]
    text = json.dumps(doc)
    assert '"40"' not in text and '"6"' not in text        # 10 + 30, 1 + 5: never written


# ------------------------------------------------------------------ step 4: PV

def pv_plan(*tasks):
    return plan(tasks=list(tasks), issued_at="2026-09-01T00:00:00Z")


def test_step4_pv_is_linear_over_the_span_with_full_date_bounds_in_utc(tmp_path):
    days = {"task": "d", "budget_usd": 10, "planned_start": "2026-10-01",
            "planned_finish": "2026-10-02"}                 # 2026-10-01T00Z to 2026-10-03T00Z
    def pv(as_of):
        return only(report(tmp_path, [pv_plan(days)], as_of))["pv"]
    assert pv("2026-09-30T23:59:59Z") == "0"                # before the span
    assert pv("2026-10-02T00:00:00Z") == "5.000000"         # one day of two
    # the finish day is inclusive: 172799 of 172800 seconds, 10 * 172799 / 172800
    assert pv("2026-10-02T23:59:59Z") == "9.999942"
    assert pv("2026-10-03T00:00:00Z") == "10"               # after: the whole budget


def test_step4_pv_with_timestamps_and_offsets(tmp_path):
    hours = {"task": "h", "budget_usd": 6, "planned_start": "2026-10-01T02:00:00+02:00",
             "planned_finish": "2026-10-01T12:00:00Z"}      # 00:00Z to 12:00Z
    assert only(report(tmp_path, [pv_plan(hours)], "2026-10-01T03:00:00Z"))["pv"] == "1.500000"


def test_step4_the_fraction_is_decimal_from_integer_microseconds(tmp_path):
    third = {"task": "t", "budget_usd": 1, "planned_start": "2026-10-01T00:00:00Z",
             "planned_finish": "2026-10-01T00:00:00.000003Z"}
    # 1 microsecond of 3: 1/3, half-even to 6 places
    assert only(report(tmp_path, [pv_plan(third)], "2026-10-01T00:00:00.000001Z"))[
        "pv"] == "0.333333"


def test_step4_start_equal_finish_plans_the_whole_budget_at_its_finish(tmp_path):
    day = {"task": "d", "budget_usd": 4, "planned_start": "2026-10-05",
           "planned_finish": "2026-10-05"}
    point = {"task": "p", "budget_usd": 2, "planned_start": "2026-10-05T12:00:00Z",
             "planned_finish": "2026-10-05T14:00:00+02:00"}  # the same instant
    def pv(as_of):
        return [t["pv"] for t in only(report(tmp_path, [pv_plan(day, point)], as_of))["tasks"]]
    assert pv("2026-10-05T11:59:59Z") == ["0", "0"]
    assert pv("2026-10-05T12:00:00Z") == ["0", "2"]
    # a full-date: at the end of that day, never spread over it
    assert pv("2026-10-05T23:59:59Z") == ["0", "2"]
    assert pv("2026-10-06T00:00:00Z") == ["4", "2"]


def test_step4_a_mixed_form_zero_span_plans_the_whole_budget_at_that_instant(tmp_path):
    # a full-date start is 00:00Z of its day; a timestamp finish at that instant: one instant
    mixed = {"task": "m", "budget_usd": 7, "planned_start": "2026-10-05",
             "planned_finish": "2026-10-05T00:00:00Z"}
    offset = {"task": "o", "budget_usd": 1, "planned_start": "2026-10-05",
              "planned_finish": "2026-10-05T02:00:00+02:00"}      # also 00:00Z
    def pv(as_of):
        return [t["pv"] for t in only(report(tmp_path, [pv_plan(mixed, offset)], as_of))["tasks"]]
    assert pv("2026-10-04T23:59:59.999999Z") == ["0", "0"]
    assert pv("2026-10-05T00:00:00Z") == ["7", "1"]
    entry = only(report(tmp_path, [pv_plan(mixed, offset)], "2026-10-05T00:00:00Z"))
    assert (entry["pv"], entry["spi"]) == ("8", "0.000000")        # 7 + 1; EV 0 / PV 8


def test_step4_the_mirror_a_timestamp_start_at_the_end_of_a_full_date_finish(tmp_path):
    # timestamp start 2026-10-06T00:00Z, full-date finish 2026-10-05 (its day ends at that
    # instant): plans.finish_before_start reads this as a finish before the start, so the
    # plan is invalid and left out exactly as the engine leaves it out
    mirror = {"task": "r", "budget_usd": 7, "planned_start": "2026-10-06T00:00:00Z",
              "planned_finish": "2026-10-05"}
    path = write_jsonl(tmp_path / "mirror.jsonl", [pv_plan(mirror)])
    corpus = corpus_mod.load([path])
    assert [p.reason for p in corpus.plan_problems] == [
        "invalid alr-plan/0.1: task r: planned_finish is before planned_start"]
    assert ev.report(corpus, at("2026-11-01T00:00:00Z"))["plans"] == []


def test_step4_a_task_without_dates_makes_plan_pv_and_spi_unavailable(tmp_path):
    dated = {"task": "d", "budget_usd": 10, "planned_start": "2026-10-01",
             "planned_finish": "2026-10-01"}
    entry = only(report(tmp_path, [pv_plan(dated, {"task": "u", "budget_usd": 5}),
                                   acc("d", 1, "2026-10-01T00:00:00Z"), spend(4, task="d")]))
    assert (entry["pv"], entry["spi"]) == (ev.UNAVAILABLE, ev.UNAVAILABLE)
    assert [t["pv"] for t in entry["tasks"]] == ["10", None]
    # BAC, EV, AC and CPI are unaffected: 10 / 4
    assert (entry["bac"], entry["ev"], entry["ac"]["cost_usd"], entry["cpi"]) == (
        "15", "10", "4", "2.500000")


# ------------------------------------------------------------------ step 5: ratios

def test_step5_a_zero_divisor_is_undefined_never_infinite_or_zero(tmp_path):
    dated = {"task": "d", "budget_usd": 10, "planned_start": "2026-12-01",
             "planned_finish": "2026-12-02"}
    entry = only(report(tmp_path, [pv_plan(dated), acc("d", 1, "2026-10-02T00:00:00Z")]))
    assert (entry["ev"], entry["ac"]["cost_usd"], entry["pv"]) == ("10", "0", "0")
    assert (entry["cpi"], entry["spi"]) == (ev.UNDEFINED, ev.UNDEFINED)
    assert entry["cpi_upper_bound"] is False


def test_step5_spi_is_ev_over_pv(tmp_path):
    dated = {"task": "d", "budget_usd": 8, "planned_start": "2026-10-01",
             "planned_finish": "2026-10-04"}               # 4 days; as of day 1 PV = 2
    entry = only(report(tmp_path, [pv_plan(dated, {"task": "e", "budget_usd": 3,
                                                   "planned_start": "2026-10-01",
                                                   "planned_finish": "2026-10-01"}),
                                   acc("e", 1, "2026-10-01T12:00:00Z")], "2026-10-02T00:00:00Z"))
    # PV 2 + 3 = 5; EV 3; SPI 3 / 5
    assert (entry["pv"], entry["ev"], entry["spi"]) == ("5.000000", "3", "0.600000")


# ------------------------------------------------------------------ step 6: the first plan

def test_step6_ev_and_cpi_at_version_1_budgets_with_each_moved_task(tmp_path):
    doc = ev.report(corpus_mod.load([example("replan-withdrawal.json", tmp_path)]),
                    at("2026-10-09T00:00:00Z"))
    entry = only(doc, "ACME-2026-15")
    # README: against version 2, BAC 21.00, EV 16.00 (spec 12 + review 4), AC 4.50, CPI 3.56
    assert (entry["bac"], entry["ev"], entry["ac"]["cost_usd"], entry["cpi"]) == (
        "21.0", "16.0", "4.5", "3.555556")
    # against version 1: spec 10 + review 4 + docs 3 = 17.00, CPI 17 / 4.5 = 3.78
    first = entry["first_plan"]
    assert (first["ev"], first["cpi"], first["bac"]) == ("17.0", "3.777778", "17.0")
    moved = {m["task"]: (m["budget_v1"], m["budget_in_force"],
                         [(c["plan_version"], c["change"], c["dropped"]) for c in m["changes"]])
             for m in first["moved"]}
    assert moved == {
        "ACME-2026-15:spec": ("10.0", "12.0", [(2, "re_estimate", False)]),
        "ACME-2026-15:docs": ("3.0", None, [(2, "scope", True)]),
        "ACME-2026-15:migrate": (None, "5.0", [(2, "scope", False)]),
    }
    assert "ACME-2026-15:review" not in moved
    # docs was accepted but earns nothing against v2: an unplanned acceptance, its 0.50 unplanned
    assert [u["task"] for u in entry["unplanned_acceptances"]] == ["ACME-2026-15:docs"]
    assert [(u["task"], u["cost_usd"]) for u in entry["ac_split"]["unplanned"]] == [
        ("ACME-2026-15:docs", "0.5")]
    assert (entry["pv"], entry["spi"]) == (ev.UNAVAILABLE, ev.UNAVAILABLE)


def test_step6_a_missing_version_1_claims_no_comparison(tmp_path):
    entry = only(report(tmp_path, [plan(2, tasks=[{"task": "a", "budget_usd": 1,
                                                   "change": "scope"}])]))
    assert entry["first_plan"]["available"] is False and entry["first_plan"]["ev"] is None


# ------------------------------------------------------------------ step 7: worth it

def test_step7_the_spec_example_plan_accepted(tmp_path):
    doc = ev.report(corpus_mod.load([example("plan-accepted.json", tmp_path)]),
                    at("2026-10-26T00:00:00Z"))
    entry = only(doc, "ACME-2026-14", "api-equivalent")
    # README: BAC 26.00; EV 6.00; AC 7.80 (0.30 unassigned); PV 9.33; CPI 0.77, SPI 0.64
    assert (entry["plan_version"], entry["bac"], entry["ev"]) == (1, "26.0", "6.0")
    assert (entry["ac"]["cost_usd"], entry["ac_split"]["unassigned"]["cost_usd"]) == ("7.8", "0.3")
    # PV: all of design (6) and one day of build's six (20 / 6 = 3.333333)
    assert (entry["pv"], entry["cpi"], entry["spi"]) == ("9.333333", "0.769231", "0.642857")
    # worth it: design's 8 h x 150 = 1200, an estimate, beside its AC 2.40; build claims nothing
    worth = entry["worth"]
    assert [(w["task"], w["baseline_usd"], w["baseline_method"], w["estimate"],
             w["ac"]["cost_usd"]) for w in worth["tasks"]] == [
        ("ACME-2026-14:design", "1200", "estimate", True, "2.4")]
    assert (worth["baseline_usd"], worth["ac"]["cost_usd"], worth["leverage"]) == (
        "1200", "2.4", "500.000000")
    assert worth["baseline_methods"] == ["estimate"] and worth["estimate"] is True


def test_step7_a_stated_zero_counts_as_zero_and_is_never_divided_by(tmp_path):
    path = example("plan-no-human-effort.json", tmp_path)
    docs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    extra = [acc(f"ACME-2026-16:{t}", 1, "2026-10-24T00:00:00Z", project="ACME-2026-16")
             for t in ("build", "orchestration", "docs")]
    extra += [spend(2, project="ACME-2026-16", task="ACME-2026-16:build",
                    basis="api-equivalent"),
              spend(0.5, project="ACME-2026-16", task="ACME-2026-16:orchestration",
                    basis="api-equivalent")]
    entry = only(report(tmp_path, docs + extra), "ACME-2026-16", "api-equivalent")
    worth = entry["worth"]
    rows = {w["task"]: w for w in worth["tasks"]}
    # docs omits human_baseline: it claims nothing, accepted or not
    assert sorted(rows) == ["ACME-2026-16:build", "ACME-2026-16:orchestration"]
    orch = rows["ACME-2026-16:orchestration"]
    assert (orch["baseline_usd"], orch["no_human_effort"], orch["leverage"]) == (
        "0", True, ev.NO_HUMAN_EFFORT)
    assert orch["baseline_method"] == "estimate" and orch["ac"]["cost_usd"] == "0.5"
    # 24 h x 120 = 2880 for build; the stated zero adds 0: 2880 beside 2 + 0.5
    assert (worth["baseline_usd"], worth["ac"]["cost_usd"]) == ("2880", "2.5")
    assert worth["leverage"] == "1152.000000"               # 2880 / 2.5


def test_step7_an_unaccepted_task_claims_no_baseline(tmp_path):
    task = {"task": "a", "budget_usd": 10, "human_baseline": [
        {"role": "engineer", "hours": 2, "rate_usd": 100}], "baseline_method": "quote"}
    docs = [plan(tasks=[task]), acc("a", 1, "2026-10-02T00:00:00Z"),
            acc("a", 2, "2026-10-03T00:00:00Z", withdrawn=True)]
    assert only(report(tmp_path, docs, "2026-10-02T12:00:00Z"))["worth"]["baseline_usd"] == "200"
    after = only(report(tmp_path, docs, "2026-10-03T12:00:00Z"))["worth"]
    assert (after["tasks"], after["baseline_usd"], after["leverage"]) == ([], "0", ev.UNDEFINED)


def test_the_project_filter_keeps_that_projects_plans_only(tmp_path):
    docs = [plan(project="P1"), plan(project="P2")]
    assert [p["project"] for p in report(tmp_path, docs, project="P2")["plans"]] == ["P2"]
