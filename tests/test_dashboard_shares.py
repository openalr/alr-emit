"""Cost shares (SPEC 2.2) in the dashboard: the tag dimension and the reserved keys read them.

The share columns (``sh_add_<basis>``, ``sh_take_<basis>``, DATA_CONTRACT.md, Shares) carry the
amounts the engine's by-tag and reserved-key views move. For every input set and configuration of
the main suite, in a pinned zone west of UTC and then one east of it: the shares conserve money
(per basis, what is added equals what is taken); day, model, harness, agent and every total are
unchanged by them (equal the engine's own rows, which hold no share); and the reserved keys move
them as the engine does. The cost-shares set is pinned against the engine's figures and the
engine's plan. Then the mutants a reader could make are planted and each is shown caught: shares
read in a dimension that reads none, a share added to a total (the pivot's and the Overview's),
the Overview's projects read with no share, a share taken ignored, the old provisional split (a
share in a cost column), and a carrier's share taken dropped (a conservation break).
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import types

import pytest
from dashboard_conformance import (
    assert_doc_conforms,
    engine_summary,
)
from dashboard_overview_conformance import (
    assert_projects_equal,
    assert_totals_equal,
    assert_trend_equal,
    engine_period,
    page_projects,
    py_overview,
)
from dashboard_page_support import ZONES, pinned_local_zone, require_node, run, run_page
from dashboard_pivot_conformance import (
    ALL_DIMS,
    BASES,
    ENGINE_BASIS,
    MONEY,
    SHARE_DIMS,
    assert_figures_equal,
    assert_matches_engine_row,
    figures_of,
    labels_of,
    nano,
    py_groups,
    reserved_engine_equality,
    rows_in,
)
from dashboard_sets import (
    build_sets,
    cost_shares_docs,
    included_shares_docs,
    write_jsonl,
)
from test_dashboard_conformance_suite import CONFIGS, label, page_view, prepare
from test_dashboard_overview_conformance import flags_for

from alr_emit.dashboard import builder
from alr_emit.dashboard import site as site_mod
from alr_emit.viewer import summary as summary_mod
from alr_emit.viewer.corpus import load as load_corpus

SETS = build_sets()
SHARE_SETS = ("cost-shares", "included-beside-shares", "ledger-export", "ledger-export:split-in-two")
MATRIX = [pytest.param(name, build, tz, book, synth,
                       id=f"{name}|tz={tz}|book={'yes' if book else 'no'}|synthetic={'yes' if synth else 'no'}")
          for (name, build), (tz, book, synth) in itertools.product(SETS, CONFIGS)]
NON_TAG_DIMS = tuple(d for d in ALL_DIMS if d not in SHARE_DIMS)   # the dimensions that read no share


@pytest.fixture(params=list(ZONES))
def zone(request):
    """``--tz local`` is a pinned zone here, west of UTC and then east of it."""
    with pinned_local_zone(ZONES[request.param][0]):
        yield request.param


def share_totals(doc) -> dict:
    """Per basis: (sum of sh_add, sum of sh_take, how many sh_add, how many sh_take), in nano-dollars."""
    c = doc["columns"]
    out = {}
    for basis in BASES:
        added = [v for v in c["sh_add_" + basis] if v is not None]
        taken = [v for v in c["sh_take_" + basis] if v is not None]
        out[basis] = (sum(added), sum(taken), len(added), len(taken))
    return out


def assert_conserved(doc, where):
    """Shares move money between tag rows and never make or lose any: per basis, the shares
    added over every row equal the shares taken over every row, exactly."""
    for basis, (added, taken, _, _) in share_totals(doc).items():
        assert added == taken, (where, basis, "shares added", added, "shares taken", taken)


def assert_unchanged_by_shares(doc, paths, tz, synth, book_file, where):
    """Day, model, harness, agent and every total read no share: each group equals the engine's
    own row (the engine's rows for those dimensions hold no share), bookings included. The
    reserved keys read the shares as the tag rows do: they equal ``alr summary --by <key>`` and, as
    a second check, the engine's tag rows of the same names."""
    c = doc["columns"]
    for dim in ("day", "model", "harness", "agent"):
        summary = engine_summary(paths, dim, tz, synth, book_file)
        groups = py_groups(doc, [dim], include_synthetic=True)
        members: dict[str, list[int]] = {}
        for i in range(doc["rows"]):
            members.setdefault(labels_of(doc, dim, i)[0], []).append(i)
        assert {k[0] for k in groups} == {r["key"] for r in summary["rows"]}, (where, dim)
        for row in summary["rows"]:
            assert_matches_engine_row(groups[(row["key"],)], row, (where, dim, row["key"]))
            for basis in BASES:
                fig = row["reported"].get(ENGINE_BASIS[basis])
                got = sum(c["bk_" + basis][i] for i in members[row["key"]])
                assert got == (0 if fig is None else fig["records"]), (where, dim, row["key"], basis)
        total = summary["total"]
        everything = list(range(doc["rows"]))
        assert_matches_engine_row(figures_of(doc, everything), total, (where, dim, "total"))
        for basis in BASES:
            fig = total["reported"].get(ENGINE_BASIS[basis])
            got = sum(c["bk_" + basis][i] for i in everything)
            assert got == (0 if fig is None else fig["records"]), (where, dim, "total", basis)
    tag = {r["key"]: r for r in engine_summary(paths, "tag", tz, synth, book_file)["rows"]}
    for dim in ("project", "task", "client", "cost_center", "work_type"):
        groups = py_groups(doc, [dim], include_synthetic=True)
        # first: each group EQUALS ``alr summary --by <dim>`` (shares read on both sides), every row
        reserved_engine_equality(doc, dim, groups, engine_summary(paths, dim, tz, synth, book_file),
                                 (where, dim))
        # second: the reserved row is the tag row of the same name
        for (shown,), figures in groups.items():
            if shown == "(untagged)":
                continue
            value = json.loads(shown) if shown.startswith('"') else shown   # the page quotes "" and specials
            assert_matches_engine_row(figures, tag[f"{dim}:{value}"], (where, dim, shown))


# ---- every set, every configuration, both zones

@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_the_shares_of_every_set_conserve_money(name, build, tz, book, synth, tmp_path, zone):
    paths, book_file = prepare(tmp_path, build, book)
    doc = page_view(paths, tz, synth, book_file)
    assert_conserved(doc, label(name, tz, book, synth) + f" zone={zone}")


@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_day_model_harness_agent_and_every_total_are_unchanged_by_shares_the_reserved_keys_move_them(
        name, build, tz, book, synth, tmp_path, zone):
    paths, book_file = prepare(tmp_path, build, book)
    doc = page_view(paths, tz, synth, book_file)
    where = label(name, tz, book, synth) + f" zone={zone}"
    assert_unchanged_by_shares(doc, paths, tz, synth, book_file, where)
    if name in SHARE_SETS:   # not vacuous: the set moves money, and those groups would show it
        assert any(added for added, _, _, _ in share_totals(doc).values()), where


# ---- the cost-shares set against the engine's figures and plan

def cost_shares_paths(tmp_path):
    return [write_jsonl(tmp_path / "cs.jsonl", cost_shares_docs())]


def tag_rows(paths, synth=False):
    return {r["key"]: r for r in engine_summary(paths, "tag", "utc", synth)["rows"]}


def test_the_cost_shares_set_gives_the_engine_every_case(tmp_path):
    """The engine's own figures for the set (``alr summary --by tag``), so the cases are real."""
    paths = cost_shares_paths(tmp_path)
    rows = tag_rows(paths)
    reported = {k: {b: f["cost_usd"] for b, f in r["reported"].items()} for k, r in rows.items()}
    assert reported["project:sh-p1"]["metered"] == pytest.approx(3.0 - 1.25 - 0.0)
    assert reported["project:sh-c"] == pytest.approx(
        {"metered": 1.25 - 0.25 + 0.5, "api-equivalent": 0.4 + 0.3, "unstated": 0.75})
    assert reported["project:sh-p2"]["api-equivalent"] == pytest.approx(0.5 - 0.7)
    assert rows["project:sh-p2"]["remainder"]["api-equivalent"]["negative"] is True
    assert reported["project:sh-p3"]["unstated"] == pytest.approx(2.0 - 0.75)
    assert reported["project:sh-p5"]["metered"] == pytest.approx(1.5 - 0.5)       # the corrected figure
    assert reported["project:sh-g"]["metered"] == pytest.approx(0.25)
    assert reported["project:(ambiguous)"]["metered"] == pytest.approx(0.0)        # a share of zero
    assert rows["project:(ambiguous)"]["reported"]["metered"]["records"] == 1      # the share, booked
    assert reported["role:child"]["metered"] == pytest.approx(1.25 - 0.25 + 0.0 + 0.5)
    with_synthetic = tag_rows(paths, synth=True)
    assert with_synthetic["project:sh-c"]["reported"]["metered"]["cost_usd"] == pytest.approx(1.5 + 0.2)
    totals = engine_summary(paths, "day", "utc")["total"]["reported"]
    assert totals["metered"]["cost_usd"] == pytest.approx(3.0 + 1.5)               # no share in a total


@pytest.mark.parametrize("synth", (False, True), ids=("synthetic=no", "synthetic=yes"))
def test_the_share_columns_are_the_engines_plan(tmp_path, synth):
    """Row by row, sh_add is the share the engine counts and sh_take the shares it takes, in whole
    nano-dollars; the shares the engine leaves out (a basis the parent does not book, a parent not
    arrived, a synthetic parent left out) are in no column."""
    paths = cost_shares_paths(tmp_path)
    corpus = load_corpus(paths)
    records = corpus.current_records(include_synthetic=synth)
    plan = summary_mod.share_plan(corpus, records)
    doc = page_view(paths, "utc", synth, None)
    c = doc["columns"]
    assert doc["rows"] == len(records)
    for i, record in enumerate(records):
        child = plan.child.get(record["alr_id"])
        parts = plan.parts.get(record["alr_id"], {})
        for basis in BASES:
            engine_basis = None if basis == "unstated" else ENGINE_BASIS[basis]
            want_add = nano(child[1]) if child and child[0] == engine_basis else None
            want_take = sum(nano(p) for p in parts[engine_basis]) if engine_basis in parts else None
            where = (record["request_id"], basis)
            assert c["sh_add_" + basis][i] == want_add, where
            assert c["sh_take_" + basis][i] == want_take, where
            if engine_basis in parts:
                assert sum(parts[engine_basis]) == pytest.approx(plan.taken[record["alr_id"]][engine_basis])
    by_request = {r["request_id"]: i for i, r in enumerate(records)}
    for left_out in ("sh-c3", "sh-c7") + (() if synth else ("sh-c8",)):
        i = by_request[left_out]
        assert all(c[f"sh_{kind}_{b}"][i] is None for kind in ("add", "take") for b in BASES), left_out
    assert c["sh_add_metered"][by_request["sh-c2"]] == 0          # a counting share of zero is 0, not null
    i = by_request["sh-c1"]                                       # a child that is also a carrier
    assert (c["sh_add_metered"][i], c["sh_take_metered"][i]) == (1_250_000_000, 250_000_000)
    assert share_totals(doc)["api_equivalent"] == (700_000_000, 700_000_000, 2, 1)
    assert share_totals(doc)["unstated"] == (750_000_000, 750_000_000, 1, 1)


def included_paths(tmp_path):
    return [write_jsonl(tmp_path / "is.jsonl", included_shares_docs())]


def test_the_included_beside_shares_set_gives_the_engine_its_figures(tmp_path):
    """The engine's own figures (``alr summary --by tag``): an included child in a row with a share
    adds a record and an included record there and nothing else; the share is the sharing child's."""
    rows = tag_rows(included_paths(tmp_path))
    figures = {k: (r["records"], r["included_in_parent_records"],
                   {b: (f["cost_usd"], f["records"]) for b, f in r["reported"].items()})
               for k, r in rows.items()}
    assert figures == {
        "project:in-p": (1, 0, {"metered": (pytest.approx(2.0 - 0.5), 1)}),
        "role:carrier": (1, 0, {"metered": (pytest.approx(2.0 - 0.5), 1)}),
        "project:in-c": (2, 1, {"metered": (pytest.approx(0.5), 1)}),
        "role:share": (1, 0, {"metered": (pytest.approx(0.5), 1)}),
        "project:in-i": (1, 1, {}),                 # an included child's own figure is not booked
        "role:included": (2, 2, {}),
        "project:in-g": (1, 0, {}),                 # under an included parent: no carrier, no share
    }
    assert rows["project:in-g"]["estimate"]["unpriced_records"] == 1
    totals = engine_summary(included_paths(tmp_path), "day", "utc")["total"]["reported"]
    assert totals == {"metered": {"complete": True, "cost_usd": 2.0, "records": 1}}


def test_an_included_child_with_tags_reaches_the_guard_and_would_move_no_share_without_it(
        tmp_path, monkeypatch):
    """``tag_shares`` returns at once for an included child. The set reaches that guard on every tag
    row of both included children, and the same call with the guard's condition off moves no share
    either: the plan never holds an included record, as a child or as a carrier."""
    paths = included_paths(tmp_path)
    reached, real = [], summary_mod.tag_shares

    def spy(plan, record, mine):
        out = real(plan, record, mine)
        if mine.included:
            unguarded = real(plan, record, dataclasses.replace(mine, included=0))
            reached.append((record["request_id"], out, unguarded))
        return out

    monkeypatch.setattr(summary_mod, "tag_shares", spy)
    engine_summary(paths, "tag", "utc")
    assert sorted(rid for rid, _, _ in reached) == ["in-i1", "in-i1", "in-i2", "in-i2"]
    for rid, out, unguarded in reached:
        assert (out.added, out.taken) == ({}, {}) == (unguarded.added, unguarded.taken), rid
    doc = page_view(paths, "utc", False, None)
    c = doc["columns"]
    records = load_corpus(paths).current_records()
    for i, record in enumerate(records):
        if record["request_id"] in ("in-i1", "in-i2", "in-g1"):
            assert all(c[f"sh_{kind}_{b}"][i] is None for kind in ("add", "take") for b in BASES), i
    assert share_totals(doc)["metered"] == (500_000_000, 500_000_000, 1, 1)


def test_a_share_above_the_safe_integer_is_saturated_and_listed(tmp_path):
    big = 10_000_000.0     # 1e16 nano-dollars: above 2**53 - 1
    docs = cost_shares_docs()[:2]
    docs[0]["cost_usd"] = 2 * big
    docs[1]["cost_share_usd"] = big
    paths = [write_jsonl(tmp_path / "big.jsonl", docs)]
    doc = page_view(paths, "utc", False, None)
    c = doc["columns"]
    assert c["sh_add_metered"][1] == c["sh_take_metered"][0] == builder.MAX_SAFE_INTEGER
    listed = {(u["column"], u["value"]) for u in doc["health"]["unsafe_integers"]}
    assert listed == {("sh_add_metered", str(10**16)), ("sh_take_metered", str(10**16))}


# ---- plants: each mutant is caught

def site_for(tmp_path, paths, *flags):
    out = tmp_path / "site"
    code, text = run("dashboard", "--out", out, *flags, *paths)
    assert code == 0, text
    return out


def plant(site, old, new):
    """Replace ``old`` (exactly once in the built page script) with ``new``."""
    script = site / "dashboard.js"
    source = script.read_text(encoding="utf-8")
    assert source.count(old) == 1, old
    script.write_text(source.replace(old, new), encoding="utf-8")


PERIODS = [{"mode": "all"}, {"mode": "month", "anchor": "2026-10-05"}, {"mode": "month", "anchor": "2026-09-21"}]
CROSSES = [{"down": ["tag"], "across": "model"}, {"down": ["model"], "across": "tag"},
           {"down": ["tag", "agent"], "across": "day"}, {"down": ["project"], "across": "harness"}]


def wanted_pivots(synth):
    out = [{"down": [dim], "period": spec, "includeSynthetic": synth} for spec in PERIODS for dim in ALL_DIMS]
    out += [{**c, "measure": "metered", "includeSynthetic": synth} for c in CROSSES]
    return out


def range_of(result):
    spec = result["config"]["period"]
    return (None, None) if spec["mode"] == "all" else (result["range"]["from"], result["range"]["to"])


def check_pivot(result, doc, paths, where):
    """One page pivot against the oracle (and, for the tag dimension, the engine): its groups, its
    cells, its columns and its grand total. The oracle reads shares in a tag or reserved-key group only."""
    cfg = result["config"]
    frm, to = range_of(result)
    synth = cfg["includeSynthetic"]
    where = (where, json.dumps(cfg, sort_keys=True))
    oracle = py_groups(doc, cfg["down"], frm, to, synth)
    got = {tuple(r["labels"]): r["figures"] for r in result["lines"]}
    assert set(got) == set(oracle), (where, "groups")
    for key, figures in got.items():
        assert_figures_equal(figures, oracle[key], (where, key))
    assert_figures_equal(result["total"], figures_of(doc, rows_in(doc, frm, to, synth)), (where, "total"))
    if cfg["across"] is not None:
        columns = py_groups(doc, [cfg["across"]], frm, to, synth)
        for col in result["cols"]:
            assert_figures_equal(col["figures"], columns[(col["label"],)], (where, "column", col["label"]))
        cells = py_groups(doc, [*cfg["down"], cfg["across"]], frm, to, synth)
        for line in result["lines"]:
            for col, cell in zip(result["cols"], line["cells"], strict=True):
                if cell is not None:
                    assert_figures_equal(cell, cells[(*line["labels"], col["label"])],
                                         (where, "cell", line["labels"], col["label"]))
    if cfg["down"] == ["tag"] and frm is None:
        for row in engine_summary(paths, "tag", "utc", synth)["rows"]:
            assert_matches_engine_row(got[(row["key"],)], row, (where, "engine", row["key"]))


def check_overviews(page, doc, paths, where):
    """The Overview's totals, projects and days for each period: the projects split by turn shares
    (a reserved key), no share in the totals or the days."""
    day_summary = engine_summary(paths, "day", "utc", False)
    for spec, shown in zip(PERIODS, page["overviews"], strict=True):
        frm, to = (shown["range"].get("from"), shown["range"].get("to"))
        at = json.dumps(spec)
        assert_totals_equal(shown["totals"], engine_period(day_summary, frm, to), (where, "overview", at))
        mine = py_overview(doc, frm, to)
        assert_projects_equal(page_projects(shown["projects"]), mine["projects"], (where, "overview projects", at))
        assert_trend_equal(shown["trend"], day_summary, frm, to, (where, "overview trend", at))


def run_checked_page(site, where, synth=False):
    """The page's overviews and pivots; a page that does not run is an error here, never a catch."""
    page = run_page(site, PERIODS, pivots=wanted_pivots(synth))
    assert page["error"] is None, (where, page["error"])
    return page


def check_page(page, doc, paths, where):
    check_overviews(page, doc, paths, where)
    for shown in page["pivots"]:
        check_pivot(shown["result"], doc, paths, where)


def caught(site, doc, paths, where):
    """The planted page runs, and the checks fail on it; return the failure's text."""
    page = run_checked_page(site, where)
    with pytest.raises(AssertionError) as failure:
        check_page(page, doc, paths, where)
    return str(failure.value)


@pytest.fixture
def share_site(tmp_path):
    require_node()
    paths = cost_shares_paths(tmp_path)
    site = site_for(tmp_path, paths, *flags_for("utc", False, None))
    doc = page_view(paths, "utc", False, None)
    return site, doc, paths


def test_the_running_page_reads_shares_in_tag_and_reserved_key_groups_only(share_site):
    site, doc, paths = share_site
    check_page(run_checked_page(site, "unplanted"), doc, paths, "unplanted")


@pytest.mark.parametrize("dim", NON_TAG_DIMS)
def test_a_page_that_reads_shares_in_a_non_tag_dimension_is_caught(tmp_path, dim):
    """Every row dimension that reads no share, planted to read them, gives figures the oracle does not."""
    require_node()
    paths = cost_shares_paths(tmp_path)
    site = site_for(tmp_path, paths, *flags_for("utc", False, None))
    doc = page_view(paths, "utc", False, None)
    plant(site, "var downTags = cfg.down.some(readsShares);", "var downTags = true;")
    page = run_page(site, [{"mode": "all"}], pivots=[{"down": [dim]}])
    assert page["error"] is None
    with pytest.raises(AssertionError):
        check_pivot(page["pivots"][0]["result"], doc, paths, ("planted", dim))


def test_a_page_that_reads_shares_in_a_non_tag_column_is_caught(share_site):
    site, doc, paths = share_site
    plant(site, "var acrossTags = cfg.across !== null && readsShares(cfg.across);", "var acrossTags = cfg.across !== null;")
    assert "column" in caught(site, doc, paths, "planted")


def test_a_share_added_to_the_pivots_grand_total_is_caught(share_site):
    """Both moves (added and taken) on the grand total. The total reads no share, so the first
    catch is the share flags the planted total now holds (over_share, from a carrier whose
    shares exceed its cost, on the first pivot, the whole input by project). The money: the
    whole input is unchanged by the moves (they conserve money), and a period that splits a
    child from its carrier shows them."""
    site, doc, paths = share_site
    plant(site, "      aggAdd(total, c, i);\n", "      aggAdd(total, c, i);\n      aggShares(total, c, i);\n")
    text = caught(site, doc, paths, "planted")
    assert "'total'), 'over_share', 1, 0" in text
    moved = set()
    for shown in run_checked_page(site, "planted")["pivots"]:
        result = shown["result"]
        frm, to = range_of(result)
        want = figures_of(doc, rows_in(doc, frm, to, result["config"]["includeSynthetic"]))
        if any(result["total"][m] != want[m] for m in MONEY):
            moved.add(result["config"]["period"]["mode"])
    assert moved == {"month"}, moved


def test_a_share_added_alone_to_the_pivots_grand_total_is_caught(share_site):
    site, doc, paths = share_site
    plant(site, "      aggAdd(total, c, i);\n",
          "      aggAdd(total, c, i);\n"
          "      if (c.sh_add_metered[i] !== null) { moneyAddNano(total.money.metered, c.sh_add_metered[i], true); }\n")
    assert "total" in caught(site, doc, paths, "planted")


# A cost column with the row's shares moved into it (added and taken), as a tag row reads them.
WITH_SHARES = ('column(table, "cost_" + key).map(function (v, i) {'
               ' var a = column(table, "sh_add_" + key)[i], t = column(table, "sh_take_" + key)[i];'
               ' return a === null && t === null ? v : (v === null ? 0 : v) + ((a || 0) - (t || 0)) / 1e9; })')


@pytest.mark.parametrize(("old", "where"), [
    ('moneyOver(column(table, "cost_" + key), null);', "overview"),           # the Overview's totals
    ('moneyOver(column(table, "cost_" + key), byDay[d]);', "overview trend"),  # its cost per day
], ids=("totals", "trend"))
def test_shares_moved_into_an_overview_figure_are_caught(share_site, old, where):
    """The Overview's totals and days read no share: shares moved into its totals (caught for a
    period that splits children from their carriers) or its days are each caught."""
    site, doc, paths = share_site
    plant(site, old, old.replace('column(table, "cost_" + key)', WITH_SHARES))
    assert where in caught(site, doc, paths, "planted")


def test_overview_projects_that_drop_the_shares_are_caught(share_site):
    """The Overview's projects are a reserved key's rows: they read the shares, and a page that
    reads each project by record (no share moved) is caught."""
    site, doc, paths = share_site
    plant(site, "group.money[key] = moneyOverShares(table, key, rows);",
          'group.money[key] = moneyOver(column(table, "cost_" + key), rows);')
    assert "overview projects" in caught(site, doc, paths, "planted")


def test_a_page_that_ignores_the_shares_taken_is_caught(share_site):
    """A reserved key's group reads the shares taken as a tag group does, so the first catch is a
    project row (the first pivot, the whole input by project) holding its carrier's whole cost;
    the tag rows are caught too."""
    site, doc, paths = share_site
    plant(site, "moneyAddNano(agg.money[key], -taken, false);", "void agg;")
    text = caught(site, doc, paths, "planted")
    assert '"down": ["project"]' in text and "'metered'" in text
    pivots = run_checked_page(site, "planted")["pivots"]
    tag = next(s["result"] for s in pivots if s["result"]["config"]["down"] == ["tag"])
    with pytest.raises(AssertionError) as failure:
        check_pivot(tag, doc, paths, "planted")
    assert "metered" in str(failure.value)


def test_the_old_provisional_split_is_caught(tmp_path):
    """A share written into its child's cost column (the old shape) shows in every dimension."""
    paths = cost_shares_paths(tmp_path)
    doc = page_view(paths, "utc", False, None)
    c = doc["columns"]
    for i in range(doc["rows"]):
        for basis in BASES:
            if c["sh_add_" + basis][i] is not None:
                c["cost_" + basis][i] = c["sh_add_" + basis][i] / 1e9
                c["sh_add_" + basis][i] = None
            c["sh_take_" + basis][i] = None
    with pytest.raises(AssertionError):
        assert_doc_conforms(doc, paths, "planted", tz="utc")


def test_a_carriers_share_taken_dropped_breaks_conservation_and_is_caught(tmp_path, monkeypatch):
    """The builder planted to drop one carrier's sh_take: the conservation check fails, and so does
    the carrier's tag row against the engine."""
    paths = cost_shares_paths(tmp_path)
    corpus = load_corpus(paths)
    plan = summary_mod.share_plan(corpus, corpus.current_records())
    dropped = min(plan.parts)

    def tag_shares(plan_, record, mine):
        out = summary_mod.tag_shares(plan_, record, mine)
        if record["alr_id"] == dropped:
            out.taken = {}
        return out

    monkeypatch.setattr(builder, "summary_mod", types.SimpleNamespace(
        **{**vars(summary_mod), "tag_shares": tag_shares}))
    doc = page_view(paths, "utc", False, None)
    with pytest.raises(AssertionError) as failure:
        assert_conserved(doc, "planted")
    assert "shares taken" in str(failure.value)
    with pytest.raises(AssertionError):
        assert_doc_conforms(doc, paths, "planted", tz="utc")


def test_the_data_script_round_trips_the_share_columns(tmp_path):
    paths = cost_shares_paths(tmp_path)
    built = builder.build_data(paths, tz="utc")
    again = site_mod.read_data_js(site_mod.data_js(built))
    for basis in BASES:
        for kind in ("add", "take"):
            name = f"sh_{kind}_{basis}"
            assert (again["columns"].get(name), again["sparse"].get(name)) == (
                built["columns"].get(name), built["sparse"].get(name)), name
