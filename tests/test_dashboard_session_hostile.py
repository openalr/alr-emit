"""Hostile record text in the Sessions screen and the drill-down: the list, the table, the CSV and the address."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import urllib.parse

import pytest
from dashboard_page_support import (
    assert_shown_in_page_forms,
    require_node,
    run_page,
    text_of,
    unsafe_nodes,
    walk,
)
from dashboard_session_support import drill_section, section_table, sessions_section
from dashboard_view_support import data_of
from test_dashboard_hostile import ATTACKS, hostile_site  # noqa: F401  (a module fixture)
from test_dashboard_pivot_csv import formula_start, neutralized
from test_dashboard_pivot_hostile import HOSTILE, tamper

from alr_emit.dashboard import site as site_module

BAD_TAGS = ("script", "img", "iframe", "style", "svg")
NOTE = "The address fragment could not be read, so it was ignored."


@pytest.fixture(scope="module")
def hostile(tmp_path_factory, hostile_site):  # noqa: F811
    return tamper(tmp_path_factory.mktemp("session-hostile") / "site", hostile_site)


def spread(doc, column):
    """Make every row of ``column`` (a dictionary column) use an entry of the long hostile dictionary, odd ones first."""
    doc["sparse"].pop(column, None)
    doc["columns"][column] = [(2 * i + 1) % len(HOSTILE) if i % 3 else (2 * i) % len(HOSTILE)
                              for i in range(doc["rows"])]


@pytest.fixture(scope="module")
def formulas(tmp_path_factory, hostile):
    """The tampered site with a hostile text or a formula in the session, outcome and tag of every row."""
    out = tmp_path_factory.mktemp("session-formulas") / "site"
    shutil.copytree(hostile, out)
    doc = site_module.read_data_js((out / "data.js").read_text(encoding="utf-8"))
    long = [f"{HOSTILE[i % len(HOSTILE)]}#{i}" for i in range(len(HOSTILE))]
    for column in ("session", "outcome"):
        doc["dicts"][column] = list(long)
        spread(doc, column)
    doc["tag_dict"] = list(long)
    doc["tags"]["values"] = [(2 * v + 1) % len(long) for v in doc["tags"]["values"]]
    (out / "data.js").write_text(site_module.data_js(doc), encoding="utf-8")
    return out


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def go(site, *actions, fragment=""):
    page = run_page(site, None, actions=list(actions) or None, fragment=fragment)
    assert page["error"] is None, page["error"]
    return page


def text_only(tree):
    assert unsafe_nodes(tree) == []
    assert not any(n.get("tag") in BAD_TAGS for n in walk(tree) if n.get("ns") is None)
    for node in walk(tree):
        for value in node.get("attrs", {}).values():
            assert not any(a in value for a in ATTACKS.values()), value


def parse(text):
    return list(csv.reader(io.StringIO(text, newline=""), strict=True))


def downloaded(page):
    [link] = page["downloads"]
    return urllib.parse.unquote(link["attrs"]["href"].split(",", 1)[1])


def test_the_tampered_sites_really_hold_hostile_session_ids_and_formulas(hostile, formulas):
    names = data_of(hostile)["dicts"]["session"]
    assert any(ATTACKS["img"] in n for n in names) and any(n.startswith("=") for n in names)
    doc = data_of(formulas)
    used = {doc["dicts"]["session"][c] for c in doc["columns"]["session"]}
    assert any("\n" in n for n in doc["dicts"]["session"])
    assert any(n.startswith(("+", "-", "@", "\t", "=")) for n in used) and len(used) > 3


def test_hostile_values_are_the_text_of_the_list_and_its_links_carry_only_numbers(hostile):
    names = data_of(hostile)["dicts"]["session"]
    page = go(hostile, {"ctl": "sessions-synthetic", "check": True})
    text_only(page["tree"])
    section = sessions_section(page["tree"])
    links = [(text_of(n), n["attrs"]["href"]) for n in walk(section) if n.get("tag") == "a"
             and n["class"] != "totop"]
    assert {t for t, _ in links} >= set(names[:3])
    for shown, href in links:
        assert re.fullmatch(r"#drill1;i=-?\d+;s=1", href), href
        assert shown not in href
    table = section_table(section)
    assert any(ATTACKS["img"] in row[0] for row in table[1:-1])
    harness_cells = " ".join(row[1] + row[2] + row[3] for row in table[1:-1])
    assert ATTACKS["script_close"] in harness_cells or ATTACKS["img"] in harness_cells


@pytest.mark.parametrize("which", range(len(HOSTILE)))
def test_each_hostile_session_draws_as_text_and_exports_a_file_that_parses(hostile, which):
    names = data_of(hostile)["dicts"]["session"]
    code = which % len(names)
    fragment = f"#drill1;i={code};s=1"
    page = go(hostile, {"ctl": "download-drill-csv", "click": True}, fragment=fragment)
    text_only(page["tree"])
    drill = page["drill"]["drill"]
    assert drill["label"] in (names[code], json.dumps(names[code]))
    shown = section_table(drill_section(page["tree"]))
    assert shown[0] == page["drill"]["table"]["headers"] and shown[1:] == page["drill"]["table"]["body"]
    text = downloaded(page)
    assert text == page["drill"]["viewCsv"]
    rows = parse(text)
    assert len(rows) == 1 + len(shown)
    assert not any(formula_start(c) for row in rows for c in row)
    # the CSV is its own table (plain digits, "no figure"), written exactly; the drawn table is
    # that table cell for cell, its figures in the page's forms (four places, per record)
    raw = [page["drill"]["csvTable"]["headers"], *page["drill"]["csvTable"]["body"]]
    assert_shown_in_page_forms(shown, raw, page["drill"]["table"]["numericFrom"], 4)
    assert rows[1:] == [[neutralized(c) for c in row] for row in raw]
    assert rows[0][0] == "Session: " + drill["label"]


def test_the_exports_over_every_session_neutralize_at_least_one_formula_and_keep_one_cell_each(formulas):
    names = data_of(formulas)["dicts"]["session"]
    neutral = 0
    for code in range(len(names)):
        page = go(formulas, {"ctl": "download-drill-csv", "click": True}, fragment=f"#drill1;i={code};s=1")
        shown = section_table(drill_section(page["tree"]))
        rows = parse(downloaded(page))
        assert all(len(r) == len(shown[0]) for r in rows[1:])
        neutral += sum(c.startswith("'") for r in rows for c in r)
    assert neutral > 0, "the fixture must put a formula start in a cell"


@pytest.mark.parametrize("fragment", [
    "#drill1;i=" + ATTACKS["img"], "#drill1;i=0;" + ATTACKS["script_close"], "#drill1;i=0;s=" + ATTACKS["svg"],
    "#drill1;i=99999999999", "#drill1;i=0;i=1", "#drill1;" + ATTACKS["quote"], "#drill1;i=0;f=model:0",
    "#drill1;i=" + "9" * 5000, "#drill2;i=0",
])
def test_a_hostile_drill_address_draws_nothing_and_is_named_in_the_pages_own_words(hostile, fragment):
    page = go(hostile, fragment=fragment)
    text_only(page["tree"])
    assert page["drill"] is None and page["replaced"] == []
    bad = [text_of(n) for n in walk(drill_section(page["tree"])) if n.get("class") == "bad" and text_of(n)]
    if fragment.startswith("#drill1"):
        assert bad == [NOTE]


def test_a_hostile_address_set_after_load_leaves_the_drawn_session_as_it_was(hostile):
    page = go(hostile, {"hash": "#drill1;i=1"}, {"hash": "#drill1;i=" + ATTACKS["img"]},
              {"hash": "#drill1;i=424242"})
    first, bad, huge = page["steps"]
    assert first["drill"] == bad["drill"] == huge["drill"] and first["drill"] is not None
    text_only(page["tree"])
    assert [text_of(n) for n in walk(drill_section(page["tree"])) if n.get("class") == "bad"] == [NOTE]


@pytest.mark.parametrize("value", ["<script>alert(1)</script>", "2026-02-30", "9999999999-01-01", "\u0000"])
def test_a_hostile_date_in_the_sessions_period_is_refused_in_the_pages_own_words(hostile, value):
    page = go(hostile, {"ctl": "sessions-mode", "set": "day"}, {"ctl": "sessions-anchor", "set": value})
    bad = [text_of(n) for n in walk(sessions_section(page["tree"])) if n.get("class") == "bad" and text_of(n)]
    assert bad == ["Enter a day as YYYY-MM-DD."]
    text_only(page["tree"])


SEARCHES = ["(", "\\", "*", ".*", "<img src=x onerror=alert(1)>", "</script>", "javascript:alert(1)", "x" * 3000]


@pytest.mark.parametrize("query", SEARCHES)
def test_a_hostile_search_in_the_sessions_filters_is_only_looked_for(hostile, query):
    page = go(hostile, {"ctl": "sessions-filter-toggle:session", "click": True},
              {"ctl": "sessions-filter-search:session", "set": query})
    text_only(page["tree"])
    section = sessions_section(page["tree"])
    # the filter's options, not the items of the notes list under the table
    noted = {id(li) for ul in walk(section) if (ul.get("tag"), ul.get("class")) == ("ul", "notes")
             for li in ul["children"]}
    labels = [text_of(n) for n in walk(section) if n.get("tag") == "li" and id(n) not in noted]
    assert all(query.lower() in label.lower() for label in labels)
    assert page["replaced"] == []


def test_picking_hostile_sessions_in_the_filter_keeps_every_option_value_a_number(hostile):
    opened = go(hostile, {"ctl": "sessions-filter-toggle:session", "click": True})
    boxes = [n for n in walk(sessions_section(opened["tree"]))
             if n.get("tag") == "input" and n["attrs"].get("data-ctl", "").startswith("sessions-filter-opt:session:")]
    assert boxes
    for box in boxes:
        assert re.fullmatch(r"-?\d+", box["attrs"]["value"])
        assert re.fullmatch(r"sessions-filter-opt:session:-?\d+", box["attrs"]["data-ctl"])
    picked = go(hostile, {"ctl": "sessions-filter-toggle:session", "click": True},
                {"ctlPrefix": "sessions-filter-opt:session:", "nth": 0, "click": True})
    text_only(picked["tree"])
    assert 0 < len(picked["sessions"]["list"]["lines"]) < len(data_of(hostile)["dicts"]["session"]) + 1
