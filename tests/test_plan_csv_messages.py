"""``alr plan``: plain refusals for an unreadable CSV, a header-only file and a blank
header cell, and a ``--by`` given before the subcommand honoured or refused, never
dropped. All plans here are synthetic."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"
HEADER = ("task,role,hours,rate_usd,budget_usd,planned_start,planned_finish,baseline_method,"
          "baseline_note\n")
PLAN = '{"tasks": [{"task": "P-1:a", "budget_usd": "1", "human_baseline": [], ' \
       '"baseline_method": "estimate", "baseline_note": "n"}]}'


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def planfile(tmp_path: Path, text: str, name: str = "plan.csv") -> Path:
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def new(tmp_path: Path, path: Path):
    return run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
               "--file", tmp_path / "records.jsonl", "--by", "owner-1")


QUOTE = "not CSV: a quote is not closed, or a cell holds a stray quote"


@pytest.mark.parametrize("row", ['P-1:a,,,,1,,,estimate,"n\n', 'P-1:a,,,,1,,,estimate,"n"x\n'])
def test_unreadable_quoting_is_said_in_a_sentence_on_its_line(tmp_path, capsys, row):
    path = planfile(tmp_path, HEADER + row)
    assert new(tmp_path, path)[0] == 2
    err = capsys.readouterr().err
    assert err == f"alr: {path} line 2: {QUOTE}; nothing was written\n"
    assert "Error" not in err


def test_a_cell_too_long_for_the_reader_is_said_plainly(tmp_path, capsys):
    path = planfile(tmp_path, HEADER + 'P-1:a,,,,1,,,estimate,"' + "x" * 140_000 + '"\n')
    assert new(tmp_path, path)[0] == 2
    assert capsys.readouterr().err == (f"alr: {path} line 2: not CSV: a cell is longer than "
                                       "the CSV reader takes; nothing was written\n")


def test_each_reader_error_has_its_own_fixed_sentence():
    assert plans._csv_error_sentence(csv.Error("line contains NUL")) == \
        "a cell holds a NUL character"
    assert plans._csv_error_sentence(csv.Error("',' expected after '\"'")) == \
        "a quote is not closed, or a cell holds a stray quote"


def test_a_header_only_file_is_refused_at_line_1(tmp_path, capsys):
    path = planfile(tmp_path, "task,budget_usd,baseline_method,baseline_note\n")
    assert new(tmp_path, path)[0] == 2
    assert capsys.readouterr().err == (f"alr: {path} line 1: no task rows after the header; "
                                       "a plan holds at least one task; nothing was written\n")


def test_a_blank_header_cell_is_named_plainly(tmp_path, capsys):
    path = planfile(tmp_path, "task,budget_usd,baseline_method,baseline_note,\n"
                              "P-1:a,1,estimate,n,\n")
    assert new(tmp_path, path)[0] == 2
    err = capsys.readouterr().err
    assert err == (f"alr: {path} line 1: header cell 5 is blank; name its column ("
                   + ", ".join(plans.CSV_COLUMNS) + ") or remove the cell (a trailing comma "
                   "leaves one); nothing was written\n")
    assert 'column ""' not in err


def _records(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def test_a_by_before_new_is_the_issuer(tmp_path):
    sink = tmp_path / "records.jsonl"
    code, out = run("plan", "--by", "owner-1", "new", "--project", "P-1", "--basis", "metered",
                    "--from", planfile(tmp_path, PLAN, "plan.json"), "--file", sink)
    assert code == 0 and "issued by owner-1" in out
    assert _records(sink)[0]["issued_by"] == "owner-1"


def test_a_by_before_revise_is_the_issuer(tmp_path):
    sink = tmp_path / "records.jsonl"
    assert run("plan", "new", "--project", "P-1", "--basis", "metered", "--from",
               planfile(tmp_path, PLAN, "plan.json"), "--file", sink, "--by", "owner-1")[0] == 0
    code, _ = run("plan", "--by", "owner-2", "revise", "--project", "P-1", "--basis", "metered",
                  "--from", planfile(tmp_path, PLAN.replace('"n"', '"note"'), "v2.json"),
                  "--file", sink, "--reason", "clearer note")
    assert code == 0
    assert [r["issued_by"] for r in _records(sink)] == ["owner-1", "owner-2"]


def test_the_same_by_before_and_after_is_one(tmp_path):
    sink = tmp_path / "records.jsonl"
    code, _ = run("plan", "--by", "owner-1", "new", "--project", "P-1", "--basis", "metered",
                  "--from", planfile(tmp_path, PLAN, "plan.json"), "--file", sink,
                  "--by", "owner-1")
    assert code == 0 and _records(sink)[0]["issued_by"] == "owner-1"


def test_two_different_bys_are_refused_and_nothing_is_written(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    code, out = run("plan", "--by", "owner-1", "new", "--project", "P-1", "--basis", "metered",
                    "--from", planfile(tmp_path, PLAN, "plan.json"), "--file", sink,
                    "--by", "owner-2")
    assert code == 2 and out == "" and not sink.exists()
    assert capsys.readouterr().err == ('alr: --by is given twice, "owner-1" before new and '
                                       '"owner-2" after it; give it once\n')


@pytest.mark.parametrize("argv", [["show", "--project", "P-1"], ["template"]])
def test_a_by_before_a_command_that_issues_nothing_is_refused(tmp_path, capsys, argv):
    code, out = run("plan", "--by", "owner-1", *argv)
    assert code == 2 and out == ""
    assert capsys.readouterr().err == (f"alr: alr plan {argv[0]} takes no --by (it issues "
                                       f"nothing); remove the --by given before {argv[0]}\n")
