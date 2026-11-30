"""The Overview screen: three panels, a period filter, headline figures, a trend, a trust strip."""

from __future__ import annotations

import calendar
import json
import re
import subprocess
import time

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    NODE,
    node_env,
    pinned_local_zone,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    texts,
    walk,
    ZONES,
)

from alr_emit.amendments import build_grade


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def at(day, hour=12):
    return {"finished_at": f"2026-{day}T{hour:02d}:00:00Z", "emitted_at": f"2026-{day}T{hour:02d}:00:01Z"}


def corpus():
    """Eight records over several days: both bases, an unknown, a partial, projects, untagged, ambiguous."""
    return [
        rec(request_id="r-first", cost_usd=0.25, cost_basis="metered", tags=["project:p1"], **at("09-28")),
        rec(cost_usd=1.5, cost_basis="api-equivalent", tags=["project:p2"], **at("09-30")),
        rec(cost_usd=0.5, cost_basis="metered", tags=["project:p1"], cost_is_partial=True, **at("10-01")),
        rec(cost_usd=None, tags=["project:p1"], **at("10-01", 13)),
        rec(cost_usd=2.0, tags=["docs"], **at("10-02")),                  # unstated basis, no project
        rec(cost_usd=0.75, cost_basis="metered", tags=["project:p1", "project:p2"], **at("10-05")),
        rec(cost_usd=3.0, cost_basis="api-equivalent", tags=["project:p2"], **at("10-20")),
        rec(cost_usd=4.0, cost_basis="metered", tags=["project:p2"], **at("11-02")),
    ]


def site_for(tmp_path, docs=None, *flags):
    return build_site(tmp_path, docs if docs is not None else corpus(), "site", "--tz", "utc", *flags)


def panel(tree, title):
    for node in walk(tree):
        if node.get("tag") == "section" and node["class"] == "panel":
            heading = node["children"][0]
            if heading_text(heading) == title:
                return node
    raise AssertionError(f"no panel {title!r}")


def table_with_header(node, header):
    for t in tables(node):
        if rows_of(t)[0] == header:
            return rows_of(t)
    raise AssertionError(f"no table headed {header!r}")


COST_HEADER = ["", "Metered", "API-Equivalent", "Unstated Basis", "Estimate"]


# ---- 1. the three panels

def test_three_panels_named_for_the_core_question(tmp_path):
    page = run_page(site_for(tmp_path))
    assert page["error"] is None
    for title in ("Cost", "For What", "Worth It"):
        panel(page["tree"], title)
    headings = [heading_text(n) for n in walk(page["tree"]) if n.get("tag") == "h2"]
    assert headings.index("Cost") < headings.index("For What") < headings.index("Worth It")
    assert headings.index("Overview") < headings.index("Cost")


def test_the_cost_panel_shows_each_basis_apart_and_adds_nothing(tmp_path):
    page = run_page(site_for(tmp_path))
    rows = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    assert rows[1] == ["Cost (USD)", "$5.50", "$4.50", "$2.00", "n/a"]
    assert not any("total" in h.lower() for h in rows[0])
    sums = {"$10.00", "$7.50", "$6.50", "$12.00"}
    shown = {c for r in rows for c in r}
    assert shown.isdisjoint(sums), "a cell holds the sum of two bases"
    # the four kinds, each its own bullet, then never added together and what n/a means
    [kinds] = [n for n in walk(panel(page["tree"], "Cost")) if n.get("tag") == "ul"]
    assert [text_of(li) for li in kinds["children"]][:6] == [
        "Metered is what a pay-as-you-go API key was charged.",
        "API-Equivalent is what subscription use would have cost at API list prices; nobody was billed it.",
        "Unstated Basis is a cost whose record did not say which.",
        "Estimate is OpenALR's own figure from the price book, for records with no cost.",
        "The four are never added together.",
        "n/a means no record in the period has that kind of cost; it is not $0.00."]
    assert kinds["class"] == "notes"
    # the note left the header: the old header words are nowhere on the page
    assert not any("are separate figures and are never added" in t for t in texts(page["tree"]))


def price_book(tmp_path):
    """A book that prices the corpus's model, so the unknown-cost record gets an estimate."""
    book = tmp_path / "book.json"
    book.write_text(json.dumps({
        "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
        "entries": [{"vendor": "t", "model": "model-a", "input": 1.0, "output": 10.0, "cache_read": 0.1,
                     "cache_write": 2.0, "higher_tier_above_prompt_tokens": None,
                     "source_url": "https://example.invalid/p", "accessed": "2026-10-01",
                     "verified_by": "maintainer"}]}))
    return book


def test_the_booking_count_is_labelled_as_bookings_not_as_records_with_a_figure(tmp_path):
    """The unknown-cost record is booked on the unstated basis with no figure: it counts as booked."""
    page = run_page(site_for(tmp_path))
    booked = ["Records booked on this basis", "4", "2", "2", "0"]
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    assert cost[2] == booked
    assert cost[1][3] == "$2.00"                      # one unstated figure, from one of the two bookings
    whole = [rows_of(t) for t in tables(page["tree"]) if rows_of(t)[0] == COST_HEADER]
    assert len(whole) == 2 and all(rows[2] == booked for rows in whole)
    assert not any("with a figure" in t for t in texts(page["tree"]))
    assert "A record whose cost is unknown still counts in Records Booked." in texts(panel(page["tree"], "Cost"))

def test_the_estimate_is_its_own_labelled_figure(tmp_path):
    page = run_page(site_for(tmp_path, None, "--price-book", price_book(tmp_path)))
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    assert cost[1][4] != "n/a"
    assert cost[1][1:4] == ["$5.50", "$4.50", "$2.00"]     # reported figures unchanged by it
    headline = table_with_header(panel(page["tree"], "Headline Figures"), ["", "Figure"])
    labels = [r[0] for r in headline]
    assert "Estimate for them (list price, not a bill)" in labels
    assert dict(headline[1:])["Estimate priced from"] != "no price book"


def test_the_headline_text_shows_each_reported_figure_and_the_estimate_apart(tmp_path):
    """The rendered headline, not only the computed figures, with an estimate that is not null."""
    page = run_page(site_for(tmp_path, None, "--price-book", price_book(tmp_path)))
    estimate = page["overview"]["totals"]["estimate"]
    assert estimate["cost"] is not None and estimate["cost"] > 0
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    figures = dict(table_with_header(panel(page["tree"], "Headline Figures"), ["", "Figure"])[1:])
    assert figures["Metered cost"] == cost[1][1] == "$5.50"
    assert figures["API-Equivalent value"] == cost[1][2] == "$4.50"
    assert cost[1][4] == f"${estimate['cost']:.2f}"           # a total: to the cent
    lower = " (lower bound)" if estimate["lower_bound"] else ""
    assert figures["Estimate for them (list price, not a bill)"] == f"${estimate['cost']:.2f}{lower}"
    # (an estimate under half a cent leaves a sum that reads as the base itself: not a sum)
    added = {f"${5.5 + estimate['cost']:.2f}", f"${4.5 + estimate['cost']:.2f}"} - {"$5.50", "$4.50"}
    assert added.isdisjoint(figures.values()), "a headline figure holds a reported figure plus the estimate"


def test_for_what_lists_projects_with_each_basis_and_the_untagged_share(tmp_path):
    page = run_page(site_for(tmp_path))
    node = panel(page["tree"], "For What")
    rows = table_with_header(node, ["Project (Split By Turn Shares)", "Records", "Metered", "API-Equivalent", "Unstated Basis"])
    by = {r[0]: r[1:] for r in rows[1:]}
    assert by["p1"] == ["3", "$0.75", "n/a", "n/a"]
    assert by["p2"] == ["3", "$4.00", "$4.50", "n/a"]
    assert by["Ambiguous project"] == ["1", "$0.75", "n/a", "n/a"]
    assert by["No project"] == ["1", "n/a", "n/a", "$2.00"]
    assert "Records with a project tag: 7 of 8." in texts(node)


def test_worth_it_shows_graded_share_and_no_earned_value_number(tmp_path):
    page = run_page(site_for(tmp_path))
    node = panel(page["tree"], "Worth It")
    shown = texts(node)
    assert "0 of 8 replies graded (grading is optional)" in shown
    assert not any(t.startswith("Graded:") for t in shown)
    assert ("Grades run from 1 to 5 and are given by a person, one reply at a time; most replies are "
            "never graded, and that is normal.") in shown
    # the panel links to the Earned value screen and shows no earned-value figure itself
    links = [n for n in walk(node) if n.get("tag") == "a" and n["class"] != "totop"]
    assert [link["attrs"] for link in links] == [{"href": "#earned-value"}] * 2
    assert text_of(links[0]) == "Task acceptance grades: see Earned Value"
    assert text_of(links[1]) == "See Earned Value for each plan's worth-it figures"
    assert not any(re.search(r"\b(CPI|SPI)\b", t) for t in shown)
    # the acceptance line's link lands on the Earned value heading, which the page draws
    assert any(n.get("tag") == "h2" and n.get("attrs", {}).get("id") == "earned-value" for n in walk(page["tree"]))


def test_worth_it_counts_a_graded_record(tmp_path):
    docs = corpus()
    grade = build_grade(request_id="r-first", grade=4, grader="grader-1",
                        graded_at="2026-10-06T00:00:00Z")
    page = run_page(site_for(tmp_path, [*docs, grade]))
    assert "1 of 8 replies graded (grading is optional)" in texts(panel(page["tree"], "Worth It"))


def test_an_empty_input_shows_the_panels_with_nothing_in_them(tmp_path):
    page = run_page(site_for(tmp_path, [rec(synthetic=True)]))
    assert page["error"] is None
    assert "No records in this period." in texts(panel(page["tree"], "For What"))
    assert page["overview"]["totals"]["records"] == 0


# ---- 2. the period

def test_the_period_controls_and_the_time_zone_are_shown(tmp_path):
    page = run_page(site_for(tmp_path))
    overview = next(n for n in walk(page["tree"]) if n.get("class") == "overview")
    nodes = list(walk(overview))
    select = next(n for n in nodes if n.get("tag") == "select")
    assert [n["attrs"]["value"] for n in select["children"]] == ["all", "day", "week", "month", "custom"]
    assert [text_of(n) for n in select["children"]] == [
        "Whole input", "Day", "Week", "Month", "Custom range"]
    assert "Time zone: utc" in texts(page["tree"])
    assert sum(1 for n in nodes if n.get("tag") == "input" and n["attrs"]["type"] == "date") == 3


@pytest.mark.parametrize(("period", "span", "records"), [
    ({"mode": "day", "anchor": "2026-10-01"}, ("2026-10-01", "2026-10-01"), 2),
    ({"mode": "week", "anchor": "2026-10-01"}, ("2026-09-28", "2026-10-04"), 5),    # Monday to Sunday
    ({"mode": "week", "anchor": "2026-10-04"}, ("2026-09-28", "2026-10-04"), 5),
    ({"mode": "week", "anchor": "2026-10-05"}, ("2026-10-05", "2026-10-11"), 1),
    ({"mode": "month", "anchor": "2026-10-17"}, ("2026-10-01", "2026-10-31"), 5),
    ({"mode": "month", "anchor": "2026-02-10"}, ("2026-02-01", "2026-02-28"), 0),
    ({"mode": "custom", "from": "2026-09-30", "to": "2026-10-02"}, ("2026-09-30", "2026-10-02"), 4),
    ({"mode": "all"}, (None, None), 8),
])
def test_a_period_filters_the_rows_and_names_its_days(tmp_path, period, span, records):
    page = run_page(site_for(tmp_path), period)
    assert page["error"] is None
    assert (page["overview"]["range"]["from"], page["overview"]["range"]["to"]) == span
    assert page["overview"]["totals"]["records"] == records
    if span[0]:
        assert f"From {span[0]} to {span[1]} (days in the utc time zone)." in texts(page["tree"])


def test_a_period_changes_the_figures_and_the_panels_follow(tmp_path):
    page = run_page(site_for(tmp_path), {"mode": "week", "anchor": "2026-10-01"})
    cost = table_with_header(panel(page["tree"], "Cost"), COST_HEADER)
    assert cost[1][1:4] == ["$0.75", "$1.50", "$2.00"]
    rows = table_with_header(panel(page["tree"], "For What"),
                             ["Project (Split By Turn Shares)", "Records", "Metered", "API-Equivalent", "Unstated Basis"])
    assert {r[0] for r in rows[1:]} == {"p1", "p2", "No project"}


@pytest.mark.parametrize("period", [
    {"mode": "day", "anchor": ""}, {"mode": "day", "anchor": "2026-13-45"},
    {"mode": "week", "anchor": "yesterday"}, {"mode": "custom", "from": "2026-10-03", "to": "2026-10-01"},
    {"mode": "custom", "from": "2026-10-01", "to": ""}, {"mode": "month", "anchor": "2026-02-30"},
])
def test_a_selection_that_is_not_a_period_is_refused_and_shows_no_figures(tmp_path, period):
    page = run_page(site_for(tmp_path), period)
    assert page["overview"] is None
    nodes = list(walk(page["tree"]))
    assert not any(n.get("tag") == "section" and n["class"] == "panel" for n in nodes
                   if text_of(n).startswith(("Cost", "For What")))
    assert any(t in ("Enter a day as YYYY-MM-DD.", "Enter both days as YYYY-MM-DD.",
                     "The first day is after the last day.") for t in texts(page["tree"]))


def test_the_page_never_reads_a_timestamp_or_builds_a_date_from_a_record(tmp_path):
    source = (site_for(tmp_path) / "dashboard.js").read_text()
    assert "finished_s" not in source
    assert "Date.parse" not in source
    # day arithmetic only: every Date is built from a millisecond count of an already-resolved day
    assert set(re.findall(r"new Date\(([^)]*)\)", source)) == {"ms"}


# Local-time Date methods: every one reads or writes in the runtime's own zone, not the header's.
LOCAL_DATE_METHODS = re.compile(
    r"\.(?:get|set)(?:Day|Date|Month|FullYear|Year|Hours|Minutes|Seconds|Milliseconds)\("
    r"|\.getTimezoneOffset\(|\.toLocale(?:Date|Time)?String\(|\.to(?:Date|Time)String\(")


def test_the_page_uses_no_local_time_date_method(tmp_path):
    source = (site_for(tmp_path) / "dashboard.js").read_text()
    assert LOCAL_DATE_METHODS.findall(source) == []
    assert LOCAL_DATE_METHODS.search("d.getUTCDay() + d.getDay()").group(0) == ".getDay("


@pytest.mark.parametrize("zone", list(ZONES))
def test_the_page_runs_in_a_pinned_zone_far_from_utc(zone):
    """The node runs see the pinned zones, whatever the host's (a CI runner is UTC)."""
    name, offsets = ZONES[zone]
    probe = ("process.stdout.write(JSON.stringify([new Date(Date.UTC(2026, 0, 15)).getTimezoneOffset(),"
             " new Date(Date.UTC(2026, 6, 15)).getTimezoneOffset()]))")
    done = subprocess.run([NODE, "-e", probe], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
                          stdin=subprocess.DEVNULL, env=node_env(name))
    winter, summer = json.loads(done.stdout)
    assert (-winter, -summer) == (offsets["winter"], offsets["summer"])


@pytest.mark.parametrize(("zone", "hour", "local_day"), [("west", 5, "2026-09-30"), ("east", 20, "2026-10-02")])
def test_a_local_build_cuts_days_in_the_pinned_zone(tmp_path, zone, hour, local_day):
    """Under a pin a ``--tz local`` day is not the UTC day, so the two configurations differ."""
    name, offsets = ZONES[zone]
    with pinned_local_zone(name) as pinned:
        if not pinned:
            pytest.skip("this platform cannot set the process's local zone")
        got = [time.localtime(calendar.timegm((2026, month, 15, 0, 0, 0))).tm_gmtoff // 60
               for month in (1, 7)]
        assert got == [offsets["winter"], offsets["summer"]]
        site = build_site(tmp_path, [rec(**at("10-01", hour))], "site", "--tz", "local")
    page = run_page(site, {"mode": "day", "anchor": local_day}, name)
    assert page["overview"]["totals"]["records"] == 1
