"""Conformance for the Breakdown's controls and filters.

For every input set and a spread of configurations, a matrix of control and filter settings is
made on the running page the way a reader makes it (through its controls), and each result is
checked three ways: the table, the CSV and the figures equal the pivot engine called directly with
the same configuration (``ALR_DASH.breakdown`` in a second run, which draws nothing, so a table
the drawing changes is caught); the groups and their figures equal an oracle
that is plain Python over the dense columns, with the same filters; and, with no filter, the grand
total equals the Overview's for the same period. The matrix runs under a pinned zone west of UTC,
and a slice of it under one east of it. In both zones the day, week and month pickers offer exactly
the groups the engine makes for the same data, and, for each dimension a record is in exactly one
group of, the single-value filters (every value, and none, untagged and ambiguous) add up to the
unfiltered total and to the Overview's. A failure names the set, configuration, zone,
scenario, group and figure.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest
from dashboard_conformance import engine_summary
from dashboard_overview_conformance import dates_of, periods_for
from dashboard_page_support import (
    PAGE_DIMENSIONS,
    ZONES,
    pinned_local_zone,
    require_node,
    run,
    run_page,
    text_of,
    walk,
)
from dashboard_pivot_conformance import (
    ALL_DIMS,
    BASES,
    DICT_DIMS,
    MONEY,
    RESERVED_DIMS,
    assert_close,
    assert_figures_equal,
    figures_of,
    monday,
    money_usd,
    py_groups,
    rows_in,
    text,
)
from dashboard_sets import build_sets

from alr_emit.record import TOKEN_KEYS
from test_dashboard_conformance_suite import label, page_view, prepare
from test_dashboard_overview_conformance import flags_for

SETS = build_sets()
# (tz, price book, include synthetic records in the build): a build with synthetic records and one
# without, both zones, with and without a price book.
CONFIGS = [("local", False, False), ("utc", True, True), ("local", True, True), ("utc", False, False)]
PAGE_ORDER = ["project", "task", "client", "cost_center", "work_type", "credential", "agent", "model", "provider", "harness",
              "harness_version", "task_class", "outcome", "session", "tag", "day", "week", "month"]
NTH = ("nth", 0)
# the slice run east of UTC as well: a build cut in the local zone and one cut in UTC
EAST_SLICE = [CONFIGS[0], CONFIGS[1]]
TIME_PICKERS = ("day", "week", "month")
# the dimensions a record is in exactly one group of (a record is in every one of its tags, so the
# tag dimension is left out: its groups overlap)
PARTITIONS = (*RESERVED_DIMS, *DICT_DIMS, *TIME_PICKERS)
SUMMED = ("records", "tokens", "unknown", "estimate_lower_bound", "complete", "not_exact_records", *MONEY,
          "turns", "wall_ms", "graded", "grade_sum")


def config_id(config):
    return f"tz={config[0]}|book={config[1]}|synthetic={config[2]}"


MATRIX = ([pytest.param(c, "west", id=f"{config_id(c)}|zone=west") for c in CONFIGS]
          + [pytest.param(c, "east", id=f"{config_id(c)}|zone=east") for c in EAST_SLICE])
BOTH_ZONES = [pytest.param(c, z, id=f"{config_id(c)}|zone={z}") for z in ZONES for c in EAST_SLICE]


class Driver:
    """Builds the actions that move the page's controls from one setting to the next, minimally."""

    def __init__(self, latest):
        self.latest = latest
        self.actions: list[dict] = []
        self.ends: list[int] = []
        self.now = {"rows-1": "project", "rows-2": "none", "columns": "none", "measure": "records",
                    "synthetic": False, "breakdown-mode": "all", "breakdown-anchor": latest,
                    "breakdown-from": latest, "breakdown-to": latest}
        self.filtered: dict[str, object] = {}

    def set(self, ctl, value):
        if self.now[ctl] != value:
            self.actions.append({"ctl": ctl, "check": value} if ctl == "synthetic" else {"ctl": ctl, "set": value})
            self.now[ctl] = value

    def pick(self, dim, how):
        self.actions.append({"ctl": f"filter-toggle:{dim}", "click": True})
        if how[0] == "nth":
            self.actions.append({"ctlPrefix": f"filter-opt:{dim}:", "nth": how[1], "click": True})
        else:                                   # ("code", code, search text): narrow the list, then pick
            self.actions.append({"ctl": f"filter-search:{dim}", "set": how[2]})
            self.actions.append({"ctl": f"filter-opt:{dim}:{how[1]}", "click": True})
            self.actions.append({"ctl": f"filter-search:{dim}", "set": ""})
        self.actions.append({"ctl": f"filter-toggle:{dim}", "click": True})

    def scenario(self, down, across=None, measure="records", synth=False, period=None, filters=None):
        filters = filters or {}
        for dim in [d for d in self.filtered if self.filtered[d] != filters.get(d)]:
            self.actions.append({"ctl": f"filter-clear:{dim}", "click": True})
            del self.filtered[dim]
        self.set("rows-1", down[0])
        self.set("rows-2", down[1] if len(down) > 1 else "none")
        self.set("columns", across or "none")
        self.set("synthetic", synth)
        period = period or {"mode": "all"}
        self.set("breakdown-mode", period["mode"])
        for key, ctl in (("anchor", "breakdown-anchor"), ("from", "breakdown-from"), ("to", "breakdown-to")):
            if key in period:
                self.set(ctl, period[key])
        for dim, how in filters.items():
            if dim not in self.filtered:
                self.pick(dim, how)
                self.filtered[dim] = how
        self.actions.append({"ctl": "measure", "set": measure})           # last, so every scenario ends in a draw
        self.now["measure"] = measure
        self.ends.append(len(self.actions) - 1)


def scenarios(periods):
    """(name, kwargs) for the matrix; ``periods`` are the page's period specs for the input."""
    out = []
    for i, dim in enumerate(PAGE_ORDER):                       # each single row dimension with one filter
        other = PAGE_ORDER[(i + 5) % len(PAGE_ORDER)]
        out.append((f"single:{dim}+filter:{other}", dict(down=[dim], filters={other: NTH})))  # noqa: C408
        if i % 3 == 0:
            out.append((f"single:{dim}+own-filter", dict(down=[dim], filters={dim: NTH})))  # noqa: C408
    for dim in (*RESERVED_DIMS, "tag"):                        # the explicit values, picked by name
        out.append((f"untagged:{dim}", dict(down=["agent"], filters={dim: ("code", -1, "(untagged)")})))  # noqa: C408
    for dim in RESERVED_DIMS:
        out.append((f"ambiguous:{dim}", dict(down=["model"], filters={dim: ("code", -2, "(ambiguous)")})))  # noqa: C408
    for dim in DICT_DIMS:
        out.append((f"none:{dim}", dict(down=["day"], filters={dim: ("code", -1, "(none)")})))  # noqa: C408
    out += [
        ("two rows + column", dict(down=["agent", "model"], across="day", measure="metered",  # noqa: C408
                                   filters={"harness": NTH})),
        ("two rows + column, two filters", dict(down=["project", "agent"], across="harness",  # noqa: C408
                                                filters={"project": NTH, "model": NTH})),
        ("tag rows by month", dict(down=["tag"], across="month", measure="graded_share",  # noqa: C408
                                   filters={"outcome": NTH})),
        ("rows by tag column", dict(down=["session"], across="tag", measure="tokens_output")),  # noqa: C408
    ]
    for synth in (False, True):
        out.append((f"synthetic={synth}", dict(down=["agent", "model"], across="day", synth=synth,  # noqa: C408
                                                filters={"harness": NTH})))
        out.append((f"synthetic={synth}, no filter", dict(down=["model"], synth=synth)))  # noqa: C408
    for spec, _ in periods:
        out.append((f"period={json.dumps(spec, sort_keys=True)} + filter",
                    dict(down=["model"], period=spec, filters={"agent": NTH})))  # noqa: C408
        out.append((f"period={json.dumps(spec, sort_keys=True)}", dict(down=["agent"], period=spec)))  # noqa: C408
    return out


def key_label(dim, key, doc):
    """The label of a filter key, worked out from the dense document (not the page's picker)."""
    if dim in ("day", "week", "month"):
        return key
    code = int(key)
    if code == -2:
        return "(ambiguous)"
    if code == -1:
        return "(none)" if dim in DICT_DIMS else "(untagged)"
    if dim in RESERVED_DIMS:
        return text(doc["reserved_dicts"][dim][code])
    return text((doc["tag_dict"] if dim == "tag" else doc["dicts"][dim])[code])


def lines_of(result):
    return {tuple(r["labels"]): r["figures"] for r in result["lines"]}


def check_against_oracle(view, doc, where):
    cfg, result = view["config"], view["result"]
    period = cfg["period"]
    frm, to = ((None, None) if period["mode"] == "all" else (result["range"]["from"], result["range"]["to"]))
    filters = {dim: [key_label(dim, k, doc) for k in keys] for dim, keys in cfg["filters"].items()}
    oracle = py_groups(doc, cfg["down"], frm, to, cfg["includeSynthetic"], filters)
    got = lines_of(result)
    assert set(got) == set(oracle), (where, "groups")
    for key, figures in got.items():
        assert_figures_equal(figures, oracle[key], (where, key))
    members = rows_in(doc, frm, to, cfg["includeSynthetic"], filters)
    assert_figures_equal(result["total"], figures_of(doc, members), (where, "total"))
    if cfg["across"] is not None:
        columns = py_groups(doc, [cfg["across"]], frm, to, cfg["includeSynthetic"], filters)
        assert {(c["label"],) for c in result["cols"]} == set(columns), (where, "columns")
        for col in result["cols"]:
            assert_figures_equal(col["figures"], columns[(col["label"],)], (where, "column", col["label"]))
    return members


def check_against_overview(result, totals, where):
    """With no filter the grand total is the Overview's total for the same period."""
    total = result["total"]
    assert total["records"] == totals["records"], (where, "overview records")
    assert total["tokens"] == totals["tokens"], (where, "overview tokens")
    for basis in BASES:
        assert_close(money_usd(total[basis]), totals["bases"][basis]["cost"], (where, basis, "overview"),
                     totals["records"])
        assert total["complete"][basis] == totals["bases"][basis]["complete"], (where, basis, "overview complete")
    assert total["unknown"] == totals["unknown"], (where, "overview unknown")
    assert_close(money_usd(total["estimate"]) or 0.0, totals["estimate"]["cost"] or 0.0, (where, "overview estimate"),
                 totals["records"])


@pytest.mark.parametrize(("config", "zone"), MATRIX)
def test_the_controls_and_filters_equal_the_engine_the_oracle_and_the_overview(config, zone, tmp_path_factory):
    require_node()
    with pinned_local_zone(ZONES[zone][0]):
        check_the_matrix(config, zone, tmp_path_factory)


def check_the_matrix(config, zone, tmp_path_factory):
    tz, book, synth = config
    local = ZONES[zone][0]
    for name, build in SETS:
        tmp = tmp_path_factory.mktemp("view")
        paths, book_file = prepare(tmp, build, book)
        where = label(name, tz, book, synth) + f" zone={zone}"
        out = tmp / "site"
        code, said = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
        assert code == 0, said
        doc = page_view(paths, tz, synth, book_file)
        days = dates_of(engine_summary(paths, "day", tz, synth, book_file))
        periods = periods_for(days)
        latest = days[-1] if days else ""
        driver = Driver(latest)
        made = scenarios(periods)
        if not days:
            # A set with no records has no day, week or month: those pickers offer nothing, so a
            # scenario that picks one of their values cannot be made (the picker test proves the
            # empty list). Every other scenario still runs on the empty page.
            made = [(n, k) for n, k in made if not set(k.get("filters", {})) & set(TIME_PICKERS)]
        for _, kwargs in made:
            driver.scenario(**kwargs)
        page = run_page(out, [spec for spec, _ in periods], local, actions=driver.actions)
        assert page["error"] is None, (where, page["error"])
        views = [page["steps"][end]["view"] for end in driver.ends]
        direct = run_page(out, None, local, engine=[v["config"] for v in views])
        assert direct["error"] is None, (where, direct["error"])
        overviews = {json.dumps(spec, sort_keys=True): ov["totals"]
                     for (spec, _), ov in zip(periods, page["overviews"], strict=True)}
        kept = 0
        for (scenario, kwargs), view, again in zip(made, views, direct["engine"], strict=True):
            at = f"{where} scenario={scenario}"
            cfg = view["config"]
            assert cfg["down"] == kwargs["down"] and cfg["across"] == kwargs.get("across"), at
            assert cfg["measure"] == kwargs.get("measure", "records") and cfg["includeSynthetic"] == kwargs.get("synth", False), at
            assert set(cfg["filters"]) == set(kwargs.get("filters", {})), (at, "filters")
            assert all(len(keys) == 1 for keys in cfg["filters"].values()), (at, "one value each")
            # the table the controls made equals the engine called directly with the same configuration
            assert view["table"] == again["table"] and view["csv"] == again["csv"], (at, "table")
            assert view["result"] == again["result"], (at, "result")
            # the export is one row naming the view (a reserved label holds a comma, so its cell is
            # quoted), then exactly the engine's CSV
            first = io.StringIO(newline="")
            csv.writer(first).writerow(["Row dimensions: " + " then ".join(PAGE_DIMENSIONS[d] for d in cfg["down"])])
            assert view["viewCsv"].startswith(first.getvalue().rstrip("\r\n") + ",Column dimension: "), (at, "export")
            assert view["viewCsv"].endswith("\r\n" + again["csv"]), (at, "export")
            members = check_against_oracle(view, doc, at)
            kept += bool(cfg["filters"] and members)
            if not cfg["filters"] and cfg["includeSynthetic"] == synth:
                spec = kwargs.get("period", {"mode": "all"})
                check_against_overview(view["result"], overviews[json.dumps(spec, sort_keys=True)], at)
        if doc["rows"] > 3:
            assert kept > 0, (where, "no filtered scenario kept a record: the matrix would prove nothing")


def offered(tree, dim):
    """The labels a dimension's open picker lists, in its order, and the count line under its search."""
    picker = next(n for n in walk(tree) if n.get("class") == "picker"
                  and n["children"][0]["attrs"].get("data-ctl") == f"filter-toggle:{dim}")
    body = picker["children"][1]
    assert not body["hidden"], (dim, "the picker did not open")
    count = next(text_of(n) for n in walk(body) if n.get("class") == "note")
    return [text_of(n) for n in walk(body) if n.get("tag") == "li"], count


@pytest.mark.parametrize(("config", "zone"), BOTH_ZONES)
def test_the_time_pickers_offer_exactly_the_groups_the_engine_makes(config, zone, tmp_path_factory):
    """Each day, week and month picker lists the groups the pivot engine makes for that dimension
    over every record of the input, and those are the oracle's: never a key worked out from the
    picker's own list."""
    require_node()
    tz, book, synth = config
    local = ZONES[zone][0]
    with pinned_local_zone(local):
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("pickers")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth) + f" zone={zone}"
            out = tmp / "site"
            code, said = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
            assert code == 0, said
            doc = page_view(paths, tz, synth, book_file)
            page = run_page(out, None, local, actions=[{"ctl": f"filter-toggle:{dim}", "click": True}
                                                       for dim in TIME_PICKERS],
                            engine=[{"down": [dim], "includeSynthetic": True} for dim in TIME_PICKERS])
            assert page["error"] is None, (where, page["error"])
            for dim, made in zip(TIME_PICKERS, page["engine"], strict=True):
                groups = [line["labels"][0] for line in made["result"]["lines"]]
                assert groups == sorted(key[0] for key in py_groups(doc, [dim], include_synthetic=True)), \
                    (where, dim, "engine against the oracle")
                labels, count = offered(page["tree"], dim)
                assert count == f"{len(labels)} value(s).", (where, dim, count)
                assert labels == groups, (where, dim, labels, groups)


def single_values(doc, dim):
    """Every filter key of ``dim``, worked out from the dense document: each dictionary index with
    -1 (none or untagged) and, for a reserved key, -2 (ambiguous); each day, week or month held."""
    if dim in DICT_DIMS:
        return [str(c) for c in range(len(doc["dicts"][DICT_DIMS[dim]]))] + ["-1"]
    if dim in RESERVED_DIMS:
        return [str(c) for c in range(len(doc["reserved_dicts"][dim]))] + ["-1", "-2"]
    days = doc["dicts"]["day"]
    return sorted({d if dim == "day" else (monday(d) if dim == "week" else d[:7]) for d in days})


def known_sum(values):
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def add_up(parts, empty=None):
    """The figures of records that are in exactly one of ``parts``, added from the parts' own figures.

    With no parts (an input set with no records) the sum is ``empty``, the oracle's figures for no
    records (``figures_of(doc, [])``): zeroed tokens, no money, every basis complete. It is
    required then, so an empty sum is never compared as ``{}``.
    """
    if not parts:
        assert empty is not None, "an empty sum needs the zeroed figures to compare with"
        return dict(empty, not_exact_records=0)
    out = {"records": sum(p["records"] for p in parts), "unknown": sum(p["unknown"] for p in parts),
           "tokens": {k: sum(p["tokens"][k] for p in parts) for k in (parts[0]["tokens"] if parts else TOKEN_KEYS)},
           "estimate_lower_bound": any(p["estimate_lower_bound"] for p in parts),
           "complete": {b: all(p["complete"][b] for p in parts) for b in BASES},
           "not_exact_records": sum(p["not_exact_records"] for p in parts),
           "turns": known_sum(p["turns"] for p in parts), "wall_ms": known_sum(p["wall_ms"] for p in parts),
           "graded": sum(p["graded"] for p in parts), "grade_sum": known_sum(p["grade_sum"] for p in parts)}
    for key in MONEY:
        nano = known_sum(None if p[key] is None else int(p[key]) for p in parts)
        out[key] = None if nano is None or any(p["not_exact"][key] for p in parts) else str(nano)
    return out


@pytest.mark.parametrize(("config", "zone"), BOTH_ZONES)
def test_single_value_filters_partition_the_total_and_add_up_to_the_overview(config, zone, tmp_path_factory):
    require_node()
    tz, book, synth = config
    local = ZONES[zone][0]
    with pinned_local_zone(local):
        kept = 0
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("partition")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth) + f" zone={zone}"
            out = tmp / "site"
            code, said = run("dashboard", "--out", out, *flags_for(tz, synth, book_file), *paths)
            assert code == 0, said
            doc = page_view(paths, tz, synth, book_file)
            asked = [(dim, key) for dim in PARTITIONS for key in single_values(doc, dim)]
            base = {"down": ["harness"], "includeSynthetic": synth}
            page = run_page(out, [{"mode": "all"}], local,
                            engine=[base] + [{**base, "filters": {dim: [key]}} for dim, key in asked])
            assert page["error"] is None, (where, page["error"])
            whole = page["engine"][0]["result"]["total"]
            overview = page["overviews"][0]["totals"]
            check_against_overview({"total": whole}, overview, (where, "unfiltered"))
            for dim in PARTITIONS:
                parts = [made["result"]["total"] for (d, _), made in zip(asked, page["engine"][1:], strict=True)
                         if d == dim]
                kept += sum(p["records"] > 0 for p in parts) > 1
                summed = add_up(parts, figures_of(doc, []))
                for key in SUMMED:
                    assert summed[key] == whole[key], (where, dim, key, summed[key], whole[key])
                check_against_overview({"total": summed}, overview, (where, dim))
        assert kept > 0, "no dimension was split over two values: the check would prove nothing"


def test_the_scenario_matrix_covers_every_required_case():
    made = scenarios(periods_for(["2026-10-01", "2026-10-05", "2026-10-09"]))
    names = [n for n, _ in made]
    for dim in PAGE_ORDER:
        assert any(n.startswith(f"single:{dim}+filter:") for n in names), dim          # each row dimension, one filter
    assert any(len(k["down"]) == 2 and k.get("across") for _, k in made)                # two rows and a column
    assert {k.get("synth") for _, k in made} >= {True, False}                           # synthetic on and off
    assert {k["period"]["mode"] for _, k in made if "period" in k} == {"all", "day", "week", "month", "custom"}
    assert any("ambiguous" in n for n in names) and any(n.startswith("untagged") for n in names)
    assert ZONES and len({tuple(c) for c in CONFIGS}) == len(CONFIGS)
    assert {p.values[1] for p in MATRIX} == set(ZONES) and {p.values[1] for p in BOTH_ZONES} == set(ZONES)
    assert all(any(n.endswith(f"+filter:{d}") for n in names) for d in TIME_PICKERS)    # a time filter, each
    # the partition tie covers every dimension of the page but tag, and the page's are the oracle's
    source = (Path(__file__).resolve().parent.parent / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text(
        encoding="utf-8")
    page_dims = dict(re.findall(r'\{ id: "([a-z_]+)", label: "([^"]+)", kind:', source))
    assert page_dims == PAGE_DIMENSIONS
    assert set(ALL_DIMS) == set(PAGE_DIMENSIONS) == set(PAGE_ORDER)
    assert set(ALL_DIMS) - set(PARTITIONS) == {"tag"} and len(PARTITIONS) == len(set(PARTITIONS))


def test_a_wrong_table_is_named_by_scenario_and_group():
    base = {"records": 1, "tokens": {}, "metered": "1", "complete": {}}
    with pytest.raises(AssertionError) as caught:
        assert_figures_equal({**base, "records": 2}, base, ("set=demo scenario=single:model+filter:agent", ("m",)))
    text_ = str(caught.value)
    assert "scenario=single:model+filter:agent" in text_ and "records" in text_
