"""All records by grade and Cost's records booked read the turn shares, as By project does.

A session's cost is held on its own record; its graded turns hold only a share of it. The
overall By grade table and the Cost panel's "Records booked on this basis" split by those
shares, so they agree with By project on the same input. The data document is checked here
without node; the page itself runs on node (CI).
"""

from __future__ import annotations

import pytest
from dashboard_page_support import page_tables, require_node, rows_of, run_page, text_of, walk
from dashboard_quality_support import quality_tables
from dashboard_sets import record, write_jsonl
from test_dashboard_overview import COST_HEADER, panel, table_with_header

from alr_emit.amendments import build_grade
from alr_emit.dashboard import build_data, site


def _at(hour):
    return {"finished_at": f"2026-10-05T{hour:02d}:00:00Z", "emitted_at": f"2026-10-05T{hour:02d}:00:01Z"}


def session_docs():
    """One ungraded session record holding $1.00 metered, and two graded turns holding shares
    of it ($0.40 graded 5, $0.20 graded 4); the session keeps the $0.40 left. All project p."""
    def turn(rid, n, share_usd):
        return record(request_id=rid, session_id="gs-sess", tags=["project:p"], parent_request_id="gs-sess-rec",
                      parent_inclusion="cost_in_parent", turn_index=n, cost_usd=share_usd,
                      cost_basis="metered", **_at(10 + n))
    return [
        record(request_id="gs-sess-rec", session_id="gs-sess", tags=["project:p"], cost_usd=1.0,
               cost_basis="metered", **_at(9)),
        turn("gs-turn-1", 1, 0.4),
        turn("gs-turn-2", 2, 0.2),
        build_grade(request_id="gs-turn-1", grade=5, grader="grader-a", graded_at="2026-10-20T01:00:00Z"),
        build_grade(request_id="gs-turn-2", grade=4, grader="grader-a", graded_at="2026-10-20T01:00:00Z"),
    ]


def _column(doc, name):
    if name in doc["columns"]:
        return doc["columns"][name]
    spec = doc["sparse"][name]
    out = [spec["default"]] * doc["rows"]
    for at, value in zip(spec["at"], spec["values"], strict=True):
        out[at] = value
    return out


def test_the_graded_turns_hold_only_shares_of_their_sessions_cost(tmp_path):
    path = write_jsonl(tmp_path / "gs.jsonl", session_docs())
    doc = build_data([path], tz="utc")
    assert doc["rows"] == 3
    grades = _column(doc, "grade")
    own = _column(doc, "cost_metered")
    added = _column(doc, "sh_add_metered")
    booked = _column(doc, "bk_metered")
    turns = [i for i in range(3) if grades[i] is not None]
    assert sorted(grades[i] for i in turns) == [4, 5]
    assert all(own[i] is None for i in turns), "a turn holds no cost of its own"
    assert sorted(added[i] for i in turns) == [200_000_000, 400_000_000]
    assert sum(booked) == 1, "only the session's own record is booked by itself"


@pytest.fixture
def page(tmp_path):
    require_node()
    path = write_jsonl(tmp_path / "gs.jsonl", session_docs())
    out = tmp_path / "site"
    site.write_site(out, build_data([path], tz="utc"))
    shown = run_page(out)
    assert shown["error"] is None, shown["error"]
    return shown


def test_by_grade_and_by_project_agree_on_the_turn_shares(page):
    shown = quality_tables(page["tree"])
    overall = {row[0]: row[1:] for row in shown["Cost against grade, all records"][1:]}
    assert overall["5 of 5"] == ["1", "$0.40", "n/a", "n/a"]
    assert overall["4 of 5"] == ["1", "$0.20", "n/a", "n/a"]
    assert overall["Ungraded"] == ["1", "$0.40", "n/a", "n/a"]
    assert overall["(total)"] == ["3", "$1.00", "n/a", "n/a"]
    split = {row[1]: row[2:] for row in shown["Quality by project: cost by grade"][1:] if row[0] == "p"}
    for grade in ("5 of 5", "4 of 5", "Ungraded"):
        assert split[grade] == overall[grade], grade


def test_cost_counts_the_turns_holding_a_share_as_booked(page):
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    assert cost[2] == ["Records booked on this basis", "3", "0", "0", "0"]
    assert cost[1][1] == "$1.00"


TOTALS_NOTE = ("Records booked on this basis counts each record once, on its own booking only, not by turn "
               "shares, so it can differ from the same row under Cost, which also counts a turn that holds a "
               "share of its session's cost.")


def test_the_totals_row_counts_own_bookings_and_its_note_says_why_it_differs_from_cost(page, tmp_path):
    # one input: the session's own record is booked (1); its two graded turns hold shares of its cost
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    in_cost = [r for r in cost if r[0] == "Records booked on this basis"]
    booked = [r for t in page_tables(page["tree"]) for r in rows_of(t) if r[0] == "Records booked on this basis"]
    assert len(booked) == 2 and booked[0] == in_cost[0]
    totals = booked[1]
    assert in_cost[0][1] == "3" and totals[1] == "1"           # 3 with the two turn shares, 1 without
    # the difference is exactly the turns holding a share and booking nothing of their own
    doc = build_data([write_jsonl(tmp_path / "again.jsonl", session_docs())], tz="utc")
    own, added = _column(doc, "bk_metered"), _column(doc, "sh_add_metered")
    shares_only = sum(1 for b, a in zip(own, added, strict=True) if not b and a is not None)
    assert int(in_cost[0][1]) - int(totals[1]) == shares_only == 2
    # the note sits directly under the totals table
    nodes = [n for n in walk(page["tree"]) if n.get("tag") in ("table", "p", "h2")]
    at_table = next(i for i, n in enumerate(nodes) if n.get("tag") == "table"
                    and any(r[0] == "Records booked on this basis" and r[1] == "1" for r in rows_of(n)))
    assert nodes[at_table + 1]["tag"] == "p" and text_of(nodes[at_table + 1]) == TOTALS_NOTE
