"""Hostile record text in the breakdown: table cells, headings, the CSV and its download."""

from __future__ import annotations

import csv
import io
import shutil
import urllib.parse

import pytest
from dashboard_page_support import (
    assert_shown_in_page_forms,
    heading_text,
    page_column_names,
    pivot_exact,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    texts,
    unsafe_nodes,
    walk,
)
from test_dashboard_hostile import ATTACKS, hostile_site  # noqa: F401  (a module fixture)
from test_dashboard_pivot_csv import formula_start, neutralized

from alr_emit.dashboard import site

FORMULAS = ["=1+1", "+cmd|' /C calc'!B0", "-2+3", "@SUM(1+1)", "\t=1", "\r=1", "=HYPERLINK(\"x\",\"y\")",
            "=1,2", 'x",=1', "line\nbreak"]
HOSTILE = [x for pair in zip(ATTACKS.values(), FORMULAS, strict=True) for x in pair]
DICT_DIMS = ["credential", "agent", "model", "provider", "harness", "harness_version", "task_class", "outcome",
             "session"]
ALL_DIMS = ["project", "task", "client", "cost_center", "work_type", *DICT_DIMS, "tag", "day", "week", "month"]


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def tamper(out, source):
    """Copy the hostile site to ``out`` with a hostile or formula string in every dictionary the breakdown groups by."""
    shutil.copytree(source, out)
    doc = site.read_data_js((out / "data.js").read_text(encoding="utf-8"))

    def hostile(n):
        return [f"{HOSTILE[i % len(HOSTILE)]}#{i}" for i in range(n)]

    for name in DICT_DIMS:
        doc["dicts"][name] = hostile(max(3, len(doc["dicts"].get(name, []))))
    for key in ("project", "task", "client", "cost_center", "work_type"):
        doc["reserved_dicts"][key] = hostile(max(3, len(doc["reserved_dicts"].get(key, []))))
    doc["tag_dict"] = hostile(max(len(doc["tag_dict"]), 3))
    for key in ("task", "client", "cost_center", "work_type"):   # give these keys values on the rows too
        doc["sparse"].pop("rk_" + key, None)
        doc["columns"]["rk_" + key] = [i % 3 - 1 for i in range(doc["rows"])]
    (out / "data.js").write_text(site.data_js(doc), encoding="utf-8")
    return out


@pytest.fixture(scope="module")
def tampered(tmp_path_factory, hostile_site):  # noqa: F811
    return tamper(tmp_path_factory.mktemp("pivot-hostile") / "site", hostile_site)


def section_of(tree):
    return next(n for n in walk(tree)
                if n.get("tag") == "section" and n["children"] and heading_text(n["children"][0]) == "Breakdown")


@pytest.mark.parametrize("dim", ALL_DIMS)
def test_hostile_values_reach_a_table_and_its_csv_as_text_only(tampered, dim):
    page = run_page(tampered, None, pivots=[{"down": [dim]}])
    assert page["error"] is None, page["error"]
    assert unsafe_nodes(page["tree"]) == []
    assert not any(n.get("tag") in ("script", "img", "iframe", "style") for n in walk(page["tree"]))
    assert all("<" not in value for n in walk(page["tree"]) for value in n.get("attrs", {}).values())
    shown = rows_of(tables(section_of(page["tree"]))[0])
    got = page["pivots"][0]
    assert shown[1:] == got["table"]["body"] and shown[0] == got["table"]["headers"]
    if dim not in ("day", "week", "month"):
        assert any("#" in r[0] for r in shown[1:]), "a value from the tampered dictionary is shown"
    # the CSV is its own table (four places, plain digits, "no figure"), written exactly; the
    # drawn table is that table cell for cell, its figures in the page's forms
    raw = [got["csvTable"]["headers"], *got["csvTable"]["body"]]
    assert_shown_in_page_forms(shown, raw, got["table"]["numericFrom"], 2,
                               pivot_exact(got["result"], got["table"]["headers"]))
    cells = list(csv.reader(io.StringIO(got["csv"], newline=""), strict=True))
    assert cells == [[neutralized(c) for c in row] for row in raw]
    for row in cells:
        assert not any(formula_start(c) for c in row)


def test_hostile_column_headings_are_text_and_neutralized_in_the_csv(tampered):
    config = {"down": ["day"], "across": "model", "measure": "records"}
    page = run_page(tampered, None, pivots=[config])
    assert page["error"] is None and unsafe_nodes(page["tree"]) == []
    headers = rows_of(tables(section_of(page["tree"]))[0])[0]
    assert any(ATTACKS["img"] in h for h in headers)
    first = next(csv.reader(io.StringIO(page["pivots"][0]["csv"], newline=""), strict=True))
    raw = page["pivots"][0]["csvTable"]["headers"]
    assert first == [neutralized(h) for h in raw]
    assert headers == page_column_names(raw, range(1, len(raw) - 1))     # the models: the records' own
    formula_heads = [h for h in headers if h[:1] in "=+-@\t\r\n" and h]
    assert formula_heads, "the fixture must put a formula in a heading"


def test_the_csv_download_carries_no_markup_whatever_the_text(tampered):
    page = run_page(tampered, None, pivots=[{"down": ["model"]}])
    [link] = page["downloads"]
    href = link["attrs"]["href"]
    body = href.split(",", 1)[1]
    assert not any(ch in body for ch in '<>" \n\r\t')
    assert urllib.parse.unquote(body) == page["pivots"][0]["viewCsv"]
    assert link["attrs"]["download"] == "breakdown.csv"
    assert set(link["attrs"]) == {"href", "download"}


def test_the_breakdown_notes_hold_no_record_text(tampered):
    page = run_page(tampered, None, pivots=[{"down": ["model", "agent"], "across": "session", "measure": "metered"}])
    notes = [text_of(n) for n in walk(section_of(page["tree"])) if n.get("class") == "note"]
    assert notes and not any(a in t for t in notes for a in ATTACKS.values())
    assert all("<" not in t for t in texts(section_of(page["tree"]))
               if t in notes)
