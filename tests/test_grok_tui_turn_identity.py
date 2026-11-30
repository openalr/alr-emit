"""Grok TUI: a turn record's identity is Grok's own turn number, never our numbering.

A root turn's ``request_id`` is ``<session>:t<turnNumber>`` (Grok's ``usage.json`` number, as
the records written before real-turn numbering already are). Whether a turn is already
recorded is decided by (session, Grok turn number, end instant) against the record file, and
a recorded turn keeps its record's ``request_id`` and ``turn_index``. The real-turn
``turn_index`` is counted from Grok's own entries in order, anchored on the record file:
neither the session state nor the tag hook's journal can move it. Hand-built sessions:
synthetic ids, no real capture.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from alr_emit import taghook
from alr_emit.adapters import grok_tui
from alr_emit.sink import JsonlSink

SID = "77777777-aaaa-7000-8000-000000000001"
CWD = "/work"
CWD_DIR = "%2Fwork"
USD = 10**10  # costUsdTicks per USD
GROK_SPACE = "grok-turn-number"


def _ts(seconds: float) -> str:
    whole = int(seconds)
    return f"2026-10-20T10:{whole // 60:02d}:{whole % 60:02d}.{int((seconds - whole) * 1000):03d}Z"


class Session:
    """A Grok session directory grown one submit at a time, as Grok writes it."""

    def __init__(self, home: Path) -> None:
        self.dir = home / "sessions" / CWD_DIR / SID
        self.dir.mkdir(parents=True, exist_ok=True)
        self.turns: list[dict] = []
        self.events: list[dict] = []
        (self.dir / "summary.json").write_text(json.dumps({"session_kind": "primary"}))
        self.write()

    def write(self) -> None:
        (self.dir / "usage.json").write_text(json.dumps({"session": {}, "turns": self.turns}))
        (self.dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.events))

    def add(self, usd: float | None, number: int | None = None, at: float | None = None) -> None:
        """One submit: a real turn costing ``usd``, or (None) a prompt a hook blocked."""
        i = len(self.events) // 2
        start = 10 * i + 1 if at is None else at
        end = start + 4
        turn = {"turnNumber": len(self.turns) + 1 if number is None else number,
                "endedAt": _ts(end), "modelCalls": 0, "inputTokens": 0, "outputTokens": 0,
                "cachedReadTokens": 0, "totalTokens": 0}
        ended = {"ts": _ts(end), "type": "turn_ended", "outcome": "completed"}
        if usd is None:
            ended.update(outcome="cancelled", cancellation_category="hook_denied")
        else:
            turn.update(modelCalls=1, inputTokens=100, outputTokens=10, totalTokens=110,
                        costUsdTicks=round(usd * USD), primaryModelId="grok-test")
        self.turns.append(turn)
        self.events += [{"ts": _ts(start), "type": "turn_started"}, ended]
        self.write()


def _submit(prompt: str, pid: str) -> str | None:
    return taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": SID,
                                  "cwd": CWD, "prompt": prompt, "promptId": pid})


def _stop(home: Path, sink: Path, monkeypatch) -> None:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _backfill(home: Path, sink: Path) -> None:
    assert grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]) == 0


def _lines(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def _total(sink: Path) -> float:
    """The resolved total (openalr SPEC 4): every record no other record supersedes."""
    lines = _lines(sink)
    superseded = {x["supersedes"] for x in lines if x.get("supersedes")}
    return round(sum(x["cost_usd"] or 0 for x in lines
                     if x["alr_id"] not in superseded
                     and x.get("parent_inclusion") != "included_in_parent"), 6)


def _ids(sink: Path) -> list[tuple[str, int, int]]:
    return [(x["request_id"][len(SID):], x["x_grok_turn_number"], x["turn_index"])
            for x in _lines(sink)]


def _lose_state(tmp_path: Path, monkeypatch, name: str) -> None:
    """The session state is gone (cleared, or the hooks now run under another state root)."""
    other = tmp_path / name
    other.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(other))
    assert not taghook.context("grok-cli", SID, CWD).store().state_path.exists()


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "grok-home"


def test_losing_the_state_mid_session_gives_no_recorded_turn_a_second_request_id(
        home, tmp_path, monkeypatch):
    """An eager session with a command; the state is lost mid-session while the record file
    stays readable; three more turns, each with its Stop."""
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = Session(home)
    _submit("first", "p1")
    sess.add(0.01)
    _stop(home, sink, monkeypatch)
    _submit("/alr-tag add a:1", "c1")
    sess.add(None)
    _submit("second", "p2")
    sess.add(0.02)
    _stop(home, sink, monkeypatch)

    _lose_state(tmp_path, monkeypatch, "state-after-loss")
    for prompt, usd in (("third", 0.04), ("fourth", 0.08), ("fifth", 0.16)):
        _submit(prompt, prompt)
        sess.add(usd)
        _stop(home, sink, monkeypatch)

    turns = [x["x_grok_turn_number"] for x in _lines(sink)]
    assert len(turns) == len(set(turns)) == 5  # one request id per recorded turn
    assert _total(sink) == 0.31  # $0.35 when the post-loss journal re-indexed recorded work
    assert _ids(sink) == [(":t0001", 1, 1), (":t0003", 3, 2), (":t0004", 4, 3),
                          (":t0005", 5, 4), (":t0006", 6, 5)]
    assert not [x for x in _lines(sink) if x.get("supersedes")]
    assert {x["turn_index_space"] for x in _lines(sink)} == {"eager"}

    before = sink.read_text(encoding="utf-8")
    _lose_state(tmp_path, monkeypatch, "state-gone-again")
    _backfill(home, sink)  # a stateless re-run adds nothing
    assert sink.read_text(encoding="utf-8") == before


def test_a_stateless_rerun_into_an_empty_file_reproduces_the_ids_and_indices(
        home, tmp_path, monkeypatch):
    """Identity and index come from Grok's files: a re-run with no state and no record file
    writes exactly the request ids and turn indices the hooked run wrote."""
    sink = tmp_path / "hooked.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = Session(home)
    for prompt, usd in (("one", 0.01), ("/alr-tag add a:1", None), ("two", 0.02),
                        ("/alr-tag add b:2", None), ("three", 0.04)):
        _submit(prompt, prompt)
        sess.add(usd)
        if usd is not None:
            _stop(home, sink, monkeypatch)
    hooked = _ids(sink)
    assert hooked == [(":t0001", 1, 1), (":t0003", 3, 2), (":t0005", 5, 3)]

    _lose_state(tmp_path, monkeypatch, "no-state")
    fresh = tmp_path / "fresh.jsonl"
    _backfill(home, fresh)
    assert _ids(fresh) == hooked
    assert [x["turn_index_space"] for x in _lines(fresh)] == ["eager"] * 3


def _released_emission(sess: Session, sink: Path) -> None:
    """Records as the released emitter wrote them: Grok's ``turnNumber`` as ``request_id`` and
    ``turn_index``, no ``turn_index_space``, no turn identity; the eager marker on a turn the
    tag hook journalled."""
    records = []
    for turn in sess.turns:
        record = grok_tui._turn_record(
            turn, {}, request_prefix=SID, session_id=SID, agent_id="t", harness_version=None,
            cost_basis=None, cwd=CWD)
        if record is None:
            continue
        record.pop("x_grok_turn_number", None)
        record["x_turn_index_space"] = "eager"
        records.append(record)
    out = JsonlSink(sink)
    with out.locked():
        grok_tui.emit_records(records, out, out.last_records("grok-cli"))


def test_a_sink_the_released_emitter_wrote_keeps_its_ids(home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    sess = Session(home)
    for usd in (0.01, None, 0.02):
        sess.add(usd)
    _released_emission(sess, sink)
    released = _lines(sink)
    assert [x["request_id"] for x in released] == [f"{SID}:t0001", f"{SID}:t0003"]

    _submit("go on", "p4")  # the upgraded hook: a fresh state, real-turn journal
    sess.add(0.04)
    _stop(home, sink, monkeypatch)
    _lose_state(tmp_path, monkeypatch, "no-state")
    _backfill(home, sink)

    lines = _lines(sink)
    assert lines[:2] == released  # untouched: no restatement, no second id
    assert [x["request_id"] for x in lines] == [f"{SID}:t0001", f"{SID}:t0003", f"{SID}:t0004"]
    assert lines[-1]["turn_index"] == 4 and lines[-1]["turn_index_space"] == GROK_SPACE
    assert _total(sink) == 0.07


def test_a_repeated_grok_turn_number_is_a_second_turn_not_a_restatement(
        home, tmp_path, monkeypatch):
    """Grok's turn number is not proven never to repeat within one session id (a resume, a
    /clear that keeps the id). A turn with a number the file already holds, but another end
    instant, is a different turn: it gets its own request id and supersedes nothing."""
    sink = tmp_path / "records.jsonl"
    sess = Session(home)
    sess.add(0.01)
    sess.add(0.02)
    _backfill(home, sink)
    assert [x["request_id"] for x in _lines(sink)] == [f"{SID}:t0001", f"{SID}:t0002"]

    # Grok starts the session's numbering again: its files now hold only the new turns
    sess.turns, sess.events = [], []
    sess.add(0.04, number=1, at=100)
    _backfill(home, sink)
    lines = _lines(sink)
    assert [x["request_id"] for x in lines] == [
        f"{SID}:t0001", f"{SID}:t0002", f"{SID}:t0001~20261020T100144.000000Z"]
    assert not [x for x in lines if x.get("supersedes")]
    assert _total(sink) == 0.07
    _backfill(home, sink)  # and a re-run finds it recorded
    assert len(_lines(sink)) == 3

    # the same turn (same number, same end) with new figures is restated once, as before
    sess.turns[0]["costUsdTicks"] = round(0.05 * USD)
    sess.write()
    _backfill(home, sink)
    last = _lines(sink)[-1]
    assert last["request_id"] == f"{SID}:t0001~20261020T100144.000000Z"
    assert last["supersedes"] == lines[2]["alr_id"] and last["attempt"] == 2
    assert _total(sink) == 0.08


def test_two_entries_with_one_grok_number_in_one_file_get_two_ids(home, tmp_path):
    """The collision inside one usage.json (Grok kept both after renumbering)."""
    sink = tmp_path / "records.jsonl"
    sess = Session(home)
    sess.add(0.01, number=1)
    sess.add(0.02, number=1)
    _backfill(home, sink)
    lines = _lines(sink)
    assert [x["request_id"] for x in lines] == [f"{SID}:t0001", f"{SID}:t0001~20261020T100015.000000Z"]
    assert [x["turn_index"] for x in lines] == [1, 2]
    assert not [x for x in lines if x.get("supersedes")]
    assert _total(sink) == 0.03
