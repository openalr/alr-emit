"""Grok TUI hook wiring: the real blocked-tag capture replayed through
the ONE ``UserPromptSubmit`` dispatcher and the emit hooks.

``fixtures/grok-tui/real-1.0.50/blocked-tag`` holds the session files and 12 of the hooks it
fired; the three blocked ``/alr-tag probe:e6`` submits (turnNumbers 2-4, ``modelCalls`` 0) were
answered by the rc-0.1a hook and are not in the capture, so they are put back between payloads
03 and 04. The ``SubagentStart`` payload is the shape a live run recorded
(``sessionId`` = parent, ``subagentId`` = child); it was not captured here and is synthesized
before the child's first prompt. ``usage.json`` is staged so each Stop sees the turns started by
then.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import commands, taghook, validate_record
from alr_emit.adapters import grok_tui
from alr_emit.session import SessionStore

pytestmark = needs_real_captures


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIX = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50" / "blocked-tag"
HOOKS = FIX / "hook-payloads"
PARENT = "01a13f74-12f5-7841-b5c6-00675eac68c7"
CHILD = "01a13f75-ac9e-7d92-84dd-85c4366f5052"
CHILD_RID = f"{PARENT}:sub:{CHILD}:t0001"
MOVING = {"emitted_at", "tags", "turn_index_space", "alr_id", "attempt"}


def _payload(name: str) -> dict:
    return json.loads((HOOKS / name).read_text(encoding="utf-8"))


def _blocked(prompt: str) -> dict:
    event = _payload("04-UserPromptSubmit.json")
    return {**event, "prompt": prompt, "promptId": f"blocked-{prompt}"}


def _subagent_start() -> dict:
    return {"hookEventName": "subagent_start", "hook_event_name": "SubagentStart",
            "sessionId": PARENT, "session_id": PARENT, "subagentId": CHILD,
            "cwd": "/capture/cwd", "description": "<synthetic>"}


def _sequence() -> list[dict]:
    names = sorted(p.name for p in HOOKS.glob("*.json"))
    out = []
    for name in names:
        if name.startswith("04-"):
            out += [_blocked(" /alr-tag probe:e6")] * 3  # typed three times, as captured
        if name.startswith("07-"):
            out.append(_subagent_start())
        out.append(_payload(name))
    return out


class Replay:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.mp = monkeypatch
        self.home = tmp_path / "grok-home"
        shutil.copytree(FIX / "grok-home", self.home)
        self.usage = self.home / "sessions" / "%2Fcapture%2Fcwd" / PARENT / "usage.json"
        self.final = json.loads(self.usage.read_text(encoding="utf-8"))
        # Grok registers a child when it spawns it: hide the registry until SubagentStart.
        self.registry = self.usage.parent / "subagents"
        self.hidden = tmp_path / "hidden-subagents"
        self.registry.rename(self.hidden)
        self.sink = tmp_path / "sink.jsonl"
        self.answers: list[str] = []
        self.started = 0

    def _stage(self, turns: int) -> None:
        doc = dict(self.final)
        doc["turns"] = self.final["turns"][:turns]
        self.usage.write_text(json.dumps(doc), encoding="utf-8")

    def fire(self, event: dict) -> None:
        kind = taghook._grok_kind(event)
        if (kind == "subagentstart" or event.get("subagentType")) and self.hidden.exists():
            self.hidden.rename(self.registry)
        if kind in ("stop", "sessionend"):
            self._stage(self.started)
            self.mp.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
            assert grok_tui.main(["--sink", str(self.sink), "--grok-home", str(self.home),
                                  "--agent-id", "t"]) == 0
            return
        if kind == "userpromptsubmit" and not event.get("subagentType"):
            self.started += 1  # every root submit takes Grok's next turnNumber
        out = taghook.grok_response(event)
        if out is not None:
            self.answers.append(json.loads(out)["reason"])

    def run(self, events: list[dict] | None = None) -> None:
        for event in _sequence() if events is None else events:
            self.fire(event)

    def records(self) -> dict[str, dict]:
        lines = self.sink.read_text(encoding="utf-8").splitlines() if self.sink.exists() else []
        out: dict[str, dict] = {}
        for line in lines:
            r = json.loads(line)
            out[r["request_id"]] = r  # the current record per request
        return out


@pytest.fixture
def replay(tmp_path, monkeypatch) -> Replay:
    return Replay(tmp_path, monkeypatch)


def _store(sid: str = PARENT) -> SessionStore:
    return SessionStore("grok-cli", sid)


def _indexed(sid: str = PARENT) -> list[dict]:
    """The journal's turn lines (a command the hook answered is a line with no index)."""
    return [x for x in _store(sid).turns() if "n" in x]


def test_real_turns_are_numbered_consecutively_and_journalled_with_their_prompt_id(replay):
    replay.run()
    journal = _indexed()
    assert [x["n"] for x in journal] == [1, 2, 3]  # the three blocked submits took no index
    assert [x["prompt_id"] for x in journal] == [
        _payload(n)["promptId"] for n in ("02-UserPromptSubmit.json", "04-UserPromptSubmit.json",
                                          "06-UserPromptSubmit.json")]
    real = [t for t in replay.final["turns"] if t["modelCalls"]]
    assert [x["n"] for x in journal] == list(range(1, len(real) + 1))  # never 0-based
    assert _store().turns() and _store(CHILD).turns() == []  # the child's own submit: not a root turn


def test_root_turns_carry_the_eager_marker_and_their_turn_start_tags(replay):
    replay.run()
    recs = replay.records()
    rid = {1: f"{PARENT}:t0001", 2: f"{PARENT}:t0005", 3: f"{PARENT}:t0006"}  # Grok's numbers
    assert set(recs) == {*rid.values(), CHILD_RID}
    for n in (1, 2, 3):
        r = recs[rid[n]]
        assert r["turn_index"] == n and r["turn_index_space"] == "eager"
    assert "tags" not in recs[rid[1]]
    assert recs[rid[2]]["tags"] == recs[rid[3]]["tags"] == ["probe:e6"]
    child = recs[CHILD_RID]
    assert "turn_index" not in child and "turn_index_space" not in child
    assert child["tags"] == ["probe:e6"]  # inherited at SubagentStart
    assert all(validate_record(r) == (True, "") for r in recs.values())


def test_the_figures_are_the_adapters_less_tags_and_the_marker(replay):
    replay.run()
    plain = {r["request_id"]: r for r in grok_tui.session_records(
        replay.home / "sessions" / "%2Fcapture%2Fcwd" / PARENT, children=True, agent_id="t")}
    got = replay.records()
    assert set(got) == set(plain)
    for rid, record in got.items():
        assert {k: v for k, v in record.items() if k not in MOVING} == {
            k: v for k, v in plain[rid].items() if k not in MOVING}, rid


def test_the_blocked_command_and_its_resends_write_one_record(replay):
    replay.run()
    first, *resends = replay.answers
    assert first.startswith("alr tags: (none) → probe:e6 (from turn 2)")
    assert all(a.startswith("alr tags: unchanged (probe:e6)") for a in resends) and len(resends) == 2
    changes = _store().changes()
    assert len(changes) == 1 and changes[0]["effective_from_turn"] == 2 and changes[0]["seq"] == 1
    assert _store().load("personal")["next_turn"] == 4


def test_subagent_start_inherits_once_and_a_child_state_wins(replay):
    events = _sequence()
    spawn = next(i for i, e in enumerate(events) if taghook._grok_kind(e) == "subagentstart")
    replay.run(events[:spawn + 1])
    child = _store(CHILD).load("personal")
    assert child["tags"] == ["probe:e6"] and child["inherited_from"]["session_id"] == PARENT
    # a resent spawn hook, after the parent changed, does not overwrite the child
    replay.fire({**_blocked("/alr-tag add later:x")})
    assert taghook.inherit("grok-cli", PARENT, CHILD, cwd="/capture/cwd") is False
    assert _store(CHILD).load("personal")["tags"] == ["probe:e6"]


def test_without_a_spawn_hook_the_child_takes_the_parent_turns_journal_line(replay):
    replay.run([e for e in _sequence() if taghook._grok_kind(e) != "subagentstart"])
    child = replay.records()[CHILD_RID]
    assert child["tags"] == ["probe:e6"] and "turn_index_space" not in child


@pytest.mark.parametrize("prompt", ["/alr-ctl status", "/alr-turns 3", "alr-turns 2", "/alr-tag",
                                    "alr-ctl: status"])
def test_every_delivered_form_is_blocked_with_the_answer(replay, prompt):
    """Each delivered form reaches the ONE hook and is blocked."""
    out = json.loads(taghook.grok_response(_blocked(prompt)))
    assert set(out) == {"decision", "reason"} and out["decision"] == "block"
    assert out["reason"].startswith("alr")
    assert _indexed() == []  # a command is not a journalled turn ...
    assert _store().load("personal")["next_turn"] == 1  # ... and it took no index


@pytest.fixture
def managed(monkeypatch):
    cfg = Path(os.environ["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('profile = "managed"\n', encoding="utf-8")
    monkeypatch.setenv("ALR_PROFILE", "personal")


@pytest.mark.parametrize("prompt,refusal", [
    ("/alr-ctl stop", commands.MANAGED_STOP_REFUSAL),
    ("/alr-ctl stop now", commands.MANAGED_STOP_REFUSAL),
    ("/alr-ctl config destination x", "alr config: refused (config_locked_managed)"),
])
def test_the_managed_protections_hold_through_the_grok_dispatcher(managed, prompt, refusal):
    out = json.loads(taghook.grok_response(_blocked(prompt)))
    assert out["reason"].startswith(refusal)
    assert _store().changes() == []
    assert _store().load("managed")["emitting"] is True


def test_a_command_takes_no_index_and_the_first_real_turn_is_one(replay):
    """Seven commands, then a real prompt: that prompt is turn 1, not turn 8."""
    for prompt in ("/alr-ctl status", "/alr-turns", "/alr-tag add probe:e6", "/alr-tag add probe:e6",
                   "/alr-ctl status", "alr-turns 2", "/alr-tag rm probe:e6"):
        replay.fire(_blocked(prompt))
    assert _indexed() == []
    assert len([x for x in _store().turns() if x.get("blocked")]) == 7  # the submit order
    assert _store().load("personal")["next_turn"] == 1
    replay.fire(_payload("02-UserPromptSubmit.json"))
    replay.fire(_payload("04-UserPromptSubmit.json"))
    assert [x["n"] for x in _indexed()] == [1, 2]
    assert _store().load("personal")["next_turn"] == 3


def test_the_emitted_turns_are_numbered_by_real_turns_whatever_grok_counted(replay):
    """Grok keeps each blocked prompt in usage.json (turnNumber 2-4); the record index skips them."""
    replay.run()
    numbers = [t["turnNumber"] for t in replay.final["turns"]]
    assert numbers == [1, 2, 3, 4, 5, 6]
    recs = replay.records()
    assert sorted(r["turn_index"] for r in recs.values() if "turn_index" in r) == [1, 2, 3]
    assert {r["request_id"] for r in recs.values() if "turn_index" in r} == {
        f"{PARENT}:t0001", f"{PARENT}:t0005", f"{PARENT}:t0006"}  # the ids are Grok's numbers
