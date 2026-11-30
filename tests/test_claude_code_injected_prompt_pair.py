"""Claude Code: a prompt the harness injects is written as TWO user lines sharing one promptId.

Claude Code writes a message from another session, and a background task's notice, as a
pair of user lines with the same ``promptId`` and the same timestamp:

- first a harness note (``isMeta: true``, no ``origin``, text ``<system-reminder> ...``);
- then the message itself (``isMeta: true``, ``origin.kind`` ``peer``) or the notice
  (``origin.kind`` ``task-notification``).

The pair is ONE prompt: it opens at most one turn. The message from another session is
answered by the model, so it opens one turn. A notice the model does not answer makes no
model call, so (like any notice that makes no call) it takes no index, and the next typed
prompt takes the next one.

The shapes follow two real sessions (records, hook order and transcript line types,
flags, promptIds and timestamps; the text is shortened). There, each line of a pair
opened a turn of its own: the message's pair took two indexes (its reply moved onto the
first by the turn journal, the second left empty), the notice's note line took a third,
and the next typed prompt became turn 6 with no record for 4 or 5.
"""

from __future__ import annotations

import json

import pytest
from cc_support import M, S, append, hook, records, write

from alr_emit import commands, taghook
from alr_emit.adapters.claude_code import opening_flags, parse_turns
from alr_emit.session import SessionStore

NOTE = "<system-reminder> <tools-used-before-summary>Bash</tools-used-before-summary>\n</system-reminder>"
PEER = "Another Claude session sent a message:\n<agent-message from=\"a1\">review done</agent-message>"
PEER_PROMPT = "<agent-message from=\"a1\">review done</agent-message>"
NOTICE = ("<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
          "<summary>Agent \"review\" finished</summary>\n</task-notification>")


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))


def _user(at, pid, text, **extra):
    entry = {"type": "user", "timestamp": f"2026-11-08T13:{at}Z", "sessionId": S,
             "promptId": pid, "message": {"role": "user", "content": text}}
    entry.update(extra)
    return entry


def _reply(at, mid, text, out, tool=False):
    content = [{"type": "text", "text": text}]
    if tool:
        content.append({"type": "tool_use", "id": f"t-{mid}", "name": "Agent", "input": {}})
    return {"type": "assistant", "timestamp": f"2026-11-08T13:{at}Z", "sessionId": S,
            "message": {"id": mid, "model": M, "content": content,
                        "usage": {"input_tokens": 10, "output_tokens": out}}}


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _stop(monkeypatch, tmp_path, t, pid, last):
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id=pid, last_assistant_message=last)


def _pair(at, pid, second):
    """The harness note, then the injected line, one promptId, one timestamp."""
    return _user(at, pid, NOTE, isMeta=True), dict(second, promptId=pid,
                                                   timestamp=f"2026-11-08T13:{at}Z")


def _session(monkeypatch, tmp_path, *, typed_after=1, notice_ups=False, answered=False):
    """Turns 1 and 2 (2 starts a background agent), then the agent's message from another
    session (a pair, answered), its Stop, the notice pair 0.21 s later, and the typed
    prompts after it. Returns the transcript path."""
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t)
    _ups(t, "p1", "hello", tmp_path)
    append(t, _user("01:00.000", "p1", "hello", origin={"kind": "human"}),
           _reply("01:02.000", "m1", "hi", 5))
    _stop(monkeypatch, tmp_path, t, "p1", "hi")
    _ups(t, "p2", "review the module in the background", tmp_path)
    append(t, _user("02:00.000", "p2", "review the module in the background",
                    origin={"kind": "human"}),
           _reply("02:02.000", "m2", "started a background review", 7, tool=True))
    _stop(monkeypatch, tmp_path, t, "p2", "started a background review")
    # The agent's report arrives as a message from another session: its submit, its pair.
    _ups(t, "pA", PEER_PROMPT, tmp_path)
    append(t, *_pair("03:13.524", "pA", _user("", "", PEER, isMeta=True,
                                              origin={"kind": "peer"})),
           _reply("03:25.851", "m3", "the review found two issues", 9))
    _stop(monkeypatch, tmp_path, t, "pA", "the review found two issues")
    # The task's notice, 0.21 s after that turn finished. A notice has no submit of its
    # own; with ``notice_ups`` the hook is handed the literal notice anyway.
    if notice_ups:
        assert _ups(t, "pB", NOTICE, tmp_path) is None
    append(t, *_pair("03:26.062", "pB", _user("", "", NOTICE,
                                              origin={"kind": "task-notification"})))
    if answered:
        append(t, _reply("03:28.000", "m4", "both issues are fixed", 30))
        _stop(monkeypatch, tmp_path, t, "pB", "both issues are fixed")
    append(t, {"type": "file-history-snapshot", "messageId": "x", "snapshot": {}})
    for k in range(typed_after):
        pid = f"pT{k}"
        _ups(t, pid, f"next {k}", tmp_path)
        append(t, _user(f"03:{48 + 4 * k}.711", pid, f"next {k}", origin={"kind": "human"}),
               _reply(f"03:{50 + 4 * k}.000", f"mT{k}", f"ok {k}", 2))
        _stop(monkeypatch, tmp_path, t, pid, f"ok {k}")
    return t


def _end(monkeypatch, tmp_path, t):
    listing = json.loads(_ups(t, "p9", "/alr-turns 9", tmp_path))["reason"]
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.05})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    current = {}
    for rec in records(tmp_path / "sink" / "r.jsonl"):
        current[rec["request_id"]] = rec
    return listing, current


def _turns(current):
    return {rid: rec for rid, rec in current.items() if rid.startswith(f"{S}:t")}


def _listed(listing):
    return [int(line.split()[0]) for line in listing.splitlines() if line[:1].isdigit()]


@pytest.mark.parametrize("notice_ups", [False, True], ids=["no-submit", "literal-submit"])
@pytest.mark.parametrize("typed_after", [1, 2], ids=["session-a", "session-b"])
def test_a_notice_pair_with_no_model_call_takes_no_index(monkeypatch, tmp_path, typed_after,
                                                         notice_ups):
    t = _session(monkeypatch, tmp_path, typed_after=typed_after, notice_ups=notice_ups)
    listing, current = _end(monkeypatch, tmp_path, t)
    turns = _turns(current)
    want = list(range(1, 4 + typed_after))
    assert sorted(rec["turn_index"] for rec in turns.values()) == want, sorted(turns)
    assert all(rec["turn_index_space"] == "eager" for rec in turns.values())
    assert sorted(commands.live_journal(SessionStore("claude-code", S))) == want
    assert current[S]["turns"] == len(want)
    assert _listed(listing) == want and "not yet emitted" not in listing, listing
    # The message's turn holds its reply; the typed prompt after the notice is turn 4.
    assert turns[f"{S}:t0003"]["llm_calls"] == 1
    assert turns[f"{S}:t0003"]["tokens"]["output"] == 9
    assert turns[f"{S}:t0004"]["tokens"]["output"] == 2


def test_each_pair_opens_at_most_one_turn(monkeypatch, tmp_path):
    t = _session(monkeypatch, tmp_path)
    lines = [json.loads(x) for x in t.read_text(encoding="utf-8").splitlines() if x.strip()]
    opened = [e["promptId"] for e, f in zip(lines, opening_flags(lines)) if f]
    assert opened == ["p1", "p2", "pA", "pT0"]
    assert [(x.index, x.prompt_id, x.llm_calls) for x in parse_turns(t).turns] == [
        (1, "p1", 1), (2, "p2", 1), (3, "pA", 1), (4, "pT0", 1)]


def test_a_note_joins_only_the_next_line_of_its_own_prompt(tmp_path):
    """A harness note joins the next user line only when that line carries the same
    promptId and no reply comes between; otherwise it is read as before (a line with
    words opens a turn)."""
    t = tmp_path / f"{S}.jsonl"
    write(t, _user("01:00.000", "pN", NOTE, isMeta=True),
          _user("01:00.000", "pX", "hello", origin={"kind": "human"}),
          _reply("01:02.000", "m1", "hi", 5),
          _user("02:00.000", "pY", NOTE, isMeta=True),
          _reply("02:01.000", "m2", "noted", 3),
          _user("02:05.000", "pY", "go on", origin={"kind": "human"}),
          _reply("02:06.000", "m3", "ok", 2))
    assert [(x.index, x.prompt_id, x.llm_calls) for x in parse_turns(t).turns] == [
        (1, "pN", 0), (2, "pX", 1), (3, "pY", 1), (4, "pY", 1)]


def test_a_notice_pair_the_model_answers_takes_one_index(monkeypatch, tmp_path):
    """The same pair with a reply: one turn, its own record with the reply's tokens, and
    the typed prompt after it takes the next index."""
    t = _session(monkeypatch, tmp_path, answered=True)
    _listing, current = _end(monkeypatch, tmp_path, t)
    turns = _turns(current)
    assert sorted(rec["turn_index"] for rec in turns.values()) == [1, 2, 3, 4, 5]
    notice = turns[f"{S}:t0004"]
    assert notice["llm_calls"] == 1 and notice["tokens"]["output"] == 30
    assert turns[f"{S}:t0005"]["turn_index_space"] == "eager"
    assert turns[f"{S}:t0005"]["tokens"]["output"] == 2
    assert current[S]["turns"] == 5


def test_a_meta_line_with_an_origin_is_not_a_harness_note():
    """A harness note is a meta line with NO origin. A meta line that carries an origin
    (a message from another session) and shares its promptId with the next user line is
    a prompt of its own: it opens a turn, and so does the line after it."""
    lines = [_user("01:00.000", "pP", "first", isMeta=True, origin={"kind": "peer"}),
             _user("01:00.000", "pP", "second", origin={"kind": "human"}),
             _reply("01:02.000", "m1", "ok", 3)]
    assert opening_flags(lines) == [True, True, False]
