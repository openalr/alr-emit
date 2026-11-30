"""Filters on every dimension of the Breakdown: pickers, search, explicit values, and composition."""

from __future__ import annotations

import pytest
from dashboard_page_support import build_site, rec, require_node, unsafe_nodes, walk
from dashboard_pivot_conformance import (
    ALL_DIMS,
    assert_figures_equal,
    figures_of,
    py_groups,
    rows_in,
)
from dashboard_view_support import (
    bad_texts,
    code_of,
    control,
    controls_named,
    data_of,
    drive,
    note_texts,
    open_and_pick,
    section_of,
)
from test_dashboard_overview import at
from test_dashboard_pivot import rich


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    docs = rich() + [
        rec(request_id="r4", model="m-a", agent_id="ag-3", tags=["client:c1", "client:c2", "alpha"], **at("11-02", 9)),
    ]
    return build_site(tmp_path_factory.mktemp("filters"), docs, "site", "--tz", "utc")


def opened(tree, dim):
    """(label, ctl) of every option listed under an open picker, read from the tree."""
    out = []
    for node in walk(section_of(tree)):
        if node.get("tag") == "label" and node["children"] and node["children"][0].get("tag") == "input":
            box = node["children"][0]
            ctl = box["attrs"].get("data-ctl", "")
            if ctl.startswith(f"filter-opt:{dim}:"):
                out.append(("".join(c.get("text", "") for c in node["children"][1]["children"]), ctl))
    return out


def test_every_dimension_has_a_picker(site):
    page = drive(site)
    toggles = [c["attrs"]["data-ctl"] for c in controls_named(page["tree"], "filter-toggle:")]
    assert toggles == [f"filter-toggle:{d}" for d in ALL_DIMS_IN_PAGE_ORDER]
    for dim in ALL_DIMS:
        assert control(page["tree"], f"filter-toggle:{dim}")["attrs"]["aria-expanded"] == "false"


ALL_DIMS_IN_PAGE_ORDER = ["project", "task", "client", "cost_center", "work_type", "credential", "agent", "model", "provider",
                          "harness", "harness_version", "task_class", "outcome", "session", "tag", "day", "week",
                          "month"]


def test_the_page_order_covers_the_same_dimensions_as_the_conformance_matrix():
    assert sorted(ALL_DIMS_IN_PAGE_ORDER) == sorted(ALL_DIMS)


def test_a_picker_lists_the_dictionary_and_the_explicit_values_and_nothing_else(site):
    doc = data_of(site)
    page = drive(site, {"ctl": "filter-toggle:client", "click": True})
    listed = opened(page["tree"], "client")
    assert [label for label, _ in listed] == [*doc["reserved_dicts"]["client"], "(untagged)", "(ambiguous)"]
    assert [ctl.rsplit(":", 1)[1] for _, ctl in listed][-2:] == ["-1", "-2"]
    assert control(page["tree"], "filter-toggle:client")["attrs"]["aria-expanded"] == "true"
    model = opened(drive(site, {"ctl": "filter-toggle:model", "click": True})["tree"], "model")
    assert [label for label, _ in model][-1] == "(none)"
    tag = opened(drive(site, {"ctl": "filter-toggle:tag", "click": True})["tree"], "tag")
    assert [label for label, _ in tag][-1] == "(untagged)"


def test_picking_one_value_filters_the_table_to_the_oracle(site):
    doc = data_of(site)
    page = drive(site, {"ctl": "rows-1", "set": "agent"}, *open_and_pick("model", code_of(doc, "model", "m-a")))
    view = page["view"]
    assert view["config"]["filters"] == {"model": [str(code_of(doc, "model", "m-a"))]}
    oracle = py_groups(doc, ["agent"], filters={"model": ["m-a"]})
    got = {tuple(r["labels"]): r["figures"] for r in view["result"]["lines"]}
    assert set(got) == set(oracle)
    for key, figures in got.items():
        assert_figures_equal(figures, oracle[key], key)
    assert view["result"]["total"]["records"] == len(rows_in(doc, None, None, False, {"model": ["m-a"]}))
    assert control(page["tree"], "filter-toggle:model")["children"][0]["text"] == "Model (1 selected)"
    assert "Filtered by Model (1 value(s))." in note_texts(page["tree"])


def test_untagged_and_ambiguous_are_values_of_their_own(site):
    doc = data_of(site)
    page = drive(site, {"ctl": "rows-1", "set": "model"}, *open_and_pick("client", -2))
    assert page["view"]["result"]["total"]["records"] == 1                    # the record with two clients
    both = drive(site, {"ctl": "rows-1", "set": "model"}, *open_and_pick("client", -1, -2))
    oracle = figures_of(doc, rows_in(doc, None, None, False, {"client": ["(untagged)", "(ambiguous)"]}))
    assert both["view"]["result"]["total"]["records"] == oracle["records"] == 2
    none = drive(site, *open_and_pick("model", -1))
    assert none["view"]["result"]["total"]["records"] == 1                    # the record with no model


def test_a_record_is_kept_by_a_tag_it_holds_among_several(site):
    doc = data_of(site)
    page = drive(site, {"ctl": "rows-1", "set": "model"}, *open_and_pick("tag", code_of(doc, "tag", "beta")))
    assert page["view"]["result"]["total"]["records"] == 1
    alpha = drive(site, *open_and_pick("tag", code_of(doc, "tag", "alpha")))
    assert alpha["view"]["result"]["total"]["records"] == 3


def test_two_picks_in_one_dimension_are_either_and_two_dimensions_are_both(site):
    doc = data_of(site)
    models = [code_of(doc, "model", "m-a"), code_of(doc, "model", "m-b")]
    either = drive(site, *open_and_pick("model", *models))
    assert either["view"]["result"]["total"]["records"] == 3
    both = drive(site, *open_and_pick("model", *models), *open_and_pick("agent", code_of(doc, "agent", "ag-1")))
    want = rows_in(doc, None, None, False, {"model": ["m-a", "m-b"], "agent": ["ag-1"]})
    assert both["view"]["result"]["total"]["records"] == len(want) == 1


def test_a_filter_composes_with_the_period_and_a_dimension_in_the_rows(site):
    doc = data_of(site)
    page = drive(site, {"ctl": "rows-1", "set": "model"}, {"ctl": "breakdown-mode", "set": "custom"},
                 {"ctl": "breakdown-from", "set": "2026-10-01"}, {"ctl": "breakdown-to", "set": "2026-10-31"},
                 *open_and_pick("model", code_of(doc, "model", "m-b"), code_of(doc, "model", "m-a")))
    oracle = py_groups(doc, ["model"], "2026-10-01", "2026-10-31", False, {"model": ["m-a", "m-b"]})
    got = {tuple(r["labels"]): r["figures"] for r in page["view"]["result"]["lines"]}
    assert set(got) == set(oracle) == {("m-a",), ("m-b",)}


def test_a_filter_on_a_week_or_a_month_picks_from_the_days_the_input_has(site):
    page = drive(site, {"ctl": "filter-toggle:month", "click": True})
    assert [label for label, _ in opened(page["tree"], "month")] == ["2026-10", "2026-11"]
    month = drive(site, {"ctl": "rows-1", "set": "day"}, *open_and_pick("month", 1))
    assert [r[0] for r in month["view"]["table"]["body"]] == ["2026-11-02", "(total)"]
    week = drive(site, {"ctl": "filter-toggle:week", "click": True})
    assert [label for label, _ in opened(week["tree"], "week")] == ["2026-09-28", "2026-10-05", "2026-11-02"]


def test_the_search_box_narrows_the_list_and_selected_values_stay_selected(site):
    doc = data_of(site)
    page = drive(site, *open_and_pick("model", code_of(doc, "model", "m-b")),
                 {"ctl": "filter-search:model", "set": "m-a"})
    assert [label for label, _ in opened(page["tree"], "model")] == ["m-a"]
    assert page["view"]["config"]["filters"]["model"] == [str(code_of(doc, "model", "m-b"))]
    cleared = drive(site, *open_and_pick("model", 0), {"ctl": "filter-clear:model", "click": True})
    assert cleared["view"]["config"]["filters"] == {}
    assert control(cleared["tree"], "filter-toggle:model")["children"][0]["text"] == "Model (any)"


def test_the_search_matches_without_regard_to_case_and_a_miss_lists_nothing(site):
    page = drive(site, {"ctl": "filter-toggle:model", "click": True}, {"ctl": "filter-search:model", "set": "M-A"})
    assert [label for label, _ in opened(page["tree"], "model")] == ["m-a"]
    miss = drive(site, {"ctl": "filter-toggle:model", "click": True}, {"ctl": "filter-search:model", "set": "zzz"})
    assert opened(miss["tree"], "model") == []
    assert "0 value(s)." in note_texts(miss["tree"])


def test_a_long_dictionary_shows_a_hundred_values_and_says_how_many_match(tmp_path):
    docs = [rec(request_id=f"q{i}", session_id=f"sess-{i:04d}", **at("10-01")) for i in range(130)]
    built = build_site(tmp_path, docs, "site", "--tz", "utc")
    page = drive(built, {"ctl": "filter-toggle:session", "click": True})
    assert len(opened(page["tree"], "session")) == 100
    assert "Showing 100 of 131 matching values; type to narrow." in note_texts(page["tree"])
    narrowed = drive(built, {"ctl": "filter-toggle:session", "click": True},
                     {"ctl": "filter-search:session", "set": "sess-012"})
    assert len(opened(narrowed["tree"], "session")) == 10


def test_a_filter_that_keeps_nothing_still_draws_a_table_with_a_total(site):
    doc = data_of(site)
    page = drive(site, *open_and_pick("model", code_of(doc, "model", "m-b")),
                 {"ctl": "breakdown-mode", "set": "day"}, {"ctl": "breakdown-anchor", "set": "2026-10-01"})
    assert page["view"]["result"]["records"] == 0 and page["view"]["table"]["body"][-1][0] == "(total)"
    assert not bad_texts(page["tree"]) and unsafe_nodes(page["tree"]) == []
