"""Conformance for the breakdown, set by set, configuration by configuration, period by period, zone by zone.

For every input set and configuration of the main suite, under a pinned local zone west of UTC and
then one east of it: the breakdown by each single dimension equals ``alr summary --json --by`` where
the viewer groups the same way, the other dimensions equal an oracle that is plain Python over the
dense columns, and the page's own pivot (run under node) equals the oracle exactly, for the whole
input and for a day, a week, a month and a custom range. The column totals equal the row totals and
the grand total equals the Overview's figures. A failure names the set, configuration, zone, period,
dimension, group and figure.
"""

from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

import pytest
from dashboard_conformance import engine_summary
from dashboard_overview_conformance import dates_of, engine_period, periods_for
from dashboard_page_support import ZONES, pinned_local_zone, require_node, run, run_page
from dashboard_pivot_conformance import (
    ALL_DIMS,
    BASES,
    ENGINE_BASIS,
    ENGINE_DIMS,
    MONEY,
    assert_close,
    assert_figures_equal,
    assert_matches_engine_row,
    figures_of,
    labels_of,
    money_usd,
    py_groups,
    reads_shares,
    reserved_engine_equality,
    reserved_engine_relation,
    rows_in,
    week_month_rows,
)
from dashboard_sets import build_sets
from test_dashboard_conformance_suite import CONFIGS, label, page_view, prepare
from test_dashboard_overview_conformance import flags_for

from alr_emit.record import TOKEN_KEYS

SETS = build_sets()
MATRIX = [pytest.param(name, build, tz, book, synth,
                       id=f"{name}|tz={tz}|book={'yes' if book else 'no'}|synthetic={'yes' if synth else 'no'}")
          for (name, build), (tz, book, synth) in itertools.product(SETS, CONFIGS)]


@pytest.fixture(params=list(ZONES), autouse=True)
def zone(request):
    """``--tz local`` is a pinned zone here, west of UTC and then east of it."""
    with pinned_local_zone(ZONES[request.param][0]):
        yield request.param


def assert_total_matches_period(figures, want, where):
    """A group's figures equal ``engine_period``: the engine's day rows added over the period."""
    assert figures["records"] == want["records"], (where, "records")
    assert figures["tokens"] == want["tokens"], (where, "tokens")
    for basis in BASES:
        fig = want["reported"].get({"api_equivalent": "api-equivalent"}.get(basis, basis))
        assert_close(money_usd(figures[basis]), None if fig is None else fig["cost"], (where, basis),
                     figures["records"])
        assert figures["complete"][basis] == (True if fig is None else fig["complete"]), (where, basis)
    assert figures["unknown"] == want["unknown"], (where, "unknown")
    assert_close(money_usd(figures["estimate"]) or 0.0, want["est"], (where, "estimate"), figures["records"])
    assert figures["estimate_lower_bound"] == want["lower"], (where, "lower bound")


# ---- the oracle against the engine (no node)

@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_the_oracle_equals_alr_summary_for_every_dimension_the_viewer_groups(name, build, tz, book, synth,
                                                                              tmp_path, zone):
    paths, book_file = prepare(tmp_path, build, book)
    where = label(name, tz, book, synth) + f" zone={zone}"
    doc = page_view(paths, tz, synth, book_file)
    day_summary = engine_summary(paths, "day", tz, synth, book_file)
    for dim in ENGINE_DIMS:
        summary = day_summary if dim == "day" else engine_summary(paths, dim, tz, synth, book_file)
        groups = py_groups(doc, [dim], include_synthetic=True)
        assert {k[0] for k in groups} == {r["key"] for r in summary["rows"]}, (where, dim)
        for row in summary["rows"]:
            assert_matches_engine_row(groups[(row["key"],)], row, (where, dim, row["key"]))
    tag_summary = engine_summary(paths, "tag", tz, synth, book_file)
    for dim in ("project", "task", "client", "cost_center"):
        groups = py_groups(doc, [dim], include_synthetic=True)
        # first: equal to ``alr summary --by <dim>``, the ambiguous and no-value rows included
        reserved_engine_equality(doc, dim, groups, engine_summary(paths, dim, tz, synth, book_file),
                                 (where, dim))
        # second: the reserved row, shares read, is the tag row ``key:value``
        reserved_engine_relation(doc, dim, groups, tag_summary, (where, dim))
    for dim in ("week", "month"):
        groups = py_groups(doc, [dim], include_synthetic=True)
        want = week_month_rows(day_summary, dim)
        assert {k[0] for k in groups} == set(want), (where, dim)
        for key, row in want.items():
            assert_matches_engine_row(groups[(key,)], row, (where, dim, key))
    for spec, (frm, to) in periods_for(dates_of(day_summary)):
        everything = figures_of(doc, rows_in(doc, frm, to, True))
        assert_total_matches_period(everything, engine_period(day_summary, frm, to),
                                    f"{where} period={json.dumps(spec, sort_keys=True)}")


@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_the_per_tag_totals_equal_alr_summary_by_tag_per_basis(name, build, tz, book, synth, tmp_path, zone):
    """Every engine tag row, ``<key>:(ambiguous)`` included, is a tag group of the document, and its
    totals per basis (cost, bookings, completeness) equal it, the engine's shares included (a share
    added is a booking of its basis there); an ambiguous record is in that row only."""
    paths, book_file = prepare(tmp_path, build, book)
    where = label(name, tz, book, synth) + f" zone={zone}"
    doc = page_view(paths, tz, synth, book_file)
    summary = engine_summary(paths, "tag", tz, synth, book_file)
    c = doc["columns"]
    members: dict[str, list[int]] = {}
    for i in range(doc["rows"]):
        for tag in labels_of(doc, "tag", i):
            members.setdefault(tag, []).append(i)
    assert set(members) == {r["key"] for r in summary["rows"]}, (where, "tag rows")
    for row in summary["rows"]:
        rows = members[row["key"]]
        at = (where, "tag", row["key"])
        assert_matches_engine_row(figures_of(doc, rows, shares=True), row, at)
        for basis in BASES:
            fig = row["reported"].get(ENGINE_BASIS[basis])
            bookings = sum(c["bk_" + basis][i] + (c["sh_add_" + basis][i] is not None) for i in rows)
            assert bookings == (0 if fig is None else fig["records"]), (at, basis)
    for key in ("project", "task", "client", "cost_center"):
        for i in range(doc["rows"]):
            if c["rk_" + key][i] == -2:
                held = [t for t in labels_of(doc, "tag", i) if t.startswith(key + ":")]
                assert held == [f"{key}:(ambiguous)"], (where, key, i, held)


def test_the_per_tag_sets_hold_ambiguous_rows(tmp_path):
    """The per-tag check above is not vacuous: the seeded random sets give the engine
    ``<key>:(ambiguous)`` rows."""
    found = []
    for n, (name, build) in enumerate(s for s in SETS if s[0].startswith("random:")):
        directory = tmp_path / str(n)
        directory.mkdir()
        paths, _ = prepare(directory, build, False)
        found += [(name, r["key"]) for r in engine_summary(paths, "tag", "utc")["rows"]
                  if r["key"].endswith(":(ambiguous)")]
    assert found


# ---- the page against the oracle and the Overview (node)

CROSS = [
    {"down": ["agent", "model"], "across": "day", "measure": "records"},
    {"down": ["model"], "across": "project", "measure": "metered"},
    {"down": ["project", "agent"], "across": "harness", "measure": "records"},
    {"down": ["day"], "across": "outcome", "measure": "records"},
    {"down": ["tag"], "across": "month", "measure": "records"},
    {"down": ["session"], "across": "week", "measure": "records"},
]


def sums_to(parts, total, where, money=True):
    """The parts' figures add up to ``total`` in every measure (money as exact integers).

    ``money`` false: the counts and tokens only (one side reads the shares and the other does
    not, so their money differs by the shares moved)."""
    for key in ("records", "unknown", "graded"):
        assert sum(p[key] for p in parts) == total[key], (where, key)
    for kind in TOKEN_KEYS:
        assert sum(p["tokens"][kind] for p in parts) == total["tokens"][kind], (where, kind)
    if not money:
        return
    for money in MONEY:
        known = [int(p[money]) for p in parts if p[money] is not None]
        assert (str(sum(known)) if known else None) == total[money], (where, money)


def check_cross(result, doc, synth, where):
    """The column totals equal the row totals and the grand total.

    A record is in one row and one column except under a tag dimension (it is in each of its
    tags), where totals overlap: then only the direction that does not overlap is added up. A
    group of a tag or reserved key reads the shares and the grand total does not: where only one
    side of a sum reads them, the counts and tokens are added up and the money is not.
    """
    cfg = result["config"]
    down_overlaps, across_overlaps = "tag" in cfg["down"], cfg["across"] == "tag"
    down_shares = reads_shares(cfg["down"])
    across_shares = cfg["across"] is not None and reads_shares([cfg["across"]])
    cell_shares = down_shares or across_shares
    total = result["total"]
    rows = [r["figures"] for r in result["lines"]]
    cols = [c["figures"] for c in result["cols"]]
    if down_overlaps:
        assert sum(r["records"] for r in rows) >= total["records"], (where, "rows")
    else:
        sums_to(rows, total, (where, "rows"), money=not down_shares)
    if across_overlaps:
        assert sum(c["records"] for c in cols) >= total["records"], (where, "columns")
    else:
        sums_to(cols, total, (where, "columns"), money=not across_shares)
    if not across_overlaps:
        for row in result["lines"]:
            sums_to([c for c in row["cells"] if c is not None], row["figures"], (where, row["labels"], "cells"),
                    money=cell_shares == down_shares)
    if not down_overlaps:
        for i, col in enumerate(result["cols"]):
            sums_to([r["cells"][i] for r in result["lines"] if r["cells"][i] is not None], col["figures"],
                    (where, col["label"], "cells"), money=cell_shares == across_shares)
    oracle = py_groups(doc, [cfg["across"]], None, None, cfg["includeSynthetic"])
    for col in result["cols"]:
        assert_figures_equal(col["figures"], oracle[(col["label"],)], (where, "column", col["label"]))


@pytest.mark.parametrize("config", CONFIGS, ids=lambda c: f"tz={c[0]}|book={c[1]}|synthetic={c[2]}")
def test_the_running_pivot_equals_the_oracle_the_engine_and_the_overview(config, tmp_path_factory, zone):
    require_node()
    tz, book, synth = config
    for name, build in SETS:
        tmp = tmp_path_factory.mktemp("pivot")
        paths, book_file = prepare(tmp, build, book)
        where = label(name, tz, book, synth) + f" zone={zone}"
        out = tmp / "site"
        code, text = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
        assert code == 0, text
        doc = page_view(paths, tz, synth, book_file)
        day_summary = engine_summary(paths, "day", tz, synth, book_file)
        periods = periods_for(dates_of(day_summary))
        wanted = [{"down": [dim], "period": spec, "includeSynthetic": synth}
                  for spec, _ in periods for dim in ALL_DIMS]
        wanted += [{**c, "includeSynthetic": synth} for c in CROSS]
        page = run_page(out, [spec for spec, _ in periods], ZONES[zone][0], pivots=wanted)
        assert page["error"] is None, (where, page["error"])
        shown = iter(page["pivots"])
        for (spec, (frm, to)), overview in zip(periods, page["overviews"], strict=True):
            at = f"{where} period={json.dumps(spec, sort_keys=True)}"
            for dim in ALL_DIMS:
                result = next(shown)["result"]
                oracle = py_groups(doc, [dim], frm, to, synth)
                got = {tuple(r["labels"]): r["figures"] for r in result["lines"]}
                assert set(got) == set(oracle), (at, dim, "groups")
                for key, figures in got.items():
                    assert_figures_equal(figures, oracle[key], (at, dim, key))
                assert_figures_equal(result["total"], figures_of(doc, rows_in(doc, frm, to, synth)), (at, dim, "total"))
                if dim not in ("tag",):
                    assert sum(f["records"] for f in got.values()) == result["total"]["records"], (at, dim)
                # the grand total equals the Overview's figures for the same period
                totals = overview["totals"]
                assert result["total"]["records"] == totals["records"], (at, dim, "overview records")
                assert result["total"]["tokens"] == totals["tokens"], (at, dim, "overview tokens")
                for basis in BASES:
                    assert_close(money_usd(result["total"][basis]), totals["bases"][basis]["cost"],
                                 (at, dim, basis, "overview"), totals["records"])
                    assert result["total"]["complete"][basis] == totals["bases"][basis]["complete"], (at, dim, basis)
                assert result["total"]["unknown"] == totals["unknown"], (at, dim, "overview unknown")
                assert_close(money_usd(result["total"]["estimate"]) or 0.0, totals["estimate"]["cost"] or 0.0,
                             (at, dim, "overview estimate"), totals["records"])
                assert result["total"]["estimate_lower_bound"] == totals["estimate"]["lower_bound"], (at, dim)
                if frm is None and dim in ENGINE_DIMS:
                    summary = day_summary if dim == "day" else engine_summary(paths, dim, tz, synth, book_file)
                    assert {k[0] for k in got} == {r["key"] for r in summary["rows"]}, (at, dim, "engine groups")
                    for row in summary["rows"]:
                        assert_matches_engine_row(got[(row["key"],)], row, (at, dim, row["key"], "engine"))
        for config_ in CROSS:
            result = next(shown)["result"]
            at = f"{where} cross={json.dumps(config_, sort_keys=True)}"
            check_cross(result, doc, synth, at)
            oracle = py_groups(doc, config_["down"], None, None, synth)
            got = {tuple(r["labels"]): r["figures"] for r in result["lines"]}
            assert set(got) == set(oracle), (at, "groups")
            for key, figures in got.items():
                assert_figures_equal(figures, oracle[key], (at, key))


def test_every_dimension_of_the_page_is_in_the_conformance_matrix():
    source = (Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text()
    block = source[source.index("var DIMENSIONS = ["):source.index("function dimension(id)")]
    assert set(re.findall(r'\{ id: "([a-z_]+)"', block)) == set(ALL_DIMS)


def test_a_wrong_pivot_figure_is_named_by_group_and_figure():
    base = {"records": 1, "tokens": {k: 0 for k in TOKEN_KEYS}, "metered": "100", "api_equivalent": None,
            "unstated": None, "estimate": None, "complete": {b: True for b in BASES},
            "estimate_lower_bound": False, "unknown": 0, "turns": None, "wall_ms": None, "graded": 0,
            "grade_sum": None, "tokens_unsafe": [], "allocated_shares": 0, "over_share": 0}
    with pytest.raises(AssertionError) as caught:
        assert_figures_equal({**base, "metered": "101"}, base, ("set=demo", "model", ("m",)))
    text = str(caught.value)
    assert "set=demo" in text and "model" in text and "metered" in text
