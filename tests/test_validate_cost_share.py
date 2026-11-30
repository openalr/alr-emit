"""The record validator's rules for ``cost_share_usd`` and ``cost_allocation``."""

from __future__ import annotations

import pytest

from alr_emit import build_record, validate_record
from alr_emit.validate import readable_record, record_notes

_ABSENT = object()


def _child(**fields):
    record = build_record(
        request_id="sess:t1", agent_id="agent-h", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z", cost_usd=None,
        pricing_source="harness_reported", cost_basis="metered", session_id="sess",
        turn_index=1, parent_request_id="sess", parent_inclusion="cost_in_parent",
        cost_share_usd=0.02)
    record.update(fields)
    return record


@pytest.mark.parametrize("share", [0, 0.0, 0.024, 3])
def test_a_share_that_is_a_number_at_or_above_zero_is_accepted(share):
    assert validate_record(_child(cost_share_usd=share)) == (True, "")


@pytest.mark.parametrize("share", [-0.01, "0.02", True, [0.02], {"usd": 0.02}])
def test_a_share_that_is_negative_or_not_a_number_is_refused(share):
    assert validate_record(_child(cost_share_usd=share)) == (
        False, "cost_share_usd must be a number >= 0 or null")


def test_a_null_or_absent_share_is_accepted():
    assert validate_record(_child(cost_share_usd=None)) == (True, "")
    record = _child()
    del record["cost_share_usd"]
    assert validate_record(record) == (True, "")


@pytest.mark.parametrize("allocation", ["token-weighted", "any-opaque-name", "x", None])
def test_an_allocation_that_is_a_non_empty_string_or_null_is_accepted(allocation):
    assert validate_record(_child(cost_allocation=allocation)) == (True, "")


# The schema gives cost_allocation minLength 1: an empty string names no method.
@pytest.mark.parametrize("allocation", ["", 1, True, ["token-weighted"], {"m": "x"}])
def test_an_allocation_that_is_empty_or_not_a_string_is_refused(allocation):
    assert validate_record(_child(cost_allocation=allocation)) == (
        False, "cost_allocation must be a non-empty string or null")


def test_an_empty_allocation_is_refused_on_a_record_with_its_own_cost():
    record = _child(parent_request_id=None, parent_inclusion=None, cost_share_usd=None,
                    cost_usd=0.5, cost_allocation="")
    assert validate_record(record) == (False, "cost_allocation must be a non-empty string or null")


# The schema's anyOf: a non-empty cost_allocation needs a numeric cost_usd or a
# numeric cost_share_usd (SPEC 2.2: never with neither).
def test_an_allocation_with_no_cost_and_no_share_is_refused():
    for share in (None, _ABSENT):
        record = _child(cost_usd=None, cost_share_usd=share, cost_allocation="token-weighted")
        if share is _ABSENT:
            del record["cost_share_usd"]
        for check in (validate_record, readable_record):
            assert check(record) == (
                False, "cost_allocation needs a numeric cost_usd or cost_share_usd")


def test_an_allocation_with_a_cost_or_a_share_is_accepted():
    assert validate_record(_child(cost_usd=None, cost_share_usd=0.02,
                                  cost_allocation="token-weighted")) == (True, "")
    assert validate_record(_child(cost_usd=None, cost_share_usd=0, cost_allocation="x")) == (True, "")
    own = _child(parent_request_id=None, parent_inclusion=None, cost_share_usd=None,
                 cost_usd=0.5, cost_allocation="token-weighted")
    assert validate_record(own) == (True, "")
    own["cost_usd"] = None
    assert validate_record(own) == (
        False, "cost_allocation needs a numeric cost_usd or cost_share_usd")


def test_a_well_formed_child_has_nothing_to_report():
    assert record_notes(_child()) == []


@pytest.mark.parametrize("fields", [
    {"parent_inclusion": "separate"}, {"parent_inclusion": "included_in_parent"},
    {"parent_inclusion": None}, {"parent_request_id": None, "parent_inclusion": None}])
def test_a_share_on_a_record_that_is_not_cost_in_parent_is_refused(fields):
    # Spec amendment 17 (the spec's VERSIONING.md), which added cost_share_usd:
    # a producer MUST NOT emit it on a record whose parent_inclusion is not
    # cost_in_parent, and the frozen schema makes a numeric share require
    # parent_inclusion const cost_in_parent, so such a record is invalid.
    for share in (0, 0.02):
        assert validate_record(_child(cost_share_usd=share, **fields)) == (
            False, "cost_share_usd needs parent_inclusion cost_in_parent")
    assert validate_record(_child(cost_share_usd=None, **fields)) == (True, "")


@pytest.mark.parametrize("fields", [
    {"parent_inclusion": "separate"}, {"parent_inclusion": None},
    {"parent_request_id": None, "parent_inclusion": None}])
def test_a_consumer_still_reads_a_share_off_cost_in_parent_and_reports_it(fields):
    # SPEC 2.2: consumers ignore such a share and SHOULD report it, so the reading
    # check passes the record that validate_record refuses.
    record = _child(**fields)
    assert validate_record(record)[0] is False
    assert readable_record(record) == (True, "")
    assert record_notes(record) == [
        "cost_share_usd on a record that is not cost_in_parent: ignored"]


@pytest.mark.parametrize("fields", [
    {"cost_share_usd": -0.01}, {"cost_share_usd": "0.02"}, {"cost_allocation": ""},
    {"cost_usd": "0.5"}, {"emitted_at": "2026-10-23T10:20:00"}])
def test_the_reading_check_refuses_everything_else_validate_record_refuses(fields):
    record = _child(**fields)
    assert readable_record(record) == validate_record(record)
    assert readable_record(record)[0] is False


def test_a_cost_in_parent_share_with_no_parent_link_is_reported_and_still_valid():
    # The schema asks only for parent_inclusion cost_in_parent; a consumer reads
    # a record with no parent_request_id as separate (SPEC 2.2), so its share is
    # ignored and reported.
    record = _child(parent_request_id=None)
    assert validate_record(record) == (True, "")
    assert record_notes(record) == [
        "cost_share_usd on a record that is not cost_in_parent: ignored"]


def test_a_number_in_cost_usd_on_a_cost_in_parent_record_is_reported_and_still_valid():
    record = _child(cost_usd=0.02, cost_share_usd=None)
    assert validate_record(record) == (True, "")
    assert record_notes(record) == [
        "a number in cost_usd on a cost_in_parent record: never added"]
    assert record_notes(_child(cost_usd=None)) == []
