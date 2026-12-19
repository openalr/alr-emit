"""``/alr-plan``: the agent interview's instructions, written once and rendered per harness.

Nothing here starts a process: the instructions are text, checked as text.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from alr_emit import plan_interview as pi

HARNESSES = ("claude-code", "grok", "hermes")
RENDERS = {
    "claude-code": pi.claude_command,
    "grok": pi.grok_skill,
    "hermes": lambda: pi.hermes_skill("1.2.3"),
}
# Step 4, word for word: the whole file before the save question, never a summary.
SHOW_BEFORE_SAVE = ("4. Print the whole plan.json, exactly as it will be saved, in a code "
                    "block, then the budget total; only then ask whether to save it. Never "
                    "summarize it instead.")


def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    assert text.startswith("---\n"), text[:40]
    head, rest = text[4:].split("\n---\n", 1)
    fields = dict(line.split(": ", 1) for line in head.splitlines())
    return fields, rest


@pytest.mark.parametrize("harness", HARNESSES)
def test_every_harness_gets_the_same_steps_but_its_menu_line(harness):
    # the one body: take out step 3 (the menu line) and all three are the same text
    others = {h: pi.body(h).replace(pi.menu_step(h), "<menu>") for h in HARNESSES}
    assert others[harness] == pi.BODY.format(menu="<menu>")
    assert len(set(others.values())) == 1


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_body_says_each_step_in_order(harness):
    text = pi.body(harness)
    flat = " ".join(text.split())
    steps = [
        "`alr plan template --format json`",
        "the cost basis: metered",
        "api-equivalent",
        "Then run `alr plan show --project P` (P is the project)",
        "this is a revision: run `alr plan show --project P --json`",
        "planned start and finish days",
        "budget in US dollars",
        "the hours the work would take by hand",
        "role and hourly rate",
        "whether to add another task",
        "On a revision, for every task that is new or differs from the current version",
        "add an entry to `dropped_tasks`",
        "Use only the fields of `alr plan template`, plus `change` and `dropped_tasks`",
        SHOW_BEFORE_SAVE,
        "never overwrite it without an explicit yes; offer another name instead",
        "`alr plan new --project P --basis B --from plan.json`",
        "`alr plan revise --project P --basis B --from plan.json --reason R`",
        "Show alr's own output exactly as it printed it",
        "Never write or edit the record file, never add or change a tag",
    ]
    at = [flat.find(step) for step in steps]
    assert -1 not in at, [s for s, i in zip(steps, at) if i == -1]
    assert at == sorted(at)
    # a model turn, metered like any other, and never recorded by the instructions
    assert "ordinary model turn: alr meters and records it like any other turn" in flat
    assert "Do not record it yourself." in flat


@pytest.mark.parametrize("harness", HARNESSES)
def test_every_rendered_file_shows_the_whole_plan_before_the_save_question(harness):
    flat = " ".join(RENDERS[harness]().split())
    assert flat.count(SHOW_BEFORE_SAVE) == 1
    # the save question comes after the whole file and the total, in the same step
    step4 = flat[flat.index(SHOW_BEFORE_SAVE):flat.index("5. Ask whether to issue the plan")]
    assert step4.index("in a code block") < step4.index("the budget total") < \
        step4.index("only then ask whether to save it")


NEVER_CLAIM_SAVED = "Never say a file is saved before you have written it."


@pytest.mark.parametrize("harness", HARNESSES)
def test_every_rendered_file_never_claims_a_save_before_the_write(harness):
    flat = " ".join(RENDERS[harness]().split())
    assert flat.count(NEVER_CLAIM_SAVED) == 1
    step4 = flat[flat.index(SHOW_BEFORE_SAVE):flat.index("5. Ask whether to issue the plan")]
    assert NEVER_CLAIM_SAVED in step4
    if harness == "claude-code":    # the shipped command file is that render
        shipped = (Path(__file__).resolve().parents[1] / "plugins" / "claude-code" / "commands"
                   / "alr-plan.md")
        assert NEVER_CLAIM_SAVED in " ".join(shipped.read_text(encoding="utf-8").split())


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_only_alr_commands_are_the_template_show_new_and_revise(harness):
    commands = re.findall(r"`alr ([a-z-]+) ([a-z-]+)", pi.body(harness))
    assert commands, "no alr command named"
    assert {c for c in commands} == {("plan", "template"), ("plan", "lists"), ("plan", "show"),
                                     ("plan", "new"), ("plan", "revise")}
    flat = " ".join(pi.body(harness).split())
    for writer in ("alr tag", "alr grade", "alr install", "alr uninstall", "alr accept"):
        assert writer not in flat


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_interview_says_who_the_plan_is_issued_as_before_it_asks_to_issue(harness):
    flat = " ".join(pi.body(harness).split())
    says = flat.index("First tell the developer who alr will issue it as")
    asks = flat.index("On a yes, for a new plan run")
    assert says < asks
    between = flat[says:asks]
    # the two sources alr reads, in its order, and the way to name someone else
    assert between.index("`--by`") < between.index("ALR_PRINCIPAL")
    assert "ask for their name and add `--by NAME`" in between


def test_the_menu_tool_is_named_per_harness_and_grok_asks_numbered_questions():
    claude = " ".join(pi.body("claude-code").split())
    hermes = " ".join(pi.body("hermes").split())
    grok = " ".join(pi.body("grok").split())
    assert "with the AskUserQuestion tool" in claude and "clarify" not in claude
    assert "with the clarify tool" in hermes and "AskUserQuestion" not in hermes
    assert "AskUserQuestion" not in grok and "clarify" not in grok
    assert "as a plain numbered question" in grok
    # where a menu tool is named, an unavailable tool falls back to numbered questions
    for text in (claude, hermes):
        assert "is not available here, ask the closed questions as plain numbered" in text
    closed = ("the cost basis, whether to add another task, the baseline method, "
              "a changed or new task's change (scope, re_estimate, basis or schedule), "
              "a dropped task's change (scope, re_estimate or basis), "
              "whether to save the file, and whether to issue the plan")
    for text in (claude, hermes, grok):
        assert closed in text


# Claude Code only: the save question carries the whole file in its "save" option's preview.
SAVE_PREVIEW = ("When you ask whether to save the file, give the question's \"save\" option the "
                "whole plan.json, exactly as it will be saved, in that option's `preview` field, "
                "so the file is on screen inside the question.")


def test_only_claude_codes_save_question_carries_the_whole_file_in_its_preview():
    claude = " ".join(pi.claude_command().split())
    # once, inside step 3 (after its numbered fallback), before step 4's print-then-ask sentence
    assert claude.count(SAVE_PREVIEW) == 1
    step3 = claude[claude.index("3. Ask each closed question"):claude.index(SHOW_BEFORE_SAVE)]
    assert step3.index("wait for the answer).") < step3.index(SAVE_PREVIEW)
    assert step3.endswith(SAVE_PREVIEW + " ")
    # the shipped command file is the render, so it carries the clause too
    shipped = Path(__file__).resolve().parents[1] / "plugins" / "claude-code" / "commands" / "alr-plan.md"
    assert shipped.read_text(encoding="utf-8") == pi.claude_command()
    # Grok Build and Hermes ask no such thing: no preview, and their step 3 is unchanged
    for render in (pi.grok_skill(), pi.hermes_skill("1.2.3")):
        flat = " ".join(render.split())
        assert "preview" not in flat and SAVE_PREVIEW not in flat
        assert flat.count(SHOW_BEFORE_SAVE) == 1
    assert pi.MENU_EXTRAS["grok"] == "" and pi.MENU_EXTRAS["claude-code"] == pi.SAVE_PREVIEW


# Every harness: no cost basis is recommended; how the developer pays decides it.
NO_BASIS_RECOMMENDED = ("Neither is recommended: say so, and that the answer depends on how the "
                        "developer pays (with an API key: metered; with a subscription: "
                        "api-equivalent).")
# Hermes only: its clarify tool marks the first choice recommended, so the basis is plain text.
BASIS_AS_TEXT = ("The cost basis is the exception: ask it as plain numbered text, not with the "
                 "clarify tool, so that no choice is marked recommended.")


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_cost_basis_question_recommends_neither_basis(harness):
    flat = " ".join(RENDERS[harness]().split())
    assert flat.count(NO_BASIS_RECOMMENDED) == 1
    # said with the cost basis question itself, in step 2, before the project's plan is read
    at = flat.index(NO_BASIS_RECOMMENDED)
    assert flat.index("the cost basis: metered") < at < flat.index("Then run `alr plan show --project P`")


def test_only_hermes_asks_the_cost_basis_as_plain_numbered_text():
    hermes = " ".join(pi.hermes_skill("1.2.3").split())
    assert hermes.count(BASIS_AS_TEXT) == 1
    # in step 3, after the clarify instruction it is the exception to
    step3 = hermes[hermes.index("3. Ask each closed question"):hermes.index(SHOW_BEFORE_SAVE)]
    assert step3.index("with the clarify tool") < step3.index(BASIS_AS_TEXT)
    for render in (pi.claude_command(), pi.grok_skill()):
        flat = " ".join(render.split())
        assert BASIS_AS_TEXT not in flat and "marked recommended" not in flat


def test_claude_codes_command_file_says_it_is_an_agent_interview():
    fields, rest = _frontmatter(pi.claude_command())
    assert fields == {"description": pi.DESCRIPTION}
    assert "agent interview" in fields["description"]
    assert "a model turn, metered like any other" in fields["description"]
    assert rest == "\n" + pi.body("claude-code") + "\n" + \
        "Arguments (a project name, if the developer gave one): $ARGUMENTS\n"


def test_grok_skill_is_user_invocable_with_a_name_and_description():
    fields, rest = _frontmatter(pi.grok_skill())
    # Grok counts only the literal true
    assert fields == {"name": "alr-plan", "description": pi.DESCRIPTION, "user-invocable": "true"}
    assert rest == "\n" + pi.body("grok")


def test_hermes_skill_has_a_name_description_and_the_version():
    fields, rest = _frontmatter(pi.hermes_skill("1.2.3"))
    assert fields == {"name": "alr-plan", "description": pi.DESCRIPTION, "version": "1.2.3"}
    assert rest == "\n" + pi.body("hermes")


@pytest.mark.parametrize("harness", HARNESSES)
def test_every_rendered_file_is_plain_ascii_text_within_80_columns(harness):
    text = RENDERS[harness]()
    assert text.isascii() and text.endswith("\n") and "\r" not in text and "\t" not in text
    _, rest = _frontmatter(text)        # the frontmatter's description is one line
    assert max(len(line) for line in rest.splitlines()) <= 80


def test_neither_interview_keeps_an_unread_help_text():
    """The help screen takes its words from DESCRIPTION; a second constant nothing
    reads would drift from it."""
    from alr_emit import prices_interview

    assert not hasattr(pi, "HELP_TEXT") and not hasattr(prices_interview, "HELP_TEXT")
