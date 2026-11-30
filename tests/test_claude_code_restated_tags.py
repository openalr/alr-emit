"""Claude Code: a restatement keeps the tags of the attempt it restates, and a
turn with no journal line is tagged as at its start, never with the tags now.

The reported shape: a notice turn (no journal line) was written at its Stop
with the tags then in force; a tag added two turns later was on its
restatement at the session end, because the restatement looked the turn up
in the journal, found nothing, and took the session's current tags.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import commands, taghook
from alr_emit.session import SessionStore


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))
    monkeypatch.delenv("ALR_EMIT_COST_ALLOCATION", raising=False)  # shares restate the turns


def _now(entry):
    """The line stamped now, so the transcript and the change log share one clock."""
    time.sleep(0.01)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return dict(entry, timestamp=stamp)


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _tag(t, tmp_path, rest):
    out = json.loads(_ups(t, "cmd-" + rest.replace(" ", "-"), f"/alr-tag {rest}", tmp_path))
    assert "refused" not in out["reason"], out["reason"]


def _notice(pid):
    return user(0, pid, "<task-notification>\n<task-id>bg1</task-id>",
                origin={"kind": "task-notification"})


def _by_attempt(tmp_path, suffix):
    return {r["attempt"]: r for r in records(tmp_path / "sink" / "r.jsonl")
            if r["request_id"].endswith(suffix)}


def test_a_restated_notice_turn_keeps_its_first_attempts_tags(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t)
    _tag(t, tmp_path, "add early")
    _ups(t, "p1", "hello", tmp_path)
    append(t, _now(user(1, "p1", "hello")), _now(assistant(2, "m1", "hi", 5)))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="hi")
    # The notice's prompt journals nothing (no journal line); the model answers it.
    assert _ups(t, "pN", "<task-notification>\n<task-id>bg1</task-id>", tmp_path) is None
    append(t, _now(_notice("pN")), _now(assistant(3, "m2", "the task finished", 30)),
           _now(assistant(4, "m3", "all good", 20)))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="all good")
    first = _by_attempt(tmp_path, ":t0002")
    assert first[1]["tags"] == ["early"], first[1]
    _tag(t, tmp_path, "add later")
    _ups(t, "p3", "next", tmp_path)
    append(t, _now(user(5, "p3", "next")), _now(assistant(6, "m4", "ok", 6)))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p3", last_assistant_message="ok")
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.05})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    restated = _by_attempt(tmp_path, ":t0002")
    assert 2 in restated, restated  # the session end restated it with its share
    assert restated[2]["tags"] == ["early"], restated[2]["tags"]
    assert sorted(_by_attempt(tmp_path, ":t0003")[2]["tags"]) == ["early", "later"]


def test_a_turn_with_no_journal_line_takes_the_tags_at_its_start(monkeypatch, tmp_path):
    """Its Stop never fired: it is first written at the session end, after a later
    tag change, and still carries the tags in force when it started."""
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t)
    _tag(t, tmp_path, "add early")
    _ups(t, "p1", "hello", tmp_path)
    append(t, _now(user(1, "p1", "hello")), _now(assistant(2, "m1", "hi", 5)))
    _ups(t, "pN", "<task-notification>\n<task-id>bg1</task-id>", tmp_path)
    append(t, _now(_notice("pN")), _now(assistant(3, "m2", "done", 30)))
    _tag(t, tmp_path, "add later")
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.05})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    rec = _by_attempt(tmp_path, ":t0002")[1]
    assert rec["tags"] == ["early"], rec["tags"]
    # Its submit journalled nothing: the emitter journals it as the record is written,
    # with the same tags, so the record is eager like every other turn.
    assert rec["turn_index_space"] == "eager"
    line = commands.live_journal(SessionStore("claude-code", S))[2]
    assert line["prompt_id"] == "pN" and line["tags"] == ["early"]
