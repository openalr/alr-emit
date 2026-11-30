"""A command Grok delivers writes the same ``alr-session/0.1`` event to the session's
outbox as the command typed in Claude Code: every form Grok delivers (the slash form,
the blocked prompt with its leading space, the bare word and the colon form) reaches the
one command core, and only the session, the harness and the time differ."""

from __future__ import annotations

import json

import pytest

from alr_emit import commands, taghook
from alr_emit.session import EVENT_SCHEMA, change_problem

GROK_SID = "01a13f74-0000-7000-8000-000000000001"
CLAUDE_SID = "a166a7f5-0000-4000-8000-000000000001"
# what differs by harness and run: everything else in the event is the same
MOVING = {"session_id", "harness", "changed_at"}


def _changes(harness: str, sid: str, cwd) -> list[dict]:
    return commands.Context(harness=harness, session_id=sid, cwd=str(cwd)).store().changes()


def _claude_event(tmp_path) -> dict:
    out = taghook.claude_response({"hook_event_name": "UserPromptSubmit", "session_id": CLAUDE_SID,
                                   "cwd": str(tmp_path), "transcript_path": "x",
                                   "prompt": "/alr-tag add team:web"})
    assert json.loads(out)["decision"] == "block"
    (event,) = _changes(taghook.CLAUDE_HARNESS, CLAUDE_SID, tmp_path)
    return event


@pytest.mark.parametrize("prompt", ["/alr-tag add team:web", " /alr-tag add team:web",
                                    "alr-tag add team:web", "alr-tag: add team:web"],
                         ids=["slash", "blocked-prompt", "bare-word", "colon"])
def test_a_grok_delivered_command_writes_the_claude_code_event(tmp_path, prompt):
    assert commands.recognize(prompt) == ("alr-tag", "add team:web")
    out = taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": GROK_SID,
                                 "cwd": str(tmp_path), "prompt": prompt, "promptId": "p-1"})
    answer = json.loads(out)
    assert answer["decision"] == "block" and answer["reason"].startswith("alr tags: ")

    (grok,) = _changes(taghook.GROK_HARNESS, GROK_SID, tmp_path)
    assert grok["alr_schema"] == EVENT_SCHEMA == "alr-session/0.1"
    assert grok["session_id"] == GROK_SID and grok["harness"] == "grok-cli"
    assert grok["to"]["tags"] == ["team:web"] and grok["seq"] == 1
    assert change_problem(grok) is None

    claude = _claude_event(tmp_path)
    assert claude["harness"] == "claude-code"
    assert {k: v for k, v in grok.items() if k not in MOVING} == {
        k: v for k, v in claude.items() if k not in MOVING}
    assert set(grok) == set(claude)


def test_a_grok_prompt_that_is_no_command_writes_no_event(tmp_path):
    assert taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": GROK_SID,
                                  "cwd": str(tmp_path), "prompt": "alr-tagging is fun",
                                  "promptId": "p-1"}) is None
    assert _changes(taghook.GROK_HARNESS, GROK_SID, tmp_path) == []
