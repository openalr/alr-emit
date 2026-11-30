"""``/alr-plan`` on a project that has a plan: the revision the instructions build.

The instructions (``plan_interview.BODY``) say how a revision file is made:
read the current version with ``alr plan show --project P --json``, start from
its tasks with any ``change`` taken out, give every new or changed task a
``change`` and every removed task a ``dropped_tasks`` entry, and use only the
fields of ``alr plan template`` plus those two. Each test first checks that the
instructions say the step it follows, then runs the real ``alr plan show`` and
``alr plan revise`` in-process on a synthetic record file. Nothing here starts
a process.
"""

from __future__ import annotations

import copy
import io
import json
from decimal import Decimal

import pytest

from alr_emit import plan_interview as pi
from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

PROJECT = "P-9"
BASIS = "metered"
STAMP = "2026-10-22T09:00:00Z"

V1 = {"tasks": [
    {"task": "P-9:design", "budget_usd": "6.00", "planned_start": "2026-10-23",
     "planned_finish": "2026-10-24",
     "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"}],
     "baseline_method": "estimate", "baseline_note": "contractor rate"},
    {"task": "P-9:build", "budget_usd": "12.50"},
    {"task": "P-9:docs", "budget_usd": "3"},
    {"task": "P-9:review", "budget_usd": "1.25", "human_baseline": [],
     "baseline_method": "estimate", "baseline_note": "counted in the design task"},
]}
# Version 2 re-estimates the build, so the current version carries a change.
V2 = copy.deepcopy(V1)
V2["tasks"][1].update(budget_usd="14.00", change="re_estimate")


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


@pytest.fixture
def sink(tmp_path):
    """A synthetic record file holding versions 1 and 2 of the plan."""
    path = tmp_path / "records.jsonl"
    for n, data in ((1, V1), (2, V2)):
        src = tmp_path / f"v{n}.json"
        src.write_text(json.dumps(data), encoding="utf-8")
        verb = ("new",) if n == 1 else ("revise", "--reason", "build re-estimated")
        code, _ = _run("plan", verb[0], "--project", PROJECT, "--basis", BASIS, "--from", src,
                       "--file", path, "--by", "owner-1", *verb[1:])
        assert code == 0
    return path


def _run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def _flat() -> str:
    return " ".join(pi.body("claude-code").split())


def _template_fields() -> tuple[set[str], set[str], set[str]]:
    """The fields ``alr plan template --format json`` shows: file, task and role keys."""
    code, text = _run("plan", "template", "--format", "json")
    assert code == 0
    shown = json.loads(text)
    tasks = {k for t in shown["tasks"] for k in t}
    roles = {k for t in shown["tasks"] for r in t.get("human_baseline") or [] for k in r}
    return set(shown), tasks, roles


def _current_tasks(sink) -> list[dict]:
    """Step 2 on a revision: the current version's tasks from ``alr plan show --json``,
    any ``change`` they carry taken out."""
    flat = _flat()
    assert "this is a revision: run `alr plan show --project P --json`" in flat
    assert ('start from the tasks of its current version in that cost basis (the "tasks" of '
            'the "plan" whose "cost_basis" is that basis), taking out any `change` they '
            'carry') in flat
    code, text = _run("plan", "show", "--project", PROJECT, "--json", sink)
    assert code == 0
    report = json.loads(text, parse_float=Decimal)
    plan = next(item["plan"] for item in report["plans"] if item["cost_basis"] == BASIS)
    assert plan["plan_version"] == 2
    tasks = copy.deepcopy(plan["tasks"])
    assert any("change" in t for t in tasks)        # version 2's own change, carried
    for task in tasks:
        task.pop("change", None)
    return tasks


def _revision(sink) -> dict:
    """The file the instructions build: one task re-estimated, one new, one dropped,
    the others unchanged (the build carried version 2's change, now taken out)."""
    flat = _flat()
    assert ("for every task that is new or differs from the current version, ask why and set "
            "the task's `change` to one of scope, re_estimate, basis or schedule") in flat
    assert ("For every task of the current version the developer removes, add an entry to "
            '`dropped_tasks`, {"task": the task\'s name, "change": why}, with the change one '
            "of scope, re_estimate or basis (never schedule)") in flat
    assert "A task that did not change carries no `change`." in flat
    tasks = [t for t in _current_tasks(sink) if t["task"] != "P-9:docs"]     # removed
    design = next(t for t in tasks if t["task"] == "P-9:design")
    design.update(budget_usd="9.00", change="re_estimate")                 # differs
    tasks.append({"task": "P-9:test", "budget_usd": "2", "change": "scope"})   # new
    return {"tasks": tasks, "dropped_tasks": [{"task": "P-9:docs", "change": "scope"}]}


def _only_allowed_fields(doc: dict) -> None:
    assert ("Use only the fields of `alr plan template`, plus `change` and `dropped_tasks` on "
            "a revision, as above. Add no field of your own.") in _flat()
    top, task_keys, role_keys = _template_fields()
    assert set(doc) <= top | {"dropped_tasks"}
    for task in doc["tasks"]:
        assert set(task) <= task_keys | {"change"}, task
        for role in task.get("human_baseline") or []:
            assert set(role) <= role_keys, role
    for drop in doc.get("dropped_tasks") or []:
        assert set(drop) == {"task", "change"}


def _revise(sink, tmp_path, doc):
    path = tmp_path / "plan.json"
    path.write_text(plans.dumps(doc, indent=2) + "\n", encoding="utf-8")
    assert "`alr plan revise --project P --basis B --from plan.json --reason R`" in _flat()
    return _run("plan", "revise", "--project", PROJECT, "--basis", BASIS, "--from", path,
                "--file", sink, "--by", "owner-1", "--reason", "design re-estimated; tests in")


def test_a_revision_built_as_the_instructions_say_is_accepted(sink, tmp_path):
    doc = _revision(sink)
    _only_allowed_fields(doc)
    code, text = _revise(sink, tmp_path, doc)
    assert code == 0, text
    assert text.startswith(f"wrote plan {PROJECT} ({BASIS}) version 3: 4 tasks, budget $26.25 ")
    v3 = json.loads(sink.read_text(encoding="utf-8").splitlines()[-1])
    assert v3["plan_version"] == 3
    assert {t["task"]: t.get("change") for t in v3["tasks"]} == {
        "P-9:design": "re_estimate", "P-9:build": None, "P-9:review": None, "P-9:test": "scope"}
    assert v3["dropped_tasks"] == [{"task": "P-9:docs", "change": "scope"}]
    assert plans.validate_plan(v3) == (True, "")


def test_a_revision_missing_a_change_is_refused_with_alrs_message(sink, tmp_path, capsys):
    doc = _revision(sink)
    next(t for t in doc["tasks"] if t["task"] == "P-9:design").pop("change")
    before = sink.read_bytes()
    code, text = _revise(sink, tmp_path, doc)
    assert code == 1 and text == ""
    assert ("task P-9:design differs from version 2: give its change (scope, re_estimate, "
            "basis, schedule); nothing was written") in capsys.readouterr().err
    assert sink.read_bytes() == before


def test_the_closed_questions_name_the_changes_alr_takes():
    # the menu questions under step 3: the four changes, and the three a drop takes
    assert plans.CHANGES == ("scope", "re_estimate", "basis", "schedule")
    assert plans.DROP_CHANGES == ("scope", "re_estimate", "basis")
    for harness in ("claude-code", "grok", "hermes"):
        step = " ".join(pi.menu_step(harness).split())
        assert ("a changed or new task's change (scope, re_estimate, basis or schedule), a "
                "dropped task's change (scope, re_estimate or basis)") in step, harness
