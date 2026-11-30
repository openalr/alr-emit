"""The Data health screen: the items ordered by spend at stake, each with its count and its dollars per basis."""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    texts,
    unsafe_nodes,
    walk,
)

from alr_emit.amendments import build_tag
from alr_emit.dashboard import site as site_mod


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def doc_of(site_dir):
    return site_mod.read_data_js((site_dir / "data.js").read_text())


def _lines():
    """Untagged spend on two bases, a partial, an unknown cost, one tagged record, one bad line."""
    big = rec(session_id="sess-big", cost_usd=4.0, cost_basis="metered", tags=["task:t"])
    small = rec(session_id="sess-small", cost_usd=1.5, cost_basis="api-equivalent",
                finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z")
    partial = rec(session_id="sess-big", cost_usd=0.5, cost_basis="metered", cost_is_partial=True,
                  finished_at="2026-10-03T12:00:00Z", emitted_at="2026-10-03T12:00:01Z")
    unknown = rec(session_id="sess-none", cost_usd=None, model="unpriced-model",
                  finished_at="2026-10-04T12:00:00Z", emitted_at="2026-10-04T12:00:01Z")
    tagged = rec(session_id="sess-tagged", cost_usd=9.0, cost_basis="metered", tags=["project:p"],
                 finished_at="2026-10-05T12:00:00Z", emitted_at="2026-10-05T12:00:01Z")
    stray = build_tag(request_id="no-such-request", tag="project:gone", tagged_by="t")
    return [big, small, partial, unknown, tagged, stray, "this is not json"]


def health_table(tree):
    for table in tables(tree):
        rows = rows_of(table)
        if rows and rows[0][0] == "Item":
            return rows
    raise AssertionError("no Data health item table")


def health_section(tree):
    nodes = list(walk(tree))
    start = next(i for i, n in enumerate(nodes) if n.get("attrs", {}).get("id") == "health")
    end = next((i for i in range(start + 1, len(nodes)) if nodes[i].get("tag") == "h2"), len(nodes))
    return nodes[start:end]


def session_table(tree):
    for node in health_section(tree):
        if node.get("tag") != "table":
            continue
        rows = rows_of(node)
        if rows and rows[0][0] == "Session":
            return node, rows
    raise AssertionError("no untagged session table")


def test_the_trust_strip_links_to_the_data_health_screen(tmp_path):
    page = run_page(build_site(tmp_path, _lines()))
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    links = [n for n in walk(page["tree"]) if n.get("tag") == "a" and text_of(n).startswith("Records with a complete cost")]
    assert links and links[0]["attrs"]["href"] == "#health-incomplete"
    targets = [n for n in walk(page["tree"]) if n.get("attrs", {}).get("id") == "health"]
    assert [(n["tag"], heading_text(n)) for n in targets] == [("h2", "Data Health")]
    rows = [n for n in walk(page["tree"]) if n.get("attrs", {}).get("id") == "health-incomplete"]
    assert [n["tag"] for n in rows] == ["tr"]


def test_items_are_ordered_by_spend_at_stake_with_dollars_per_basis(tmp_path):
    site = build_site(tmp_path, _lines())
    doc = doc_of(site)
    page = run_page(site, calls=[{"fn": "healthItems", "arg": None}])
    assert page["error"] is None
    rows = health_table(page["tree"])
    # "Incomplete cost" is first, before the items ordered by money at stake.
    assert rows[1][0] == "Incomplete cost"
    labels = [row[0] for row in rows[2:]]
    # Untagged holds 4.50 metered plus 1.50 api-equivalent; unknown basis holds the 0 of the
    # unknown-cost record's missing dollar, so untagged leads. A required key is not a row.
    assert labels[0] == "Untagged spend (no project)"
    assert "required" not in " ".join(labels).lower()
    assert all("project list" not in label.lower() for label in labels)
    by_label = {row[0]: row for row in rows[1:]}
    assert by_label["Untagged spend (no project)"][1:] == [
        "4", "$4.50 (incomplete)", "$1.50", "n/a"]
    assert by_label["Partial cost"][1:] == ["1", "$0.50 (incomplete)", "n/a", "n/a"]
    assert by_label["Unknown cost"] == ["Unknown cost", "1", "n/a", "n/a", "n/a"]
    assert by_label["Problem lines from loading"][1] == str(doc["health"]["counts"]["problems"])
    assert by_label["Problem lines from loading"][2:] == ["", "", ""]
    assert "Metering gaps" not in by_label
    # The page's own ordering agrees with the table.
    ordered = page["calls"][0]
    assert [item["label"] for item in ordered] == labels
    assert ordered[0]["by_basis"]["metered"]["cost_usd"] == pytest.approx(4.5)
    assert ordered[0]["by_basis"]["api-equivalent"]["cost_usd"] == pytest.approx(1.5)


def test_untagged_spend_lists_its_top_sessions_linked_to_the_drill(tmp_path):
    site = build_site(tmp_path, _lines())
    doc = doc_of(site)
    page = run_page(site)
    table, rows = session_table(page["tree"])
    assert [row[0] for row in rows[1:]] == ["sess-big", "sess-small", "sess-none"]
    assert rows[1][1:] == ["2", "$4.50 (incomplete)", "n/a", "n/a"]
    links = {text_of(n): n["attrs"]["href"] for n in walk(table) if n.get("tag") == "a"}
    index = doc["dicts"]["session"].index("sess-big")
    assert links["sess-big"] == f"#drill1;i={index}"
    assert "sess-big" not in links["sess-big"]


def _usd2(figure):
    """The page's own rendering of one spend figure: a total, so to the cent; n/a for none."""
    if not figure or figure.get("cost_usd") is None:
        return "n/a"
    text = f"${figure['cost_usd']:.2f}"
    return text + ("" if figure.get("complete", True) else " (incomplete)")


def _basis_cells(by_basis):
    held = by_basis or {}
    return [_usd2(held.get(name)) for name in ("metered", "api-equivalent", "unstated")]


def test_the_untagged_count_is_the_documents_when_the_listing_holds_ten(tmp_path):
    """More than ten untagged sessions: the count, the dollars and the listing differ.

    A page that counted the sessions it lists would show 10 here. The document
    counts every untagged row, and the listing keeps ten. The two sessions
    beyond those ten hold non-zero dollars, so a page that summed the listing
    shows fewer dollars than ``spend.untagged``.
    """
    lines = [rec(session_id=f"sess-{i:02d}", cost_usd=float(12 - i), cost_basis="metered",
                 finished_at=f"2026-10-{(i % 27) + 1:02d}T12:00:00Z",
                 emitted_at=f"2026-10-{(i % 27) + 1:02d}T12:00:01Z")
             for i in range(12)]
    lines.append(rec(cost_usd=20.0, cost_basis="metered", tags=["project:kept"],
                     finished_at="2026-10-28T12:00:00Z", emitted_at="2026-10-28T12:00:01Z"))
    site = build_site(tmp_path, lines)
    doc = doc_of(site)
    page = run_page(site)
    by_label = {row[0]: row for row in health_table(page["tree"])[1:]}
    count = doc["health"]["counts"]["rows_without_project"]
    listed = doc["health"]["untagged_sessions"]
    spend = doc["health"]["spend"]["untagged"]
    assert count == 12 and len(listed) == 10
    assert by_label["Untagged spend (no project)"][1] == "12"
    assert by_label["Untagged spend (no project)"][2:] == _basis_cells(spend)
    listed_dollars = sum(s["by_basis"]["metered"]["cost_usd"] for s in listed)
    assert spend["metered"]["cost_usd"] != pytest.approx(listed_dollars)
    assert spend["metered"]["cost_usd"] == pytest.approx(sum(range(1, 13)))
    _, rows = session_table(page["tree"])
    assert len(rows) - 1 == 10
    assert by_label["Untagged spend (no project)"][1] != str(len(rows) - 1)
    assert by_label["Untagged spend (no project)"][2] != _usd2(
        {"cost_usd": listed_dollars, "complete": True})


def test_a_record_derived_session_name_is_text_and_a_special_name_is_quoted(tmp_path):
    hostile = "<script>alert(1)</script>"
    lines = [rec(session_id=hostile, cost_usd=1.0, cost_basis="metered"),
             rec(session_id="(untagged)", cost_usd=2.0, cost_basis="metered",
                 finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z")]
    page = run_page(build_site(tmp_path, lines))
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    shown = texts(page["tree"])
    assert hostile in shown
    assert json.dumps("(untagged)") in shown
    assert not any(n.get("tag") == "script" for n in walk(page["tree"]))


def test_a_metering_gap_is_not_an_item(tmp_path):
    """The document carries no metering-gap count, and the page reads none."""
    site = build_site(tmp_path, [rec(cost_usd=1.0, cost_basis="metered")])
    page = run_page(site, calls=[{"fn": "healthItems", "arg": None}])
    labels = [row[0] for row in health_table(page["tree"])[1:]]
    assert "Metering gaps" not in labels
    source = (site / "dashboard.js").read_text(encoding="utf-8")
    assert "metering_gaps" not in source


def test_unmatched_amendment_events_are_the_counts_the_document_carries(tmp_path):
    site = build_site(tmp_path, _lines())
    page = run_page(site)
    shown = texts(page["tree"])
    assert "Unmatched Tag Events" in shown
    assert "Unmatched grade events" not in shown
    assert "Unmatched cost corrections" not in shown
    source = (site / "dashboard.js").read_text(encoding="utf-8")
    assert "unmatched_grade_events" not in source
    assert "unmatched_cost_corrections" not in source


def test_a_zero_count_reserved_key_is_absent_and_a_nonzero_one_is_present(tmp_path):
    """A reserved key with no ambiguous rows is not an item; one with rows is."""
    lines = [
        rec(cost_usd=3.0, cost_basis="metered", tags=["project:p1", "project:p2"]),
        rec(cost_usd=1.0, cost_basis="metered", tags=["task:only"],
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z"),
    ]
    site = build_site(tmp_path, lines)
    doc = doc_of(site)
    counts = doc["health"]["counts"]
    assert counts["rows_ambiguous_project"] > 0
    assert counts["rows_ambiguous_task"] == 0
    page = run_page(site, calls=[{"fn": "healthItems", "arg": None}])
    assert page["error"] is None
    labels = [row[0] for row in health_table(page["tree"])[1:]]
    assert "Ambiguous reserved key: project" in labels
    assert "Ambiguous reserved key: task" not in labels
    shown = {item["label"]: item for item in page["calls"][0]}
    assert shown["Ambiguous reserved key: project"]["count"] == counts["rows_ambiguous_project"]
    assert "Ambiguous reserved key: task" not in shown


def test_an_item_with_no_dollars_shows_its_count(tmp_path):
    site = build_site(tmp_path, [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p"]),
                                 "not json"])
    page = run_page(site)
    by_label = {row[0]: row for row in health_table(page["tree"])[1:]}
    assert by_label["Untagged spend (no project)"][1:] == ["0", "n/a", "n/a", "n/a"]
    assert by_label["Problem lines from loading"][1:] == ["1", "", "", ""]
    assert "Sessions contributing" not in texts(page["tree"])
