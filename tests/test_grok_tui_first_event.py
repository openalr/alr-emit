"""Grok TUI: a turn that ended at or before a session's first turn_started is never booked as
the session's own (the first-event guard).

A Grok fork's ``usage.json`` begins with copies of its parent's turns, and its ``events.jsonl``
starts at the fork's own first turn. Until ``summary.json`` carries the fork link (or when it
never does), the copies are told apart by the stream alone: a turn ends after it starts, so an
entry ending at or before the session's first ``turn_started`` is not the session's. Such an
entry is held, never booked, and every pass says so. With no first ``turn_started`` to compare
with, every entry is held.

Pinned with ``fixtures/grok-tui/fork-rewind/`` (synthetic) and the real 1.0.50 captures, each
copied into ``tmp_path`` and changed only where a case attacks it.
"""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from hostile_names import pick

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui

ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "grok-tui"
FORK_HOME = ROOT / "fork-rewind" / "grok-home"
REAL = ROOT / "real-1.0.50"
CWD = "/work"
P = "01f00000-0000-7000-8000-00000000000a"
F = "01f00000-0000-7000-8000-00000000000b"
P_TICKS = 250_000_000
F_OWN_TICKS = 360_000_000  # turns 3..6 of F
COPIES_TICKS = P_TICKS  # F's turns 1 and 2 are P's, byte-equal
TICKS = 10**10
HELD = "no fork link in summary.json yet"
BOUNDARY = "turn(s) ending at or before the session's first turn_started held"
WHY = f"({HELD}, so they may be another session's)"


@pytest.fixture
def home(tmp_path) -> Path:
    dest = tmp_path / "grok-home"
    shutil.copytree(FORK_HOME, dest)
    return dest


def _dir(home: Path, sid: str) -> Path:
    return home / "sessions" / "%2Fwork" / sid


def _backfill(home: Path, sink: Path) -> None:
    assert grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]) == 0


def _hook(home: Path, sink: Path, event: dict, monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _stop(home: Path, sink: Path, sid: str, monkeypatch, name: str = "Stop") -> None:
    _hook(home, sink, {"hook_event_name": name, "session_id": sid, "cwd": CWD}, monkeypatch)


def _records(sink: Path) -> list[dict]:
    if not sink.exists():
        return []
    return [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]


def _of(sink: Path, sid: str) -> list[dict]:
    return [r for r in _records(sink) if r["session_id"] == sid]


def _ticks(records: list[dict]) -> int:
    return round(sum(r["cost_usd"] or 0 for r in records) * TICKS)


def _numbers(sink: Path, sid: str = F) -> list[int]:
    return [r["x_grok_turn_number"] for r in _of(sink, sid)]


def _events(home: Path, sid: str, lines: list) -> None:
    """Replace a session's events.jsonl: dicts are written as JSON lines, bytes as they are."""
    out = b""
    for line in lines:
        out += line if isinstance(line, bytes) else json.dumps(line).encode("utf-8") + b"\n"
    (_dir(home, sid) / "events.jsonl").write_bytes(out)


# ------------------------------------------------- no fork link: the copies are held


def _unlink_summary(home: Path, how: str) -> bytes:
    """Take F's fork link away (``none``: no summary.json; ``bare``: one without the link)
    and return the summary.json Grok writes later."""
    path = _dir(home, F) / "summary.json"
    linked = path.read_bytes()
    if how == "none":
        path.unlink()
    else:
        path.write_text(json.dumps({"info": {"id": F, "cwd": CWD}}), encoding="utf-8")
    return linked


@pytest.mark.parametrize("extras", [True, False], ids=["with-signals", "bare"])
@pytest.mark.parametrize("how", ["none", "bare"], ids=["no-summary", "summary-without-link"])
def test_a_fork_with_no_link_yet_books_only_its_own_turns_and_holds_the_copies(
        home, tmp_path, monkeypatch, capsys, how, extras):
    if not extras:
        for name in ("signals.json", "rewind_points.jsonl"):
            (_dir(home, F) / name).unlink()
    linked = _unlink_summary(home, how)
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, P, monkeypatch)
    _stop(home, sink, F, monkeypatch)  # the fork's first Stop, before Grok writes its link
    err = capsys.readouterr().err
    assert _ticks(_of(sink, P)) == P_TICKS
    assert _ticks(_of(sink, F)) == F_OWN_TICKS  # not F_OWN_TICKS + COPIES_TICKS
    assert _numbers(sink) == [3, 4, 5, 6]
    assert [r["turn_index"] for r in _of(sink, F)] == [1, 2, 3, 4]
    assert f"session {F}: 2 {BOUNDARY} {WHY}" in err
    assert "fork copy" not in err and "fork check" not in err  # nothing says it is a fork
    assert all(r["x_grok_pairing"] == f"turn check: 2 {BOUNDARY} {WHY}"
               for r in _of(sink, F))  # /alr-turns shows it

    # Grok writes the link later: neither a Stop nor a backfill books anything more
    first = sink.read_bytes()
    (_dir(home, F) / "summary.json").write_bytes(linked)
    _stop(home, sink, F, monkeypatch)
    _backfill(home, sink)
    assert sink.read_bytes() == first
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS


def test_a_link_that_never_appears_keeps_the_copies_held_and_noted_on_every_pass(
        home, tmp_path, monkeypatch, capsys):
    _unlink_summary(home, "none")
    sink = tmp_path / "records.jsonl"
    for _ in range(3):
        _stop(home, sink, F, monkeypatch)
        _backfill(home, sink)
        assert capsys.readouterr().err.count(f"session {F}: 2 {BOUNDARY} {WHY}") == 2  # both
    assert _numbers(sink) == [3, 4, 5, 6]
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS


def _live(records: list[dict]) -> list[dict]:
    """The records a later one has not superseded."""
    gone = {r["supersedes"] for r in records if r.get("supersedes")}
    return [r for r in records if r["alr_id"] not in gone]


def _usage_turn(n: int, end: str, cost: int) -> dict:
    u = {"inputTokens": 10 * n, "outputTokens": n, "cachedReadTokens": 0,
         "cacheCreationTokens": 0, "reasoningTokens": 0, "totalTokens": 11 * n,
         "modelCalls": 1, "costUsdTicks": cost, "turnCount": 1, "primaryModelId": "m"}
    return {"turnNumber": n, "endedAt": end, **u, "modelUsage": {"m": dict(u)}}


def _usage_doc(sid: str, turns: list[dict]) -> str:
    return json.dumps({"sessionId": sid, "turns": turns,
                       "session": {"costUsdTicks": sum(t["costUsdTicks"] for t in turns)}})


def _spans(spans: list[tuple]) -> list[dict]:
    out = []
    for number, start, end in spans:
        out += [{"ts": start, "type": "turn_started", "turn_number": number},
                {"ts": end, "type": "turn_ended", "outcome": "completed"}]
    return out


@pytest.mark.parametrize("pass_after_change", ["stop", "backfill"])
def test_a_figure_change_after_the_link_appears_is_restated_once(tmp_path, monkeypatch,
                                                                pass_after_change):
    """The link appearing restates nothing, so a later real figure change still has its one
    restatement: with no link, Stop; the link appears, Stop; turn 3's cost goes from 333M to
    300M ticks; Stop and backfill book the fork's own turns at 1,965M ticks."""
    day = "2031-02-03T04:05:"
    p, f = P, F
    home = tmp_path / "grok-home"
    p_turns = [_usage_turn(1, day + "10.100000001+00:00", 111_000_000),
               _usage_turn(2, day + "20.200000002+00:00", 222_000_000)]
    f_own = [_usage_turn(3, day + "40.400000003+00:00", 333_000_000),
             _usage_turn(4, day + "50.500000004+00:00", 444_000_000),
             _usage_turn(5, day + "59.600000005+00:00", 555_000_000),
             _usage_turn(6, "2031-02-03T04:06:29.700000006+00:00", 666_000_000)]
    _dir(home, p).mkdir(parents=True)
    _dir(home, f).mkdir(parents=True)
    (_dir(home, p) / "summary.json").write_text(json.dumps({"info": {"id": p, "cwd": CWD}}))
    (_dir(home, p) / "usage.json").write_text(_usage_doc(p, p_turns))
    _events(home, p, _spans([(0, day + "05.000Z", day + "10.094Z"),
                             (1, day + "15.000Z", day + "20.194Z")]))
    (_dir(home, f) / "usage.json").write_text(_usage_doc(f, [dict(t) for t in p_turns] + f_own))
    _events(home, f, _spans([(2, day + "35.000Z", day + "40.394Z"),
                             (3, day + "45.000Z", day + "50.494Z"),
                             (4, day + "55.000Z", day + "59.594Z"),
                             (4, "2031-02-03T04:06:25.000Z", "2031-02-03T04:06:29.694Z")]))
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, p, monkeypatch)
    _stop(home, sink, f, monkeypatch)  # no link yet: the copies are held
    assert _ticks(_of(sink, f)) == 1_998_000_000
    (_dir(home, f) / "summary.json").write_text(json.dumps({
        "info": {"id": f, "cwd": CWD}, "session_kind": "fork", "parent_session_id": p,
        "forked_at": day + "25.300Z"}))
    _stop(home, sink, f, monkeypatch)  # the link appears: the same figures, nothing written
    written = len(_records(sink))
    f_own[0]["costUsdTicks"] = f_own[0]["modelUsage"]["m"]["costUsdTicks"] = 300_000_000
    (_dir(home, f) / "usage.json").write_text(_usage_doc(f, [dict(t) for t in p_turns] + f_own))
    if pass_after_change == "stop":
        _stop(home, sink, f, monkeypatch)
    _backfill(home, sink)
    live = _live(_of(sink, f))
    assert _ticks(live) == 1_965_000_000  # not left at 1,998M
    assert sorted(r["x_grok_turn_number"] for r in live) == [3, 4, 5, 6]
    three = [r for r in _of(sink, f) if r["x_grok_turn_number"] == 3]
    assert [r["attempt"] for r in three] == [1, 2] and three[1]["supersedes"] == three[0]["alr_id"]
    assert round(three[1]["cost_usd"] * TICKS) == 300_000_000
    assert len(_records(sink)) == written + 1  # turn 3's restatement only


def test_a_sink_holding_booked_copies_is_left_byte_identical_on_every_pass(
        home, tmp_path, monkeypatch, capsys):
    """A record file an earlier release wrote (the copies booked, every record noted) is never
    rewritten for a changed note: every pass names the copies and writes nothing."""
    linked = _unlink_summary(home, "none")
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, P, monkeypatch)
    guard = grok_tui._first_event_guard

    def books_the_copies(sess, turns, why):
        return turns, [], guard(sess, turns, why)[2]

    with monkeypatch.context() as m:
        m.setattr(grok_tui, "_first_event_guard", books_the_copies)
        _stop(home, sink, F, monkeypatch)
    assert _numbers(sink) == [1, 2, 3, 4, 5, 6]
    assert all(r["x_grok_pairing"].startswith("turn check: ") for r in _of(sink, F))
    capsys.readouterr()
    seeded = sink.read_bytes()
    twice = f"stays and counts twice: session {F} turn(s) 1, 2"
    for step in ("stop", "backfill", "link", "stop", "backfill"):
        if step == "link":
            (_dir(home, F) / "summary.json").write_bytes(linked)
            continue
        if step == "stop":
            _stop(home, sink, F, monkeypatch)
        else:
            _backfill(home, sink)
        assert sink.read_bytes() == seeded
        assert twice in capsys.readouterr().err


def test_session_end_takes_the_same_guard(home, tmp_path, monkeypatch, capsys):
    _unlink_summary(home, "none")
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, F, monkeypatch, name="SessionEnd")
    assert _numbers(sink) == [3, 4, 5, 6]
    assert HELD in capsys.readouterr().err


# ------------------------------------------------- no first event: every turn is held


@pytest.mark.parametrize("stream", [
    None,  # missing
    [],  # empty
    [{"ts": "2030-01-01T10:00:40.394Z", "type": "turn_ended", "outcome": "completed"}],
    [{"type": "turn_started", "turn_number": 2}],  # no ts
    [{"ts": 1893492035, "type": "turn_started"}],  # wrong type
    [{"ts": None, "type": "turn_started"}],
    [{"ts": "2030-01-01T10:00:35.000Z", "type": 7}],
    [{"ts": "2030-01-01T10:00:35." + "Z", "type": "turn_started"}],  # no digits
    ["\\" + "ud800"],  # a lone surrogate (written raw below)
    [b"[1, 2]\n", b"\"turn_started\"\n", b"{not json\n"],
], ids=["missing", "empty", "no-turn-started", "no-ts", "int-ts", "null-ts", "int-type",
        "empty-fraction", "surrogate-ts", "not-objects"])
def test_no_usable_first_turn_started_holds_every_turn(home, tmp_path, capsys, stream):
    _unlink_summary(home, "none")
    path = _dir(home, F) / "events.jsonl"
    if stream is None:
        path.unlink()
    elif stream and isinstance(stream[0], str):
        path.write_text('{"ts": "' + stream[0] + '", "type": "turn_started"}\n', encoding="utf-8")
    else:
        _events(home, F, stream)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert _of(sink, F) == []
    assert f"; all 6 turn(s) held ({HELD}, so any may be another session's)" in err
    assert "fork copy" not in err
    assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in err)


def test_an_unreadable_events_file_holds_every_turn(home, tmp_path, capsys):
    _unlink_summary(home, "none")
    path = _dir(home, F) / "events.jsonl"
    path.unlink()
    path.mkdir()  # opening it fails: not a missing file, an unreadable one
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _of(sink, F) == []
    assert "events.jsonl cannot be read; all 6 turn(s) held" in capsys.readouterr().err


def test_a_held_session_is_reevaluated_when_its_stream_appears(home, tmp_path, monkeypatch):
    _unlink_summary(home, "none")
    path = _dir(home, F) / "events.jsonl"
    stream = path.read_bytes()
    path.unlink()
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, F, monkeypatch)
    assert _of(sink, F) == []
    path.write_bytes(stream)
    _stop(home, sink, F, monkeypatch)
    assert _numbers(sink) == [3, 4, 5, 6]


def test_a_wholly_held_session_keeps_the_problem_on_its_journal_line(home, tmp_path,
                                                                     monkeypatch):
    _unlink_summary(home, "none")
    (_dir(home, F) / "events.jsonl").unlink()
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": F, "cwd": CWD,
                           "prompt": "next", "promptId": "p1"})
    for _ in range(2):
        _stop(home, sink, F, monkeypatch)
        ctx = taghook.context("grok-cli", F, CWD)
        view = commands.run("/alr-turns 10", dataclasses.replace(ctx, records=_records(sink))).text
        assert "turn check: " in view and HELD in view and "fork" not in view.replace(
            "no fork link", "")
    assert _of(sink, F) == []


# ------------------------------------------------- hostile streams


def test_the_first_turn_started_is_the_first_in_file_order(home, tmp_path):
    """Out of order: a later line's earlier ts never lowers the bar (holding more, not less)."""
    _unlink_summary(home, "none")
    lines = [json.loads(x) for x in (_dir(home, F) / "events.jsonl").read_text().splitlines()]
    first = {"ts": "2030-01-01T10:00:45.000Z", "type": "turn_started"}  # after turn 3 ended
    _events(home, F, [first] + lines)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _numbers(sink) == [4, 5, 6]


def test_a_first_turn_started_after_every_end_holds_every_turn(home, tmp_path, capsys):
    _unlink_summary(home, "none")
    _events(home, F, [{"ts": "2031-01-01T00:00:00Z", "type": "turn_started"}])
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _of(sink, F) == []
    assert "6 turn(s) ending at or before the session's first turn_started held" in \
        capsys.readouterr().err


@pytest.mark.parametrize("junk", [
    b"\xff\xfe not utf-8\n",
    b'{"ts": "2030-01-01T10:00:00Z", "type": "turn_' + b"x" * (2 << 20) + b'"}\n',
    b"\n",
], ids=["invalid-utf8", "huge-line", "blank"])
def test_a_line_that_cannot_be_read_is_passed_over(home, tmp_path, junk):
    _unlink_summary(home, "none")
    path = _dir(home, F) / "events.jsonl"
    stream = path.read_bytes()
    path.write_bytes(junk + stream)
    first, why = grok_tui._first_turn_start(_dir(home, F))
    assert first == grok_tui._instant_ns("2030-01-01T10:00:35.000Z") and why == ""


@pytest.mark.parametrize("how", ["none", "linked"])
def test_an_invalid_utf8_stream_books_nothing_and_never_raises(home, tmp_path, monkeypatch,
                                                               capsys, how):
    """The timing reader refuses the whole stream: nothing of the session is booked, and the
    note says so plainly (every entry held), not as a generic emit failure."""
    if how == "none":
        _unlink_summary(home, "none")
    path = _dir(home, F) / "events.jsonl"
    path.write_bytes(b"\xff\n" + path.read_bytes())
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, F, monkeypatch)
    err = capsys.readouterr().err
    _backfill(home, sink)
    err += capsys.readouterr().err
    assert _of(sink, F) == []
    assert err.count(f"session {F}: events.jsonl unreadable; 6 turn(s) held") == 2
    assert "emit failed" not in err and "possible fork copy" not in err
    assert "\xff" not in err and "codec" not in err


def test_a_turn_whose_end_is_readable_but_not_exact_is_held(home, tmp_path):
    """An endedAt the record reader accepts but the guard cannot place to the nanosecond."""
    _unlink_summary(home, "none")
    path = _dir(home, F) / "usage.json"
    doc = json.loads(path.read_text())
    doc["turns"][2]["endedAt"] = "2030-01-01T10:00:40." + "Z"
    path.write_text(json.dumps(doc))
    assert grok_tui._instant(doc["turns"][2]["endedAt"]) is not None
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _numbers(sink) == [4, 5, 6]


def test_problem_text_never_carries_a_raw_hidden_character(tmp_path, capsys):
    # On Windows a directory name holds no ESC: the 8-bit CSI (U+009B) stands for it.
    escape = pick(chr(0x1B), chr(0x9B))
    sid = "01f00000" + chr(0x202E) + escape + "-x"
    src = _dir(FORK_HOME, F)
    dest = tmp_path / "grok-home" / "sessions" / "%2Fwork" / sid
    dest.mkdir(parents=True)
    shutil.copy(src / "usage.json", dest / "usage.json")
    sink = tmp_path / "records.jsonl"
    _backfill(tmp_path / "grok-home", sink)
    err = capsys.readouterr().err
    assert HELD in err
    assert chr(0x202E) not in err and escape not in err


# ------------------------------------------------- with a fork link


UNREAD = "possible fork copy: the fork's parent cannot be read"


def _set_forked_at(home: Path, value: str) -> None:
    path = _dir(home, F) / "summary.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["forked_at"] = value
    path.write_text(json.dumps(doc), encoding="utf-8")


def _break_parent(home: Path, tmp_path: Path, how: str) -> None:
    if how == "missing":
        shutil.rmtree(_dir(home, P))
    elif how == "bad-usage":
        (_dir(home, P) / "usage.json").write_bytes(b"{not json")
    else:  # reached through a link to outside the store
        outside = tmp_path / "elsewhere" / P
        shutil.move(str(_dir(home, P)), str(outside))
        try:
            _dir(home, P).symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("no symlinks here")


@pytest.mark.parametrize("forked_at", ["1970-01-01T00:00:00Z", None], ids=["1970", "as-written"])
@pytest.mark.parametrize("how", ["missing", "bad-usage", "outside"])
def test_an_unreadable_parent_never_lets_a_turn_before_the_first_event_book(
        home, tmp_path, capsys, how, forked_at):
    """A far-past forked_at would place the copies after the fork; the first event does not."""
    if forked_at:
        _set_forked_at(home, forked_at)
    _break_parent(home, tmp_path, how)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert _numbers(sink) == [3, 4, 5, 6]
    assert _ticks(_of(sink, F)) == F_OWN_TICKS  # with P booked: 250M + 360M, never 860M
    if forked_at:
        assert f"{UNREAD}; 2 turn(s) ending at or before the session's first turn_started" in err
    assert all("fork check: " in r["x_grok_pairing"] for r in _of(sink, F))


def test_a_far_past_forked_at_with_the_parent_not_in_the_store_books_no_copy(
        home, tmp_path, monkeypatch, capsys):
    """The parent was booked elsewhere (its own Stop), then left the store."""
    _set_forked_at(home, "1970-01-01T00:00:00Z")
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, P, monkeypatch)
    _break_parent(home, tmp_path, "missing")
    _stop(home, sink, F, monkeypatch)
    _backfill(home, sink)
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS  # not P_TICKS + F_OWN + COPIES
    assert "the parent session is not in the session store" in capsys.readouterr().err


def test_an_unreadable_parent_and_no_first_event_holds_every_turn(home, tmp_path, capsys):
    _set_forked_at(home, "1970-01-01T00:00:00Z")
    _break_parent(home, tmp_path, "missing")
    (_dir(home, F) / "events.jsonl").unlink()
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _of(sink, F) == []
    assert f"{UNREAD} and events.jsonl is missing; all 6 turn(s) held" in capsys.readouterr().err


def test_a_confirmed_link_still_never_books_a_turn_before_the_first_event(home, tmp_path,
                                                                           capsys):
    """forked_at far in the past and turn 2 no exact copy (its cost differs): the parent check
    passes it as the fork's own, the first event does not."""
    _set_forked_at(home, "1970-01-01T00:00:00Z")
    path = _dir(home, F) / "usage.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["turns"][1]["costUsdTicks"] += 1
    path.write_text(json.dumps(doc), encoding="utf-8")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert _numbers(sink) == [3, 4, 5, 6]
    assert ("1 turn(s) ending at or before the session's first turn_started are not the "
            "fork's own; held") in err


def test_a_confirmed_link_with_no_stream_books_as_the_fork_view_decides(home, tmp_path, capsys):
    (_dir(home, F) / "events.jsonl").unlink()
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _numbers(sink) == [3, 4, 5, 6]
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS
    assert "fork" not in capsys.readouterr().err


# ------------------------------------------------- copies an earlier pass already booked


TWICE = "a record written earlier for a copied parent turn stays and counts twice"


def _book_like_an_earlier_release(home: Path, sink: Path, monkeypatch) -> None:
    """Book F as a release with neither check did: its copies included."""
    with monkeypatch.context() as m:
        m.setattr(grok_tui, "_fork_view", lambda sess, own, turns: None)
        m.setattr(grok_tui, "_first_event_guard", lambda sess, turns, why: (turns, [], None),
                  raising=False)
        _backfill(home, sink)
    assert _numbers(sink) == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("link", ["linked", "no-summary", "unreadable-parent-1970"])
def test_a_copy_the_sink_already_holds_is_named_and_nothing_is_changed(
        home, tmp_path, monkeypatch, capsys, link):
    sink = tmp_path / "records.jsonl"
    _book_like_an_earlier_release(home, sink, monkeypatch)
    if link == "no-summary":
        _unlink_summary(home, "none")
    elif link == "unreadable-parent-1970":
        _set_forked_at(home, "1970-01-01T00:00:00Z")
        (_dir(home, P) / "usage.json").write_bytes(b"{not json")
    before = sink.read_bytes()
    capsys.readouterr()
    _stop(home, sink, F, monkeypatch)
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert sink.read_bytes() == before  # nothing deleted, nothing changed, nothing added
    assert err.count(f"{TWICE}: session {F} turn(s) 1, 2") == 2  # Stop and backfill


def test_no_earlier_copy_raises_nothing(home, tmp_path, monkeypatch, capsys):
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    _stop(home, sink, F, monkeypatch)
    _backfill(home, sink)
    assert TWICE not in capsys.readouterr().err


def test_a_turn_held_only_for_want_of_a_first_event_is_not_called_a_copy(
        home, tmp_path, monkeypatch, capsys):
    sink = tmp_path / "records.jsonl"
    _book_like_an_earlier_release(home, sink, monkeypatch)
    _unlink_summary(home, "none")
    (_dir(home, F) / "events.jsonl").unlink()
    capsys.readouterr()
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert "all 6 turn(s) held" in err and TWICE not in err


@needs_real_captures
def test_a_held_1050_turn_an_earlier_release_booked_is_named(real_home, tmp_path, capsys):
    sink = tmp_path / "real.jsonl"
    _backfill(real_home, sink)
    _real_first_ts(real_home, REAL_END)
    before = sink.read_bytes()
    capsys.readouterr()
    _backfill(real_home, sink)
    assert sink.read_bytes() == before
    assert f"{TWICE}: session {REAL_SID} turn(s) 1" in capsys.readouterr().err


# ------------------------------------------------- the subagent path


def test_a_subagent_stop_never_books_a_child_turn_ending_before_its_first_event(
        home, tmp_path, monkeypatch, capsys):
    cid = "01f00000-0000-7000-8000-0000000000c3"
    d = _dir(home, cid)
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"session_kind": "subagent"}))
    (d / "usage.json").write_text(json.dumps({"session": {}, "turns": [{
        "turnNumber": 1, "endedAt": "2030-01-01T10:00:19.000Z", "modelCalls": 1,
        "inputTokens": 10, "outputTokens": 1, "totalTokens": 11, "costUsdTicks": 7_000_000}]}))
    _events(home, cid, [{"ts": "2030-01-01T10:00:19.000Z", "type": "turn_started"}])
    meta = _dir(home, P) / "subagents" / cid
    meta.mkdir(parents=True)
    (meta / "meta.json").write_text(json.dumps({
        "child_session_id": cid, "started_at": "2030-01-01T10:00:16.000Z",
        "status": "completed"}))
    sink = tmp_path / "records.jsonl"
    _hook(home, sink, {"hook_event_name": "SubagentStop", "session_id": P, "subagentId": cid,
                       "cwd": CWD}, monkeypatch)
    assert _records(sink) == []
    assert f"session {cid}: 1 {BOUNDARY} {WHY}" in capsys.readouterr().err


def test_a_held_child_turn_is_noted_on_the_journal_line_of_the_turn_that_spawned_it(
        home, tmp_path, monkeypatch, capsys):
    cid = "01f00000-0000-7000-8000-0000000000c4"
    d = _dir(home, cid)
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"session_kind": "subagent"}))
    (d / "usage.json").write_text(json.dumps({"session": {}, "turns": [{
        "turnNumber": 1, "endedAt": "2030-01-01T10:00:19.000Z", "modelCalls": 1,
        "inputTokens": 10, "outputTokens": 1, "totalTokens": 11, "costUsdTicks": 7_000_000}]}))
    _events(home, cid, [{"ts": "2030-01-01T10:00:19.000Z", "type": "turn_started"}])
    meta = _dir(home, P) / "subagents" / cid
    meta.mkdir(parents=True)
    (meta / "meta.json").write_text(json.dumps({
        "child_session_id": cid, "started_at": "2030-01-01T10:00:16.000Z",
        "status": "completed"}))
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    for prompt in ("p1", "p2"):  # the journal holds P's two turns
        taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": P,
                               "cwd": CWD, "prompt": prompt, "promptId": prompt})
    event = {"hook_event_name": "SubagentStop", "session_id": P, "subagentId": cid, "cwd": CWD}
    for _ in range(2):  # written once, however many passes
        _hook(home, sink, event, monkeypatch)
    assert _records(sink) == []  # the child's held turn books nothing
    assert f"session {cid}: 1 {BOUNDARY} {WHY}" in capsys.readouterr().err
    note = f"subagent {cid}: 1 {BOUNDARY} {WHY}"
    ctx = taghook.context("grok-cli", P, CWD)
    assert commands.journal_line(ctx, 2)["pairing"] == note  # the turn it was spawned in
    assert "pairing" not in commands.journal_line(ctx, 1)
    assert sum(1 for x in ctx.store().turns() if x.get("pairing") == note) == 1


def test_a_child_with_an_unreadable_stream_is_noted_on_the_turn_that_spawned_it(
        home, tmp_path, monkeypatch, capsys):
    cid = "01f00000-0000-7000-8000-0000000000c5"
    d = _dir(home, cid)
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"session_kind": "subagent"}))
    (d / "usage.json").write_text(json.dumps({"session": {}, "turns": [{
        "turnNumber": 1, "endedAt": "2030-01-01T10:00:19.000Z", "modelCalls": 1,
        "inputTokens": 10, "outputTokens": 1, "totalTokens": 11, "costUsdTicks": 7_000_000}]}))
    _events(home, cid, [b"\xff\n", {"ts": "2030-01-01T10:00:17.000Z", "type": "turn_started"}])
    meta = _dir(home, P) / "subagents" / cid
    meta.mkdir(parents=True)
    (meta / "meta.json").write_text(json.dumps({
        "child_session_id": cid, "started_at": "2030-01-01T10:00:16.000Z",
        "status": "completed"}))
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    for prompt in ("p1", "p2"):  # the journal holds P's two turns
        taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": P,
                               "cwd": CWD, "prompt": prompt, "promptId": prompt})
    event = {"hook_event_name": "SubagentStop", "session_id": P, "subagentId": cid, "cwd": CWD}
    for _ in range(2):  # written once, however many passes
        _hook(home, sink, event, monkeypatch)
    assert _records(sink) == []  # nothing of the child is booked
    held = "events.jsonl unreadable; 1 turn(s) held"
    assert capsys.readouterr().err.count(f"session {cid}: {held}") == 2
    note = f"subagent {cid}: {held}"
    ctx = taghook.context("grok-cli", P, CWD)
    assert commands.journal_line(ctx, 2)["pairing"] == note  # the turn it was spawned in
    assert "pairing" not in commands.journal_line(ctx, 1)
    assert sum(1 for x in ctx.store().turns() if x.get("pairing") == note) == 1


# ------------------------------------------------- the boundary, on a 1.0.50 session


REAL_SID = "01a13077-b7a6-7582-91e6-8d92c182cc0c"
REAL_END = "2026-10-12T14:18:03.033948969+00:00"  # its first usage.json turn's endedAt


@pytest.fixture
def real_home(tmp_path) -> Path:
    dest = tmp_path / "real-home"
    shutil.copytree(REAL / "grok-home", dest)
    return dest


def _real_first_ts(home: Path, ts: str) -> None:
    path = home / "sessions" / "%2Fcapture%2Fcwd" / REAL_SID / "events.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    assert first["type"] == "turn_started" and first["turn_number"] == 0
    first["ts"] = ts
    path.write_text("\n".join([json.dumps(first)] + lines[1:]) + "\n", encoding="utf-8")


def _real_numbers(home: Path, tmp_path: Path) -> tuple[list[int], str, list[dict]]:
    sink = tmp_path / "real.jsonl"
    _backfill(home, sink)
    own = [r for r in _records(sink) if r["request_id"].startswith(REAL_SID + ":t")]
    return [r["x_grok_turn_number"] for r in own], sink.read_text(encoding="utf-8"), own


@needs_real_captures
def test_the_real_captures_hold_nothing():
    for sess in sorted(REAL.glob("**/sessions/*/*")):
        if (sess / "usage.json").is_file():
            turns = json.loads((sess / "usage.json").read_text())["turns"]
            kept, held, problem = grok_tui._first_event_guard(sess, turns, "x")
            assert held == [] and problem is None and kept == turns, sess.name


@pytest.mark.parametrize("ts", [
    REAL_END,
    "2026-10-12T14:18:03.033948969Z",
    "2026-10-12T14:18:03.033948969000Z",
    "2026-10-12T15:18:03.033948969+01:00",
], ids=["same-text", "z", "more-digits", "offset"])
@needs_real_captures
def test_a_turn_ending_exactly_at_the_first_turn_started_is_held(real_home, tmp_path, capsys,
                                                                 ts):
    assert grok_tui._instant_ns(ts) == grok_tui._instant_ns(REAL_END)
    _real_first_ts(real_home, ts)
    numbers, _, _ = _real_numbers(real_home, tmp_path)
    assert numbers == [2, 3, 4]
    assert f"session {REAL_SID}: 1 {BOUNDARY} {WHY}" in capsys.readouterr().err


@pytest.mark.parametrize("ts", ["2026-10-12T14:18:03.032948969Z",
                                "2026-10-12T14:18:03.033948968+00:00"],
                         ids=["one-ms-earlier", "one-ns-earlier"])
@needs_real_captures
def test_a_turn_ending_just_after_the_first_turn_started_books(real_home, tmp_path, capsys, ts):
    _real_first_ts(real_home, ts)
    numbers, _, own = _real_numbers(real_home, tmp_path)
    assert numbers == [1, 2, 3, 4]
    assert not any("x_grok_pairing" in r for r in own)
    assert "possible fork copy" not in capsys.readouterr().err
