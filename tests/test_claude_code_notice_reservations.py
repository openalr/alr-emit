"""Claude Code: an answered background-task notice and the turn journal agree, whatever
order its lines and the reservations arrive in.

Every case runs turns 1 and 2 through the real hooks (turn 2 starts a background task),
then the notice and the model's two calls answering it, then (in most cases) one more
typed prompt, then the session end. The cases differ in what reserved the index the
notice's turn ends up with:

- the notice's own submit, with a plain payload, reserved it; a line nobody
  journalled, with no reply, lands ahead of the notice.
- nothing reserved it (the notice's submit carried the literal notice, which the
  hook journals nothing for); a line nobody journalled, with no reply, lands ahead.
- a typed prompt's submit reserved it; that prompt's line lands ahead of the notice
  and gets no reply (the model answers the notice).
- the notice's own submit reserved it under one prompt id, and the transcript gives
  the notice's line another.
- a submit whose prompt never reaches the transcript reserved it.

Each case asserts that the records and the journal agree turn for turn, that every turn
record is in the journal's index space, that no index is used twice and that
``/alr-turns`` shows no written turn as not yet emitted. A line with no reply still takes
an index of its own (the gap four of the cases keep), which is a separate rule.
"""

from __future__ import annotations

import json

from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import commands, taghook
from alr_emit.session import SessionStore

NOTICE = ("<task-notification>\n<task-id>bg1</task-id>\n<status>completed</status>\n"
          "<summary>Agent \"review\" completed</summary>\n</task-notification>")


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "alr-home"))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _notice(n, pid):
    return user(n, pid, NOTICE, origin={"kind": "task-notification"})


def _journal():
    return commands.live_journal(SessionStore("claude-code", S))


def _turn_records(tmp_path):
    out = {}
    for rec in records(tmp_path / "sink" / "r.jsonl"):
        if rec["request_id"].startswith(f"{S}:t"):
            out[rec["request_id"]] = rec  # the last attempt is the current record
    return out


def _start(monkeypatch, tmp_path):
    """Turns 1 and 2; turn 2 starts the background task and its Stop is still pending."""
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    _ups(t, "p1", "hello", tmp_path)
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="hi")
    _ups(t, "p2", "review the module in the background", tmp_path)
    append(t, user(3, "p2", "review the module in the background"),
           assistant(4, "m2", "started a background review", 7, tool=True))
    return t


def _close_two(monkeypatch, tmp_path, t):
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p2",
         last_assistant_message="started a background review")


def _answer(t, at, pid):
    """The notice line at second ``at`` and the model's two calls answering it."""
    append(t, _notice(at, pid),
           assistant(at + 1, "m3", "the review found two issues", 30),
           assistant(at + 2, "m4", "both are fixed", 20))


def _next_prompt(monkeypatch, tmp_path, t, at, pid="p5"):
    _ups(t, pid, "thanks", tmp_path)
    append(t, user(at, pid, "thanks"), assistant(at + 1, "m5", "np", 2))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id=pid, last_assistant_message="np")


def _end(monkeypatch, tmp_path, t):
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.05})
    hook(monkeypatch, tmp_path, t, "SessionEnd")


def _alr_turns(tmp_path, t):
    return json.loads(_ups(t, "p9", "/alr-turns 9", tmp_path))["reason"]


def _assert_agree(tmp_path, t, *, indexes, notice_at, notice_pid):
    """Records and journal hold the same indexes, each record eager, each index once."""
    recs = _turn_records(tmp_path)
    journal = _journal()
    got = sorted(r["turn_index"] for r in recs.values())
    assert got == indexes, (got, sorted(journal))
    assert len(set(got)) == len(got)  # no index reused
    assert sorted(journal) == indexes, sorted(journal)
    for rec in recs.values():
        assert rec["request_id"] == f"{S}:t{rec['turn_index']:04d}"
        assert rec.get("turn_index_space") == "eager", rec["request_id"]
    notice = recs[f"{S}:t{notice_at:04d}"]
    assert notice["llm_calls"] == 2, notice
    assert journal[notice_at]["prompt_id"] == notice_pid, journal[notice_at]
    reason = _alr_turns(tmp_path, t)
    assert "not yet emitted" not in reason, reason
    for n in indexes:
        assert f"\n{n}  " in reason, reason


def test_the_notice_s_own_reservation_with_a_line_ahead(monkeypatch, tmp_path):
    t = _start(monkeypatch, tmp_path)
    assert _ups(t, "pN", "A background task finished: bg1", tmp_path) is None
    assert _journal()[3]["prompt_id"] == "pN"
    _close_two(monkeypatch, tmp_path, t)
    append(t, user(5, "pq", "queued while the previous turn closed"))
    _answer(t, 6, "pN")
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _next_prompt(monkeypatch, tmp_path, t, 9)
    _end(monkeypatch, tmp_path, t)
    _assert_agree(tmp_path, t, indexes=[1, 2, 3, 5], notice_at=3, notice_pid="pN")


def test_no_reservation_and_an_unjournalled_line_ahead(monkeypatch, tmp_path):
    """The notice keeps the index the transcript gives it (4): the unanswered line ahead
    holds 3, no reservation names the notice, and no index moves or is used twice. The
    notice is journalled under 4 as its record is written."""
    t = _start(monkeypatch, tmp_path)
    assert _ups(t, "pN", NOTICE, tmp_path) is None  # the literal notice journals nothing
    _close_two(monkeypatch, tmp_path, t)
    append(t, user(5, "pq", "queued while the previous turn closed"))
    _answer(t, 6, "pN")
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _next_prompt(monkeypatch, tmp_path, t, 9)
    _end(monkeypatch, tmp_path, t)
    _assert_agree(tmp_path, t, indexes=[1, 2, 4, 5], notice_at=4, notice_pid="pN")
    assert _journal()[5]["prompt_id"] == "p5"


def test_another_prompt_s_reservation_with_no_reply(monkeypatch, tmp_path):
    t = _start(monkeypatch, tmp_path)
    # A typed prompt's submit lands while turn 2 closes: it reserves 3.
    assert _ups(t, "pq", "queued while the previous turn closed", tmp_path) is None
    assert _journal()[3]["prompt_id"] == "pq"
    _close_two(monkeypatch, tmp_path, t)
    assert _ups(t, "pN", NOTICE, tmp_path) is None
    append(t, user(5, "pq", "queued while the previous turn closed"))
    _answer(t, 6, "pN")
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _next_prompt(monkeypatch, tmp_path, t, 9)
    _end(monkeypatch, tmp_path, t)
    _assert_agree(tmp_path, t, indexes=[1, 2, 3, 5], notice_at=3, notice_pid="pN")


def test_the_transcript_gives_the_notice_another_prompt_id(monkeypatch, tmp_path):
    t = _start(monkeypatch, tmp_path)
    assert _ups(t, "pN", "A background task finished: bg1", tmp_path) is None
    assert _journal()[3]["prompt_id"] == "pN"
    _close_two(monkeypatch, tmp_path, t)
    append(t, user(5, "pq", "queued while the previous turn closed"))
    _answer(t, 6, "pT")
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _next_prompt(monkeypatch, tmp_path, t, 9)
    _end(monkeypatch, tmp_path, t)
    _assert_agree(tmp_path, t, indexes=[1, 2, 3, 5], notice_at=3, notice_pid="pT")


def test_a_reservation_whose_prompt_never_reaches_the_transcript(monkeypatch, tmp_path):
    t = _start(monkeypatch, tmp_path)
    assert _ups(t, "pZ", "cancelled before it was written", tmp_path) is None
    assert _journal()[3]["prompt_id"] == "pZ"
    _close_two(monkeypatch, tmp_path, t)
    assert _ups(t, "pN", NOTICE, tmp_path) is None
    _answer(t, 5, "pN")
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _next_prompt(monkeypatch, tmp_path, t, 8, pid="p4")
    _end(monkeypatch, tmp_path, t)
    _assert_agree(tmp_path, t, indexes=[1, 2, 3, 4], notice_at=3, notice_pid="pN")
