"""Plan against actual by client, cost_center and work_type (``ev.report``'s ``by_tag``,
``alr summary``, the dashboard data) and ``alr check``'s warning for turns of a planned task
that carry another value than the plan's."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from alr_emit.record import build_record
from alr_emit.viewer import cli, ev, plan_cli
from alr_emit.viewer.corpus import load


@pytest.fixture
def files(tmp_path, monkeypatch):
    emit = tmp_path / "emit"
    emit.mkdir()
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(emit))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    (emit / "alr-projects.csv").write_text("project,client,cost_center\nP-1,globex,CC-9\n",
                                           encoding="utf-8")
    sink = tmp_path / "records.jsonl"
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"tasks": [
        {"task": "P-1:a", "budget_usd": "10", "client": "acme", "work_type": "build"},
        {"task": "P-1:b", "budget_usd": "4.50"},
        {"task": "P-1:c", "budget_usd": "1", "cost_center": "CC-1", "work_type": "build"},
    ]}), encoding="utf-8")
    assert run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", plan,
               "--file", sink, "--by", "owner-1")[0] == 0
    records = [
        record("r1", 2.0, "task:P-1:a", "client:acme"),
        record("r2", 1.0, "task:P-1:a", "client:initech", "work_type:review"),
        record("r3", 3.0, "task:P-1:b"),
        record("r4", 0.5, "task:P-1:b", "client:umbrella"),
        record("r5", 7.0, "task:P-1:c", "cost_center:CC-1", "client:ambiguous-a"),
    ]
    with sink.open("a", encoding="utf-8") as f:
        for doc in records:
            f.write(json.dumps(doc) + "\n")
    return sink


def record(rid, cost, *tags):
    return build_record(
        request_id=rid, agent_id="agent-h", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z",
        cost_usd=cost, pricing_source="harness_reported", harness="acme-cli",
        cost_basis="metered", session_id=f"s-{rid}", tokens={"input": 1, "output": 1},
        tags=["project:P-1", *tags])


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue(), err.getvalue()


def _rows(doc, key):
    [plan] = doc["plans"]
    return {r["value"]: (r["tasks"], r["budget_usd"], r["ac"]["cost_usd"])
            for r in plan["by_tag"][key]}


def test_the_report_puts_planned_budget_beside_actual_per_value(files):
    doc = ev.report(load([str(files)]), None)
    # b names no client: its project's, globex, from the project list; actuals by task:
    assert _rows(doc, "client") == {"acme": (1, "10", "3.0"), "globex": (2, "5.50", "10.5")}
    assert _rows(doc, "cost_center") == {"CC-1": (1, "1", "7.0"), "CC-9": (2, "14.50", "6.5")}
    # work_type has no default: b is the row of no planned value, last
    assert _rows(doc, "work_type") == {"build": (2, "11", "10.0"), None: (1, "4.50", "3.5")}
    assert list(_rows(doc, "work_type"))[-1] is None


def test_the_defaults_are_never_written_to_the_plan(files):
    [plan] = [json.loads(line) for line in files.read_text(encoding="utf-8").splitlines()
              if '"alr-plan/0.1"' in line]
    assert "client" not in plan["tasks"][1] and "cost_center" not in plan["tasks"][1]


def test_alr_summary_by_a_planned_key_shows_plan_against_actual(files):
    code, out, err = run("summary", "--by", "client", files)
    assert code == 0, err
    tail = out.split("Planned budget beside actual cost by client", 1)[1]
    assert "plan P-1 (metered) version 1:" in tail
    assert "acme" in tail and "$10.00" in tail and "$3.00" in tail
    assert "globex" in tail and "$5.50" in tail and "$10.50" in tail
    code, out, _ = run("summary", "--by", "work_type", "--json", files)
    [entry] = json.loads(out)["plan_vs_actual"]
    assert entry["project"] == "P-1" and entry["cost_basis"] == "metered"
    assert [r["value"] for r in entry["rows"]] == ["build", None]
    code, out, _ = run("summary", "--by", "project", "--json", files)
    assert "plan_vs_actual" not in json.loads(out)


def test_alr_check_warns_per_task_and_key_and_changes_nothing(files):
    before = files.read_bytes()
    code, out, _ = run("check", files)
    warnings = [line for line in out.splitlines() if " turn" in line and "the plan says" in line]
    assert warnings == [
        "warning: 1 turn on task P-1:a carries client:initech; the plan says acme",
        "warning: 1 turn on task P-1:a carries work_type:review; the plan says build",
        "warning: 1 turn on task P-1:b carries client:umbrella; the plan says globex",
        "warning: 1 turn on task P-1:c carries client:ambiguous-a; the plan says globex"]
    code, out, _ = run("check", files, "--json")
    items = json.loads(out)["plan_tag_mismatches"]
    assert {(i["task"], i["key"]) for i in items} == {
        ("P-1:a", "client"), ("P-1:a", "work_type"), ("P-1:b", "client"), ("P-1:c", "client")}
    assert files.read_bytes() == before


def test_the_dashboard_carries_it_and_a_redacted_build_tokens_the_values(files):
    from alr_emit.dashboard.builder import build_data

    plain = build_data([str(files)], required_tags=[])
    assert _rows(plain["ev"], "client") == _rows(ev.report(load([str(files)]), None), "client")
    redacted = build_data([str(files)], redact=True, required_tags=[])
    text = json.dumps(redacted["ev"])
    assert "acme" not in text and "globex" not in text and "CC-9" not in text
    values = [r["value"] for r in redacted["ev"]["plans"][0]["by_tag"]["work_type"]]
    assert values[-1] is None and values[0].startswith("val_")


def test_the_dashboard_screen_names_the_part():
    js = (Path(cli.__file__).resolve().parent.parent / "dashboard" / "static"
          / "dashboard.js").read_text(encoding="utf-8")
    assert "Planned Budget Beside AC, By Client, Cost Center And Type Of Work" in js
    assert "plan.by_tag" in js
