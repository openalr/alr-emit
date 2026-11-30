"""Eager turn index, Claude Code.

The rule: at ``UserPromptSubmit`` the turn's index n = turns opened so far + 1, the adapter's
own counting rule applied early (``eager_index_support.eager_turn_index_at_ups``). These tests DEFINE
that target rule against the adapter's final ``turn.index``; they pass on current code because they
use only the existing parse. The UserPromptSubmit hook path applies the same rule.

What the fixture shows about the transcript at UPS time: NOTHING DIRECTLY. The hook payloads carry no
timestamp, only firing order (file number), and the transcript lines carry timestamps, so the two
cannot be put on one clock. The only indirect evidence is the README's Stop observation (the
transcript lagged the hook by at least one line at every Stop), which suggests the new prompt line
may be ABSENT at UPS, but that is unproven. So the rule is checked under BOTH visibilities:
``absent`` (lines before the prompt's opening line) and ``present`` (through it).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit.adapters.claude_code import is_user_turn, parse_turns
from eager_index_support import eager_turn_index_at_ups

pytestmark = needs_real_captures


REAL = Path(__file__).resolve().parents[1] / "fixtures" / "claude-code" / "real-tui-2.1.296"
CONT = REAL / "continue"
S = "a166a7f5-0707-4ae9-a747-0d3556628c3c"


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _ups(directory: Path) -> list[dict]:
    out = []
    for p in sorted(directory.glob("*UserPromptSubmit*.json")):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def _full_transcript(tmp_path: Path) -> tuple[Path, list[dict]]:
    """Stage 1 plus the resume's appended lines, as the file stood at the end."""
    text = (REAL / f"{S}.jsonl").read_text(encoding="utf-8")
    if not text.endswith("\n"):
        text += "\n"
    text += (CONT / f"{S}.appended.jsonl").read_text(encoding="utf-8")
    path = tmp_path / f"{S}.jsonl"
    path.write_text(text, encoding="utf-8")
    return path, _lines(path)


def _opening_position(lines: list[dict], prompt_id: str) -> int:
    for pos, entry in enumerate(lines):
        if is_user_turn(entry) and entry.get("promptId") == prompt_id:
            return pos
    raise AssertionError(f"no opening line for {prompt_id}")


def _all_ups() -> list[dict]:
    return _ups(REAL / "hook-payloads") + _ups(CONT / "hook-payloads")


def test_the_fixture_has_five_prompt_hooks_and_no_hook_timestamps():
    ups = _all_ups()
    assert len(ups) == 5  # four in the capture (01, 04, 07, 11 hand-back) and the resume's 15
    for payload in ups:
        assert not {"timestamp", "ts", "time", "at"} & set(payload)  # firing order is all we have


@pytest.mark.parametrize("visibility", ["absent", "present"])
def test_eager_rule_equals_the_adapters_final_turn_index_for_every_ups(tmp_path, visibility):
    path, lines = _full_transcript(tmp_path)
    parsed = parse_turns(path)
    assert parsed is not None
    by_index = {t.index for t in parsed.turns}
    checked = []
    for payload in _all_ups():
        prompt_id = payload["prompt_id"]
        pos = _opening_position(lines, prompt_id)
        visible = lines[:pos] if visibility == "absent" else lines[: pos + 1]
        # non-vacuous: the two visibilities differ by exactly the opening line
        assert len(lines[: pos + 1]) != len(lines[:pos])
        # the adapter's final index: the turn whose OPENING line has this promptId
        opened_before = sum(1 for e in lines[:pos] if is_user_turn(e))
        final_index = opened_before + 1
        assert final_index in by_index
        got = eager_turn_index_at_ups(visible, prompt_id)
        assert got == final_index, (payload["prompt_id"], visibility, got, final_index)
        checked.append(got)
    # firing order is turn order: 1 (France), 2 (List files; the /alr-tag opened none), 3 (Task),
    # 4 (hand-back), then the resume's prompt (the notice and /exit lines opened no turn)
    assert checked == [1, 2, 3, 4, 5]


def test_final_index_matches_the_parse_not_just_a_recount(tmp_path):
    """Tie the expectation to ``turn.index`` itself, not to a second counting of my own."""
    path, lines = _full_transcript(tmp_path)
    parsed = parse_turns(path)
    assert parsed is not None
    started = {t.index: t.started for t in parsed.turns}
    for payload in _all_ups():
        pos = _opening_position(lines, payload["prompt_id"])
        got = eager_turn_index_at_ups(lines[:pos], payload["prompt_id"])
        opening_ts = lines[pos]["timestamp"]
        assert started[got] is not None
        assert started[got].isoformat().replace("+00:00", "Z")[:19] == opening_ts[:19]


def test_prompts_that_make_no_model_call_take_no_index(tmp_path):
    """The task-notification line and the three /exit local-command lines make no model call:
    they open no turn and take no index, so the resume's prompt is turn 5, not 9."""
    path, lines = _full_transcript(tmp_path)
    parsed = parse_turns(path)
    assert parsed is not None
    assert [t.index for t in parsed.turns] == [1, 2, 3, 4, 5]
    ups_ids = {p["prompt_id"] for p in _all_ups()}
    no_call = [e for e in lines if e.get("type") == "user" and not is_user_turn(e)
               and isinstance(e.get("message", {}).get("content"), str)]
    assert no_call[0]["origin"]["kind"] == "task-notification"
    exit_text = json.dumps(no_call[1:])
    assert "/exit" in exit_text and "local-command" in exit_text
    assert all(e.get("promptId") not in ups_ids for e in no_call)

    hook_counter = len(_ups(REAL / "hook-payloads")) + 1
    resume = _ups(CONT / "hook-payloads")[0]
    pos = _opening_position(lines, resume["prompt_id"])
    assert eager_turn_index_at_ups(lines[:pos], resume["prompt_id"]) == 5 == hook_counter


def test_a_blocked_tag_command_opens_no_turn(tmp_path):
    """The /alr-tag UserPromptExpansion (payload 03) has a prompt_id that opens no transcript line."""
    _path, lines = _full_transcript(tmp_path)
    expansion = json.loads((REAL / "hook-payloads" / "03-UserPromptExpansion.json").read_text())
    assert all(e.get("promptId") != expansion["prompt_id"] for e in lines)
