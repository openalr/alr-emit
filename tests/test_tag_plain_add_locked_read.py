"""A plain ``alr tag TARGET TAG`` reads the record file ONCE, inside the record file's lock.

The tag checks (``tag_checks``) judge the same lines the tag lines are written after: a
plan another writer appends while the add waits for the lock is seen by the check, and
the record file is read one time only (the plans come from that same read).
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
from alr_emit.viewer import cli, plan_cli

SID = "5e551011-0000-4000-8000-00000000a0d1"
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
    path = Path(values["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True)
    (path / "config.toml").write_text('tag_checks = "refuse"\n', encoding="utf-8")
    return values


def _plan(env, project: str, task: str) -> None:
    plan = Path(env["ALR_EMIT_HOME"]).parent / f"plan-{project}.json"
    plan.write_text(json.dumps({"tasks": [{"task": task, "budget_usd": 5}]}), encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["plan", "new", "--project", project, "--basis", "metered", "--from",
                     str(plan), "--by", "tester", "--file", env["ALR_EMIT_SINK"]], out=out) == 0, \
        out.getvalue()


def _turns(env) -> Path:
    sink = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(sink)
    for n in (1, 2):
        record = build_record(request_id=f"{SID}:t{n:04d}", agent_id="agent", outcome="ok",
                              finished_at=f"2026-11-06T10:00:{n:02d}Z", cost_usd=0.01,
                              pricing_source="harness_reported", harness="claude-code",
                              session_id=SID, turn_index=n, tags=["project:P-1"])
        write(commands.stamp_eager(record, n))
    return sink


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(argv, out)
    return code, out.getvalue(), err.getvalue()


ADD = ["tag", SID, "--session", "--turns", "1-2", "task:P-1:z"]


def test_a_plan_appended_while_the_add_waits_for_the_lock_is_judged(env, monkeypatch):
    """A concurrent writer appends P-1's plan (without task P-1:z) just before the add takes
    the record file's lock. The check, made under the lock, sees that plan and refuses; a
    check made before the lock would have missed it and written the tag."""
    sink = _turns(env)
    real = cli._record_file_lock
    taken = []

    @contextlib.contextmanager
    def appender_first(target):
        # the other writer: it holds the lock, appends, releases; then the add gets it
        _plan(env, "P-1", "P-1:a")
        with real(target):
            taken.append(True)
            yield

    monkeypatch.setattr(cli, "_record_file_lock", appender_first)
    before_plan = sink.read_bytes()
    code, out, err = _run(ADD)
    assert taken == [True]
    assert code != 0, out
    assert f"task_not_in_plan: {WORDS}; nothing was written" in err
    # only the other writer's plan landed; no tag line
    added = sink.read_bytes()[len(before_plan):].decode("utf-8").splitlines()
    assert [json.loads(line)["alr_schema"] for line in added] == ["alr-plan/0.1"]


def test_a_plain_add_reads_the_record_file_once(env, monkeypatch):
    _turns(env)
    _plan(env, "P-1", "P-1:a")
    reads = []
    real_load = cli.load

    def counting_load(paths):
        reads.append(list(paths))
        return real_load(paths)

    def no_second_read(*_a, **_k):
        raise AssertionError("the plans are read again")

    monkeypatch.setattr(cli, "load", counting_load)
    monkeypatch.setattr(plan_cli, "read_plan_documents", no_second_read)
    code, out, err = _run(["tag", SID, "--session", "--turns", "1-2", "task:P-1:a"])
    assert code == 0, err
    assert len(reads) == 1
    assert "tagged task:P-1:a on turns 1-2" in out


def test_the_plans_of_the_one_read_still_judge_the_task(env):
    sink = _turns(env)
    _plan(env, "P-1", "P-1:a")
    before = sink.read_bytes()
    code, _out, err = _run(ADD)
    assert code != 0
    assert f"task_not_in_plan: {WORDS}; nothing was written" in err
    assert sink.read_bytes() == before
