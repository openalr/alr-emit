"""Claude Code: a turn metered off keeps its share withheld, and the session
record states it as an unallocated amount with its reason, so the turn shares
plus that amount add up to the session's cost.

Pinned with the reported figures: a session of 0.26122710 whose recorded
turns' shares summed to 0.23342019, the rest weighted onto an unmetered turn
that has no record. The recorded turns hold 206,131 tokens and the unmetered
turn 24,556, the split those figures imply.
"""

from __future__ import annotations

import json

import pytest
from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import taghook

SESSION = 0.26122710
SHARES = 0.23342019


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))
    monkeypatch.delenv("ALR_EMIT_COST_ALLOCATION", raising=False)
    # The figures above were split by raw tokens: a book that prices no model keeps that
    # split (the fallback, tests/test_claude_code_price_split.py).
    from test_claude_code_price_split import _book

    from alr_emit.viewer import pricebook
    monkeypatch.setattr(pricebook, "load_price_book",
                        lambda path=None: _book(model="another-model-x"))


def _ups(t, pid, prompt, tmp_path):
    return taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _ctl(t, tmp_path, rest):
    out = json.loads(_ups(t, "c-" + rest.replace(" ", "-"), f"/alr-ctl {rest}", tmp_path))
    assert "refused" not in out["reason"], out["reason"]


def _current(tmp_path):
    out = {}
    for rec in records(tmp_path / "sink" / "r.jsonl"):
        out[rec["request_id"]] = rec
    return out


def _session(monkeypatch, tmp_path, total=SESSION):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t)
    _ups(t, "p1", "first", tmp_path)
    append(t, user(1, "p1", "first"), assistant(2, "m1", "a", 100_000, inp=6_000))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="a")
    _ctl(t, tmp_path, "stop lunch")
    _ups(t, "p2", "off the meter", tmp_path)
    append(t, user(3, "p2", "off the meter"), assistant(4, "m2", "b", 56, inp=24_500))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p2", last_assistant_message="b")
    _ctl(t, tmp_path, "start back")
    _ups(t, "p3", "third", tmp_path)
    append(t, user(5, "p3", "third"), assistant(6, "m3", "c", 131, inp=100_000))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p3", last_assistant_message="c")
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": total})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    return t


def test_the_withheld_share_is_stated_on_the_session_record(monkeypatch, tmp_path):
    _session(monkeypatch, tmp_path)
    recs = _current(tmp_path)
    assert f"{S}:t0002" not in recs  # the unmetered turn has no record
    shares = [recs[f"{S}:t000{n}"]["cost_share_usd"] for n in (1, 3)]
    session = recs[S]
    assert session["cost_usd"] == pytest.approx(SESSION)
    assert sum(shares) == pytest.approx(SHARES, abs=5e-9)
    gap = session["claude_code_cost"]
    assert gap["unallocated_reason"] == "metering_stopped"
    assert gap["unallocated_turns"] == [2]
    assert round(gap["unallocated_usd"], 2) == round(SESSION - SHARES, 2) == 0.03
    assert gap["unallocated_usd"] == pytest.approx(0.02780691, abs=5e-9)
    # To the cent, and exactly: the shares plus the unallocated amount are the session cost.
    assert round(sum(shares) + gap["unallocated_usd"], 2) == round(SESSION, 2)
    assert sum(shares) + gap["unallocated_usd"] == pytest.approx(SESSION, abs=1e-12)


def test_a_session_with_every_turn_metered_states_nothing(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t)
    _ups(t, "p1", "first", tmp_path)
    append(t, user(1, "p1", "first"), assistant(2, "m1", "a", 10, inp=10))
    append(t, {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.01})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    assert "claude_code_cost" not in _current(tmp_path)[S]


def test_the_session_record_validates_with_the_statement(monkeypatch, tmp_path):
    from alr_emit.validate import validate_record

    _session(monkeypatch, tmp_path)
    assert validate_record(_current(tmp_path)[S]) == (True, "")
