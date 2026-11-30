"""A dashboard built from plans alone: no records, a valid empty page, nothing called a problem.

The spec's ``plan-no-human-effort.json`` holds one plan and no record. The data document has no
rows and every total is zero (the zeroed figures, never ``{}``), health counts the plan as a plan
document (not a problem, not a document of another schema), and the page runs with no error and
an Overview of zeros. The page part needs node, like every page test.
"""

from __future__ import annotations

import json
from pathlib import Path

from dashboard_page_support import require_node, run, run_page
from dashboard_pivot_conformance import BASES, figures_of
from test_dashboard_breakdown_view_conformance import add_up
from test_dashboard_conformance_suite import page_view

EXAMPLE = Path(__file__).resolve().parent / "fixtures" / "openalr_examples" / "plan-no-human-effort.json"


def plans_only(tmp_path):
    docs = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    invalid = {"alr_schema": "alr-acceptance/0.1", "project": "ACME-2026-16"}
    path = tmp_path / "plans.jsonl"
    path.write_text("".join(json.dumps(d) + "\n" for d in [*docs, invalid]), encoding="utf-8")
    out = tmp_path / "site"
    code, said = run("dashboard", "--out", out, "--tz", "utc", path)
    assert code == 0, said
    return path, out


def test_the_data_document_is_empty_and_counts_the_plan_as_a_document(tmp_path):
    path, _ = plans_only(tmp_path)
    doc = page_view([path], "utc", False, None)
    assert doc["rows"] == 0
    counts = doc["health"]["counts"]
    assert counts["records_read"] == 0 and counts["problems"] == 0
    assert (counts["plans"], counts["acceptances"], counts["invalid_plans_and_acceptances"]) == (1, 0, 1)
    assert doc["health"]["problems"] == [] and doc["health"]["other_schemas"] == {}
    zero = figures_of(doc, [])
    assert zero["records"] == 0 and set(zero["tokens"].values()) == {0}
    assert all(zero[b] is None for b in BASES) and all(zero["complete"].values())


def test_an_empty_sum_is_the_zeroed_figures_never_an_empty_dict(tmp_path):
    path, _ = plans_only(tmp_path)
    doc = page_view([path], "utc", False, None)
    zero = figures_of(doc, [])
    summed = add_up([], zero)
    assert summed["tokens"] == zero["tokens"] and summed["tokens"] != {}
    assert summed["not_exact_records"] == 0


def test_the_page_renders_with_no_error_and_zero_totals(tmp_path):
    require_node()
    _, out = plans_only(tmp_path)
    page = run_page(out, [{"mode": "all"}])
    assert page["error"] is None
    totals = page["overviews"][0]["totals"]
    assert totals["records"] == 0 and totals["unknown"] == 0
    assert set(totals["tokens"].values()) <= {0}
