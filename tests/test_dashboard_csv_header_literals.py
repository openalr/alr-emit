"""The CSV header rows, as rendered, are the column names as they always were, written out here as
literals: never derived from the page's names, so a change to the page's spelling cannot move them."""

from __future__ import annotations

import csv
import io
import urllib.parse

import pytest
from dashboard_page_support import build_site, require_node, run_page
from dashboard_session_support import code_of_session, drill_docs
from dashboard_view_support import data_of
from test_dashboard_pivot import rich


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def parse(text):
    return list(csv.reader(io.StringIO(text, newline=""), strict=True))


def downloaded(page):
    [link] = page["downloads"]
    return urllib.parse.unquote(link["attrs"]["href"].split(",", 1)[1])


# Copied from the rows the page rendered before its headings and headers took title case.
BREAKDOWN_DEFAULT = [
    "Project (split by turn shares)", "Records", "Metered (USD)", "API-equivalent (USD)",
    "Unstated basis (USD)", "Estimate (USD, list price)", "Tokens: input", "Tokens: output",
    "Tokens: cache read", "Tokens: cache write", "of which reasoning (part of output, not added)",
    "Records with unknown cost", "Turns", "Wall time", "Grade mean", "Graded share",
]
DRILL_DOWN = [
    "Row", "Turn index", "Under row", "Parent inclusion", "Outcome", "Tags", "Note",
    "Tokens: input", "Tokens: output", "Tokens: cache read", "Tokens: cache write",
    "of which reasoning (part of output, not added)", "Metered (USD)", "API-equivalent (USD)",
    "Unstated basis (USD)", "Estimate (USD, list price)",
]


@pytest.fixture(scope="module")
def breakdown_site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("csv-headers"), rich(), "site", "--tz", "utc")


@pytest.fixture(scope="module")
def drill_site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("csv-headers-drill"), drill_docs(), "site", "--tz", "utc")


def breakdown_header(site_dir, *actions):
    page = run_page(site_dir, None, actions=[*actions, {"ctl": "download-csv", "click": True}])
    assert page["error"] is None, page["error"]
    return parse(downloaded(page))[1]


def test_the_default_breakdown_csv_header_row_is_the_literal_row(breakdown_site):
    assert breakdown_header(breakdown_site) == BREAKDOWN_DEFAULT


def test_the_drill_down_csv_header_row_is_the_literal_row(drill_site):
    doc = data_of(drill_site)
    page = run_page(drill_site, None, fragment=f"#drill1;i={code_of_session(doc, 'run-1')}",
                    actions=[{"ctl": "download-drill-csv", "click": True}])
    assert page["error"] is None, page["error"]
    assert parse(downloaded(page))[1] == DRILL_DOWN
