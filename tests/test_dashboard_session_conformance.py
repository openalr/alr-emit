"""Conformance for the Sessions screen and the drill-down.

For every input set, in both pinned zones: each session's drill-down totals equal the engine's
own figures for that session (its records folded through the engine's per-record rule), per basis;
the entries of a drill-down add up to its totals; the session list for a period equals the plain
oracle over the dense columns, its lines add up to its total, and that total equals the Overview's
for the same period. A failure names the set, the zone, the session or period and the figure.
"""

from __future__ import annotations

import json

import pytest
from dashboard_conformance import engine_summary
from dashboard_overview_conformance import dates_of, periods_for
from dashboard_page_support import ZONES, pinned_local_zone, require_node, run, run_page
from dashboard_pivot_conformance import (
    BASES,
    MONEY,
    assert_figures_equal,
    assert_matches_engine_row,
    figures_of,
    labels_of,
    rows_in,
)
from dashboard_session_support import engine_session_rows, period_actions
from dashboard_sets import build_sets
from test_dashboard_breakdown_view_conformance import add_up, check_against_overview
from test_dashboard_conformance_suite import label, page_view, prepare
from test_dashboard_overview_conformance import flags_for

SETS = build_sets()
CONFIGS = [("local", False, False), ("utc", True, True), ("local", True, True), ("utc", False, False)]
MATRIX = [pytest.param(c, z, id=f"tz={c[0]}|book={c[1]}|synthetic={c[2]}|zone={z}")
          for z in ZONES for c in CONFIGS]
SUMMED = ("records", "tokens", "unknown", "estimate_lower_bound", "complete", "turns", "wall_ms", "graded",
          "grade_sum", *MONEY)


def session_name(doc, code):
    return None if code == -1 else doc["dicts"]["session"][code]


@pytest.mark.parametrize(("config", "zone"), MATRIX)
def test_every_sessions_drill_totals_equal_the_engines_and_its_entries_add_up(config, zone, tmp_path_factory):
    require_node()
    tz, book, synth = config
    with pinned_local_zone(ZONES[zone][0]):
        checked = nested = included = 0
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("drill-conformance")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth) + f" zone={zone}"
            out = tmp / "site"
            code, said = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
            assert code == 0, said
            doc = page_view(paths, tz, synth, book_file)
            engine = engine_session_rows(paths, synth, book_file)
            codes = [-1, *range(len(doc["dicts"]["session"]))]
            page = run_page(out, None, ZONES[zone][0],
                            calls=[{"fn": "drill", "arg": {"code": c, "includeSynthetic": synth}} for c in codes])
            assert page["error"] is None, (where, page["error"])
            held = {session_name(doc, c) for c in doc["columns"]["session"]}
            assert {session_name(doc, c) for c in codes if page["calls"][codes.index(c)]["records"]} == held, where
            assert set(engine) == held, (where, "sessions")
            for c, made in zip(codes, page["calls"], strict=True):
                key = session_name(doc, c)
                at = (where, "session", key)
                if not made["records"]:
                    assert key not in engine, at
                    continue
                checked += 1
                nested += sum(e["depth"] > 0 for e in made["entries"])
                included += sum(e["verdict"] == "included" for e in made["entries"])
                assert_matches_engine_row(made["total"], engine[key], at)
                oracle = figures_of(doc, [i for i in range(doc["rows"]) if doc["columns"]["session"][i] == c])
                assert_figures_equal(made["total"], oracle, at)
                assert made["records"] == engine[key]["records"] == len(made["entries"]), at
                assert sum(e["verdict"] == "included" for e in made["entries"]) == \
                    engine[key]["included_in_parent_records"], (at, "included")
                for basis in BASES:
                    parts = [int(e["figures"][basis]) for e in made["entries"] if e["figures"][basis] is not None]
                    want = made["total"][basis]
                    assert (sum(parts) if parts else None) == (None if want is None else int(want)), (at, basis)
                assert len({e["row"] for e in made["entries"]}) == len(made["entries"]), (at, "each record once")
        assert checked > 0 and nested > 0 and included > 0, "no nested or included record: the check proves too little"


@pytest.mark.parametrize(("config", "zone"), MATRIX)
def test_the_session_list_for_every_period_equals_the_oracle_and_the_overview(config, zone, tmp_path_factory):
    require_node()
    tz, book, synth = config
    with pinned_local_zone(ZONES[zone][0]):
        compared = 0
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("list-conformance")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth) + f" zone={zone}"
            out = tmp / "site"
            code, said = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
            assert code == 0, said
            doc = page_view(paths, tz, synth, book_file)
            days = dates_of(engine_summary(paths, "day", tz, synth, book_file))
            periods = periods_for(days)
            actions = [{"ctl": "sessions-synthetic", "check": synth}] if synth else []
            ends = []
            for spec, _ in periods:
                actions += period_actions(spec)
                ends.append(len(actions) - 1)
            direct = [{"fn": "sessionList", "arg": {"period": spec, "includeSynthetic": synth}}
                      for spec, _ in periods]
            page = run_page(out, [spec for spec, _ in periods], ZONES[zone][0], actions=actions or None,
                            calls=direct)
            assert page["error"] is None, (where, page["error"])
            engine = engine_session_rows(paths, synth, book_file)
            for (spec, (frm, to)), end, again, overview in zip(periods, ends, page["calls"], page["overviews"],
                                                               strict=True):
                at = (where, "period", json.dumps(spec, sort_keys=True))
                drawn = page["steps"][end]["sessions"]["list"] if actions else again
                assert {k: v for k, v in drawn.items() if k != "config"} == \
                    {k: v for k, v in again.items() if k != "config"}, (at, "the controls and the engine call agree")
                assert drawn["config"]["period"]["mode"] == spec["mode"], at
                members = rows_in(doc, frm, to, synth)
                groups: dict = {}
                for i in members:
                    groups.setdefault(labels_of(doc, "session", i)[0], []).append(i)
                assert {line["label"] for line in drawn["lines"]} == set(groups), (at, "sessions")
                for line in drawn["lines"]:
                    assert_figures_equal(line["figures"], figures_of(doc, groups[line["label"]]), (at, line["label"]))
                    compared += 1
                assert_figures_equal(drawn["total"], figures_of(doc, members), (at, "total"))
                summed = add_up([line["figures"] for line in drawn["lines"]], figures_of(doc, []))
                for key in SUMMED:
                    assert summed[key] == drawn["total"][key], (at, "lines add up", key)
                check_against_overview({"total": drawn["total"]}, overview["totals"], at)
                if frm is None:                       # the whole input: each line is the engine's session row
                    for line in drawn["lines"]:
                        key = None if line["label"] == "(none)" else line["label"]
                        assert_matches_engine_row(line["figures"], engine[key], (at, "engine", line["label"]))
        assert compared > 0


def test_a_wrong_drill_figure_is_named_by_session_and_basis():
    base = {"records": 1, "tokens": {"input": 1}, "metered": "1000000000", "api_equivalent": None, "unstated": None,
            "estimate": None, "complete": {"metered": True, "api_equivalent": True, "unstated": True},
            "unknown": 0, "estimate_lower_bound": False}
    row = {"records": 1, "tokens": {"input": 1}, "unknown_cost_records": 0,
           "reported": {"metered": {"cost_usd": 2.0, "records": 1, "complete": True}},
           "estimate": {"cost_usd": 0.0, "lower_bound": False}}
    with pytest.raises(AssertionError) as caught:
        assert_matches_engine_row(base, row, ("set=demo", "session", "run-9"))
    assert "run-9" in str(caught.value) and "metered" in str(caught.value)
