"""A plan task's client, cost_center and work_type, and a CSV plan's project column.

The three members are planned facts: each a tag value of its key, stored as the file
gave it (never a looked-up default), and a re-plan that changes only them carries no
``change``. ``effort`` is no planning field anywhere.
"""

from __future__ import annotations

import io
import json

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch, tmp_path):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)
    monkeypatch.chdir(tmp_path)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    import contextlib
    with contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue(), err.getvalue()


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8", newline="")
    return path


def new(sink, path, *project):
    return run("plan", "new", *project, "--basis", "metered", "--from", path,
               "--file", sink, "--by", "owner-1")


def revise(sink, path, reason="why"):
    return run("plan", "revise", "--project", "P-1", "--basis", "metered", "--from", path,
               "--file", sink, "--by", "owner-1", "--reason", reason)


def docs(sink):
    return [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]


def task(name, budget="5", **tags):
    return {"task": name, "budget_usd": budget, "human_baseline": [],
            "baseline_method": "estimate", "baseline_note": "n", **tags}


def plan_json(*tasks):
    return json.dumps({"tasks": list(tasks)})


# ------------------------------------------------------------------ the members

def test_the_three_members_are_stored_as_the_file_gave_them(tmp_path):
    sink = tmp_path / "s.jsonl"
    path = write(tmp_path, "p.json", plan_json(
        task("P-1:a", client="acme", cost_center="CC-100", work_type="build"),
        task("P-1:b")))
    assert new(sink, path, "--project", "P-1")[0] == 0
    [doc] = docs(sink)
    a, b = doc["tasks"]
    assert (a["client"], a["cost_center"], a["work_type"]) == ("acme", "CC-100", "build")
    assert not any(k in b for k in plans.TASK_TAG_KEYS)
    assert plans.validate_plan(doc) == (True, "")


@pytest.mark.parametrize("key", plans.TASK_TAG_KEYS)
@pytest.mark.parametrize("value", ["acme corp", "", 7, "x" * 200])
def test_a_value_that_is_no_tag_value_of_its_key_is_refused(tmp_path, key, value):
    sink = tmp_path / "s.jsonl"
    path = write(tmp_path, "p.json", plan_json(task("P-1:a", **{key: value})))
    code, out, err = new(sink, path, "--project", "P-1")
    assert code == 1 and not sink.exists()
    assert f"task P-1:a: {key} " in err and f"cannot be a {key}: tag value" in err


def test_the_plan_file_keeps_no_looked_up_default(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    (home / "alr-projects.csv").write_text("project,client,cost_center\nP-1,acme,CC-1\n",
                                           encoding="utf-8")
    sink = tmp_path / "s.jsonl"
    path = write(tmp_path, "p.json", plan_json(task("P-1:a")))
    assert new(sink, path, "--project", "P-1")[0] == 0
    [doc] = docs(sink)
    assert "client" not in doc["tasks"][0] and "cost_center" not in doc["tasks"][0]


def test_effort_is_no_planning_field(tmp_path):
    sink = tmp_path / "s.jsonl"
    path = write(tmp_path, "p.json", plan_json(task("P-1:a", effort="x")))
    code, _, err = new(sink, path, "--project", "P-1")
    assert code == 1 and "unknown key \"effort\"" in err
    assert "effort" not in plans.TASK_KEYS and "effort" not in plans.CSV_COLUMNS
    csv = write(tmp_path, "p.csv", "task,budget_usd,effort\nP-1:a,5,x\n")
    code, _, err = new(sink, csv, "--project", "P-1")
    assert code == 2 and "an unknown column" in err


# ------------------------------------------------------------------ CSV

HEAD = "project,task,budget_usd,baseline_method,baseline_note,client,cost_center,work_type\n"


def test_csv_task_tags_are_given_on_the_tasks_first_row(tmp_path):
    read = plans.read_plan_csv(HEAD + "P-1,P-1:a,5,estimate,n,acme,CC-1,build\n"
                               + ",P-1:a,,,,,,\n" + "P-1,P-1:a,,,,acme,CC-1,build\n")
    [a] = read.data["tasks"]
    assert (a["client"], a["cost_center"], a["work_type"]) == ("acme", "CC-1", "build")
    assert read.project == "P-1"
    with pytest.raises(plans.CsvPlanError) as caught:
        plans.read_plan_csv(HEAD + ",P-1:a,5,estimate,n,acme,,\n" + ",P-1:a,,,,globex,,\n")
    assert str(caught.value).startswith("line 3, column client: \"globex\" differs from the "
                                        "task's first row (line 2)")
    with pytest.raises(plans.CsvPlanError) as caught:
        plans.read_plan_csv(HEAD + ",P-1:a,5,estimate,n,,,two words\n")
    assert str(caught.value).startswith("line 2, column work_type: ")


def test_the_project_column_must_equal_project_and_name_one_project(tmp_path):
    with pytest.raises(plans.CsvPlanError) as caught:
        plans.read_plan_csv(HEAD + "P-1,P-1:a,5,estimate,n,,,\n" + "P-2,P-1:b,5,estimate,n,,,\n")
    assert str(caught.value) == ("line 3, column project: \"P-2\" differs from project P-1 on "
                                 "line 2; a plan is for one project")
    with pytest.raises(plans.CsvPlanError) as caught:
        plans.read_plan_csv(HEAD + ",P-1:a,5,estimate,n,,,\n" + "P-2,P-1:b,5,estimate,n,,,\n",
                            "P-1")
    assert str(caught.value).startswith("line 3, column project: \"P-2\" is not --project P-1")
    assert plans.read_plan_csv(HEAD + ",P-1:a,5,estimate,n,,,\n").project is None


def test_without_project_the_column_stands_in_for_it(tmp_path):
    sink = tmp_path / "s.jsonl"
    path = write(tmp_path, "p.csv", HEAD + "P-9,P-9:a,5,estimate,n,,,\n")
    code, out, _ = new(sink, path)
    assert code == 0, out
    assert docs(sink)[0]["project"] == "P-9"
    code, _, err = new(tmp_path / "t.jsonl", path, "--project", "P-1")
    assert code == 2 and "line 2, column project: \"P-9\" is not --project P-1" in err


def test_a_json_plan_keeps_its_project_on_the_command_line(tmp_path):
    path = write(tmp_path, "p.json", plan_json(task("P-1:a")))
    code, _, err = new(tmp_path / "s.jsonl", path)
    assert code == 2 and "--project is required" in err
    csv = write(tmp_path, "q.csv", HEAD + ",P-1:a,5,estimate,n,,,\n")
    code, _, err = new(tmp_path / "s.jsonl", csv)
    assert code == 2 and "--project is required" in err


def test_a_dropped_row_may_name_the_project():
    read = plans.read_plan_csv("project,task,budget_usd,baseline_method,baseline_note,change,"
                               "dropped\nP-1,P-1:a,5,estimate,n,scope,\nP-1,P-1:b,,,,scope,true\n")
    assert read.data["dropped_tasks"] == [{"task": "P-1:b", "change": "scope"}]


# ------------------------------------------------------------------ re-plans

def test_a_revision_that_changes_only_the_tags_carries_no_change(tmp_path):
    sink = tmp_path / "s.jsonl"
    v1 = write(tmp_path, "v1.json", plan_json(task("P-1:a", client="acme"), task("P-1:b")))
    assert new(sink, v1, "--project", "P-1")[0] == 0
    v2 = write(tmp_path, "v2.json", plan_json(
        task("P-1:a", client="globex", work_type="review"), task("P-1:b", cost_center="CC-2")))
    code, out, err = revise(sink, v2, "the client moved")
    assert code == 0, err
    doc = docs(sink)[1]
    assert doc["plan_version"] == 2 and doc["reason"] == "the client moved"
    assert all("change" not in t for t in doc["tasks"])
    assert plans.unexplained_changes(doc, docs(sink)[0]) == []
    # a change on such a task is refused: no money moved
    v3 = write(tmp_path, "v3.json", plan_json(
        task("P-1:a", client="initech", change="scope"), task("P-1:b", cost_center="CC-2")))
    code, _, err = revise(sink, v3)
    assert code == 1 and "task P-1:a does not differ from version 2: remove its change" in err
    # and a revision that changes nothing at all is still refused
    code, _, err = revise(sink, v2)
    assert code == 1 and "nothing changed from version 2" in err


# ------------------------------------------------------------------ the templates

def test_every_template_shows_the_three_members_and_the_csv_its_project_column():
    header = plan_cli.CSV_TEMPLATE.splitlines()[0].split(",")
    assert header[0] == "project" and all(k in header for k in plans.TASK_TAG_KEYS)
    assert header == list(plans.CSV_COLUMNS)
    for text in (plan_cli.JSON_TEMPLATE, plan_cli.TOML_TEMPLATE):
        assert all(f'"{k}"' in text or f"{k} = " in text for k in plans.TASK_TAG_KEYS)
    json_plan = plans.read_plan_json(plan_cli.JSON_TEMPLATE)
    csv_plan = plans.read_plan_csv(plan_cli.CSV_TEMPLATE)
    assert csv_plan.project == "PROJECT"
    for a, b in zip(json_plan["tasks"], csv_plan.data["tasks"]):
        assert {k: a.get(k) for k in plans.TASK_TAG_KEYS} == \
            {k: b.get(k) for k in plans.TASK_TAG_KEYS}


@pytest.mark.skipif(plans._tomllib is None, reason="TOML plans need Python 3.11+")
def test_the_toml_template_reads_the_same_members():
    toml_plan = plans.read_plan_toml(plan_cli.TOML_TEMPLATE)
    json_plan = plans.read_plan_json(plan_cli.JSON_TEMPLATE)
    for a, b in zip(json_plan["tasks"], toml_plan["tasks"]):
        assert {k: a.get(k) for k in plans.TASK_TAG_KEYS} == \
            {k: b.get(k) for k in plans.TASK_TAG_KEYS}
