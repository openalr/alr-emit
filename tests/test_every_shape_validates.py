"""Every document the emitter writes validates against its frozen schema.

A test-time guarantee, not a runtime refusal: no emit path checks a schema before
it writes, because a hook must never lose data. This file drives every path that
writes an ``alr/0.1`` record, an ``alr-session/0.1`` event, a grade, cost or tag
amendment, an ``alr-plan/0.1`` plan or an ``alr-acceptance/0.1`` acceptance, and
the ``alr syslog send`` export that forwards them, through its real code on the
repository's fixtures, and judges each
document written with the spec's reference validator and the frozen schemas the
wheel ships (``spec/schema``; the same files ``alr_emit/validate.py`` restates and
``test_validate_conformance.py`` holds it to).

``INVENTORY`` lists every producer path. A document that fails is a defect in its
producer: the producer is fixed, never the validator, the schemas or this test.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import re
import shutil
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import syslog_support
from capture_support import NO_REAL_CAPTURES, real_captures_present
from test_hermes_hooks import FakeClock, _decode, _hook_table

from alr_emit import build_cost_correction, build_record, commands, purge, taghook
from alr_emit.adapters import claude_code, grok, grok_tui, hermes, sdk
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "alr_emit"

# The schema names a producer path can write (``None``: the path writes none).
RECORD = "alr/0.1"
SESSION = "alr-session/0.1"
GRADE = "alr-grade/0.1"
COST = "alr-cost/0.1"
TAG = "alr-tag/0.1"
PLAN = "alr-plan/0.1"
ACCEPTANCE = "alr-acceptance/0.1"


@dataclass(frozen=True)
class Path_:
    """One producer path (or one place a producer was looked for and is not).

    ``where`` names the code as ``file:qualified name`` relative to the repository
    root. ``schemas`` are the documents the path writes. ``existing`` are the test
    files that already exercised it before this file. ``writes`` is False for an
    entry that records the ABSENCE of a producer: the path is one a producer could
    have but the package has no such code, and the coverage check keeps it so.
    """

    id: str
    schemas: tuple[str, ...]
    where: tuple[str, ...]
    via: str
    existing: tuple[str, ...] = ()
    writes: bool = True


_CC = "alr_emit/adapters/claude_code.py"
_GROK = "alr_emit/adapters/grok.py"
_TUI = "alr_emit/adapters/grok_tui.py"
_HERMES = "alr_emit/adapters/hermes.py"
_SDK = "alr_emit/adapters/sdk.py"
_CLI = "alr_emit/viewer/cli.py"
_PLAN_CLI = "alr_emit/viewer/plan_cli.py"

INVENTORY: tuple[Path_, ...] = (
    # ------------------------------------------------------------ alr/0.1 records
    Path_("record.build", (RECORD,), ("alr_emit/record.py:build_record",),
          "the builder every adapter calls",
          ("tests/test_alr_emit.py", "tests/test_validate_conformance.py")),
    Path_("sink.write", (RECORD, SESSION, GRADE, COST, TAG, PLAN, ACCEPTANCE),
          ("alr_emit/sink.py:JsonlSink.__call__", "alr_emit/sink.py:JsonlSink.append_line",
           "alr_emit/sink.py:JsonlSink.append_lines"),
          "the one writer of the record file: every document below passes through it",
          ("tests/test_alr_emit.py", "tests/test_older_layouts.py")),
    Path_("claude_code.session_grain", (RECORD,),
          (f"{_CC}:record_from_transcript", f"{_CC}:_emit_record"),
          "hook (SessionEnd/Stop) and backfill with --grain session",
          ("tests/test_alr_emit.py",)),
    Path_("claude_code.print_result", (RECORD,), (f"{_CC}:record_from_print_result",),
          "library: a claude -p result object",
          ("tests/test_alr_emit.py", "tests/test_claude_code_real_296.py")),
    Path_("claude_code.turn_hook", (RECORD,),
          (f"{_CC}:_turn_record", f"{_CC}:_emit_turn_set"),
          "hook Stop / SessionEnd / SubagentStop at turn grain, a session and its subagent",
          ("tests/test_claude_code_turns.py", "tests/test_claude_code_tui_replay.py")),
    Path_("claude_code.turn_backfill", (RECORD,),
          (f"{_CC}:_turn_record", f"{_CC}:_emit_turn_set"),
          "alr-emit-claude backfill at turn grain, a session and its subagents",
          ("tests/test_claude_code_turns.py", "tests/test_subagent_layout.py")),
    Path_("claude_code.session_cost", (RECORD,),
          (f"{_CC}:_session_record", f"{_CC}:_emit_session_cost"),
          "the session cost record, written and then restated when the session resumes",
          ("tests/test_claude_code_turns.py", "tests/test_claude_code_turn_cost.py")),
    Path_("grok.result", (RECORD,), (f"{_GROK}:record_from_grok_json",),
          "alr-emit-grok on a grok harness result JSON",
          ("tests/test_alr_emit.py",)),
    Path_("grok_tui.hook", (RECORD,), (f"{_TUI}:_turn_record", f"{_TUI}:emit_records"),
          "alr-emit-grok-tui hook (Stop/SessionEnd/SubagentStop) over a Grok home",
          ("tests/test_grok_tui.py", "tests/test_grok_tui_fork.py")),
    Path_("grok_tui.backfill", (RECORD,), (f"{_TUI}:_turn_record", f"{_TUI}:emit_records"),
          "alr-emit-grok-tui backfill over a Grok home, parent, fork and subagent",
          ("tests/test_grok_tui.py", "tests/test_grok_tui_fork.py")),
    Path_("hermes.observer", (RECORD,),
          (f"{_HERMES}:AlrEmitObserver._record_for", f"{_HERMES}:AlrEmitObserver._emit"),
          "the Hermes observer's hooks: turns, auxiliary calls, subagents, session finalize",
          ("tests/test_hermes_hooks.py", "tests/test_hermes_eager_index_and_commands.py")),
    Path_("sdk.call", (RECORD,), (f"{_SDK}:record_from_sdk_usage",),
          "library: one SDK usage object",
          ("tests/test_sdk_usage.py",)),
    Path_("sdk.turn", (RECORD,),
          (f"{_SDK}:SdkSession._emit_turn", f"{_SDK}:SdkSession._deliver"),
          "library: SdkSession turns, children, with and without a session cost",
          ("tests/test_sdk_session.py",)),
    Path_("sdk.session_cost", (RECORD,), (f"{_SDK}:SdkSession.close",),
          "library: the session cost record SdkSession.close writes",
          ("tests/test_sdk_session.py",)),
    # --------------------------------------------- grade, cost and tag amendments
    Path_("amendment.grade", (GRADE,),
          (f"{_CLI}:cmd_grade", f"{_CLI}:write_grade", "alr_emit/amendments.py:build_grade"),
          "alr grade, and /alr-grade through the same writer", ("tests/test_viewer.py",)),
    Path_("amendment.tag", (TAG,),
          (f"{_CLI}:cmd_tag", "alr_emit/amendments.py:build_tag"),
          "alr tag, a request, a record and a whole session; add and remove",
          ("tests/test_viewer.py",)),
    Path_("amendment.tag_move", (TAG,), (f"{_CLI}:write_move",),
          "alr tag --move, and /alr-tag move through the same writer: a remove and an add "
          "per target, one append", ("tests/test_tag_move.py",)),
    Path_("amendment.cost", (COST,), ("alr_emit/amendments.py:build_cost_correction",),
          "library only: no command writes a cost correction",
          ("tests/test_alr_emit.py",)),
    # --------------------------------------------------- alr-session/0.1 events
    Path_("session.event", (SESSION,),
          ("alr_emit/commands.py:_commit", "alr_emit/session.py:SessionStore.append_change",
           "alr_emit/commands.py:shell_tag", f"{_CLI}:_cmd_live_session"),
          "/alr-tag set|add|rm|clear, /alr-ctl stop|start, /alr-ctl config task_class, and "
          "alr tag --session <id> --from-now (cause shell): the outbox",
          ("tests/test_session_commands.py", "tests/test_grok_session_events.py")),
    Path_("session.flush", (SESSION,), ("alr_emit/commands.py:flush",),
          "the outbox events sent on to the record file",
          ("tests/test_session_commands.py", "tests/test_older_layouts.py")),
    Path_("session.entry_points", (SESSION,),
          ("alr_emit/taghook.py:answer", "alr_emit/taghook.py:claude_response",
           "alr_emit/taghook.py:grok_response", f"{_HERMES}:AlrEmitObserver.run_command"),
          "the three harness entry points onto the one command core",
          ("tests/test_grok_session_events.py", "tests/test_hermes_eager_index_and_commands.py")),
    # ------------------------------------------- alr-plan/0.1 and alr-acceptance/0.1
    Path_("plan.write", (PLAN,),
          ("alr_emit/plans.py:build_plan", f"{_PLAN_CLI}:cmd_plan_new",
           f"{_PLAN_CLI}:cmd_plan_revise", f"{_PLAN_CLI}:_write"),
          "alr plan new and alr plan revise: a plan, then a revision of it",
          ("tests/test_plan_cli.py", "tests/test_plan_documents.py")),
    Path_("acceptance.write", (ACCEPTANCE,),
          ("alr_emit/plans.py:build_acceptance", "alr_emit/viewer/accept_cli.py:cmd_accept"),
          "alr accept: an acceptance with a grade, and its withdrawal",
          ("tests/test_accept_cli.py",)),
    # ----------------------------------------------------------- the syslog export
    Path_("syslog.send", (RECORD, GRADE, TAG, PLAN, ACCEPTANCE),
          ("alr_emit/syslog_send.py:run", "alr_emit/syslog_frame.py:build_message"),
          "alr syslog send: each line of a record file, byte for byte, as one RFC 5424 message",
          ("tests/test_syslog_send.py", "tests/test_syslog_delivery.py")),
    # ---------------------------------------------------- the redacted export
    Path_("export.redact", (RECORD, GRADE, COST, TAG, PLAN, ACCEPTANCE),
          ("alr_emit/viewer/export_redact.py:_handler_tables",
           "alr_emit/viewer/export_redact.py:redact_line"),
          "alr export --redact: each usable line rewritten with its names as tokens, in "
          "canonical form; the tables hold the document-shaped member handlers",
          ("tests/test_alr_export_redact.py",)),
    # --------------------------------------------------------- purge rewrites
    Path_("purge.rewrite", (RECORD, GRADE, COST, TAG),
          ("alr_emit/purge.py:carry_out", "alr_emit/purge.py:_rewrite"),
          "alr uninstall --purge keeps every other line byte for byte",
          ("tests/test_purge.py",)),
    # ------------------------------------------- a dashboard field that embeds a record
    Path_("dashboard.data", (),
          ("alr_emit/dashboard/builder.py:build_data",),
          "the data document carries columns and identifiers, never a record",
          ("tests/test_dashboard_data.py",)),
    # ---------------------------- paths a producer could have and the package does not
    Path_("absent.otel_export", (), ("alr_emit/otel.py:make_server",),
          "alr otel-sink only RECEIVES Claude Code's telemetry; it exports nothing",
          ("tests/test_otel_sink.py",), writes=False),
    Path_("absent.otel_probe_export", (), ("alr_emit/otel_probe.py:probe",),
          "alr check's sink probe sends one OTLP logs request with no records, to a loopback "
          "host only; it exports no record and no telemetry",
          ("tests/test_check_otel_sink.py",), writes=False),
)

BY_ID = {p.id: p for p in INVENTORY}


def test_the_inventory_is_well_formed():
    assert len(BY_ID) == len(INVENTORY), "an inventory id is used twice"
    known = {RECORD, SESSION, GRADE, COST, TAG, PLAN, ACCEPTANCE}
    for p in INVENTORY:
        assert set(p.schemas) <= known, p.id
        for where in p.where:
            assert where.count(":") == 1 and where.split(":")[0].endswith(".py"), (p.id, where)
        for path in p.existing:
            assert path.startswith("tests/") and (ROOT / path).is_file(), (p.id, path)
        if p.writes and p.id != "dashboard.data":
            assert p.schemas and p.where, p.id


# ============================================================ the conformance cases

SHIPPED = ROOT / "spec" / "schema"
TOOLS = ROOT / "tests" / "fixtures" / "openalr_tools"
FIX = ROOT / "fixtures"


@pytest.fixture(scope="module")
def spec_tool():
    """The spec's reference validator and the frozen schemas the wheel ships."""
    spec = importlib.util.spec_from_file_location("openalr_validate_every_shape", TOOLS / "validate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module, module.load_validators(SHIPPED)


@pytest.fixture(autouse=True)
def _scratch_world(tmp_path, monkeypatch):
    """Nothing a case runs reaches the ambient home, sink or session state."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "ambient" / "records.jsonl"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit-home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("ALR_EMIT_AGENT_ID", "every-shape")


@dataclass
class Written:
    """The JSON Lines files a case's paths wrote: every line of each is judged."""

    root: Path
    files: list[Path] = field(default_factory=list)

    def add(self, *paths: Path) -> Written:
        self.files.extend(Path(p) for p in paths)
        return self


def judge(spec_tool, written: Written) -> Counter:
    """Validate every document in ``written`` with the reference validator.

    Returns how many documents of each ``alr_schema`` were seen. A document that
    fails is a defect in the path that wrote it, reported with file:line, the
    document and the rule.
    """
    module, validators = spec_tool
    seen: Counter = Counter()
    for path in written.files:
        assert path.exists(), f"{path.relative_to(written.root)}: the path wrote no file"
        lines = path.read_text(encoding="utf-8").splitlines()
        out = io.StringIO()
        name = str(path.relative_to(written.root))
        _, invalid = module.validate_stream(lines, validators, filename=name, out=out)
        if invalid:
            bad = sorted({int(n) for n in re.findall(r":(\d+): ", out.getvalue())})
            shown = "\n".join(f"{name}:{n}: {lines[n - 1]}" for n in bad[:3] if n <= len(lines))
            pytest.fail(f"{invalid} invalid document(s):\n{out.getvalue()}{shown}")
        for line in lines:
            if line.strip():
                seen[json.loads(line)["alr_schema"]] += 1
    return seen


@dataclass(frozen=True)
class Case:
    name: str
    covers: tuple[str, ...]      # inventory ids this case drives through real code
    kinds: tuple[str, ...]       # schemas the case must have written at least one of
    run: Callable
    real: bool                   # reads a real capture: skipped where the export leaves them out


CASES: dict[str, Case] = {}


def case(name: str, *, covers: tuple[str, ...], kinds: tuple[str, ...], real: bool = False):
    def register(fn):
        assert name not in CASES, f"case {name} is defined twice"
        CASES[name] = Case(name, covers, kinds, fn, real)
        return fn
    return register


# ----------------------------------------------------------------- shared drivers

def _read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _stdin(monkeypatch, document: dict) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(document)))


def _sink_path(tmp_path: Path, name: str = "records") -> Path:
    return tmp_path / "out" / f"{name}.jsonl"


MULTI = FIX / "claude-code" / "multi-turn"
LAYOUT = FIX / "claude-code" / "subagent-layout"
BASIC = FIX / "claude-code" / "transcript-basic.jsonl"
TRAPS = FIX / "claude-code" / "transcript-traps.jsonl"
SESSION_END = FIX / "claude-code" / "hook-event-sessionend.json"
S = "5e551011-0000-4000-8000-000000000001"
AGENT = "a2222222222222222"


def _tree(tmp_path: Path, source: Path = MULTI, name: str = "projects") -> Path:
    tree = tmp_path / name
    shutil.copytree(source, tree)
    return tree


def _claude_hook(monkeypatch, sink: Path, name: str, transcript: Path, session: str, *,
                 grain: str | None = None, **extra) -> None:
    event = {"hook_event_name": name, "session_id": session, "transcript_path": str(transcript),
             "cwd": "/work/project", **extra}
    _stdin(monkeypatch, event)
    argv = ["--sink", str(sink), "--agent-id", "a1"]
    if grain:
        argv += ["--grain", grain]
    assert claude_code.main([*argv, "--event", name]) == 0


def _claude_backfill(tree: Path, sink: Path, *extra: str) -> None:
    assert claude_code.main(["--sink", str(sink), "--agent-id", "a1", *extra, "backfill", str(tree)]) == 0


def _mixed_sink(tmp_path: Path, monkeypatch) -> Path:
    """One record file holding several harnesses' records: Claude Code turns, a Grok result,
    SDK calls, and a record that carries the credential and provider members."""
    sink = _sink_path(tmp_path, "mixed")
    _claude_backfill(_tree(tmp_path, MULTI, "mixed-projects"), sink)
    assert grok.main([str(FIX / "grok" / "result-cost-partial.json"), "--sink", str(sink),
                      "--agent-id", "a1"]) == 0
    sdk.record_from_sdk_usage(json.loads((FIX / "sdk" / "usage-full.json").read_text(encoding="utf-8")),
                              agent_id="a1", request_id="sdk-req-1", sink=JsonlSink(sink))
    return sink


def _cli(*argv: str) -> int:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    assert code == 0, out.getvalue()
    return code


# ---------------------------------------------------------------- record.build

_BASE = {"request_id": "r-1", "agent_id": "agent-a", "outcome": "ok",
         "finished_at": "2026-10-27T10:00:05.250Z", "cost_usd": 0.5,
         "pricing_source": "harness_reported"}


@case("record.build_direct", covers=("record.build", "sink.write"), kinds=("alr/0.1",))
def _case_record_build(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    write = JsonlSink(sink)
    for outcome in ("ok", "error", "timeout", "blocked", "hitl_escalated", "interrupted"):
        write(build_record(**{**_BASE, "request_id": f"r-{outcome}", "outcome": outcome}))
    write(build_record(**{**_BASE, "request_id": "r-unknown", "cost_usd": None,
                          "pricing_source": "unknown", "cost_is_partial": True, "synthetic": True}))
    first = build_record(
        **_BASE, alr_id="11111111-1111-4111-8111-111111111111", tokens={"input": 10, "output": 5,
                                                                        "cache_read": 3, "cache_write": 2,
                                                                        "reasoning": 1},
        runtime="sdk", model="m-a", models=["m-a", "m-b"], chain_id="c-1", conversation_id="conv-1",
        harness="demo", harness_version="1.2.3", assigned_at="2026-10-27T09:59:00Z",
        started_at="2026-10-27T10:00:00Z", wall_ms=5250, llm_calls=2, turns=1,
        tool_calls=[{"name": "Bash"}], tool_call_count=1, session_id="sess-1",
        notional_value_usd=1.25, task_class="review:code", tags=["project:alpha", "team:web"],
        origin_kind="human", cost_basis="metered", billing_basis="api-key",
        pricing_version="2026-10", attempt=1, turn_index=1, provider="anthropic",
        credential={"id": "k-1", "label": "team key", "kind": "api_key"},
        cost_allocation="token-weighted")
    write(first)
    write(build_record(**{**_BASE, "request_id": "r-1"}, supersedes=first["alr_id"], attempt=2))
    write(build_record(**{**_BASE, "request_id": "r-child", "cost_usd": None}, session_id="sess-1",
                       parent_request_id="r-1", parent_inclusion="cost_in_parent",
                       cost_share_usd=0.1, cost_allocation="token-weighted", turn_index=2))
    write(build_record(**{**_BASE, "request_id": "r-inc"}, parent_request_id="r-1",
                       parent_inclusion="included_in_parent"))
    return Written(tmp_path).add(sink)


# ------------------------------------------------------------------ Claude Code

@case("claude_code.hook_turns", covers=("claude_code.turn_hook", "claude_code.session_cost", "sink.write"),
      kinds=("alr/0.1",))
def _case_claude_hook_turns(tmp_path, monkeypatch):
    tree = _tree(tmp_path)
    transcript = tree / "demo-project" / f"{S}.jsonl"
    sub = tree / "demo-project" / S / "subagents" / f"agent-{AGENT}.jsonl"
    sink = _sink_path(tmp_path)
    _claude_hook(monkeypatch, sink, "Stop", transcript, S)
    _claude_hook(monkeypatch, sink, "SubagentStop", transcript, S,
                 agent_id=AGENT, agent_transcript_path=str(sub))
    _claude_hook(monkeypatch, sink, "SessionEnd", transcript, S)
    _claude_hook(monkeypatch, sink, "SessionEnd", transcript, S)
    return Written(tmp_path).add(sink)


@case("claude_code.backfill_turns", covers=("claude_code.turn_backfill", "sink.write"), kinds=("alr/0.1",))
def _case_claude_backfill_turns(tmp_path, monkeypatch):
    written = Written(tmp_path)
    for name, source in (("multi", MULTI), ("layout", LAYOUT)):
        sink = _sink_path(tmp_path, name)
        _claude_backfill(_tree(tmp_path, source, f"{name}-projects"), sink)
        written.add(sink)
    return written


@case("claude_code.session_grain", covers=("claude_code.session_grain", "sink.write"), kinds=("alr/0.1",))
def _case_claude_session_grain(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path, "hook")
    transcript = tmp_path / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl"
    shutil.copy(BASIC, transcript)
    event = json.loads(SESSION_END.read_text(encoding="utf-8"))
    event["transcript_path"] = str(transcript)
    for _ in range(3):   # a restatement chains to the one before it
        _stdin(monkeypatch, event)
        assert claude_code.main(["--sink", str(sink), "--agent-id", "a1", "--grain", "session"]) == 0
    backfilled = _sink_path(tmp_path, "backfill")
    root = tmp_path / "projects" / "demo"
    root.mkdir(parents=True)
    shutil.copy(BASIC, root / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl")
    shutil.copy(TRAPS, root / "bbbbbbbb-cccc-dddd-eeee-ffffffffffff.jsonl")
    for _ in range(2):
        _claude_backfill(tmp_path / "projects", backfilled, "--grain", "session")
    return Written(tmp_path).add(sink, backfilled)


@case("claude_code.session_cost_restated", covers=("claude_code.session_cost", "claude_code.turn_backfill"),
      kinds=("alr/0.1",))
def _case_claude_session_cost_restated(tmp_path, monkeypatch):
    tree = _tree(tmp_path)
    transcript = tree / "demo-project" / f"{S}.jsonl"
    whole = transcript.read_text(encoding="utf-8")
    lines = whole.splitlines()
    last = max(i for i, x in enumerate(lines) if json.loads(x).get("type") == "cost-state")
    del lines[last]   # the session resumed once and died: only the first figure is known
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sink = _sink_path(tmp_path)
    _claude_backfill(tree, sink)
    transcript.write_text(whole, encoding="utf-8")   # it exits again with the later figure
    _claude_backfill(tree, sink)
    assert sum(1 for r in _read(sink) if r["request_id"] == S) == 2
    return Written(tmp_path).add(sink)


@case("claude_code.print_result", covers=("claude_code.print_result", "sink.write"), kinds=("alr/0.1",))
def _case_claude_print_result(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    result = json.loads((FIX / "claude-p" / "result.json").read_text(encoding="utf-8"))
    JsonlSink(sink)(claude_code.record_from_print_result(result, agent_id="a1"))
    return Written(tmp_path).add(sink)


# ------------------------------------------------------------------------- Grok

@case("grok.result", covers=("grok.result", "sink.write"), kinds=("alr/0.1",))
def _case_grok_result(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    for name in ("result-cost-partial.json", "result-cost-zero.json", "result-usage-incomplete.json"):
        assert grok.main([str(FIX / "grok" / name), "--sink", str(sink), "--agent-id", "a1"]) == 0
    _stdin(monkeypatch, json.loads((FIX / "grok" / "result-cost-zero.json").read_text(encoding="utf-8")))
    assert grok.main(["--sink", str(sink), "--agent-id", "a1", "--cost-basis", "metered"]) == 0
    assert len(_read(sink)) == 4
    return Written(tmp_path).add(sink)


FORK_HOME = FIX / "grok-tui" / "fork-rewind" / "grok-home"
FORK_P = "01f00000-0000-7000-8000-00000000000a"
FORK_F = "01f00000-0000-7000-8000-00000000000b"


@case("grok_tui.fork_hook", covers=("grok_tui.hook", "sink.write"), kinds=("alr/0.1",))
def _case_grok_tui_hook(tmp_path, monkeypatch):
    home = tmp_path / "grok-home"
    shutil.copytree(FORK_HOME, home)
    sink = _sink_path(tmp_path)
    for session in (FORK_P, FORK_F, FORK_F):
        _stdin(monkeypatch, {"hook_event_name": "Stop", "session_id": session, "cwd": "/work"})
        assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0
    return Written(tmp_path).add(sink)


@case("grok_tui.fork_backfill", covers=("grok_tui.backfill", "sink.write"), kinds=("alr/0.1",))
def _case_grok_tui_backfill(tmp_path, monkeypatch):
    home = tmp_path / "grok-home"
    shutil.copytree(FORK_HOME, home)
    sink = _sink_path(tmp_path)
    for _ in range(2):
        assert grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]) == 0
    return Written(tmp_path).add(sink)


# ----------------------------------------------------------------------- Hermes

def _hermes_replay(tmp_path: Path, doc: dict, **observer) -> Path:
    sink = _sink_path(tmp_path, "hermes")
    clock = FakeClock()
    obs = hermes.AlrEmitObserver(agent_id="test-agent", record_sink=JsonlSink(sink), clock=clock, **observer)
    table = _hook_table(obs)
    for event in doc["events"]:
        clock.now = float(event.get("at", clock.now))
        table[event["hook"]](**_decode(json.loads(json.dumps(event["kwargs"]))))
    obs.flush_all()
    return sink


@case("hermes.hook_sequences", covers=("hermes.observer", "sink.write"), kinds=("alr/0.1",))
def _case_hermes(tmp_path, monkeypatch):
    written = Written(tmp_path)
    for name, observer in (("hook-sequence-0.21.5.json", {}), ("hook-sequence-0.21.6.json", {}),
                           ("hook-sequence-orphan-ttl.json", {"turn_ttl_s": 3600})):
        doc = json.loads((FIX / "hermes" / name).read_text(encoding="utf-8"))
        sub = tmp_path / name.removesuffix(".json")
        sub.mkdir()
        written.add(_hermes_replay(sub, doc, **observer))
    return written


# -------------------------------------------------------------------------- SDK

@case("sdk.call", covers=("sdk.call", "sink.write"), kinds=("alr/0.1",))
def _case_sdk_call(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    write = JsonlSink(sink)
    for name in ("usage-beta-iterations.json", "usage-full.json", "usage-object.json"):
        usage = json.loads((FIX / "sdk" / name).read_text(encoding="utf-8"))
        sdk.record_from_sdk_usage(usage, agent_id="a1", request_id=f"call-{name}", sink=write,
                                  model="m-a", cost_usd=0.01, cost_basis="metered",
                                  session_id="sess-1", turn_index=1)
    sdk.record_from_sdk_usage({"input_tokens": 3, "output_tokens": 1}, agent_id="a1", sink=write,
                              request_id="child", cost_usd=0.002, parent_request_id="call-usage-full.json",
                              parent_inclusion="cost_in_parent", turn_index=2)
    return Written(tmp_path).add(sink)


def _usage(i: int, o: int, **extra) -> dict:
    return {"input_tokens": i, "output_tokens": o, **extra}


@case("sdk.session_turns", covers=("sdk.turn", "sink.write"), kinds=("alr/0.1",))
def _case_sdk_session_turns(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    session = sdk.SdkSession("agent", "sess", sink=JsonlSink(sink), cost_basis="metered")
    turn = session.turn()
    turn.add(_usage(10, 5, cache_read_input_tokens=100), model="m-a")
    turn.add(_usage(20, 7, cache_creation_input_tokens=3), model="m-b")
    kid = session.child(parent=turn)
    kid_turn = kid.turn()
    kid_turn.add(_usage(4, 2), model="m-a")
    kid_turn.end(cost_usd=0.01)
    turn.end(cost_usd=0.2)
    session.turn().end(outcome="error")
    return Written(tmp_path).add(sink)


@case("sdk.session_cost", covers=("sdk.session_cost", "sdk.turn", "sink.write"), kinds=("alr/0.1",))
def _case_sdk_session_cost(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    session = sdk.SdkSession("agent", "sess-c", sink=JsonlSink(sink), cost_in_session=True)
    for n in (1, 2):
        turn = session.turn()
        turn.add(_usage(n, n), model="m-a")
        turn.end()
    session.close(cost_usd=0.5)
    return Written(tmp_path).add(sink)


# ----------------------------------------------------------- grade, tag, cost

@case("amendment.grade_cli", covers=("amendment.grade", "sink.write"), kinds=("alr-grade/0.1",))
def _case_grade(tmp_path, monkeypatch):
    sink = _mixed_sink(tmp_path, monkeypatch)
    first = _read(sink)[0]["request_id"]
    _cli("grade", "last", "4", "--grader", "reviewer", "--file", str(sink))
    _cli("grade", first, "2", "--grader", "reviewer", "--comment", "rework", "--file", str(sink))
    return Written(tmp_path).add(sink)


@case("amendment.tag_cli", covers=("amendment.tag", "sink.write"), kinds=("alr-tag/0.1",))
def _case_tag(tmp_path, monkeypatch):
    sink = _mixed_sink(tmp_path, monkeypatch)
    records = _read(sink)
    turn = next(r for r in records if r["request_id"].endswith(":t0001"))
    _cli("tag", turn["request_id"], "project:alpha", "--by", "me", "--file", str(sink))
    _cli("tag", turn["alr_id"], "team:web", "--by", "me", "--reason", "owned", "--file", str(sink))
    _cli("tag", turn["session_id"], "sprint-3", "--session", "--by", "me", "--file", str(sink))
    _cli("tag", turn["request_id"], "project:alpha", "--remove", "--by", "me", "--file", str(sink))
    return Written(tmp_path).add(sink)


@case("amendment.tag_move_cli", covers=("amendment.tag_move", "sink.write"), kinds=("alr-tag/0.1",))
def _case_tag_move(tmp_path, monkeypatch):
    sink = _mixed_sink(tmp_path, monkeypatch)
    turn = next(r for r in _read(sink) if r["request_id"].endswith(":t0001"))
    _cli("tag", turn["request_id"], "project:alpha", "--by", "me", "--file", str(sink))
    _cli("tag", turn["session_id"], "sprint-3", "--session", "--by", "me", "--file", str(sink))
    # a one-value key on one request, and a keyless tag on a whole session
    _cli("tag", turn["request_id"], "--move", "project:alpha", "project:beta", "--reason", "wrong",
         "--by", "me", "--file", str(sink))
    _cli("tag", turn["session_id"], "--session", "--move", "sprint-3", "sprint-4", "--reason",
         "renamed", "--by", "me", "--file", str(sink))
    moved = [d for d in _read(sink) if "x_move" in d]
    assert len({d["x_move"] for d in moved}) == 2
    assert {d["action"] for d in moved} == {"remove", "add"}
    return Written(tmp_path).add(sink)


@case("amendment.cost_library", covers=("amendment.cost", "sink.write"), kinds=("alr-cost/0.1",))
def _case_cost(tmp_path, monkeypatch):
    sink = _mixed_sink(tmp_path, monkeypatch)
    target = _read(sink)[0]
    write = JsonlSink(sink)
    write(build_cost_correction(request_id=target["request_id"], cost_usd=1.25, reason="invoice"))
    write(build_cost_correction(request_id=target["request_id"], alr_id=target["alr_id"], cost_usd=0,
                                reason="refund", source="billing export", cost_basis="metered"))
    return Written(tmp_path).add(sink)


# ------------------------------------------------------------ session events

def _ctx(tmp_path: Path, harness: str = "claude-code", session: str = "s-1") -> commands.Context:
    return commands.Context(harness=harness, session_id=session, cwd=str(tmp_path), who="tester",
                            agent_id="agent-x")


@case("session.commands", covers=("session.event", "session.flush", "sink.write"), kinds=("alr-session/0.1",))
def _case_session_commands(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    for prompt in ("/alr-tag set team:web", "/alr-tag add project:p1 sprint-3", "/alr-tag rm team:web",
                   "/alr-ctl stop pausing for a demo", "/alr-ctl start", "/alr-ctl config task_class review",
                   "/alr-tag clear", "/alr-tag add late:tag"):
        result = commands.run(prompt, ctx)
        assert result is not None and result.records, prompt
    sink = _sink_path(tmp_path)
    assert commands.flush(ctx, JsonlSink(sink)) == 8
    return Written(tmp_path).add(ctx.store().changes_path, sink)


@case("session.shell", covers=("session.event", "session.flush", "sink.write"), kinds=("alr-session/0.1",))
def _case_session_shell(tmp_path, monkeypatch):
    """A live session's tags changed from a shell: a session event with cause shell."""
    monkeypatch.chdir(tmp_path)          # the shell's working directory: the session's own
    ctx = _ctx(tmp_path)
    assert commands.run("/alr-tag add team:web", ctx).records
    _cli("tag", "--session", "s-1", "--from-now", "sprint-3", "-team:web", "--reason", "moved",
         "--by", "ops")
    shell = ctx.store().changes()[-1]
    assert shell["cause"] == "shell" and shell["changed_by"] == "ops"
    sink = _sink_path(tmp_path)
    assert commands.flush(ctx, JsonlSink(sink)) == 2
    return Written(tmp_path).add(ctx.store().changes_path, sink)


@case("session.entry_points", covers=("session.entry_points", "session.event"), kinds=("alr-session/0.1",))
def _case_session_entry_points(tmp_path, monkeypatch):
    written = Written(tmp_path)
    sid = "a166a7f5-0000-4000-8000-000000000001"
    out = taghook.claude_response({"hook_event_name": "UserPromptSubmit", "session_id": sid,
                                   "cwd": str(tmp_path), "transcript_path": "x",
                                   "prompt": "/alr-tag add team:web"})
    assert json.loads(out)["decision"] == "block"
    written.add(_ctx(tmp_path, taghook.CLAUDE_HARNESS, sid).store().changes_path)
    gid = "01a13f74-0000-7000-8000-000000000001"
    out = taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": gid,
                                 "cwd": str(tmp_path), "prompt": " /alr-ctl stop", "promptId": "p-1"})
    assert json.loads(out)["decision"] == "block"
    written.add(_ctx(tmp_path, taghook.GROK_HARNESS, gid).store().changes_path)
    obs = hermes.AlrEmitObserver(agent_id="test-agent", record_sink=JsonlSink(_sink_path(tmp_path)))
    assert "refused" not in obs.run_command("alr-tag", "add team:web", session_id="hermes-1")
    written.add(_ctx(tmp_path, hermes.HARNESS, "hermes-1").store().changes_path)
    return written


# ------------------------------------------------------------------- purge

@case("purge.rewrite", covers=("purge.rewrite", "amendment.grade", "amendment.tag"),
      kinds=("alr/0.1", "alr-grade/0.1", "alr-tag/0.1"))
def _case_purge(tmp_path, monkeypatch):
    sink = _mixed_sink(tmp_path, monkeypatch)
    records = _read(sink)
    turn = next(r for r in records if r["request_id"].endswith(":t0001"))
    _cli("grade", turn["request_id"], "5", "--grader", "reviewer", "--file", str(sink))
    sdk_request = next(r["request_id"] for r in records if r["request_id"] == "sdk-req-1")
    _cli("grade", sdk_request, "3", "--grader", "reviewer", "--file", str(sink))
    _cli("tag", sdk_request, "project:alpha", "--by", "me", "--file", str(sink))
    before = sink.read_bytes().splitlines(keepends=True)
    gone = purge.carry_out(sink, purge.record_names("claude-code"))
    assert gone > 0
    after = sink.read_bytes().splitlines(keepends=True)
    assert after and all(line in before for line in after)
    return Written(tmp_path).add(sink)


# --------------------------------------------------------------- dashboard

def _embeds_a_document(value) -> bool:
    if isinstance(value, dict):
        return "alr_schema" in value or any(_embeds_a_document(v) for v in value.values())
    if isinstance(value, list):
        return any(_embeds_a_document(v) for v in value)
    return False


@case("dashboard.data_embeds_no_document", covers=("dashboard.data",), kinds=())
def _case_dashboard(tmp_path, monkeypatch):
    from alr_emit.dashboard.builder import build_data

    sink = _mixed_sink(tmp_path, monkeypatch)
    _cli("grade", "last", "4", "--grader", "reviewer", "--file", str(sink))
    document = build_data([sink], tz="utc")
    assert document["rows"] > 0
    assert not _embeds_a_document(document)
    return Written(tmp_path).add(sink)


# ------------------------------------------------------ plans and acceptances

_DESIGN = ('{"task": "P-1:design", "budget_usd": "6.0", '
           '"planned_start": "2026-10-23", "planned_finish": "2026-10-24", '
           '"human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"}], '
           '"baseline_method": "estimate", "baseline_note": "contractor rate"}')
_PLAN_V1 = ('{"tasks": [' + _DESIGN + ', '
            '{"task": "P-1:build", "budget_usd": "1234.5"}, {"task": "P-1:docs", "budget_usd": "3"}]}')
_PLAN_V2 = ('{"tasks": [' + _DESIGN + ', '
            '{"task": "P-1:build", "budget_usd": "1300.25", "change": "re_estimate"}], '
            '"dropped_tasks": [{"task": "P-1:docs", "change": "scope"}]}')


def _plans_and_acceptances(tmp_path: Path, sink: Path) -> None:
    """alr plan new, alr plan revise, alr accept and a withdrawal, into ``sink``."""
    v1, v2 = tmp_path / "plan-v1.json", tmp_path / "plan-v2.json"
    v1.write_text(_PLAN_V1, encoding="utf-8")
    v2.write_text(_PLAN_V2, encoding="utf-8")
    plan = ("--project", "P-1", "--basis", "metered", "--file", str(sink), "--by", "owner-1")
    _cli("plan", "new", *plan, "--from", str(v1), "--reason", "first budget")
    _cli("plan", "revise", *plan, "--from", str(v2), "--reason", "build re-estimated; docs out")
    accept = ("--project", "P-1", "--task", "P-1:design", "--file", str(sink), "--by", "reviewer-1")
    _cli("accept", *accept, "--grade", "4", "--evidence", "review notes")
    _cli("accept", *accept, "--withdraw", "--reason", "the design changed")


@case("plan.cli", covers=("plan.write", "acceptance.write", "sink.write"),
      kinds=("alr-plan/0.1", "alr-acceptance/0.1"))
def _case_plans(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path, "plans")
    _plans_and_acceptances(tmp_path, sink)
    return Written(tmp_path).add(sink)


# ----------------------------------------------------------- the syslog export

@case("syslog.send_tcp", covers=("syslog.send",),
      kinds=("alr/0.1", "alr-grade/0.1", "alr-tag/0.1", "alr-plan/0.1", "alr-acceptance/0.1"))
def _case_syslog_send(tmp_path, monkeypatch):
    """alr syslog send to a loopback receiver: each message's MSG is judged."""
    sink = _mixed_sink(tmp_path, monkeypatch)
    first = _read(sink)[0]["request_id"]
    _cli("grade", first, "4", "--grader", "reviewer", "--file", str(sink))
    _cli("tag", first, "project:alpha", "--by", "me", "--file", str(sink))
    _plans_and_acceptances(tmp_path, sink)
    receiver = syslog_support.Receiver()
    _cli("syslog", "send", "--to", f"tcp://{syslog_support.LOOPBACK}:{receiver.port}", str(sink))
    receiver.finish()
    assert receiver.problems == [] and receiver.partial == 0, receiver.problems
    received = b"".join(body + b"\n" for body in receiver.bodies())
    assert received == sink.read_bytes()        # each line, byte for byte
    messages = _sink_path(tmp_path, "syslog-msg")
    messages.write_bytes(received)
    return Written(tmp_path).add(messages)


# ----------------------------------------------------------- the redacted export

@case("export.redact_all_kinds", covers=("export.redact",),
      kinds=("alr/0.1", "alr-grade/0.1", "alr-tag/0.1", "alr-plan/0.1", "alr-acceptance/0.1"))
def _case_export_redact(tmp_path, monkeypatch):
    """alr export --redact over a mixed file: every redacted line is judged as the kind it was."""
    sink = _mixed_sink(tmp_path, monkeypatch)
    first = _read(sink)[0]["request_id"]
    _cli("grade", first, "4", "--grader", "reviewer", "--file", str(sink))
    _cli("tag", first, "project:alpha", "--by", "me", "--file", str(sink))
    _plans_and_acceptances(tmp_path, sink)
    key = tmp_path / "redact.key"
    key.write_bytes(bytes(range(1, 33)))
    redacted = _sink_path(tmp_path, "redacted")
    _cli("export", "--redact", "--redact-key-file", str(key), "--out", str(redacted), str(sink))
    assert len(_read(redacted)) == len(_read(sink))
    return Written(tmp_path).add(redacted)


# ------------------------------------------------------------ real captures

REAL_CC = FIX / "claude-code" / "real-2.1.296"
REAL_TUI = FIX / "claude-code" / "real-tui-2.1.296"
REAL_TUI_SESSION = "a166a7f5-0707-4ae9-a747-0d3556628c3c"


@case("claude_code.real_backfill", covers=("claude_code.turn_backfill", "claude_code.session_grain"),
      kinds=("alr/0.1",), real=True)
def _case_real_claude_backfill(tmp_path, monkeypatch):
    written = Written(tmp_path)
    for grain in ("turn", "session"):
        tree = tmp_path / f"{grain}-projects" / "-capture-cwd"
        shutil.copytree(REAL_CC, tree, ignore=shutil.ignore_patterns("records-emitted-by-hook-mode.jsonl"))
        sink = _sink_path(tmp_path, grain)
        _claude_backfill(tree.parent, sink, "--grain", grain)
        written.add(sink)
    tui = tmp_path / "tui-projects" / "-capture-workspace"
    shutil.copytree(REAL_TUI, tui, ignore=shutil.ignore_patterns("hook-payloads", "continue", "*.md",
                                                                 "records-emitted.jsonl"))
    sink = _sink_path(tmp_path, "tui")
    _claude_backfill(tui.parent, sink)
    return written.add(sink)


@case("claude_code.real_tui_hooks", covers=("claude_code.turn_hook", "claude_code.session_cost"),
      kinds=("alr/0.1",), real=True)
def _case_real_tui_hooks(tmp_path, monkeypatch):
    project = tmp_path / "projects" / "-capture-workspace"
    project.mkdir(parents=True)
    shutil.copy(REAL_TUI / f"{REAL_TUI_SESSION}.jsonl", project)
    shutil.copytree(REAL_TUI / REAL_TUI_SESSION, project / REAL_TUI_SESSION)
    sink = _sink_path(tmp_path)
    for path in sorted((REAL_TUI / "hook-payloads").glob("*.json")):
        event = json.loads(path.read_text(encoding="utf-8"))
        if event["hook_event_name"] not in ("Stop", "SubagentStop", "SessionEnd"):
            continue
        event["transcript_path"] = str(project / f"{REAL_TUI_SESSION}.jsonl")
        if "agent_transcript_path" in event:
            event["agent_transcript_path"] = str(
                project / REAL_TUI_SESSION / "subagents" / Path(event["agent_transcript_path"]).name)
        _stdin(monkeypatch, event)
        assert claude_code.main(["--sink", str(sink), "--agent-id", "capture",
                                 "--event", event["hook_event_name"]]) == 0
    return Written(tmp_path).add(sink)


@case("claude_code.real_print_results", covers=("claude_code.print_result",), kinds=("alr/0.1",), real=True)
def _case_real_print_results(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    write = JsonlSink(sink)
    for name in ("result-2.1.296.json", "result-2.1.296-subagent.json"):
        result = json.loads((FIX / "claude-p" / name).read_text(encoding="utf-8"))
        write(claude_code.record_from_print_result(result, agent_id="a1"))
    return Written(tmp_path).add(sink)


@case("grok.real_results", covers=("grok.result",), kinds=("alr/0.1",), real=True)
def _case_real_grok_results(tmp_path, monkeypatch):
    sink = _sink_path(tmp_path)
    for name in ("result-cost-reported.json", "result-cost-reported-grok-4.6.json", "result-spawn-denied.json"):
        assert grok.main([str(FIX / "grok" / name), "--sink", str(sink), "--agent-id", "a1"]) == 0
    return Written(tmp_path).add(sink)


REAL_GROK = FIX / "grok-tui" / "real-1.0.50"


@case("grok_tui.real_capture", covers=("grok_tui.hook", "grok_tui.backfill"), kinds=("alr/0.1",), real=True)
def _case_real_grok_tui(tmp_path, monkeypatch):
    written = Written(tmp_path)
    for variant, home_src, payloads in (("plain", REAL_GROK / "grok-home", ("session-end.json",)),
                                        ("blocked", REAL_GROK / "blocked-tag" / "grok-home", ())):
        home = tmp_path / f"{variant}-home"
        shutil.copytree(home_src, home)
        sink = _sink_path(tmp_path, variant)
        for name in payloads:
            _stdin(monkeypatch, json.loads((REAL_GROK / "hook-payloads" / name).read_text(encoding="utf-8")))
            assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home), "--agent-id", "t"]) == 0
        assert grok_tui.main(["--sink", str(sink), "--agent-id", "t", "backfill", "--all", str(home)]) == 0
        written.add(sink)
    return written


@case("hermes.real_capture", covers=("hermes.observer",), kinds=("alr/0.1",), real=True)
def _case_real_hermes(tmp_path, monkeypatch):
    doc = json.loads((FIX / "hermes" / "real-0.21.6" / "hook-sequence.json").read_text(encoding="utf-8"))
    return Written(tmp_path).add(_hermes_replay(tmp_path, doc))


@case("sdk.real_capture", covers=("sdk.call",), kinds=("alr/0.1",), real=True)
def _case_real_sdk(tmp_path, monkeypatch):
    response = json.loads((FIX / "sdk" / "real-1.13.0" / "advisor-response.json").read_text(encoding="utf-8"))
    sink = _sink_path(tmp_path)
    sdk.record_from_sdk_usage(response["usage"], agent_id="a1", model=response["model"], sink=JsonlSink(sink))
    return Written(tmp_path).add(sink)


# ------------------------------------------------------------------- the run

@pytest.mark.parametrize("name", sorted(CASES))
def test_every_document_a_path_writes_validates(name, spec_tool, tmp_path, monkeypatch):
    chosen = CASES[name]
    if chosen.real and not real_captures_present():
        pytest.skip(NO_REAL_CAPTURES)
    seen = judge(spec_tool, chosen.run(tmp_path, monkeypatch))
    for kind in chosen.kinds:
        assert seen[kind] > 0, f"{name}: the path wrote no {kind} document"


# ================================================================ the coverage check

BUILDERS = frozenset({"build_record", "build_grade", "build_cost_correction", "build_tag",
                      "build_plan", "build_acceptance"})
# ``append_line`` is JsonlSink's writer of one line already serialised (the plans);
# ``append_lines`` writes several in one write (the two lines of each turn a move moves).
SINK_CALLS = frozenset({"sink", "record_sink", "append_line", "append_lines"})
# Every schema name the package's source may mention. "alr-tag-change/0.1" is the
# shape an older release wrote to the outbox: it is read and passed over, never written.
KNOWN_SCHEMAS = frozenset({RECORD, SESSION, GRADE, COST, TAG, PLAN, ACCEPTANCE,
                           "alr-tag-change/0.1"})
# Local files the package keeps for itself: the price book, the reply journal, the session
# state, the /alr-tag picker's last listing, the syslog send cursor, the `alr send` cursor and
# the `alr export --state` offsets. They are not records, events or amendments, they are never
# sent to the record file and the spec freezes no schema for them (the next test holds that).
# Each is named as the code writes it (the session files carry the "openalr-" prefix).
LOCAL_ONLY = frozenset({"alr-prices/0.1", "alr-replies/0.1", "openalr-session-state/0.1",
                        "openalr-picks/0.1", "alr-syslog-cursor/0.1", "alr-send-cursor/0.1",
                        "alr-export-state/0.1"})
# A schema name in the package's source: the whole word, so "openalr-picks/0.1" is that
# name and never also the "alr-picks/0.1" inside it.
_SCHEMA_NAME = re.compile(r"(?<![A-Za-z0-9-])(?:open)?alr(?:-[a-z]+)*/0\.1")


class _Sites(ast.NodeVisitor):
    """The functions of one file that build a document, write one, or hold a document literal."""

    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.stack: list[str] = []
        self.sites: set[str] = set()
        self.defined: set[str] = set()

    def _scoped(self, node) -> None:
        self.stack.append(node.name)
        if not isinstance(node, ast.ClassDef):
            self.defined.add(f"{self.rel}:{'.'.join(self.stack)}")
        self.generic_visit(node)
        self.stack.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scoped

    def _site(self) -> None:
        self.sites.add(f"{self.rel}:{'.'.join(self.stack) or '<module>'}")

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name in BUILDERS or name in SINK_CALLS:
            self._site()
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if any(isinstance(k, ast.Constant) and k.value == "alr_schema" for k in node.keys):
            self._site()
        self.generic_visit(node)


def _package_sites() -> tuple[set[str], set[str]]:
    sites: set[str] = set()
    defined: set[str] = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        visitor = _Sites(path.relative_to(ROOT).as_posix())
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        sites |= visitor.sites
        defined |= visitor.defined
    return sites, defined


def _source(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_every_inventoried_path_has_a_case():
    covered = {i for c in CASES.values() if not c.real for i in c.covers}
    missing = [p.id for p in INVENTORY if p.writes and p.id not in covered]
    assert not missing, f"inventoried producer paths with no conformance case: {missing}"


def test_every_case_names_a_path_that_is_inventoried():
    for chosen in CASES.values():
        unknown = [i for i in chosen.covers if i not in BY_ID or not BY_ID[i].writes]
        assert not unknown, f"case {chosen.name} names paths the inventory does not hold: {unknown}"


def test_every_case_writes_the_schemas_its_paths_are_inventoried_for():
    for chosen in CASES.values():
        allowed = {s for i in chosen.covers for s in BY_ID[i].schemas}
        assert set(chosen.kinds) <= allowed, (chosen.name, set(chosen.kinds) - allowed)
        if allowed:
            assert chosen.kinds, f"case {chosen.name} must name the schemas it expects written"


def test_every_inventoried_function_still_exists():
    _, defined = _package_sites()
    for p in INVENTORY:
        for where in p.where:
            assert where in defined, f"{p.id}: {where} is not a function in the package any more"


def test_every_producer_site_in_the_package_is_inventoried():
    sites, _ = _package_sites()
    inventoried = {w for p in INVENTORY for w in p.where}
    new = sorted(sites - inventoried)
    assert not new, f"code that builds or writes an ALR document and is in no inventory entry: {new}"


def test_the_package_names_no_schema_the_inventory_does_not():
    named = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        named |= set(_SCHEMA_NAME.findall(path.read_text(encoding="utf-8")))
    assert named <= KNOWN_SCHEMAS | LOCAL_ONLY, (
        f"a schema the inventory does not know: {sorted(named - KNOWN_SCHEMAS - LOCAL_ONLY)}")


def test_the_local_files_are_named_as_the_code_writes_them():
    from alr_emit import session
    assert {session.PICKS_SCHEMA, session.STATE_SCHEMA} <= LOCAL_ONLY
    assert _SCHEMA_NAME.findall('"openalr-picks/0.1" alr-tag/0.1') == ["openalr-picks/0.1",
                                                                      "alr-tag/0.1"]


def test_the_local_files_have_no_frozen_schema():
    frozen = {p.name for p in SHIPPED.glob("*.schema.json")}
    for name in LOCAL_ONLY:
        assert name.replace("/", "-") + ".schema.json" not in frozen, (
            f"{name} now has a frozen schema: inventory its writers and drive them")


def test_the_otel_sink_only_receives():
    text = _source("alr_emit/otel.py")
    for needle in ("opentelemetry", "urlopen", "http.client", "urllib.request", "import requests"):
        assert needle not in text, f"alr_emit/otel.py now uses {needle!r}: it may export; inventory it"
