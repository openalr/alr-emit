"""The synthetic switch in the drill-down: a document built with synthetic records, drilled with it off and on.

The drill-down counts a synthetic record exactly when the Sessions list does: with the switch off
it is left out of the records and the totals (and counted as left out), with it on it is in both.
"""

from __future__ import annotations

import pytest
from dashboard_page_support import (
    build_site,
    rec,
    require_node,
    run_page,
    text_of,
    walk,
)
from dashboard_pivot_conformance import assert_matches_engine_row
from dashboard_session_support import (
    at,
    code_of_session,
    drill_section,
    engine_session_rows,
    links_in,
    section_table,
    session_docs,
    sessions_page,
    sessions_section,
)
from dashboard_view_support import data_of

FIGURES = ("metered", "api_equivalent", "unstated", "estimate")


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def synthetic_docs():
    """The list's sessions (one of them with a synthetic record), and a session whose parent is synthetic."""
    return [*session_docs(),
            rec(request_id="sp", session_id="sess-three", synthetic=True, cost_usd=2.0, cost_basis="metered",
                **at("10-05", 12, 0)),
            rec(request_id="sc", session_id="sess-three", parent_request_id="sp", parent_inclusion="separate",
                cost_usd=0.5, cost_basis="metered", **at("10-05", 12, 1))]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("synthetic"), synthetic_docs(), "site", "--tz", "utc",
                      "--include-synthetic")


@pytest.fixture(scope="module")
def doc(site):
    return data_of(site)


def drills_and_list(site, doc, synthetic):
    codes = [-1, *range(len(doc["dicts"]["session"]))]
    page = run_page(site, None, calls=[{"fn": "sessionList", "arg": {"includeSynthetic": synthetic}},
                                       *({"fn": "drill", "arg": {"code": c, "includeSynthetic": synthetic}}
                                         for c in codes)])
    assert page["error"] is None, page["error"]
    listed, *drills = page["calls"]
    return listed, dict(zip(codes, drills, strict=True))


@pytest.mark.parametrize("synthetic", [False, True], ids=["switch-off", "switch-on"])
def test_the_drill_follows_the_synthetic_switch_exactly_as_the_list_does(site, doc, synthetic):
    listed, drills = drills_and_list(site, doc, synthetic)
    assert {line["code"] for line in listed["lines"]} == {c for c, d in drills.items() if d["records"]}
    for line in listed["lines"]:
        d = drills[line["code"]]
        at_ = (line["label"], synthetic)
        assert d["includeSynthetic"] is synthetic, at_
        assert d["records"] == line["figures"]["records"] == len(d["entries"]), at_
        assert d["total"]["tokens"] == line["figures"]["tokens"], at_
        for basis in FIGURES:
            assert d["total"][basis] == line["figures"][basis], (*at_, basis)
    assert sum(d["synthetic_left_out"] for d in drills.values()) == listed["synthetic_left_out"]
    assert listed["synthetic_left_out"] == (0 if synthetic else 2)


@pytest.mark.parametrize("synthetic", [False, True], ids=["switch-off", "switch-on"])
def test_the_drill_totals_equal_the_engines_with_and_without_synthetic_records(site, doc, synthetic):
    engine = engine_session_rows([site.parent / "site.jsonl"], synthetic)
    _, drills = drills_and_list(site, doc, synthetic)
    for c, d in drills.items():
        key = None if c == -1 else doc["dicts"]["session"][c]
        if not d["records"]:
            assert key not in engine, key
            continue
        assert_matches_engine_row(d["total"], engine[key], (key, synthetic))
        assert d["records"] == engine[key]["records"], (key, synthetic)


def test_a_session_with_a_synthetic_record_is_drilled_without_it_and_with_it(site, doc):
    one = code_of_session(doc, "sess-one")
    off, on = drills_and_list(site, doc, False)[1][one], drills_and_list(site, doc, True)[1][one]
    assert (off["records"], off["synthetic_left_out"], off["total"]["metered"]) == (2, 1, "250000000")
    assert (on["records"], on["synthetic_left_out"], on["total"]["metered"]) == (3, 0, "9250000000")
    assert off["total"]["api_equivalent"] == on["total"]["api_equivalent"] == "1500000000"


def test_the_list_links_open_the_drill_with_the_lists_switch(site, doc):
    one = code_of_session(doc, "sess-one")
    for check, suffix, records, metered, said in ((False, "", "2", "$0.2500", "left out"),
                                                  (True, ";s=1", "3", "$9.2500", "included")):
        listing = sessions_page(site, {"ctl": "sessions-synthetic", "check": check})
        href = dict(links_in(sessions_section(listing["tree"])))["sess-one"]
        assert href == f"#drill1;i={one}{suffix}"
        page = sessions_page(site, fragment=href)
        table = section_table(drill_section(page["tree"]))
        assert len(table) - 2 == int(records) and table[-1][12] == metered, check
        assert page["drill"]["viewCsv"].split("\r\n")[0].split(",")[1] == f"Synthetic records: {said}"
        notes = [text_of(n) for n in walk(drill_section(page["tree"])) if n.get("class") == "note"]
        left = "(1 synthetic record(s) left out)"
        assert any(left in n for n in notes) is (not check)


def test_a_parent_the_switch_hides_is_named_as_a_synthetic_record_left_out(site, doc):
    three = code_of_session(doc, "sess-three")
    off, on = drills_and_list(site, doc, False)[1][three], drills_and_list(site, doc, True)[1][three]
    [child] = off["entries"]
    assert (child["parent"], child["depth"], child["parent_row"]) == ("synthetic-left-out", 0, None)
    assert off["total"]["metered"] == "500000000" and off["synthetic_left_out"] == 1
    parent, child_on = on["entries"]
    assert (child_on["parent"], child_on["depth"], child_on["parent_row"]) == ("in-session", 1, parent["row"])
    assert on["total"]["metered"] == "2500000000"
    for suffix, under in (("", "parent is synthetic, left out"), (";s=1", str(parent["row"]))):
        page = sessions_page(site, fragment=f"#drill1;i={three}{suffix}")
        table = section_table(drill_section(page["tree"]))
        assert table[0][2] == "Under Row" and [row[2] for row in table[1:-1]][-1] == under
        assert not any("another session" in cell for row in table for cell in row)
