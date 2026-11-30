"""Hermes plugin wiring: ``pre_llm_call`` fixes the eager index and
journals the turn start; the three commands are native plugin commands.

The real 0.21.6 capture predates the ``pre_llm_call`` registration, so
``eager_index_support.with_pre_llm_calls`` puts one before each turn's first non-auxiliary event
(a separate capture shows the real hook fires once per turn). Commands are run between hooks through
``AlrEmitObserver.run_command``, the method the plugin's ``register_command`` handlers call.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import commands, validate_record
from alr_emit.about import banner
from alr_emit.adapters.hermes import EXTENSION_FIELD, AlrEmitObserver
from alr_emit.session import SessionStore
from eager_index_support import eager_hermes_indexes, with_pre_llm_calls
from reserved_key_support import (
    assert_one_value_per_reserved_key,
    assert_shipped_schemas_accept,
    journal_two_values,
)
from test_hermes_hooks import SHIM, ListSink, _decode, _hook_table
from test_hermes_real_0216 import _real_doc

ROOT = "20261012_123849_b68d71"
CHILDREN = ("20261012_123951_5a7688", "20261012_123951_12927f")


def _table(obs: AlrEmitObserver) -> dict:
    table = _hook_table(obs)
    table["pre_llm_call"] = obs.start_turn
    return table


def _fire(obs: AlrEmitObserver, events: list[dict]) -> None:
    table = _table(obs)
    for event in events:
        table[event["hook"]](**_decode(json.loads(json.dumps(event["kwargs"]))))


def _own(record: dict) -> str:
    ext = record.get(EXTENSION_FIELD)
    child = ext.get("child_session_id") if isinstance(ext, dict) else None
    return child or record.get("session_id")


def _observer() -> tuple[AlrEmitObserver, ListSink]:
    sink = ListSink()
    return AlrEmitObserver(agent_id="capture", record_sink=sink), sink


def _events() -> list[dict]:
    return with_pre_llm_calls(_real_doc()["events"])


@needs_real_captures
def test_every_started_turn_carries_its_start_order_index_and_the_marker():
    obs, sink = _observer()
    events = _events()
    _fire(obs, events)
    obs.flush_all()
    eager = eager_hermes_indexes(events)
    turns = [r for r in sink.records if "turn_index" in r]
    assert turns and all(r["turn_index_space"] == "eager" for r in turns)
    assert {(_own(r), r["turn_index"]) for r in turns} == {(s, n) for (s, _t), n in eager.items()}
    aux = [r for r in sink.records if str(r.get("task_class", "")).startswith("aux")]
    assert aux and all("turn_index" not in r and "turn_index_space" not in r for r in aux)
    assert all(validate_record(r) == (True, "") for r in sink.records)


@needs_real_captures
def test_each_turn_start_is_journalled_with_its_turn_id():
    obs, _sink = _observer()
    events = _events()
    _fire(obs, events)
    eager = eager_hermes_indexes(events)
    for session in {s for s, _t in eager}:
        journal = SessionStore("hermes", session).turns()
        assert {(x["n"], x["prompt_id"]) for x in journal} == {
            (n, t) for (s, t), n in eager.items() if s == session}


@needs_real_captures
def test_a_turn_started_first_but_flushed_last_keeps_its_index_with_pre_llm_call():
    events = [e for e in _real_doc()["events"] if e["kwargs"].get("session_id") == ROOT
              and e["hook"] in ("post_api_request", "post_llm_call")]
    turn_a, turn_b = list(dict.fromkeys(e["kwargs"]["turn_id"] for e in events))[:2]
    pick = {t: [copy.deepcopy(e) for e in events if e["kwargs"]["turn_id"] == t]
            for t in (turn_a, turn_b)}
    for group in pick.values():
        for e in group:
            if e["hook"] == "post_llm_call":
                e["kwargs"]["request_id"] = e["kwargs"]["turn_id"]
    api = {t: [e for e in g if e["hook"] == "post_api_request"] for t, g in pick.items()}
    flush = {t: [e for e in g if e["hook"] == "post_llm_call"] for t, g in pick.items()}
    obs, sink = _observer()
    _fire(obs, with_pre_llm_calls(api[turn_a] + api[turn_b] + flush[turn_b] + flush[turn_a]))
    got = {r["request_id"]: (r["turn_index"], r["turn_index_space"]) for r in sink.records}
    assert got == {turn_a: (1, "eager"), turn_b: (2, "eager")}


@needs_real_captures
def test_without_pre_llm_call_the_index_is_start_order_but_unmarked():
    obs, sink = _observer()
    _fire(obs, _real_doc()["events"])
    obs.flush_all()
    turns = [r for r in sink.records if "turn_index" in r]
    assert turns and all("turn_index_space" not in r for r in turns)


def _split_at_second_root_turn(events: list[dict]) -> int:
    starts = [i for i, e in enumerate(events)
              if e["hook"] == "pre_llm_call" and e["kwargs"]["session_id"] == ROOT]
    return starts[1]


@needs_real_captures
def test_a_command_between_turns_tags_the_next_turn_and_opens_none():
    events = _events()
    cut = _split_at_second_root_turn(events)
    obs, sink = _observer()
    assert obs.run_command("alr-tag", "add x").startswith("alr: refused (no_session)")
    _fire(obs, events[:cut])
    answer = obs.run_command("alr-tag", "add team:alpha")
    assert answer == "alr tags: (none) → team:alpha (from turn 2)"
    assert obs.run_command("alr-tag", "add team:alpha") == "alr tags: unchanged (team:alpha)"
    assert [x["n"] for x in SessionStore("hermes", ROOT).turns()] == [1]  # the command: no turn
    _fire(obs, events[cut:])
    obs.flush_all()
    root = sorted((r for r in sink.records if "turn_index" in r and _own(r) == ROOT),
                  key=lambda r: r["turn_index"])
    assert "tags" not in root[0]
    assert all(r["tags"] == ["team:alpha"] for r in root[1:])
    # the delegated children were spawned in turn 3, after the change: they inherit it
    kids = [r for r in sink.records if _own(r) in CHILDREN]
    assert kids and all(r["tags"] == ["team:alpha"] for r in kids)
    for child in CHILDREN:
        state = SessionStore("hermes", child).load("personal")
        assert state["inherited_from"]["session_id"] == ROOT
    changes = SessionStore("hermes", ROOT).changes()
    assert len(changes) == 1 and changes[0]["effective_from_turn"] == 2


@needs_real_captures
def test_turns_journalled_with_two_values_of_a_reserved_key_are_emitted_with_the_later(
        monkeypatch, capsys):
    """Journal lines from an older release hold two ``project:`` values: every root turn
    and every delegated child carries the later one (SPEC 2.3), and the shipped schemas
    accept every record."""
    journal_two_values(monkeypatch)
    events = _events()
    cut = _split_at_second_root_turn(events)
    obs, sink = _observer()
    _fire(obs, events[:cut])
    assert obs.run_command("alr-tag", "add team:alpha").startswith("alr tags: (none) → team:alpha")
    _fire(obs, events[cut:])
    obs.flush_all()
    assert SessionStore("hermes", ROOT).turns()[0]["tags"] == ["project:alpha", "project:beta"]
    root = sorted((r for r in sink.records if "turn_index" in r and _own(r) == ROOT),
                  key=lambda r: r["turn_index"])
    assert root[0]["tags"] == ["project:beta"]
    assert all(r["tags"] == ["team:alpha", "project:beta"] for r in root[1:])
    kids = [r for r in sink.records if _own(r) in CHILDREN]
    assert kids and all(r["tags"] == ["team:alpha", "project:beta"] for r in kids)
    for record in sink.records:
        assert_one_value_per_reserved_key(record)
    assert_shipped_schemas_accept(sink.records)
    assert "project: holds one value; 'project:beta' replaces 'project:alpha'" in capsys.readouterr().err


@needs_real_captures
def test_status_and_turns_answer_inline():
    obs, _sink = _observer()
    events = _events()
    _fire(obs, events[:_split_at_second_root_turn(events)])
    assert obs.run_command("alr-ctl", "").startswith(f"{banner()} · emitting · session {ROOT} · "
                                                     "harness hermes")
    assert obs.run_command("alr-turns", "").startswith("#  started")
    assert obs.run_command("alr-tag", "a\nb").startswith("alr: refused (usage)")


@needs_real_captures
def test_a_stopped_personal_session_records_its_gap_not_its_turns():
    events = _events()
    cut = _split_at_second_root_turn(events)
    obs, sink = _observer()
    _fire(obs, events[:cut])
    assert obs.run_command("alr-ctl", "stop lunch").startswith("alr: stopped")
    _fire(obs, events[cut:])
    obs.flush_all()
    root = [r for r in sink.records if "turn_index" in r and _own(r) == ROOT]
    assert [r["turn_index"] for r in root] == [1]
    gap = [x for x in SessionStore("hermes", ROOT).turns() if x["emitting"] is False]
    assert gap and all(x["unmetered"] == "lunch" for x in gap)


@pytest.fixture
def managed(monkeypatch):
    cfg = Path(os.environ["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('profile = "managed"\n', encoding="utf-8")
    monkeypatch.setenv("ALR_PROFILE", "personal")


@pytest.mark.parametrize("name,args,refusal", [
    ("alr-ctl", "stop", commands.MANAGED_STOP_REFUSAL),
    ("alr-ctl", "config transmit true", "alr config: refused (config_locked_managed)"),
])
def test_the_managed_protections_hold_through_the_native_commands(managed, name, args, refusal):
    obs, _sink = _observer()
    assert obs.run_command(name, args, session_id=ROOT).startswith(refusal)
    assert SessionStore("hermes", ROOT).changes() == []


def test_the_plugin_registers_the_commands_and_their_handlers_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    import atexit

    monkeypatch.setattr(atexit, "register", lambda *_: None)
    spec = importlib.util.spec_from_file_location("alr_emit_hermes_shim_replay", SHIM)
    module = importlib.util.module_from_spec(spec)
    sys.modules["alr_emit_hermes_shim_replay"] = module
    try:
        spec.loader.exec_module(module)

        class Ctx:
            def __init__(self) -> None:
                self.hooks: dict = {}
                self.commands: dict = {}

            def register_hook(self, name, callback):
                self.hooks[name] = callback

            def register_command(self, name, handler):
                self.commands[name] = handler

        ctx = Ctx()
        module.register(ctx)
        ctx.hooks["pre_llm_call"](turn_id="t1", session_id="s1")
        # the argument text in each form a host may pass it
        assert ctx.commands["alr-tag"]("add a") == "alr tags: (none) → a (from turn 2)"
        assert ctx.commands["alr-tag"](args="add b") == "alr tags: a → a b (from turn 2)"
        assert ctx.commands["alr-tag"](args=["rm", "b"]) == "alr tags: a b → a (from turn 2)"
        assert ctx.commands["alr-ctl"]().startswith(f"{banner()} · emitting · session s1")
    finally:
        sys.modules.pop("alr_emit_hermes_shim_replay", None)


# A live run (Hermes 2026.9.24): a late post_auxiliary_call naming an emitted turn
SESSION_B = "20261020_075711_fcd547"
TURN_1 = f"{SESSION_B}:{SESSION_B}:f2f36309"
_USAGE = {"input_tokens": 10, "output_tokens": 5}


def _turn_one_then_tag(obs: AlrEmitObserver, sink) -> None:
    obs.start_turn(turn_id=TURN_1, session_id=SESSION_B)
    obs.capture_api_usage(turn_id=TURN_1, session_id=SESSION_B, usage=_USAGE, model="m",
                          started_at=1760965153.5, ended_at=1760965159.3)
    obs.flush_turn(turn_id=TURN_1, session_id=SESSION_B)
    assert len(sink.records) == 1 and "tags" not in sink.records[0]
    assert obs.run_command("alr-tag", "add probe:b") == "alr tags: (none) → probe:b (from turn 2)"


def _late_aux(obs: AlrEmitObserver, turn_id: str) -> None:
    obs.capture_auxiliary_usage(turn_id=turn_id, session_id=SESSION_B, api_request_id="aux-req-1",
                                aux_task="title_generation", usage=_USAGE, model="m",
                                started_at=1760965155.9, ended_at=1760965164.3)


def test_a_late_aux_record_takes_its_own_emitted_turns_tags_not_a_tag_set_after_it():
    obs, sink = _observer()
    _turn_one_then_tag(obs, sink)
    _late_aux(obs, TURN_1)
    aux = sink.records[1]
    assert aux["request_id"] == "aux-req-1" and aux["task_class"] == "aux:title_generation"
    assert "turn_index" not in aux
    assert "tags" not in aux  # turn 1's tags (none), never probe:b (effective from turn 2)
    assert validate_record(aux) == (True, "")


def test_a_late_aux_record_naming_an_unremembered_turn_takes_the_tags_in_force_now():
    obs, sink = _observer()
    _turn_one_then_tag(obs, sink)
    _late_aux(obs, f"{SESSION_B}:{SESSION_B}:00000000")  # never seen: folds into a new open turn
    _late_aux(obs, "")  # no turn named: its own record, tags now
    obs.flush_all()
    assert [r.get("tags") for r in sink.records[1:]] == [["probe:b"], ["probe:b"]]


def test_a_late_aux_record_of_a_tagged_turn_keeps_that_turns_tags_after_they_change():
    obs, sink = _observer()
    _turn_one_then_tag(obs, sink)
    turn_2 = f"{SESSION_B}:{SESSION_B}:a1b2c3d4"
    obs.start_turn(turn_id=turn_2, session_id=SESSION_B)
    obs.capture_api_usage(turn_id=turn_2, session_id=SESSION_B, usage=_USAGE, model="m")
    obs.flush_turn(turn_id=turn_2, session_id=SESSION_B)
    assert sink.records[1]["tags"] == ["probe:b"]
    assert obs.run_command("alr-tag", "rm probe:b").startswith("alr tags: probe:b → (none)")
    _late_aux(obs, turn_2)
    assert sink.records[2]["tags"] == ["probe:b"]
