"""The Sessions screen: the sessions in a period, their figures per basis, and their links to the drill-down."""

from __future__ import annotations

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
from dashboard_pivot_conformance import figures_of, labels_of, rows_in
from dashboard_session_support import (
    at,
    links_in,
    section_table,
    session_docs,
    sessions_page,
    sessions_section,
)
from dashboard_view_support import data_of

HEADERS = ["Session", "Harness", "Agent", "Model", "Records", "Turns", "Metered (USD)",
           "API-Equivalent (USD)", "Unstated Basis (USD)"]


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("sessions"), session_docs(), "site", "--tz", "utc", "--include-synthetic")


def by_session(table):
    return {row[0]: row for row in table[1:-1]}


def test_each_session_row_names_its_harness_agent_model_turns_and_cost_per_basis(site):
    table = section_table(sessions_section(sessions_page(site)["tree"]))
    assert table[0] == HEADERS
    rows = by_session(table)
    assert set(rows) == {"(none)", "sess-one", "sess-two"}
    # the synthetic record is left out by default
    assert rows["sess-one"] == ["sess-one", "cli-a, cli-b", "agent-1, agent-2", "model-a, model-b", "2", "5",
                                "$0.25", "$1.50", "n/a"]
    assert rows["sess-two"] == ["sess-two", "cli-a", "agent-3", "model-b", "2", "4", "n/a", "n/a",
                                "$0.50 (incomplete)"]
    assert rows["(none)"] == ["(none)", "cli-c", "agent-4", "(none)", "1", "n/a", "$0.13", "n/a",
                              "n/a"]


def test_the_bases_are_separate_columns_and_the_total_row_is_per_basis_too(site):
    table = section_table(sessions_section(sessions_page(site)["tree"]))
    total = table[-1]
    assert total[0] == "(total)" and total[1:4] == ["", "", ""]
    assert total[4:] == ["5", "9", "$0.38", "$1.50", "$0.50 (incomplete)"]
    assert len(HEADERS) == 9 and not any("total" in h.lower() and "usd" in h.lower() for h in HEADERS)


def test_the_synthetic_switch_adds_the_synthetic_record_and_changes_the_links(site):
    page = sessions_page(site, {"ctl": "sessions-synthetic", "check": True})
    section = sessions_section(page["tree"])
    rows = by_session(section_table(section))
    assert rows["sess-one"][4] == "3" and rows["sess-one"][6] == "$9.25"
    assert all(href.endswith(";s=1") for _, href in links_in(section))


def test_each_link_carries_the_dictionary_index_and_never_the_id_string(site):
    doc = data_of(site)
    section = sessions_section(sessions_page(site)["tree"])
    links = dict(links_in(section))
    assert set(links) == {"(none)", "sess-one", "sess-two"}
    for name, href in links.items():
        want = -1 if name == "(none)" else doc["dicts"]["session"].index(name)
        assert href == f"#drill1;i={want}", (name, href)
        assert name not in href
    assert not unsafe_nodes(sessions_page(site)["tree"])


def test_the_list_equals_the_oracle_in_a_period_and_with_a_filter(site):
    doc = data_of(site)
    page = sessions_page(site, {"ctl": "sessions-mode", "set": "custom"}, {"ctl": "sessions-from", "set": "2026-10-02"},
                         {"ctl": "sessions-to", "set": "2026-10-03"},
                         {"ctl": "sessions-filter-toggle:harness", "click": True},
                         {"ctlPrefix": "sessions-filter-opt:harness:", "nth": 0, "click": True})
    drawn = page["sessions"]["list"]
    members = rows_in(doc, "2026-10-02", "2026-10-03", False, {"harness": ["cli-a"]})
    assert members, "the check would prove nothing"
    groups = {}
    for i in members:
        groups.setdefault(labels_of(doc, "session", i)[0], []).append(i)
    assert {line["label"] for line in drawn["lines"]} == set(groups)
    for line in drawn["lines"]:
        want = figures_of(doc, groups[line["label"]])
        assert line["figures"]["records"] == want["records"]
        assert line["figures"]["tokens"] == want["tokens"]
        for basis in ("metered", "api_equivalent", "unstated"):
            assert line["figures"][basis] == want[basis], (line["label"], basis)
    assert drawn["total"]["records"] == len(members)


def test_a_long_list_is_cut_with_a_note_and_the_total_still_covers_every_session(tmp_path):
    docs = session_docs()
    docs += [rec(request_id=f"many-{i}", session_id=f"many-{i:04d}", cost_usd=0.001, cost_basis="metered",
                 **at("10-05")) for i in range(230)]
    site = build_site(tmp_path, docs, "site", "--tz", "utc")
    section = sessions_section(sessions_page(site)["tree"])
    table = section_table(section)
    assert len(table) - 2 == 200
    assert table[-1][4] == str(5 + 230)
    notes = [text_of(n) for n in walk(section) if n.get("class") == "note"
             and text_of(n).startswith("Showing the first 200")]
    assert len(notes) == 1


def test_the_page_runs_the_session_list_engine_without_drawing(site):
    page = run_page(site, None, calls=[{"fn": "sessionList", "arg": {"includeSynthetic": True}}])
    assert page["error"] is None
    made = page["calls"][0]
    assert made["records"] == 6 and len(made["lines"]) == 3


def decoded(site, raws):
    page = run_page(site, None, calls=[{"fn": "decodeDrill", "arg": raw} for raw in raws])
    assert page["error"] is None, page["error"]
    return page["calls"]


def test_the_drill_fragment_reads_an_index_in_range_and_nothing_else(site):
    size = len(data_of(site)["dicts"]["session"])
    assert size == 2
    good = ["#drill1;i=0", "drill1;i=1;s=1", "#drill1;s=1;i=-1", "#drill1;i=1"]
    assert decoded(site, good) == [{"code": 0, "includeSynthetic": False}, {"code": 1, "includeSynthetic": True},
                                   {"code": -1, "includeSynthetic": True}, {"code": 1, "includeSynthetic": False}]
    bad = ["#drill1", "#drill1;", "#drill1;i=2", "#drill1;i=-2", "#drill1;i=", "#drill1;i=x", "#drill1;i=1.5",
           "#drill1;i=0;i=1", "#drill1;i=0;s=0", "#drill1;i=0;s=1;s=1", "#drill1;i=0;d=model", "#drill1;i=0;;s=1",
           "#drill2;i=0", "#v1;i=0", "#drill1;i=1234567890", "#Drill1;i=0", "#drill1;i=0 ", "#drill1;i=0\n",
           "#drill1;i=0;=1", "#drill1;=0", "#drill1;i=%30", "#drill1;i=0;" + "s=1;" * 2000, "",
           "#drill1;i=<img src=x>", "#drill1;i=0;f=model:0"]
    assert decoded(site, bad) == [None] * len(bad)


def test_a_drill_address_does_not_disturb_the_breakdown_or_raise_its_note(site):
    base = sessions_page(site)
    page = sessions_page(site, fragment="#drill1;i=0")
    assert page["view"] == base["view"] and page["replaced"] == []
    texts = [text_of(n) for n in walk(page["tree"]) if n.get("class") == "bad" and text_of(n)]
    assert "The address fragment could not be read, so it was ignored." not in texts
