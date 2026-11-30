"""Grok interactive (TUI) adapter against the REAL redacted 1.0.50 capture.

The fixture is a real two-session capture (a parent with four turns and
one subagent child), prompts and paths redacted. Pins: the per-turn
figures, the parent-includes-child rule, hook idempotency and single
restatement, backfill, and both validators.
"""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import validate_record
from alr_emit.adapters import grok_tui

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIX = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50"
HOME_SRC = FIX / "grok-home"
HOOKS = FIX / "hook-payloads"
SPEC_TOOLS = PACKAGE_ROOT.parent / "openalr" / "tools"

PARENT = "01a13077-b7a6-7582-91e6-8d92c182cc0c"
CHILD = "01a1307a-d964-7c22-80c0-b2b7dc39c208"
CHILD_PREFIX = f"{PARENT}:sub:{CHILD}"

needs_spec = pytest.mark.skipif(
    not (SPEC_TOOLS / "totals.py").is_file(),
    reason="OpenALR spec tools not present as a sibling checkout",
)


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"openalr_{name}", SPEC_TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def home(tmp_path):
    dest = tmp_path / "grok-home"
    shutil.copytree(HOME_SRC, dest)
    return dest


@pytest.fixture
def sink(tmp_path):
    return tmp_path / "sink.jsonl"


def _run(argv, payload, monkeypatch, capsys=None):
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    return grok_tui.main(argv)


def _hook(name, home, sink, monkeypatch):
    payload = (HOOKS / name).read_text()
    return _run(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"], payload, monkeypatch)


def _records(sink: Path) -> list[dict]:
    if not sink.exists():
        return []
    return [json.loads(line) for line in sink.read_text().splitlines()]


def _turns_only(records):
    return [r for r in records if ":sub:" not in r["request_id"]]


def _by_rid(records):
    return {r["request_id"]: r for r in records}


# --------------------------------------------------------------- figures


@needs_real_captures
def test_session_records_exact_figures(home, sink, monkeypatch):
    assert _hook("session-end.json", home, sink, monkeypatch) == 0
    records = _records(sink)
    by = _by_rid(records)
    assert len(records) == 5
    assert len(by) == 5

    expect = {  # turn: (input uncached, cache_read, output, calls, ticks, tools)
        1: (11567 - 7680, 7680, 1, 1, 63972500, 0),
        2: (23282 - 23040, 23040, 80, 2, 51105000, 2),
        3: (23604 - 11904, 11904, 41, 2, 171083000, 1),
        4: (51955 - 43392, 43392, 257, 5, 200246500, 2),
    }
    for n, (inp, cache, out, calls, ticks, tools) in expect.items():
        r = by[f"{PARENT}:t{n:04d}"]
        assert r["turn_index"] == n
        assert r["session_id"] == PARENT
        assert r["tokens"] == {k: v for k, v in
                               {"input": inp, "output": out, "cache_read": cache}.items() if v}
        assert r["llm_calls"] == calls
        assert r["cost_usd"] == pytest.approx(ticks / 1e10)
        assert r["pricing_source"] == "harness_reported"
        assert r["tool_call_count"] == tools
        assert r["model"] == "grok-4.20-0309-non-reasoning"
        assert r["models"] == ["grok-4.20-0309-non-reasoning"]
        assert r["harness"] == "grok-cli"
        assert r["runtime"] == "cli"
        assert "harness_version" not in r
        assert "parent_request_id" not in r
        assert "started_at" in r
    assert by[f"{PARENT}:t0001"]["finished_at"].startswith("2026-10-12T14:18:03.033948")
    assert by[f"{PARENT}:t0001"]["started_at"].startswith("2026-10-12T14:18:02.307")

    child = by[f"{CHILD_PREFIX}:t0001"]
    assert child["session_id"] == PARENT
    assert "turn_index" not in child
    assert child["parent_request_id"] == f"{PARENT}:t0004"  # spawned in turn 4's window
    assert child["parent_inclusion"] == "included_in_parent"
    assert child["tokens"] == {"input": 15650 - 7808, "output": 75, "cache_read": 7808}
    assert child["llm_calls"] == 2
    assert child["cost_usd"] == pytest.approx(115516000 / 1e10)
    assert child["tool_call_count"] == 2
    assert child["cost_is_partial"] is False


@needs_real_captures
def test_token_convention_matches_headless(home):
    """input excludes cache reads, as in the headless result (total = in + cache + out)."""
    recs = grok_tui.session_records(
        home / "sessions" / "%2Fcapture%2Fcwd" / PARENT, agent_id="t"
    )
    assert len(recs) == 4  # no children without the flag
    for rec, total in zip(recs, (11568, 23362, 23645, 52212)):  # usage.json totalTokens
        assert sum(rec["tokens"].values()) == total


@needs_spec
@needs_real_captures
def test_totals_equal_parent_session_child_counted_once(home, sink, monkeypatch):
    _hook("session-end.json", home, sink, monkeypatch)
    totals = _load_tool("totals")
    records = _records(sink)
    result = totals.effective_costs(records)
    tokens = result.overall_tokens()
    # the parent's usage.json session{}: 110,408 input (86,016 cached) + 379 output
    assert tokens["input"] + tokens["cache_read"] == 110408
    assert tokens["cache_read"] == 86016
    assert tokens["output"] == 379
    cost = result.overall_cost()
    assert sum(b.cost_usd for b in cost.values()) == pytest.approx(0.0486407)
    calls = sum(r["llm_calls"] for r in records if "parent_inclusion" not in r)
    assert calls == 10
    # the child keeps its own figures as detail; adding them would overshoot
    assert sum(r["cost_usd"] for r in records) == pytest.approx(0.0486407 + 0.0115516)
    assert sum(r["tokens"]["output"] for r in records) == 379 + 75


@needs_real_captures
def test_zero_ticks_is_unreported(home, tmp_path):
    sess = home / "sessions" / "%2Fcapture%2Fcwd" / PARENT
    usage = json.loads((sess / "usage.json").read_text())
    usage["turns"][0]["costUsdTicks"] = 0
    (sess / "usage.json").write_text(json.dumps(usage))
    first = grok_tui.session_records(sess, agent_id="t")[0]
    assert first["cost_usd"] is None
    assert first["pricing_source"] == "unknown"
    assert first["tokens"]["input"] == 11567 - 7680


# ------------------------------------------------------------------ hooks


@needs_real_captures
def test_stop_emits_turns_idempotently(home, sink, monkeypatch):
    for _ in range(2):
        assert _hook("stop-end_turn.json", home, sink, monkeypatch) == 0
    records = _records(sink)
    assert [r["request_id"] for r in _turns_only(records)] == [f"{PARENT}:t000{n}" for n in (1, 2, 3, 4)]
    assert all(r["attempt"] == 1 and "supersedes" not in r for r in records)
    assert [r["request_id"] for r in records if ":sub:" in r["request_id"]] == [f"{CHILD_PREFIX}:t0001"]
    assert _hook("stop-shutdown.json", home, sink, monkeypatch) == 0
    assert len(_records(sink)) == 5  # the Stop wrote the child too: nothing new


@needs_real_captures
def test_stop_then_grown_turn_supersedes_once(home, sink, monkeypatch, capsys):
    _hook("stop-end_turn.json", home, sink, monkeypatch)
    sess = home / "sessions" / "%2Fcapture%2Fcwd" / PARENT
    usage = json.loads((sess / "usage.json").read_text())

    def grow(extra):
        usage["turns"][3]["outputTokens"] += extra
        usage["turns"][3]["costUsdTicks"] += 1000
        (sess / "usage.json").write_text(json.dumps(usage))

    grow(10)
    _hook("stop-end_turn.json", home, sink, monkeypatch)
    records = _records(sink)
    assert len(records) == 6  # four turns, the child, the restated turn 4
    old, new = records[3], records[5]
    assert old["request_id"] == new["request_id"] == f"{PARENT}:t0004"
    assert new["supersedes"] == old["alr_id"] and new["attempt"] == 2
    assert new["tokens"]["output"] == 267
    assert new["turn_index"] == 4

    _hook("stop-end_turn.json", home, sink, monkeypatch)  # unchanged: nothing
    assert len(_records(sink)) == 6
    capsys.readouterr()
    grow(10)  # changed again: no second restatement, a note
    _hook("stop-end_turn.json", home, sink, monkeypatch)
    assert len(_records(sink)) == 6
    assert "changed again" in capsys.readouterr().err


@needs_real_captures
def test_session_end_emits_children_and_stop_first_is_fine(home, sink, monkeypatch):
    _hook("stop-end_turn.json", home, sink, monkeypatch)
    _hook("session-end.json", home, sink, monkeypatch)
    records = _records(sink)
    assert len(records) == 5
    assert sum(1 for r in records if r.get("parent_inclusion") == "included_in_parent") == 1
    _hook("session-end.json", home, sink, monkeypatch)
    assert len(_records(sink)) == 5


@needs_real_captures
def test_subagent_session_end_writes_only_the_child(home, sink, monkeypatch):
    """The child's own SessionEnd writes the child; the parent's turns wait for its own hooks."""
    assert _hook("session-end-subagent.json", home, sink, monkeypatch) == 0
    ids = [r["request_id"] for r in _records(sink)]
    assert ids and all(f":sub:{CHILD}:" in rid for rid in ids)


@needs_real_captures
def test_missing_session_exits_zero_with_note(tmp_path, sink, monkeypatch, capsys):
    payload = (HOOKS / "session-end.json").read_text()
    code = _run(["--sink", str(sink), "--grok-home", str(tmp_path / "empty")], payload, monkeypatch)
    assert code == 0
    assert "not found" in capsys.readouterr().err
    assert _records(sink) == []


def test_garbage_payload_exits_zero(sink, monkeypatch, capsys):
    assert _run(["--sink", str(sink)], "{not json", monkeypatch) == 0
    assert "unreadable" in capsys.readouterr().err


@needs_real_captures
def test_session_found_by_scan_when_cwd_misses(home, sink, monkeypatch):
    payload = json.loads((HOOKS / "session-end.json").read_text())
    payload["cwd"] = payload["workspaceRoot"] = "/elsewhere"
    code = _run(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"],
                json.dumps(payload), monkeypatch)
    assert code == 0 and len(_records(sink)) == 5


@needs_real_captures
def test_env_session_and_home(home, sink, monkeypatch):
    monkeypatch.setenv("GROK_HOME", str(home))
    monkeypatch.setenv("GROK_SESSION_ID", PARENT)
    code = _run(["--sink", str(sink), "--agent-id", "t"],
                json.dumps({"hookEventName": "stop"}), monkeypatch)
    assert code == 0 and len(_records(sink)) == 5  # four turns and the child


@needs_real_captures
def test_harness_version_when_given(home, sink, monkeypatch):
    payload = (HOOKS / "stop-end_turn.json").read_text()
    _run(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t",
          "--harness-version", "1.0.50"], payload, monkeypatch)
    assert {r["harness_version"] for r in _records(sink)} == {"1.0.50"}


# --------------------------------------------------------------- backfill


@needs_real_captures
def test_backfill_twice_adds_nothing(home, sink, capsys):
    argv = ["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]
    assert grok_tui.main(argv) == 0
    assert len(_records(sink)) == 5
    assert grok_tui.main(argv) == 0
    assert len(_records(sink)) == 5
    assert "emitted 0 record(s)" in capsys.readouterr().out


# ------------------------------------------------------------- validators


@needs_real_captures
def test_records_pass_package_validator(home, sink, monkeypatch):
    _hook("session-end.json", home, sink, monkeypatch)
    for record in _records(sink):
        ok, reason = validate_record(record)
        assert ok, reason


@needs_spec
@needs_real_captures
def test_records_pass_spec_validator(home, sink, monkeypatch):
    _hook("session-end.json", home, sink, monkeypatch)
    validator = _load_tool("validate")
    out = io.StringIO()
    assert validator.main([str(sink)], out=out) == 0, out.getvalue()
    assert "5 valid, 0 invalid" in out.getvalue()


# ------------------------------------------------------------ edge cases


@needs_real_captures
def test_stop_lags_one_turn_and_next_run_completes(home, sink, monkeypatch):
    sess = home / "sessions" / "%2Fcapture%2Fcwd" / PARENT
    full = json.loads((sess / "usage.json").read_text())
    lagging = dict(full, turns=full["turns"][:3])  # turn 4 not yet written
    (sess / "usage.json").write_text(json.dumps(lagging))
    _hook("stop-end_turn.json", home, sink, monkeypatch)
    assert [r["request_id"] for r in _turns_only(_records(sink))] == [f"{PARENT}:t000{n}" for n in (1, 2, 3)]
    (sess / "usage.json").write_text(json.dumps(full))
    _hook("stop-shutdown.json", home, sink, monkeypatch)
    assert [r["request_id"] for r in _turns_only(_records(sink))][-1] == f"{PARENT}:t0004"
    assert len(_turns_only(_records(sink))) == 4


@needs_real_captures
def test_subagent_payload_with_missing_summary_writes_only_the_child(home, sink, monkeypatch):
    (home / "sessions" / "%2Fcapture%2Fcwd" / CHILD / "summary.json").unlink()
    assert _hook("session-end-subagent.json", home, sink, monkeypatch) == 0
    ids = [r["request_id"] for r in _records(sink)]
    assert ids and all(f":sub:{CHILD}:" in rid for rid in ids)


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "a\\b", ".."])
@needs_real_captures
def test_unsafe_session_id_refused(bad, home, sink, monkeypatch, capsys):
    payload = json.dumps({"hookEventName": "stop", "sessionId": bad, "cwd": "/capture/cwd"})
    code = _run(["--sink", str(sink), "--grok-home", str(home)], payload, monkeypatch)
    assert code == 0 and _records(sink) == []
    assert "unsafe" in capsys.readouterr().err


@needs_real_captures
def test_unsafe_child_id_skipped(home, sink, capsys):
    meta = (home / "sessions" / "%2Fcapture%2Fcwd" / PARENT / "subagents" / CHILD / "meta.json")
    data = json.loads(meta.read_text())
    data["child_session_id"] = "../" + CHILD
    meta.write_text(json.dumps(data))
    recs = grok_tui.session_records(meta.parents[2], children=True, agent_id="t")
    assert len(recs) == 4
    assert "unsafe" in capsys.readouterr().err


@needs_real_captures
def test_wall_ms_from_start_and_finish(home):
    rec = grok_tui.session_records(home / "sessions" / "%2Fcapture%2Fcwd" / PARENT, agent_id="t")[0]
    assert rec["wall_ms"] == 726  # 14:18:02.307 -> 14:18:03.033
