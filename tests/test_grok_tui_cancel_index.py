"""Grok TUI: after a Ctrl-C cancel the next turn's record carries the index the journal
bound it to, never the cancelled one, and the cancelled turn has no record of its own.

Two reported shapes (hand-built sessions):

* Grok wrote no usage entry for the cancelled turn and booked its spend in the next turn's
  entry. The journal bound that entry's record to the next turn (n + 1), but the record took
  the cancelled index, so ``/alr-turns`` and ``alr turns`` disagreed.
* Grok closed the cancelled turn's own entry when the next prompt (a blocked command)
  arrived. That entry became a record with the cancelled index and the tags of the
  next turn.
"""

from __future__ import annotations

import io
import json

import pytest
from test_grok_tui_turn_close_and_subagents import (
    CWD,
    SID,
    _events,
    _hook,
    _records,
    _stop,
    _submit,
    _turn,
    _view,
    _write_session,
)

from alr_emit import commands, taghook
from alr_emit.session import SessionStore
from alr_emit.viewer import cli


@pytest.fixture
def home(tmp_path):
    return tmp_path / "grok-home"


@pytest.fixture
def sink(tmp_path):
    return tmp_path / "sink.jsonl"


def _command(text):
    out = taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": SID, "cwd": CWD,
        "prompt": text, "promptId": "cmd"})
    assert out is not None  # the hook answered it


def _big(number, end):
    turn = _turn(number, end)
    turn.update(inputTokens=12561, outputTokens=2142, totalTokens=14703, costUsdTicks=3 * 10**8)
    return turn


def _end(home, sink, monkeypatch):
    return _hook({"hook_event_name": "SessionEnd", "session_id": SID, "cwd": CWD},
                 home, sink, monkeypatch)


def _alr_turns(sink):
    buf = io.StringIO()
    assert cli.main(["turns", SID, "--json", "--tz", "utc", str(sink)], out=buf) == 0
    return [row["turn_index"] for row in json.loads(buf.getvalue())["turns"]]


def test_no_entry_for_the_cancelled_turn_the_next_takes_its_bound_index(home, sink, monkeypatch):
    _submit("p1")
    _submit("p2")  # cancelled with Ctrl-C: Grok writes no usage entry for it
    _submit("p3")  # what is 2 + 2? (Grok answers it and finishes the cancelled essay)
    _write_session(home, SID, [_turn(1, 5), _big(2, 30)],
                   _events((1, 5, None, None), (6, 9, "cancelled", "mid_turn_abort"),
                           (10, 30, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    recs = _records(sink)
    assert set(recs) == {f"{SID}:t0001", f"{SID}:t0002"}
    assert recs[f"{SID}:t0002"]["turn_index"] == 3  # the journal's n for it, not the cancelled 2
    bound = commands.journal_bindings(taghook.context("grok-cli", SID, CWD))
    assert bound[3] == f"{SID}:t0002" and 2 not in bound
    view = _view("/alr-turns", sink)
    assert next(line for line in view.splitlines() if line.startswith("2  ")).split()[2] \
        == "cancelled", view
    assert "not yet emitted" not in view
    assert _alr_turns(sink) == [1, 3]  # the two views agree


def test_the_cancelled_entry_closed_at_the_next_command_has_no_record(home, sink, monkeypatch):
    _submit("p1")
    _submit("p2")  # the essay, cancelled with Ctrl-C
    _command("/alr-tag add later")  # blocked by the hook; Grok closes the essay's entry here
    _submit("p3")  # the next question, with the rest of the essay
    essay = _turn(2, 16)
    essay.update(inputTokens=179, outputTokens=174, totalTokens=353, costUsdTicks=10**7)
    _write_session(home, SID, [_turn(1, 5), essay, _big(3, 30)],
                   _events((1, 5, None, None), (6, 12, "cancelled", "mid_turn_abort"),
                           (15, 16, "cancelled", "hook_denied"), (20, 30, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    recs = _records(sink)
    assert f"{SID}:t0002" not in recs  # no record of its own for the cancelled turn
    nxt = recs[f"{SID}:t0003"]
    assert nxt["turn_index"] == 3
    # Its spend is not lost: carried into the next turn's record.
    assert nxt["tokens"]["output"] == 2142 + 174
    assert nxt["cost_usd"] == pytest.approx(0.03 + 0.001)
    assert [c["turn_number"] for c in nxt["x_grok_cancelled_turns"]] == [2]
    assert nxt.get("tags") == ["later"]  # turn 3's own tags (added before it started)
    journal = commands.live_journal(SessionStore("grok-cli", SID))
    assert journal[2].get("cancelled")
    assert "not yet emitted" not in _view("/alr-turns", sink)
    assert _alr_turns(sink) == [1, 3]


def _own_figures(turn):
    """A usage.json entry's figures as the emitter writes them (xAI: output holds reasoning)."""
    from alr_emit.adapters.grok_tui import _tokens

    return _tokens(turn), turn["costUsdTicks"] / 10**10, turn["modelCalls"]


def test_the_next_turns_own_figures_stay_separable(home, sink, monkeypatch):
    """The carried record's totals are conserved, and every carried turn is listed with its
    own figures, so the record less the listed figures is the next turn's own, field by field
    and exactly (the record is the own figure plus each carried one, added in that order)."""
    _submit("p1")
    _submit("p2")
    _command("/alr-tag add later")
    _submit("p3")
    essay = _turn(2, 16)
    essay.update(inputTokens=179, outputTokens=174, reasoningTokens=40, cachedReadTokens=19,
                 totalTokens=353, costUsdTicks=10**7, modelCalls=2)
    nxt_entry = _big(3, 30)
    nxt_entry.update(reasoningTokens=85)
    _write_session(home, SID, [_turn(1, 5), essay, nxt_entry],
                   _events((1, 5, None, None), (6, 12, "cancelled", "mid_turn_abort"),
                           (15, 16, "cancelled", "hook_denied"), (20, 30, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    rec = _records(sink)[f"{SID}:t0003"]
    own_tokens, own_cost, own_calls = _own_figures(nxt_entry)
    (listed,) = rec["x_grok_cancelled_turns"]
    cancelled_tokens, cancelled_cost, cancelled_calls = _own_figures(essay)
    assert listed == {"turn_number": 2, "tokens": cancelled_tokens, "cost_usd": cancelled_cost,
                      "llm_calls": cancelled_calls}
    for key in set(rec["tokens"]) | set(own_tokens) | set(listed["tokens"]):
        assert rec["tokens"].get(key, 0) == own_tokens.get(key, 0) + listed["tokens"].get(key, 0), key
    assert rec["cost_usd"] == own_cost + listed["cost_usd"]
    assert rec["llm_calls"] == own_calls + listed["llm_calls"]
    # and the inverse a reader takes: the record less the listed turns is the turn's own
    assert {k: v - listed["tokens"].get(k, 0) for k, v in rec["tokens"].items()
            if v - listed["tokens"].get(k, 0)} == own_tokens
    jsonschema = pytest.importorskip("jsonschema")
    from pathlib import Path

    schema = json.loads((Path(__file__).resolve().parents[1] / "spec" / "schema"
                         / "alr-0.1.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(rec)


def test_the_no_entry_shape_lists_nothing_to_separate(home, sink, monkeypatch):
    """Grok merged the cancelled turn's spend into the next entry itself: there is no
    separate entry, so nothing is listed and the record is that entry, exactly."""
    _submit("p1")
    _submit("p2")
    _submit("p3")
    entry = _big(2, 30)
    _write_session(home, SID, [_turn(1, 5), entry],
                   _events((1, 5, None, None), (6, 9, "cancelled", "mid_turn_abort"),
                           (10, 30, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    rec = _records(sink)[f"{SID}:t0002"]
    assert "x_grok_cancelled_turns" not in rec
    tokens, cost, calls = _own_figures(entry)
    assert (rec["tokens"], rec["cost_usd"], rec["llm_calls"]) == (tokens, cost, calls)


ABSENT = object()


def _with_ticks(turn, ticks):
    if ticks is ABSENT:
        turn.pop("costUsdTicks", None)
    else:
        turn["costUsdTicks"] = ticks
    return turn


# (the next turn's own costUsdTicks, the carried turn's) -> (cost_usd, cost_is_partial,
# pricing_source). 0 is unreported, as an absent figure is.
COST_SHAPES = {
    "both-known": (3 * 10**8, 10**7, 0.03 + 0.001, False, "harness_reported"),
    "own-absent": (ABSENT, 10**7, 0.001, True, "harness_reported"),
    "own-zero": (0, 10**7, 0.001, True, "harness_reported"),
    "carried-absent": (3 * 10**8, ABSENT, 0.03, True, "harness_reported"),
    "carried-zero": (3 * 10**8, 0, 0.03, True, "harness_reported"),
    "both-unknown": (ABSENT, ABSENT, None, False, "unknown"),
}


@pytest.mark.parametrize("shape", sorted(COST_SHAPES))
def test_a_carried_cost_is_complete_or_marked_partial(home, sink, monkeypatch, shape):
    """A record whose figure has an unknown part (the turn's own cost, or a carried one) is
    never a complete figure: it is cost_is_partial (a lower bound), and with every part
    unknown the cost stays null. The next turn holds 12,561 / 2,227 tokens, as reported."""
    own_ticks, carried_ticks, cost, partial, source = COST_SHAPES[shape]
    _submit("p1")
    _submit("p2")
    _command("/alr-tag add later")
    _submit("p3")
    essay = _turn(2, 16)
    essay.update(inputTokens=179, outputTokens=174, totalTokens=353)
    nxt_entry = _big(3, 30)
    nxt_entry.update(reasoningTokens=85)
    _write_session(home, SID, [_turn(1, 5), _with_ticks(essay, carried_ticks),
                               _with_ticks(nxt_entry, own_ticks)],
                   _events((1, 5, None, None), (6, 12, "cancelled", "mid_turn_abort"),
                           (15, 16, "cancelled", "hook_denied"), (20, 30, None, None)))
    assert _stop(home, sink, monkeypatch) == 0
    rec = _records(sink)[f"{SID}:t0003"]
    assert rec["tokens"]["input"] == 12561 + 179 and rec["tokens"]["output"] == 2227 + 174
    assert rec["cost_usd"] == cost
    assert rec["cost_is_partial"] is partial
    assert rec["pricing_source"] == source
    (listed,) = rec["x_grok_cancelled_turns"]
    carried_known = carried_ticks not in (ABSENT, 0)
    assert listed["cost_usd"] == (carried_ticks / 10**10 if carried_known else None)
    if rec["cost_usd"] is not None and not rec["cost_is_partial"]:
        # a complete figure only when both parts were known
        assert shape == "both-known"


@pytest.mark.parametrize("ticks,cost,partial", [(ABSENT, None, False), (0, None, False),
                                                (10**8, 0.01, False)])
def test_the_interrupted_record_folds_nothing_and_states_its_own_cost(
        home, sink, monkeypatch, ticks, cost, partial):
    _submit("p1")
    _submit("p2")
    _write_session(home, SID, [_turn(1, 5), _with_ticks(_turn(2, 9), ticks)],
                   _events((1, 5, None, None), (6, 9, "cancelled", "mid_turn_abort")))
    assert _stop(home, sink, monkeypatch) == 0
    assert _end(home, sink, monkeypatch) == 0
    rec = _records(sink)[f"{SID}:t0002"]
    assert rec["outcome"] == "interrupted" and "x_grok_cancelled_turns" not in rec
    assert (rec["cost_usd"], rec["cost_is_partial"]) == (cost, partial)


def test_a_cancelled_last_turn_is_booked_at_the_session_end_without_an_index(
        home, sink, monkeypatch):
    _submit("p1")
    _submit("p2")
    _write_session(home, SID, [_turn(1, 5), _turn(2, 9)],
                   _events((1, 5, None, None), (6, 9, "cancelled", "mid_turn_abort")))
    assert _stop(home, sink, monkeypatch) == 0
    assert set(_records(sink)) == {f"{SID}:t0001"}  # waits for a next turn to carry it
    assert _end(home, sink, monkeypatch) == 0
    rec = _records(sink)[f"{SID}:t0002"]
    assert rec["outcome"] == "interrupted" and "turn_index" not in rec
    assert rec["cost_usd"] == pytest.approx(0.01)
    assert "cancelled" in next(line for line in _view("/alr-turns", sink).splitlines()
                               if line.startswith("2  "))
