"""Claude Code 2.1.296 INTERACTIVE: the adapter against a real TUI session (captured 2026-10-14).

``fixtures/claude-code/real-tui-2.1.296/`` holds the session transcript, its one
general-purpose subagent, the 14 hook payloads the session fired (in order) and the
six records the kit's hooks wrote on the capture host. Model: claude-opus-5-5.
See the fixture's README for the prompts and the redaction.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from cc_support import renumber_capture

from alr_emit import taghook, validate_record
from alr_emit.adapters.claude_code import is_user_turn, main, parse_turns

pytestmark = needs_real_captures


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REAL = PACKAGE_ROOT / "fixtures" / "claude-code" / "real-tui-2.1.296"
PAYLOADS = REAL / "hook-payloads"
CAPTURED = REAL / "records-emitted.jsonl"

S = "a166a7f5-0707-4ae9-a747-0d3556628c3c"
AGENT = "a258219ec925060fd"
HELPERS = {"af506dbdb97b040aa", "ac220ff66244f533f", "aae7733dbbb9907c1"}
CHILD_RID = f"{S}:sub:{AGENT}:t0002"
SESSION_COST = 0.17905390000000002  # the last cost-state totalCostUSD
HOOK_EVENTS = {"Stop", "SubagentStop", "SessionEnd"}


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _payloads() -> list[tuple[str, dict]]:
    return [(p.name, json.loads(p.read_text(encoding="utf-8"))) for p in sorted(PAYLOADS.glob("*.json"))]


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "projects" / "-capture-workspace"
    project.mkdir(parents=True)
    shutil.copy(REAL / f"{S}.jsonl", project)
    shutil.copytree(REAL / S, project / S)
    return project


def _relocate(event: dict, project: Path) -> dict:
    """The payload with its transcript paths pointing into ``project``."""
    out = dict(event)
    for key in ("transcript_path", "agent_transcript_path"):
        if key in out:
            name = Path(out[key]).name
            out[key] = str(project / name if key == "transcript_path" else project / S / "subagents" / name)
    return out


def _fire(monkeypatch, sink: Path, event: dict) -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    return main(["--sink", str(sink), "--agent-id", "capture", "--event", event["hook_event_name"]])


def _replay(monkeypatch, tmp_path: Path) -> list[dict]:
    project = _project(tmp_path)
    sink = tmp_path / "records.jsonl"
    for _name, event in _payloads():
        if event["hook_event_name"] in HOOK_EVENTS:
            assert _fire(monkeypatch, sink, _relocate(event, project)) == 0
    return _lines(sink)


@pytest.fixture(autouse=True)
def _no_tags(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


# ------------------------------------------------------------ the fixture itself


def test_payload_sequence_is_the_session_as_fired():
    names = [(n.split("-", 1)[1].removesuffix(".json")) for n, _ in _payloads()]
    assert names == [
        "UserPromptSubmit", "Stop", "UserPromptExpansion", "UserPromptSubmit", "Stop",
        "SubagentStop-helper", "UserPromptSubmit", "Stop", "SubagentStop-helper", "SubagentStop",
        "UserPromptSubmit-handback", "Stop", "SubagentStop-helper", "SessionEnd",
    ]
    for _, event in _payloads():
        assert event["session_id"] == S
        assert event["transcript_path"] == f"/capture/sandbox/.claude/projects/-capture-workspace/{S}.jsonl"


def test_captured_records_validate_and_carry_the_tag_after_the_command():
    captured = _lines(CAPTURED)
    assert [r["request_id"] for r in captured] == [
        f"{S}:t0001", f"{S}:t0002", f"{S}:t0003", CHILD_RID, f"{S}:t0004", S]
    for record in captured:
        assert validate_record(record) == (True, ""), record["request_id"]
        assert record["attempt"] == 1 and "supersedes" not in record  # nothing was restated
    assert "tags" not in captured[0]  # turn 1 ended before /alr-tag
    assert all(r["tags"] == ["probe:e6"] for r in captured[1:])


# ------------------------------------------------------------ replay through hook mode


def test_replaying_the_hooks_reproduces_the_captured_records(monkeypatch, tmp_path):
    """The real Stop/SubagentStop/SessionEnd sequence over the final transcripts gives
    the captured records exactly (ids are deterministic), less the clock and the tags."""
    replayed = {r["request_id"]: r for r in _replay(monkeypatch, tmp_path)}
    captured = {r["request_id"]: r for r in _lines(CAPTURED)}
    assert set(replayed) == set(captured)
    moving = {"emitted_at", "tags", "provider"}  # provider is newer than the capture
    assert all("tags" not in r for r in replayed.values())  # no tag state in the replay
    assert {r.get("provider") for r in replayed.values()} == {"anthropic"}
    for rid, record in replayed.items():
        assert validate_record(record) == (True, ""), rid
        assert {k: v for k, v in record.items() if k not in moving} == {
            k: v for k, v in captured[rid].items() if k not in moving}, rid


# Capture-time observation (the recorder's snapshots are not committed): at each Stop the
# transcript had these many lines, and each turn's last assistant line is the line after that
# or later in the final file. So no Stop saw its turn's final line, yet the records are complete.
LINES_AT_STOP = [21, 36, 47, 60]
LAST_ASSISTANT_LINE = [22, 39, 49, 61]


def test_the_last_assistant_line_of_each_turn_lies_past_the_stop_snapshot():
    entries = [json.loads(x) for x in (REAL / f"{S}.jsonl").read_text(encoding="utf-8").split("\n") if x.strip()]
    last: dict[int, int] = {}
    turn = 0
    for line_no, entry in enumerate(entries, 1):
        if entry.get("type") == "user" and is_user_turn(entry):
            turn += 1
        elif entry.get("type") == "assistant":
            last[turn] = line_no
    assert [last[i] for i in (1, 2, 3, 4)] == LAST_ASSISTANT_LINE
    assert all(final > seen for final, seen in zip(LAST_ASSISTANT_LINE, LINES_AT_STOP))


def test_turn_tokens_equal_the_final_transcript():
    """The records (read by the kit hook ~100 ms after the recorder's snapshot) equal a parse
    of the final file: the Stop flush lag above lost nothing in this capture."""
    parsed = parse_turns(REAL / f"{S}.jsonl")
    captured = {r["request_id"]: r for r in _lines(CAPTURED)}
    emitted = [t for t in parsed.turns if t.llm_calls > 0]
    assert [t.index for t in emitted] == [1, 2, 3, 4]
    for turn in emitted:
        record = captured[f"{S}:t{turn.index:04d}"]
        assert record["tokens"] == turn.tokens and record["llm_calls"] == turn.llm_calls
    assert parsed.cost_state == pytest.approx(SESSION_COST, abs=1e-12)


def test_session_record_carries_the_harness_cost_turns_and_child_carry_none():
    captured = {r["request_id"]: r for r in _lines(CAPTURED)}
    session = captured[S]
    assert session["cost_usd"] == pytest.approx(SESSION_COST, abs=1e-12)
    assert session["pricing_source"] == "harness_reported" and session["turns"] == 4
    for rid, record in captured.items():
        if rid != S:
            assert record["cost_usd"] is None and record["pricing_source"] == "unknown", rid
            assert record["parent_inclusion"] == "cost_in_parent", rid


def test_the_subagent_links_to_the_turn_that_launched_it():
    child = {r["request_id"]: r for r in _lines(CAPTURED)}[CHILD_RID]
    assert child["parent_request_id"] == f"{S}:t0003"
    # its turn 1 is the task prompt plus a harness reminder line that opens turn 2: no calls
    assert child["tokens"] == {"input": 4, "output": 40, "cache_read": 9422, "cache_write": 10817}


def test_helper_subagent_stops_name_no_transcript_and_emit_nothing(monkeypatch, tmp_path):
    """Three SubagentStops carry agent_type "" and an agent_transcript_path that never
    exists (Claude Code's own side agents); alone they write no record and exit 0."""
    project = _project(tmp_path)
    sink = tmp_path / "records.jsonl"
    helpers = [e for n, e in _payloads() if n.endswith("-helper.json")]
    assert {e["agent_id"] for e in helpers} == HELPERS
    for event in helpers:
        assert event["agent_type"] == ""
        moved = _relocate(event, project)
        assert not Path(moved["agent_transcript_path"]).exists()
        assert _fire(monkeypatch, sink, moved) == 0
    assert not sink.exists() or _lines(sink) == []


def test_the_subagent_handback_is_a_prompt_and_its_own_turn():
    """The background subagent's report reached the parent as a UserPromptSubmit, and the
    transcript turn it opened is recorded like a typed one (origin_kind human)."""
    handback = json.loads((PAYLOADS / "11-UserPromptSubmit-handback.json").read_text())
    assert f'<agent-message from="{AGENT}">' in handback["prompt"]
    t4 = {r["request_id"]: r for r in _lines(CAPTURED)}[f"{S}:t0004"]
    assert t4["origin_kind"] == "human" and t4["llm_calls"] == 1


def test_the_real_tag_expansion_payload_sets_the_tag(tmp_path):
    event = json.loads((PAYLOADS / "03-UserPromptExpansion.json").read_text())
    out = json.loads(taghook.claude_response(event))
    # the command core answers; '/alr-tag probe:e6' is the rc-0.1a alias of 'add'
    assert out["decision"] == "block"
    assert out["reason"].startswith("alr tags: (none) → probe:e6 (from turn ")
    assert "deprecated" in out["reason"]
    assert taghook.tags_now("claude-code", S, "") == ["probe:e6"]


# ------------------------------------------------------------ stage 2: the resume

CONT = REAL / "continue"
SESSION_COST_AFTER = 0.24187930000000002  # the last cost-state after the resume (cumulative)


def test_the_resume_kept_the_session_id_and_only_appended():
    """`claude --continue` (2.1.296) wrote to the SAME session file under the same session id."""
    events = [json.loads(p.read_text()) for p in sorted((CONT / "hook-payloads").glob("*.json"))]
    assert [e["hook_event_name"] for e in events] == ["UserPromptSubmit", "Stop", "SubagentStop", "SessionEnd"]
    assert {e["session_id"] for e in events} == {S}
    assert events[0]["prompt"] == "Say OK in one word."
    assert {e["sessionId"] for e in _lines(CONT / f"{S}.appended.jsonl") if "sessionId" in e} == {S}


def test_replaying_the_resume_restates_the_session_record_exactly_once(monkeypatch, tmp_path):
    """Stage 1 replayed, then the appended lines and the resume's own hooks: the new turn is
    t0005 (the notice and /exit lines make no model call: no turn) and the session record is
    superseded once, attempt 2, with the cumulative harness cost. Equal to the capture."""
    _replay(monkeypatch, tmp_path)
    project = tmp_path / "projects" / "-capture-workspace"
    sink = tmp_path / "records.jsonl"
    with (project / f"{S}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write((CONT / f"{S}.appended.jsonl").read_text(encoding="utf-8"))
    for path in sorted((CONT / "hook-payloads").glob("*.json")):
        event = json.loads(path.read_text())
        if event["hook_event_name"] in HOOK_EVENTS:
            assert _fire(monkeypatch, sink, _relocate(event, project)) == 0
    replayed = _lines(sink)
    captured = renumber_capture(_lines(CAPTURED) + _lines(CONT / "records-emitted.jsonl"))
    moving = {"emitted_at", "tags", "provider"}  # provider is newer than the capture
    assert {r.get("provider") for r in replayed} == {"anthropic"}

    def keyed(records):  # the capture wrote the child before t0004, the replay after it
        return {(r["request_id"], r["attempt"]): {k: v for k, v in r.items() if k not in moving}
                for r in records}

    assert len(replayed) == len(captured) == 8
    assert keyed(replayed) == keyed(captured)

    first, again = [r for r in captured if r["request_id"] == S]
    assert again["attempt"] == 2 and again["supersedes"] == first["alr_id"]
    assert again["cost_usd"] == pytest.approx(SESSION_COST_AFTER, abs=1e-12)
    assert again["pricing_source"] == "harness_reported"
    resumed = [r for r in captured if r["request_id"] == f"{S}:t0005"]
    assert len(resumed) == 1 and resumed[0]["attempt"] == 1
    assert sum(1 for r in captured if r.get("supersedes")) == 1  # nothing else restated


def test_the_session_tag_survives_the_resume():
    """Same session id, so the session tag layer still applies after --continue."""
    assert all(r["tags"] == ["probe:e6"] for r in _lines(CONT / "records-emitted.jsonl"))
