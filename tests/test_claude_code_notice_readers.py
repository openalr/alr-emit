"""Claude Code: an answered background-task notice whose submit journalled nothing is a
finished turn for every reader.

The hook journals nothing for a submit that carries the literal notice (its fast path),
so the notice's turn had no journal line, its record had no ``turn_index_space``, and
the readers that keep to that space left it out: ``/alr-turns`` did not list it, and
``/alr-grade``, ``alr grade last`` and ``alr tag last`` took the turn before it. The
emitter now journals the notice under its own index as its record is written, so the
record is in the space and all four readers agree.

Each case runs turns 1 and 2 through the real hooks, then the literal notice's submit,
the notice and the model's two calls answering it, and its Stop: the notice is turn 3
and the latest finished turn.
"""

from __future__ import annotations

import io
import json

from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import commands, taghook
from alr_emit.session import SessionStore
from alr_emit.viewer import cli

NOTICE = ("<task-notification>\n<task-id>bg1</task-id>\n<status>completed</status>\n"
          "<summary>Agent \"review\" completed</summary>\n</task-notification>")


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "alr-home"))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))
    monkeypatch.setenv("ALR_GRADER", "tester")
    monkeypatch.setenv("ALR_TAGGER", "tester")


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _session(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    _ups(t, "p1", "hello", tmp_path)
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="hi")
    _ups(t, "p2", "review the module in the background", tmp_path)
    append(t, user(3, "p2", "review the module in the background"),
           assistant(4, "m2", "started a background review", 7, tool=True))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p2",
         last_assistant_message="started a background review")
    assert _ups(t, "pN", NOTICE, tmp_path) is None  # the literal notice journals nothing
    append(t, user(5, "pN", NOTICE, origin={"kind": "task-notification"}),
           assistant(6, "m3", "the review found two issues", 30),
           assistant(7, "m4", "both are fixed", 20))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    return t


def _sink(tmp_path):
    return tmp_path / "sink" / "r.jsonl"


def _of_schema(tmp_path, schema):
    return [d for d in records(_sink(tmp_path)) if d.get("alr_schema") == schema]


def test_the_notice_is_journalled_and_its_record_is_in_the_index_space(monkeypatch, tmp_path):
    _session(monkeypatch, tmp_path)
    journal = commands.live_journal(SessionStore("claude-code", S))
    assert sorted(journal) == [1, 2, 3] and journal[3]["prompt_id"] == "pN"
    [notice] = [r for r in _of_schema(tmp_path, "alr/0.1") if r["request_id"] == f"{S}:t0003"]
    assert notice["llm_calls"] == 2 and notice["turn_index_space"] == "eager"


def test_alr_turns_lists_the_notice_turn(monkeypatch, tmp_path):
    t = _session(monkeypatch, tmp_path)
    reason = json.loads(_ups(t, "p9", "/alr-turns 9", tmp_path))["reason"]
    assert "not yet emitted" not in reason, reason
    # the session's first alr reply ends with the one line on Claude Code's label
    reason = reason.removesuffix("\n" + taghook.HOOK_LABEL_NOTE)
    rows = [line.split("  ")[0] for line in reason.splitlines()[1:]]
    assert rows == ["1", "2", "3"], reason


def test_alr_grade_grades_the_notice_turn_as_the_latest_and_by_number(monkeypatch, tmp_path):
    t = _session(monkeypatch, tmp_path)
    assert json.loads(_ups(t, "p9", "/alr-grade 4", tmp_path))["reason"] == (
        "alr grade: turn 3 graded 4/5\n" + taghook.HOOK_LABEL_NOTE)        # the first reply
    assert json.loads(_ups(t, "p9", "/alr-grade 2 turn 3", tmp_path))["reason"] == (
        "alr grade: turn 3 graded 2/5")
    grades = _of_schema(tmp_path, "alr-grade/0.1")
    assert [(g["request_id"], g["grade"]) for g in grades] == [
        (f"{S}:t0003", 4), (f"{S}:t0003", 2)]


def test_alr_grade_last_takes_the_notice_turn(monkeypatch, tmp_path):
    _session(monkeypatch, tmp_path)
    out = io.StringIO()
    assert cli.main(["grade", "last", "5", "--grader", "tester",
                     "--file", str(_sink(tmp_path))], out) == 0
    [grade] = _of_schema(tmp_path, "alr-grade/0.1")
    assert grade["request_id"] == f"{S}:t0003", out.getvalue()


def test_alr_tag_last_takes_the_notice_turn(monkeypatch, tmp_path):
    _session(monkeypatch, tmp_path)
    out = io.StringIO()
    assert cli.main(["tag", "last", "review:done", "--by", "tester",
                     "--file", str(_sink(tmp_path))], out) == 0
    tags = [d for d in records(_sink(tmp_path))
            if d.get("alr_schema", "").startswith("alr-tag") and d.get("tag") == "review:done"]
    assert [d["request_id"] for d in tags] == [f"{S}:t0003"], out.getvalue()
