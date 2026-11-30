"""A figure the page sums is never emitted above 2**53 - 1 without being named (nothing silent)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dashboard_conformance import dense
from dashboard_page_support import (
    build_site,
    rec,
    require_node,
    run_page,
    texts,
    write_jsonl,
)

from alr_emit.dashboard import build_data
from alr_emit.dashboard import site as site_mod
from alr_emit.dashboard.builder import MAX_SAFE_INTEGER

CONTRACT = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "DATA_CONTRACT.md"


def test_the_limit_is_the_javascript_safe_integer():
    assert MAX_SAFE_INTEGER == 9007199254740991 == 2**53 - 1


def test_a_count_of_exactly_the_limit_is_safe_and_not_listed(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(tokens={"input": MAX_SAFE_INTEGER})])
    doc = build_data([path], tz="utc")
    assert dense(doc)["tok_input"] == [MAX_SAFE_INTEGER]
    assert doc["health"]["unsafe_integers"] == [] and doc["health"]["counts"]["unsafe_integers"] == 0


@pytest.mark.parametrize("count", [2**53, 10**20])
def test_a_larger_count_is_saturated_and_the_record_is_named(tmp_path, count):
    safe = rec(request_id="safe", tokens={"input": 5, "output": 6})
    big = rec(request_id="big", tokens={"input": count, "output": 7, "cache_read": count + 1})
    path = write_jsonl(tmp_path / "r.jsonl", [safe, big])
    doc = build_data([path], tz="utc")
    cols = dense(doc)
    row = next(i for i in range(doc["rows"]) if cols["tok_output"][i] == 7)
    assert cols["tok_input"][row] == MAX_SAFE_INTEGER
    assert cols["tok_cache_read"][row] == MAX_SAFE_INTEGER
    assert cols["tok_output"][row] == 7 and sorted(cols["tok_input"]) == [5, MAX_SAFE_INTEGER]
    listed = doc["health"]["unsafe_integers"]
    assert sorted((x["column"], x["value"]) for x in listed) == [
        ("tok_cache_read", str(count + 1)), ("tok_input", str(count))]
    for x in listed:
        assert x["alr_id"] == big["alr_id"] and x["request_id"] == "big" and x["row"] == row
        assert isinstance(x["value"], str)
    assert doc["health"]["counts"]["unsafe_integers"] == 2


def test_the_document_holds_no_number_above_the_limit(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(tokens={"input": 10**30})])
    text = site_mod.script_safe_json(build_data([path], tz="utc"))
    assert f'"{10**30}"' in text            # the true count is there, as a string
    walk = json.loads(text)
    stack = [walk["columns"], walk["sparse"]]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif type(item) is int:
            assert abs(item) <= MAX_SAFE_INTEGER


def test_the_page_shows_the_count_the_listing_and_the_saturated_sum(tmp_path):
    require_node()
    site = build_site(tmp_path, [rec(request_id="big", tokens={"input": 2**60})])
    page = run_page(site)
    assert page["error"] is None
    assert page["totals"]["tokens"]["input"] == MAX_SAFE_INTEGER
    shown = " | ".join(texts(page["tree"]))
    assert "unsafe_integers" in shown and str(2**60) in shown


def test_the_contract_pins_the_rule():
    text = CONTRACT.read_text(encoding="utf-8")
    section = text.split("## Unsafe integers", 1)[1].split("\n## ", 1)[0]
    for needle in ("9007199254740991", "saturated", "health.unsafe_integers", "decimal",
                   "string", "`unsafe_integers` > 0 does not"):
        assert needle in section, needle
    assert "`unsafe_integers`" in text.split("## Health", 1)[1]


# ---- every integer column a record supplies, not only the token counts

@pytest.mark.parametrize("field", ["turns", "wall_ms", "turn_index"])
@pytest.mark.parametrize("count", [2**53, 10**20])
def test_a_large_supplied_integer_is_saturated_and_named_whatever_its_column(tmp_path, field, count):
    docs = [rec(request_id="small", tokens={"input": 1}),
            {**rec(request_id="big", tokens={"input": 2}), field: count}]
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", docs)], tz="utc")
    cols = dense(doc)
    row = cols["tok_input"].index(2)
    assert cols[field][row] == MAX_SAFE_INTEGER
    assert cols[field][1 - row] is None
    [listed] = doc["health"]["unsafe_integers"]
    assert (listed["column"], listed["value"], listed["row"]) == (field, str(count), row)
    assert listed["request_id"] == "big" and isinstance(listed["value"], str)
    assert doc["health"]["counts"]["unsafe_integers"] == 1


@pytest.mark.parametrize("field", ["turns", "wall_ms", "turn_index"])
def test_a_supplied_integer_at_the_limit_is_safe_and_not_listed(tmp_path, field):
    docs = [{**rec(tokens={"input": 1}), field: MAX_SAFE_INTEGER}]
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", docs)], tz="utc")
    assert dense(doc)[field] == [MAX_SAFE_INTEGER]
    assert doc["health"]["unsafe_integers"] == []


def test_no_integer_in_any_column_of_any_document_is_above_the_limit(tmp_path):
    big = {**rec(tokens={"input": 10**30}), "turns": 10**30, "wall_ms": 10**30,
           "turn_index": 10**30}
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [big])], tz="utc")
    for name, column in dense(doc).items():
        for value in column:
            if type(value) is int:
                assert abs(value) <= MAX_SAFE_INTEGER, name
    assert {x["column"] for x in doc["health"]["unsafe_integers"]} == {
        "turns", "wall_ms", "turn_index", "tok_input"}


def test_every_emitted_integer_column_is_guarded_or_cannot_reach_the_limit(tmp_path):
    """Pins the contract's claim: the columns that carry a record's own integer are the guarded ones."""
    from alr_emit.dashboard.builder import SUPPLIED_INTEGER_FIELDS
    from alr_emit.record import TOKEN_KEYS
    assert set(SUPPLIED_INTEGER_FIELDS) == {"turns", "wall_ms", "turn_index"}
    big = {**rec(tokens={k: 10**20 for k in TOKEN_KEYS}, cost_usd=1.0, cost_basis="metered"),
           "turns": 10**20, "wall_ms": 10**20, "turn_index": 10**20, "attempt": 10**20}
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [big])], tz="utc")
    guarded = {x["column"] for x in doc["health"]["unsafe_integers"]}
    for name, column in dense(doc).items():
        for value in column:
            if type(value) is int and value >= MAX_SAFE_INTEGER:
                assert name in guarded, name


def test_the_contract_names_every_guarded_column():
    text = CONTRACT.read_text(encoding="utf-8")
    section = text.split("## Unsafe integers", 1)[1].split("\n## ", 1)[0]
    for needle in ("`turns`", "`wall_ms`", "`turn_index`", "`tok_<kind>`"):
        assert needle in section, needle
