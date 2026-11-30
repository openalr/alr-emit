"""Hostile record text in the Breakdown's controls: option labels, the search box, the address, the export."""

from __future__ import annotations

import csv
import io
import re

import pytest
from dashboard_page_support import (
    PAGE_DIMENSIONS,
    require_node,
    text_of,
    unsafe_nodes,
    walk,
)
from dashboard_view_support import bad_texts, data_of, drive, note_texts, section_of
from test_dashboard_hostile import ATTACKS, hostile_site  # noqa: F401  (a module fixture)
from test_dashboard_pivot_csv import formula_start
from test_dashboard_pivot_hostile import ALL_DIMS, HOSTILE, tamper

BAD_TAGS = ("script", "img", "iframe", "style", "svg")
NOTE = "This page's address holds a saved table view that could not be read, so the default view is shown."


@pytest.fixture(scope="module")
def hostile(tmp_path_factory, hostile_site):  # noqa: F811
    return tamper(tmp_path_factory.mktemp("view-hostile") / "site", hostile_site)


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def picker_options(tree, dim):
    out = []
    for node in walk(section_of(tree)):
        if node.get("tag") == "label" and node["children"] and node["children"][0].get("tag") == "input":
            ctl = node["children"][0]["attrs"].get("data-ctl", "")
            if ctl.startswith(f"filter-opt:{dim}:"):
                out.append((text_of(node), node["children"][0]["attrs"]))
    return out


def assert_page_is_text_only(tree):
    assert unsafe_nodes(tree) == []
    assert not any(n.get("tag") in BAD_TAGS for n in walk(section_of(tree)) if n.get("ns") is None)
    for node in walk(tree):
        for value in node.get("attrs", {}).values():
            assert not any(a in value for a in ATTACKS.values()), value


@pytest.mark.parametrize("dim", ALL_DIMS)
def test_hostile_values_are_option_labels_as_text_and_option_values_are_numbers(hostile, dim):
    page = drive(hostile, {"ctl": f"filter-toggle:{dim}", "click": True})
    assert_page_is_text_only(page["tree"])
    options = picker_options(page["tree"], dim)
    assert options
    for _, attrs in options:
        assert re.fullmatch(r"-?\d+", attrs["value"]) and re.fullmatch(r"filter-opt:[a-z_]+:-?\d+", attrs["data-ctl"])
        assert set(attrs) == {"type", "value", "data-ctl"}
    if dim not in ("day", "week", "month"):
        assert any(a in label for label, _ in options for a in ATTACKS.values()), "hostile text is shown as text"


@pytest.mark.parametrize("dim", ["model", "tag", "project", "session"])
def test_picking_hostile_values_leaves_the_notes_the_button_the_address_and_the_export_clean(hostile, dim):
    listed = picker_options(drive(hostile, {"ctl": f"filter-toggle:{dim}", "click": True})["tree"], dim)
    codes = [int(a["value"]) for _, a in listed if int(a["value"]) >= 0][:len(HOSTILE)]
    assert codes
    page = drive(hostile, {"ctl": "rows-1", "set": dim},
                 {"ctl": f"filter-toggle:{dim}", "click": True},
                 *({"ctl": f"filter-opt:{dim}:{c}", "click": True} for c in codes),
                 {"ctl": "download-csv", "click": True})
    assert page["error"] is None, page["error"]
    assert_page_is_text_only(page["tree"])
    assert not any(a in t for t in note_texts(page["tree"]) for a in ATTACKS.values())
    assert re.fullmatch(r"#v1;[a-z0-9_;=.,:~-]+", page["hash"]), page["hash"]
    toggle = next(n for n in walk(section_of(page["tree"])) if n.get("attrs", {}).get("data-ctl") == f"filter-toggle:{dim}")
    assert re.fullmatch(re.escape(PAGE_DIMENSIONS[dim]) + r" \(\d+ selected\)", text_of(toggle)), text_of(toggle)
    view = page["view"]
    rows = list(csv.reader(io.StringIO(view["viewCsv"], newline=""), strict=True))
    assert rows[0][:2] == ["Row dimensions: " + PAGE_DIMENSIONS[dim], "Column dimension: none"]
    assert not any(formula_start(c) for row in rows for c in row)
    assert len(rows) == 2 + len(view["table"]["body"])
    reloaded = drive(hostile, fragment=page["hash"])
    assert reloaded["view"]["table"] == view["table"] and reloaded["view"]["config"]["filters"] == view["config"]["filters"]
    assert bad_texts(reloaded["tree"]) == []


SEARCHES = ["(", "[", "\\", "*", "?", ".*", "^$", "<img src=x onerror=alert(1)>", "</script>", "javascript:alert(1)",
            "\"'`${alert(1)}", "é\U0001f600", "\u2028", "x" * 5000, "%3Cscript%3E"]


@pytest.mark.parametrize("query", SEARCHES)
def test_a_hostile_search_is_only_ever_looked_for_never_run_or_shown(hostile, query):
    page = drive(hostile, {"ctl": "filter-toggle:model", "click": True}, {"ctl": "filter-search:model", "set": query})
    assert page["error"] is None
    assert_page_is_text_only(page["tree"])
    shown = [label for label, _ in picker_options(page["tree"], "model")]
    assert all(query.lower() in label.lower() for label in shown)
    assert not bad_texts(page["tree"]) and not any(query in t for t in note_texts(page["tree"]) if len(query) > 3)
    assert page["replaced"] == []                            # a search is not a change of view


@pytest.mark.parametrize("fragment", [
    "#v1;d=model;m=records;f=model:0" + "".join(f".{i}" for i in range(1, 60)),     # too many for the dictionary
    "#v1;d=" + ATTACKS["img"] + ";m=records", "#v1;d=model;m=" + ATTACKS["script_close"],
    "#v1;d=model;m=records;f=model:" + ATTACKS["svg"], "#" + ATTACKS["js_url"], "#v1;d=model;a=" + ATTACKS["quote"],
])
def test_a_hostile_fragment_on_a_tampered_input_changes_nothing_but_the_note(hostile, fragment):
    base = drive(hostile)
    page = drive(hostile, fragment=fragment)
    assert page["view"] == base["view"]
    assert page["replaced"] == []
    assert_page_is_text_only(page["tree"])
    noted = NOTE in [text_of(n) for n in walk(section_of(page["tree"])) if n.get("class") == "bad"]
    assert noted == fragment.startswith("#v1;")       # only a saved-view address is read, and noted


def test_a_hostile_address_set_after_load_is_ignored_and_a_bad_view_shows_the_default(hostile):
    base = drive(hostile)
    page = drive(hostile, {"hash": "#v1;d=model;m=records"}, {"hash": "#" + ATTACKS["img"]},
                 {"hash": "#v1;d=model;m=records;f=model:99999999999"})
    first, hostile_step, huge = page["steps"]
    assert hostile_step["view"] == first["view"]      # not a saved view: left alone
    assert huge["view"] == base["view"]               # a saved view that cannot be read: the default
    assert [text_of(n) for n in walk(section_of(page["tree"])) if n.get("class") == "bad" and text_of(n)] == [NOTE]
    assert_page_is_text_only(page["tree"])


@pytest.mark.parametrize("value", ["<script>alert(1)</script>", "2026-02-30", "9999999999-01-01", "\u0000", "javascript:1"])
def test_a_hostile_date_in_the_breakdown_period_is_refused_in_the_pages_own_words(hostile, value):
    page = drive(hostile, {"ctl": "breakdown-mode", "set": "day"}, {"ctl": "breakdown-anchor", "set": value})
    assert bad_texts(page["tree"]) == ["Enter a day as YYYY-MM-DD."]
    assert_page_is_text_only(page["tree"])
    assert re.fullmatch(r"#v1;d=project;m=records;p=day,\d{4}-\d{2}-\d{2}", page["hash"])   # the last good view


def test_the_dictionary_of_the_tampered_site_really_holds_hostile_text(hostile):
    doc = data_of(hostile)
    assert any(ATTACKS["img"] in v for v in doc["dicts"]["model"])
