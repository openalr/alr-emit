"""The README's Grok interactive (TUI) section states what the adapter does now."""

from __future__ import annotations

from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index("## Grok Build interactive (TUI)")
    return text[start:text.index("\n## ", start + 1)]


def test_the_grok_tui_section_says_a_subagent_is_written_when_it_finishes():
    section = _section()
    assert "SubagentStop" in section
    assert "SessionEnd` does the same plus the" not in section


def test_the_grok_tui_section_says_blocked_prompts_leave_no_gaps():
    section = _section()
    assert "keep their gaps" not in section
    assert "no gaps" in section


def test_the_grok_tui_section_states_idempotency_across_an_upgrade():
    section = _section()
    assert "x_grok_turn_number" in section
    assert "keeps those numbers" in section


def test_the_grok_tui_section_names_the_record_file_as_the_numbering_authority():
    section = " ".join(_section().split())
    assert "The record file the emitter writes is the authority" in section
    assert "into the same record file never gives recorded work" in section


def test_the_grok_tui_hook_file_example_registers_subagent_stop():
    section = _section()
    example = section[section.index("```json"):section.index("```", section.index("```json") + 3)]
    assert '"SubagentStop"' in example


def test_the_no_gaps_sentence_names_the_exception_for_sessions_on_grok_numbers():
    section = " ".join(_section().split())
    sentence = section[section.index("with no gaps."):]
    assert (sentence.index("(A session a pre-release build numbered by Grok Build's own `turnNumber`")
            < sentence.index("The tag hook journals"))


def test_the_readme_says_journal_lines_for_commands_carry_no_index():
    text = README.read_text(encoding="utf-8")
    assert "journaled as a line with no `n`" in text
    assert "journalled" not in text


def test_the_grok_tui_section_says_records_state_their_numbering_space():
    section = _section()
    assert "`turn_index_space`" in section
    # 0.1.0 writes one space; grok-turn-number is how pre-release records are read
    assert "It is `eager`" in section and "grok-turn-number" not in section
    assert "with the session state or without it" in section


def _limits() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index("## Known limitations")
    return " ".join(text[start:text.index("\n## ", start + 1)].split())


def test_the_known_limits_say_a_fork_records_only_its_own_turns():
    limits = _limits()
    assert "do not total a session together with its fork" not in limits
    assert "This is not yet confirmed against a real fork" not in limits
    assert "a fork records only its own turns" in limits
    assert ("A fork's turn that ended at or before `forked_at` is the parent's and is never "
            "recorded again") in limits
    assert "no turn from before the fork is recorded and the problem is noted" in limits
    assert "with no usable `forked_at` nothing of the fork is recorded" in limits
    assert "Records an earlier test build wrote" not in limits
    assert "Records a pre-release build wrote for a fork's copied" in " ".join(README.read_text(encoding="utf-8").split())
    assert "or a forked session" not in limits


def test_the_known_limits_name_the_fork_with_no_link_and_do_not_overstate_it():
    limits = _limits()
    assert "so a session and its fork total correctly" not in limits
    assert ("a turn that ended at or before the session's first `turn_started` in "
            "`events.jsonl` is never recorded as the session's own") in limits
    assert ("a fork whose `summary.json` is not written yet, or has no link, records only "
            "its own turns: the copied ones are held, not recorded") in limits
    assert "They stay held if the link never appears" in limits
    assert "A turn that ends at the very instant the first turn starts is held too" in limits
    assert "records nothing until it has one" in limits
    assert "This rests on Grok Build's own `events.jsonl`" in limits
    assert "Records an earlier test build wrote" not in limits
    assert "every run names them" in " ".join(README.read_text(encoding="utf-8").split()).split(
        "## If you installed a pre-release build", 1)[1]


def test_the_grok_tui_section_says_a_fork_records_only_its_own_turns():
    section = " ".join(_section().split())
    assert "A fork (`/fork`) records only its own turns, numbered from 1" in section


def test_the_known_limits_say_a_rewind_appends_and_loses_nothing():
    limits = _limits()
    assert "that removes turns can lose the last turn before it" not in limits
    assert "the last turn before the rewind can be lost" not in limits
    assert "`/rewind` (or `/undo`) keeps the rewound turn.** In Grok Build 1.0.70 a rewind appends" in limits
    assert "so both are recorded (both were spent) and nothing is lost" in limits


def test_the_known_limits_drop_the_backfill_before_rewind_workaround():
    limits = _limits()
    assert "before `/rewind`" not in limits
    assert "backfill` after that turn has finished" not in limits


def test_the_known_limits_keep_one_caution_for_a_truncating_rewind():
    limits = _limits()
    caution = ("Caution: a Grok Build version whose rewind removes turns from `usage.json` has not been "
               "observed; on one, a turn removed before it was recorded would be lost.")
    assert limits.count(caution) == 1
    assert limits.count("removes turns") == 1


def test_the_known_limits_keep_the_turn_number_reuse_note():
    limits = _limits()
    assert "This is not confirmed against a real capture" not in limits
    assert "after `/rewind` (or `/undo`), `events.jsonl` reuses the turn number.**" in limits
    assert "pairs a turn with its span by when it ended, never by `turn_number`" in limits
    assert "so no recorded turn is counted twice" in limits
    assert "the later turn's id carries its end time" in limits


def test_the_known_limits_name_grok_build_1_0_53_as_the_minimum():
    limits = _limits()
    assert "Grok Build interactive requires Grok Build 1.0.53 or later." in limits
    assert "is the minimum supported version" not in limits
    assert "Before 1.0.53, two windows writing one session could lose turns" in limits


def test_the_known_limits_say_an_end_time_moved_over_a_second_is_a_second_turn():
    limits = _limits()
    assert "A turn whose recorded end time later moves by more than one second is recorded as a second turn." in limits
    assert "No case is known" in limits


def test_the_known_limits_drop_the_truncating_rewind_side_effects():
    limits = _limits()
    assert "later turns may reuse displayed turn numbers" not in limits
    assert "for each turn the rewind removed" not in limits
    assert "can name the rewound turn as its parent" not in limits


def test_the_known_limits_say_a_turn_grok_never_wrote_cannot_be_recorded():
    limits = _limits()
    assert "a turn Grok Build never wrote there cannot be recorded" in limits


def test_the_stateless_re_run_claim_has_no_rewind_exception():
    text = " ".join(README.read_text(encoding="utf-8").split())
    assert ("a re-run with neither the state nor the record file writes the same ids and indices "
            "again. Records the emitter does not read") in text
    assert "except after a rewind" not in text
