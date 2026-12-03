"""The README's ``/alr-plan`` section says what the interview does and what it installs."""

from __future__ import annotations

from pathlib import Path

from alr_emit import kit

README = Path(__file__).resolve().parents[1] / "MANUAL.md"


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index("\n### `/alr-plan`\n")
    end = text.index("\n### ", start + 1)
    return " ".join(text[start:end].split())


def test_the_section_says_it_is_a_metered_model_turn_that_asks_before_writing():
    text = _section()
    assert "an agent interview that writes a plan" in text
    assert "it is a model turn, metered, and recorded like any other turn" in text
    assert "never writes the record file and never tags the turn" in text
    assert "asks before it writes the file in the current directory" in text
    assert "never overwrites a file of that name without an explicit yes" in text
    assert "`alr plan template --format json`" in text and "`alr plan new`" in text
    assert "`alr plan revise`" in text


def test_the_section_names_each_harness_file_the_kit_installs():
    text = _section()
    assert f"`~/{kit.GROK_PLAN_SKILL}`" in text
    assert f"`~/.hermes/{kit.HERMES_PLAN_SKILL}`" in text
    assert f"`~/.claude/commands/{kit.PLAN_COMMAND}.md`" in text


def test_the_section_says_which_harnesses_offer_menus():
    text = _section()
    assert "Claude Code and Hermes can offer the closed questions" in text
    assert "`AskUserQuestion`" in text and "`clarify`" in text
    assert "On Grok Build the questions are numbered." in " ".join(text.split())
    assert "until a menu is proven" not in " ".join(text.split())
