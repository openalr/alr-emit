"""Claude Code: a session keeps the turn numbering its records were written under.

Turns already emitted keep their ``request_id``s: the numbering is pinned per
session, so a backfill over a session first emitted under the earlier rule
(every prompt took an index) restates nothing and duplicates nothing.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from capture_support import needs_real_captures
from cc_support import S as SID
from cc_support import append, assistant, hook, records, user, write

from alr_emit import commands, taghook
from alr_emit.adapters.claude_code import main
from alr_emit.session import SessionStore

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REAL = PACKAGE_ROOT / "fixtures" / "claude-code" / "real-tui-2.1.296"
CONT = REAL / "continue"
S = "a166a7f5-0707-4ae9-a747-0d3556628c3c"


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _current(recs: list[dict]) -> list[dict]:
    replaced = {r.get("supersedes") for r in recs if r.get("supersedes")}
    return [r for r in recs if r["alr_id"] not in replaced]


def _output(recs: list[dict]) -> int:
    return sum((r.get("tokens") or {}).get("output", 0) for r in _current(recs))


def _capture_root(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    project = root / "-capture-workspace"
    project.mkdir(parents=True)
    text = (REAL / f"{S}.jsonl").read_text(encoding="utf-8")
    text += (CONT / f"{S}.appended.jsonl").read_text(encoding="utf-8")
    (project / f"{S}.jsonl").write_text(text, encoding="utf-8")
    shutil.copytree(REAL / S, project / S)
    return root


@needs_real_captures
def test_a_backfill_over_a_sink_numbered_by_the_earlier_rule_keeps_each_turn_once(tmp_path):
    root = _capture_root(tmp_path)
    sink = tmp_path / "records.jsonl"
    before = _lines(REAL / "records-emitted.jsonl") + _lines(CONT / "records-emitted.jsonl")
    sink.write_text("".join(json.dumps(r) + "\n" for r in before), encoding="utf-8")
    assert f"{S}:t0009" in {r["request_id"] for r in before}

    assert main(["--sink", str(sink), "--agent-id", "capture", "backfill", str(root)]) == 0

    after = _lines(sink)
    current = _current(after)
    ids = [r["request_id"] for r in current]
    assert len(ids) == len(set(ids)), ids  # one current record per request
    turns = sorted(i for i in ids if ":sub:" not in i and i != S)
    assert turns == [f"{S}:t000{n}" for n in (1, 2, 3, 4, 9)]
    assert _output(before) == _output(after) == 944
    assert len(after) == len(before)  # nothing restated, nothing new


@needs_real_captures
def test_a_fresh_backfill_numbers_by_the_current_rule(tmp_path):
    root = _capture_root(tmp_path)
    sink = tmp_path / "records.jsonl"
    assert main(["--sink", str(sink), "--agent-id", "capture", "backfill", str(root)]) == 0
    ids = {r["request_id"] for r in _lines(sink)}
    assert f"{S}:t0005" in ids and f"{S}:t0009" not in ids
    assert _output(_lines(sink)) == 944


def _cost_lines(n: int, pid: str) -> list[dict]:
    return [user(n, pid, "<local-command-caveat>ran directly</local-command-caveat>", isMeta=True),
            user(n, pid, "<command-name>/cost</command-name>"),
            user(n, pid, "<local-command-stdout>$0.01</local-command-stdout>")]


def _old_state() -> None:
    """A session state written before the numbering was pinned (no field)."""
    store = SessionStore("claude-code", SID)
    state = store.fresh("personal")
    store.save(state)
    assert commands.NUMBERING_FIELD not in json.loads(store.state_path.read_text())


def test_a_session_journalled_before_the_pin_keeps_every_prompt_numbering(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    _old_state()
    t = tmp_path / "p" / f"{SID}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5), *_cost_lines(3, "p2"))
    event = {"hook_event_name": "UserPromptSubmit", "session_id": SID, "transcript_path": str(t),
             "cwd": str(tmp_path), "prompt_id": "p3", "prompt": "next"}
    assert taghook.claude_response(event) is None
    assert sorted(commands.live_journal(SessionStore("claude-code", SID))) == [5]
    append(t, user(4, "p3", "next"), assistant(5, "m2", "ok", 6))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p3", last_assistant_message="ok")
    rec = {r["request_id"]: r for r in records(tmp_path / "sink" / "r.jsonl")}
    assert f"{SID}:t0005" in rec and rec[f"{SID}:t0005"]["turn_index_space"] == "eager"


def test_a_new_session_pins_the_model_call_numbering(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    t = tmp_path / "p" / f"{SID}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5), *_cost_lines(3, "p2"))
    event = {"hook_event_name": "UserPromptSubmit", "session_id": SID, "transcript_path": str(t),
             "cwd": str(tmp_path), "prompt_id": "p3", "prompt": "next"}
    taghook.claude_response(event)
    state = json.loads(SessionStore("claude-code", SID).state_path.read_text())
    assert state[commands.NUMBERING_FIELD] == commands.NUMBERING_CALL
    append(t, user(4, "p3", "next"), assistant(5, "m2", "ok", 6))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p3", last_assistant_message="ok")
    ids = {r["request_id"] for r in records(tmp_path / "sink" / "r.jsonl")}
    assert ids == {f"{SID}:t0001", f"{SID}:t0002"}


def test_records_already_in_the_sink_win_over_a_new_pin_and_repin_it(monkeypatch, tmp_path):
    """A session whose records an earlier release wrote (no state then) and whose
    state this release created: the records decide, and the state is re-pinned."""
    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    t = tmp_path / "p" / f"{SID}.jsonl"
    write(t, user(1, "p1", "hello"), assistant(2, "m1", "hi", 5), *_cost_lines(3, "p2"),
          user(4, "p3", "next"), assistant(5, "m2", "ok", 6))
    sink = tmp_path / "sink" / "r.jsonl"
    from alr_emit.adapters import claude_code as cc

    legacy = cc.parse_turns(t, numbering=commands.NUMBERING_LEGACY)
    old = [cc._turn_record(turn, request_id=cc.turn_request_id(SID, turn.index), session_id=SID,
                           parent_request_id=SID, with_index=True, agent_id="a1", attempt=1,
                           supersedes=None, fallback_version=None)
           for turn in legacy.emittable]
    sink.parent.mkdir(parents=True)
    sink.write_text("".join(json.dumps(r) + "\n" for r in old), encoding="utf-8")
    store = SessionStore("claude-code", SID)
    state = store.fresh("personal")
    state[commands.NUMBERING_FIELD] = commands.NUMBERING_CALL
    store.save(state)
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p3", last_assistant_message="ok")
    assert [r["request_id"] for r in records(sink)] == [f"{SID}:t0001", f"{SID}:t0005"]
    assert json.loads(store.state_path.read_text())[commands.NUMBERING_FIELD] == \
        commands.NUMBERING_LEGACY
