"""``alr summary --by work_type`` and the dashboard group by the kind of work.

``work_type`` is a reserved key (SPEC 2.3), so each record is in exactly one row: its
value, ``(ambiguous)`` when it holds two, ``(none)`` when it holds none. The rows add up
to the total, basis by basis, and a turn's cost share is booked under the turn's own
value, as for ``task``. The dashboard reads the same rows from its ``rk_work_type``
column and offers a ``Work type`` dimension, as it does ``Task``.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from dashboard_conformance import assert_doc_conforms, view

from alr_emit.dashboard import build_data
from alr_emit.dashboard import site as site_mod
from alr_emit.record import build_record
from alr_emit.viewer import cli
from alr_emit.viewer.summary import DIMENSIONS

JS = (Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
      / "dashboard.js").read_text(encoding="utf-8")


def _record(request_id, *, cost=None, share=None, tags=(), turn=None, parent=None,
            basis="metered"):
    doc = build_record(
        request_id=request_id, agent_id="agent-w", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z",
        cost_usd=cost, pricing_source="harness_reported" if (cost or share) else "unknown",
        harness="acme-cli", cost_basis=basis, session_id="sess-w",
        tokens={"input": 10, "output": 1}, turn_index=turn, parent_request_id=parent,
        parent_inclusion="cost_in_parent" if parent else None, cost_share_usd=share)
    doc["tags"] = list(tags)       # as written; two values of one key included
    return doc


def _docs():
    return [
        _record("w1", cost=1.0, tags=["project:p", "work_type:plan"]),
        _record("w2", cost=2.0, tags=["project:p", "work_type:build", "task:p:a"]),
        _record("w3", cost=0.5, basis="api-equivalent", tags=["work_type:build"]),
        _record("w4", cost=4.0, tags=["project:p"]),                                  # no work_type
        _record("w5", cost=8.0, tags=["work_type:build", "work_type:review"]),         # two values
        # a session of 3.0 whose turns state shares of it, under other kinds of work
        _record("sess", cost=3.0, tags=["work_type:plan"]),
        _record("sess:t1", share=1.25, turn=1, parent="sess", tags=["work_type:build"]),
        _record("sess:t2", share=0.5, turn=2, parent="sess", tags=["work_type:review"]),
    ]


def _write(tmp_path, docs):
    path = tmp_path / "w.jsonl"
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    return path


def _summary(path, *extra):
    out = io.StringIO()
    assert cli.main(["summary", "--by", "work_type", "--tz", "utc", *extra, str(path)], out=out) == 0
    return out.getvalue()


def _costs(row):
    return {b: f["cost_usd"] for b, f in row["reported"].items()}


def test_work_type_is_a_summary_dimension():
    assert "work_type" in DIMENSIONS


def test_by_work_type_books_each_record_once_and_the_rows_add_up(tmp_path):
    got = json.loads(_summary(_write(tmp_path, _docs()), "--json"))
    assert got["by"] == "work_type"
    rows = {r["key"]: r for r in got["rows"]}
    assert set(rows) == {"plan", "build", "review", "(ambiguous)", "(none)"}
    assert rows["(none)"]["records"] == 1                         # w4, untagged for work_type
    assert rows["(ambiguous)"]["records"] == 1                    # w5, never split or guessed
    assert sum(r["records"] for r in got["rows"]) == got["total"]["records"]
    for basis in ("metered", "api-equivalent"):
        rows_sum = sum(_costs(r).get(basis) or 0 for r in got["rows"])
        assert abs(rows_sum - _costs(got["total"])[basis]) < 1e-9, basis
    # the session's turns move their shares to their own kind of work; plan keeps the rest
    assert abs(_costs(rows["plan"])["metered"] - (1.0 + 3.0 - 1.25 - 0.5)) < 1e-9
    assert abs(_costs(rows["build"])["metered"] - (2.0 + 1.25)) < 1e-9
    assert abs(_costs(rows["review"])["metered"] - 0.5) < 1e-9


def test_by_work_type_prints_one_row_per_value(tmp_path):
    text = _summary(_write(tmp_path, _docs()))
    for key in ("plan", "build", "review", "(ambiguous)", "(none)"):
        assert re.search(rf"^{re.escape(key)}\s", text, re.M), (key, text)


def test_the_dashboard_offers_work_type_as_a_reserved_dimension():
    assert JS.count('{ id: "work_type", label: "Work type (split by turn shares)", kind: "reserved",') == 1
    assert 'column: "rk_work_type", reserved: "work_type" }' in JS


def test_the_dashboard_groups_by_work_type_as_alr_summary_does(tmp_path):
    path = _write(tmp_path, _docs())
    built = build_data([path], tz="utc")
    assert "work_type" in built["reserved_dicts"]
    assert sorted(built["reserved_dicts"]["work_type"]) == ["build", "plan", "review"]
    doc = view(site_mod.read_data_js(site_mod.data_js(built)))
    assert "rk_work_type" in doc["columns"]
    assert assert_doc_conforms(doc, [path], "work_type", "utc", False, None) > 0
