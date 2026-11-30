"""The session drill-down: turns in order, subagents nested under their parent, nothing counted twice."""

from __future__ import annotations

from pathlib import Path

import pytest
from dashboard_page_support import (
    build_site,
    rec,
    require_node,
    run_page,
    text_of,
    unsafe_nodes,
    walk,
)
from dashboard_session_support import (
    at,
    code_of_session,
    drill_docs,
    drill_section,
    row_at,
    section_table,
    sessions_page,
)
from dashboard_view_support import data_of


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("drill"), drill_docs(), "site", "--tz", "utc")


@pytest.fixture(scope="module")
def doc(site):
    return data_of(site)


def drilled(site, doc, name, synthetic=False):
    code = code_of_session(doc, name)
    page = run_page(site, None, calls=[{"fn": "drill", "arg": {"code": code, "includeSynthetic": synthetic}}])
    assert page["error"] is None, page["error"]
    return page["calls"][0]


def test_turns_are_in_turn_index_order_and_children_follow_their_parent(site, doc):
    d = drilled(site, doc, "run-1")
    rows = {name: row_at(doc, "10-01", 12, minute) for name, minute in
            [("p", 0), ("t2", 10), ("t1", 11), ("t0", 12), ("sub-a", 13), ("sub-b", 14), ("orphan", 15), ("elsewhere", 16)]}
    names = {v: k for k, v in rows.items()}
    order = [(names[e["row"]], e["depth"]) for e in d["entries"]]
    # first level: by turn index (those without one last, in the engine's order); each record's children under it
    assert order == [("p", 0), ("t0", 1), ("t1", 1), ("sub-a", 2), ("t2", 1), ("sub-b", 2), ("orphan", 0), ("elsewhere", 0)]


def test_each_turn_shows_its_tokens_outcome_tags_and_cost_per_basis(site, doc):
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, 'run-1')}")
    table = section_table(drill_section(page["tree"]))
    head = table[0]
    assert head[:7] == ["Row", "Turn Index", "Under Row", "Parent Inclusion", "Outcome", "Tags", "Note"]
    by_turn = {row[1]: row for row in table[1:-1] if row[1] != "none"}
    assert set(by_turn) == {"1", "2", "3"}
    t2 = by_turn["3"]
    assert t2[4] == "interrupted" and t2[5] == "project:p1, step:two"
    assert t2[7:12] == ["200", "40", "0", "0", "0"]
    one = by_turn["2"]
    assert one[5] == "step:one" and one[7:12] == ["100", "20", "50", "0", "0"]
    # the subagent beneath the second turn books its own metered cost; tokens show its reasoning as part of output
    sub = next(r for r in table[1:-1] if r[0].startswith("↳ ↳") and r[7] == "7")
    assert sub[8] == "3" and sub[11] == "2" and sub[12] == "$0.5000" and sub[3] == "separate"
    assert sub[2] == str(row_at(doc, "10-01", 12, 10))


def test_a_cost_in_parent_turn_and_an_included_child_show_their_inclusion_and_are_never_added_again(site, doc):
    d = drilled(site, doc, "run-1")
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, 'run-1')}")
    table = section_table(drill_section(page["tree"]))
    body = {int(row[0].split()[-1]): row for row in table[1:-1]}
    cost_in = body[row_at(doc, "10-01", 12, 11)]
    assert cost_in[3] == "cost_in_parent" and cost_in[12:15] == ["in parent's figure"] * 3
    included = body[row_at(doc, "10-01", 12, 13)]
    assert included[3] == "included_in_parent" and included[7:] == ["included in parent"] * 9
    assert included[6] == "tokens and cost are the parent's"
    # the session total is the parent's 3.0 and the separate records' figures: the child's 0.3 is not in it
    assert d["total"]["metered"] == str(3_000_000_000 + 500_000_000 + 62_500_000 + 125_000_000)
    assert d["total"]["api_equivalent"] is None
    assert table[-1][0] == "(total)" and table[-1][12] == "$3.6875"
    assert [e["figures"]["metered"] for e in d["entries"] if e["verdict"] == "included"] == [None]


def test_the_entries_add_up_to_the_session_total(site, doc):
    for name in ("run-1", "run-2", "run-3"):
        d = drilled(site, doc, name)
        for basis in ("metered", "api_equivalent", "unstated"):
            parts = [int(e["figures"][basis]) for e in d["entries"] if e["figures"][basis] is not None]
            assert sum(parts) == (int(d["total"][basis]) if d["total"][basis] is not None else 0), (name, basis)
        assert d["records"] == len(d["entries"]) == d["total"]["records"]


def test_parents_outside_the_session_or_the_input_are_named_and_loops_are_listed_once(site, doc):
    d = drilled(site, doc, "run-1")
    by = {e["row"]: e for e in d["entries"]}
    assert by[row_at(doc, "10-01", 12, 15)]["parent"] == "not-in-input"
    assert by[row_at(doc, "10-01", 12, 16)]["parent"] == "other-session"
    loop = drilled(site, doc, "run-3")
    assert len(loop["entries"]) == 3 and loop["looped"] >= 2
    assert {e["row"] for e in loop["entries"]} == {row_at(doc, "10-01", 12, m) for m in (30, 31, 32)}


def test_the_page_says_what_version_1_does_not_carry_for_turn_indexes(site, doc):
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, 'run-1')}")
    notes = [text_of(n) for n in walk(drill_section(page["tree"])) if n.get("class") == "note"]
    assert any(n.startswith("Turn index space: data version 1 does not carry it") for n in notes)
    assert not unsafe_nodes(page["tree"])


def test_the_address_chooses_the_session_and_a_changed_address_redraws_it(site, doc):
    run1, run2 = code_of_session(doc, "run-1"), code_of_session(doc, "run-2")
    page = sessions_page(site, {"hash": f"#drill1;i={run2}"}, {"hash": f"#drill1;i={run1}"},
                         fragment=f"#drill1;i={run1}")
    first, second = page["steps"]
    assert first["drill"]["drill"]["label"] == "run-2" and second["drill"]["drill"]["label"] == "run-1"
    assert page["drill"]["drill"]["records"] == 8


def test_without_an_address_no_session_is_drawn_and_a_bad_address_is_named_and_ignored(site):
    page = sessions_page(site)
    assert page["drill"] is None
    assert any("Choose a session in the Sessions table above to see its turns here." == text_of(n)
               for n in walk(drill_section(page["tree"])))
    bad = sessions_page(site, fragment="#drill1;i=999")
    assert bad["drill"] is None
    assert [text_of(n) for n in walk(drill_section(bad["tree"])) if n.get("class") == "bad"] == [
        "The address fragment could not be read, so it was ignored."]


def test_the_session_with_no_name_is_reached_by_index_minus_one(tmp_path):
    docs = [rec(request_id="n1", cost_usd=0.5, cost_basis="metered", **at("10-01")),
            rec(request_id="n2", session_id="named", cost_usd=1.0, cost_basis="metered", **at("10-01", 13))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc")
    page = sessions_page(site, fragment="#drill1;i=-1")
    d = page["drill"]["drill"]
    assert d["label"] == "(none)" and d["records"] == 1 and d["total"]["metered"] == "500000000"


def test_a_superseded_record_is_never_counted_and_the_page_says_the_lineage_is_not_carried(tmp_path):
    first = rec(request_id="again", session_id="redo", cost_usd=None, tokens={}, model="placeholder",
                **at("10-01", 12, 0))
    docs = [first,
            rec(request_id="again", session_id="redo", supersedes=first["alr_id"], cost_usd=2.0,
                cost_basis="api-equivalent", **at("10-01", 12, 5)),
            rec(request_id="plain", session_id="redo", cost_usd=1.0, cost_basis="metered", **at("10-01", 12, 6))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc")
    doc = data_of(site)
    d = drilled(site, doc, "redo")
    assert d["records"] == 2 and d["total"]["metered"] == "1000000000" and d["total"]["api_equivalent"] == "2000000000"
    assert doc["health"]["counts"]["records_superseded"] == 1
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, 'redo')}")
    notes = [text_of(n) for n in walk(drill_section(page["tree"])) if n.get("class") == "note"]
    said = [n for n in notes if n.startswith("Restated records: ")]
    want = ("Restated records: data version 1 does not carry which record superseded which, so "
            "\"restated from\" cannot be shown; a superseded record is never counted "
            "(1 record(s) in the input were superseded).")
    assert said == [want]
    shown = section_table(drill_section(page["tree"]))
    assert len(shown) == 2 + 2 and "restated from" not in " ".join(" ".join(r) for r in shown)


def test_the_data_contract_names_the_lineage_as_not_in_version_1():
    text = (Path(__file__).resolve().parent.parent / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(
        encoding="utf-8")
    assert "superseded-record lineage" in text.split("## Not in version 1")[1]


def test_gaps_are_not_invented_where_version_1_carries_no_session_events(site, doc):
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, 'run-1')}")
    notes = [text_of(n) for n in walk(drill_section(page["tree"])) if n.get("class") == "note"]
    want = "Metering gaps: not available yet; this version can't tell whether any usage went unrecorded."
    assert notes.count(want) == 1
    text = " ".join(" ".join(r) for r in section_table(drill_section(page["tree"])))
    assert "unmetered" not in text and not any("unmetered" in n for n in notes)
    assert "session_events" in doc["health"] and "metering gaps are not reported" in doc["health"]["session_events"]
    contract = (Path(__file__).resolve().parent.parent / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(
        encoding="utf-8")
    assert "session events" in contract.split("## Not in version 1")[1]


def test_a_partial_figure_is_marked_as_a_lower_bound_in_the_session_and_its_total(tmp_path):
    docs = [rec(request_id="whole", session_id="cut", cost_usd=1.0, cost_basis="metered", **at("10-01", 12, 0)),
            rec(request_id="cut-short", session_id="cut", cost_usd=0.5, cost_basis="metered", cost_is_partial=True,
                outcome="interrupted", **at("10-01", 12, 1))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc")
    doc = data_of(site)
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, 'cut')}")
    table = section_table(drill_section(page["tree"]))
    assert table[-1][12] == "$1.5000 (incomplete)"
    partial = next(r for r in table[1:-1] if r[4] == "interrupted")
    assert partial[12] == "$0.5000 (incomplete)" and "cost is partial" in partial[6]
    first_line = page["drill"]["viewCsv"].split("\r\n")[0]
    assert "Metering gaps: not carried by data version 1" in first_line
