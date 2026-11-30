"""``alr-emit-grok-tui backfill`` replays only what needs it.

The reported case: after ``alr uninstall grok --purge`` deleted every Grok record and one
Grok session was killed, the backfill the recovery step prescribes wrote records for ten
older sessions (the purged ones among them), one stderr line per command-only turn.

By default a backfill replays only the sessions whose journal holds a metered turn with no
record; ``--session`` names one, ``--since`` takes the sessions with a turn since a date,
``--all`` takes every one. A record a purge deleted is never written again (the purge keeps
its time in alr's state directory) unless ``--include-purged``. The per-turn lines are one
summary line.
"""

from __future__ import annotations

import io
import json

import pytest
from test_grok_tui_turn_close_and_subagents import CWD, _events, _turn, _write_session

from alr_emit import taghook
from alr_emit.adapters import grok_tui
from alr_emit.viewer import cli

KILLED = "killed-session-0001"
DONE = "done-session-0002"
UNHOOKED = "unhooked-session-0003"


def _submit(sid, prompt_id):
    assert taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": sid, "cwd": CWD,
        "prompt": "do the thing", "promptId": prompt_id}) is None


def _stop(home, sink, monkeypatch, sid):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "Stop", "session_id": sid, "cwd": CWD})))
    return grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"])


def _backfill(home, sink, *extra):
    return grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", *extra, str(home)])


def _ids(sink):
    if not sink.exists():
        return set()
    return {json.loads(x)["request_id"] for x in sink.read_text(encoding="utf-8").splitlines()}


@pytest.fixture
def home(tmp_path):
    return tmp_path / "grok-home"


@pytest.fixture
def sink(tmp_path, monkeypatch):
    path = tmp_path / "home" / ".alr-emit" / "records.jsonl"
    path.parent.mkdir(parents=True)
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    return path


def _three_sessions(home, sink, monkeypatch):
    # DONE: two turns, both recorded by its Stops.
    _submit(DONE, "d1")
    _submit(DONE, "d2")
    _write_session(home, DONE, [_turn(1, 5), _turn(2, 9)],
                   _events((1, 5, None, None), (6, 9, None, None)))
    _stop(home, sink, monkeypatch, DONE)
    # KILLED: two turns journalled, Grok killed before the second was written.
    _submit(KILLED, "k1")
    _write_session(home, KILLED, [_turn(1, 5)], _events((1, 5, None, None)))
    _stop(home, sink, monkeypatch, KILLED)
    _submit(KILLED, "k2")
    _write_session(home, KILLED, [_turn(1, 5), _turn(2, 9)],
                   _events((1, 5, None, None), (6, 9, None, None)))
    # UNHOOKED: a session alr never saw (no journal).
    _write_session(home, UNHOOKED, [_turn(1, 5)], _events((1, 5, None, None)))


def test_by_default_only_a_session_with_an_unrecorded_journalled_turn(home, sink, monkeypatch,
                                                                      capsys):
    _three_sessions(home, sink, monkeypatch)
    before = _ids(sink)
    assert f"{KILLED}:t0002" not in before
    capsys.readouterr()
    assert _backfill(home, sink) == 0
    assert _ids(sink) - before == {f"{KILLED}:t0002"}
    out = capsys.readouterr().out
    assert "emitted 1 record(s) from 1 of 3 session(s)" in out, out
    assert _backfill(home, sink, "--session", UNHOOKED) == 0
    assert f"{UNHOOKED}:t0001" in _ids(sink)


def test_a_purge_is_never_undone_by_backfill(home, sink, monkeypatch, capsys):
    _three_sessions(home, sink, monkeypatch)
    code_out = io.StringIO()
    assert cli.main(["uninstall", "grok", "--home", str(sink.parent.parent), "--purge", "--yes"],
                    out=code_out) == 0
    reply = code_out.getvalue()
    assert "records deleted" in reply
    assert "alr-emit-grok-tui backfill" in reply and "before this purge" in reply
    assert _ids(sink) == set()
    for extra in ((), ("--all",), ("--session", DONE), ("--since", "2026-10-20")):
        assert _backfill(home, sink, *extra) == 0
        assert _ids(sink) == set(), extra
    # Asked for in so many words, the purged records come back.
    assert _backfill(home, sink, "--all", "--include-purged") == 0
    assert f"{DONE}:t0001" in _ids(sink)


def test_a_turn_after_the_purge_is_still_written(home, sink, monkeypatch):
    _three_sessions(home, sink, monkeypatch)
    from alr_emit import purge

    purge.carry_out(sink, purge.record_names("grok"))
    grok_tui.note_purged(sink, when="2026-10-20T10:00:07Z")
    assert _backfill(home, sink, "--all") == 0
    # turns that ended at second 5 stay deleted; those that ended at second 9 are new work
    assert _ids(sink) == {f"{DONE}:t0002", f"{KILLED}:t0002"}


def test_command_only_turns_are_one_summary_line(home, sink, monkeypatch, capsys):
    _submit(DONE, "d1")
    _submit(DONE, "d2")
    _submit(DONE, "d3")
    _write_session(home, DONE, [_turn(1, 5), _turn(2, 9, calls=0), _turn(3, 12, calls=0)],
                   _events((1, 5, None, None), (6, 9, None, None), (10, 12, None, None)))
    capsys.readouterr()
    assert _backfill(home, sink, "--all") == 0
    captured = capsys.readouterr()
    assert "has no model call" not in captured.err, captured.err
    assert "2 journalled turn(s) in 1 session(s) made no model call" in captured.out
