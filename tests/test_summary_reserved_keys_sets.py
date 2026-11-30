"""The reserved-key dimensions against the existing ones, on every dashboard input set.

For every set (``dashboard_sets.build_sets``: the fixtures, the seeded random corpora and the
hand-built cases) and every configuration (each ``--tz``, with and without a price book, with
and without ``--include-synthetic``), ``alr summary --by <reserved key> --json``:

- has the total of every other dimension, exactly, and its rows add up to it (one row per
  record; a share added and the share taken are the same number), records, tokens and cost
  per basis, and the estimate; the bookings add up to the total's plus one per share;
- holds in each value row exactly the records of the tag row ``key:value``, and in
  ``(ambiguous)`` those of ``key:(ambiguous)``, with the tag row's figures (the shares moved
  as the tag rows move them); ``(none)`` holds every other record.

The existing dimensions themselves are unchanged by the new ones (their ``--json`` output is
byte-identical to the release before them); this file pins how the two agree.
"""

from __future__ import annotations

import itertools

import pytest
from dashboard_conformance import engine_summary
from dashboard_page_support import pinned_local_zone
from test_dashboard_conformance_suite import CONFIGS, SETS, label, prepare

from alr_emit.record import TOKEN_KEYS
from alr_emit.viewer.summary import AMBIGUOUS_VALUE, NONE, RESERVED_DIMENSIONS

MATRIX = [pytest.param(name, build, tz, book, synth,
                       id=f"{name}|tz={tz}|book={'yes' if book else 'no'}|synthetic={'yes' if synth else 'no'}")
          for (name, build), (tz, book, synth) in itertools.product(SETS, CONFIGS)]


@pytest.fixture(autouse=True)
def _local_zone_pinned():
    with pinned_local_zone():
        yield


def _figures(row):
    """A row's figures, the share fields and the key left out."""
    return {k: v for k, v in row.items()
            if k not in ("key", "share_records", "remainder", "share_allocation")}


def _assert_rows_equal(got, want, where):
    got, want = _figures(got), _figures(want)
    assert set(got["reported"]) == set(want["reported"]), (where, "bases")
    for basis, fig in got["reported"].items():
        other = want["reported"][basis]
        assert (fig["records"], fig["complete"]) == (other["records"], other["complete"]), (where, basis)
        if other["cost_usd"] is None:
            assert fig["cost_usd"] is None, (where, basis)
        else:
            assert fig["cost_usd"] == pytest.approx(other["cost_usd"], rel=1e-9, abs=1e-9), (where, basis)
    rest = ("records", "requests", "tokens", "unknown_cost_records", "included_in_parent_records")
    assert {k: got[k] for k in rest} == {k: want[k] for k in rest}, where
    e, w = got["estimate"], want["estimate"]
    assert e["cost_usd"] == pytest.approx(w["cost_usd"], rel=1e-9, abs=1e-9), where
    assert {k: v for k, v in e.items() if k != "cost_usd"} == \
           {k: v for k, v in w.items() if k not in ("cost_usd",)}, where


@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_the_reserved_keys_agree_with_the_tag_rows_and_the_total(name, build, tz, book, synth, tmp_path):
    paths, book_file = prepare(tmp_path, build, book)
    where = label(name, tz, book, synth)
    day = engine_summary(paths, "day", tz, synth, book_file)
    tag = {r["key"]: r for r in engine_summary(paths, "tag", tz, synth, book_file)["rows"]}
    for key in RESERVED_DIMENSIONS:
        got = engine_summary(paths, key, tz, synth, book_file)
        at = (where, key)
        assert got["total"] == day["total"], at
        rows = {r["key"]: r for r in got["rows"]}
        assert len(rows) == len(got["rows"]), (at, "a row twice")
        assert sum(r["records"] for r in got["rows"]) == got["total"]["records"], at
        for k in TOKEN_KEYS:
            assert sum(r["tokens"][k] for r in got["rows"]) == got["total"]["tokens"][k], (at, k)
        extra = 0
        for basis, fig in got["total"]["reported"].items():
            parts = [r["reported"][basis] for r in got["rows"] if basis in r["reported"]]
            # each share reported is one booking more on its row than the total holds
            assert sum(p["records"] for p in parts) >= fig["records"], (at, basis)
            extra += sum(p["records"] for p in parts) - fig["records"]
            if fig["cost_usd"] is not None:
                assert sum(p["cost_usd"] or 0.0 for p in parts) == pytest.approx(
                    fig["cost_usd"], rel=1e-9, abs=1e-9), (at, basis)
        assert extra == sum(r.get("share_records", 0) for r in got["rows"]), (at, "shares")
        for row in got["rows"]:
            assert set(row["reported"]) <= set(got["total"]["reported"]), (at, row["key"])
        assert sum(r["estimate"]["cost_usd"] for r in got["rows"]) == pytest.approx(
            got["total"]["estimate"]["cost_usd"], rel=1e-9, abs=1e-9), at
        named = {k for k in tag if k.startswith(key + ":")}
        want = {(AMBIGUOUS_VALUE if k == f"{key}:{AMBIGUOUS_VALUE}" else k.split(":", 1)[1]) for k in named}
        assert set(rows) - {NONE} == want, at
        for value, row in rows.items():
            if value == NONE:
                continue
            tag_key = f"{key}:{value}"
            _assert_rows_equal(row, tag[tag_key], (at, value))
        if NONE in rows:
            others = sum(r["records"] for v, r in rows.items() if v != NONE)
            assert rows[NONE]["records"] == got["total"]["records"] - others, at


def test_the_sets_hold_ambiguous_none_and_shared_rows(tmp_path):
    """Not vacuous: the sets give an ambiguous row, a (none) row and a value row that a share
    moved, whose figure is its tag row's."""
    build = dict(SETS)["cost-shares"]
    paths, _ = prepare(tmp_path, build, False)
    rows = {r["key"]: r for r in engine_summary(paths, "project", "utc")["rows"]}
    raw = {r["key"]: r for r in engine_summary(paths, "tag", "utc")["rows"]}
    assert AMBIGUOUS_VALUE in rows
    assert NONE in {r["key"] for r in engine_summary(paths, "cost_center", "utc")["rows"]}
    moved = [v for v, r in rows.items() if v != NONE and r.get("share_records")]
    assert moved, "no set moves a share onto a reserved value"
    for value in moved:
        assert rows[value]["reported"]["metered"]["cost_usd"] == pytest.approx(
            raw[f"project:{value}"]["reported"]["metered"]["cost_usd"]), value
