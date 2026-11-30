"""Claude Code labels a hook's block "UserPromptSubmit operation blocked by hook:".

The hook keeps answering an alr command with a block decision (the JSON shape below is
pinned, unchanged). The FIRST alr reply of each Claude Code session ends with one line
saying what the label means; later replies of that session do not repeat it. Grok and
Hermes show no such label, so their replies carry no such line.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest
from alr_emit import taghook

S1 = "5e551011-0000-4000-8000-0000000000a1"
S2 = "5e551011-0000-4000-8000-0000000000a2"
LABEL = "UserPromptSubmit operation blocked by hook"


@pytest.fixture(autouse=True)
def _sink(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))


def _event(kind, prompt, sid, tmp_path):
    transcript = tmp_path / f"{sid}.jsonl"
    if not transcript.exists():
        transcript.write_bytes(b"")
    if kind == "UserPromptExpansion":
        name, _, args = prompt.lstrip("/").partition(" ")
        return {"hook_event_name": kind, "session_id": sid, "cwd": str(tmp_path),
                "transcript_path": str(transcript), "command_name": name, "command_args": args}
    return {"hook_event_name": kind, "session_id": sid, "cwd": str(tmp_path),
            "transcript_path": str(transcript), "prompt": prompt}


def _reply(kind, prompt, sid, tmp_path):
    return json.loads(taghook.claude_response(_event(kind, prompt, sid, tmp_path)))


def test_the_note_names_the_label_and_says_it_is_no_error():
    assert LABEL in taghook.HOOK_LABEL_NOTE and "not an error" in taghook.HOOK_LABEL_NOTE
    assert "\n" not in taghook.HOOK_LABEL_NOTE and len(taghook.HOOK_LABEL_NOTE) < 200


@pytest.mark.parametrize("kind", ["UserPromptSubmit", "UserPromptExpansion"])
def test_the_first_reply_of_a_session_explains_the_label_and_later_ones_do_not(kind, tmp_path):
    first = _reply(kind, "/alr-ctl status", S1, tmp_path)["reason"]
    assert first.endswith("\n" + taghook.HOOK_LABEL_NOTE)
    assert first.count(taghook.HOOK_LABEL_NOTE) == 1
    for prompt in ("/alr-ctl status", "/alr-tag add a", "/alr-turns", "/alr-help"):
        later = _reply(kind, prompt, S1, tmp_path)["reason"]
        assert taghook.HOOK_LABEL_NOTE not in later, prompt
    # another session is told once too
    assert _reply(kind, "/alr-tag list", S2, tmp_path)["reason"].endswith(
        taghook.HOOK_LABEL_NOTE)


def test_a_refusal_as_the_first_reply_carries_the_note_too(tmp_path):
    reason = _reply("UserPromptSubmit", "/alr-turns x", S1, tmp_path)["reason"]
    assert reason.startswith("alr turns: refused (usage)")
    assert reason.endswith("\n" + taghook.HOOK_LABEL_NOTE)


@pytest.mark.parametrize("kind", ["UserPromptSubmit", "UserPromptExpansion"])
def test_the_hook_output_shape_is_the_block_decision(kind, tmp_path, monkeypatch, capsys):
    """The JSON the Claude Code hook prints, exactly as before: a block decision, the
    reply as its reason, and the original prompt suppressed."""
    event = _event(kind, "/alr-ctl status", S1, tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert taghook.claude_main([]) == 0
    out = capsys.readouterr().out
    assert out.endswith("\n") and out.count("\n") == 1
    body = json.loads(out)
    assert set(body) == {"decision", "reason", "hookSpecificOutput"}
    assert body["decision"] == "block" and isinstance(body["reason"], str)
    assert body["reason"].startswith("alr-emit ")
    assert body["hookSpecificOutput"] == {"hookEventName": kind, "suppressOriginalPrompt": True}


def test_an_ordinary_prompt_still_prints_nothing(tmp_path, monkeypatch, capsys):
    event = _event("UserPromptSubmit", "fix the bug", S1, tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert taghook.claude_main([]) == 0
    assert capsys.readouterr().out == ""


def test_grok_and_hermes_replies_carry_no_note(tmp_path):
    grok = json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": S1, "cwd": str(tmp_path),
        "prompt": "/alr-ctl status"}))
    assert taghook.HOOK_LABEL_NOTE not in grok["reason"]
    assert taghook.HOOK_LABEL_NOTE not in taghook.answer("hermes", S1, ("alr-ctl", "status"),
                                                         cwd=str(tmp_path))


@pytest.mark.parametrize("sid", ["", None, "../escape", "a/b"])
def test_no_usable_session_gives_no_note_and_no_failure(sid, tmp_path):
    event = _event("UserPromptSubmit", "/alr-help", "x", tmp_path)
    event["session_id"] = sid
    body = json.loads(taghook.claude_response(event))
    assert body["decision"] == "block" and taghook.HOOK_LABEL_NOTE not in body["reason"]


def test_a_link_planted_as_the_marker_is_never_followed(tmp_path):
    from alr_emit.session import SessionStore

    store = SessionStore("claude-code", S1, os.environ)
    store.dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    try:
        (store.dir / "hook-label.once").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    reason = _reply("UserPromptSubmit", "/alr-ctl status", S1, tmp_path)["reason"]
    assert taghook.HOOK_LABEL_NOTE not in reason
    assert not outside.exists()


def test_the_marker_is_private(tmp_path):
    from alr_emit.session import SessionStore

    _reply("UserPromptSubmit", "/alr-ctl status", S1, tmp_path)
    marker = SessionStore("claude-code", S1, os.environ).dir / "hook-label.once"
    assert marker.is_file() and not marker.is_symlink() and marker.read_bytes() == b""
    if os.name == "posix":
        assert marker.stat().st_mode & 0o777 == 0o600


def test_only_a_known_mark_is_written(tmp_path):
    from alr_emit.session import SessionStore

    with pytest.raises(ValueError):
        SessionStore("claude-code", S1, os.environ).first_time("../elsewhere")
    assert not Path(tmp_path / "elsewhere.once").exists()
