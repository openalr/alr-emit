"""A correction that arrives after its period is reported, never silently folded in."""

from __future__ import annotations

from decimal import Decimal

from journal_support import rec, run_journal

from alr_emit.amendments import build_cost_correction

DEFAULT = "6100 AI Compute"


def correction(**kw):
    base = {"request_id": "a", "alr_id": "a1", "cost_usd": 2.0, "reason": "invoice",
                "occurred_at": "2026-11-03T09:00:00Z", "correction_id": "fix-1"}
    base.update(kw)
    return build_cost_correction(**base)


def test_a_correction_after_the_period_is_reported_with_both_figures(tmp_path):
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.25), correction()]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    assert "correction after the period: 1 (an adjusting entry in the open period is not generated here)" in report
    assert "fix-1  record a1  metered 1.25 -> metered 2 USD" in report
    # the export is of the records as they stand now, so it carries the corrected figure
    assert sum((Decimal(r["debit"]) for r in rows if r["account"] == DEFAULT), Decimal(0)) == Decimal("2.00")


def test_a_correction_inside_the_period_is_not_reported(tmp_path):
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.25),
            correction(occurred_at="2026-10-31T23:59:59Z")]
    _, report, _, _ = run_journal(tmp_path, docs, "--tz", "utc")
    assert "correction after the period" not in report


def test_the_zone_decides_which_day_a_correction_falls_on(tmp_path):
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.25),
            correction(occurred_at="2026-10-31T22:00:00-05:00")]      # 03:00 on 1 November UTC
    _, report, _, _ = run_journal(tmp_path, docs, "--tz", "utc")
    assert "correction after the period: 1" in report


def test_a_correction_to_a_record_outside_the_period_is_not_reported(tmp_path):
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.25, finished_at="2026-09-10T00:00:00Z"),
            rec(request_id="b", alr_id="b1", cost_usd=1.0),
            correction()]
    _, report, _, _ = run_journal(tmp_path, docs)
    assert "correction after the period" not in report


def test_an_overridden_correction_is_not_reported(tmp_path):
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.25),
            correction(correction_id="old-fix", occurred_at="2026-11-02T00:00:00Z", cost_usd=3.0),
            correction(correction_id="new-fix", occurred_at="2026-11-05T00:00:00Z", cost_usd=4.0)]
    _, report, _, _ = run_journal(tmp_path, docs)
    assert "new-fix" in report and "old-fix" not in report
    assert "correction after the period: 1 " in report
