"""The first page, run on a fake DOM that has only the text-safe API."""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    page_tables,
    plain_records,
    rec,
    require_node,
    rows_of,
    run_page,
    synthetic_held,
    tables,
    text_of,
    texts,
    walk,
    zoned,
)

from alr_emit.dashboard import DATA_VERSION
from alr_emit.dashboard import site as site_mod


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def doc_of(site_dir):
    text = (site_dir / "data.js").read_text()
    return site_mod.read_data_js(text)


def test_the_header_and_build_details_name_inputs_time_versions_and_the_two_rules(tmp_path):
    site = build_site(tmp_path, plain_records())
    doc = doc_of(site)
    page = run_page(site)
    assert page["error"] is None
    shown = texts(page["tree"])
    assert zoned(doc["header"]["generated_at"]) in shown
    assert doc["header"]["engine_version"] in shown
    assert doc["data_version"] in shown
    assert any(t.startswith("Input") for t in shown)
    inputs = doc["header"]["inputs"]
    assert inputs[0]["path"] in shown and inputs[0]["sha256"] in shown
    assert any("never added" in t for t in shown)


def test_one_table_has_a_column_per_basis_and_the_estimate_and_no_total_column(tmp_path):
    page = run_page(build_site(tmp_path, plain_records()))
    first = rows_of(page_tables(page["tree"])[0])
    assert first[0] == ["", "Metered", "API-Equivalent", "Unstated Basis", "Estimate"]
    assert not any("total" in h.lower() for h in first[0])
    assert first[1][1:] == ["$0.25", "$1.50", "$0.50", "n/a"]


def test_a_basis_with_no_figure_says_so_rather_than_zero(tmp_path):
    page = run_page(build_site(tmp_path, [rec(cost_usd=1.0, cost_basis="metered")]))
    first = rows_of(page_tables(page["tree"])[0])
    assert first[1][1:] == ["$1.00", "n/a", "n/a", "n/a"]


def test_health_counts_are_all_shown_and_every_problem_is_listed(tmp_path):
    good = plain_records()
    lines = [good[0], "this is not json", good[1], json.dumps(good[1]), '{"alr_schema": "x/1"}']
    site = build_site(tmp_path, lines)
    doc = doc_of(site)
    page = run_page(site)
    health = [r for r in (rows_of(t) for t in tables(page["tree"])) if r[0] == ["Check", "Count"]]
    shown = {row[0]: row[1] for row in health[0][1:]}
    # every count, synthetic_left_out only when the files hold a synthetic record
    assert shown == {k: str(v) for k, v in doc["health"]["counts"].items()
                     if k != "synthetic_left_out" or synthetic_held(doc)}
    assert doc["health"]["counts"]["problems"] >= 1
    items = [text_of(n) for n in walk(page["tree"]) if n.get("tag") == "li"]
    for problem in doc["health"]["problems"]:
        assert f"{problem['source']}: {problem['reason']}" in items
    assert any(f"{doc['health']['counts']['problems']} problem line" in t
               for t in texts(page["tree"]))


def test_a_record_derived_prototype_key_is_listed_and_counted_like_any_other(tmp_path):
    names = ["__proto__", "constructor", "hasOwnProperty", "toString", "x/1"]
    lines = [*plain_records(), *(json.dumps({"alr_schema": n}) for n in names),
             json.dumps({"alr_schema": "__proto__"})]
    site = build_site(tmp_path, lines)
    doc = doc_of(site)
    assert doc["health"]["other_schemas"]["__proto__"] == 2
    page = run_page(site)
    assert page["error"] is None
    nodes = list(walk(page["tree"]))
    heading = next(i for i, n in enumerate(nodes) if n.get("tag") == "h2"
                   and heading_text(n) == "Other Documents Read")
    listing = next(n for n in nodes[heading:] if n.get("tag") == "ul")
    items = [text_of(li) for li in listing["children"]]
    assert items == [f"{k}: {v}" for k, v in doc["health"]["other_schemas"].items()]
    assert "__proto__: 2" in items
    health = [r for r in (rows_of(t) for t in tables(page["tree"])) if r[0] == ["Check", "Count"]]
    shown = {row[0]: row[1] for row in health[0][1:]}
    assert shown["other_schema_documents"] == str(len(names) + 1)
    assert sum(int(i.rsplit(": ", 1)[1]) for i in items) == len(names) + 1


def test_an_unknown_data_version_is_refused_on_the_page(tmp_path):
    site = build_site(tmp_path, plain_records())
    doc = doc_of(site)
    doc["data_version"] = str(int(DATA_VERSION) + 1)  # a version the page does not know
    (site / "data.js").write_text(site_mod.data_js(doc))
    page = run_page(site)
    assert "data_version" in page["error"]
    assert any("cannot be shown" in t for t in texts(page["tree"]))
    assert tables(page["tree"]) == []


def test_a_malformed_sparse_column_is_refused_and_nothing_is_decoded(tmp_path):
    site = build_site(tmp_path, plain_records())
    doc = doc_of(site)
    name = next(iter(doc["sparse"]))
    doc["sparse"][name]["at"] = [-1]
    doc["sparse"][name]["values"] = [doc["sparse"][name]["default"]]
    (site / "data.js").write_text(site_mod.data_js(doc))
    page = run_page(site)
    assert "outside" in page["error"]
    assert tables(page["tree"]) == []


def test_an_empty_corpus_shows_zeros_not_a_failure(tmp_path):
    site = build_site(tmp_path, [rec(synthetic=True)])
    page = run_page(site)
    assert page["error"] is None
    assert page["totals"]["records"] == 0
