"""Synthetic records are named on the page only when the loaded files hold some (read without node).

No alr adapter writes `synthetic: true`; only a library caller, test data or demo data does. The
header line is gone; the Breakdown and Sessions switches are labelled only when the rows hold
one; Quality and Build Details say nothing of them unless the files hold some; Data health then has the
one line that says how many were left out, with a link to each switch. The page tests (node)
run the same behaviour in CI.
"""

from __future__ import annotations

from dashboard_page_support import build_site, plain_records, rec, synthetic_held
from test_dashboard_view_address_text import SCRIPT, function_body

from alr_emit.dashboard import site as site_mod


def test_the_header_names_no_synthetic_records():
    assert "ynthetic" not in function_body("header")


def test_the_switch_that_changes_nothing_is_not_explained_it_is_not_shown():
    assert "so this changes nothing" not in SCRIPT
    for screen in ("breakdownScreen", "sessionsScreen"):
        body = function_body(screen)
        guarded = body.index("if (syntheticHeld(data, doc).flagged > 0) {")
        label = body.index('appendChild(el("span", "Include synthetic records"))')
        assert guarded < label < body.index("syntheticField.hidden = true;"), screen


def test_quality_and_build_details_name_synthetic_records_only_when_the_files_hold_some():
    assert "Synthetic records: " not in function_body("qualityScreen")
    details = function_body("buildDetailsModel")
    assert "if (synthetic) {" in details and '"Synthetic Records"' in details[details.index("if (synthetic) {"):]
    assert 'synthetic || key !== "synthetic_left_out"' in details


def test_data_health_has_one_line_and_hides_the_count_when_there_is_none():
    health = function_body("healthSection")
    assert 'named || key !== "synthetic_left_out"' in health
    assert health.count("syntheticLine(") == 1
    line = function_body("syntheticLine")
    assert "if (!held || !held.any) { return null; }" in line
    assert '"health-synthetic"' in line and '"breakdown-synthetic"' in line and '"sessions-synthetic"' in line


def test_the_line_names_only_the_screens_that_leave_flagged_records_out():
    # only the Breakdown and Sessions have the switch; Quality, the Overview and the totals count them
    line = function_body("syntheticLine")
    assert '" in this build, left out of the Breakdown and Sessions until you include them"' in line
    assert "left out of the tables" not in SCRIPT


def test_the_line_never_repeats_the_build_left_out_count():
    # the check table's synthetic_left_out row is the one place that count is said
    line = function_body("syntheticLine")
    assert "held.left)" not in line and "count(held.left" not in line
    assert '"some left out when this dashboard was built (synthetic_left_out above)"' in line
    assert 'named || key !== "synthetic_left_out"' in function_body("healthSection")


def test_the_held_rule_reads_the_build_count_and_the_row_flags(tmp_path):
    plain = site_mod.read_data_js((build_site(tmp_path, plain_records(), "plain") / "data.js").read_text("utf-8"))
    assert synthetic_held(plain) is False
    docs = [*plain_records(), rec(synthetic=True)]
    left = site_mod.read_data_js((build_site(tmp_path, docs, "left") / "data.js").read_text("utf-8"))
    kept = site_mod.read_data_js((build_site(tmp_path, docs, "kept", "--include-synthetic") / "data.js")
                                 .read_text("utf-8"))
    assert left["health"]["counts"]["synthetic_left_out"] == 1 and synthetic_held(left) is True
    assert kept["health"]["counts"]["synthetic_left_out"] == 0 and synthetic_held(kept) is True
