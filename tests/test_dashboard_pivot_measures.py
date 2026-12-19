"""The breakdown's measures: separate bases, tokens, turns, wall time, grades, and exact money."""

from __future__ import annotations

import math
import random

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
    walk,
)
from dashboard_pivot_conformance import nano
from test_dashboard_overview import at, corpus, price_book
from test_dashboard_pivot_csv import breakdown_section

from alr_emit.amendments import build_grade


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def page_for(tmp_path, docs, configs, *flags):
    site = build_site(tmp_path, docs, "site", "--tz", "utc", *flags)
    return run_page(site, None, pivots=configs)


def total_of(tmp_path, docs, *flags):
    page = page_for(tmp_path, docs, [{"down": ["day"]}], *flags)
    assert page["error"] is None, page["error"]
    return page["pivots"][0]["result"]["total"], page["pivots"][0]["table"]


def cell(table, row_label, header):
    column = table["headers"].index(header)
    row = next(r for r in table["body"] if r[0] == row_label)
    return row[column]


def test_each_basis_and_the_estimate_is_its_own_column_and_none_is_added(tmp_path):
    total, table = total_of(tmp_path, corpus(), "--price-book", price_book(tmp_path))
    assert total["metered"] == "5500000000" and total["api_equivalent"] == "4500000000"
    assert total["unstated"] == "2000000000" and total["estimate"] is not None
    for header in ("Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)", "Estimate (USD, List Price)"):
        assert header in table["headers"]
    assert not any("total" in h.lower() for h in table["headers"])
    shown = {c for row in table["body"] for c in row}
    summed = {"$10.00", "$7.50", "$6.50", "$12.00"}           # any two or three of the bases
    assert shown.isdisjoint(summed)
    est = int(total["estimate"]) / 1e9
    # a basis plus the estimate (one under half a cent leaves the base's own text: not a sum)
    assert not ({f"${5.5 + est:.2f}", f"${4.5 + est:.2f}"} - {"$5.50", "$4.50"}) & shown


def test_a_basis_with_no_figure_says_so_and_a_known_zero_is_a_figure(tmp_path):
    docs = [rec(cost_usd=0.0, cost_basis="metered", **at("10-01")),
            rec(cost_usd=None, **at("10-02"))]
    total, table = total_of(tmp_path, docs)
    assert total["metered"] == "0" and total["api_equivalent"] is None
    assert cell(table, "(total)", "Metered (USD)") == "$0.00"
    assert cell(table, "(total)", "API-Equivalent (USD)") == "n/a"
    assert total["unknown"] == 1


def test_an_incomplete_basis_is_marked_where_it_is_shown(tmp_path):
    docs = [rec(cost_usd=1.0, cost_basis="metered", cost_is_partial=True, **at("10-01"))]
    total, table = total_of(tmp_path, docs)
    assert total["complete"]["metered"] is False
    assert cell(table, "(total)", "Metered (USD)") == "$1.00 (incomplete)"


def test_tokens_are_summed_by_kind_and_reasoning_is_part_of_output(tmp_path):
    tokens = {"input": 1000, "output": 200, "cache_read": 50, "cache_write": 7, "reasoning": 30}
    docs = [rec(tokens=tokens, **at("10-01")), rec(tokens=tokens, **at("10-02"))]
    total, table = total_of(tmp_path, docs)
    assert total["tokens"] == {"input": 2000, "output": 400, "cache_read": 100, "cache_write": 14,
                               "reasoning": 60}
    assert cell(table, "(total)", "Tokens: Output") == "400"
    assert cell(table, "(total)", "Of Which Reasoning (Part Of Output, Not Added)") == "60"
    assert "460" not in {c for row in table["body"] for c in row}


def test_a_token_sum_past_the_safe_integer_is_not_shown_as_a_number(tmp_path):
    big = 2 ** 53 - 1
    docs = [rec(tokens={"input": big, "output": 1}, **at("10-01")),
            rec(tokens={"input": big, "output": 1}, **at("10-02"))]
    total, table = total_of(tmp_path, docs)
    assert total["tokens_unsafe"] == ["input"]
    assert cell(table, "(total)", "Tokens: Input") == "not exact (over 9007199254740991)"
    assert cell(table, "(total)", "Tokens: Output") == "2"


def test_turns_and_wall_time_are_summed_over_the_records_that_have_them(tmp_path):
    docs = [rec(turns=3, wall_ms=1500, **at("10-01")), rec(turns=2, wall_ms=750, **at("10-01", 13)),
            rec(**at("10-02"))]
    page = page_for(tmp_path, docs, [{"down": ["day"]}])
    by_day = {r["labels"][0]: r["figures"] for r in page["pivots"][0]["result"]["lines"]}
    assert (by_day["2026-10-01"]["turns"], by_day["2026-10-01"]["wall_ms"]) == (5, 2250)
    assert (by_day["2026-10-02"]["turns"], by_day["2026-10-02"]["wall_ms"]) == (None, None)
    table = page["pivots"][0]["table"]
    assert cell(table, "2026-10-01", "Wall Time") == "2.250 s"
    assert cell(table, "2026-10-02", "Wall Time") == "n/a"
    assert cell(table, "2026-10-02", "Turns") == "n/a"


def test_turns_are_counted_from_turn_records_not_a_session_records_own_count(tmp_path):
    # session s1: four turn records of one turn each, and the session record stating its 4
    # turns (16 turns shown as 32 before); session s2 has only a record with no turn_index, whose
    # count is all there is; a record with no session counts its own
    docs = [rec(session_id="s1", turn_index=n, turns=1, **at("10-01", 8 + n)) for n in range(1, 5)]
    docs += [rec(session_id="s1", turns=4, **at("10-01", 14)),
             rec(session_id="s2", turns=2, **at("10-01", 15)),
             rec(turns=3, **at("10-01", 16))]
    page = page_for(tmp_path, docs, [{"down": ["day"]}])
    by_day = {r["labels"][0]: r["figures"] for r in page["pivots"][0]["result"]["lines"]}
    assert by_day["2026-10-01"]["turns"] == 4 + 2 + 3
    assert cell(page["pivots"][0]["table"], "(total)", "Turns") == "9"


def test_grade_mean_and_graded_share_count_records(tmp_path):
    docs = [rec(request_id="g1", **at("10-01")), rec(request_id="g2", **at("10-01", 13)),
            rec(request_id="g3", **at("10-02")),
            build_grade(request_id="g1", grade=4, grader="grader-1", graded_at="2026-10-06T00:00:00Z"),
            build_grade(request_id="g2", grade=5, grader="grader-1", graded_at="2026-10-06T00:00:00Z")]
    page = page_for(tmp_path, docs, [{"down": ["day"]}])
    table = page["pivots"][0]["table"]
    assert cell(table, "2026-10-01", "Grade Mean") == "4.50"
    assert cell(table, "2026-10-01", "Graded Share") == "100.0%"
    assert cell(table, "2026-10-02", "Grade Mean") == "n/a"
    assert cell(table, "2026-10-02", "Graded Share") == "0.0%"
    assert cell(table, "(total)", "Graded Share") == "66.7%"


# ---- money is added as whole nano-dollars

def test_a_thousand_tenths_add_to_exactly_a_hundred(tmp_path):
    """Added as floats, a thousand 0.1 give 99.9999999999986; as nano-dollars they give 100."""
    running = 0.0
    for _ in range(1000):
        running += 0.1
    assert running != 100.0
    docs = [rec(cost_usd=0.1, cost_basis="metered",
                finished_at=f"2026-10-01T{h:02d}:{m:02d}:00Z", emitted_at=f"2026-10-01T{h:02d}:{m:02d}:01Z")
            for h in range(24) for m in range(60)][:1000]
    total, table = total_of(tmp_path, docs)
    assert total["records"] == 1000 and total["metered"] == "100000000000"
    assert cell(table, "(total)", "Metered (USD)") == "$100.00"


def float_then_nano(costs) -> int:
    """What a float running sum, rounded once to a nano-dollar at the end, would give."""
    running = 0.0
    for c in costs:
        running += c
    return math.floor(running * 1e9 + 0.5)


def test_a_total_a_float_running_sum_gets_wrong_is_exact(tmp_path):
    """Each row is one whole nano-dollar figure, and those are added: a float sum is 2 nano-dollars off."""
    cost, count = 1234.5678, 1000
    exact = count * nano(cost)
    assert float_then_nano([cost] * count) - exact == -2     # the case is one a float sum gets wrong
    docs = [rec(cost_usd=cost, cost_basis="metered",
                finished_at=f"2026-10-01T{h:02d}:{m:02d}:00Z", emitted_at=f"2026-10-01T{h:02d}:{m:02d}:01Z")
            for h in range(24) for m in range(60)][:count]
    total, table = total_of(tmp_path, docs)
    assert total["records"] == count and total["metered"] == str(exact)
    cents = (exact + 5_000_000) // 10_000_000                 # a total on the page: to the cent
    assert cell(table, "(total)", "Metered (USD)") == f"${cents // 100}.{cents % 100:02d}"


def test_the_total_does_not_depend_on_the_order_of_the_rows(tmp_path):
    rnd = random.Random(11)
    costs = [round(rnd.random() * 3, 7) for _ in range(300)]
    totals = []
    for attempt in range(3):
        rnd.shuffle(costs)
        docs = [rec(cost_usd=c, cost_basis="api-equivalent", **at("10-01", i % 20 + 1))
                for i, c in enumerate(costs)]
        sub = tmp_path / f"a{attempt}"
        sub.mkdir()
        totals.append(total_of(sub, docs)[0]["api_equivalent"])
    assert len(set(totals)) == 1 and totals[0] is not None


def test_a_total_past_two_to_the_fifty_third_nano_dollars_is_still_exact(tmp_path):
    """Five rows of 4000000.123456789 dollars are 20000000617283945 nano-dollars, past 2^53.

    The figure is odd and above 2^53, so no double holds it: a sum kept as a Number gives
    20000000617283944; only the BigInt it is flushed into keeps the last digit.
    """
    cost = 4_000_000.123456789
    assert nano(cost) == 4_000_000_123_456_789
    docs = [rec(cost_usd=cost, cost_basis="metered", **at("10-01", h)) for h in range(1, 6)]
    total, table = total_of(tmp_path, docs)
    assert total["metered"] == "20000000617283945" and int(total["metered"]) > 2 ** 53
    assert float(int(total["metered"])) != int(total["metered"])
    assert cell(table, "(total)", "Metered (USD)") == "$20000000.62"


def test_a_row_too_large_to_add_exactly_is_a_counted_refusal_in_the_breakdown_only(tmp_path):
    """One cost above 2^52 nano-dollars: the cells that need it say so, the rest of the page renders."""
    docs = [rec(cost_usd=5_000_000.0, cost_basis="metered", tags=["project:big"], **at("10-01")),
            rec(cost_usd=1.0, cost_basis="metered", tags=["project:small"], **at("10-02"))]
    site = build_site(tmp_path, docs, "site", "--tz", "utc")
    page = run_page(site)                                   # the default breakdown, as a reader opens it
    assert page["error"] is None
    tree = page["tree"]
    assert not [n for n in walk(tree) if n.get("class") == "fatal"]
    assert any(n.get("tag") == "section" and n["class"] == "overview" for n in walk(tree))
    assert [text_of(n) for n in walk(tree) if n.get("tag") == "h2" and heading_text(n) == "Data Health"]
    rows = rows_of(tables(breakdown_section(tree))[0])
    metered = rows[0].index("Metered (USD)")
    by_label = {r[0]: r for r in rows[1:]}
    assert by_label["big"][metered] == "cannot be added exactly"
    assert by_label["(total)"][metered] == "cannot be added exactly"
    assert by_label["small"][metered] == "$1.00"
    assert by_label["(total)"][1] == "2"
    shown = texts(tree)
    assert "1 record(s) in this table have a cost above 4503599627370496 nano-dollars" in " ".join(shown)
    assert any(t.startswith("1 record(s) with a cost that cannot be added exactly") for t in shown)
    assert {"Overview", "Breakdown", "Data Health", "Totals By Basis (Whole Input, No Period)"} <= set(shown)
    pivot = run_page(site, None, pivots=[{"down": ["project"]}])["pivots"][0]["result"]
    assert pivot["total"]["metered"] is None and pivot["total"]["not_exact"]["metered"] == 1
    assert pivot["total"]["not_exact_records"] == 1


def test_a_period_without_the_large_row_adds_exactly_again(tmp_path):
    docs = [rec(cost_usd=5_000_000.0, cost_basis="metered", **at("10-01")),
            rec(cost_usd=1.0, cost_basis="metered", **at("10-02"))]
    page = page_for(tmp_path, docs, [{"down": ["day"], "period": {"mode": "day", "anchor": "2026-10-02"}}])
    assert page["error"] is None
    total = page["pivots"][0]["result"]["total"]
    assert total["metered"] == "1000000000" and total["not_exact_records"] == 0
    assert any(t.startswith("1 record(s) with a cost that cannot be added exactly") for t in texts(page["tree"]))


@pytest.mark.parametrize(("cost", "nano", "text", "shown"), [
    (0.00005, "50000", "$0.0001", "$0.00"), (0.00004, "40000", "$0.0000", "$0.00"),
    (0.00015, "150000", "$0.0002", "$0.00"), (4e-10, "0", "$0.0000", "$0.00"),
    (6e-10, "1", "$0.0000", "$0.00"), (1234.56785, "1234567850000", "$1234.5679", "$1234.57"),
    (0.005, "5000000", "$0.0050", "$0.01"),
    # double rounding, by design: the CSV's four places read $0.1250, the page's cent is the exact sum's
    (0.12495, "124950000", "$0.1250", "$0.12"),
])
def test_a_cost_is_rounded_once_to_a_nano_dollar_the_csv_keeps_four_places_and_the_page_shows_cents(
        tmp_path, cost, nano, text, shown):
    page = page_for(tmp_path, [rec(cost_usd=cost, cost_basis="metered", **at("10-01"))], [{"down": ["day"]}])
    assert page["error"] is None, page["error"]
    got = page["pivots"][0]
    assert got["result"]["total"]["metered"] == nano
    assert cell(got["csvTable"], "(total)", "Metered (USD)") == text      # the CSV, unchanged
    assert cell(got["table"], "(total)", "Metered (USD)") == shown         # a total on the page: to the cent
