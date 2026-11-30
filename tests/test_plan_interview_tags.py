"""The interviews ask each task's client, cost center and type of work: ``alr plan`` on a
terminal offers the configured values as numbered choices, and ``/alr-plan``'s text runs
``alr plan lists`` to offer them."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from alr_emit import plan_interview
from alr_emit.viewer import cli, plan_cli


class Script:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"no answer left for {prompt!r}")
        return self.answers.pop(0)


@pytest.fixture
def home(tmp_path, monkeypatch):
    emit = tmp_path / "emit"
    emit.mkdir()
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(emit))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    (emit / "alr-projects.csv").write_text("project,client,cost_center\nP-1,acme,CC-1\n",
                                           encoding="utf-8")
    (emit / "alr-clients.csv").write_text("client,name\nacme,Acme Corp\nglobex,Globex\n",
                                          encoding="utf-8")
    cfg = tmp_path / "config" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text('cost_centers = ["CC-1", "CC-2"]\n'
                                     'work_types = ["pairing"]\n', encoding="utf-8")
    return emit


def interview(tmp_path, script):
    args = cli.build_parser().parse_args(["plan", "--file", str(tmp_path / "s.jsonl")])
    out = io.StringIO()
    code = plan_cli.cmd_plan_interactive(args, out, reader=script, isatty=lambda: True)
    return code, out.getvalue()


ONE_TASK_HEAD = ("P-1", "metered", "a", "5", "")            # project, basis, task, budget, no dates
ONE_TASK_TAIL = ("", "", "a note", "", "plan.json", "n")    # no role, method, note, no more


def test_the_choices_are_numbered_and_a_number_picks_one(tmp_path, home):
    script = Script(*ONE_TASK_HEAD, "2", "", "8", *ONE_TASK_TAIL)
    code, out = interview(tmp_path, script)
    assert code == 0, out
    prompts = [p for p in script.prompts if "optional" in p]
    assert prompts == [
        "  client (1 to 2 or a client value; blank: the project's, acme; optional): ",
        "  cost center (1 to 2 or a cost_center value; blank: the project's, CC-1; optional): ",
        "  type of work (1 to 8 or a work_type value; blank: none; optional): "]
    assert "     1  acme (Acme Corp)\n     2  globex (Globex)\n" in out
    assert "     8  pairing\n" in out
    [task] = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))["tasks"]
    # client 2 is globex; a blank cost center leaves the project default to apply later
    assert task["client"] == "globex" and task["work_type"] == "pairing"
    assert "cost_center" not in task


def test_an_answer_that_is_no_tag_value_is_asked_again(tmp_path, home):
    script = Script(*ONE_TASK_HEAD, "two words", "9", "own-client", "", "", *ONE_TASK_TAIL)
    code, out = interview(tmp_path, script)
    assert code == 0, out
    assert "cannot be a client: tag value" in out and "9 is not a choice (1 to 2)" in out
    [task] = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))["tasks"]
    assert task["client"] == "own-client" and "work_type" not in task


def test_alr_plan_lists_prints_what_the_interviews_offer(tmp_path, home):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(["plan", "lists", "--project", "P-1"], out=out)
    assert code == 0, err.getvalue()
    text = out.getvalue()
    assert text.startswith("client (client); the default for P-1: acme:\n"
                           "   1  acme (Acme Corp)\n   2  globex (Globex)\n")
    assert "cost center (cost_center); the default for P-1: CC-1:\n   1  CC-1\n   2  CC-2\n" in text
    out = io.StringIO()
    assert cli.main(["plan", "lists", "--json"], out=out) == 0
    doc = json.loads(out.getvalue())
    assert doc["project"] is None and doc["lists"]["client"]["default"] is None
    assert doc["lists"]["work_type"]["values"][-1] == {"value": "pairing", "name": None}


def test_the_agent_interview_asks_the_three_and_never_an_effort():
    flat = " ".join(plan_interview.BODY.split())
    assert "its client, its cost center and its type of work, each optional" in flat
    assert "Run `alr plan lists --project P` once" in flat
    assert "Never ask for an effort" in flat
    assert "`alr plan lists`" in flat.split("The only alr commands you run are", 1)[1]
    shipped = (Path(__file__).resolve().parents[1] / "plugins" / "claude-code" / "commands"
               / "alr-plan.md").read_text(encoding="utf-8")
    assert shipped == plan_interview.claude_command()


def test_the_agent_interview_shows_list_problems_to_the_developer():
    flat = " ".join(plan_interview.BODY.split())
    assert "If it prints a `problem:` or `warning:` line" in flat
    assert "or exits 1, show those lines to the developer as alr printed them" in flat
    assert "never hide them" in flat
    shipped = (Path(__file__).resolve().parents[1] / "plugins" / "claude-code" / "commands"
               / "alr-plan.md").read_text(encoding="utf-8")
    assert "show those lines to the developer" in " ".join(shipped.split())


def test_the_readme_tells_a_zero_byte_list_from_a_header_only_list():
    text = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert "A list file that holds its header row and no code is a list kept empty: no check." in flat
    assert ("A list file of zero bytes (not even a header) is a problem, below: it fails closed."
            in flat)
    assert "problem (an empty file with no header row, a header without its code column," in flat
