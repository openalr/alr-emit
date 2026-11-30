"""Claude Code: a background task's notice the model answers takes ONE turn index,
the one the turn journal reserved for its prompt.

The reported shape: the records read 1, 2, 4, 5, 6 while ``turns.jsonl`` read
1, 2, 3, 5, 6. The journal had reserved 3 for the notice's prompt, the
transcript numbered the notice's turn 4 (a line written after the reservation
opened a turn ahead of it), and the record took 4, with no
``turn_index_space`` and the tags in force at emission, so ``/alr-turns``
showed the written turn as ``3 (not yet emitted)``.

The transcript of the reported session could not be read, so this sequence is
built by hand: the hook reserves 3 for the notice's prompt while the previous
turn is still closing, and a line with no reply is written ahead of the notice
afterwards. Any line that moves the notice's transcript index after its
reservation gives the same numbers.
"""

from __future__ import annotations

import json

import pytest
from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import commands, taghook
from alr_emit.session import SessionStore


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


# A background task's notice as the harness hands it over: a <task-notification> block.
NOTICE = ("<task-notification>\n<task-id>bg1</task-id>\n<status>completed</status>\n"
          "<summary>Agent \"review\" completed</summary>\n</task-notification>")


def _notice(n, pid):
    return user(n, pid, NOTICE, origin={"kind": "task-notification"})


def _current(tmp_path):
    out = {}
    for rec in records(tmp_path / "sink" / "r.jsonl"):
        out[rec["request_id"]] = rec
    return out


RESERVED = "reserved"            # the reservation written directly, as the turn journal held it
JOURNALLED = "journalled-prompt"  # a UserPromptSubmit the hook journals reserves it


def _run_session(monkeypatch, tmp_path, through_hook=RESERVED):
    """Turns 1 and 2, the notice (reserved 3), then turn 5 and the session end.

    How n=3 comes to be reserved for the notice's prompt: ``RESERVED`` writes the journal
    line directly; ``JOURNALLED`` sends the prompt through the real UserPromptSubmit hook,
    the only path that writes a turn line. A literal ``<task-notification>`` payload is not
    that path: the hook's fast path journals nothing for it (see
    ``test_a_literal_notice_payload_is_journalled_at_close``), so the reported reservation came
    from a prompt the hook did journal."""
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    _ups(t, "p1", "hello", tmp_path)
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="hi")
    _ups(t, "p2", "review the module in the background", tmp_path)
    append(t, user(3, "p2", "review the module in the background"),
           assistant(4, "m2", "started a background review", 7, tool=True))
    # The notice's prompt arrives while turn 2's Stop is still pending: the hook
    # reserves the next index for it (the reported turn journal: n=3 for the notice).
    if through_hook == JOURNALLED:
        assert _ups(t, "pN", "A background task finished: bg1", tmp_path) is None
        line = commands.live_journal(SessionStore("claude-code", S)).get(3)
        assert line is not None and line["prompt_id"] == "pN", line
    else:
        ctx = taghook.context("claude-code", S, str(tmp_path))
        line = commands.turn_start(ctx, 3, "pN")
        assert line is not None and line["n"] == 3
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p2",
         last_assistant_message="started a background review")
    # A line with no reply lands ahead of the notice, then the notice and its two calls.
    append(t, user(5, "pq", "queued while the previous turn closed"),
           _notice(6, "pN"),
           assistant(7, "m3", "the review found two issues", 30),
           assistant(8, "m4", "both are fixed", 20))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _ups(t, "p5", "thanks", tmp_path)
    append(t, user(9, "p5", "thanks"), assistant(10, "m5", "np", 2))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p5", last_assistant_message="np")
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.05})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    return t


@pytest.mark.parametrize("through_hook", [RESERVED, JOURNALLED])
def test_the_notice_turn_takes_the_index_the_journal_reserved(monkeypatch, tmp_path,
                                                              through_hook):
    _run_session(monkeypatch, tmp_path, through_hook)
    recs = _current(tmp_path)
    turn_ids = sorted(r for r in recs if r.startswith(f"{S}:t"))
    journal = commands.live_journal(SessionStore("claude-code", S))
    assert sorted(journal) == [1, 2, 3, 5], journal
    assert turn_ids == [f"{S}:t0001", f"{S}:t0002", f"{S}:t0003", f"{S}:t0005"], turn_ids
    notice = recs[f"{S}:t0003"]
    assert notice["turn_index"] == 3 and notice["llm_calls"] == 2
    assert notice["turn_index_space"] == "eager"
    for rid in turn_ids:
        assert recs[rid]["turn_index_space"] == "eager", rid
    assert {recs[r]["turn_index"] for r in turn_ids} == set(journal)


@pytest.mark.parametrize("through_hook", [RESERVED, JOURNALLED])
def test_alr_turns_shows_no_written_turn_as_not_yet_emitted(monkeypatch, tmp_path, through_hook):
    _run_session(monkeypatch, tmp_path, through_hook)
    out = json.loads(_ups(tmp_path / "p" / f"{S}.jsonl", "p9", "/alr-turns 9", tmp_path))
    assert "not yet emitted" not in out["reason"], out["reason"]
    assert "\n3  " in out["reason"], out["reason"]


def test_a_literal_notice_payload_is_journalled_at_close(monkeypatch, tmp_path):
    """The notice's own UserPromptSubmit with a literal ``<task-notification>`` payload goes
    through the real hook and reserves nothing: the hook's fast path takes a notice for a
    prompt with no model call (one that would take no index) and journals no line, so no
    reservation of n=3 can come from it. The model answers it, so the transcript gives it
    an index of its own: one record, tagged as at its start, journalled under that index
    as the record is written (so it is eager like every other turn), and the next prompt's
    reservation follows the transcript. Nothing is shown as not yet emitted."""
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    _ups(t, "p1", "hello", tmp_path)
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="hi")
    _ups(t, "p2", "review the module in the background", tmp_path)
    append(t, user(3, "p2", "review the module in the background"),
           assistant(4, "m2", "started a background review", 7, tool=True))
    assert _ups(t, "pN", NOTICE, tmp_path) is None
    journal = commands.live_journal(SessionStore("claude-code", S))
    assert sorted(journal) == [1, 2]  # the literal notice reserved nothing
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p2",
         last_assistant_message="started a background review")
    append(t, _notice(5, "pN"), assistant(6, "m3", "the review found two issues", 30),
           assistant(7, "m4", "both are fixed", 20))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="pN", last_assistant_message="both are fixed")
    _ups(t, "p5", "thanks", tmp_path)
    append(t, user(8, "p5", "thanks"), assistant(9, "m5", "np", 2))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p5", last_assistant_message="np")
    journal = commands.live_journal(SessionStore("claude-code", S))
    assert sorted(journal) == [1, 2, 3, 4] and journal[4]["prompt_id"] == "p5"
    assert journal[3]["prompt_id"] == "pN"
    recs = _current(tmp_path)
    notice = recs[f"{S}:t0003"]
    assert notice["llm_calls"] == 2 and notice["turn_index_space"] == "eager"
    assert sorted(r for r in recs if r.startswith(f"{S}:t")) == [
        f"{S}:t0001", f"{S}:t0002", f"{S}:t0003", f"{S}:t0004"]
    assert recs[f"{S}:t0004"]["turn_index_space"] == "eager"
    out = json.loads(_ups(t, "p9", "/alr-turns 9", tmp_path))
    assert "not yet emitted" not in out["reason"], out["reason"]


def test_a_record_already_written_under_the_transcript_index_keeps_it(monkeypatch, tmp_path):
    """A session written before this rule keeps its records' request ids: the
    notice's record stays t0004 rather than gaining a second record t0003."""
    from alr_emit.adapters.claude_code import align_to_journal, parse_turns

    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5),
          user(3, "p2", "go"), assistant(4, "m2", "ok", 5),
          user(5, "pq", "queued"), _notice(6, "pN"), assistant(7, "m3", "done", 30))
    parsed = parse_turns(t)
    pairs = [(x.index, x.prompt_id) for x in parsed.emittable]
    assert pairs == [(1, "p1"), (2, "p2"), (4, "pN")]
    journal = {1: {"n": 1, "prompt_id": "p1"}, 2: {"n": 2, "prompt_id": "p2"},
               3: {"n": 3, "prompt_id": "pN"}}
    moved = align_to_journal(parsed, journal, {}, S)
    assert [(x.index, x.prompt_id) for x in moved.emittable] == [(1, "p1"), (2, "p2"), (3, "pN")]
    assert [(x.index, x.prompt_id) for x in moved.turns] == [
        (1, "p1"), (2, "p2"), (3, "pN"), (4, "pq")]
    started = parsed.emittable[2].started.isoformat()
    kept = align_to_journal(parsed, journal, {f"{S}:t0004": {"started_at": started}}, S)
    assert [(x.index, x.prompt_id) for x in kept.emittable] == pairs
    # Its own record under the reserved index keeps it there.
    again = align_to_journal(parsed, journal, {f"{S}:t0003": {"started_at": started}}, S)
    assert [x.index for x in again.emittable] == [1, 2, 3]
