"""The Quality screen: cost against grade, the ungraded share, and that it ranks nobody."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    rec,
    require_node,
    run_page,
    text_of,
    unsafe_nodes,
    walk,
)
from dashboard_quality_support import (
    at,
    called,
    quality_docs,
    quality_page,
    quality_section,
    quality_tables,
)
from test_dashboard_offline import EXTERNAL, LINKING_JS

from alr_emit.amendments import build_grade
from alr_emit.dashboard import site as site_mod

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
SOURCE = (STATIC / "dashboard.js").read_text(encoding="utf-8")
CSS = (STATIC / "dashboard.css").read_text(encoding="utf-8")
START = "/* ---- the Quality screen"
END = "  var screen = null;"
HEADS = ["Grade", "Records", "Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"]


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("quality"), quality_docs(), "site", "--tz", "utc")


@pytest.fixture(scope="module")
def synthetic_site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("quality-synthetic"), quality_docs(), "site", "--tz", "utc",
                      "--include-synthetic")


def screen_code():
    return SOURCE[SOURCE.index(START):SOURCE.index(END)]


def test_cost_against_grade_is_shown_with_its_scale_and_count_per_basis(site):
    shown = quality_tables(quality_page(site)["tree"])["Cost against grade, all records"]
    assert shown == [
        HEADS,
        ["1 of 5", "1", "$0.75", "n/a", "n/a"],
        ["2 of 5", "0", "n/a", "n/a", "n/a"],
        ["3 of 5", "1", "n/a", "n/a", "n/a"],          # a graded record of unknown cost
        ["4 of 5", "1", "n/a", "$1.50", "n/a"],            # the later grade of q2 wins
        ["5 of 5", "2", "$0.31 (incomplete)", "n/a", "n/a"],  # one cost is partial
        ["Ungraded", "3", "$2.00", "$0.13", "$0.50"],
        ["(total)", "8", "$3.06 (incomplete)", "$1.63", "$0.50 (incomplete)"],
    ]


def test_a_record_with_no_grade_is_ungraded_spend_and_the_share_is_per_basis(site):
    summary = quality_tables(quality_page(site)["tree"])["Quality by project: summary"]
    rows = {r[0]: r for r in summary[1:]}
    assert summary[0] == ["Project", "Records", "Graded Records", "Ungraded Records", "Metered (USD)",
                          "Metered Ungraded Share", "API-Equivalent (USD)", "API-Equivalent Ungraded Share",
                          "Unstated Basis (USD)", "Unstated Ungraded Share"]
    assert rows["p2"][1:] == ["3", "1", "2", "$2.00", "100.0% ($2.00 of $2.00)", "n/a", "n/a",
                              "$0.50 (incomplete)", "100.0% ($0.50 of $0.50)"]
    assert rows["p1"][5] == "0.0% ($0.00 of $0.31)"
    assert rows["(total)"][5] == "65.3% ($2.00 of $3.06)"
    assert rows["(total)"][7] == "7.7% ($0.13 of $1.63)"
    assert rows["(untagged)"][1:4] == ["1", "0", "1"] and rows["(ambiguous)"][1:4] == ["1", "1", "0"]


def test_the_cost_by_grade_table_lists_each_groups_grades_with_their_counts(site):
    split = quality_tables(quality_page(site)["tree"])["Quality by agent: cost by grade"]
    assert split[0] == ["Agent", "Grade", "Records", "Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"]
    assert [r for r in split[1:] if r[0] == "agent-1"] == [
        ["agent-1", "4 of 5", "1", "n/a", "$1.50", "n/a"],
        ["agent-1", "5 of 5", "2", "$0.31 (incomplete)", "n/a", "n/a"],
        ["agent-1", "Ungraded", "1", "$2.00", "n/a", "n/a"],
    ]
    assert all(r[2] != "0" for r in split[1:]), "an empty grade is not listed"


def test_synthetic_records_follow_the_documents_own_choice(site, synthetic_site):
    left_out = quality_page(site)["tree"]
    included = quality_page(synthetic_site)["tree"]
    # the screen counts its records; synthetic records are named once, in Data health
    assert "8 record(s)." in [text_of(n) for n in walk(quality_section(left_out))]
    assert "9 record(s)." in [text_of(n) for n in walk(quality_section(included))]
    assert not [t for t in (text_of(n) for n in walk(quality_section(included))) if "ynthetic" in t]
    assert "model-z" not in {r[0] for r in quality_tables(left_out)["Quality by model: summary"]}
    assert "model-z" in {r[0] for r in quality_tables(included)["Quality by model: summary"]}


def group_order(tree, dim):
    return [r[0] for r in quality_tables(tree)[f"Quality by {dim}: summary"][1:-1]]


def test_groups_are_listed_by_cost_and_never_by_grade(site, tmp_path):
    assert group_order(quality_page(site)["tree"], "project") == ["p2", "(ambiguous)", "p1", "(untagged)"]
    assert group_order(quality_page(site)["tree"], "agent") == ["agent-1", "agent-3", "agent-2"]

    def two(cost_of_high_grade, cost_of_low_grade, name):
        docs = [
            rec(request_id="h", agent_id="agent-high", model="m", cost_usd=cost_of_high_grade,
                cost_basis="metered", **at("10-01")),
            rec(request_id="l", agent_id="agent-low", model="m", cost_usd=cost_of_low_grade,
                cost_basis="metered", **at("10-02")),
            build_grade(request_id="h", grade=5, grader="grader-a", graded_at="2026-10-20T00:00:00Z"),
            build_grade(request_id="l", grade=1, grader="grader-a", graded_at="2026-10-20T00:00:00Z"),
        ]
        return group_order(quality_page(build_site(tmp_path, docs, name, "--tz", "utc"))["tree"], "agent")

    assert two(1.0, 2.0, "dear-low") == ["agent-low", "agent-high"]     # the cheaper group has the higher grade
    assert two(2.0, 1.0, "dear-high") == ["agent-high", "agent-low"]    # and the other way round


def test_the_order_by_cost_never_adds_one_basis_to_another(tmp_path):
    docs = [
        rec(request_id="a", agent_id="agent-a", cost_usd=5.0, cost_basis="api-equivalent", **at("10-01")),
        rec(request_id="b", agent_id="agent-b", cost_usd=1.0, cost_basis="metered", **at("10-02")),
        rec(request_id="c", agent_id="agent-c", cost_usd=0.5, cost_basis="metered", **at("10-03")),
    ]
    shown = quality_page(build_site(tmp_path, docs, "bases", "--tz", "utc"))["tree"]
    # metered first (larger first), then the API-Equivalent value as the next key: 5.0 + 1.0 is never formed
    assert group_order(shown, "agent") == ["agent-b", "agent-c", "agent-a"]


def test_the_screen_ranks_nobody(site):
    section = quality_section(quality_page(site)["tree"])
    said = " ".join(heading_text(n) if n["tag"] in ("h2", "h3") else text_of(n)
                    for n in walk(section) if n.get("tag") in ("p", "th", "h2", "h3"))
    assert re.search(r"\b(best|worst|rank\w*|leaderboard|top|bottom|winner|loser|better|worse|score)\b",
                     said, re.IGNORECASE) is None
    for table in (n for n in walk(section) if n.get("tag") == "table"):
        head = [text_of(c) for c in table["children"][0]["children"]]
        assert "#" not in head and not any(h.lower().startswith(("rank", "place", "position", "mean", "average"))
                                           for h in head), head
    # nothing on the screen sorts: no control (the heading's way back to the top is the one link;
    # a two-row table's +/- and Expand all buttons open rows and sort nothing), and no table cell
    # listens for a click or a key
    opens = {("expander", "row-more"), ("expandall", "expand-all")}
    assert not [n["tag"] for n in walk(section) if n.get("tag") in ("button", "select", "input", "a")
                and n["class"] != "totop"
                and not (n["tag"] == "button" and (n["class"], n["attrs"].get("data-ctl")) in opens)]
    assert not [n for n in walk(section) if n.get("tag") in ("th", "td", "tr", "table") and n.get("listens")]
    assert "grade_mean" not in screen_code() and "sort(costOrder)" in screen_code()


def test_no_sort_in_the_screen_reads_a_grade():
    code = screen_code()
    assert re.findall(r"\.sort\((\w+)\)", code) == ["costOrder"]
    order = code[code.index("function costOrder"):code.index("function qualityView")]
    assert "grade" not in order and "BASE_KEYS" in order


def test_the_screen_reads_cost_shares_in_project_groups_only(tmp_path):
    """A project is a reserved key, split by turn shares as alr summary --by project splits it;
    agent, model and the whole-screen total read no share."""
    code = screen_code()
    assert "sh_add" not in code and "sh_take" not in code
    assert "var shares = readsShares(d[0]);" in code and "aggShares(g.all, c, row, true);" in code
    site = build_site(tmp_path, quality_docs(), "site", "--tz", "utc")
    before = called(site, "quality")

    def change(doc):
        for basis in ("metered", "api_equivalent", "unstated"):
            set_column(doc, f"sh_add_{basis}", [10**12] * doc["rows"])
    tampered(site, change)
    after = called(site, "quality")
    assert after["total"] == before["total"]
    for was, now in zip(before["dims"], after["dims"], strict=True):
        if now["id"] == "project":
            assert now["groups"] != was["groups"], "the project groups read the shares"
        else:
            assert now == was, now["id"]


def test_numbers_are_right_aligned_in_tabular_figures_and_the_labels_are_not(site):
    section = quality_section(quality_page(site)["tree"])
    seen = 0
    for table in (n for n in walk(section) if n.get("tag") == "table"):
        rows = table["children"]
        width = len(rows[0]["children"])
        numeric_from = 1 if width in (5, 10) else 2
        for row in rows:
            for i, cell in enumerate(row["children"]):
                assert (cell["class"] == "num") == (i >= numeric_from), (text_of(cell), i)
                seen += 1
    assert seen > 100
    assert re.search(r"td\.num, th\.num \{[^}]*text-align: right;[^}]*font-variant-numeric: tabular-nums;", CSS)


def test_light_and_dark_themes_come_from_the_page_and_the_screen_sets_no_colour():
    assert ":root { color-scheme: light dark; }" in CSS
    for rule in re.findall(r"^\.tablewrap[^{]*\{[^}]*\}", CSS, re.MULTILINE):
        assert not re.search(r"color|background|border|fill", rule), rule
    code = screen_code()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb|hsl|\.style\b|setAttribute\(\"style\"", code)


def test_every_table_is_reached_and_scrolled_from_the_keyboard_by_a_named_region(site):
    section = quality_section(quality_page(site)["tree"])
    wrappers = [n for n in walk(section) if n.get("tag") == "div" and n["attrs"]]
    assert len(wrappers) == 7
    names = []
    for wrapper in wrappers:
        assert wrapper["attrs"] == {"tabindex": "0", "role": "region", "aria-label": wrapper["attrs"]["aria-label"]}
        assert [c["tag"] for c in wrapper["children"]] == ["table"]
        names.append(wrapper["attrs"]["aria-label"])
    assert len(set(names)) == 7 and names[0] == "Cost against grade, all records"
    # the only stops are those regions: no other element of the screen takes focus
    assert [n["tag"] for n in walk(section) if "tag" in n and "tabindex" in n["attrs"]] == ["div"] * 7
    assert unsafe_nodes(quality_page(site)["tree"]) == []


def test_the_screen_names_no_remote_place_and_opens_no_connection():
    code = screen_code()
    assert EXTERNAL.search(code) is None
    for pattern in LINKING_JS:
        assert re.search(pattern, code) is None, pattern
    assert "createElementNS" not in code and "anchor(" not in code and "downloadCsv" not in code


def set_column(doc, name, values):
    """Make ``name`` a dense column of ``values`` (a column is in exactly one of columns and sparse)."""
    doc["sparse"].pop(name, None)
    doc["columns"][name] = values


def tampered(site, mutate):
    doc = site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))
    mutate(doc)
    (site / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")


@pytest.mark.parametrize("bad", [9, 0, -1, 2.5, "4", True, [4], {"g": 4}, 1e30])
def test_a_grade_that_is_not_a_whole_number_from_one_to_five_is_refused_and_the_rest_of_the_page_stands(tmp_path, bad):
    site = build_site(tmp_path, quality_docs(), "site", "--tz", "utc")

    def change(doc):
        set_column(doc, "grade", [bad] * doc["rows"])
    tampered(site, change)
    page = quality_page(site)
    section = quality_section(page["tree"])
    refusal = [text_of(n) for n in walk(section) if n.get("class") == "bad"]
    assert len(refusal) == 1 and refusal[0].startswith("This screen cannot be shown: column grade holds")
    assert quality_tables(page["tree"]) == {}
    assert page["overview"] is not None and page["totals"]["records"] == 8


def test_a_grade_that_is_missing_is_ungraded_only_when_it_is_null(tmp_path):
    site = build_site(tmp_path, quality_docs(), "site", "--tz", "utc")
    tampered(site, lambda doc: set_column(doc, "grade", [None] * doc["rows"]))
    shown = quality_tables(quality_page(site)["tree"])["Cost against grade, all records"]
    assert [r[1] for r in shown[1:-1]] == ["0", "0", "0", "0", "0", "8"]


def test_a_code_outside_a_dictionary_is_refused_not_guessed(tmp_path):
    site = build_site(tmp_path, quality_docs(), "site", "--tz", "utc")

    def change(doc):
        set_column(doc, "agent", [999] * doc["rows"])
    tampered(site, change)
    page = quality_page(site)
    refusal = [text_of(n) for n in walk(quality_section(page["tree"])) if n.get("class") == "bad"]
    assert len(refusal) == 1 and "not in its dictionary" in refusal[0]


def test_an_unknown_data_version_shows_no_quality_figure_and_no_build_details(tmp_path):
    site = build_site(tmp_path, quality_docs(), "site", "--tz", "utc")
    # a version this page has never known: "4" is now the known version, and would run the page
    tampered(site, lambda doc: doc.update(data_version="not-a-known-version"))
    page = run_page(site)
    assert "data_version" in page["error"]
    assert not [n for n in walk(page["tree"]) if n.get("tag") == "section"
                and heading_text(n["children"][0]) == "Quality"]
    assert not [n for n in walk(page["tree"]) if n.get("tag") == "details"]


def test_an_empty_input_shows_zero_records_and_no_group(tmp_path):
    site = build_site(tmp_path, [rec(synthetic=True)], "site", "--tz", "utc")
    shown = quality_tables(quality_page(site)["tree"])
    assert shown["Cost against grade, all records"][-1] == ["(total)", "0", "n/a", "n/a", "n/a"]
    assert shown["Quality by agent: summary"][1:] == [
        ["(total)", "0", "0", "0", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a"]]
    assert shown["Quality by agent: cost by grade"][1:] == []


def test_a_long_list_of_groups_is_cut_with_a_note_and_the_total_covers_all(tmp_path):
    docs = [rec(request_id=f"r{i}", agent_id=f"agent-{i:03d}", cost_usd=1.0, cost_basis="metered",
                **at("10-01", 10 + i % 10)) for i in range(205)]
    page = quality_page(build_site(tmp_path, docs, "site", "--tz", "utc"))
    summary = quality_tables(page["tree"])["Quality by agent: summary"]
    assert len(summary) == 1 + 200 + 1 and summary[-1][1] == "205"
    notes = [text_of(n) for n in walk(quality_section(page["tree"])) if n.get("class") == "note"]
    assert "Showing the first 200 of 205 groups, by cost; the total row covers all of them." in notes
