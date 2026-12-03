"""The README's plan section and the help name ``alr plan`` alone and the CSV form."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

README = Path(__file__).resolve().parent.parent / "MANUAL.md"


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    return text.split("## Plans and acceptances", 1)[1].split("\n## ", 1)[0]


def _help(capsys, *argv) -> str:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([*argv, "--help"])
    return " ".join(capsys.readouterr().out.split())


def test_the_readme_shows_alr_plan_alone_and_the_csv_form():
    section = _section()
    flat = " ".join(section.split())
    assert "\nalr plan " in section and "asks for the plan, question by question" in section
    assert "alr plan template --format csv > plan.csv" in section
    assert "--from plan.csv" in section
    for words in ("**`alr plan` on its own** asks for a plan, one question at a time",
                  "Ctrl-C writes nothing (exit 130)", "the end of input (exit 1)",
                  "Without a terminal `alr plan` alone exits 2",
                  "CSV is an input form of the command line only",
                  "one row per task and baseline role",
                  "`plan.csv line 4, column hours: ...`",
                  "A CSV file revises a plan as a JSON file does"):
        assert words in flat, words
    assert "written as JSON or TOML" not in flat
    # The refusals as they are: the rows' refusals exit 2 (line, and column where there is
    # one; line only for a file that is not UTF-8 or not CSV), a revision refusal exits 1.
    for words in ("A refusal of the file's rows names the file, the line and, where there is "
                  "one, the column (`plan.csv line 4, column hours: ...`), and exits 2",
                  "a file that is not UTF-8 or not valid CSV is named with the line only",
                  "A revision refusal (a changed task without a `change`, a `schedule` change "
                  "on a task whose money moved) names the file, the task's line, and the "
                  "`change` column (`plan.csv line 2, column change: ...`) and exits 1, as "
                  "for a JSON plan",
                  "a dropped task with no `dropped` row names the file and the task and "
                  "exits 1 too",
                  "a revision that changes nothing (`nothing changed from version N`) names "
                  "the file only and exits 1 too"):
        assert words in flat, words
    assert "Every refusal names the file, the line and the column" not in flat


def test_the_readme_csv_block_is_the_readme_json_blocks_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    section = _section()
    as_json = section.split("```json\n", 1)[1].split("```", 1)[0]
    as_csv = section.split("```csv\n", 1)[1].split("```", 1)[0]
    sinks = []
    for name, text in (("plan.json", as_json), ("plan.csv", as_csv)):
        path, sink = tmp_path / name, tmp_path / f"{name}.jsonl"
        path.write_text(text, encoding="utf-8")
        code = cli.main(["plan", "new", "--project", "ACME-2026-14", "--basis",
                         "api-equivalent", "--from", str(path), "--file", str(sink),
                         "--by", "owner-1"], out=io.StringIO())
        assert code == 0
        sinks.append(sink.read_bytes())
    assert sinks[0] == sinks[1]


def test_a_revision_that_changes_nothing_names_the_file_only_and_exits_1(
        tmp_path, monkeypatch, capsys):
    """The README's third revision refusal, as the code gives it."""
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    path, sink = tmp_path / "plan.csv", tmp_path / "records.jsonl"
    path.write_text(_section().split("```csv\n", 1)[1].split("```", 1)[0], encoding="utf-8")
    base = ["--project", "ACME-2026-14", "--basis", "api-equivalent", "--from", str(path),
            "--file", str(sink), "--by", "owner-1"]
    assert cli.main(["plan", "new", *base], out=io.StringIO()) == 0
    before = sink.read_bytes()
    capsys.readouterr()
    code = cli.main(["plan", "revise", *base, "--reason", "same"], out=io.StringIO())
    err = capsys.readouterr().err
    assert code == 1
    assert f"{path}: nothing changed from version 1" in err
    assert "line" not in err.replace(str(path), "") and "column" not in err
    assert sink.read_bytes() == before


def test_alr_help_names_alr_plan_alone_and_csv(capsys):
    text = _help(capsys)
    assert "alone, on a terminal, it asks for one; plan files are JSON, CSV, TOML or .xlsx" in text


def test_alr_plan_help_names_the_interview_and_csv(capsys):
    text = _help(capsys, "plan")
    assert "With no subcommand, on a terminal, alr plan asks for the plan one question at " \
           "a time" in text
    assert "JSON, CSV (one row per task and baseline role) or an .xlsx workbook" in text
    assert "alr plan template --format json|toml|csv" in text
    assert "--by NAME" in text and "--file FILE" in text
    assert ".json, .csv or .xlsx, or .toml on Python 3.11+" in " ".join(
        _help(capsys, "plan", "new").split())
    assert "{csv,json,toml}" in _help(capsys, "plan", "template")


def test_the_usage_lines_name_the_forms():
    assert "--from FILE.json|FILE.csv|FILE.toml|FILE.xlsx" in cli.__doc__ and "[--format json|toml|csv]" in cli.__doc__
    assert "alr plan [--by NAME] [--file SINK]" in cli.__doc__
    assert "alr plan [--by NAME] [--file SINK]" in plan_cli.__doc__


PLAN_FILE_FORMS = ("json", "csv", "toml", "xlsx")


def test_every_usage_line_names_each_plan_file_form_the_reader_takes(monkeypatch):
    # Two-way: the forms the usage lines name are the forms plan_file_form takes.
    for doc in (cli.__doc__, plan_cli.__doc__):
        assert "FILE.json|FILE.csv|FILE.toml|FILE.xlsx" in doc
    monkeypatch.setattr(plans, "_tomllib", object())
    for form in PLAN_FILE_FORMS:
        assert plans.plan_file_form(f"plan.{form}") == form
    for other in ("xls", "ods", "txt", "tsv", ""):
        with pytest.raises(plans.PlanInputUnsupported) as caught:
            plans.plan_file_form(f"plan.{other}")
        assert str(caught.value) == ("name a plan file ending in .json, .csv or .xlsx (or "
                                     ".toml, on Python 3.11+)")
