"""``alr plan --file F <subcommand>``: a ``--file`` given before the subcommand is that
subcommand's own file (the sink ``new`` and ``revise`` append to, the file ``show``
reads), as a ``--by`` given there is; a subcommand that takes no file refuses it. Never
dropped. All plans here are synthetic."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"
PLAN = '{"tasks": [{"task": "P-1:a", "budget_usd": "1", "human_baseline": [], ' \
       '"baseline_method": "estimate", "baseline_note": "n"}]}'


@pytest.fixture(autouse=True)
def fixed_clock_and_no_default_sink(monkeypatch, tmp_path):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)
    # the emitters' default file: a plan-level --file that were dropped would land here
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "default.jsonl"))


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def planfile(tmp_path: Path, text: str = PLAN, name: str = "plan.json") -> Path:
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def _records(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def test_a_file_before_new_is_the_sink(tmp_path):
    sink = tmp_path / "records.jsonl"
    code, _ = run("plan", "--file", sink, "new", "--project", "P-1", "--basis", "metered",
                  "--from", planfile(tmp_path), "--by", "owner-1")
    assert code == 0
    assert _records(sink)[0]["project"] == "P-1"
    assert not (tmp_path / "default.jsonl").exists()


def test_a_file_before_revise_is_the_sink(tmp_path):
    sink = tmp_path / "records.jsonl"
    assert run("plan", "new", "--project", "P-1", "--basis", "metered", "--from",
               planfile(tmp_path), "--file", sink, "--by", "owner-1")[0] == 0
    code, _ = run("plan", "--file", sink, "revise", "--project", "P-1", "--basis", "metered",
                  "--from", planfile(tmp_path, PLAN.replace('"n"', '"note"'), "v2.json"),
                  "--by", "owner-1", "--reason", "clearer note")
    assert code == 0
    assert [r["plan_version"] for r in _records(sink)] == [1, 2]
    assert not (tmp_path / "default.jsonl").exists()


def test_a_file_before_show_is_the_file_read(tmp_path):
    sink = tmp_path / "records.jsonl"
    assert run("plan", "new", "--project", "P-1", "--basis", "metered", "--from",
               planfile(tmp_path), "--file", sink, "--by", "owner-1")[0] == 0
    code, out = run("plan", "--file", sink, "show", "--project", "P-1")
    assert code == 0 and "P-1" in out
    code, again = run("plan", "show", "--project", "P-1", sink)
    assert again == out


def test_the_same_file_before_and_after_is_one(tmp_path):
    sink = tmp_path / "records.jsonl"
    code, _ = run("plan", "--file", sink, "new", "--project", "P-1", "--basis", "metered",
                  "--from", planfile(tmp_path), "--by", "owner-1", "--file", sink)
    assert code == 0 and len(_records(sink)) == 1
    code, _ = run("plan", "--file", sink, "show", "--project", "P-1", sink)
    assert code == 0


def test_two_different_files_are_refused_and_nothing_is_written(tmp_path, capsys):
    one, two = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    code, out = run("plan", "--file", one, "new", "--project", "P-1", "--basis", "metered",
                    "--from", planfile(tmp_path), "--by", "owner-1", "--file", two)
    assert code == 2 and out == "" and not one.exists() and not two.exists()
    err = capsys.readouterr().err
    assert err.startswith("alr: --file is given twice, ") and "before new" in err


def test_a_file_before_show_and_another_after_it_is_refused(tmp_path, capsys):
    code, out = run("plan", "--file", tmp_path / "one.jsonl", "show", "--project", "P-1",
                    tmp_path / "two.jsonl")
    assert code == 2 and out == ""
    assert "the file to read is given twice" in capsys.readouterr().err


def test_a_file_before_a_command_that_takes_none_is_refused(tmp_path, capsys):
    code, out = run("plan", "--file", tmp_path / "x.jsonl", "template")
    assert code == 2 and out == ""
    assert capsys.readouterr().err == ("alr: alr plan template takes no --file (it reads and "
                                       "writes no file); remove the --file given before "
                                       "template\n")
