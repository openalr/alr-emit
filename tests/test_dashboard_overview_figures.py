"""The Overview's headline figures, its per-day trend and its trust strip."""

from __future__ import annotations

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
    ZONES,
)
from dashboard_pivot_conformance import nano
from test_dashboard_overview import (
    COST_HEADER,
    at,
    corpus,
    panel,
    site_for,
    table_with_header,
)

from alr_emit.dashboard import site as site_mod

SVG = "http" + "://www.w3.org/2000/svg"


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def doc_of(site_dir):
    return site_mod.read_data_js((site_dir / "data.js").read_text())


# ---- 3. headline figures

def test_headline_figures_name_each_basis_the_unknown_count_and_the_tokens(tmp_path):
    page = run_page(site_for(tmp_path))
    rows = dict(table_with_header(panel(page["tree"], "Headline Figures"), ["", "Figure"])[1:])
    assert rows["Metered cost"] == "$5.50"
    assert rows["API-Equivalent value"] == "$4.50"
    assert rows["Records with unknown cost"] == "1"
    book = doc_of(tmp_path / "site")["header"]["price_book"]
    assert rows["Estimate priced from"].startswith(f"{book['format']} as of {book['as_of']}, sha256 ")
    assert rows["Estimate priced from"].endswith(" (list price, not a bill)")
    assert rows["Tokens: input"] == "8,000" and rows["Tokens: output"] == "1,600"


def test_reasoning_is_a_breakdown_of_output_and_is_never_added_to_it(tmp_path):
    docs = [rec(tokens={"input": 100, "output": 40, "reasoning": 15, "cache_read": 7, "cache_write": 3},
                cost_usd=1.0, cost_basis="metered", **at("10-01")),
            rec(tokens={"input": 10, "output": 60, "reasoning": 5}, cost_usd=1.0, cost_basis="metered",
                **at("10-02"))]
    page = run_page(site_for(tmp_path, docs))
    labelled = table_with_header(panel(page["tree"], "Headline Figures"), ["", "Figure"])[1:]
    order = [r[0] for r in labelled]
    out = order.index("Tokens: output")
    assert order[out + 1] == "  of which reasoning (part of output, not added)"
    assert dict(labelled)["Tokens: output"] == "100"
    assert dict(labelled)["  of which reasoning (part of output, not added)"] == "20"
    assert "120" not in {r[1] for r in labelled}
    assert page["overview"]["totals"]["tokens"]["output"] == 100


def test_records_with_unknown_cost_are_counted_and_an_unpriceable_estimate_says_no_figure(tmp_path):
    page = run_page(site_for(tmp_path, [rec(cost_usd=None, **at("10-01")), rec(cost_usd=None, **at("10-02"))]))
    rows = dict(table_with_header(panel(page["tree"], "Headline Figures"), ["", "Figure"])[1:])
    assert rows["Records with unknown cost"] == "2"
    assert rows["Estimate for them (list price, not a bill)"] == "n/a"      # no model in the book
    assert rows["Records the price book cannot price"] == "2"
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    assert cost[1][1:] == ["n/a"] * 4


# ---- 4. the trend

def charts(tree):
    """The trend charts: the svg elements the page marks as an image (role="img"), each named by its
    aria-label. An icon svg (the light/dark button's) carries no role and is not a chart."""
    return [n for n in walk(tree) if n.get("tag") == "svg" and n["attrs"].get("role") == "img"]


def test_the_chart_finder_takes_the_marked_charts_and_not_the_theme_icon(tmp_path):
    page = run_page(site_for(tmp_path))
    svgs = [n for n in walk(page["tree"]) if n.get("tag") == "svg"]
    found = charts(page["tree"])
    assert len(found) == 2 and all("aria-label" in c["attrs"] for c in found)
    icons = [n for n in svgs if n not in found]
    assert len(icons) == 1 and icons[0]["attrs"]["aria-hidden"] == "true" and "role" not in icons[0]["attrs"]


def test_the_trend_is_two_charts_one_per_basis_never_one_stacked_series(tmp_path):
    page = run_page(site_for(tmp_path))
    found = charts(page["tree"])
    assert [c["attrs"]["aria-label"] for c in found] == ["Metered Cost Per Day", "API-Equivalent Value Per Day"]
    assert all(c["ns"] == SVG for c in walk(page["tree"]) if c.get("tag") in ("svg", "rect", "line", "text"))
    assert unsafe_nodes(page["tree"]) == []
    trend = page["overview"]["trend"]
    assert trend["days"] == ["2026-09-28", "2026-09-30", "2026-10-01", "2026-10-02", "2026-10-05",
                             "2026-10-20", "2026-11-02"]
    assert trend["metered"] == [0.25, None, 0.5, None, 0.75, None, 4.0]
    assert trend["api_equivalent"] == [None, 1.5, None, None, None, 3.0, None]
    assert set(trend) == {"days", "metered", "api_equivalent", "money"}   # no total series, no unstated one
    assert set(trend["money"]) == {"metered", "api_equivalent"}
    assert [m["nano"] for m in trend["money"]["metered"]] == [
        "250000000", None, "500000000", None, "750000000", None, "4000000000"]
    bars = [[n for n in walk(c) if n.get("tag") == "rect"] for c in found]
    assert [len(b) for b in bars] == [4, 2]                            # a bar per day with a figure
    assert all(r["class"] == "" and r["attrs"]["class"] == "bar-metered" for r in bars[0])
    assert all(r["attrs"]["class"] == "bar-api" for r in bars[1])


def test_bar_heights_are_proportional_and_every_bar_names_its_day_and_figure(tmp_path):
    page = run_page(site_for(tmp_path))
    metered = charts(page["tree"])[0]
    bars = [n for n in walk(metered) if n.get("tag") == "rect"]
    heights = [float(b["attrs"]["height"]) for b in bars]
    assert heights[-1] == max(heights)
    assert heights[0] == pytest.approx(heights[-1] * 0.25 / 4.0, abs=0.01)
    titles = [text_of(t) for b in bars for t in b["children"]]
    assert titles == ["2026-09-28: $0.25", "2026-10-01: $0.50", "2026-10-05: $0.75", "2026-11-02: $4.00"]
    labels = [text_of(n) for n in walk(metered) if n.get("tag") == "text"]
    assert labels == ["$4.00", "$0", "2026-09-28", "2026-11-02"]


def test_the_trend_follows_the_period_and_says_so_when_a_basis_has_no_figure(tmp_path):
    page = run_page(site_for(tmp_path), {"mode": "day", "anchor": "2026-09-28"})
    assert page["overview"]["trend"]["days"] == ["2026-09-28"]
    assert len(charts(page["tree"])) == 1
    assert "Nothing to chart: no record in this period has this kind of cost." in texts(page["tree"])


def chart_box(tree, title):
    """The trend box for one basis, found by its heading, whether or not it holds a chart."""
    return next(n for n in walk(tree) if n.get("tag") == "div" and n["class"] == "chart"
                and heading_text(n["children"][0]) == title)


BIG = 5_000_000.0           # one cost above the largest whole nano-dollar figure added exactly


def big(day, hour=12, cost=BIG):
    return rec(cost_usd=cost, cost_basis="metered", tags=["project:p1"], **at(day, hour))


@pytest.mark.parametrize("zone", list(ZONES))
@pytest.mark.parametrize(("docs", "period", "refused"), [
    ([big("10-01"), big("10-02", cost=1.0)], {"mode": "day", "anchor": "2026-10-01"}, 1),
    ([big("10-01"), big("10-01", 13, cost=1.0)], None, 1),
    ([big("10-01"), big("10-02")], None, 2),
], ids=["a one-day period on the refused day", "every record on one day", "every day refused"])
def test_a_trend_whose_every_day_is_refused_says_so_and_counts_the_days(tmp_path, zone, docs, period, refused):
    """Never "no figure" for a basis that has costs: they cannot be added exactly, and the days are counted."""
    page = run_page(site_for(tmp_path, docs), period, ZONES[zone][0])
    assert page["error"] is None
    box = chart_box(page["tree"], "Metered Cost Per Day")
    notes = texts(box)
    assert "Nothing to chart: no record in this period has this kind of cost." not in notes
    assert f"{refused} day(s) have no bar: their cost cannot be added exactly." in notes
    assert not any("The figure for this basis" in note for note in notes)     # same sentence shape as the mixed case
    assert charts(box) == []
    assert [m["not_exact"] > 0 for m in page["overview"]["trend"]["money"]["metered"]] == [True] * refused
    api = texts(chart_box(page["tree"], "API-Equivalent Value Per Day"))
    assert "Nothing to chart: no record in this period has this kind of cost." in api        # a basis with no cost at all still says so


@pytest.mark.parametrize("zone", list(ZONES))
def test_a_trend_with_one_exact_day_and_one_refused_day_draws_one_bar_and_counts_the_other(tmp_path, zone):
    page = run_page(site_for(tmp_path, [big("10-01"), big("10-02", cost=1.0)]), None, ZONES[zone][0])
    assert page["error"] is None
    box = chart_box(page["tree"], "Metered Cost Per Day")
    notes = texts(box)
    assert "1 day(s) have no bar: their cost cannot be added exactly." in notes
    assert "Nothing to chart: no record in this period has this kind of cost." not in notes
    bars = [n for n in walk(box) if n.get("tag") == "rect"]
    assert [text_of(t) for b in bars for t in b["children"]] == ["2026-10-02: $1.00"]


# ---- 5. the trust strip

# The gaps line: plain text that says what this version can tell, never a link.
GAPS = "Usage gaps: this version does not check for them yet"


def trust_items(tree):
    section = panel(tree, "Trust")
    return [li for li in walk(section) if li.get("tag") == "li"]


def test_the_trust_strip_has_its_figures_each_linking_to_the_health_section(tmp_path):
    page = run_page(site_for(tmp_path, [*corpus(), "{not json"]))
    items = trust_items(page["tree"])
    assert [text_of(i) for i in items] == [
        "Records with a complete cost: 6 of 8 (75.0%)",          # one partial, one unknown
        "Records tagged with a project: 7 of 8 (87.5%)",
        "Metered cost tagged with a project: $5.50 of $5.50 (100.0%)",
        "API-Equivalent value tagged with a project: $4.50 of $4.50 (100.0%)",
        GAPS,
        "Records file: 1 problem line(s) from loading (whole input)",
    ]
    wanted = ["health-incomplete", "health-untagged", "health-untagged", "health-untagged", None, "health-problems"]
    for item, target in zip(items, wanted):
        link = item["children"][0]
        if target is None:
            assert "tag" not in link            # the gaps line is text, not a link
            continue
        assert link["tag"] == "a" and link["attrs"] == {"href": "#" + target}
        assert [n["tag"] for n in walk(page["tree"]) if n.get("attrs", {}).get("id") == target] == ["tr"]
    targets = [n for n in walk(page["tree"]) if n.get("attrs", {}).get("id") == "health"]
    assert [(n["tag"], heading_text(n)) for n in targets] == [("h2", "Data Health")]


def test_the_trust_strip_follows_the_period_except_for_problems(tmp_path):
    page = run_page(site_for(tmp_path, [*corpus(), "{not json"]), {"mode": "day", "anchor": "2026-10-01"})
    assert [text_of(i) for i in trust_items(page["tree"])] == [
        "Records with a complete cost: 0 of 2 (0.0%)",           # the day's partial and its unknown
        "Records tagged with a project: 2 of 2 (100.0%)",
        "Metered cost tagged with a project: $0.50 of $0.50 (100.0%)",
        "API-Equivalent value tagged with a project: n/a",
        GAPS,
        "Records file: 1 problem line(s) from loading (whole input)",
    ]


def test_the_untagged_spend_share_is_one_share_per_basis_never_summed(tmp_path):
    docs = [rec(cost_usd=3.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(cost_usd=1.0, cost_basis="metered", **at("10-01", 13)),
            rec(cost_usd=2.0, cost_basis="api-equivalent", tags=["project:p1"], **at("10-02")),
            rec(cost_usd=6.0, cost_basis="api-equivalent", **at("10-02", 13)),
            rec(cost_usd=5.0, tags=["docs"], **at("10-03"))]                  # unstated basis, no project
    page = run_page(site_for(tmp_path, docs))
    shown = [text_of(i) for i in trust_items(page["tree"])]
    assert "Records tagged with a project: 2 of 5 (40.0%)" in shown
    assert "Metered cost tagged with a project: $3.00 of $4.00 (75.0%)" in shown
    assert "API-Equivalent value tagged with a project: $2.00 of $8.00 (25.0%)" in shown
    summed = ("41.7%", "$5.00", "$12.00", "58.3%", "$7.00", "$17.00")    # any two bases added
    assert not any(s in t for t in shown for s in summed)
    spend = page["overview"]["trust"]["untagged_spend"]
    def money(nano, usd):
        return {"nano": nano, "not_exact": 0, "usd": usd}
    assert spend == {
        "metered": {"untagged": 1.0, "of": 4.0, "untagged_money": money("1000000000", 1.0),
                    "of_money": money("4000000000", 4.0)},
        "api_equivalent": {"untagged": 6.0, "of": 8.0, "untagged_money": money("6000000000", 6.0),
                           "of_money": money("8000000000", 8.0)}}


def test_an_untagged_spend_share_with_nothing_to_divide_says_no_figure(tmp_path):
    page = run_page(site_for(tmp_path, [rec(cost_usd=None, **at("10-01"))]))
    shown = [text_of(i) for i in trust_items(page["tree"])]
    assert "Metered cost tagged with a project: n/a" in shown
    assert "API-Equivalent value tagged with a project: n/a" in shown


def test_a_basis_whose_records_all_cost_nothing_has_no_untagged_share(tmp_path):
    """A known figure of zero is a denominator of zero: no figure, never 0%, NaN or Infinity."""
    docs = [rec(cost_usd=0.0, cost_basis="metered", **at("10-01")),
            rec(cost_usd=0.0, cost_basis="metered", tags=["project:p1"], **at("10-02")),
            rec(cost_usd=0.0, cost_basis="api-equivalent", **at("10-02", 13))]
    page = run_page(site_for(tmp_path, docs))
    shown = [text_of(i) for i in trust_items(page["tree"])]
    assert "Metered cost tagged with a project: n/a" in shown
    assert "API-Equivalent value tagged with a project: n/a" in shown
    spend = page["overview"]["trust"]["untagged_spend"]
    assert spend["metered"]["of"] == 0 and spend["api_equivalent"]["of"] == 0
    everything = " ".join(texts(page["tree"]))
    assert not any(bad in everything for bad in ("NaN", "Infinity", "undefined"))
    spend_lines = [t for t in shown if t.startswith(("Metered cost tagged", "API-Equivalent value tagged"))]
    assert len(spend_lines) == 2 and not any("%" in t for t in spend_lines)


def test_a_record_of_unknown_cost_is_not_counted_as_complete(tmp_path):
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(cost_usd=2.0, cost_basis="metered", tags=["project:p1"], **at("10-02")),
            rec(cost_usd=None, tags=["project:p1"], **at("10-03"))]
    page = run_page(site_for(tmp_path, docs))
    assert text_of(trust_items(page["tree"])[0]) == "Records with a complete cost: 2 of 3 (66.7%)"


def test_a_record_both_partial_and_of_unknown_cost_is_subtracted_once(tmp_path):
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(cost_usd=None, tags=["project:p1"], cost_is_partial=True, **at("10-02")),
            rec(cost_usd=0.5, cost_basis="metered", tags=["project:p1"], cost_is_partial=True, **at("10-03")),
            rec(cost_usd=None, tags=["project:p1"], **at("10-04"))]
    page = run_page(site_for(tmp_path, docs))
    trust = page["overview"]["trust"]
    assert (trust["partial_records"], trust["incomplete_records"]) == (2, 3)
    assert text_of(trust_items(page["tree"])[0]) == "Records with a complete cost: 1 of 4 (25.0%)"


def test_a_child_whose_cost_is_in_a_parent_outside_the_input_is_not_complete(tmp_path):
    """A cost_in_parent child whose parent is not in the input: its own cost is not known. Priced, it
    is estimated in place of the parent (for_parent); with no rate, it is counted unpriced. Either
    way it is not a record with a complete cost, and a record is counted once."""
    child = dict(parent_request_id="req-missing", parent_inclusion="cost_in_parent", turn_index=1,
                 tags=["project:p1"])
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(request_id="req-c1", model="model-a", **child, **at("10-02")),
            rec(request_id="req-c2", model="unpriced-model", cost_is_partial=True, **child, **at("10-03"))]
    from dashboard_conformance import dense
    from test_dashboard_overview import price_book

    site = site_for(tmp_path, docs, "--price-book", price_book(tmp_path))

    c = dense(doc_of(site))
    # one priced child (for_parent), one unpriced and partial (two columns, one record), none unknown
    assert (sum(c["for_parent"]), sum(c["unpriced"]), sum(c["unknown"]), sum(c["partial"])) == (1, 1, 0, 1)
    assert [i for i in range(3) if c["unpriced"][i]] == [i for i in range(3) if c["partial"][i]]
    page = run_page(site)
    assert page["overview"]["trust"]["incomplete_records"] == 2
    assert text_of(trust_items(page["tree"])[0]) == "Records with a complete cost: 1 of 3 (33.3%)"


def test_an_empty_period_has_no_share_rather_than_a_division(tmp_path):
    page = run_page(site_for(tmp_path), {"mode": "day", "anchor": "2027-01-01"})
    assert page["error"] is None
    assert text_of(trust_items(page["tree"])[0]).startswith("Records with a complete cost: 0 of 0 (no records)")


def test_every_overview_table_cell_is_text(tmp_path):
    page = run_page(build_site(tmp_path, corpus(), "site2", "--tz", "utc"))
    assert tables(page["tree"]) and all(all(isinstance(c, str) for r in rows_of(t) for c in r)
                                        for t in tables(page["tree"]))


# ---- one money path: every place a total is shown, the same digits

def metered_texts(tree):
    """Each text the page shows for the whole input's metered total, by where it is shown."""
    breakdown = next(n for n in walk(tree) if n.get("tag") == "section" and n["children"]
                     and heading_text(n["children"][0]) == "Breakdown")
    rows = rows_of(tables(breakdown)[0])
    column = rows[0].index("Metered (USD)")
    cost_tables = [rows_of(t) for t in tables(tree) if rows_of(t)[0] == COST_HEADER]
    assert len(cost_tables) == 2                     # the Overview's cost panel, then the whole-input totals
    totals = cost_tables[-1]
    return {
        "cost panel": table_with_header(panel(tree, "Cost"), COST_HEADER)[1][1],
        "headline": dict(table_with_header(panel(tree, "Headline Figures"), ["", "Figure"])[1:])["Metered cost"],
        "for what": table_with_header(panel(tree, "For What"),
                                      ["Project (Split By Turn Shares)", "Records", "Metered",
                                       "API-Equivalent", "Unstated Basis"])[1][2],
        "totals by basis": totals[1][1],
        "breakdown total": next(r for r in rows if r[0] == "(total)")[column],
        "breakdown row": next(r for r in rows if r[0] == "p1")[column],
    }


@pytest.mark.parametrize(("cost", "text"), [(1234.56785, "$1234.57"), (1.005, "$1.01")])
def test_the_overview_and_the_breakdown_show_one_total_with_the_same_digits(tmp_path, cost, text):
    """A float shown with toFixed(2) rounds 1.005 down; the page's one path rounds the nano-dollars."""
    page = run_page(site_for(tmp_path, [rec(cost_usd=cost, cost_basis="metered", tags=["project:p1"],
                                            **at("10-01"))]))
    assert page["error"] is None
    shown = metered_texts(page["tree"])
    assert set(shown.values()) == {text}, shown
    assert page["overview"]["totals"]["bases"]["metered"]["money"]["nano"] == str(nano(cost))


def test_a_cost_the_overview_cannot_add_exactly_says_so_and_the_page_still_renders(tmp_path):
    docs = [rec(cost_usd=5_000_000.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(cost_usd=1.0, cost_basis="metered", tags=["project:p1"], **at("10-02"))]
    page = run_page(site_for(tmp_path, docs))
    assert page["error"] is None
    shown = metered_texts(page["tree"])
    assert set(shown.values()) == {"cannot be added exactly"}, shown
    metered = page["overview"]["totals"]["bases"]["metered"]
    assert metered["cost"] is None and metered["money"] == {"nano": None, "not_exact": 1, "usd": None}
    assert "1 day(s) have no bar: their cost cannot be added exactly." in texts(page["tree"])
    assert "Metered cost tagged with a project: cannot be added exactly" in [text_of(i) for i in trust_items(page["tree"])]


def usd2(whole_nano: int) -> str:
    """Whole nano-dollars (not negative) as dollars rounded half up to the cent, as the page
    writes every total."""
    q = (whole_nano + 5_000_000) // 10_000_000
    return f"${q // 100}.{q % 100:02d}"


# Equal costs that a float running sum of dollars, a float sum of nano-dollars and a pairwise float
# sum each get wrong. On the first the error is tens of nano-dollars; on the second it is a single
# nano-dollar, but the exact total sits on a half, so each wrong sum also shows other digits.
@pytest.mark.parametrize(("cost", "rows", "total", "text"), [
    (3_000_000.5555555, 30, 90_000_016_666_665_000, "$90000016.67"),
    (134_326.187025, 34, 4_567_090_358_850_000, "$4567090.36"),
])
def test_a_many_row_total_the_overview_shows_is_the_exact_nano_dollar_sum(tmp_path, cost, rows, total, text):
    """The Overview's figures and every text it shows for them are the exact sum of the rows' nano-dollars."""
    docs = [rec(cost_usd=cost, cost_basis="metered", tags=["project:p1"], **at(f"10-0{1 + i % 2}", i // 2))
            for i in range(rows)]
    page = run_page(site_for(tmp_path, docs))
    assert page["error"] is None
    assert rows * nano(cost) == total and usd2(total) == text
    shown = metered_texts(page["tree"])
    assert set(shown.values()) == {text}, shown        # the text first: on the second case it is what differs
    overview = page["overview"]
    assert overview["totals"]["bases"]["metered"]["money"]["nano"] == str(total)
    p1 = next(g for g in overview["projects"] if g["key"] == "p1")
    assert p1["money"]["metered"]["nano"] == str(total)
    day = rows // 2 * nano(cost)
    assert [m["nano"] for m in overview["trend"]["money"]["metered"]] == [str(day)] * 2
    bars = [n for n in walk(chart_box(page["tree"], "Metered Cost Per Day")) if n.get("tag") == "rect"]
    assert [text_of(t) for b in bars for t in b["children"]] == [f"2026-10-0{d}: {usd2(day)}" for d in (1, 2)]
