"""Grok TUI: the rc-0.1b numbering-space field is only ever carried forward, never written.

``x_turn_index_space`` was the rc-0.1b extension that stated a record's numbering space; every
record now states ``turn_index_space``. Nothing the Grok emitter builds carries the legacy field
(so nothing needs to remove it), and a restatement of an rc-0.1b record keeps it, as it keeps
the record's index. Hand-built sessions: synthetic ids, no real capture.
"""

from __future__ import annotations

import ast
import io
import json
import sys
from pathlib import Path

import pytest

from alr_emit import commands
from alr_emit.adapters import grok_tui
from alr_emit.sink import JsonlSink

SID = "77777777-bbbb-7000-8000-000000000001"
CWD = "/work"
LEGACY = commands.LEGACY_SPACE_FIELD
README = Path(__file__).resolve().parents[1] / "MANUAL.md"


def _ts(seconds: int) -> str:
    return f"2026-10-20T11:00:{seconds:02d}.000Z"


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "grok-home"


def _session(home: Path, costs: list[float]) -> None:
    d = home / "sessions" / "%2Fwork" / SID
    d.mkdir(parents=True)
    (d / "summary.json").write_text(json.dumps({"session_kind": "primary"}))
    turns, events = [], []
    for i, usd in enumerate(costs):
        turns.append({"turnNumber": i + 1, "endedAt": _ts(10 * i + 5), "modelCalls": 1,
                      "inputTokens": 100, "outputTokens": 10, "totalTokens": 110,
                      "costUsdTicks": round(usd * 10**10), "primaryModelId": "grok-test"})
        events += [{"ts": _ts(10 * i + 1), "type": "turn_started"},
                    {"ts": _ts(10 * i + 5), "type": "turn_ended", "outcome": "completed"}]
    (d / "usage.json").write_text(json.dumps({"session": {}, "turns": turns}))
    (d / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


def _stop(home: Path, sink: Path, monkeypatch) -> None:
    event = {"hook_event_name": "Stop", "session_id": SID, "cwd": CWD}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0


def _lines(sink: Path) -> list[dict]:
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]


def test_the_grok_emitter_names_the_legacy_field_only_through_commands():
    """No string literal in the adapter names the legacy field: it is read only through
    ``commands.LEGACY_SPACE_FIELD`` (a restatement carrying it forward), never popped."""
    source = Path(grok_tui.__file__).read_text(encoding="utf-8")
    literals = [node.value for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert not [s for s in literals if LEGACY in s]


@pytest.mark.parametrize("numbering", ["eager", "grok"])
def test_no_record_the_grok_emitter_writes_carries_the_legacy_field(home, tmp_path,
                                                                     monkeypatch, numbering):
    sink = tmp_path / "records.jsonl"
    if numbering == "grok":  # a record file holding the session on Grok's numbers
        _session(home, [0.01])
        record = grok_tui._turn_record(
            json.loads((home / "sessions" / "%2Fwork" / SID / "usage.json").read_text())
            ["turns"][0], {}, request_prefix=SID, session_id=SID, agent_id="t",
            harness_version=None, cost_basis=None, cwd=CWD)
        record.pop("x_grok_turn_number")
        out = JsonlSink(sink)
        with out.locked():
            grok_tui.emit_records([record], out, out.last_records("grok-cli"))
        (home / "sessions").rename(tmp_path / "old-sessions")
    _session(home, [0.01, 0.02])
    _stop(home, sink, monkeypatch)
    _stop(home, sink, monkeypatch)
    lines = _lines(sink)
    assert len(lines) == 2
    assert not any(LEGACY in x for x in lines)
    assert lines[-1]["turn_index_space"] == ("eager" if numbering == "eager"
                                             else "grok-turn-number")


def test_a_restatement_of_an_rc_0_1b_record_keeps_its_legacy_field(home, tmp_path, monkeypatch):
    sink = tmp_path / "records.jsonl"
    _session(home, [0.01])
    turn = json.loads((home / "sessions" / "%2Fwork" / SID / "usage.json").read_text())["turns"][0]
    record = grok_tui._turn_record(turn, {}, request_prefix=SID, session_id=SID, agent_id="t",
                                   harness_version=None, cost_basis=None, cwd=CWD)
    record[LEGACY] = "eager"
    record["cost_usd"] = 0.009  # what the released emitter saw first: restated below
    out = JsonlSink(sink)
    with out.locked():
        grok_tui.emit_records([record], out, out.last_records("grok-cli"))
    _stop(home, sink, monkeypatch)
    first, restated = _lines(sink)
    assert restated["supersedes"] == first["alr_id"] and restated["cost_usd"] == 0.01
    assert restated[LEGACY] == "eager"
    assert restated["turn_index"] == first["turn_index"]
    assert "turn_index_space" not in restated


def test_the_alr_turns_paragraph_names_the_legacy_field_only_as_an_earlier_builds():
    text = " ".join(README.read_text(encoding="utf-8").split())
    start = text.index("### `/alr-turns [n]`")
    paragraph = text[start:text.index("### What each command emits", start)]
    assert "(`turn_index_space`, or `x_turn_index_space: \"eager\"`)" not in paragraph
    assert "earlier test build" not in paragraph
    assert "x_turn_index_space" not in paragraph
    # the legacy field is named once, in the one section for pre-release builds
    start = text.index("## If you installed a pre-release build")
    section = text[start:text.index(" ## ", start + 1)]
    assert ("A turn record that states its numbering space in the `x_turn_index_space` "
            "extension instead of `turn_index_space` is read as the standard field") in section
    assert text.count("x_turn_index_space") == 1
