"""Grok TUI: a fork books only its own turns (its usage.json copies its parent's).

Pinned with ``fixtures/grok-tui/fork-rewind/``, a synthetic metadata fixture in the shape Grok
Build 1.0.70 writes: a parent P of two turns, and a fork F whose ``usage.json`` begins with P's
two turns byte-equal, then F's own four (one of them rewound: a rewind appends). Every case
copies the fixture into ``tmp_path`` and changes only what it attacks.
"""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import sys
from pathlib import Path

import pytest

from alr_emit import commands, taghook
from alr_emit.adapters import grok_tui

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "grok-tui" / "fork-rewind" / "grok-home"
CWD = "/work"
P = "01f00000-0000-7000-8000-00000000000a"
F = "01f00000-0000-7000-8000-00000000000b"
P_TICKS = 250_000_000
F_OWN_TICKS = 360_000_000  # turns 3..6 of F
TICKS = 10**10


@pytest.fixture
def home(tmp_path) -> Path:
    dest = tmp_path / "grok-home"
    shutil.copytree(FIXTURE, dest)
    return dest


def _dir(home: Path, sid: str) -> Path:
    return home / "sessions" / "%2Fwork" / sid


def _edit(home: Path, sid: str, name: str, change) -> None:
    path = _dir(home, sid) / name
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _summary(home: Path, **fields) -> None:
    def change(doc):
        for key, value in fields.items():
            if value is _DROP:
                doc.pop(key, None)
            else:
                doc[key] = value
    _edit(home, F, "summary.json", change)


_DROP = object()


def _backfill(home: Path, sink: Path) -> None:
    assert grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]) == 0


def _stop(home: Path, sink: Path, sid: str, monkeypatch) -> None:
    event = {"hook_event_name": "Stop", "session_id": sid, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _records(sink: Path) -> list[dict]:
    if not sink.exists():
        return []
    return [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]


def _of(sink: Path, sid: str) -> list[dict]:
    return [r for r in _records(sink) if r["session_id"] == sid]


def _ticks(records: list[dict]) -> int:
    return round(sum(r["cost_usd"] or 0 for r in records) * TICKS)


def _own_numbers(sink: Path) -> list[int]:
    return [r["x_grok_turn_number"] for r in _of(sink, F)]


# --------------------------------------------------------------- (a) the totals


def test_the_fixture_is_the_double_count_shape():
    """F's own usage.json total already contains P's: P + F as Grok reports them counts P twice."""
    p = json.loads((_dir(FIXTURE, P) / "usage.json").read_text())
    f = json.loads((_dir(FIXTURE, F) / "usage.json").read_text())
    assert p["session"]["costUsdTicks"] == P_TICKS
    assert f["session"]["costUsdTicks"] == P_TICKS + F_OWN_TICKS
    assert f["turns"][:2] == p["turns"]  # byte-equal copies


def test_parent_plus_fork_books_the_parents_turns_and_the_forks_own_only(home, tmp_path, capsys):
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _ticks(_of(sink, P)) == P_TICKS
    assert _ticks(_of(sink, F)) == F_OWN_TICKS
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS  # = F's usage.json total, once
    assert _own_numbers(sink) == [3, 4, 5, 6]  # the rewound turn 5 stays booked
    assert [r["turn_index"] for r in _of(sink, F)] == [1, 2, 3, 4]
    assert not any("x_grok_pairing" in r for r in _records(sink))
    assert "fork" not in capsys.readouterr().err


def test_the_hook_path_books_the_same_as_backfill(home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, P, monkeypatch)
    _stop(home, sink, F, monkeypatch)
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS
    assert _own_numbers(sink) == [3, 4, 5, 6]


def test_a_fork_booked_before_its_parent_still_books_only_its_own(home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, F, monkeypatch)
    assert _ticks(_records(sink)) == F_OWN_TICKS
    _stop(home, sink, P, monkeypatch)
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS


# --------------------------------------------------------------- a rewind appends


def test_a_rewind_appends_so_the_rewound_and_the_new_turn_are_both_booked_with_timing(
        home, tmp_path, monkeypatch, capsys):
    """F's turn 5 was rewound and turn 6 replaced it; events.jsonl reuses turn_number 4 for
    both spans. Both turns are booked once, each paired with its own span by end time, and
    no 'no usage.json entry' note is printed (nothing was removed)."""
    sink = tmp_path / "records.jsonl"
    _stop(home, sink, F, monkeypatch)
    _stop(home, sink, F, monkeypatch)
    by_number = {r["x_grok_turn_number"]: r for r in _of(sink, F)}
    assert by_number[5]["cost_usd"] == 60_000_000 / TICKS
    assert by_number[6]["cost_usd"] == 80_000_000 / TICKS
    assert by_number[5]["started_at"].startswith("2030-01-01T10:00:55")
    assert by_number[6]["started_at"].startswith("2030-01-01T10:01:25")
    assert by_number[5]["request_id"] != by_number[6]["request_id"]
    assert len(_of(sink, F)) == 4
    assert "no usage.json entry" not in capsys.readouterr().err


# --------------------------------------------------------------- (b) fail closed


def _assert_failed_closed(sink: Path, err: str, *, own_booked: bool = True) -> None:
    assert not [r for r in _of(sink, F) if r["x_grok_turn_number"] in (1, 2)]
    assert _ticks(_of(sink, P)) == P_TICKS
    if own_booked:
        assert _own_numbers(sink) == [3, 4, 5, 6]
        assert all(r["x_grok_pairing"].startswith("fork check: ") for r in _of(sink, F))
    else:
        assert _of(sink, F) == []
    assert f"fork session {F}: " in err


@pytest.mark.parametrize("value", [
    _DROP, None, 5, ["x"], "", ".", "..", "../" + P, "/etc", "a\\b", F, "  " + P,
    P + chr(0), P + chr(0x1B), chr(0x202E) + P, P + chr(0x2028), "x" * 300,
], ids=["missing", "null", "int", "list", "empty", "dot", "dotdot", "escape", "absolute",
        "backslash", "itself", "padded", "nul", "escape-char", "bidi", "line-sep", "long"])
def test_a_missing_or_malformed_parent_link_books_no_pre_fork_turn(home, tmp_path, capsys, value):
    _summary(home, parent_session_id=value)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    _assert_failed_closed(sink, capsys.readouterr().err)


def test_a_lone_surrogate_parent_id_fails_closed_and_prints_nothing_raw(home, tmp_path, capsys):
    path = _dir(home, F) / "summary.json"
    text = path.read_text(encoding="utf-8").replace(f'"parent_session_id": "{P}"',
                                                    '"parent_session_id": "' + "\\" + 'ud800"')
    path.write_text(text, encoding="utf-8")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    _assert_failed_closed(sink, err)
    assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in err)


def test_a_parent_not_in_the_store_books_no_pre_fork_turn(home, tmp_path, capsys):
    shutil.rmtree(_dir(home, P))
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert not [r for r in _of(sink, F) if r["x_grok_turn_number"] in (1, 2)]
    assert _own_numbers(sink) == [3, 4, 5, 6]
    assert "not in the session store" in err


@pytest.mark.parametrize("content", [b"", b"{not json", b"[1, 2]", b'{"turns": 5}',
                                     b"\xff\xfe{}"], ids=["empty", "bad-json", "list",
                                                         "turns-not-list", "bad-utf8"])
def test_an_unreadable_parent_usage_books_no_pre_fork_turn(home, tmp_path, capsys, content):
    (_dir(home, P) / "usage.json").write_bytes(content)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert not [r for r in _of(sink, F) if r["x_grok_turn_number"] in (1, 2)]
    assert _own_numbers(sink) == [3, 4, 5, 6]
    assert "the parent's usage.json cannot be read" in err
    assert f"fork session {F}: " in err


def test_a_parent_reached_through_a_link_outside_the_store_is_refused(home, tmp_path, capsys):
    outside = tmp_path / "elsewhere" / P
    shutil.move(str(_dir(home, P)), str(outside))
    try:
        _dir(home, P).symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert not [r for r in _of(sink, F) if r["x_grok_turn_number"] in (1, 2)]
    assert "outside the session store" in err


@pytest.mark.parametrize("value", [_DROP, None, 17, "", "yesterday", "2030-01-01T10:00:25.Z",
                                   "2030-13-01T10:00:00Z",
                                   "".join(chr(0xFF10 + int(d)) for d in "2030") + "-01-01T10:00:25Z"],
                         ids=["missing", "null", "int", "empty", "words", "no-digits",
                              "bad-month", "wide-digits"])
def test_no_usable_forked_at_books_nothing_of_the_fork(home, tmp_path, capsys, value):
    _summary(home, forked_at=value)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    _assert_failed_closed(sink, err, own_booked=False)
    assert "forked_at is missing or malformed" in err


@pytest.mark.parametrize("content", [b"{oops", b"\xff\xfe\x00{", b"[]", b'{"session_kind": 7}',
                                     b'{"session_kind": ["fork"]}'],
                         ids=["bad-json", "bad-utf8", "not-object", "kind-int", "kind-list"])
def test_a_summary_the_fork_check_cannot_read_books_nothing(home, tmp_path, capsys, content):
    (_dir(home, F) / "summary.json").write_bytes(content)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    _assert_failed_closed(sink, capsys.readouterr().err, own_booked=False)


def test_a_link_without_the_fork_kind_is_still_checked(home, tmp_path):
    _summary(home, session_kind=_DROP)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS


def test_a_session_with_no_summary_is_not_a_fork(home, tmp_path):
    (_dir(home, P) / "summary.json").unlink()
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _ticks(_of(sink, P)) == P_TICKS


def test_a_held_fork_keeps_the_problem_on_its_journal_line(home, tmp_path, monkeypatch):
    """With nothing of the session booked, the problem is kept where /alr-turns shows it."""
    _summary(home, forked_at=_DROP)
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": F, "cwd": CWD,
                           "prompt": "next", "promptId": "p1"})
    _stop(home, sink, F, monkeypatch)
    assert _of(sink, F) == []
    ctx = taghook.context("grok-cli", F, CWD)
    view = commands.run("/alr-turns 10", dataclasses.replace(ctx, records=_records(sink))).text
    assert "fork check: forked_at is missing or malformed" in view


# --------------------------------------------------------------- (c) at or before


def test_a_turn_ending_exactly_at_forked_at_is_the_parents(home, tmp_path, capsys):
    """A ``forked_at`` of the very nanosecond F's turn 3 ends makes that turn
    pre-fork (never booked; it matches none of P's turns, so that is a problem)."""
    _summary(home, forked_at="2030-01-01T10:00:40.400000003+00:00")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _own_numbers(sink) == [4, 5, 6]
    assert "1 turn(s) ending at or before forked_at do not match" in capsys.readouterr().err


def test_a_turn_ending_one_nanosecond_after_forked_at_is_the_forks(home, tmp_path, capsys):
    _summary(home, forked_at="2030-01-01T10:00:40.400000002+00:00")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _own_numbers(sink) == [3, 4, 5, 6]
    assert "fork" not in capsys.readouterr().err


def test_instants_compare_to_the_nanosecond():
    assert grok_tui._instant_ns("2030-01-01T10:00:40.400000003+00:00") - \
        grok_tui._instant_ns("2030-01-01T10:00:40.400000002Z") == 1
    assert grok_tui._instant_ns("2030-01-01T11:00:40.4+01:00") == \
        grok_tui._instant_ns("2030-01-01T10:00:40.400Z")
    for bad in (None, 5, "", "x", "2030-01-01T10:00:40.Z", chr(0xD800)):
        assert grok_tui._instant_ns(bad) is None


# --------------------------------------------------------------- (d) the confirming match


@pytest.mark.parametrize("field,value", [("costUsdTicks", 50_000_001), ("costUsdTicks", 5.0e7),
                                         ("costUsdTicks", None),
                                         ("endedAt", "2030-01-01T10:00:20.200000009+00:00")],
                         ids=["cost", "float-cost", "no-cost", "end"])
def test_a_mismatched_pre_fork_turn_is_a_problem_not_a_booking(home, tmp_path, capsys,
                                                                 field, value):
    _edit(home, F, "usage.json", lambda doc: doc["turns"][1].__setitem__(field, value))
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    err = capsys.readouterr().err
    assert _own_numbers(sink) == [3, 4, 5, 6]
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS
    assert "1 turn(s) ending at or before forked_at do not match the parent's" in err
    assert all("do not match" in r["x_grok_pairing"] for r in _of(sink, F))


def test_a_forked_at_far_in_the_past_still_never_books_a_parent_copy(home, tmp_path, capsys):
    _summary(home, forked_at="1970-01-01T00:00:00Z")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _own_numbers(sink) == [3, 4, 5, 6]
    assert _ticks(_records(sink)) == P_TICKS + F_OWN_TICKS
    assert "2 turn(s) after forked_at match the parent's" in capsys.readouterr().err


def test_a_forked_at_far_in_the_future_books_nothing_of_the_fork(home, tmp_path, capsys):
    _summary(home, forked_at="9999-12-31T23:59:59.999999999Z")
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _of(sink, F) == []
    assert "4 turn(s) ending at or before forked_at do not match" in capsys.readouterr().err


def test_a_cycle_of_forks_reads_one_parent_each_and_never_double_books(home, tmp_path, capsys):
    """P claims to be a fork of F (forked before its own turns): each is checked against the
    other's usage.json once. P's turns match F's copies, so they are held as copies: an
    under-count with a recorded problem, never a double count."""
    _edit(home, P, "summary.json", lambda d: d.update(
        session_kind="fork", parent_session_id=F, forked_at="2030-01-01T10:00:00Z"))
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    assert _ticks(_records(sink)) <= P_TICKS + F_OWN_TICKS
    assert _own_numbers(sink) == [3, 4, 5, 6]
    assert f"fork session {P}: " in capsys.readouterr().err


# --------------------------------------------------------------- (e) idempotency


def test_running_the_emitter_twice_is_idempotent(home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    first = sink.read_text(encoding="utf-8")
    _backfill(home, sink)
    _stop(home, sink, F, monkeypatch)
    _stop(home, sink, P, monkeypatch)
    assert sink.read_text(encoding="utf-8") == first


def test_a_failed_check_run_twice_is_idempotent(home, tmp_path):
    _summary(home, parent_session_id=_DROP)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    first = sink.read_text(encoding="utf-8")
    _backfill(home, sink)
    assert sink.read_text(encoding="utf-8") == first


# --------------------------------------------------------------- no bypass: subagents


def _child(home: Path, cid: str, started: str, ended: str, ticks: int) -> None:
    d = _dir(home, cid)
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"session_kind": "subagent"}))
    (d / "usage.json").write_text(json.dumps({"session": {}, "turns": [{
        "turnNumber": 1, "endedAt": ended, "modelCalls": 1, "inputTokens": 10,
        "outputTokens": 1, "totalTokens": 11, "costUsdTicks": ticks}]}))
    (d / "events.jsonl").write_text(json.dumps({"ts": started, "type": "turn_started"}) + "\n")
    meta = _dir(home, F) / "subagents" / cid
    meta.mkdir(parents=True)
    (meta / "meta.json").write_text(json.dumps({"child_session_id": cid, "started_at": started,
                                                "status": "completed"}))


def test_a_subagent_registered_under_a_fork_is_the_forks_only_if_it_started_after(
        home, tmp_path):
    old = "01f00000-0000-7000-8000-0000000000c1"
    new = "01f00000-0000-7000-8000-0000000000c2"
    _child(home, old, "2030-01-01T10:00:16.000Z", "2030-01-01T10:00:19.000Z", 7_000_000)
    _child(home, new, "2030-01-01T10:00:46.000Z", "2030-01-01T10:00:49.000Z", 9_000_000)
    sink = tmp_path / "records.jsonl"
    _backfill(home, sink)
    subs = [r["request_id"] for r in _of(sink, F) if ":sub:" in r["request_id"]]
    assert subs == [f"{F}:sub:{new}:t0001"]


def test_a_subagent_stop_never_books_a_pre_fork_child_through_the_fork(home, tmp_path,
                                                                         monkeypatch):
    old = "01f00000-0000-7000-8000-0000000000c1"
    _child(home, old, "2030-01-01T10:00:16.000Z", "2030-01-01T10:00:19.000Z", 7_000_000)
    sink = tmp_path / "records.jsonl"
    event = {"hook_event_name": "SubagentStop", "session_id": F, "subagentId": old, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0
    assert _records(sink) == []


# --------------------------------------------------------------- display


def test_problem_text_is_cleaned_for_display():
    hostile = "a" + "".join(chr(c) for c in (0x1B, 0x07, 0x0A, 0x9B, 0x202E, 0x2066, 0x200F,
                                             0x2028, 0xFEFF, 0xD800, 0x061C)) + "b"
    shown = grok_tui._shown(hostile)
    assert shown == "a" + "?" * 11 + "b"
    assert grok_tui._shown("x" * 500).endswith("...") and len(grok_tui._shown("x" * 500)) == 83
