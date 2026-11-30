"""Conformance for the Data health screen: every figure equals the engine.

For every fixture and seeded corpus, and for each time zone, price book and synthetic
flag, the screen's items are summed from ``alr summary --json`` and the engine's own
problem lists, and that sum is asserted equal to the screen's data. Dollars stay per
basis and are never summed across bases. The independent side never reads a booking
list: a dollar is a ``reported`` figure of a summary row.
"""

from __future__ import annotations

import pytest
from dashboard_conformance import engine_summary
from dashboard_page_support import ZONES, pinned_local_zone, require_node, run, run_page
from dashboard_sets import build_sets
from test_dashboard_conformance_suite import label, page_view, prepare
from test_dashboard_overview_conformance import flags_for

from alr_emit.viewer.corpus import load
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.resolve import reserved_tags
from alr_emit.viewer.summary import contribution, reported_sessions

SETS = build_sets()
CONFIGS = [("local", False, False), ("utc", True, True)]
MATRIX = [pytest.param(c, id=f"tz={c[0]}|book={c[1]}|synthetic={c[2]}") for c in CONFIGS]
RESERVED = ("project", "task", "client", "cost_center", "work_type")
TOP = 10


def _finish(reported):
    """A summary row's reported figures, in the document's spend shape."""
    return {name: {"cost_usd": fig["cost_usd"], "complete": fig["complete"]}
            for name, fig in reported.items() if fig["records"]}


def _row(summary, key):
    found = [row for row in summary["rows"] if row["key"] == key]
    return found[0] if found else None


def _of(summary, key):
    row = _row(summary, key)
    return {} if row is None else _finish(row["reported"])


def _money_equal(got, want, where):
    assert set(got) == set(want), (where, "bases")
    for name in want:
        if want[name]["cost_usd"] is None:
            assert got[name]["cost_usd"] is None, (where, name)
        else:
            assert got[name]["cost_usd"] == pytest.approx(want[name]["cost_usd"]), (where, name)
        assert got[name]["complete"] == want[name]["complete"], (where, name)


def _current(paths, include_synthetic):
    """The engine's current records, the same set a summary row counts."""
    return load(paths).current_records(include_synthetic=include_synthetic)


def _fold(records, reported):
    """Fold the engine's reported figures of these records, as ``summary._add`` does.

    ``reported`` is ``summary.contribution(...).reported`` for each current
    record, the same reading ``alr summary --json`` folds into its rows. A
    record written back out on its own would drop the corrections the original
    input applied, so the dollars stay on the original summary's reading.
    """
    total: dict = {}
    for record in records:
        for basis, figure in reported[record["alr_id"]].items():
            name = "unstated" if basis is None else basis
            got = total.setdefault(name, {"cost": 0.0, "known": 0, "complete": True, "records": 0})
            got["records"] += figure.records
            got["complete"] = got["complete"] and figure.complete
            if figure.cost_or_none is not None:
                got["cost"] += figure.cost_or_none
                got["known"] += 1
    return {name: {"cost_usd": None if not part["known"] else round(part["cost"], 10),
                   "complete": part["complete"]}
            for name, part in total.items() if part["records"]}


def _item(records, reported):
    """The item's count and its dollars, folded from the summary's own reading."""
    return len(records), _fold(records, reported)


def _screen(doc):
    health = doc["health"]
    counts = health["counts"]
    spend = health["spend"]
    return {
        "untagged": (counts["rows_without_project"], spend["untagged"]),
        "cost_is_partial": (counts["rows_cost_is_partial"], spend["cost_is_partial"]),
        "unknown_cost": (counts["rows_unknown_cost"], spend["unknown_cost"]),
        "unknown_basis": (counts["rows_unstated_basis"], spend["unknown_basis"]),
        "ambiguous": {key: (counts[f"rows_ambiguous_{key}"], spend["ambiguous_reserved"][key])
                      for key in RESERVED},
        "problems": counts["problems"],
        "problem_lines": [f"{p['source']}: {p['reason']}" for p in health["problems"]],
        "sessions": [(s["session"], s["records"], s["by_basis"])
                     for s in health["untagged_sessions"]],
        "unmatched_tags": counts["unmatched_tag_events"],
    }


def _no_project(record, corpus):
    return "project" not in reserved_tags(corpus.tags.get(record["alr_id"]) or []).reserved


def _reported_of(record, corpus, book, covered):
    """The engine's reported figures for one record, the same reading a summary folds."""
    return contribution(corpus, record, book, covered).reported


@pytest.mark.parametrize("config", MATRIX)
def test_every_health_figure_equals_the_engine(config, tmp_path_factory):
    """Every health dollar equals ``alr summary --json`` of the item's records.

    The ambiguous reserved-key item is the engine's ``<key>:(ambiguous)`` tag
    row of the whole input. Each other item is one summary of the records the
    item counts. A partial figure the engine marks incomplete fails here when
    the document marks it complete.
    """
    tz, book, synth = config
    with pinned_local_zone(ZONES["west"][0]):
        checked = dollars = problems = sessions = 0
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("health-conformance")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth)
            doc = page_view(paths, tz, synth, book_file)
            shown = _screen(doc)
            corpus = load(paths)
            records = corpus.current_records(include_synthetic=synth)
            book = load_price_book(book_file)
            covered = reported_sessions(corpus, records)
            reported = {r["alr_id"]: _reported_of(r, corpus, book, covered) for r in records}
            whole = _fold(records, reported)
            day = engine_summary(paths, "day", tz=tz, include_synthetic=synth,
                                 price_book=book_file)
            _money_equal(whole, _finish(day["total"]["reported"]), (where, "summary total"))
            tag = engine_summary(paths, "tag", tz=tz, include_synthetic=synth,
                                 price_book=book_file)
            assert shown["problems"] == len(day["problems"]), where
            assert shown["problem_lines"] == day["problems"], where
            assert shown["unmatched_tags"] == day["unmatched_tag_events"], where
            assert shown["unknown_cost"][0] == day["total"]["unknown_cost_records"], where
            for key in RESERVED:
                row = _row(tag, f"{key}:(ambiguous)")
                count, money = shown["ambiguous"][key]
                # The row's record count is the engine's. Its reported dollars
                # include shares the tag view moves; the item's dollars are the
                # records' own reported figures, which the day summary folds and
                # a tag row does not. Compared against that fold below.
                ambiguous = [r for r in records if key in corpus.ambiguous_tags.get(r["alr_id"], [])]
                assert count == len(ambiguous), (where, key)
                assert (row is None) == (count == 0), (where, key)
                if row is not None:
                    assert count == row["records"], (where, key)
                _money_equal(money, _fold(ambiguous, reported), (where, key))
                dollars += bool(money)

            def unknown_cost(record, figures=reported):
                mine = figures[record["alr_id"]]
                return bool(mine) and all(not figure.costs for figure in mine.values())

            def unknown_basis(record, figures=reported):
                return None in figures[record["alr_id"]]

            groups = {
                "untagged": [r for r in records if _no_project(r, corpus)],
                "cost_is_partial": [r for r in records if r.get("cost_is_partial")],
                "unknown_cost": [r for r in records if unknown_cost(r)],
                "unknown_basis": [r for r in records if unknown_basis(r)],
            }
            for item, rows in groups.items():
                count, money = _item(rows, reported)
                assert shown[item][0] == count, (where, item, "count")
                _money_equal(shown[item][1], money, (where, item))
                dollars += bool(money)
            by_session: dict = {}
            for record in groups["untagged"]:
                by_session.setdefault(record.get("session_id"), []).append(record)
            ranked = []
            for session, rows in by_session.items():
                count, money = _item(rows, reported)
                stake = sum(fig["cost_usd"] or 0.0 for fig in money.values())
                ranked.append((-stake, "" if session is None else session, session, count, money))
            ranked.sort()
            engine_sessions = [(session, count, money)
                               for _, _, session, count, money in ranked[:TOP]]
            assert shown["sessions"] == engine_sessions or _sessions_close(
                shown["sessions"], engine_sessions), where
            assert len(shown["sessions"]) <= TOP
            checked += 1
            problems += shown["problems"]
            sessions += len(shown["sessions"])
        assert checked == len(SETS)
        assert dollars > 0 and sessions > 0


def _sessions_close(shown, engine):
    """Session order ties on a zero stake compare equal once the money does."""
    if len(shown) != len(engine):
        return False
    for got, want in zip(shown, engine, strict=True):
        if got[0] != want[0] or got[1] != want[1]:
            return False
        if got[2] != want[2] and not _same_money(got[2], want[2]):
            return False
    return True


def _same_money(got, want):
    if set(got) != set(want):
        return False
    for name in want:
        g, w = got[name]["cost_usd"], want[name]["cost_usd"]
        if g is None or w is None:
            if g is not w:
                return False
        elif abs(g - w) > 1e-9:
            return False
        if got[name]["complete"] != want[name]["complete"]:
            return False
    return True


def test_the_page_reports_the_same_items_the_data_holds(tmp_path_factory):
    """The screen the page draws reads the document, so its items equal the engine too."""
    require_node()
    _, build = next((n, b) for n, b in SETS if n.startswith("fixture:"))
    tmp = tmp_path_factory.mktemp("health-page")
    paths, _ = prepare(tmp, build, False)
    out = tmp / "site"
    code, said = run("dashboard", "--out", out, *flags_for("utc", False, None), *paths)
    assert code == 0, said
    page = run_page(out, calls=[{"fn": "healthItems", "arg": None}])
    assert page["error"] is None, page["error"]
    doc = page_view(paths, "utc", False, None)
    shown = {item["label"]: item for item in page["calls"][0]}
    counts = doc["health"]["counts"]
    assert shown["Untagged spend (no project)"]["count"] == counts["rows_without_project"]
    assert shown["Partial cost"]["count"] == counts["rows_cost_is_partial"]
    assert shown["Unknown cost"]["count"] == counts["rows_unknown_cost"]
    assert shown["Unknown basis"]["count"] == counts["rows_unstated_basis"]
    assert shown["Problem lines from loading"]["count"] == counts["problems"]
    assert "Metering gaps" not in shown
    assert "required" not in " ".join(shown).lower()


def test_a_rewritten_booking_fold_fails_this_comparison(tmp_path, monkeypatch):
    """The comparison reads the summary, so a builder that re-derives complete fails it."""
    from dashboard_sets import write_jsonl

    from alr_emit.dashboard import builder
    from alr_emit.record import build_record
    real = builder._fold_basis

    def planted(cols, rows):
        folded = real(cols, rows)
        for fig in folded.values():
            fig["complete"] = True
        return folded

    monkeypatch.setattr(builder, "_fold_basis", planted)
    path = write_jsonl(tmp_path / "r.jsonl", [build_record(
        request_id="req-partial", agent_id="agent-1", outcome="ok",
        finished_at="2026-10-01T12:00:00Z", emitted_at="2026-10-01T12:00:01Z",
        cost_usd=0.5, cost_basis="metered", cost_is_partial=True,
        pricing_source="harness_reported", harness="test-cli", model="model-a",
        tokens={"input": 1, "output": 1})])
    doc = builder.build_data([path], tz="utc")
    summary = engine_summary([path], "tag", tz="utc")
    got = doc["health"]["spend"]["cost_is_partial"]["metered"]["complete"]
    want = summary["total"]["reported"]["metered"]["complete"]
    assert got is True and want is False
    with pytest.raises(AssertionError):
        _money_equal(doc["health"]["spend"]["cost_is_partial"],
                     _finish(summary["total"]["reported"]), "planted")
