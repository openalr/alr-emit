"""Conformance for the Overview: its figures equal ``alr summary --json``, set by set and period by period.

For every input set and configuration of the main suite, the Overview's figures for the whole
input and for a day, a week, a month and a custom range are compared with the engine's per-day
summary added over the same days. Two readers are checked: the Python decode over the dense
columns, and the page's own code run under node. A failure names the set, the configuration, the
period and the figure.
"""

from __future__ import annotations

import itertools
import json

import pytest
from dashboard_conformance import engine_summary
from dashboard_overview_conformance import (
    assert_projects_equal,
    assert_projects_equal_the_engine,
    assert_projects_match_the_engine,
    assert_totals_equal,
    assert_trend_equal,
    assert_untagged_spend_equal,
    dates_of,
    engine_period,
    page_projects,
    periods_for,
    py_overview,
    rows_in,
)
from dashboard_page_support import ZONES, pinned_local_zone, require_node, run, run_page
from dashboard_sets import build_sets
from test_dashboard_conformance_suite import CONFIGS, label, page_view, prepare

SETS = build_sets()

# A record without a complete cost: partial, its own cost unknown, estimated for a parent whose
# cost is not known, or unpriced. The data document's 0/1 columns, read here in Python.
INCOMPLETE_COLUMNS = ("partial", "unknown", "for_parent", "unpriced")
# The Trust figures the page shows for a period, each compared with the Python reading.
TRUST_FIELDS = ("records", "partial_records", "incomplete_records", "untagged_records", "ambiguous_records")


def incomplete_records(doc, rows):
    """How many of ``rows`` have a cost that is not complete, each record counted once however many
    of the four columns it is in."""
    columns = doc["columns"]
    return sum(1 for i in rows if any(columns[name][i] for name in INCOMPLETE_COLUMNS))


def my_trust(doc, frm, to):
    """The Trust figures for a period, from the data document in Python."""
    trust = dict(py_overview(doc, frm, to)["trust"])
    trust["incomplete_records"] = incomplete_records(doc, rows_in(doc, frm, to))
    return trust


def assert_trust_equal(shown, mine, where):
    for field in TRUST_FIELDS:
        assert shown[field] == mine[field], (where, field, shown[field], mine[field])
MATRIX = [pytest.param(name, build, tz, book, synth,
                       id=f"{name}|tz={tz}|book={'yes' if book else 'no'}|synthetic={'yes' if synth else 'no'}")
          for (name, build), (tz, book, synth) in itertools.product(SETS, CONFIGS)]


@pytest.fixture(params=list(ZONES), autouse=True)
def zone(request):
    """``--tz local`` is a pinned zone here, west of UTC and then east of it, so it differs
    from ``--tz utc`` on every host and a day cut in local time is wrong in one of the two."""
    with pinned_local_zone(ZONES[request.param][0]):
        yield request.param


def flags_for(tz, synth, book_file):
    flags = ["--tz", tz] + (["--include-synthetic"] if synth else [])
    return flags + (["--price-book", str(book_file)] if book_file else [])


@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_the_python_decode_of_the_overview_equals_the_engine(name, build, tz, book, synth, tmp_path, zone):
    paths, book_file = prepare(tmp_path, build, book)
    where = label(name, tz, book, synth) + f" zone={zone}"
    doc = page_view(paths, tz, synth, book_file)
    day_summary = engine_summary(paths, "day", tz, synth, book_file)
    # A project group moves the shares as the tag rows do: its figures are the engine's tag row.
    tag_summary = engine_summary(paths, "tag", tz, synth, book_file)
    for spec, (frm, to) in periods_for(dates_of(day_summary)):
        at = f"{where} period={json.dumps(spec, sort_keys=True)}"
        got = py_overview(doc, frm, to)
        assert_totals_equal(got["totals"], engine_period(day_summary, frm, to), at)
        assert_trend_equal(got["trend"], day_summary, frm, to, at)
        assert got["trust"]["records"] == got["totals"]["records"], at
        for basis, fig in got["trust"]["untagged_spend"].items():
            assert fig["of"] == got["totals"]["bases"][basis]["cost"], (at, "untagged spend", basis)
    whole = py_overview(doc, None, None)
    counts = doc["health"]["counts"]
    assert whole["trust"]["partial_records"] == counts["rows_cost_is_partial"], where
    assert whole["trust"]["untagged_records"] == counts["rows_without_project"], where
    assert whole["trust"]["ambiguous_records"] == counts["rows_ambiguous_project"], where
    assert whole["graded"]["of"] - whole["graded"]["records"] == counts["rows_ungraded"], where
    assert counts["problems"] == len(engine_summary(paths, "day", tz, synth, book_file)["problems"]), where
    # the incomplete count: at least each column's own count, at most their sum (a record in two counts once)
    incomplete = incomplete_records(doc, rows_in(doc, None, None))
    own = [counts["rows_cost_is_partial"], counts["rows_unknown_cost"], counts["rows_unpriced"],
           sum(doc["columns"]["for_parent"])]
    assert max(own) <= incomplete <= sum(own), (where, incomplete, own)
    # First: the projects EQUAL ``alr summary --by project``, the ambiguous and (none) rows included.
    assert_projects_equal_the_engine(whole["projects"],
                                     engine_summary(paths, "project", tz, synth, book_file), where)
    # Second: a project's group is the engine's tag row ``project:<value>``, shares read, and the
    # ambiguous group is ``project:(ambiguous)``, where the engine books an ambiguous record.
    groups = {k: v for k, v in whole["projects"].items() if k != "(none)"}
    by_tag = {r["key"]: r for r in tag_summary["rows"]}
    for key, fig in groups.items():
        row = by_tag["project:" + key]
        assert fig["records"] == row["records"], (where, key)
        reported = row["reported"]
        for field, basis in (("metered", "metered"), ("api_equivalent", "api-equivalent"),
                             ("unstated", "unstated")):
            want = reported.get(basis, {}).get("cost_usd")
            if want is None:
                assert fig[field] is None, (where, key, field)
            else:
                assert fig[field] == pytest.approx(want, rel=1e-9, abs=1e-9), (where, key, field)


@pytest.mark.parametrize("config", CONFIGS, ids=lambda c: f"tz={c[0]}|book={c[1]}|synthetic={c[2]}")
def test_the_running_page_shows_the_engines_overview_for_every_period(config, tmp_path_factory, zone):
    require_node()
    tz, book, synth = config
    for name, build in SETS:
        tmp = tmp_path_factory.mktemp("overview")
        paths, book_file = prepare(tmp, build, book)
        where = label(name, tz, book, synth) + f" zone={zone}"
        out = tmp / "site"
        code, text = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
        assert code == 0, text
        doc = page_view(paths, tz, synth, book_file)
        day_summary = engine_summary(paths, "day", tz, synth, book_file)
        tag_summary = engine_summary(paths, "tag", tz, synth, book_file)
        project_summary = engine_summary(paths, "project", tz, synth, book_file)
        periods = periods_for(dates_of(day_summary))
        page = run_page(out, [spec for spec, _ in periods], ZONES[zone][0])
        assert page["error"] is None, where
        for (spec, (frm, to)), shown in zip(periods, page["overviews"], strict=True):
            at = f"{where} period={json.dumps(spec, sort_keys=True)}"
            assert (shown["range"].get("from"), shown["range"].get("to")) == (frm, to), at
            assert_totals_equal(shown["totals"], engine_period(day_summary, frm, to), at)
            assert_trend_equal(shown["trend"], day_summary, frm, to, at)
            mine = py_overview(doc, frm, to)
            assert_projects_equal(page_projects(shown["projects"]), mine["projects"], at)
            assert shown["graded"] == mine["graded"], at
            assert_trust_equal(shown["trust"], my_trust(doc, frm, to), at)
            assert_untagged_spend_equal(shown["trust"]["untagged_spend"], mine["trust"]["untagged_spend"], at)
            assert shown["trust"]["problems"] == len(day_summary["problems"]), at
            if frm is None:
                assert_projects_equal_the_engine(page_projects(shown["projects"]), project_summary, at)
                assert_projects_match_the_engine(shown["projects"], tag_summary, at)
                counts = doc["health"]["counts"]
                assert shown["trust"]["partial_records"] == counts["rows_cost_is_partial"], at
                assert shown["trust"]["untagged_records"] == counts["rows_without_project"], at


def test_incomplete_records_counts_each_record_once_over_the_four_columns():
    # rows: both partial and unknown; partial; for-parent; unpriced; complete; for-parent and unpriced
    doc = {"columns": {"partial": [1, 1, 0, 0, 0, 0], "unknown": [1, 0, 0, 0, 0, 0],
                       "for_parent": [0, 0, 1, 0, 0, 1], "unpriced": [0, 0, 0, 1, 0, 1]}}
    assert incomplete_records(doc, range(6)) == 5
    assert incomplete_records(doc, [4]) == 0 and incomplete_records(doc, [0, 5]) == 2


@pytest.mark.parametrize("shown_incomplete", [2, 7, 3], ids=["partial-or-unknown-only", "each-column-counted", "off-by-one"])
def test_a_wrong_incomplete_figure_is_caught(shown_incomplete):
    doc = {"columns": {"partial": [1, 1, 0, 0, 0, 0], "unknown": [1, 0, 0, 0, 0, 0],
                       "for_parent": [0, 0, 1, 0, 0, 1], "unpriced": [0, 0, 0, 1, 0, 1]}}
    mine = {"records": 6, "partial_records": 2, "incomplete_records": incomplete_records(doc, range(6)),
            "untagged_records": 0, "ambiguous_records": 0}
    assert_trust_equal(dict(mine), mine, "period=all")
    with pytest.raises(AssertionError, match="incomplete_records"):
        assert_trust_equal({**mine, "incomplete_records": shown_incomplete}, mine, "period=all")


def test_a_wrong_overview_figure_is_named_by_period_and_basis():
    day_summary = {"rows": [{"key": "2026-10-01", "records": 1, "tokens": {"input": 1, "output": 0,
                    "cache_read": 0, "cache_write": 0, "reasoning": 0},
                    "reported": {"metered": {"cost_usd": 1.0, "records": 1, "complete": True}},
                    "unknown_cost_records": 0, "included_in_parent_records": 0,
                    "estimate": {"cost_usd": 0.0, "records": 0, "lower_bound": False, "unpriced_records": 0}}]}
    want = engine_period(day_summary, None, None)
    shown = {"records": 1, "tokens": want["tokens"], "unknown": 0, "included": 0,
             "bases": {"metered": {"cost": 9.0, "records": 1, "complete": True},
                       "api_equivalent": {"cost": None, "records": 0, "complete": True},
                       "unstated": {"cost": None, "records": 0, "complete": True}},
             "estimate": {"cost": None, "records": 0, "lower_bound": False, "unpriced": 0}}
    with pytest.raises(AssertionError) as caught:
        assert_totals_equal(shown, want, "period=week")
    assert "period=week" in str(caught.value) and "metered" in str(caught.value)
