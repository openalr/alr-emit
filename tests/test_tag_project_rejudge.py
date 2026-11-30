"""A shell tag that changes ``project:`` re-judges the ``task:`` each targeted turn carries.

A plain ``alr tag TARGET project:Q`` and a past-turn ``alr tag --move project:P project:Q``
judge the task already on the turns against project Q's issued plan, exactly as
``/alr-tag add``, ``/alr-tag move`` and ``--from-now`` do: ``warn`` prints the warning,
``refuse`` refuses with ``task_not_in_plan`` and writes nothing, and a project Q with no
issued plan is unchecked.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from alr_emit import commands
from alr_emit.record import build_record
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli

SID = "5e551011-0000-4000-8000-00000000c0df"
WORDS = "the task: value is not a task of its project's issued plan"


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    values = {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
              "XDG_CONFIG_HOME": str(tmp_path / "config"),
              "ALR_EMIT_HOME": str(tmp_path / "emit"),
              "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ALR_TAGGER", "tester")
    monkeypatch.chdir(tmp_path)
    return values


def _config(env, checks: str) -> None:
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(f'tag_checks = "{checks}"\n', encoding="utf-8")


def _plan(env, sink: Path, project: str, task: str) -> None:
    plan = Path(env["ALR_EMIT_HOME"]).parent / f"plan-{project}.json"
    plan.write_text(json.dumps({"tasks": [{"task": task, "budget_usd": 5}]}), encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["plan", "new", "--project", project, "--basis", "metered", "--from",
                     str(plan), "--by", "tester", "--file", str(sink)], out=out) == 0, out.getvalue()


def _turns(env, with_plan_q: bool) -> Path:
    sink = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(sink)
    for n in range(1, 4):
        record = build_record(request_id=f"{SID}:t{n:04d}", agent_id="agent", outcome="ok",
                              finished_at=f"2026-11-06T10:00:{n:02d}Z", cost_usd=0.01 * n,
                              pricing_source="harness_reported", harness="claude-code",
                              session_id=SID, turn_index=n,
                              tags=["project:P-1", "task:P-1:a"])
        write(commands.stamp_eager(record, n))
    _plan(env, sink, "P-1", "P-1:a")
    if with_plan_q:
        _plan(env, sink, "P-2", "P-2:x")
    return sink


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(argv, out)
    return code, out.getvalue(), err.getvalue()


FORMS = {
    "plain": ["tag", SID, "--session", "--turns", "1-2", "project:P-2"],
    "move": ["tag", SID, "--session", "--turns", "1-2", "--move", "project:P-1", "project:P-2",
             "--reason", "wrong"],
}


@pytest.mark.parametrize("form", sorted(FORMS))
def test_warn_prints_the_warning_and_writes(env, form):
    sink = _turns(env, True)
    _config(env, "warn")
    before = sink.read_bytes()
    code, out, err = _run(FORMS[form])
    assert code == 0, err
    assert f"(warning: {WORDS}; accepted)" in out
    assert sink.read_bytes() != before


@pytest.mark.parametrize("form", sorted(FORMS))
def test_refuse_refuses_and_writes_nothing(env, form):
    sink = _turns(env, True)
    _config(env, "refuse")
    before = sink.read_bytes()
    code, out, err = _run(FORMS[form])
    assert code != 0
    assert f"task_not_in_plan: {WORDS}; nothing was written" in err
    assert sink.read_bytes() == before


@pytest.mark.parametrize("mode", ["warn", "refuse"])
@pytest.mark.parametrize("form", sorted(FORMS))
def test_a_project_with_no_issued_plan_is_unchecked(env, form, mode):
    sink = _turns(env, False)
    _config(env, mode)
    before = sink.read_bytes()
    code, out, err = _run(FORMS[form])
    assert code == 0, err
    assert "warning" not in out
    assert sink.read_bytes() != before
