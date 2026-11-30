"""``alr journal``: the period, the records it reads, and what it writes."""

from __future__ import annotations

import csv
import io
import json
from decimal import Decimal

import pytest
from journal_support import (
    MAP_TEXT,
    read_rows,
    rec,
    run,
    run_journal,
    write_jsonl,
    write_map,
)

from alr_emit.amendments import build_cost_correction

GENERIC_HEADER = ["date", "entry_ref", "account", "project", "task", "cost_center",
                  "client", "provider", "dimension", "debit", "credit", "memo"]


def total(rows, column):
    return sum((Decimal(r[column]) for r in rows if r[column]), Decimal(0))


def test_the_journal_reads_the_same_resolved_records_as_summary(tmp_path):
    parent = rec(request_id="p", cost_usd=10.0)
    old = rec(request_id="q", alr_id="old", cost_usd=3.0, emitted_at="2026-10-05T12:00:01Z")
    new = rec(request_id="q", alr_id="new", cost_usd=4.0, supersedes="old",
              emitted_at="2026-10-05T12:00:09Z", finished_at="2026-10-06T08:00:00Z")
    corrected = rec(request_id="c", alr_id="c1", cost_usd=2.0)
    fix = build_cost_correction(request_id="c", alr_id="c1", cost_usd=2.5, reason="invoice",
                                occurred_at="2026-10-07T00:00:00Z")
    in_parent = rec(request_id="k1", parent_request_id="p", parent_inclusion="cost_in_parent",
                    cost_usd=None)
    # an older child that still carries its own figure, and one that carries
    # its share of the parent beside a null figure: neither ever posts
    in_parent_old = rec(request_id="k4", parent_request_id="p", parent_inclusion="cost_in_parent",
                        cost_usd=3.0)
    in_parent_share = rec(request_id="k5", parent_request_id="p",
                          parent_inclusion="cost_in_parent", cost_usd=None)
    in_parent_share["cost_share_usd"] = 2.0
    included = rec(request_id="k2", parent_request_id="p", parent_inclusion="included_in_parent",
                   cost_usd=None)
    separate = rec(request_id="k3", parent_request_id="p", parent_inclusion="separate",
                   cost_usd=0.75)
    docs = [parent, old, new, corrected, fix, in_parent, in_parent_old, in_parent_share,
            included, separate]
    rc, _, rows, _target = run_journal(tmp_path, docs, "--tz", "utc")
    assert rc == 0
    summary_rc, text = run("summary", "--json", "--tz", "utc", str(tmp_path / "records.jsonl"))
    assert summary_rc == 0
    metered = Decimal(0)
    for row in json.loads(text)["rows"]:
        metered += Decimal(str(row["reported"]["metered"]["cost_usd"]))
    assert metered == Decimal("17.25")          # 10 + 4 + 2.5 + 0.75
    assert total(rows, "debit") == metered
    assert total(rows, "credit") == metered


def test_a_cost_in_parent_child_never_posts_its_own_figure_or_its_share(tmp_path):
    # The parent's 10.00 already holds its children's cost. A child's own
    # cost_usd (older files) and its cost_share_usd are breakdowns of that
    # figure; posting either would count the same money twice.
    parent = rec(request_id="p", alr_id="p1", cost_usd=10.0)
    old_style = rec(request_id="k1", alr_id="k1", parent_request_id="p",
                    parent_inclusion="cost_in_parent", cost_usd=3.0, tags=["project:ACME-1"])
    share = rec(request_id="k2", alr_id="k2", parent_request_id="p",
                parent_inclusion="cost_in_parent", cost_usd=None, tags=["cost_center:engineering"])
    share["cost_share_usd"] = 2.0
    rc, report, rows, _ = run_journal(tmp_path, [parent, old_style, share])
    assert rc == 0
    assert [(r["account"], r["debit"], r["credit"]) for r in rows] == [
        ("6100 AI Compute", "10.00", ""), ("2100 Accrued AI Spend", "", "10.00")]
    assert "from 1 record " in report
    for child in ("k1", "k2"):
        assert child not in report


def test_the_period_is_inclusive_and_cut_in_the_chosen_zone(tmp_path):
    docs = [
        rec(request_id="before", cost_usd=1.0, finished_at="2026-09-30T23:59:59Z"),
        rec(request_id="first", cost_usd=2.0, finished_at="2026-10-01T00:00:00Z"),
        rec(request_id="last", cost_usd=4.0, finished_at="2026-10-31T23:59:59Z"),
        rec(request_id="after", cost_usd=8.0, finished_at="2026-11-01T00:00:00Z"),
        # 23:30 at -05:00 on the 31st is already November in UTC
        rec(request_id="edge", cost_usd=16.0, finished_at="2026-10-31T23:30:00-05:00"),
    ]
    rc, _, rows, _ = run_journal(tmp_path, docs, "--tz", "utc")
    assert rc == 0 and total(rows, "debit") == Decimal(6)


def test_synthetic_records_are_left_out(tmp_path):
    docs = [rec(request_id="real", cost_usd=1.0), rec(request_id="fake", cost_usd=5.0, synthetic=True)]
    _, _, rows, _ = run_journal(tmp_path, docs)
    assert total(rows, "debit") == Decimal(1)


def test_the_generic_profile_has_its_columns_and_balances(tmp_path):
    docs = [rec(request_id="a", cost_usd=1.25, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=2.5)]
    rc, _report, rows, target = run_journal(tmp_path, docs, "--profile", "generic")
    assert rc == 0
    with target.open(encoding="utf-8", newline="") as fh:
        assert next(csv.reader(fh)) == GENERIC_HEADER
    assert {r["account"] for r in rows} == {"6110 Acme", "6100 AI Compute", "2100 Accrued AI Spend"}
    assert {r["date"] for r in rows} == {"2026-10-31"}
    assert len({r["entry_ref"] for r in rows}) == 1
    assert total(rows, "debit") == total(rows, "credit") == Decimal("3.75")


def test_files_follow_the_viewer_rules_directory_and_default_sink(tmp_path, monkeypatch):
    folder = tmp_path / "records"
    folder.mkdir()
    write_jsonl(folder / "a.jsonl", [rec(request_id="a", cost_usd=1.0)])
    write_jsonl(folder / "b.jsonl", [rec(request_id="b", cost_usd=2.0)])
    mapping = write_map(tmp_path)
    out = tmp_path / "j.csv"
    rc, _ = run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping),
                "--out", str(out), str(folder))
    assert rc == 0 and total(read_rows(out), "debit") == Decimal(3)
    sink = write_jsonl(tmp_path / "sink.jsonl", [rec(request_id="s", cost_usd=7.0)])
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    out2 = tmp_path / "j2.csv"
    rc, _ = run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping),
                "--out", str(out2))
    assert rc == 0 and total(read_rows(out2), "debit") == Decimal(7)


def test_without_out_the_journal_goes_to_standard_output(tmp_path, capsys):
    records = write_jsonl(tmp_path / "r.jsonl", [rec(request_id="a", cost_usd=1.0)])
    mapping = write_map(tmp_path)
    rc = __import__("alr_emit.viewer.cli", fromlist=["main"]).main(
        ["journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping), str(records)])
    captured = capsys.readouterr()
    assert rc == 0
    assert next(csv.reader(io.StringIO(captured.out))) == GENERIC_HEADER
    assert "entry" in captured.err.lower()


@pytest.mark.parametrize("period", ["2026-10", "2026-10-01", "2026-10-31..2026-10-01",
                                    "2026-13-01..2026-13-02", "2026-10-01..", "..2026-10-31",
                                    "2026-10-01..2026-10-31..2026-11-01"])
def test_a_bad_period_is_refused_and_nothing_is_written(tmp_path, period, capsys):
    rc, _, rows, target = run_journal(tmp_path, [rec(request_id="a")], period=period)
    assert rc == 1 and rows is None and not target.exists()
    assert "period" in capsys.readouterr().err


def test_a_bad_or_missing_map_writes_nothing(tmp_path, capsys):
    bad = MAP_TEXT.replace('key = "project"', 'key = "model"')
    rc, _, rows, target = run_journal(tmp_path, [rec(request_id="a")], map_text=bad)
    assert rc == 1 and rows is None and not target.exists()
    assert "[acme]" in capsys.readouterr().err
    records = write_jsonl(tmp_path / "r2.jsonl", [rec(request_id="a")])
    rc, _ = run("journal", "--period", "2026-10-01..2026-10-31", "--map",
                str(tmp_path / "nope.toml"), "--out", str(tmp_path / "x.csv"), str(records))
    assert rc == 1 and not (tmp_path / "x.csv").exists()


def test_a_period_with_nothing_to_post_is_refused_and_writes_nothing(tmp_path, capsys):
    rc, _, _rows, target = run_journal(tmp_path, [rec(request_id="a", finished_at="2026-09-01T00:00:00Z")])
    assert rc == 1 and not target.exists()
    assert "nothing to post" in capsys.readouterr().err


def test_an_existing_out_file_is_kept_when_the_export_is_refused(tmp_path):
    target = tmp_path / "journal.csv"
    target.write_text("keep me\n", encoding="utf-8")
    run_journal(tmp_path, [rec(request_id="a")], period="2026-10-31..2026-10-01")
    assert target.read_text(encoding="utf-8") == "keep me\n"


def test_the_report_names_the_unreadable_lines_as_summary_does(tmp_path):
    """A line the reader cannot use is counted in the journal's report with the
    footer line alr summary prints; the export still posts the rest."""
    records = write_jsonl(tmp_path / "records.jsonl", [rec(request_id="a", cost_usd=1.0)])
    with records.open("a", encoding="utf-8") as fh:
        fh.write('{"alr_schema": "alr/0.1", "cut\n{"twice": 1, "twice": 2}\n')
    footer = "2 lines or records could not be used; 'alr check' lists them."
    _, summary = run("summary", "--tz", "utc", str(records))
    assert footer in summary.splitlines(), summary
    mapping = write_map(tmp_path)
    rc, report = run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping),
                     "--out", str(tmp_path / "journal.csv"), "--tz", "utc", str(records))
    assert rc == 0 and report.splitlines()[-1] == footer, report
    assert report.startswith("entry ALR-") and "1.00 posted from 1 record" in report, report
    rc, report = run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping),
                     "--out", str(tmp_path / "clean.csv"), "--tz", "utc",
                     str(write_jsonl(tmp_path / "clean.jsonl", [rec(request_id="a")])))
    assert rc == 0 and "could not be used" not in report, report
