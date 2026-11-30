"""The turn journal's two lines with no turn index: a command the hook answered
(``{"blocked": ...}``) and an emitter's binding of a turn to its record
(``{"bound": n, "request_id": ...}``). Each is checked on its own; a line that is
both, a turn line (with an ``n``) that also holds ``blocked``, ``bound`` or ``request_id``, or
a command line with no command, is damaged, named, and used for nothing. Every reader takes a
line's fields only from a line classed as the kind it reads."""

from __future__ import annotations

import itertools
import json
import unicodedata

import pytest

from alr_emit import commands as cmd
from alr_emit import session
from alr_emit.session import (
    BLOCKED_EMPTY,
    BLOCKED_NOT_TEXT,
    BOTH_BLOCKED_AND_BOUND,
    BOUND_NOT_POSITIVE,
    REQUEST_ID_NOT_TEXT,
    turn_problem,
)

AT = "2026-10-28T10:00:00.000Z"


@pytest.fixture
def ctx(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
           "XDG_CONFIG_HOME": str(tmp_path / "config"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    return cmd.Context(harness="grok-cli", session_id="sess-lines-1", env=env, cwd=str(tmp_path))


def _journal(ctx, *lines) -> None:
    path = ctx.store().turns_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        for line in lines:
            fh.write(json.dumps(line) + "\n")


def _damaged(ctx) -> list[str]:
    return [d.rsplit(": ", 1)[-1] for d in ctx.store().turns_checked()[1]]


def test_the_refusal_reasons_are_fixed_and_distinct():
    reasons = [BLOCKED_NOT_TEXT, BLOCKED_EMPTY, BOTH_BLOCKED_AND_BOUND, BOUND_NOT_POSITIVE,
               REQUEST_ID_NOT_TEXT]
    assert len(set(reasons)) == len(reasons)
    assert "both blocked and bound" in BOTH_BLOCKED_AND_BOUND


def test_a_valid_command_line_counts_in_the_submit_order(ctx):
    assert turn_problem({"blocked": "alr-tag", "at": AT}) is None
    _journal(ctx, {"n": 1, "at": AT}, {"blocked": "alr-tag", "at": AT}, {"n": 2, "at": AT})
    assert _damaged(ctx) == []
    assert cmd.submit_order(ctx) == [1, None, 2]


def test_a_valid_binding_line_binds_its_turn(ctx):
    assert turn_problem({"bound": 2, "request_id": "req-2", "at": AT}) is None
    _journal(ctx, {"n": 2, "at": AT}, {"bound": 2, "request_id": "req-2", "at": AT})
    assert _damaged(ctx) == []
    assert cmd.journal_bindings(ctx) == {2: "req-2"}
    assert cmd.submit_order(ctx) == [2]          # a binding takes no place in the order


@pytest.mark.parametrize("line", [
    {"blocked": "alr-tag", "bound": 3, "request_id": "req-3", "at": AT},
    {"blocked": "alr-tag", "bound": "bad", "request_id": 5},
    {"blocked": 7, "bound": 3, "request_id": "req-3"},
])
def test_a_line_that_is_both_is_damaged_and_named(line):
    assert turn_problem(line) == BOTH_BLOCKED_AND_BOUND


def test_a_line_that_is_both_neither_counts_nor_binds(ctx):
    _journal(ctx, {"n": 3, "at": AT},
             {"blocked": "alr-tag", "bound": 3, "request_id": "req-3", "at": AT})
    assert _damaged(ctx) == [BOTH_BLOCKED_AND_BOUND]
    assert cmd.submit_order(ctx) == [3]
    assert cmd.journal_bindings(ctx) == {}


@pytest.mark.parametrize("value", ["", "   ", "\t"])
def test_an_empty_command_line_is_damaged_and_named(ctx, value):
    assert turn_problem({"blocked": value, "at": AT}) == BLOCKED_EMPTY
    _journal(ctx, {"blocked": value, "at": AT})
    assert _damaged(ctx) == [BLOCKED_EMPTY]
    assert cmd.submit_order(ctx) == []


# Format characters (Unicode category Cf) are not a command either, alone or with whitespace.
@pytest.mark.parametrize("value", ["\u200b", "\ufeff", "\u2060", "\u200d", "\u00ad",
                                   " \u200b\t", "\u200b\ufeff\u2060", "\ufeff \u200b \u2060"],
                         ids=["zwsp", "bom", "wj", "zwj", "shy", "zwsp-ws", "three", "mixed"])
def test_a_command_of_only_format_characters_is_empty(ctx, value):
    _journal(ctx, {"n": 1, "at": AT}, {"blocked": value, "at": AT})
    assert cmd.submit_order(ctx) == [1]
    assert _damaged(ctx) == [BLOCKED_EMPTY]
    assert turn_problem({"blocked": value, "at": AT}) == BLOCKED_EMPTY


# Invisible characters that are NOT format characters (COMBINING GRAPHEME JOINER, the
# Khmer inherent vowels and the variation selectors are Mn, the Hangul fillers are Lo) are
# not a command either: one pin per character, alone, with whitespace, and with the
# format characters. Each variation-selector range is pinned at both ends here and whole
# below. Written as code points.
INVISIBLE_NOT_CF = {
    "cgj": chr(0x034F), "hangul-filler": chr(0x3164), "choseong-filler": chr(0x115F),
    "jungseong-filler": chr(0x1160), "halfwidth-filler": chr(0xFFA0),
    "khmer-inherent-aq": chr(0x17B4), "khmer-inherent-aa": chr(0x17B5),
    "vs1": chr(0xFE00), "vs16": chr(0xFE0F), "vs17": chr(0xE0100), "vs256": chr(0xE01EF),
}
VARIATION_SELECTORS = [chr(c) for c in [*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)]]


def test_the_invisibles_are_not_format_characters():
    assert {unicodedata.category(c) for c in INVISIBLE_NOT_CF.values()} == {"Mn", "Lo"}
    assert len(VARIATION_SELECTORS) == 256
    assert {unicodedata.category(c) for c in VARIATION_SELECTORS} == {"Mn"}


def test_a_command_of_only_variation_selectors_is_empty():
    for char in VARIATION_SELECTORS:
        assert turn_problem({"blocked": char, "at": AT}) == BLOCKED_EMPTY, f"U+{ord(char):04X}"
        assert turn_problem({"blocked": "alr" + char + "-tag", "at": AT}) is None
    mixed = chr(0x200B) + "".join(VARIATION_SELECTORS) + chr(0x3164) + chr(0x115F) + " "
    assert turn_problem({"blocked": mixed, "at": AT}) == BLOCKED_EMPTY


@pytest.mark.parametrize("char", list(INVISIBLE_NOT_CF.values()), ids=list(INVISIBLE_NOT_CF))
@pytest.mark.parametrize("shape", ["{c}", "{c}{c}", " {c}\t", "\u200b{c}\ufeff"],
                         ids=["alone", "twice", "with-ws", "with-cf"])
def test_a_command_of_only_invisible_characters_is_empty(ctx, char, shape):
    value = shape.format(c=char)
    _journal(ctx, {"n": 1, "at": AT}, {"blocked": value, "at": AT})
    assert cmd.submit_order(ctx) == [1]
    assert _damaged(ctx) == [BLOCKED_EMPTY]
    assert turn_problem({"blocked": value, "at": AT}) == BLOCKED_EMPTY


@pytest.mark.parametrize("char", list(INVISIBLE_NOT_CF.values()), ids=list(INVISIBLE_NOT_CF))
def test_a_command_with_an_invisible_character_inside_is_still_a_command(char):
    assert turn_problem({"blocked": "alr" + char + "-tag", "at": AT}) is None


def test_a_command_with_a_format_character_inside_is_still_a_command(ctx):
    _journal(ctx, {"blocked": "alr\u200b-tag", "at": AT})
    assert _damaged(ctx) == []
    assert cmd.submit_order(ctx) == [None]


@pytest.mark.parametrize("value", [None, 7, ["alr-tag"], True])
def test_a_command_line_whose_command_is_not_text_is_damaged(value):
    assert turn_problem({"blocked": value, "at": AT}) == BLOCKED_NOT_TEXT


@pytest.mark.parametrize("bound", [0, -1, True, "2", 2.0, None])
def test_a_binding_line_whose_turn_is_not_a_positive_integer_is_damaged(ctx, bound):
    line = {"bound": bound, "request_id": "req-2", "at": AT}
    assert turn_problem(line) == BOUND_NOT_POSITIVE
    _journal(ctx, {"n": 2, "at": AT}, line)
    assert _damaged(ctx) == [BOUND_NOT_POSITIVE]
    assert cmd.journal_bindings(ctx) == {}


@pytest.mark.parametrize("line", [{"bound": 2}, {"bound": 2, "request_id": 5},
                                  {"bound": 2, "request_id": None}])
def test_a_binding_line_without_a_text_request_id_is_damaged(line):
    assert turn_problem(line) == REQUEST_ID_NOT_TEXT


# A line with an ``n`` that also holds a key of the other two lines: damaged, named, and
# never a turn, a command or a binding.
_OTHER_KEYS = {"blocked": "alr-tag", "bound": 3, "request_id": "req-3"}
_SUBSETS = [keys for size in (1, 2, 3) for keys in itertools.combinations(_OTHER_KEYS, size)]


def _hybrid_is_used_for_nothing(ctx, line) -> None:
    _journal(ctx, {"n": 3, "at": AT}, line)
    assert cmd.journal_bindings(ctx) == {}
    assert cmd.submit_order(ctx) == [3]
    assert cmd.journal_line(ctx, 5) is None
    assert sorted(cmd.live_journal(ctx.store())) == [3]
    assert _damaged(ctx) == [session.TURN_WITH_COMMAND_OR_BINDING]


@pytest.mark.parametrize("line", [
    {"n": 5, "blocked": "alr-tag", "bound": 3, "request_id": "req-3"},
    {"request_id": "req-3", "bound": 3, "blocked": "alr-tag", "n": 5},
], ids=["written-order", "reversed"])
def test_a_turn_line_holding_a_command_and_a_binding_binds_nothing(ctx, line):
    _hybrid_is_used_for_nothing(ctx, line)


@pytest.mark.parametrize("keys", _SUBSETS, ids=["+".join(k) for k in _SUBSETS])
def test_a_turn_line_with_any_other_line_key_is_damaged_and_named(ctx, keys):
    line = {"n": 5, "at": AT, **{k: _OTHER_KEYS[k] for k in keys}}
    assert turn_problem(line) is not None
    _hybrid_is_used_for_nothing(ctx, line)
    assert turn_problem(line) == session.TURN_WITH_COMMAND_OR_BINDING


def test_a_wrong_typed_hybrid_is_damaged_and_its_reason_is_its_own(ctx):
    line = {"n": 5, "blocked": 7, "bound": "x", "request_id": 9}
    assert turn_problem(line) is not None
    _hybrid_is_used_for_nothing(ctx, line)
    reasons = [BLOCKED_NOT_TEXT, BLOCKED_EMPTY, BOTH_BLOCKED_AND_BOUND, BOUND_NOT_POSITIVE,
               REQUEST_ID_NOT_TEXT, session.TURN_WITH_COMMAND_OR_BINDING]
    assert len(set(reasons)) == len(reasons)


def test_each_line_has_one_kind():
    assert session.classify_turn_line({"n": 1, "at": AT}) == (session.TURN_LINE, None)
    assert session.classify_turn_line({"blocked": "alr-tag"}) == (session.COMMAND_LINE, None)
    assert session.classify_turn_line({"bound": 1, "request_id": "r"}) == (
        session.BINDING_LINE, None)
    assert session.classify_turn_line({"n": 1, "bound": 1, "request_id": "r"}) == (
        None, session.TURN_WITH_COMMAND_OR_BINDING)


def test_a_turn_key_on_a_command_or_binding_line_is_read_by_no_turn_reader(
        tmp_path, monkeypatch):
    """A reader of turn lines (the Claude Code adapter's prompt-id check) takes ``prompt_id``
    only from a line classed as a turn, never from a command or a binding line."""
    from alr_emit.adapters import claude_code

    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    store = cmd.Context(harness=claude_code.HARNESS, session_id="sess-kind-1",
                        cwd=str(tmp_path)).store()
    store.turns_path.parent.mkdir(parents=True, exist_ok=True)
    with store.turns_path.open("a", encoding="utf-8", newline="\n") as fh:
        for line in ({"n": 1, "at": AT, "prompt_id": "p-turn"},
                     {"blocked": "alr-tag", "at": AT, "prompt_id": "p-command"},
                     {"bound": 1, "request_id": "req-1", "at": AT, "prompt_id": "p-binding"}):
            fh.write(json.dumps(line) + "\n")
    assert claude_code._journal_prompt_ids("sess-kind-1", str(tmp_path)) == {"p-turn"}
