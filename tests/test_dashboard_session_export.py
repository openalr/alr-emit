"""The CSV of a session drill-down: a first row naming the session, then exactly the table the page shows."""

from __future__ import annotations

import csv
import io
import urllib.parse

import pytest
from dashboard_page_support import assert_shown_in_page_forms, build_site, require_node, run_page
from dashboard_session_support import (
    code_of_session,
    drill_docs,
    drill_section,
    section_table,
)
from dashboard_view_support import data_of
from test_dashboard_pivot_csv import formula_start


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("session-export"), drill_docs(), "site", "--tz", "utc")


def parse(text):
    return list(csv.reader(io.StringIO(text, newline=""), strict=True))


def downloaded(page):
    [link] = page["downloads"]
    return urllib.parse.unquote(link["attrs"]["href"].split(",", 1)[1])


def press(site_dir, name, *, blob=False, more=()):
    doc = data_of(site_dir)
    page = run_page(site_dir, None, fragment=f"#drill1;i={code_of_session(doc, name)}", blob=blob,
                    actions=[*more, {"ctl": "download-drill-csv", "click": True}])
    assert page["error"] is None, page["error"]
    return page


def test_the_export_is_a_naming_row_then_the_table_as_shown(site):
    page = press(site, "run-1")
    rows = parse(downloaded(page))
    assert rows[0] == ["Session: run-1", "Synthetic records: left out", "Time zone: utc", "Records: 8",
                       "Turn index space: not carried by data version 1",
                       "Metering gaps: not carried by data version 1"]
    shown = section_table(drill_section(page["tree"]))
    raw = [page["drill"]["csvTable"]["headers"], *page["drill"]["csvTable"]["body"]]
    # the CSV writes the shown table in its own, unchanged forms: every cell (four places here)
    assert rows[1:] == raw
    assert_shown_in_page_forms(shown, raw, page["drill"]["table"]["numericFrom"], 4)
    assert downloaded(page) == page["drill"]["viewCsv"]
    assert parse(page["drill"]["csv"]) == raw                          # the table alone is still the table
    assert rows[-1][0] == "(total)" and rows[-1][12] == "$3.6875"


def test_the_csv_header_keeps_its_column_name_while_the_page_shows_the_one_spelling(site):
    page = press(site, "run-1")
    text = downloaded(page)
    header = parse(text)[1]
    assert header.count("API-equivalent (USD)") == 1 and "API-Equivalent (USD)" not in header
    assert "API-Equivalent" not in text
    shown = section_table(drill_section(page["tree"]))[0]
    assert shown.count("API-Equivalent (USD)") == 1 and "API-equivalent (USD)" not in shown
    assert shown.index("API-Equivalent (USD)") == header.index("API-equivalent (USD)")


def test_the_file_is_named_for_the_session_export_and_the_breakdown_keeps_its_own_name(site):
    page = press(site, "run-1", more=[{"ctl": "download-csv", "click": True}])
    [first, second] = page["downloads"]
    assert first["attrs"]["download"] == "breakdown.csv"      # the click on the Breakdown's button
    assert second["attrs"]["download"] == "session.csv"
    again = run_page(site, None, fragment=page["hash"] or "#drill1;i=0",
                     actions=[{"ctl": "download-drill-csv", "click": True}, {"ctl": "download-csv", "click": True}])
    assert [d["attrs"]["download"] for d in again["downloads"]] == ["session.csv", "breakdown.csv"]


def test_the_export_is_a_data_url_or_a_blob_of_the_same_text(site):
    plain = press(site, "run-1")
    blobbed = press(site, "run-1", blob=True)
    [link] = blobbed["downloads"]
    assert blobbed["blobs"][link["attrs"]["href"]]["text"] == downloaded(plain)
    assert link["attrs"]["download"] == "session.csv"


def test_the_export_has_no_cell_that_starts_a_formula_and_ends_lines_with_crlf(site):
    text = downloaded(press(site, "run-1"))
    assert "\r\n" in text and text.endswith("\r\n")
    assert not any(formula_start(c) for row in parse(text) for c in row)
