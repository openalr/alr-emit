"""Claude Code: a session whose first process was killed.

The reported shape: two turns ran, the process was killed (it wrote no
``cost-state`` line), a resume with no turn exited (its ``cost-state`` figure
is 0), and a second resume ran turn 3 and exited with ``0.0151``. That figure
is the last process's own cost only: the killed process's spend is not in it.
The turns' own estimates were 0.0345 and 0.0254 (before the kill) and 0.0077.

So the session record is marked partial, the reported figure is shared only
over the turns of the processes it covers (turn 3), the turns before the kill
keep their own cost (a reader's estimate, stated as such), and no null-cost
session record is ever written.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest
from cc_support import S, append, assistant, hook, records, user, write

from alr_emit import taghook
from alr_emit.viewer import cli

REPORTED = 0.0151


def _ms(n):
    """The epoch ms of second ``n`` on the transcript's clock (cc_support's timestamps)."""
    return int(datetime(2026, 10, 27, 10, 0, n, tzinfo=timezone.utc).timestamp() * 1000)


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "r.jsonl"))
    monkeypatch.delenv("ALR_EMIT_COST_ALLOCATION", raising=False)


def _ups(t, pid, prompt, tmp_path):
    taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "transcript_path": str(t),
        "cwd": str(tmp_path), "prompt_id": pid, "prompt": prompt})


def _cost_state(total, started):
    return {"type": "cost-state", "sessionId": S, "totalCostUSD": total, "startTime": started}


def _current(tmp_path):
    out = {}
    for rec in records(tmp_path / "sink" / "r.jsonl"):
        out[rec["request_id"]] = rec
    return out


def _kill_session(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t)
    # Process 1 (started at second 0): turns 1 and 2, then killed.
    # claude-sonnet-5-5 at 2 / 10 USD per million: 0.0345 and 0.0254.
    _ups(t, "p1", "one", tmp_path)
    append(t, user(1, "p1", "one"), assistant(2, "m1", "a", 3_050, inp=2_000))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="a")
    _ups(t, "p2", "two", tmp_path)
    append(t, user(3, "p2", "two"), assistant(4, "m2", "b", 2_140, inp=2_000))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p2", last_assistant_message="b")
    # Process 2 (second 10): a resume with no turn exits; its figure is 0.
    append(t, _cost_state(0, _ms(10)))
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    assert S not in _current(tmp_path)  # never a null-cost session record
    # Process 3 (second 20): turn 3 (0.0077), then a normal exit with 0.0151.
    _ups(t, "p3", "three", tmp_path)
    append(t, user(21, "p3", "three"), assistant(22, "m3", "c", 570, inp=1_000))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p3", last_assistant_message="c")
    append(t, _cost_state(REPORTED, _ms(20)))
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    return t


def test_the_reported_figure_is_shared_only_over_the_reporting_process_turns(monkeypatch, tmp_path):
    _kill_session(monkeypatch, tmp_path)
    recs = _current(tmp_path)
    session = recs[S]
    assert session["cost_usd"] == pytest.approx(REPORTED)
    assert session["cost_is_partial"] is True
    three = recs[f"{S}:t0003"]
    assert three["cost_share_usd"] == pytest.approx(REPORTED)
    assert three["parent_inclusion"] == "cost_in_parent"
    for n in (1, 2):
        rec = recs[f"{S}:t000{n}"]
        assert rec["parent_inclusion"] == "separate", rec
        assert rec["cost_usd"] is None and rec.get("cost_share_usd") is None
        assert rec["pricing_source"] == "unknown"
        assert {"problem": "process_ended_without_cost_report"} in \
            rec["claude_code_cost"]["problems"]
    every = records(tmp_path / "sink" / "r.jsonl")
    assert all(r["cost_usd"] is not None for r in every if r["request_id"] == S)


def test_the_turns_before_the_kill_keep_their_own_estimates(monkeypatch, tmp_path):
    _kill_session(monkeypatch, tmp_path)
    buf = io.StringIO()
    assert cli.main(["turns", S, "--json", "--tz", "utc",
                     str(tmp_path / "sink" / "r.jsonl")], out=buf) == 0
    doc = {row["turn_index"]: row for row in json.loads(buf.getvalue())["turns"]
           if row["turn_index"] is not None}
    for n, figure in ((1, 0.0345), (2, 0.0254)):
        assert doc[n]["estimate"]["kind"] == "own", doc[n]
        assert doc[n]["estimate"]["cost_usd"] == pytest.approx(figure)
        assert doc[n]["cost"]["inclusion"] == "separate"
    assert doc[3]["cost"]["share_usd"] == pytest.approx(REPORTED)
    assert doc[3]["estimate"]["kind"] == "in-parent"


def test_a_resume_after_a_normal_exit_shares_over_every_turn(monkeypatch, tmp_path):
    """No kill: the first process wrote its figure, so the later cumulative one covers it."""
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "one"), assistant(2, "m1", "a", 3_050, inp=2_000),
          _cost_state(0.03, _ms(0)),
          user(21, "p3", "three"), assistant(22, "m3", "c", 570, inp=1_000),
          _cost_state(0.04, _ms(20)))
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    recs = _current(tmp_path)
    assert recs[S]["cost_is_partial"] is False
    shares = [recs[f"{S}:t000{n}"]["cost_share_usd"] for n in (1, 2)]
    assert sum(shares) == pytest.approx(0.04)
    assert all(recs[f"{S}:t000{n}"]["parent_inclusion"] == "cost_in_parent" for n in (1, 2))


def test_a_report_with_no_start_time_leaves_every_turn_inside(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "one"), assistant(2, "m1", "a", 10, inp=10),
          {"type": "cost-state", "sessionId": S, "totalCostUSD": 0.02})
    hook(monkeypatch, tmp_path, t, "SessionEnd")
    recs = _current(tmp_path)
    assert recs[S]["cost_is_partial"] is False
    assert recs[f"{S}:t0001"]["parent_inclusion"] == "cost_in_parent"
