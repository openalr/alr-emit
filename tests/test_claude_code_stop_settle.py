"""Claude Code: a turn's record is final at its own Stop."""

from __future__ import annotations

import threading

from cc_support import S, append, assistant, hook, records, user, write


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ALR_EMIT_SETTLE_S", raising=False)


def test_stop_waits_for_the_turns_last_line_and_writes_one_final_record(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "5")
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "list files"), assistant(2, "m1", "running", 5, tool=True))
    late = assistant(3, "m2", "Done: two files", 7)
    timer = threading.Timer(0.4, append, args=(t, late))
    timer.start()
    try:
        hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1",
             last_assistant_message="Done: two files")
    finally:
        timer.join()
    recs = [r for r in records(tmp_path / "sink" / "r.jsonl") if r["request_id"].endswith(":t0001")]
    assert len(recs) == 1, recs
    assert recs[0]["attempt"] == 1 and "supersedes" not in recs[0]
    assert recs[0]["tokens"]["output"] == 12 and recs[0]["llm_calls"] == 2


def test_stop_without_a_marker_or_with_the_wait_off_emits_at_once(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hi"), assistant(2, "m1", "partial", 5))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="never written")
    assert len(records(tmp_path / "sink" / "r.jsonl")) == 1


def test_an_earlier_turns_identical_reply_does_not_settle_this_turn(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    from alr_emit.adapters.claude_code import transcript_has_final_message

    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "q"), assistant(2, "m1", "OK", 5), user(3, "p2", "q2"))
    assert transcript_has_final_message(str(t), "OK", "p1") is True
    assert transcript_has_final_message(str(t), "OK", "p2") is False


# ---------------------------------------------------- no model call, no turn

def test_prompt_classifier():
    from alr_emit.adapters.claude_code import prompt_makes_model_call as calls

    assert not calls("<task-notification>\n<task-id>x</task-id>")
    assert not calls("/cost") and not calls("  /cost now") and not calls("/exit")
    assert not calls("<command-name>/cost</command-name>")
    assert calls("fix the bug") and calls("/review 12") and calls("/my-command arg")
    assert calls("/costly thing")  # a different word, not /cost


def test_local_command_and_notice_lines_open_no_turn_and_leave_no_record(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    from alr_emit.adapters.claude_code import parse_turns

    t = tmp_path / "p" / f"{S}.jsonl"
    write(t,
          user(1, "p1", "hello"), assistant(2, "m1", "hi", 5),
          user(3, "p2", "<task-notification>\n<task-id>a</task-id>", origin={"kind": "task-notification"}),
          user(4, "p3", "<local-command-caveat>ran directly</local-command-caveat>", isMeta=True),
          user(5, "p3", "<command-name>/cost</command-name>\n<command-message>cost</command-message>"),
          user(6, "p3", "<local-command-stdout>$0.01</local-command-stdout>"),
          user(7, "p4", "again"), assistant(8, "m2", "ok", 6))
    parsed = parse_turns(t)
    assert [x.index for x in parsed.turns] == [1, 2]
    assert [x.prompt_id for x in parsed.turns] == ["p1", "p4"]
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p4", last_assistant_message="ok")
    ids = sorted(r["request_id"] for r in records(tmp_path / "sink" / "r.jsonl"))
    assert ids == [f"{S}:t0001", f"{S}:t0002"]


def test_a_cost_prompt_hook_journals_nothing_and_the_next_prompt_gets_the_next_index(
        monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    from alr_emit import taghook
    from alr_emit.session import SessionStore

    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5))
    base = {"session_id": S, "transcript_path": str(t), "cwd": str(tmp_path),
            "hook_event_name": "UserPromptSubmit"}
    assert taghook.claude_response(dict(base, prompt_id="p2", prompt="/cost")) is None
    assert taghook.claude_response(
        dict(base, prompt_id="p3", prompt="<task-notification>\n<task-id>a</task-id>")) is None
    assert SessionStore("claude-code", S).turns() == []
    assert taghook.claude_response(dict(base, prompt_id="p4", prompt="next")) is None
    assert [x["n"] for x in SessionStore("claude-code", S).turns()] == [2]


# ---------------------------------------------------- zero turns, no session record

def test_a_session_with_zero_turns_writes_no_session_record(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t,
          user(1, "p1", "<local-command-caveat>ran directly</local-command-caveat>", isMeta=True),
          user(2, "p1", "<command-name>/cost</command-name>"),
          user(3, "p1", "<local-command-stdout>$0</local-command-stdout>"),
          {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.02})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    assert records(tmp_path / "sink" / "r.jsonl") == []


def test_a_session_with_a_turn_still_writes_its_session_record(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hi"), assistant(2, "m1", "yo", 5),
          {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.02})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    ids = [r["request_id"] for r in records(tmp_path / "sink" / "r.jsonl")]
    assert S in ids and f"{S}:t0001" in ids


# ---------------------------------------------------- the settle match is exact and incremental

def test_an_earlier_text_that_is_a_prefix_of_the_reply_does_not_settle(monkeypatch, tmp_path):
    from alr_emit.adapters.claude_code import transcript_has_final_message

    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "look"), assistant(2, "m1", "Let me look.", 5, tool=True))
    assert transcript_has_final_message(str(t), "Let me look at the two files: done.", "p1") is False
    append(t, assistant(3, "m2", "Let me look at the two files: done.", 7))
    assert transcript_has_final_message(str(t), "Let me look at the two files: done.", "p1") is True
    # a reply that is a prefix of an earlier text does not settle either
    write(t, user(1, "p1", "q"), assistant(2, "m1", "OK, and more", 5))
    assert transcript_has_final_message(str(t), "OK", "p1") is False


def test_stop_with_a_prefix_line_waits_for_the_full_reply(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "5")
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "look"), assistant(2, "m1", "Let me look", 5, tool=True))
    timer = threading.Timer(0.4, append, args=(t, assistant(3, "m2", "Let me look again: two.", 7)))
    timer.start()
    try:
        hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1",
             last_assistant_message="Let me look again: two.")
    finally:
        timer.join()
    recs = records(tmp_path / "sink" / "r.jsonl")
    assert len(recs) == 1 and recs[0]["llm_calls"] == 2 and recs[0]["attempt"] == 1


def test_the_settle_poll_reads_only_appended_bytes(monkeypatch, tmp_path):
    from alr_emit.adapters import claude_code as cc

    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "q"), *[assistant(2, f"m{n}", f"step {n}", 1) for n in range(50)])
    scan = cc._SettleScan(str(t), "final", "p1")
    assert scan.poll() is False
    size = t.stat().st_size
    assert scan.offset == size
    reads = []
    real_open = open

    def counting_open(path, mode="r", *a, **k):
        fh = real_open(path, mode, *a, **k)
        if str(path) == str(t) and "b" in mode:
            real_read = fh.read

            def read(*ra):
                data = real_read(*ra)
                reads.append(len(data))
                return data
            fh.read = read
        return fh

    monkeypatch.setattr("builtins.open", counting_open)
    assert scan.poll() is False
    append(t, assistant(3, "mz", "final", 2))
    assert scan.poll() is True
    assert reads[0] == 0 and 0 < reads[1] < size  # nothing re-read


def _session_grain(monkeypatch, tmp_path, transcript, *extra):
    import io
    import json

    from alr_emit.adapters.claude_code import main

    event = {"hook_event_name": "SessionEnd", "session_id": S, "transcript_path": str(transcript),
             "cwd": str(tmp_path)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    return main(["--sink", str(tmp_path / "sink" / "r.jsonl"), "--agent-id", "a1",
                 "--grain", "session", *extra, "--event", "SessionEnd"])


def test_session_grain_writes_no_record_for_a_session_with_zero_turns(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t,
          user(1, "p1", "<local-command-caveat>ran directly</local-command-caveat>", isMeta=True),
          user(2, "p1", "<command-name>/cost</command-name>"),
          user(3, "p1", "<local-command-stdout>$0</local-command-stdout>"),
          {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.02})
    assert _session_grain(monkeypatch, tmp_path, t) == 0
    assert records(tmp_path / "sink" / "r.jsonl") == []
    from alr_emit.adapters.claude_code import main

    assert main(["--sink", str(tmp_path / "sink" / "r.jsonl"), "--grain", "session",
                 "backfill", str(t.parent)]) == 0
    assert records(tmp_path / "sink" / "r.jsonl") == []


def test_session_grain_still_records_a_session_with_a_turn(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hi"), assistant(2, "m1", "yo", 5),
          {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.02})
    assert _session_grain(monkeypatch, tmp_path, t) == 0
    assert [r["request_id"] for r in records(tmp_path / "sink" / "r.jsonl")] == [S]
