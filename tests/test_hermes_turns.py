"""Hermes observer: turn grain (turn_index, per-turn child records, resume)."""

from __future__ import annotations

import json
from pathlib import Path

from alr_emit import validate_record
from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.sink import JsonlSink

from capture_support import needs_real_captures
from test_hermes_hooks import ListSink, _hook_table, _decode, _record_token_total
from test_hermes_real_0216 import _real_doc, _real_records

OLD_TOTALS = {
    "input": 94439, "output": 7696,  # 5796 completion + 1900 reasoning (xAI)
    "cache_read": 100864, "cache_write": 0,
    "reasoning": 1900,
}


def _replay_into(sink, **kwargs) -> AlrEmitObserver:
    obs = AlrEmitObserver(agent_id="capture", record_sink=sink, **kwargs)
    table = _hook_table(obs)
    for event in _real_doc()["events"]:
        table[event["hook"]](**_decode(json.loads(json.dumps(event["kwargs"]))))
    obs.flush_all()
    return obs


def _read(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def _usage(n: int = 1) -> dict:
    return {"input_tokens": n, "output_tokens": 1}


def _turn(obs, session, turn_id=None, **flush):
    obs.capture_api_usage(turn_id=turn_id or session, session_id=session, usage=_usage())
    obs.flush_turn(turn_id=turn_id or session, session_id=session, **flush)


# ------------------------------------------------------ the real capture

@needs_real_captures
def test_real_capture_turn_grain(tmp_path):
    path = tmp_path / "records.jsonl"
    _replay_into(JsonlSink(path))
    records = _read(path)
    for r in records:
        ok, reason = validate_record(r)
        assert ok, reason
        assert r.get("attempt", 1) == 1
        assert "hermes_subagent" not in r or "attempt" not in r
        assert r["cost_usd"] is None
    events = _real_doc()["events"]
    first = events[0]["kwargs"]["session_id"]
    second = events[-1]["kwargs"]["session_id"]
    children = {
        e["kwargs"]["child_session_id"] for e in events if e["hook"] == "subagent_start"
    }
    assert len(children) == 2

    def turns_of(session):
        return [
            r for r in records
            if r.get("session_id") == session and "hermes_subagent" not in r
            and not r["request_id"].startswith("aux-")
        ]

    assert [r["turn_index"] for r in turns_of(first)] == list(range(1, len(turns_of(first)) + 1))
    assert len(turns_of(first)) >= 3
    assert [r["turn_index"] for r in turns_of(second)][0] == 1
    delegating = next(
        r for r in turns_of(first) if r.get("tool_calls") == [{"name": "delegate_task", "count": 1}]
    )
    found = {}
    for r in records:
        ext = r.get("hermes_subagent")
        if not ext:
            continue
        child = ext["child_session_id"]
        found[child] = r
        assert r["request_id"] == f"{first}:sub:{child}:t0001"
        assert r["session_id"] == first
        assert r["turn_index"] == 1
        assert r["parent_request_id"] == delegating["request_id"]
        assert r["parent_inclusion"] == "separate"
        assert "parent_turn" not in ext  # linked via parent_turn_id, not inferred
    assert set(found) == children
    for r in records:
        if r["request_id"].startswith("aux-"):
            assert "turn_index" not in r
    assert any(r["request_id"].startswith("aux-") for r in records)
    assert _record_token_total(records) == OLD_TOTALS
    assert _record_token_total(_real_records()) == OLD_TOTALS
    assert len(records) == len(_real_records())


# ----------------------------------------------------- children, in detail

def test_child_with_two_turns_gets_two_records(tmp_path):
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    obs.capture_api_usage(turn_id="r", session_id="root", usage=_usage())
    obs.link_subagent(parent_session_id="root", child_session_id="kid")
    _turn(obs, "kid", "k1")
    _turn(obs, "kid", "k2")
    obs.close_subagent(parent_session_id="root", child_session_id="kid")
    obs.flush_turn(turn_id="r", session_id="root")
    kids = [r for r in sink.records if "hermes_subagent" in r]
    root = next(r for r in sink.records if "hermes_subagent" not in r)
    assert [r["request_id"] for r in kids] == ["root:sub:kid:t0001", "root:sub:kid:t0002"]
    assert [r["turn_index"] for r in kids] == [1, 2]
    assert {r["parent_request_id"] for r in kids} == {root["request_id"]}
    assert all(r["parent_inclusion"] == "separate" and "attempt" not in r for r in kids)
    assert root["turn_index"] == 1
    for r in sink.records:
        assert validate_record(r)[0]


def test_caller_supplied_request_id_of_the_parent_is_kept_without_children():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    _turn(obs, "s", request_id="mine")
    assert sink.records[0]["request_id"] == "mine"
    assert sink.records[0]["turn_index"] == 1


def test_nested_child_links_to_the_immediate_parents_open_child_turn():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    obs.capture_api_usage(turn_id="r", session_id="root", usage=_usage())
    obs.link_subagent(parent_session_id="root", child_session_id="a1")
    _turn(obs, "a1", "a1-first")  # a1's turn 1, already emitted
    obs.capture_api_usage(turn_id="a1-second", session_id="a1", usage=_usage())
    obs.link_subagent(parent_session_id="a1", child_session_id="b1")
    _turn(obs, "b1")
    obs.flush_turn(turn_id="a1-second", session_id="a1")
    obs.flush_turn(turn_id="r", session_id="root")
    by_request = {r["request_id"]: r for r in sink.records}
    assert "root:sub:a1:t0002" in by_request
    nested = by_request["root:sub:b1:t0001"]
    assert nested["parent_request_id"] == "root:sub:a1:t0002"
    assert nested["session_id"] == "root"
    assert nested["hermes_subagent"]["parent_session_id"] == "a1"
    assert by_request["root:sub:a1:t0001"]["turn_index"] == 1
    assert by_request["root:sub:a1:t0002"]["turn_index"] == 2


def test_child_linked_with_no_open_parent_turn_has_no_parent_link():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    obs.link_subagent(parent_session_id="root", child_session_id="kid")
    _turn(obs, "kid")
    (record,) = sink.records
    assert record["request_id"] == "root:sub:kid:t0001"
    assert "parent_request_id" not in record
    assert "parent_inclusion" not in record
    assert record["hermes_subagent"] == {
        "parent_session_id": "root",
        "child_session_id": "kid",
        "parent_turn": "not-open-at-link",
    }
    assert validate_record(record)[0]


def test_standalone_auxiliary_record_has_no_turn_index_and_keeps_attempts():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    for _ in range(2):
        obs.capture_auxiliary_usage(
            session_id="s", api_request_id="aux-1", aux_task="title", usage=_usage()
        )
    obs.capture_auxiliary_usage(session_id="s", usage=_usage())
    assert [r.get("attempt") for r in sink.records] == [1, 2, None]
    assert all("turn_index" not in r for r in sink.records)
    _turn(obs, "s")
    assert sink.records[-1]["turn_index"] == 1


def test_turn_without_a_session_has_no_turn_index():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    obs.capture_api_usage(turn_id="t", usage=_usage())
    obs.flush_turn(turn_id="t")
    assert "turn_index" not in sink.records[0]
    assert validate_record(sink.records[0])[0]


# ----------------------------------------------------------------- resume

def test_resume_continues_the_count_from_the_sink(tmp_path):
    path = tmp_path / "records.jsonl"
    first = AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path))
    for i in range(3):
        _turn(first, "S", f"t{i}")
    _turn(first, "other")
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n\n[1]\n")
    second = AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path))
    _turn(second, "S", "t9")
    _turn(second, "S", "t10")
    _turn(second, "new")
    indexes = [(r["session_id"], r["turn_index"]) for r in _read(path) if "turn_index" in r]
    assert indexes == [
        ("S", 1), ("S", 2), ("S", 3), ("other", 1), ("S", 4), ("S", 5), ("new", 1),
    ]


def test_resume_is_per_agent_and_per_child_session(tmp_path):
    path = tmp_path / "records.jsonl"
    first = AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path))
    first.capture_api_usage(turn_id="r", session_id="root", usage=_usage())
    first.link_subagent(parent_session_id="root", child_session_id="kid")
    _turn(first, "kid")
    _turn(first, "kid")
    first.flush_turn(turn_id="r", session_id="root")
    other_agent = AlrEmitObserver(agent_id="b", record_sink=JsonlSink(path))
    _turn(other_agent, "root")
    again = AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path))
    again.link_subagent(parent_session_id="root", child_session_id="kid")
    _turn(again, "kid")
    _turn(again, "root")
    records = _read(path)
    assert records[-2]["request_id"] == "root:sub:kid:t0003"
    assert records[-2]["turn_index"] == 3
    assert records[-1]["turn_index"] == 2  # root: agent a's turn 1 only; agent b's is not counted
    assert next(r for r in records if r["agent_id"] == "b")["turn_index"] == 1


def test_custom_sink_starts_at_one():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    _turn(obs, "S")
    _turn(obs, "S")
    assert [r["turn_index"] for r in sink.records] == [1, 2]


def test_unreadable_sink_starts_at_one_with_a_note(tmp_path, capsys):
    obs = AlrEmitObserver(agent_id="a", record_sink=JsonlSink(tmp_path))  # a directory
    assert obs._resume_count("S") == 0
    assert "alr-emit-hermes" in capsys.readouterr().err


# ----------------------------------------------- the named spawning turn

def test_parent_turn_id_names_the_spawning_turn_even_when_another_is_open():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    obs.capture_api_usage(turn_id="old", session_id="root", usage=_usage())
    obs.capture_api_usage(turn_id="new", session_id="root", usage=_usage())  # most recent
    obs.link_subagent(
        parent_session_id="root", child_session_id="kid", parent_turn_id="old"
    )
    _turn(obs, "kid")
    obs.flush_turn(turn_id="old", session_id="root")
    obs.flush_turn(turn_id="new", session_id="root")
    old = next(r for r in sink.records if "hermes_subagent" not in r)  # flushed first
    kid = next(r for r in sink.records if "hermes_subagent" in r)
    assert kid["parent_request_id"] == old["request_id"]
    assert "parent_turn" not in kid["hermes_subagent"]


def test_parent_turn_id_of_an_already_emitted_turn_is_used():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    _turn(obs, "root", "done")
    obs.capture_api_usage(turn_id="open", session_id="root", usage=_usage())
    obs.link_subagent(
        parent_session_id="root", child_session_id="kid", parent_turn_id="done"
    )
    _turn(obs, "kid")
    done = sink.records[0]
    kid = next(r for r in sink.records if "hermes_subagent" in r)
    assert kid["parent_request_id"] == done["request_id"]
    assert "parent_turn" not in kid["hermes_subagent"]


def test_absent_or_unknown_parent_turn_id_is_inferred():
    for extra in ({}, {"parent_turn_id": "never-seen"}, {"parent_turn_id": None}):
        sink = ListSink()
        obs = AlrEmitObserver(agent_id="a", record_sink=sink)
        obs.capture_api_usage(turn_id="r", session_id="root", usage=_usage())
        obs.link_subagent(parent_session_id="root", child_session_id="kid", **extra)
        _turn(obs, "kid")
        obs.flush_turn(turn_id="r", session_id="root")
        kid = next(r for r in sink.records if "hermes_subagent" in r)
        root = next(r for r in sink.records if "hermes_subagent" not in r)
        assert kid["parent_request_id"] == root["request_id"]
        assert kid["hermes_subagent"]["parent_turn"] == "inferred"
        assert validate_record(kid)[0]


def test_resume_reads_lines_holding_unicode_line_separators(tmp_path):
    """The sink writes non-ASCII raw; U+2028 inside a string is not a line break."""
    path = tmp_path / "records.jsonl"
    _turn(AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path)), "S", "t1")
    (record,) = _read(path)
    record["model"] = "m\u2028x\u0085y"
    path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    _turn(AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path)), "S", "t2")
    assert [r["turn_index"] for r in _read(path)] == [1, 2]


def test_finalize_forgets_the_sessions_count_and_a_resume_reads_the_sink(tmp_path):
    path = tmp_path / "records.jsonl"
    obs = AlrEmitObserver(agent_id="a", record_sink=JsonlSink(path))
    _turn(obs, "S", "t1")
    obs.finalize_session(session_id="S")
    assert "S" not in obs._turn_counts
    _turn(obs, "S", "t2")
    assert [r["turn_index"] for r in _read(path)] == [1, 2]


def test_a_caller_request_id_overridden_by_a_child_link_is_noted(capsys):
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)
    obs.capture_api_usage(turn_id="r", session_id="root", usage=_usage())
    obs.link_subagent(parent_session_id="root", child_session_id="kid", parent_turn_id="r")
    _turn(obs, "kid", "k1")
    obs.flush_turn(turn_id="r", session_id="root", request_id="CALLER")
    root = next(r for r in sink.records if "hermes_subagent" not in r)
    kid = next(r for r in sink.records if "hermes_subagent" in r)
    assert root["request_id"] != "CALLER" and kid["parent_request_id"] == root["request_id"]
    assert "'CALLER' ignored" in capsys.readouterr().err
