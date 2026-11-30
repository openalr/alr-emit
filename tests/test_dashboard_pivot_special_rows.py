"""The breakdown's explicit rows: ambiguous, untagged, and the synthetic records left out."""

from __future__ import annotations

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    texts,
    walk,
)
from test_dashboard_overview import at


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def result_of(tmp_path, docs, config, *flags):
    site = build_site(tmp_path, docs, "site", "--tz", "utc", *flags)
    page = run_page(site, None, pivots=[config])
    assert page["error"] is None, page["error"]
    return page["pivots"][0]["result"], page


def figures(result):
    return {tuple(r["labels"]): r["figures"] for r in result["lines"]}


def test_two_values_of_one_reserved_key_land_in_one_ambiguous_row_and_are_not_split(tmp_path):
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["client:c1", "client:c2"], **at("10-01")),
            rec(cost_usd=2.0, cost_basis="metered", tags=["client:c1"], **at("10-02")),
            rec(cost_usd=4.0, cost_basis="metered", tags=["client:c2"], **at("10-03"))]
    result, _ = result_of(tmp_path, docs, {"down": ["client"]})
    got = figures(result)
    assert {k: v["records"] for k, v in got.items()} == {("c1",): 1, ("c2",): 1, ("(ambiguous)",): 1}
    assert got[("(ambiguous)",)]["metered"] == "1000000000"
    assert got[("c1",)]["metered"] == "2000000000" and got[("c2",)]["metered"] == "4000000000"
    assert sum(v["records"] for v in got.values()) == result["total"]["records"] == 3


def test_the_same_value_twice_is_one_value_not_an_ambiguity(tmp_path):
    docs = [rec(tags=["project:p1", "project:p1"], **at("10-01"))]
    result, _ = result_of(tmp_path, docs, {"down": ["project"]})
    assert list(figures(result)) == [("p1",)]


def test_an_ambiguous_key_is_ambiguous_for_that_key_only(tmp_path):
    docs = [rec(tags=["client:c1", "client:c2", "project:p1"], **at("10-01"))]
    result, _ = result_of(tmp_path, docs, {"down": ["client", "project"]})
    assert list(figures(result)) == [("(ambiguous)", "p1")]


def test_a_record_with_no_value_for_a_key_lands_in_the_untagged_row(tmp_path):
    docs = [rec(tags=["project:p1"], **at("10-01")), rec(tags=["docs"], **at("10-02")),
            rec(tags=["project"], **at("10-03")), rec(tags=["project:"], **at("10-04")), rec(**at("10-05"))]
    result, _ = result_of(tmp_path, docs, {"down": ["project"]})
    got = {k: v["records"] for k, v in figures(result).items()}
    # A bare key is no value. An empty value is the engine's value "" (resolve.reserved_tags reads
    # ``project:`` as {"project": ""}, its tag row is ``project:``), shown quoted as an explicit value.
    assert got == {("p1",): 1, ('""',): 1, ("(untagged)",): 3}
    from alr_emit.viewer.resolve import reserved_tags
    assert reserved_tags(["project:"]).reserved == {"project": ""}


def test_a_record_with_no_tags_lands_in_the_untagged_row_of_the_tag_dimension(tmp_path):
    docs = [rec(tags=["docs", "project:p1"], **at("10-01")), rec(**at("10-02"))]
    result, _ = result_of(tmp_path, docs, {"down": ["tag"]})
    assert {k: v["records"] for k, v in figures(result).items()} == {
        ("docs",): 1, ("project:p1",): 1, ("(untagged)",): 1}


def test_a_value_that_reads_like_an_explicit_row_is_quoted_and_stays_apart(tmp_path):
    docs = [rec(model="(none)", **at("10-01")), rec(model=None, **at("10-02")),
            rec(model="(total)", **at("10-03")), rec(model="(ambiguous)", **at("10-04")),
            rec(model="(untagged)", **at("10-05"))]
    result, _ = result_of(tmp_path, docs, {"down": ["model"]})
    got = {k: v["records"] for k, v in figures(result).items()}
    assert got == {('"(none)"',): 1, ('"(total)"',): 1, ('"(ambiguous)"',): 1, ('"(untagged)"',): 1,
                   ("(none)",): 1}
    assert [r["labels"][0] for r in result["lines"]][-1] == "(none)"      # the explicit row is last


def test_synthetic_records_are_left_out_by_default_and_counted_aloud(tmp_path):
    docs = [rec(cost_usd=1.0, cost_basis="metered", **at("10-01")),
            rec(cost_usd=8.0, cost_basis="metered", synthetic=True, **at("10-02"))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc", "--include-synthetic")
    page = run_page(site, None, pivots=[{"down": ["day"]}, {"down": ["day"], "includeSynthetic": True}])
    left_out, kept = (p["result"] for p in page["pivots"])
    assert (left_out["records"], left_out["synthetic_left_out"], left_out["total"]["metered"]) == (1, 1, "1000000000")
    assert (kept["records"], kept["synthetic_left_out"], kept["total"]["metered"]) == (2, 0, "9000000000")


def test_the_default_table_says_how_many_synthetic_records_it_left_out(tmp_path):
    docs = [rec(**at("10-01")), rec(synthetic=True, **at("10-02")), rec(synthetic=True, **at("10-03"))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc", "--include-synthetic")
    page = run_page(site)
    assert "2 synthetic record(s) left out of this table." in texts(page["tree"])
    breakdown = next(n for n in walk(page["tree"])
                     if n.get("tag") == "section" and n["children"] and heading_text(n["children"][0]) == "Breakdown")
    assert rows_of(tables(breakdown)[0])[-1][1] == "1"


def test_a_build_without_synthetic_records_has_nothing_to_leave_out(tmp_path):
    result, page = result_of(tmp_path, [rec(synthetic=True, **at("10-01")), rec(**at("10-02"))], {"down": ["day"]})
    assert result["synthetic_left_out"] == 0 and result["records"] == 1
    assert not any("synthetic record(s)" in t for t in texts(page["tree"]))


def test_the_period_and_the_synthetic_rule_apply_together(tmp_path):
    docs = [rec(**at("10-01")), rec(synthetic=True, **at("10-01", 13)), rec(synthetic=True, **at("10-09"))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc", "--include-synthetic")
    config = {"down": ["day"], "period": {"mode": "day", "anchor": "2026-10-01"}}
    result = run_page(site, None, pivots=[config])["pivots"][0]["result"]
    assert (result["records"], result["synthetic_left_out"]) == (1, 1)         # the day 10-09 is not counted
