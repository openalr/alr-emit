"""Grok TUI adapter against the REAL redacted 1.0.50 capture with a blocked prompt.

`/alr-tag probe:e6` was typed three times and blocked by the tag hook each
time. Grok 1.0.50 keeps a blocked prompt as a cancelled attempt: a
``usage.json`` ``turns[]`` entry (``modelCalls`` 0) and an ``events.jsonl``
``turn_started`` / ``turn_ended {outcome: cancelled, cancellation_category:
hook_denied}`` pair, but ``events.jsonl``'s ``turn_number`` does NOT count
the attempt (all three, and the next real turn, reuse 1). Pins: timing is
paired with usage turns by order, a cancelled turn emits no record,
the child links to the turn that spawned it, and the cost totals.
The tag hook gives a blocked prompt no turn index, so the emitter numbers the real turns
consecutively (Grok's usage ``turnNumber`` 1, 5, 6 are turns 1, 2, 3); their request ids are
Grok's own numbers (``t0001``, ``t0005``, ``t0006``).
"""

from __future__ import annotations

import io
import json
import shutil
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit.adapters import grok_tui

pytestmark = needs_real_captures


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIX = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50" / "blocked-tag"
HOOKS = FIX / "hook-payloads"

PARENT = "01a13f74-12f5-7841-b5c6-00675eac68c7"
CHILD = "01a13f75-ac9e-7d92-84dd-85c4366f5052"
CHILD_RID = f"{PARENT}:sub:{CHILD}:t0001"
RID = {1: f"{PARENT}:t0001", 2: f"{PARENT}:t0005", 3: f"{PARENT}:t0006"}  # turn -> request id


@pytest.fixture
def home(tmp_path):
    dest = tmp_path / "grok-home"
    shutil.copytree(FIX / "grok-home", dest)
    return dest


def _sess(home: Path, sid: str = PARENT) -> Path:
    return home / "sessions" / "%2Fcapture%2Fcwd" / sid


def _by_rid(records):
    return {r["request_id"]: r for r in records}


def _records(home):
    return _by_rid(grok_tui.session_records(_sess(home), children=True, agent_id="t"))


def test_fixture_is_the_blocked_capture():
    usage = json.loads((_sess(FIX / "grok-home") / "usage.json").read_text())
    assert [t["modelCalls"] for t in usage["turns"]] == [1, 0, 0, 0, 2, 5]
    events = [json.loads(line) for line in (_sess(FIX / "grok-home") / "events.jsonl").read_text().splitlines()]
    started = [e["turn_number"] for e in events if e["type"] == "turn_started"]
    assert started == [0, 1, 1, 1, 1, 2]  # the cancelled attempts are not counted
    denied = [e for e in events if e.get("cancellation_category") == "hook_denied"]
    assert [e["cancellation_context"]["reason"] for e in denied] == ["alr tags: now probe:e6"] * 3


def test_timing_paired_with_usage_turns_by_order(home):
    by = _records(home)
    expect = {  # turn: (started_at, wall_ms, tools)
        1: ("2026-10-15T12:05:44.923", 1010, 0),
        2: ("2026-10-15T12:06:50.211", 2182, 2),
        3: ("2026-10-15T12:07:11.215", 10365, 3),
    }
    for n, (started, wall, tools) in expect.items():
        r = by[RID[n]]
        assert r["started_at"].startswith(started), n
        assert r["wall_ms"] == wall, n
        assert r["tool_call_count"] == tools, n


def test_cancelled_turns_emit_no_record(home):
    by = _records(home)
    assert sorted(by) == sorted([*RID.values(), CHILD_RID])
    assert [by[RID[n]]["turn_index"] for n in (1, 2, 3)] == [1, 2, 3]  # no gaps


def test_child_links_to_the_turn_that_spawned_it(home):
    child = _records(home)[CHILD_RID]
    assert child["parent_request_id"] == RID[3]  # started 12:07:18.949, 3rd real turn 12:07:11-12:07:21
    assert child["parent_inclusion"] == "included_in_parent"


def test_cost_counted_once_and_unchanged(home):
    by = _records(home)
    usage = json.loads((_sess(home) / "usage.json").read_text())
    parent = [r for rid, r in by.items() if ":sub:" not in rid]
    assert sum(r["cost_usd"] for r in parent) == pytest.approx(usage["session"]["costUsdTicks"] / 1e10)
    assert all(r["pricing_source"] == "harness_reported" for r in parent)
    # turn 6's five calls are its own three plus the child's two
    assert by[RID[3]]["llm_calls"] == 5 and by[CHILD_RID]["llm_calls"] == 2


def test_figures_equal_what_the_capture_emitted(home):
    """Tokens, cost and calls are exactly the records the capture holds; only timing and the child link change."""
    emitted = _by_rid(json.loads(line) for line in (FIX / "records-emitted.jsonl").read_text().splitlines())
    for rid, r in _records(home).items():
        e = emitted[rid]  # the capture's ids were Grok's turnNumber too
        for key in ("tokens", "cost_usd", "llm_calls", "finished_at", "model"):
            assert r.get(key) == e.get(key), (rid, key)
    # what the capture's run emitted, before the fix
    assert emitted[f"{PARENT}:t0002"]["started_at"] > emitted[f"{PARENT}:t0002"]["finished_at"]
    assert emitted[f"{PARENT}:t0002"]["cost_usd"] is None and emitted[f"{PARENT}:t0002"]["llm_calls"] == 0
    assert emitted[CHILD_RID]["parent_request_id"] == PARENT


def test_unmatched_end_leaves_timing_null_rather_than_wrong(home, capsys):
    """An events stream that does not line up with usage.json gives no timing, never another turn's."""
    path = _sess(home) / "events.jsonl"
    lines = path.read_text().splitlines()
    first_start = next(i for i, line in enumerate(lines) if json.loads(line)["type"] == "turn_started")
    end = next(i for i, line in enumerate(lines) if i > first_start and json.loads(line)["type"] == "turn_ended")
    path.write_text("\n".join(lines[:first_start] + lines[end + 1:]) + "\n")  # drop turn 1's pair
    by = _records(home)
    # turn 1 now ends before the stream's first turn_started: not provably this session's own
    # turn, so it is held, not booked (the first-event guard), and the problem says so
    assert RID[1] not in by
    problem = ("1 turn(s) ending at or before the session's first turn_started held")
    assert problem in capsys.readouterr().err
    # the later turns line up with the stream again: each takes exactly its own span
    # (started_at, wall time, tool calls), never another turn's
    expect = {2: ("2026-10-15T12:06:50.211", 2182, 2), 3: ("2026-10-15T12:07:11.215", 10365, 3)}
    for n, (started, wall, tools) in expect.items():
        r = by[RID[n]]
        assert r["started_at"].startswith(started), n
        assert r["wall_ms"] == wall, n
        assert r["tool_call_count"] == tools, n
        assert problem in r["x_grok_pairing"], n
    # no measured window, but the child began after turn 2 ended and before turn 3 did
    assert by[CHILD_RID]["parent_request_id"] == RID[3]


def test_hook_replay_emits_the_paired_records(home, tmp_path, monkeypatch):
    sink = tmp_path / "sink.jsonl"
    for name in ("10-Stop.json", "11-SessionEnd.json", "12-Stop.json"):
        monkeypatch.setattr(sys, "stdin", io.StringIO((HOOKS / name).read_text()))
        assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0
    records = [json.loads(line) for line in sink.read_text().splitlines()]
    assert sorted(r["request_id"] for r in records) == sorted(_records(home))
    assert all(r["attempt"] == 1 for r in records)


@pytest.mark.parametrize("field,value", [("costUsdTicks", 1000), ("inputTokens", 5), ("outputTokens", 5)])
def test_a_zero_call_turn_with_cost_or_tokens_still_emits(home, field, value):
    """Only a turn with no calls AND no tokens AND no cost is skipped; anything that cost something is recorded."""
    path = _sess(home) / "usage.json"
    usage = json.loads(path.read_text())
    usage["turns"][1][field] = value  # turn 2, a blocked prompt
    path.write_text(json.dumps(usage))
    assert f"{PARENT}:t0002" in _records(home)
