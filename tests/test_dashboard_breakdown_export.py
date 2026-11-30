"""The CSV of the current Breakdown view: a first row naming the controls and filters, then the table."""

from __future__ import annotations

import csv
import io
import shutil
import urllib.parse

import pytest
from dashboard_page_support import (
    assert_shown_in_page_forms,
    build_site,
    pivot_exact,
    require_node,
    rows_of,
    run_page,
    tables,
)
from dashboard_view_support import code_of, data_of, open_and_pick, section_of
from test_dashboard_hostile import ATTACKS, hostile_site  # noqa: F401  (a module fixture)
from test_dashboard_pivot import rich
from test_dashboard_pivot_csv import formula_start
from test_dashboard_pivot_hostile import HOSTILE

from alr_emit.dashboard import site as site_module


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("export"), rich(), "site", "--tz", "utc")


def parse(text):
    return list(csv.reader(io.StringIO(text, newline=""), strict=True))


def downloaded(page):
    [link] = page["downloads"]
    return urllib.parse.unquote(link["attrs"]["href"].split(",", 1)[1])


def press(site_dir, *actions, blob=False):
    page = run_page(site_dir, None, actions=[*actions, {"ctl": "download-csv", "click": True}], blob=blob)
    assert page["error"] is None, page["error"]
    return page


def test_the_default_view_exports_a_naming_row_then_the_table(site):
    page = press(site)
    rows = parse(downloaded(page))
    assert rows[0] == ["Row dimensions: Project (split by turn shares)", "Column dimension: none",
                       "Measure: Records", "Period: whole input",
                       "Time zone: utc", "Synthetic records: left out"]
    shown = rows_of(tables(section_of(page["tree"]))[0])
    raw = [page["view"]["csvTable"]["headers"], *page["view"]["csvTable"]["body"]]
    # the CSV writes the shown table in its own, unchanged forms: every cell, each money cell
    # tied to the exact sum the page drew
    assert rows[1:] == raw
    assert_shown_in_page_forms(shown, raw, page["view"]["table"]["numericFrom"], 2,
                               pivot_exact(page["view"]["result"], page["view"]["table"]["headers"]))
    assert downloaded(page) == page["view"]["viewCsv"]
    assert parse(page["view"]["csv"]) == raw                       # the table alone is still the table


def test_the_export_follows_the_current_view_not_the_default(site):
    doc = data_of(site)
    page = press(site, {"ctl": "rows-1", "set": "model"}, {"ctl": "rows-2", "set": "agent"},
                 {"ctl": "columns", "set": "day"}, {"ctl": "measure", "set": "metered"},
                 {"ctl": "synthetic", "check": True}, {"ctl": "breakdown-mode", "set": "month"},
                 {"ctl": "breakdown-anchor", "set": "2026-10-17"},
                 *open_and_pick("model", code_of(doc, "model", "m-b"), code_of(doc, "model", "m-a")),
                 *open_and_pick("agent", code_of(doc, "agent", "ag-1")))
    rows = parse(downloaded(page))
    assert rows[0] == ["Row dimensions: Model then Agent", "Column dimension: Day", "Measure: Metered (USD)",
                       "Period: 2026-10-01 to 2026-10-31", "Time zone: utc", "Synthetic records: included",
                       "Filter Agent: ag-1", "Filter Model: m-a", "Filter Model: m-b"]
    assert rows[1][:2] == ["Model", "Agent"] and rows[-1][0] == "(total)"
    assert len(rows) == 2 + len(page["view"]["table"]["body"])


def test_the_measure_cell_and_header_keep_the_csv_name_while_the_page_shows_the_one_spelling(site):
    page = press(site, {"ctl": "measure", "set": "api_equivalent"})
    text = downloaded(page)
    rows = parse(text)
    assert rows[0][2] == "Measure: API-equivalent (USD)"
    assert rows[1].count("API-equivalent (USD)") == 1
    assert "API-Equivalent" not in text
    shown = rows_of(tables(section_of(page["tree"]))[0])[0]
    assert shown.count("API-Equivalent (USD)") == 1 and "API-equivalent (USD)" not in shown


def test_untagged_and_ambiguous_filters_are_named_as_such(site):
    rows = parse(downloaded(press(site, *open_and_pick("client", -1, -2))))
    assert rows[0][6:] == ["Filter Client (split by turn shares): (untagged)",
                           "Filter Client (split by turn shares): (ambiguous)"]


def test_the_export_is_a_data_url_or_a_blob_of_the_same_text(site):
    plain = press(site)
    blobbed = press(site, blob=True)
    [link] = blobbed["downloads"]
    assert blobbed["blobs"][link["attrs"]["href"]]["text"] == plain["view"]["viewCsv"]


@pytest.fixture(scope="module")
def tampered(tmp_path_factory, hostile_site):  # noqa: F811
    out = tmp_path_factory.mktemp("export-hostile") / "site"
    shutil.copytree(hostile_site, out)
    doc = site_module.read_data_js((out / "data.js").read_text(encoding="utf-8"))
    doc["dicts"]["model"] = [f"{HOSTILE[i % len(HOSTILE)]}#{i}"
                             for i in range(max(len(HOSTILE), len(doc["dicts"]["model"])))]
    (out / "data.js").write_text(site_module.data_js(doc), encoding="utf-8")
    return out


def test_hostile_filter_values_are_cells_of_text_with_no_formula_start_and_the_file_parses(tampered):
    size = len(data_of(tampered)["dicts"]["model"])
    page = press(tampered, *open_and_pick("model", *range(size)))
    text = downloaded(page)
    rows = parse(text)
    head = rows[0]
    assert len([c for c in head if c.startswith("Filter Model: ")]) == size
    assert any(ATTACKS["img"] in c for c in head) and any("calc" in c for c in head)
    assert any("\n" in c for c in head) and any('",=1' in c for c in head)        # quoted, doubled, still one cell each
    assert not any(formula_start(c) for row in rows for c in row)
    assert text == page["view"]["viewCsv"] and "\r\n" in text
    assert all(len(r) >= 1 for r in rows)
