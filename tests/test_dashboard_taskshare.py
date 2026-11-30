"""The dashboard splits a session by its turns' shares under each reserved key (no node needed).

The data document (version 4) carries ``sh_alloc`` beside the share columns, and a reserved
key's group, folded from the columns as the page folds it (``dashboard_pivot_conformance``,
plain Python over the dense document), equals ``alr summary --by <key>``. The page's own source
is read as text for the rules a page test would run on node: the reserved keys read the share
columns, the Overview's and the Quality screen's projects too, the labels say "split by turn
shares", and the notes name the rows holding allocated shares or a negative remainder. The
page tests that execute dashboard.js (test_dashboard_reserved_label, test_dashboard_shares and
the conformance suites) run where node is present. All data is synthetic.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_pivot_conformance import nano, py_groups
from test_dashboard_conformance_suite import page_view

from alr_emit.dashboard import DATA_VERSION, build_data

from taskshare_support import (
    over_share,
    partial_share,
    rows,
    summary_json,
    two_tasks,
    write,
)

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text("utf-8")


def _function(name: str) -> str:
    match = re.search(rf"(?ms)^  function {name}\((.*?)^  \}}", JS)
    assert match, f"dashboard.js has no {name}()"
    return match.group(1)


def _doc(tmp_path, docs):
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = write(tmp_path / "r.jsonl", docs)
    return path, page_view([path], "utc", False, None)


# ------------------------------------------------------------------ the data document

def test_the_document_is_version_5_and_carries_sh_alloc(tmp_path):
    path = write(tmp_path / "r.jsonl", two_tasks())
    doc = build_data([path], tz="utc", required_tags=[])
    assert doc["data_version"] == DATA_VERSION == "8" == doc["header"]["data_version"]
    assert 'var KNOWN_VERSION = "8";' in JS


def test_sh_alloc_marks_an_allocated_share_and_not_a_measured_one(tmp_path):
    _, doc = _doc(tmp_path / "a", two_tasks())
    c = doc["columns"]
    added = [i for i in range(doc["rows"]) if c["sh_add_metered"][i] is not None]
    assert len(added) == 2 and all(c["sh_alloc"][i] == 1 for i in added)
    assert all(c["sh_alloc"][i] == 0 for i in range(doc["rows"]) if i not in added)
    _, measured = _doc(tmp_path / "m", two_tasks(allocation=None))
    assert set(measured["columns"]["sh_alloc"]) == {0}


@pytest.mark.parametrize("by", ("project", "task", "client", "cost_center"))
def test_a_reserved_keys_group_folded_from_the_columns_equals_alr_summary(tmp_path, by):
    """(a) and (b) as the page folds them: the turns' shares under their own values, the
    remainder (negative and flagged in (b)) under the session's."""
    for name, docs, want in (("a", two_tasks(by), {"design": 6.0, "build": 4.0}),
                             ("b", over_share(by), {"design": 4.0, "review": 3.0, "build": -2.0})):
        path, doc = _doc(tmp_path / name, docs)
        groups = py_groups(doc, [by], include_synthetic=True)
        engine = rows(summary_json([path], by))
        for value, usd in want.items():
            figures = groups[(value,)]
            assert int(figures["metered"]) == nano(usd), (name, value)
            assert engine[value]["reported"]["metered"]["cost_usd"] == pytest.approx(usd), (name, value)
        assert groups[("build",)]["over_share"] == (1 if name == "b" else 0), name
        assert groups[("design",)]["allocated_shares"] == 1, name


@pytest.mark.parametrize("by", ("project", "task", "client", "cost_center"))
def test_a_partial_share_makes_its_reserved_group_a_lower_bound(tmp_path, by):
    """sh_partial marks the row whose share is a lower bound; a reserved key's group folded from
    the columns (as the page folds it) is then incomplete exactly where alr summary --by <key>
    says so, and the whole measured control stays complete. A tag group is unchanged."""
    path, doc = _doc(tmp_path, partial_share(by))
    c = doc["columns"]
    marked = [i for i in range(doc["rows"]) if c["sh_partial"][i] == 1]
    assert len(marked) == 1 and c["sh_add_metered"][marked[0]] == nano(3.0)
    assert sum(c["sh_partial"]) == 1 and all(c["inc_metered"][i] == 0 for i in range(doc["rows"]))
    groups = py_groups(doc, [by], include_synthetic=True)
    engine = rows(summary_json([path], by))
    for value, complete in (("design", False), ("build", True)):
        assert groups[(value,)]["complete"]["metered"] is complete, value
        assert engine[value]["reported"]["metered"]["complete"] is complete, value
    if by == "task":
        tags = py_groups(doc, ["tag"], include_synthetic=True)
        assert tags[("task:design",)]["complete"]["metered"] is True


def test_the_page_marks_a_partial_share_on_reserved_groups_only():
    agg = _function("aggShares")
    assert agg.startswith("agg, c, i, reserved) {")
    assert "if (reserved === true && c.sh_partial[i] === 1) { agg.incomplete[key] += 1; }" in agg
    assert 'cols.sh_partial = column(table, "sh_partial");' in _function("sumColumns")
    assert 'return dimension(id).kind === "reserved";' in _function("isReservedDimension")
    pivot = _function("pivot")
    assert "var downReserved = cfg.down.some(isReservedDimension);" in pivot
    assert "aggShares(g.total, c, i, downReserved);" in pivot
    assert "aggShares(colTotals.get(ck), c, i, acrossReserved);" in pivot
    assert "aggShares(g.cells.get(ck), c, i, downReserved || acrossReserved);" in pivot


def test_a_dimension_that_reads_no_share_keeps_the_session_whole(tmp_path):
    _, doc = _doc(tmp_path, two_tasks())
    [(key, figures)] = py_groups(doc, ["agent"], include_synthetic=True).items()
    assert int(figures["metered"]) == nano(10.0) and figures["allocated_shares"] == 0


# ------------------------------------------------------------------ the page's source

def test_the_reserved_keys_read_the_share_columns_as_the_tag_dimension_does():
    body = _function("readsShares")
    assert 'return kind === "tags" || kind === "reserved";' in body
    pivot = _function("pivot")
    assert "var downTags = cfg.down.some(readsShares);" in pivot
    assert "var acrossTags = cfg.across !== null && readsShares(cfg.across);" in pivot
    assert 'cfg.down.indexOf("tag") >= 0' not in pivot


def test_the_overview_and_quality_projects_read_the_shares():
    projects = _function("byProject")
    assert "group.money[key] = moneyOverShares(table, key, rows);" in projects
    assert 'moneyOver(column(table, "cost_" + key), rows)' not in projects
    shares = _function("moneyOverShares")
    assert 'moneyAddNano(m, added[i], true);' in shares and 'moneyAddNano(m, -taken[i], false);' in shares
    quality = _function("qualityView")
    assert "var shares = readsShares(d[0]);" in quality and "add(groups.get(key), row, shares);" in quality
    assert "aggShares(g.all, c, row, true);" in quality and "aggShares(g.by[buckets[row]], c, row, true);" in quality


def _quality_notes() -> str:
    """The Quality screen's fixed notes, as one string with the literal joins taken out."""
    start = JS.index("var QUALITY_NOTES = [")
    literal = JS[start:JS.index("];", start)]
    return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', literal))


def test_the_quality_note_says_projects_are_split_by_turn_shares():
    """The Quality screen's project groups read the share columns (qualityView), so its note
    says so; agents and models are read by record."""
    notes = _quality_notes()
    assert "A project's cost follows each turn's project tag; agents and models are counted per record." in notes
    assert "Projects are read by record" not in notes


def test_the_labels_say_split_by_turn_shares_and_never_before_shares():
    for word in ("Project", "Task", "Client", "Cost center", "Work type"):
        assert JS.count(f'label: "{word} (split by turn shares)", kind: "reserved"') == 1, word
    assert "before shares" not in JS
    assert ('var SHARES_NOTE = "When the turns of one session carry different tags, each turn\'s share of the '
            'session\'s " +\n    "cost goes to that turn\'s own group; whatever is left stays with the session\'s group.";') in JS


def test_the_notes_name_rows_with_allocated_shares_and_a_negative_remainder():
    agg = _function("aggShares")
    assert "if (addedAny && c.sh_alloc[i] === 1) { agg.allocated += 1; }" in agg
    assert "Math.round(cost * NANO_PER_USD) < taken) { over = true; }" in agg
    summarize = _function("summarize")
    assert "out.allocated_shares = agg.allocated;" in summarize
    assert "out.over_share = agg.overShare;" in summarize
    notes = _function("shareFlagNotes")
    assert "ALLOCATED_NOTE + count(allocated)" in notes and "OVER_SHARE_NOTE + count(over)" in notes
    assert "label" not in notes   # a count and the script's words: no value from the records
    assert ('var ALLOCATED_NOTE = "Some of these costs were split across a session\'s turns by an allocation '
            'method " +\n    "(such as token count) rather than measured turn by turn (";') in JS
    assert "negative remainder, never clamped" in JS
    # the breakdown and the Overview's projects both call it
    assert JS.count("shareFlagNotes(") == 3


def test_the_ev_screen_names_allocated_and_over_share_spends():
    body = _function("evShareNotes")
    assert "s.share_allocation" in body and "s.over_share_sessions" in body
    assert "evShareNotes(m, plan);" in _function("evPlanModel")
    # price-weighted is the usual Claude Code split, named beside token-weighted (the fallback)
    assert ('var EV_ALLOCATED_NOTE = "Part of the actual cost was split across a session\'s turns (by price, '
            'by token count " +\n    "or another way), not measured per turn: ";') in JS
