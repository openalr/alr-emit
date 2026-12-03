"""``alr plan revise --from FILE.csv``: a CSV plan carries a revision's change and drops.

A task's ``change`` is a column on its first row; each dropped task is a row of its own
with ``dropped`` true and its ``change``. The plan issued is the same document as from
the JSON file that carries the same members. All plans here are synthetic.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"

V1 = """
{"tasks": [
  {"task": "P-1:design", "budget_usd": "6.00",
   "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"}],
   "baseline_method": "estimate", "baseline_note": "contractor rate"},
  {"task": "P-1:review", "budget_usd": "3", "human_baseline": [],
   "baseline_method": "estimate", "baseline_note": "no people"},
  {"task": "P-1:orchestration", "budget_usd": "2", "human_baseline": [],
   "baseline_method": "estimate", "baseline_note": "counted in design"}
]}
"""

# Version 2: design re-estimated (budget and a second role), build added, review the same,
# orchestration dropped.
V2_JSON = """
{"tasks": [
  {"task": "P-1:design", "budget_usd": "8.00",
   "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"},
                      {"role": "reviewer", "hours": "2", "rate_usd": "90"}],
   "baseline_method": "estimate", "baseline_note": "contractor rate", "change": "re_estimate"},
  {"task": "P-1:build", "budget_usd": "4", "human_baseline": [],
   "baseline_method": "estimate", "baseline_note": "written by the model", "change": "scope"},
  {"task": "P-1:review", "budget_usd": "3", "human_baseline": [],
   "baseline_method": "estimate", "baseline_note": "no people"}
],
 "dropped_tasks": [{"task": "P-1:orchestration", "change": "scope"}]}
"""

HEADER = ("task,budget_usd,change,role,hours,rate_usd,baseline_method,baseline_note,"
          "dropped\n")
V2_CSV = (HEADER
          + "P-1:orchestration,,scope,,,,,,true\n"            # the drop, a row of its own
          + "P-1:design,8.00,re_estimate,senior engineer,8,150,estimate,contractor rate,\n"
          + "P-1:build,4,scope,,,,estimate,written by the model,\n"
          + "P-1:review,3,,,,,estimate,no people,\n"
          + "P-1:design,,,reviewer,2,90,,,\n")


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def planfile(tmp_path: Path, text: str, name: str) -> Path:
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def issue_v1(tmp_path: Path, sink: Path) -> None:
    code, _ = run("plan", "new", "--project", "P-1", "--basis", "metered", "--from",
                  planfile(tmp_path, V1, "v1.json"), "--file", sink, "--by", "owner-1")
    assert code == 0


def revise(sink: Path, path: Path):
    return run("plan", "revise", "--project", "P-1", "--basis", "metered", "--from", path,
               "--file", sink, "--by", "owner-1", "--reason", "the design grew")


def test_a_csv_revise_that_changes_adds_and_drops_issues_its_json_twins_document(tmp_path):
    as_csv, as_json = tmp_path / "csv.jsonl", tmp_path / "json.jsonl"
    for sink in (as_csv, as_json):
        issue_v1(tmp_path, sink)
    assert revise(as_csv, planfile(tmp_path, V2_CSV, "v2.csv"))[0] == 0
    assert revise(as_json, planfile(tmp_path, V2_JSON, "v2.json"))[0] == 0
    csv_lines = as_csv.read_bytes().splitlines()
    json_lines = as_json.read_bytes().splitlines()
    assert len(csv_lines) == len(json_lines) == 2
    assert csv_lines[1] == json_lines[1]                       # the version-2 sink line
    line = csv_lines[1].decode("utf-8")
    assert '"plan_version":2' in line
    assert '"dropped_tasks":[{"task":"P-1:orchestration","change":"scope"}]' in line
    assert '"task":"P-1:design","budget_usd":8.00,' in line and '"change":"re_estimate"' in line


def test_the_reader_reads_the_change_column_and_the_dropped_rows():
    read = plans.read_plan_csv(V2_CSV)
    assert read.data["dropped_tasks"] == [{"task": "P-1:orchestration", "change": "scope"}]
    assert [t.get("change") for t in read.data["tasks"]] == ["re_estimate", "scope", None]
    assert read.first_line == {"P-1:orchestration": 2, "P-1:design": 3, "P-1:build": 4,
                               "P-1:review": 5}
    assert plans.read_plan_csv(plan_cli.CSV_TEMPLATE).data.get("dropped_tasks") is None


def test_a_changed_task_without_its_change_is_refused_naming_the_line_and_the_column(
        tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    issue_v1(tmp_path, sink)
    before = sink.read_bytes()
    path = planfile(tmp_path, V2_CSV.replace("8.00,re_estimate,", "8.00,,"), "v2.csv")
    code, out = revise(sink, path)
    err = capsys.readouterr().err
    assert code == 1 and out == "" and sink.read_bytes() == before
    assert err == (f"alr: {path} line 3, column change: task P-1:design differs from version 1: "
                   "give its change (scope, re_estimate, basis, schedule); in a CSV plan a "
                   "task's change goes in its change column, on the task's first row, and "
                   "each dropped task is a row of its own with dropped true and its change; "
                   "nothing was written\n")


def test_a_schedule_change_that_moved_money_names_the_change_column(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    issue_v1(tmp_path, sink)
    path = planfile(tmp_path, V2_CSV.replace("8.00,re_estimate,", "8.00,schedule,"), "v2.csv")
    assert revise(sink, path)[0] == 1
    assert capsys.readouterr().err.startswith(
        f"alr: {path} line 3, column change: task P-1:design: change schedule moves no money")


def test_a_drop_with_no_dropped_row_names_the_file_and_the_task(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    issue_v1(tmp_path, sink)
    path = planfile(tmp_path, V2_CSV.replace("P-1:orchestration,,scope,,,,,,true\n", ""),
                    "v2.csv")
    assert revise(sink, path)[0] == 1
    err = capsys.readouterr().err
    assert err.startswith(f"alr: {path}: version 1 holds P-1:orchestration, which this file "
                          "drops: give each a dropped_tasks entry with its change")
    assert plan_cli.CSV_CHANGE_HINT in err


def test_a_dropped_row_for_a_task_the_previous_version_lacks_names_its_line(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    issue_v1(tmp_path, sink)
    path = planfile(tmp_path, V2_CSV + "P-1:ghost,,scope,,,,,,true\n", "v2.csv")
    assert revise(sink, path)[0] == 1
    assert capsys.readouterr().err.startswith(
        f"alr: {path} line 7, column task: dropped task P-1:ghost is not in version 1")


def test_a_version_1_plan_with_a_change_is_refused_as_for_json(tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    path = planfile(tmp_path, HEADER + "P-1:a,1,scope,,,,estimate,n,\n", "v1.csv")
    code, _ = run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
                  "--file", sink, "--by", "owner-1")
    assert code == 1 and not sink.exists()
    assert capsys.readouterr().err.startswith(
        f"alr: {path} line 2, column task: task P-1:a: a version-1 plan has nothing to change "
        "from; remove change")


BAD_DROPS = [
    # (the rows after HEADER, line, column, a fragment of the reason)
    ("P-1:a,,scope,,,,,,yes\n", 2, "dropped", '"yes" is not true or false'),
    ("P-1:b,1,,,,,estimate,n,no\n", 2, "dropped", '"no" is not true or false; a dropped '
                                                  "task's row says true, and every other row "
                                                  "leaves it blank or says false"),
    ("P-1:a,,,,,,,,true\n", 2, "change", "a dropped task needs its change (scope, re_estimate, "
                                         "basis)"),
    ("P-1:a,,schedule,,,,,,true\n", 2, "change", '"schedule" is not one of scope, re_estimate, '
                                                 "basis"),
    ("P-1:a,1,scope,,,,,,true\n", 2, "budget_usd", "a dropped task's row holds only task, "
                                                   "change and dropped"),
    ("P-1:a,,scope,x,1,2,,,true\n", 2, "role", "a dropped task's row holds only"),
    ("P-1:b,1,,,,,estimate,n,\nP-1:b,,scope,,,,,,true\n", 3, "task",
     "task P-1:b is held on line 2 and dropped here"),
    ("P-1:a,,scope,,,,,,true\nP-1:a,,scope,,,,,,true\n", 3, "task",
     "task P-1:a is dropped on line 2; a dropped task has that one row and no other"),
    ("P-1:a,,scope,,,,,,true\nP-1:a,1,,,,,estimate,n,\n", 3, "task",
     "task P-1:a is dropped on line 2"),
    ("P-1:b,1,bogus,,,,estimate,n,\n", 2, "change", '"bogus" is not one of scope, re_estimate, '
                                                    "basis, schedule"),
    ("P-1:b,1,scope,,,,estimate,n,\nP-1:b,,re_estimate,x,1,2,,,\n", 3, "change",
     "differs from the task's first row (line 2)"),
]


@pytest.mark.parametrize("rows,line,column,fragment", BAD_DROPS)
def test_a_bad_change_or_dropped_cell_names_its_line_and_column(tmp_path, capsys, rows, line,
                                                                column, fragment):
    sink = tmp_path / "records.jsonl"
    path = planfile(tmp_path, HEADER + rows, "plan.csv")
    code, _ = run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
                  "--file", sink, "--by", "owner-1")
    err = capsys.readouterr().err
    assert code == 2 and not sink.exists()
    assert err.startswith(f"alr: {path} line {line}, column {column}: "), err
    assert fragment in err


def test_a_header_with_dropped_and_no_change_is_refused():
    with pytest.raises(plans.CsvPlanError) as caught:
        plans.read_plan_csv("task,budget_usd,dropped\nP-1:a,,true\n")
    assert str(caught.value) == ("line 1, column change: the header names dropped but not "
                                 "change; a dropped task's row gives its change")


def test_dropped_true_is_read_as_a_spreadsheet_writes_it():
    read = plans.read_plan_csv(HEADER + "P-1:a,1,,,,,estimate,n,\nP-1:z,,basis,,,,,,TRUE\n")
    assert read.data["dropped_tasks"] == [{"task": "P-1:z", "change": "basis"}]


# A spreadsheet checkbox column writes FALSE on every unchecked row: the held rows of V2_CSV
# with FALSE (in three cases) in place of their blank dropped cells.
V2_CSV_FALSE = (HEADER
                + "P-1:orchestration,,scope,,,,,,TRUE\n"
                + "P-1:design,8.00,re_estimate,senior engineer,8,150,estimate,contractor rate,"
                  "FALSE\n"
                + "P-1:build,4,scope,,,,estimate,written by the model,false\n"
                + "P-1:review,3,,,,,estimate,no people,False\n"
                + "P-1:design,,,reviewer,2,90,,,FALSE\n")


def test_a_held_row_whose_dropped_cell_says_false_reads_as_blank():
    assert plans.read_plan_csv(V2_CSV_FALSE).data == plans.read_plan_csv(V2_CSV).data


def test_a_csv_whose_held_rows_say_false_issues_the_same_document_as_blank_cells(tmp_path):
    blank, false = tmp_path / "blank.jsonl", tmp_path / "false.jsonl"
    for sink in (blank, false):
        issue_v1(tmp_path, sink)
    assert revise(blank, planfile(tmp_path, V2_CSV, "blank.csv"))[0] == 0
    assert revise(false, planfile(tmp_path, V2_CSV_FALSE, "false.csv"))[0] == 0
    assert blank.read_bytes() == false.read_bytes()


KIT_CSV = Path(__file__).resolve().parent.parent / "kit" / "plan-template.csv"


def test_the_template_and_the_kit_name_the_change_and_dropped_columns():
    header = plan_cli.CSV_TEMPLATE.splitlines()[0]
    assert header == ("project,task,budget_usd,planned_start,planned_finish,baseline_method,"
                      "baseline_note,change,client,cost_center,work_type,role,hours,rate_usd,"
                      "dropped")
    assert KIT_CSV.read_bytes() == plan_cli.CSV_TEMPLATE.encode("utf-8")


def test_the_readme_revise_block_revises_the_readme_json_blocks_plan(tmp_path):
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    section = readme.split("## Plans and acceptances", 1)[1].split("\n## ", 1)[0]
    as_json = section.split("```json\n", 1)[1].split("```", 1)[0]
    revise_csv = section.split("```csv\n")[2].split("```", 1)[0]
    sink = tmp_path / "records.jsonl"
    for verb, name, text in (("new", "plan.json", as_json), ("revise", "v2.csv", revise_csv)):
        argv = ["plan", verb, "--project", "ACME-2026-14", "--basis", "api-equivalent",
                "--from", planfile(tmp_path, text, name), "--file", sink, "--by", "owner-1"]
        assert run(*argv, *(["--reason", "re-planned"] if verb == "revise" else []))[0] == 0
    line = sink.read_text(encoding="utf-8").splitlines()[1]
    assert '"dropped_tasks":[{"task":"ACME-2026-14:orchestration","change":"scope"}]' in line
