"""Each basis in its own drawn cell: sessions with one basis only, with none stated, and with all three.

The engine's figures are checked elsewhere; these tests read the cells the page draws, in the
Sessions list and in the drill-down, so a cell that shows another basis's figure is caught.
"""

from __future__ import annotations

import pytest
from dashboard_page_support import build_site, rec, require_node
from dashboard_session_support import (
    at,
    code_of_session,
    drill_section,
    section_table,
    sessions_page,
    sessions_section,
)
from dashboard_view_support import data_of

NO = "n/a"


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def basis_docs():
    return [
        rec(request_id="api-a", session_id="api-only", cost_usd=0.75, cost_basis="api-equivalent", **at("10-01", 12, 0)),
        rec(request_id="api-b", session_id="api-only", cost_usd=0.25, cost_basis="api-equivalent", **at("10-01", 12, 1)),
        rec(request_id="met-a", session_id="metered-only", cost_usd=0.375, cost_basis="metered", **at("10-01", 12, 2)),
        rec(request_id="uns-a", session_id="unstated-only", cost_usd=0.5, **at("10-01", 12, 3)),
        rec(request_id="mix-a", session_id="mixed", cost_usd=0.25, cost_basis="metered", **at("10-01", 12, 4)),
        rec(request_id="mix-b", session_id="mixed", cost_usd=1.5, cost_basis="api-equivalent", **at("10-01", 12, 5)),
        rec(request_id="mix-c", session_id="mixed", cost_usd=0.125, **at("10-01", 12, 6)),
    ]


# session -> (records, metered, API-Equivalent, unstated), as each cell is drawn
WANT = {
    "api-only": ("2", NO, "$1.0000", NO),
    "metered-only": ("1", "$0.3750", NO, NO),
    "unstated-only": ("1", NO, NO, "$0.5000"),
    "mixed": ("3", "$0.2500", "$1.5000", "$0.1250"),
}

# the Sessions list shows each session's totals to the cent (the drill-down, per record, keeps four)
LIST_WANT = {
    "api-only": ("2", NO, "$1.00", NO),
    "metered-only": ("1", "$0.38", NO, NO),
    "unstated-only": ("1", NO, NO, "$0.50"),
    "mixed": ("3", "$0.25", "$1.50", "$0.13"),
}

# each record's own cells in the drill-down: (metered, API-Equivalent, unstated)
RECORD_CELLS = {
    "api-only": [(NO, "$0.7500", NO), (NO, "$0.2500", NO)],
    "metered-only": [("$0.3750", NO, NO)],
    "unstated-only": [(NO, NO, "$0.5000")],
    "mixed": [("$0.2500", NO, NO), (NO, "$1.5000", NO), (NO, NO, "$0.1250")],
}


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("bases"), basis_docs(), "site", "--tz", "utc")


def test_the_list_draws_each_basis_in_its_own_cell_and_nothing_in_the_others(site):
    table = section_table(sessions_section(sessions_page(site)["tree"]))
    assert table[0][4:] == ["Records", "Turns", "Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"]
    rows = {row[0]: row for row in table[1:-1]}
    assert set(rows) == set(LIST_WANT)
    for name, (records, metered, api, unstated) in LIST_WANT.items():
        assert rows[name][4] == records, name
        assert rows[name][6:9] == [metered, api, unstated], name
    assert table[-1][0] == "(total)"
    assert table[-1][4] == "7" and table[-1][6:9] == ["$0.63", "$2.50", "$0.63"]


@pytest.mark.parametrize("name", sorted(WANT))
def test_the_drill_draws_each_basis_in_its_own_cell_for_each_record_and_the_total(site, name):
    doc = data_of(site)
    page = sessions_page(site, fragment=f"#drill1;i={code_of_session(doc, name)}")
    table = section_table(drill_section(page["tree"]))
    assert table[0][12:15] == ["Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"]
    assert [tuple(row[12:15]) for row in table[1:-1]] == RECORD_CELLS[name]
    records, metered, api, unstated = WANT[name]
    assert table[-1][0] == "(total)" and table[-1][12:15] == [metered, api, unstated]
    assert page["drill"]["drill"]["records"] == int(records)
