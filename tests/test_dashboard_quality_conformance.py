"""Conformance for the Quality screen: its figures equal the engine's, per project, agent and model.

For every input set, in both pinned zones and every configuration, the page's groups (each
project, agent and model value, and the explicit rows) hold the engine's own figures: the group
as a whole and each grade of it (a grade 1 to 5, or ungraded), per basis, counts included. The
reference folds the engine's current records through the engine's per-record rule
(``summary._add``) by project, agent, model and the engine's latest grade, so no number here is
the page's or the dashboard builder's. Agent and model groups are also compared with
``alr summary --by agent|model|project --json`` itself, and project groups also with the by-tag
row ``project:<value>`` (a reserved key moves the shares as the tag rows do). The
ungraded share is checked per basis, from the engine's costs. A failure names the set, the zone,
the dimension, the group, the grade and the figure.
"""

from __future__ import annotations

import json
import re

import pytest
from dashboard_conformance import engine_summary
from dashboard_page_support import ZONES, pinned_local_zone, require_node, run, run_page
from dashboard_pivot_conformance import (
    BASES,
    ENGINE_BASIS,
    assert_matches_engine_row,
    reserved_label,
)
from dashboard_quality_support import (
    BUCKETS,
    DIMS,
    NONE,
    engine_quality,
    label_of,
    quality_files,
    quality_tables,
)
from dashboard_sets import build_sets
from test_dashboard_conformance_suite import label, page_view, prepare
from test_dashboard_overview_conformance import flags_for

SETS = [*build_sets(), ("quality-graded", lambda d: quality_files(d))]
CONFIGS = [("local", False, False), ("utc", True, True), ("local", True, True), ("utc", False, False)]
MATRIX = [pytest.param(c, z, id=f"tz={c[0]}|book={c[1]}|synthetic={c[2]}|zone={z}")
          for z in ZONES for c in CONFIGS]
SHARE_COLUMN = {"metered": 5, "api_equivalent": 7, "unstated": 9}


def cost_of(row, basis):
    fig = None if row is None else row["reported"].get(ENGINE_BASIS[basis])
    return None if fig is None else fig["cost_usd"]


def check_share(cell, whole_row, part_row, basis, at):
    """The ungraded share the page prints is the engine's ungraded cost over its cost, one basis."""
    whole, part = cost_of(whole_row, basis), cost_of(part_row, basis)
    if whole is None or whole == 0:
        assert cell == "n/a", (at, "share", cell)
        return
    # the dollars are totals, so shown to the cent: within half a cent of the engine's
    found = re.match(r"(\d+\.\d)% \(\$(-?\d+\.\d{2}) of \$(-?\d+\.\d{2})\)$", cell)
    assert found, (at, "share", cell)
    assert abs(float(found.group(1)) - 100 * (part or 0.0) / whole) <= 0.06, (at, "share", cell)
    assert abs(float(found.group(3)) - whole) <= 5e-3 + 1e-9 * whole_row["records"], (at, "whole", cell)
    assert abs(float(found.group(2)) - (part or 0.0)) <= 5e-3 + 1e-9 * whole_row["records"], (at, "part", cell)


def check_group(group, rows, at):
    """One page group equals the engine's rows for the same records (whole, and each grade)."""
    assert_matches_engine_row(group["figures"], rows["all"], at)
    assert group["records"] == rows["all"]["records"], (at, "records")
    ungraded = rows["u"]["records"] if "u" in rows else 0
    assert group["ungraded"] == ungraded and group["graded"] == rows["all"]["records"] - ungraded, (at, "graded")
    for bucket in BUCKETS:
        mine = group["grades"][bucket]
        if bucket in rows:
            assert_matches_engine_row(mine["figures"], rows[bucket], (*at, "grade", bucket))
            assert mine["records"] == rows[bucket]["records"], (*at, "grade", bucket)
        else:
            assert mine["records"] == 0, (*at, "grade", bucket)
    assert group["ungraded_figures"]["records"] == ungraded, (at, "ungraded figures")
    if "u" in rows:
        assert_matches_engine_row(group["ungraded_figures"], rows["u"], (*at, "ungraded"))


def tag_row_name(label):
    """The engine's by-tag row of a project group's page label, or None for the no-project group.

    The page quotes the empty value (and the words it uses for explicit rows) as a JSON string,
    so the group ``""`` is the tag ``project:``.
    """
    if label == "(untagged)":
        return None
    value = json.loads(label) if label.startswith('"') else label
    return f"project:{value}"


def check_project_tag_row(group, label, tag_rows, at):
    """Every project value row, the empty value and ``(ambiguous)`` included, equals the by-tag
    row, shares read on both; a row the engine does not have is a failure, never a skip."""
    name = tag_row_name(label)
    if name is None:
        return
    assert name in tag_rows, (*at, "the engine's by-tag rows have no", name)
    assert_matches_engine_row(group["figures"], tag_rows[name], (*at, "tag row"))


def added(groups, basis):
    parts = [int(g["figures"][basis]) for g in groups if g["figures"][basis] is not None]
    return sum(parts) if parts else None


@pytest.mark.parametrize(("config", "zone"), MATRIX)
def test_the_quality_figures_equal_the_engines_per_project_agent_and_model(config, zone, tmp_path_factory):
    require_node()
    tz, book, synth = config
    with pinned_local_zone(ZONES[zone][0]):
        compared = graded = 0
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("quality-conformance")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth) + f" zone={zone}"
            out = tmp / "site"
            code, said = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
            assert code == 0, said
            doc = page_view(paths, tz, synth, book_file)
            page = run_page(out, None, ZONES[zone][0], calls=[{"fn": "quality", "arg": None}])
            assert page["error"] is None, (where, page["error"])
            view = page["calls"][0]
            shown = quality_tables(page["tree"])
            engine = engine_quality(paths, synth, book_file)
            whole = engine["total"].get("all")
            assert view["records"] == doc["rows"] == (whole["records"] if whole else 0), (where, "records")
            if whole is not None:
                assert_matches_engine_row(view["total"]["figures"], whole, (where, "total"))
            by_cli = {
                "agent": {(NONE if r["key"] == NONE else label_of(r["key"])): r for r in
                          engine_summary(paths, "agent", tz, synth, book_file)["rows"]},
                "model": {(NONE if r["key"] == NONE else label_of(r["key"])): r for r in
                          engine_summary(paths, "model", tz, synth, book_file)["rows"]},
                "project": {reserved_label(r["key"]): r for r in
                            engine_summary(paths, "project", tz, synth, book_file)["rows"]},
            }
            # the second check of a project group: the by-tag row, shares read on both
            tag_rows = {r["key"]: r for r in engine_summary(paths, "tag", tz, synth, book_file)["rows"]
                    if r["key"].startswith("project:")}
            for dim, made in zip(DIMS, view["dims"], strict=True):
                assert made["id"] == dim
                groups = {g["label"]: g for g in made["groups"]}
                assert len(groups) == len(made["groups"]), (where, dim, "a group twice")
                assert set(groups) == set(engine[dim]), (where, dim, "groups")
                summary = {row[0]: row for row in shown[f"Quality by {dim}: summary"][1:-1]}
                for key, group in groups.items():
                    at = (where, dim, key)
                    check_group(group, engine[dim][key], at)
                    compared += 1
                    graded += group["graded"]
                    if key in summary:                  # only the first groups are drawn; all are in the view
                        for basis, column in SHARE_COLUMN.items():
                            check_share(summary[key][column], engine[dim][key]["all"], engine[dim][key].get("u"),
                                        basis, (*at, basis))
                    # the same group as the engine's own summary row
                    cli = by_cli[dim].get(key)
                    if cli is None:
                        raise AssertionError((at, "the engine's summary has no such row"))
                    assert_matches_engine_row(group["figures"], cli, (*at, "alr summary"))
                    if dim == "project":
                        check_project_tag_row(group, key, tag_rows, at)
                # every record is in exactly one group: the groups add up to the total, per basis
                for basis in BASES:
                    want = None if whole is None else cost_of_nano(view["total"]["figures"], basis)
                    assert added(made["groups"], basis) == want, (where, dim, basis, "groups add up")
                assert sum(g["records"] for g in made["groups"]) == view["records"], (where, dim)
        assert compared > 0 and graded > 0, "no graded record was compared: the check proves too little"


def cost_of_nano(figures, basis):
    return None if figures[basis] is None else int(figures[basis])


def test_a_wrong_group_figure_is_named_by_dimension_group_and_grade():
    row = {"records": 1, "tokens": {"input": 1}, "unknown_cost_records": 0,
           "reported": {"metered": {"cost_usd": 2.0, "records": 1, "complete": True}},
           "estimate": {"cost_usd": 0.0, "lower_bound": False}}
    bad = {"records": 1, "tokens": {"input": 1}, "metered": "1000000000", "api_equivalent": None, "unstated": None,
           "estimate": None, "complete": {"metered": True, "api_equivalent": True, "unstated": True},
           "unknown": 0, "estimate_lower_bound": False}
    with pytest.raises(AssertionError) as caught:
        assert_matches_engine_row(bad, row, ("set=demo", "agent", "agent-9", "grade", "4"))
    assert "agent-9" in str(caught.value) and "metered" in str(caught.value)
    with pytest.raises(AssertionError) as caught:
        check_share("12.5% ($0.25 of $2.00)", {"records": 1, **row}, {"records": 1, **row}, "metered",
                    ("set=demo", "model", "model-a", "metered"))
    assert "model-a" in str(caught.value) and "share" in str(caught.value)


def _tag_row(cost):
    return {"records": 1, "tokens": {"input": 1}, "unknown_cost_records": 0,
            "reported": {"metered": {"cost_usd": cost, "records": 1, "complete": True}},
            "estimate": {"cost_usd": 0.0, "lower_bound": False}}


def _group(metered):
    return {"figures": {"records": 1, "tokens": {"input": 1}, "metered": metered, "api_equivalent": None,
                        "unstated": None, "estimate": None,
                        "complete": {"metered": True, "api_equivalent": True, "unstated": True},
                        "unknown": 0, "estimate_lower_bound": False}}


def test_the_empty_project_value_is_checked_against_its_tag_row_not_skipped():
    assert tag_row_name('""') == "project:"
    assert tag_row_name("(ambiguous)") == "project:(ambiguous)"
    assert tag_row_name("alpha") == "project:alpha"
    assert tag_row_name("(untagged)") is None
    tag_rows = {"project:": _tag_row(2.0)}
    at = ("set=demo", "project", '""')
    check_project_tag_row(_group("2000000000"), '""', tag_rows, at)
    with pytest.raises(AssertionError) as caught:
        check_project_tag_row(_group("1000000000"), '""', tag_rows, at)      # a wrong figure of the empty value
    assert "tag row" in str(caught.value) and "metered" in str(caught.value)


def test_a_project_group_with_no_tag_row_fails_and_only_the_no_project_group_is_exempt():
    at = ("set=demo", "project", "alpha")
    with pytest.raises(AssertionError) as caught:
        check_project_tag_row(_group("2000000000"), "alpha", {}, at)
    assert "project:alpha" in str(caught.value)
    with pytest.raises(AssertionError):
        check_project_tag_row(_group("2000000000"), '""', {}, at)
    check_project_tag_row(_group("2000000000"), "(untagged)", {}, at)
