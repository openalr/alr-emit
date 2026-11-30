"""Claude Code: the transcript, not a list of command names, decides which
prompts open a turn. A built-in the hook does not know (``/rewind``) takes
no index; a command the model answers (``/compact``, a custom command) does.
"""

from __future__ import annotations

import json

from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import taghook
from alr_emit.adapters.claude_code import parse_turns, prompt_makes_model_call
from alr_emit.session import SessionStore


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _command_lines(n, pid, name, out="done"):
    return [
        user(n, pid, "<local-command-caveat>ran directly</local-command-caveat>", isMeta=True),
        user(n, pid, f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>"),
        user(n, pid, f"<local-command-stdout>{out}</local-command-stdout>"),
    ]


def _journal():
    from alr_emit import commands

    return commands.live_journal(SessionStore("claude-code", S))


def test_an_unlisted_built_in_takes_no_index_and_shifts_no_tag_change(tmp_path):
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    assert _ups(t, "p1", "hello", tmp_path) is None
    assert prompt_makes_model_call("/rewind")  # not on the fast-path list
    assert _ups(t, "p2", "/rewind", tmp_path) is None  # journalled for now, as turn 2
    append(t, *_command_lines(3, "p2", "rewind"))
    out = json.loads(_ups(t, "p3", "/alr-tag add probe:x", tmp_path))
    assert "(from turn 2)" in out["reason"], out["reason"]
    changes = SessionStore("claude-code", S).changes()
    assert changes[-1]["effective_from_turn"] == 2
    assert _ups(t, "p4", "next", tmp_path) is None
    journal = _journal()
    assert sorted(journal) == [1, 2] and journal[2]["prompt_id"] == "p4"
    assert journal[2]["tags"] == ["probe:x"]
    append(t, user(4, "p4", "next"), assistant(5, "m2", "ok", 6))
    parsed = parse_turns(t)
    assert [(x.index, x.prompt_id) for x in parsed.turns] == [(1, "p1"), (2, "p4")]


def test_the_stop_record_of_the_next_turn_keeps_its_eager_index(monkeypatch, tmp_path):
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    _ups(t, "p1", "hello", tmp_path)
    _ups(t, "p2", "/rewind", tmp_path)
    append(t, *_command_lines(3, "p2", "rewind"))
    _ups(t, "p4", "next", tmp_path)
    append(t, user(4, "p4", "next"), assistant(5, "m2", "ok", 6))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p4", last_assistant_message="ok")
    rec = {r["request_id"]: r for r in records(tmp_path / "sink" / "r.jsonl")}[f"{S}:t0002"]
    assert rec["turn_index"] == 2 and rec["turn_index_space"] == "eager"


def test_compact_makes_a_call_and_opens_a_turn(tmp_path):
    assert prompt_makes_model_call("/compact")
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5),
          *_command_lines(3, "pc", "compact", out="Compacted"),
          assistant(4, "m2", "summary of the conversation", 40),
          user(5, "p3", "go on"), assistant(6, "m3", "ok", 6))
    parsed = parse_turns(t)
    assert [(x.index, x.prompt_id, x.llm_calls) for x in parsed.turns] == [
        (1, "p1", 1), (2, "pc", 1), (3, "p3", 1)]
    assert parsed.turns[1].tokens["output"] == 40  # not folded into turn 1


def test_a_custom_command_the_model_answers_is_a_turn_and_its_ups_index_agrees(tmp_path):
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    _ups(t, "p1", "hello", tmp_path)
    _ups(t, "p2", "/review 12", tmp_path)
    append(t, user(3, "p2", "<command-message>review is running</command-message>\n"
                            "<command-name>/review</command-name>"),
           assistant(4, "m2", "looks fine", 9))
    _ups(t, "p3", "thanks", tmp_path)
    append(t, user(5, "p3", "thanks"), assistant(6, "m3", "np", 2))
    parsed = parse_turns(t)
    assert [(x.index, x.prompt_id) for x in parsed.turns] == [(1, "p1"), (2, "p2"), (3, "p3")]
    journal = _journal()
    assert [journal[n]["prompt_id"] for n in (1, 2, 3)] == ["p1", "p2", "p3"]


def test_a_notice_the_model_does_not_answer_opens_no_turn(tmp_path):
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5),
          user(3, "p2", "<task-notification>\n<task-id>a</task-id>",
               origin={"kind": "task-notification"}),
          {"type": "assistant", "sessionId": S, "timestamp": "2026-10-27T10:00:04.000Z",
           "message": {"id": "syn", "model": "<synthetic>", "content": [
               {"type": "text", "text": "No response requested."}],
               "usage": {"input_tokens": 0, "output_tokens": 0}}},
          user(5, "p3", "next"), assistant(6, "m3", "ok", 6))
    assert [x.prompt_id for x in parse_turns(t).turns] == ["p1", "p3"]
