"""``alr plan new|revise --from FILE.csv``: a plan written as CSV, one row per task and role."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"

# The same plan as JSON and as CSV. The CSV's columns are in another order than the
# list, the design task's two roles are on rows that are not next to each other, and
# its later row leaves the task-level cells blank.
JSON_TWIN = """
{"tasks": [
  {"task": "P-1:design", "budget_usd": "6.00",
   "planned_start": "2026-10-23", "planned_finish": "2026-10-24T17:30:00Z",
   "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"},
                      {"role": "reviewer, part-time", "hours": "1.5", "rate_usd": "95.50"}],
   "baseline_method": "quote", "baseline_note": "two quotes, \\"lowest\\" taken"},
  {"task": "P-1:build", "budget_usd": "1234.5",
   "human_baseline": [{"role": "engineer", "hours": "40", "rate_usd": "120"}],
   "baseline_method": "estimate"},
  {"task": "P-1:orchestration", "budget_usd": "2", "human_baseline": [],
   "baseline_method": "estimate", "baseline_note": "counted in design"}
]}
"""

HEADER = ("task,role,hours,rate_usd,budget_usd,planned_start,planned_finish,baseline_method,"
          "baseline_note\n")
CSV_TWIN = (HEADER
            + 'P-1:design,senior engineer,8,150,6.00,2026-10-23,2026-10-24T17:30:00Z,quote,'
              '"two quotes, ""lowest"" taken"\n'
            + "P-1:build,engineer,40,120,1234.5,,,estimate,\n"
            + "P-1:orchestration,,,,2,,,estimate,counted in design\n"
            + ',,,,,,,,\n'                                       # a blank row is skipped
            + 'P-1:design,"reviewer, part-time",1.5,95.50,,,,,\n')


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def planfile(tmp_path, text, name="plan.csv", *, raw=None):
    path = tmp_path / name
    if raw is not None:
        path.write_bytes(raw)
    else:
        path.write_text(text, encoding="utf-8", newline="")
    return path


def new(sink, path, project="P-1"):
    return run("plan", "new", "--project", project, "--basis", "metered", "--from", path,
               "--file", sink, "--by", "owner-1")


def lines(sink):
    return sink.read_text(encoding="utf-8").splitlines() if sink.exists() else []


def test_a_csv_plan_and_its_json_twin_issue_identical_records(tmp_path):
    as_csv, as_json = tmp_path / "csv.jsonl", tmp_path / "json.jsonl"
    assert new(as_csv, planfile(tmp_path, CSV_TWIN))[0] == 0
    assert new(as_json, planfile(tmp_path, JSON_TWIN, "plan.json"))[0] == 0
    assert as_csv.read_bytes() == as_json.read_bytes()
    [line] = lines(as_csv)
    # the figures keep the text written: 6.00 stays 6.00, 95.50 stays 95.50
    assert '"budget_usd":6.00,' in line and '"rate_usd":95.50}' in line
    assert '"human_baseline":[],' in line


def test_the_same_plan_as_a_spreadsheet_writes_it(tmp_path):
    # a byte-order mark and CRLF line ends, as spreadsheets save CSV
    raw = b"\xef\xbb\xbf" + CSV_TWIN.replace("\n", "\r\n").encode("utf-8")
    as_csv, as_json = tmp_path / "csv.jsonl", tmp_path / "json.jsonl"
    assert new(as_csv, planfile(tmp_path, None, "sheet.CSV", raw=raw))[0] == 0
    assert new(as_json, planfile(tmp_path, JSON_TWIN, "plan.json"))[0] == 0
    assert as_csv.read_bytes() == as_json.read_bytes()


def test_the_reader_gives_the_members_a_json_file_holds():
    read = plans.read_plan_csv(CSV_TWIN)
    assert read.first_line == {"P-1:design": 2, "P-1:build": 3, "P-1:orchestration": 4}
    design = read.data["tasks"][0]
    assert design["human_baseline"] == [
        {"role": "senior engineer", "hours": "8", "rate_usd": "150"},
        {"role": "reviewer, part-time", "hours": "1.5", "rate_usd": "95.50"}]
    assert plans.read_plan_file(CSV_TWIN, "x.csv") == read.data


def test_a_quoted_cell_over_two_lines_keeps_the_line_numbers_of_the_file():
    text = (HEADER + 'P-1:a,,,,1,,,estimate,"first line\nsecond line"\n'
            + "P-1:b,,,,x,,,estimate,note\n")
    with pytest.raises(plans.CsvPlanError) as caught:
        plans.read_plan_csv(text)
    assert str(caught.value).startswith("line 4, column budget_usd: ")


BAD_ROWS = [
    # (the CSV, line, column, a fragment of the reason)
    ("task,budget_usd,cost\nP-1:a,1,2\n", 1, '"cost"', "an unknown column"),
    ("task,budget_usd,task\nP-1:a,1,P-1:b\n", 1, "task", "names this column twice"),
    ("budget_usd,baseline_method\n1,estimate\n", 1, "task", "needs task and budget_usd"),
    ("task,baseline_method\nP-1:a,estimate\n", 1, "budget_usd", "needs task and budget_usd"),
    ("task,budget_usd,role,hours\nP-1:a,1,x,2\n", 1, "rate_usd", "come together"),
    ("", 1, None, "no header row"),
    ("task,budget_usd,baseline_method,baseline_note\n", 1, None, "no task rows"),
    (HEADER + ",,,,1,,,estimate,n\n", 2, "task", "task is required"),
    (HEADER + "P 1,,,,1,,,estimate,n\n", 2, "task", "cannot be a task: tag value"),
    (HEADER + "P-1:a,,,,,,,estimate,n\n", 2, "budget_usd", "budget_usd is required"),
    (HEADER + "P-1:a,,,,1.005,,,estimate,n\n", 2, "budget_usd", "more than 2 decimal places"),
    (HEADER + "P-1:a,,,,1 000,,,estimate,n\n", 2, "budget_usd", "is not a decimal figure"),
    (HEADER + "P-1:a,,,,-1,,,estimate,n\n", 2, "budget_usd", "is negative"),
    (HEADER + "P-1:a,,,,1,23/10/2026,2026-10-24,estimate,n\n", 2, "planned_start",
     "is not an RFC 3339 full-date"),
    (HEADER + "P-1:a,,,,1,2026-10-23,,estimate,n\n", 2, "planned_finish", "together, or neither"),
    (HEADER + "P-1:a,,,,1,,2026-10-23,estimate,n\n", 2, "planned_start", "together, or neither"),
    (HEADER + "P-1:a,,,,1,2026-10-24,2026-10-23,estimate,n\n", 2, "planned_finish",
     "is before planned_start"),
    (HEADER + "P-1:a,,,,1,,,guess,n\n", 2, "baseline_method", "is not one of estimate"),
    (HEADER + "P-1:a,x,1,2,1,,,,n\n", 2, "baseline_method", "needs a baseline_method"),
    (HEADER + "P-1:a,,,,1,,,estimate,\n", 2, "baseline_note", "non-empty baseline_note"),
    (HEADER + "P-1:a,,,,1,,,estimate,\" \"\n", 2, "baseline_note", "non-empty baseline_note"),
    (HEADER + "P-1:a,x,,2,1,,,estimate,n\n", 2, "hours", "and hours is blank"),
    (HEADER + "P-1:a,,8,2,1,,,estimate,n\n", 2, "role", "and role is blank"),
    (HEADER + "P-1:a,\" \",8,2,1,,,estimate,n\n", 2, "role", "must not be empty"),
    (HEADER + "P-1:a,x,8h,2,1,,,estimate,n\n", 2, "hours", "is not a decimal figure"),
    (HEADER + "P-1:a,x,8,1e3,1,,,estimate,n\n", 2, "rate_usd", "is not a decimal figure"),
    (HEADER + "P-1:a,x,8,2,1,,,estimate,n\nP-1:a,y,1,2,5,,,,\n", 3, "budget_usd",
     "differs from the task's first row (line 2)"),
    (HEADER + "P-1:a,x,8,2,1,,,estimate,n\nP-1:b,,,,1,,,estimate,n\nP-1:a,,,,,,,quote,\n", 4,
     "baseline_method", "differs from the task's first row (line 2)"),
    (HEADER + "P-1:a,,,,1,,,estimate,n\nP-1:b,,,,1,,,estimate\n", 3, "baseline_note",
     "8 cells, and the header names 9"),
    (HEADER + "P-1:a,,,,1,,,estimate,n,extra\n", 2, "10 (beyond the header)",
     "10 cells, and the header names 9"),
    (HEADER + 'P-1:a,,,,1,,,estimate,"n\n', 2, None, "not CSV"),
    (HEADER + 'P-1:a,,,,1,,,estimate,"n"x\n', 2, None, "not CSV"),
]


@pytest.mark.parametrize("text,line,column,fragment", BAD_ROWS)
def test_every_refusal_names_the_file_the_line_and_the_column(tmp_path, capsys, text, line,
                                                              column, fragment):
    sink = tmp_path / "records.jsonl"
    path = planfile(tmp_path, text)
    code, out = new(sink, path)
    err = capsys.readouterr().err
    where = f"{path} line {line}" + (f", column {column}: " if column else ": ")
    assert code == 2 and out == "" and lines(sink) == []
    assert err.startswith(f"alr: {where}"), err
    assert fragment in err and err.rstrip("\n").endswith("nothing was written")


def test_a_file_that_is_not_utf8_names_its_line(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    raw = (HEADER + "P-1:a,,,,1,,,estimate,n\n").encode() + b"P-1:b,,,,1,,,estimate,caf\xe9\n"
    path = planfile(tmp_path, None, raw=raw)
    assert new(sink, path)[0] == 2 and lines(sink) == []
    assert capsys.readouterr().err.startswith(f"alr: {path} line 3: not valid UTF-8")


def test_a_csv_revision_that_changes_only_a_note_is_issued(tmp_path):
    sink = tmp_path / "records.jsonl"
    assert new(sink, planfile(tmp_path, CSV_TWIN))[0] == 0
    path = planfile(tmp_path, CSV_TWIN.replace("counted in design", "counted in the design task"),
                    "v2.csv")
    code, out = run("plan", "revise", "--project", "P-1", "--basis", "metered", "--from", path,
                    "--file", sink, "--by", "owner-1", "--reason", "clearer note")
    assert code == 0 and "version 2" in out and len(lines(sink)) == 2


def test_a_csv_revision_that_needs_a_change_names_the_task_row_and_the_change_column(tmp_path,
                                                                                    capsys):
    sink = tmp_path / "records.jsonl"
    assert new(sink, planfile(tmp_path, CSV_TWIN))[0] == 0
    path = planfile(tmp_path, CSV_TWIN.replace("P-1:build,engineer,40,120,1234.5",
                                               "P-1:build,engineer,40,120,1300"), "v2.csv")
    code, _ = run("plan", "revise", "--project", "P-1", "--basis", "metered", "--from", path,
                  "--file", sink, "--by", "owner-1", "--reason", "re-estimated")
    err = capsys.readouterr().err
    assert code == 1 and len(lines(sink)) == 1
    assert err.startswith(f"alr: {path} line 3, column change: task P-1:build differs from "
                          "version 1: give its change")
    assert plan_cli.CSV_CHANGE_HINT in err and err.rstrip("\n").endswith("nothing was written")


def test_a_json_revision_refusal_is_unchanged(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    assert new(sink, planfile(tmp_path, JSON_TWIN, "plan.json"))[0] == 0
    path = planfile(tmp_path, JSON_TWIN.replace('"1234.5"', '"1300"'), "v2.json")
    code, _ = run("plan", "revise", "--project", "P-1", "--basis", "metered", "--from", path,
                  "--file", sink, "--by", "owner-1", "--reason", "re-estimated")
    err = capsys.readouterr().err
    assert code == 1
    assert err.startswith("alr: task P-1:build differs from version 1: give its change")
    assert plan_cli.CSV_CHANGE_HINT not in err


# ------------------------------------------------------------------ the CSV template

KIT_CSV = Path(__file__).resolve().parent.parent / "kit" / "plan-template.csv"


def test_template_format_csv_prints_the_csv_twin_of_the_json_template(tmp_path):
    assert run("plan", "template", "--format", "csv") == (0, plan_cli.CSV_TEMPLATE)
    as_csv, as_json = tmp_path / "csv.jsonl", tmp_path / "json.jsonl"
    for sink, path in ((as_csv, planfile(tmp_path, plan_cli.CSV_TEMPLATE)),
                       (as_json, planfile(tmp_path, plan_cli.JSON_TEMPLATE, "plan.json"))):
        assert new(sink, path, project="PROJECT")[0] == 0
    assert as_csv.read_bytes() == as_json.read_bytes()


def test_the_labelled_template_lists_csv_as_a_third_form():
    code, text = run("plan", "template")
    assert code == 0
    assert text == ("# plan.json (every Python): alr plan template --format json > plan.json\n"
                    + plan_cli.JSON_TEMPLATE
                    + "\n# plan.toml (Python 3.11+): alr plan template --format toml > plan.toml\n"
                    + plan_cli.TOML_TEMPLATE
                    + "\n# plan.csv (every Python; a spreadsheet saved as CSV): "
                      "alr plan template --format csv > plan.csv\n"
                    + plan_cli.CSV_TEMPLATE)


def test_the_kit_ships_the_csv_template_and_it_issues_the_json_templates_plan(tmp_path):
    assert KIT_CSV.read_bytes() == plan_cli.CSV_TEMPLATE.encode("utf-8")
    as_kit, as_json = tmp_path / "kit.jsonl", tmp_path / "json.jsonl"
    assert new(as_kit, KIT_CSV, project="PROJECT")[0] == 0
    assert new(as_json, planfile(tmp_path, plan_cli.JSON_TEMPLATE, "plan.json"),
               project="PROJECT")[0] == 0
    assert as_kit.read_bytes() == as_json.read_bytes()
