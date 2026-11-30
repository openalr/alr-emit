"""Hermes observer against synthetic hook-payload sequences.

The fixtures under ``fixtures/hermes/`` are hook kwargs shaped per the
Hermes hooks documentation (0.21.5 and 0.21.6 document the same fields
for every hook the plugin registers) and wire-encoded the way a plugin
host receives them under ``plugins.isolation: host``: plain data stays
plain, a dataclass arrives as a dict, and a live object arrives as a
placeholder whose attribute access raises. The tests decode them the
same way, so the observer is proven against what it gets in a host.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from alr_emit import validate_record
from alr_emit.adapters.hermes import AlrEmitObserver, resolve_turn_ttl
from alr_emit.record import TOKEN_KEYS

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures" / "hermes"
SHIM = PACKAGE_ROOT / "plugins" / "hermes" / "__init__.py"

VERSIONS = ("0.21.5", "0.21.6")

# Hooks the shim registers; every one is in VALID_HOOKS of both versions.
DOCUMENTED_HOOKS = {
    "pre_llm_call",  # the eager turn index
    "post_api_request",
    "post_auxiliary_call",
    "post_tool_call",
    "post_llm_call",
    "subagent_start",
    "subagent_stop",
    "on_session_finalize",
}

_USAGE_TO_COUNTER = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_tokens": "cache_read",
    "cache_write_tokens": "cache_write",
    "reasoning_tokens": "reasoning",
}


class _Placeholder:
    """Stand-in for the plugin host's placeholder: any attribute raises."""

    def __init__(self, type_name: str) -> None:
        self._type_name = type_name

    def __getattr__(self, name: str):
        raise AttributeError(f"{self._type_name!r} is not available here ({name!r})")

    def __bool__(self) -> bool:
        return True


class _Record(dict):
    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def _decode(value):
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if "__record__" in value:
        return _Record(_decode(value.get("fields") or {}))
    if "__opaque__" in value:
        return _Placeholder(str(value["__opaque__"]))
    return {k: _decode(v) for k, v in value.items()}


def _sequence(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class ListSink:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def __call__(self, record: dict) -> None:
        self.records.append(record)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _hook_table(obs: AlrEmitObserver) -> dict:
    return {
        "post_api_request": obs.capture_api_usage,
        "post_auxiliary_call": obs.capture_auxiliary_usage,
        "post_tool_call": obs.capture_tool_call,
        "post_llm_call": obs.flush_turn,
        "subagent_start": obs.link_subagent,
        "subagent_stop": obs.close_subagent,
        "on_session_finalize": obs.finalize_session,
    }


def _replay(name: str, **observer_kwargs) -> tuple[list[dict], dict]:
    doc = _sequence(name)
    sink = ListSink()
    clock = FakeClock()
    obs = AlrEmitObserver(
        agent_id="test-agent", record_sink=sink, clock=clock, **observer_kwargs
    )
    table = _hook_table(obs)
    for event in doc["events"]:
        clock.now = float(event.get("at", clock.now))
        kwargs = _decode(json.loads(json.dumps(event["kwargs"])))  # the JSON wire
        table[event["hook"]](**kwargs)
    return sink.records, doc


def _fixture_token_total(doc: dict) -> dict[str, int]:
    total = dict.fromkeys(TOKEN_KEYS, 0)
    for event in doc["events"]:
        usage = event["kwargs"].get("usage")
        if event["hook"] in ("post_api_request", "post_auxiliary_call") and usage:
            for src, dst in _USAGE_TO_COUNTER.items():
                total[dst] += usage.get(src, 0)
    return total


def _record_token_total(records: list[dict]) -> dict[str, int]:
    total = dict.fromkeys(TOKEN_KEYS, 0)
    for record in records:
        for key, value in record["tokens"].items():
            total[key] += value
    return total


# ------------------------------------------------------------ fixtures

def test_fixtures_present_for_both_versions():
    for version in VERSIONS:
        doc = _sequence(f"hook-sequence-{version}.json")
        assert doc["hermes_version"] == version
        # the captured sequences predate the pre_llm_call registration
        assert {e["hook"] for e in doc["events"]} == DOCUMENTED_HOOKS - {"pre_llm_call"}


def test_fixture_version_difference_is_only_context_length_and_platform():
    old, new = (_sequence(f"hook-sequence-{v}.json")["events"] for v in VERSIONS)
    assert len(old) == len(new)
    for a, b in zip(old, new):
        extra = set(b["kwargs"]) - set(a["kwargs"])
        assert extra == ({"context_length"} if a["hook"] == "post_api_request" else set())
        assert set(a["kwargs"]) <= set(b["kwargs"])


# ------------------------------------------------- delegation sequence

@pytest.mark.parametrize("version", VERSIONS)
def test_sequence_tokens_neither_missed_nor_double_counted(version):
    records, doc = _replay(f"hook-sequence-{version}.json")
    assert _record_token_total(records) == _fixture_token_total(doc)
    for record in records:
        ok, reason = validate_record(record)
        assert ok, reason
        assert record["harness"] == "hermes"
        assert record["cost_usd"] is None
        assert record["pricing_source"] == "unknown"


@pytest.mark.parametrize("version", VERSIONS)
def test_children_link_to_the_root_session(version):
    records, _ = _replay(f"hook-sequence-{version}.json")
    by_request = {r["request_id"]: r for r in records}
    for child in ("sess-child-a", "sess-child-b", "sess-child-c"):
        record = by_request[f"sess-root:sub:{child}:t0001"]
        assert record["session_id"] == "sess-root"
        assert record["turn_index"] == 1
        assert "attempt" not in record
    # the nested child b books under the ROOT, not its parent a ...
    assert "sess-child-a:sub:sess-child-b" not in by_request
    # ... and records its immediate parent in the extension object (a requirement
    # of this adapter)
    parents = {
        child: by_request[f"sess-root:sub:{child}:t0001"]["hermes_subagent"]
        for child in ("sess-child-a", "sess-child-b", "sess-child-c")
    }
    assert parents == {
        "sess-child-a": {"parent_session_id": "sess-root", "child_session_id": "sess-child-a"},
        "sess-child-b": {"parent_session_id": "sess-child-a", "child_session_id": "sess-child-b"},
        "sess-child-c": {"parent_session_id": "sess-root", "child_session_id": "sess-child-c"},
    }
    # a root-session record carries no extension object
    assert all("hermes_subagent" not in r for r in records if ":sub:" not in r["request_id"])
    child_a = by_request["sess-root:sub:sess-child-a:t0001"]
    assert child_a["tokens"] == {"input": 1500, "output": 210, "reasoning": 40}
    assert child_a["llm_calls"] == 2
    assert child_a["tool_calls"] == [{"name": "web_search", "count": 1}]
    # the interrupted child c is flushed by its subagent_stop
    assert by_request["sess-root:sub:sess-child-c:t0001"]["tokens"] == {"input": 400, "output": 10}


@pytest.mark.parametrize("version", VERSIONS)
def test_auxiliary_calls_fold_into_open_turn_or_stand_alone(version):
    records, _ = _replay(f"hook-sequence-{version}.json")
    root_turns = [
        r for r in records
        if r.get("session_id") == "sess-root" and ":sub:" not in r["request_id"]
        and "task_class" not in r
    ]
    # the delegating turn (with its compression call) and the background fork
    turn = max(root_turns, key=lambda r: r["tokens"].get("input", 0))
    assert turn["tokens"] == {
        "input": 1200 + 5000 + 1500, "output": 80 + 300 + 200,
        "cache_read": 3000 + 4200, "cache_write": 400,
    }
    assert turn["model"] == "demo-model-large"
    assert turn["models"] == ["demo-model-large", "demo-model-small"]
    assert turn["llm_calls"] == 3
    assert turn["tool_calls"] == [{"name": "delegate_task", "count": 1}]

    by_request = {r["request_id"]: r for r in records}
    late_title = by_request["aux-0002"]  # its turn's record was already emitted
    assert late_title["task_class"] == "aux:title_generation"
    assert late_title["session_id"] == "sess-root"
    assert late_title["model"] == "demo-model-small"
    assert late_title["attempt"] == 1
    side = by_request["aux-0005"]  # outside any turn
    assert side["task_class"] == "aux:memory"
    assert "session_id" not in side
    # streamed and failed attempts carry no usage and book nothing
    assert "aux-0003" not in by_request and "aux-0004" not in by_request


@pytest.mark.parametrize("version", VERSIONS)
def test_background_fork_turn_flushed_at_finalize(version):
    records, _ = _replay(f"hook-sequence-{version}.json")
    fork = [r for r in records if r["tokens"] == {"input": 600, "output": 60}]
    assert len(fork) == 1
    assert fork[0]["session_id"] == "sess-root"
    assert len(records) == 7


# ------------------------------------------------------------ TTL flush

def test_ttl_flushes_an_idle_orphan_turn():
    records, _ = _replay("hook-sequence-orphan-ttl.json", turn_ttl_s=3600)
    assert [r["tokens"] for r in records] == [
        {"input": 500, "output": 50},  # flushed by the TTL at t=3601
        {"input": 30, "output": 3},  # live turn, its own post_llm_call
    ]


def test_ttl_disabled_leaves_orphan_for_finalize():
    records, _ = _replay("hook-sequence-orphan-ttl.json", turn_ttl_s=0)
    assert [r["tokens"] for r in records] == [{"input": 30, "output": 3}]


def test_flush_all_emits_every_open_turn():
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 1})
    obs.capture_api_usage(turn_id="t2", session_id="s2", usage={"input_tokens": 2})
    obs.flush_all()
    assert sorted(r["tokens"]["input"] for r in sink.records) == [1, 2]
    obs.flush_all()
    assert len(sink.records) == 2


def test_tool_call_after_flush_opens_no_spurious_turn():
    """A post_tool_call for an already-emitted turn is dropped, as the
    auxiliary path drops late usage: no later zero-token record appears."""
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 5})
    obs.capture_tool_call(turn_id="t1", session_id="s1", tool_name="terminal")
    obs.flush_turn(turn_id="t1", session_id="s1")
    obs.capture_tool_call(turn_id="t1", session_id="s1", tool_name="terminal")  # late
    obs.finalize_session(session_id="s1")
    obs.flush_all()
    (record,) = sink.records
    assert record["tokens"] == {"input": 5}
    assert record["tool_call_count"] == 1
    # a resumed turn (fresh usage after the flush) still opens a new record, tools included
    obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 2})
    obs.capture_tool_call(turn_id="t1", session_id="s1", tool_name="terminal")
    obs.flush_turn(turn_id="t1", session_id="s1")
    assert [(r["tokens"], r["tool_call_count"]) for r in sink.records] == [
        ({"input": 5}, 1), ({"input": 2}, 1)]


def test_resolve_turn_ttl(monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HERMES_TURN_TTL_S", raising=False)
    assert resolve_turn_ttl() == 3600.0
    assert resolve_turn_ttl(60) == 60.0
    assert resolve_turn_ttl(0) is None
    monkeypatch.setenv("ALR_EMIT_HERMES_TURN_TTL_S", "120")
    assert resolve_turn_ttl() == 120.0
    monkeypatch.setenv("ALR_EMIT_HERMES_TURN_TTL_S", "not-a-number")
    assert resolve_turn_ttl() == 3600.0


# ------------------------------------------------- plugin-host payloads

def test_placeholder_and_missing_fields_never_raise(capsys):
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    opaque = _Placeholder("AIAgent")
    obs.capture_api_usage(turn_id=opaque, session_id=opaque, usage=opaque, model=opaque)
    obs.capture_auxiliary_usage(turn_id="t1", usage=opaque, error=opaque)
    obs.link_subagent(parent_session_id=None, child_session_id=None)
    obs.link_subagent(parent_session_id=opaque, child_session_id="c")
    obs.close_subagent(child_session_id=opaque)
    obs.finalize_session(session_id=None, platform="cli")
    obs.capture_api_usage(
        turn_id="t1", session_id="s1",
        usage={"input_tokens": opaque, "output_tokens": "7", "request_count": opaque},
        model="demo-model-large", started_at=opaque,
    )
    obs.flush_turn(turn_id="t1", session_id="s1", cost_usd=opaque)
    (record,) = sink.records
    assert record["tokens"] == {"output": 7}
    assert record["cost_usd"] is None
    # The one note allowed: no session directory, so no project layer (never the gateway's).
    err = [x for x in capsys.readouterr().err.splitlines() if "project config skipped" not in x]
    assert err == []


def test_shim_registers_documented_hooks_only(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    import atexit

    exits: list = []
    monkeypatch.setattr(atexit, "register", exits.append)
    spec = importlib.util.spec_from_file_location("alr_emit_hermes_shim", SHIM)
    module = importlib.util.module_from_spec(spec)
    sys.modules["alr_emit_hermes_shim"] = module
    try:
        spec.loader.exec_module(module)

        class Ctx:
            def __init__(self) -> None:
                self.hooks: dict[str, object] = {}
                self.commands: dict[str, object] = {}

            def register_hook(self, name, callback):
                self.hooks[name] = callback

            def register_command(self, name, handler):
                self.commands[name] = handler

        ctx = Ctx()
        module.register(ctx)
    finally:
        sys.modules.pop("alr_emit_hermes_shim", None)
    assert set(ctx.hooks) == DOCUMENTED_HOOKS
    assert set(ctx.commands) == {"alr-tag", "alr-ctl", "alr-turns", "alr-grade", "alr-help", "alr"}
    assert exits == [module.OBSERVER.flush_all]


@pytest.mark.parametrize("version", VERSIONS)
def test_sequence_records_pass_the_frozen_schema(version):
    jsonschema = pytest.importorskip("jsonschema")
    schema_path = PACKAGE_ROOT.parent / "openalr" / "schema" / "alr-0.1.schema.json"
    if not schema_path.is_file():
        pytest.skip("frozen schemas from the OpenALR spec repo (openalr) not present")
    validator = jsonschema.Draft202012Validator(json.loads(schema_path.read_text()))
    records, _ = _replay(f"hook-sequence-{version}.json")
    for record in records:
        validator.validate(record)
