"""The Known-limits wording for Claude Code's cost: "cost only at session
exit" and "a killed process loses its cost" hold only WITHOUT the sink. With
``alr otel-sink`` running, each turn's record carries its measured cost at
turn end, and a turn the session's later figure leaves out (a kill) keeps that
measured cost as its own. The behaviour pin below is what the wording states
(rc7 behaviour, unchanged); the text tests pin the wording."""

from __future__ import annotations

from pathlib import Path

import pytest
from cc_support import S, records
from test_claude_code_kill_cost import _current, _env, _kill_session

from alr_emit import otel

ROOT = Path(__file__).resolve().parents[1]
MEASURED = {"p1": 0.03, "p2": 0.02, "p3": 0.01}


def _flat(text: str) -> str:
    return " ".join(text.split())


def _known_limitations() -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    return _flat(text.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0])


def _spool_telemetry():
    logs = []
    for n, (prompt, cost) in enumerate(MEASURED.items(), start=1):
        logs.append({"attributes": [
            {"key": k, "value": {"stringValue": str(v)}} for k, v in (
                ("event.name", "claude_code.api_request"), ("session.id", S),
                ("prompt.id", prompt), ("cost_usd", cost), ("event.sequence", n),
                ("query_source", "repl_main_thread"))]})
    doc = {"resourceLogs": [{"scopeLogs": [{"logRecords": logs}]}]}
    assert otel.Spool().append(otel.parse_otlp_logs(doc)) == len(MEASURED)


def test_with_the_sink_a_killed_process_keeps_each_turns_measured_cost(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    _spool_telemetry()
    _kill_session(monkeypatch, tmp_path)
    every = records(tmp_path / "sink" / "r.jsonl")
    first = next(r for r in every if r["request_id"] == f"{S}:t0001")
    assert first["cost_share_usd"] == pytest.approx(MEASURED["p1"])   # at turn end
    recs = _current(tmp_path)
    for n, prompt in ((1, "p1"), (2, "p2")):
        rec = recs[f"{S}:t000{n}"]
        assert rec["parent_inclusion"] == "separate", rec
        assert rec["cost_usd"] == pytest.approx(MEASURED[prompt]), rec
    assert recs[f"{S}:t0003"]["cost_share_usd"] == pytest.approx(MEASURED["p3"])


def test_the_known_limits_say_both_lines_hold_only_without_the_sink():
    section = _known_limitations()
    assert ("**Cost only at session exit (Claude Code without `alr otel-sink`).** This "
            "applies only when the sink is not running: with `alr otel-sink` running, each "
            "turn's record carries its own cost figure at turn end") in section
    assert "**A killed Claude Code process loses its cost (without `alr otel-sink`).**" in section
    assert ("With the sink running, each turn's record already carries its own cost figure "
            "from turn end") in section
    assert "**No per-turn harness cost (Claude Code).**" not in section


def test_no_other_place_says_claude_code_cost_comes_only_at_exit_unqualified():
    readme = _flat((ROOT / "README.md").read_text(encoding="utf-8"))
    assert "no reported cost (Claude Code reports cost only at session exit)" not in readme
    assert "Claude Code reports its cost only for the whole session, at exit." not in readme
    assert "so there is no harness cost for a turn when it ends" not in readme
    assert "Without the sink, a killed process's cost is not in a later figure" in readme
    assert ("with the sink running, each turn's record carries its own figure at turn "
            "end in `cost_share_usd`") in readme
    try_md = _flat((ROOT / "kit" / "TRY.md").read_text(encoding="utf-8"))
    assert f"shows `{chr(0x2014)}` for cost until the session exits" not in try_md
    assert ("Run `alr otel start` once per boot: it runs `alr otel-sink` in the background"
            in try_md)
    assert "(the sink does not start again after a reboot)" in try_md
    assert "so restart any running `claude` after `alr otel start`" in try_md
    assert ("With the sink running, each turn's record carries its own figure, the cost "
            "Claude Code reported for that turn, at turn end") in try_md
    assert "With `alr otel-sink` running, those turns keep the figure recorded" in try_md
    assert "its share of the session's cost at turn end" not in try_md
