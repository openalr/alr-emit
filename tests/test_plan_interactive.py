"""``alr plan`` with no subcommand: the interview, driven by an injected reader.

No test here opens a terminal: the questions are answered by ``Script`` (the reader
``cmd_plan_interactive`` is given) and the terminal test is passed in, so Ctrl-C and
the end of input are the reader raising ``KeyboardInterrupt`` and ``EOFError``.
"""

from __future__ import annotations

import io
import json

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"


class Script:
    """A reader that answers each question in turn and records the prompts."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"no answer left for {prompt!r}")
        answer = self.answers.pop(0)
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    for name in ("ALR_PRINCIPAL", "ALR_PROJECT", "ALR_EMIT_COST_BASIS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def sink(tmp_path):
    return tmp_path / "records.jsonl"


def interview(sink, script, *flags, terminal=True):
    args = cli.build_parser().parse_args(["plan", "--file", str(sink), *flags])
    out = io.StringIO()
    code = plan_cli.cmd_plan_interactive(args, out, reader=script, isatty=lambda: terminal)
    return code, out.getvalue()


def lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


# The JSON template's plan, answered question by question (project PROJECT).
TEMPLATE_TASKS = (
    "design", "6.00", "2026-10-23", "2026-10-24",
    "CLIENT", "COST_CENTER", "plan",                   # client, cost center, type of work
    "senior engineer", "8", "150", "",                # one role, then no more
    "", "where the hours and rates come from",         # method: the default, estimate
    "y",                                               # another task
    "orchestration", "2", "",                          # no dates
    "", "", "build",                                   # no client or cost center
    "",                                                # no role
    "estimate", "the people's hours are counted in the design task",
    "",                                                # no other task
)


def template_as_saved():
    """The JSON template as the interview saves it: every figure the text typed."""
    plan = json.loads(plan_cli.JSON_TEMPLATE)
    plan["tasks"][0]["human_baseline"][0]["hours"] = "8"
    return plan


def issued_from_template(tmp_path):
    """The record ``alr plan new --from`` issues for the JSON template."""
    other = tmp_path / "from-file.jsonl"
    path = tmp_path / "template.json"
    path.write_text(plan_cli.JSON_TEMPLATE, encoding="utf-8")
    code = cli.main(["plan", "new", "--project", "PROJECT", "--basis", "metered", "--from",
                     str(path), "--file", str(other), "--by", "owner-1"], out=io.StringIO())
    assert code == 0
    return lines(other)


def test_the_interview_issues_what_alr_plan_new_from_the_file_issues(tmp_path, sink,
                                                                      monkeypatch):
    monkeypatch.setenv("ALR_PROJECT", "PROJECT")
    monkeypatch.setenv("ALR_EMIT_COST_BASIS", "metered")
    monkeypatch.setenv("ALR_PRINCIPAL", "owner-1")
    script = Script("", "", *TEMPLATE_TASKS, "", "y")    # defaults; plan.json; issue it
    code, out = interview(sink, script)
    assert code == 0, out
    assert script.prompts[0] == "project (the value of its project: tag) [PROJECT]: "
    assert script.prompts[1] == "cost basis (metered or api-equivalent) [metered]: "
    assert script.prompts[-2] == "save the plan file as [plan.json]: "
    assert script.prompts[-1] == "issue it now? (y/N): "
    assert lines(sink) == issued_from_template(tmp_path)
    saved = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))
    assert saved == template_as_saved()
    assert '"budget_usd": "6.00"' in out and "budget total: $8.00 metered" in out
    assert out.index("The plan file:") < out.index("saved plan.json")
    assert out.rstrip("\n").endswith("to " + str(sink))


def test_a_bare_task_name_is_prefixed_and_a_full_one_kept(sink):
    script = Script("P-1", "api-equivalent", "build", "1", "", "", "", "", "", "", "none here", "y",
                    "OTHER:review", "2", "", "", "", "", "", "", "none here", "", "", "n")
    code, out = interview(sink, script)
    assert code == 0, out
    saved = json.loads(open("plan.json", encoding="utf-8").read())
    assert [t["task"] for t in saved["tasks"]] == ["P-1:build", "OTHER:review"]
    assert "not issued; to issue it: alr plan new --project P-1 --basis api-equivalent " \
           "--from plan.json" in out
    assert lines(sink) == []


def test_each_answer_is_checked_as_given_and_asked_again_with_the_reason(sink):
    script = Script(
        "a b", "P-1",                          # project: not a tag value, then fine
        "cash", "metered",                     # basis
        "my task", "t1",                       # task name
        "1.005", "1,000", "-1", "12.50",       # budget
        "23/10/2026", "2026-10-23",            # start
        "", "2026-10-22", "2026-10-23",        # finish: required, before the start, then fine
        "", "", "",                            # no client, cost center or type of work
        "dev", "eight", "8", "", "100",        # a role: hours refused, rate required
        "",                                    # no more roles
        "guess", "measured",                   # method
        "",                                    # note (optional with a role)
        "maybe", "y",                          # another task?
        "t1", "t2", "0", "", "", "", "", "",   # a repeated name; no dates, no tags, no role
        "", "", "orchestration only",          # method default; note required with no role
        "n",
        "plan.toml", "", "n")
    code, out = interview(sink, script)
    assert code == 0, out
    for reason in ("cannot be a project: tag value", "the cost basis is metered or "
                   "api-equivalent", "cannot be a task: tag value",
                   "more than 2 decimal places", "is not a decimal figure", "is negative",
                   "is not an RFC 3339 full-date", "the planned finish (or neither date) is "
                   "required", "planned_finish 2026-10-22 is before planned_start 2026-10-23",
                   "hours: \"eight\" is not a decimal figure", "rate_usd is required",
                   "\"guess\" is not one of estimate", "answer y or n",
                   "task P-1:t1 is already in this plan",
                   "a note (a task with no role needs one) is required",
                   "the plan is saved as JSON: give a name ending in .json"):
        assert reason in out, reason
    assert out.count("; try again\n") == 16
    assert "Traceback" not in out
    saved = json.loads(open("plan.json", encoding="utf-8").read())
    assert saved["tasks"][0] == {
        "task": "P-1:t1", "budget_usd": "12.50", "planned_start": "2026-10-23",
        "planned_finish": "2026-10-23",
        "human_baseline": [{"role": "dev", "hours": "8", "rate_usd": "100"}],
        "baseline_method": "measured"}
    assert saved["tasks"][1]["baseline_note"] == "orchestration only"


SAVE_ADVICE = "  the plan is saved as JSON: give a name ending in .json; try again\n"


def test_the_save_name_advice_names_only_what_it_accepts(tmp_path, sink):
    # Every name not ending in .json gets the same advice, so the name it invites is taken.
    script = Script("P-1", "metered", "build", "1", "", "", "", "", "", "", "none here", "n",
                    "plan.txt", "plan.csv", "plan", "mine.json", "n")
    code, out = interview(sink, script)
    assert code == 0, out
    assert out.count(SAVE_ADVICE) == 3
    assert out.count("; try again\n") == 3
    assert "name a plan file ending in" not in out
    assert [p for p in script.prompts if p.startswith("save the plan file as")] == [
        "save the plan file as [plan.json]: "] * 4
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mine.json"]
    assert "saved mine.json\n" in out
    assert "--from mine.json" in out


@pytest.mark.parametrize("tomllib", ["present", "absent"])
def test_the_save_name_check_is_the_same_on_every_python(tmp_path, sink, monkeypatch,
                                                         tomllib):
    # Python 3.10 has no tomllib; the save question must not depend on it.
    if tomllib == "absent":
        monkeypatch.setattr(plans, "_tomllib", None)
    script = Script("P-1", "metered", "build", "1", "", "", "", "", "", "", "none here", "n",
                    "plan.toml", "plan.json", "n")
    code, out = interview(sink, script)
    assert code == 0, out
    assert out.count(SAVE_ADVICE) == 1
    assert out.count("; try again\n") == 1
    assert "tomllib" not in out and "Python 3.11" not in out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["plan.json"]


@pytest.mark.parametrize("stop,code,line", [
    (KeyboardInterrupt, 130, "alr: interrupted; nothing was written\n"),
    (EOFError, 1, "alr: end of input; nothing was written\n"),
])
@pytest.mark.parametrize("at", [0, 5, len(TEMPLATE_TASKS) + 2, len(TEMPLATE_TASKS) + 3])
def test_ctrl_c_or_end_of_input_at_any_question_writes_nothing(tmp_path, sink, capsys, stop,
                                                               code, line, at):
    (tmp_path / "plan.json").write_text("mine\n", encoding="utf-8")
    answers = ["PROJECT", "metered", *TEMPLATE_TASKS, "", "y", "y", "owner-1"]
    script = Script(*answers[:at], stop)
    assert interview(sink, script)[0] == code
    assert capsys.readouterr().err == line
    assert sorted(p.name for p in tmp_path.iterdir()) == ["plan.json"]
    assert (tmp_path / "plan.json").read_text(encoding="utf-8") == "mine\n"


def test_an_existing_file_is_overwritten_only_on_an_explicit_yes(tmp_path, sink):
    (tmp_path / "plan.json").write_text("mine\n", encoding="utf-8")
    script = Script("PROJECT", "metered", *TEMPLATE_TASKS, "", "", "plan-2.json", "n")
    code, out = interview(sink, script)
    assert code == 0, out
    assert script.prompts[-4:] == ["save the plan file as [plan.json]: ",
                                   "plan.json exists; overwrite it? (y/N): ",
                                   "save the plan file as [plan.json]: ",
                                   "issue it now? (y/N): "]
    assert (tmp_path / "plan.json").read_text(encoding="utf-8") == "mine\n"
    assert json.loads((tmp_path / "plan-2.json").read_text(encoding="utf-8")) == \
        template_as_saved()
    script = Script("PROJECT", "metered", *TEMPLATE_TASKS, "", "yes", "n")
    assert interview(sink, script)[0] == 0
    assert script.prompts[-2] == "plan.json exists; overwrite it? (y/N): "
    assert json.loads((tmp_path / "plan.json").read_text(encoding="utf-8")) == \
        template_as_saved()


def test_who_issues_is_by_then_the_variable_then_asked(tmp_path, sink, monkeypatch):
    script = Script("PROJECT", "metered", *TEMPLATE_TASKS, "", "y", "", "<your id>",
                    "owner-1")
    code, out = interview(sink, script)
    assert code == 0, out
    assert script.prompts[-3:] == ["who issues it (your name): "] * 3
    assert "say who: --by NAME or $ALR_PRINCIPAL" in out and "principal_placeholder" in out
    assert json.loads(lines(sink)[0])["issued_by"] == "owner-1"
    other = tmp_path / "other.jsonl"
    monkeypatch.setenv("ALR_PRINCIPAL", "from-variable")
    script = Script("PROJECT", "metered", *TEMPLATE_TASKS, "plan-b.json", "y")
    assert interview(other, script, "--by", "from-flag")[0] == 0
    assert json.loads(lines(other)[0])["issued_by"] == "from-flag"


def test_a_project_with_a_plan_gets_its_next_version_through_revise(tmp_path, sink):
    assert lines(sink) == [] and issued_from_template(tmp_path)
    (tmp_path / "from-file.jsonl").rename(sink)
    tasks = list(TEMPLATE_TASKS)
    tasks[1] = "7.50"                                    # the design budget moves
    script = Script("PROJECT", "metered", *tasks[:13],
                    "schedule", "re_estimate",            # money moved: schedule is refused
                    *tasks[13:], "v2.json", "y", "the design took longer", "owner-1")
    code, out = interview(sink, script)
    assert code == 0, out
    assert "has a plan, version 1" in out and "this task differs from version 1" in \
        " ".join(script.prompts)
    assert "schedule moves no money" in out
    v2 = json.loads(lines(sink)[1])
    assert v2["plan_version"] == 2 and v2["reason"] == "the design took longer"
    assert [t.get("change") for t in v2["tasks"]] == ["re_estimate", None]


def test_a_dropped_task_asks_its_change(tmp_path, sink):
    issued_from_template(tmp_path)
    (tmp_path / "from-file.jsonl").rename(sink)
    script = Script("PROJECT", "metered", *TEMPLATE_TASKS[:13], "",   # design only
                    "schedule", "scope",                # a drop never takes schedule
                    "v2.json", "y", "orchestration moved out", "owner-1")
    code, out = interview(sink, script)
    assert code == 0, out
    assert "task PROJECT:orchestration of version 1 is dropped: why (scope, re_estimate, " \
           "basis): " in script.prompts
    v2 = json.loads(lines(sink)[1])
    assert v2["dropped_tasks"] == [{"task": "PROJECT:orchestration", "change": "scope"}]


def test_not_issued_on_a_re_plan_names_revise(tmp_path, sink):
    issued_from_template(tmp_path)
    (tmp_path / "from-file.jsonl").rename(sink)
    tasks = list(TEMPLATE_TASKS)
    tasks[12] = "a better note"
    code, out = interview(sink, Script("PROJECT", "metered", *tasks, "v2.json", "n"))
    assert code == 0
    assert "not issued; to issue it: alr plan revise --project PROJECT --basis metered " \
           "--from v2.json --reason WHY" in out
    assert len(lines(sink)) == 1


def test_without_a_terminal_alr_plan_refuses_at_once_naming_the_file_commands(tmp_path, sink,
                                                                              capsys,
                                                                              monkeypatch):
    def never(prompt):
        raise AssertionError("asked a question without a terminal")

    with pytest.raises(plan_cli.UsageError, match="alr plan new --from FILE"):
        interview(sink, never, terminal=False)
    monkeypatch.setattr(plan_cli, "_terminal", lambda: False)
    monkeypatch.setattr("builtins.input", never)
    out = io.StringIO()
    assert cli.main(["plan"], out=out) == 2 and out.getvalue() == ""
    err = capsys.readouterr().err
    assert err == f"alr: {plan_cli.NOT_A_TERMINAL}\n"
    assert "alr plan new --from FILE" in err and "alr plan template" in err
    assert list(tmp_path.iterdir()) == []


def test_the_default_terminal_test_reads_stdin_and_stdout(monkeypatch):
    class Stream(io.StringIO):
        def __init__(self, tty):
            super().__init__()
            self.tty = tty

        def isatty(self):
            return self.tty

    for stdin, stdout in ((True, True), (True, False), (False, True)):
        monkeypatch.setattr("sys.stdin", Stream(stdin))
        monkeypatch.setattr("sys.stdout", Stream(stdout))
        assert plan_cli._terminal() is (stdin and stdout)


def test_the_subcommands_are_unchanged(tmp_path):
    out = io.StringIO()
    assert cli.main(["plan", "template", "--format", "json"], out=out) == 0
    assert out.getvalue() == plan_cli.JSON_TEMPLATE
    args = cli.build_parser().parse_args(["plan", "new", "--project", "P", "--basis",
                                          "metered", "--from", "x.json"])
    assert args.plan_command == "new"
    assert args.func.__closure__[0].cell_contents is plan_cli.cmd_plan_new
    args = cli.build_parser().parse_args(["plan"])
    assert args.plan_command is None
    assert args.func.__closure__[0].cell_contents is plan_cli.cmd_plan_interactive
