"""alr-emit test suite: oracle cross-check, parser pins, hook mode,
cost honesty, sink semantics, portability, closed-field negative."""

from __future__ import annotations

import ast
import io
import json
import shutil
import uuid
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import (
    JsonlSink,
    build_cost_correction,
    build_grade,
    build_record,
    map_cost,
    resolve_sink_path,
    validate_cost_correction,
    validate_grade,
    validate_record,
)
from alr_emit.adapters.claude_code import (
    main,
    parse_transcript,
    record_from_print_result,
    record_from_transcript,
)

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures"
SCHEMA_DIR = PACKAGE_ROOT.parent / "openalr" / "schema"

# The jsonschema cross-checks need the frozen schemas from the OpenALR
# spec repo as a sibling checkout; resolution is lazy so a standalone
# clone of this package still collects and runs its own validators.
spec_present = pytest.mark.skipif(
    not (SCHEMA_DIR / "alr-0.1.schema.json").is_file(),
    reason="frozen schemas from the OpenALR spec repo (openalr) not present "
    "as a sibling checkout; package validators still cover these records",
)


def _schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / name).read_text())

BASIC = FIXTURES / "claude-code" / "transcript-basic.jsonl"
TRAPS = FIXTURES / "claude-code" / "transcript-traps.jsonl"


def _grok(name: str) -> dict:
    return json.loads((FIXTURES / "grok" / name).read_text())


def _grok_record(result: dict) -> dict:
    """Direct build_record mapping for the grok result shape."""
    cost_usd, pricing_source = map_cost(result.get("total_cost_usd"), "grok-cli")
    usage = result.get("usage") or {}
    tokens = {}
    for src, dst in (
        ("input_tokens", "input"),
        ("output_tokens", "output"),
        ("reasoning_tokens", "reasoning"),
    ):
        if usage.get(src):
            tokens[dst] = usage[src]
    return build_record(
        request_id=result["sessionId"],
        agent_id="test-agent",
        outcome="ok",
        finished_at="2026-01-06T00:00:00+00:00",
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        cost_is_partial=bool(result.get("cost_is_partial", False)),
        tokens=tokens,
        harness="grok-cli",
        session_id=result["sessionId"],
        turns=result.get("num_turns"),
    )


def _sdk_record() -> dict:
    usage = json.loads((FIXTURES / "sdk" / "usage-object.json").read_text())
    cost_usd, pricing_source = map_cost(None)
    return build_record(
        request_id=str(uuid.uuid4()),
        agent_id="test-agent",
        outcome="ok",
        finished_at="2026-01-06T00:00:00+00:00",
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        tokens={
            "input": usage.get("input_tokens", 0),
            "output": usage.get("output_tokens", 0),
        },
        model=usage.get("model"),
    )


def all_fixture_records() -> list[dict]:
    records = [
        record_from_transcript(
            parse_transcript(BASIC, session_id="basic-session"), agent_id="test-agent"
        ),
        record_from_transcript(
            parse_transcript(TRAPS, session_id="filename-derived"), agent_id="test-agent"
        ),
        record_from_print_result(
            json.loads((FIXTURES / "claude-p" / "result.json").read_text()),
            agent_id="test-agent",
        ),
        _sdk_record(),
    ]
    for name in (
        "result-cost-reported.json",
        "result-cost-zero.json",
        "result-cost-partial.json",
    ):
        records.append(_grok_record(_grok(name)))
    return records


# ---------------------------------------------------------------- oracle

@spec_present
@needs_real_captures
def test_oracle_every_fixture_record_passes_both_validators():
    import jsonschema

    validator = jsonschema.Draft202012Validator(_schema("alr-0.1.schema.json"))
    records = all_fixture_records()
    assert len(records) == 7
    for record in records:
        validator.validate(record)  # frozen schema
        ok, reason = validate_record(record)  # package validator
        assert ok, reason


@spec_present
def test_oracle_amendments_pass_both_validators():
    import jsonschema

    grade = build_grade(request_id="r-1", grade=4, grader="test-grader", comment="fine")
    jsonschema.Draft202012Validator(_schema("alr-grade-0.1.schema.json")).validate(grade)
    assert validate_grade(grade) == (True, "")

    correction = build_cost_correction(
        request_id="r-1", cost_usd=0.5, reason="late meter", source="invoice"
    )
    jsonschema.Draft202012Validator(_schema("alr-cost-0.1.schema.json")).validate(
        correction
    )
    assert validate_cost_correction(correction) == (True, "")


# --------------------------------------------------------- parser: basic

def test_basic_transcript_pins():
    parsed = parse_transcript(BASIC, session_id="basic-session")
    assert parsed["turns"] == 2  # tool_result-only user line is not a turn
    tokens = parsed["tokens"]
    assert tokens["output"] == 62 + 45 + 40  # dedupe keeps LAST msg_demo_002
    assert tokens["cache_write"] == 300 + 150  # total field, nested split not doubled
    assert tokens["input"] == 120 + 10 + 90
    assert tokens["cache_read"] == 800 + 1100
    assert parsed["tool_call_count"] == 1
    record = record_from_transcript(parsed, agent_id="test-agent")
    assert record["cost_usd"] is None
    assert record["pricing_source"] == "unknown"
    assert record["request_id"] == "basic-session"
    assert record["harness"] == "claude-code"
    assert record["harness_version"] == "2.1.0"


# --------------------------------------------------------- parser: traps

def test_traps_transcript_pins():
    parsed = parse_transcript(TRAPS, session_id="filename-derived")
    # sessionId-bearing line overrides the filename-derived id
    assert parsed["session_id"] == "11111111-2222-3333-4444-555555555555"
    assert parsed["turns"] == 2  # malformed + blank lines skipped, titles survived
    assert "permission_denials" not in parsed  # outside the alr/0.1 field set
    # sidechain message still counted in usage and models
    assert parsed["tokens"]["output"] == 20 + 8 + 33
    assert set(parsed["models"]) == {"demo-model-large", "demo-model-small"}
    assert parsed["model"] == "demo-model-large"
    record = record_from_transcript(parsed, agent_id="test-agent")
    assert "permission_denials" not in record
    # ONE record despite two custom-title stamps
    assert record["request_id"] == "11111111-2222-3333-4444-555555555555"
    assert record["cost_usd"] == pytest.approx(0.0135)
    assert record["pricing_source"] == "harness_reported"


# ------------------------------------------------------------- hook mode

def _run_hook(monkeypatch, sink_path: Path, transcript: Path) -> int:
    event = json.loads(
        (FIXTURES / "claude-code" / "hook-event-sessionend.json").read_text()
    )
    event["transcript_path"] = str(transcript)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    return main(["--sink", str(sink_path), "--grain", "session"])


@pytest.mark.smoke
def test_hook_mode_emits_and_supersedes(monkeypatch, tmp_path):
    transcript = tmp_path / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl"
    shutil.copy(BASIC, transcript)
    sink_path = tmp_path / "sink" / "records.jsonl"

    assert _run_hook(monkeypatch, sink_path, transcript) == 0
    lines = sink_path.read_text().splitlines()
    assert len(lines) == 1
    first = json.loads(lines[0])
    assert first["request_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    # session continues, re-emit at next SessionEnd: superseding append
    assert _run_hook(monkeypatch, sink_path, transcript) == 0
    lines = sink_path.read_text().splitlines()
    assert len(lines) == 2
    second = json.loads(lines[1])
    assert second["request_id"] == first["request_id"]
    assert second["alr_id"] != first["alr_id"]
    # explicit supersede: the restatement names the record it replaces
    assert first["attempt"] == 1
    assert "supersedes" not in first
    assert second["attempt"] == 2
    assert second["supersedes"] == first["alr_id"]

    # a third emit chains to the second, not the first
    assert _run_hook(monkeypatch, sink_path, transcript) == 0
    third = json.loads(sink_path.read_text().splitlines()[2])
    assert third["attempt"] == 3
    assert third["supersedes"] == second["alr_id"]


def test_hook_mode_broken_stdin_exits_zero(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert main(["--sink", str(tmp_path / "records.jsonl")]) == 0
    assert "skipping" in capsys.readouterr().err


def test_backfill_mines_transcripts(tmp_path, capsys):
    root = tmp_path / "projects" / "demo"
    root.mkdir(parents=True)
    shutil.copy(BASIC, root / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl")
    shutil.copy(TRAPS, root / "bbbbbbbb-cccc-dddd-eeee-ffffffffffff.jsonl")
    sink_path = tmp_path / "records.jsonl"
    assert main(["--sink", str(sink_path), "--grain", "session", "backfill", str(tmp_path / "projects")]) == 0
    records = [json.loads(line) for line in sink_path.read_text().splitlines()]
    assert len(records) == 2
    assert "emitted 2 record(s)" in capsys.readouterr().out
    assert all(r["attempt"] == 1 and "supersedes" not in r for r in records)

    # re-running the backfill supersedes each session's previous record
    assert main(["--sink", str(sink_path), "--grain", "session", "backfill", str(tmp_path / "projects")]) == 0
    rerun = [json.loads(line) for line in sink_path.read_text().splitlines()][2:]
    previous = {r["request_id"]: r["alr_id"] for r in records}
    assert len(rerun) == 2
    for record in rerun:
        assert record["attempt"] == 2
        assert record["supersedes"] == previous[record["request_id"]]


# ---------------------------------------------------------- cost honesty

@needs_real_captures
def test_cost_honesty_triple():
    reported = _grok_record(_grok("result-cost-reported.json"))  # real 1.0.50
    assert reported["cost_usd"] == pytest.approx(0.0370252)
    assert reported["pricing_source"] == "harness_reported"

    zero = _grok_record(_grok("result-cost-zero.json"))
    assert zero["cost_usd"] is None
    assert zero["pricing_source"] == "unknown"

    partial = _grok_record(_grok("result-cost-partial.json"))
    assert partial["cost_usd"] is None
    assert partial["pricing_source"] == "unknown"
    assert partial["cost_is_partial"] is True
    assert partial["tokens"]["input"] == 1500  # known counters still carried


# ------------------------------------------------------ claude-p mapping

def test_claude_p_mapping_pins():
    result = json.loads((FIXTURES / "claude-p" / "result.json").read_text())
    record = record_from_print_result(result, agent_id="test-agent")
    # dominant model by costUSD, never "first key"
    assert record["model"] == "demo-model-large"
    assert set(record["models"]) == {"demo-model-large", "demo-model-small"}
    assert record["llm_calls"] == 6  # only explicit modelCalls summed
    assert "permission_denials" not in record  # removed from alr/0.1; never emitted
    assert record["cost_usd"] == pytest.approx(0.42)
    assert record["pricing_source"] == "harness_reported"
    assert record["turns"] == 4


# ------------------------------------------------------------------ sink

@pytest.mark.smoke
def test_sink_resolution_order(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "env.jsonl"))
    assert resolve_sink_path(tmp_path / "arg.jsonl") == tmp_path / "arg.jsonl"
    assert resolve_sink_path() == tmp_path / "env.jsonl"
    monkeypatch.delenv("ALR_EMIT_SINK")
    monkeypatch.delenv("ALR_EMIT_HOME")
    assert resolve_sink_path() == Path.home() / ".alr-emit" / "records.jsonl"


@pytest.mark.smoke
def test_sink_creates_parents_and_appends(tmp_path):
    sink = JsonlSink(tmp_path / "deep" / "nested" / "records.jsonl")
    sink({"a": 1})
    sink({"b": 2})
    lines = sink.path.read_text().splitlines()
    assert [json.loads(line) for line in lines] == [{"a": 1}, {"b": 2}]


# ----------------------------------------------------------- portability

def _guarded_imports(tree: ast.AST) -> set[int]:
    """ids of import nodes directly inside a ``try`` that handles ImportError."""
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        if any(
            isinstance(h.type, ast.Name) and h.type.id in ("ImportError", "ModuleNotFoundError")
            for h in node.handlers
        ):
            guarded.update(
                id(stmt) for stmt in node.body if isinstance(stmt, (ast.Import, ast.ImportFrom))
            )
    return guarded


def test_portability_no_posix_only_imports():
    """A POSIX-only module (or Windows-only ``msvcrt``) may be imported only under
    a guard that falls back (the sink's optional advisory lock, the otel pid
    file's lock), never unconditionally."""
    banned_imports = {"fcntl", "termios", "pwd", "grp", "msvcrt"}
    for source in (PACKAGE_ROOT / "alr_emit").rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        guarded = _guarded_imports(tree)
        for node in ast.walk(tree):
            if id(node) in guarded:
                continue
            if isinstance(node, ast.Import):
                names = {alias.name.split(".")[0] for alias in node.names}
                assert not names & banned_imports, f"{source}: {names}"
            elif isinstance(node, ast.ImportFrom):
                module = (node.module or "").split(".")[0]
                assert module not in banned_imports, f"{source}: {module}"
            elif isinstance(node, ast.Attribute):
                if node.attr == "fork" and isinstance(node.value, ast.Name):
                    assert node.value.id != "os", f"{source}: os.fork call"


# -------------------------------------------------------------- negative

def test_build_record_rejects_unknown_field():
    with pytest.raises(TypeError):
        build_record(
            request_id="r-1",
            agent_id="a-1",
            outcome="ok",
            finished_at="2026-01-06T00:00:00+00:00",
            cost_usd=None,
            pricing_source="unknown",
            internal_hostname="not-a-field",  # no field slot, no leak
        )


def test_build_record_rejects_bad_enums_and_tokens():
    kwargs = dict(
        request_id="r-1",
        agent_id="a-1",
        outcome="ok",
        finished_at="2026-01-06T00:00:00+00:00",
        cost_usd=None,
        pricing_source="unknown",
    )
    with pytest.raises(ValueError):
        build_record(**{**kwargs, "outcome": "partial"})
    with pytest.raises(ValueError):
        build_record(**{**kwargs, "pricing_source": "guessed"})
    with pytest.raises(ValueError):
        build_record(**{**kwargs, "tokens": {"gpu_seconds": 1}})
    with pytest.raises(ValueError):
        build_record(**{**kwargs, "tokens": {"input": -1}})


def test_build_record_rejects_non_numeric_cost():
    kwargs = dict(
        request_id="r-1",
        agent_id="a-1",
        outcome="ok",
        finished_at="2026-01-06T00:00:00+00:00",
        pricing_source="harness_reported",
    )
    with pytest.raises(ValueError):
        build_record(**kwargs, cost_usd="1.0")  # numeric string is not a number
    with pytest.raises(ValueError):
        build_record(**kwargs, cost_usd=True)  # bool is not a cost


def test_validate_record_rejects_bad_task_class_and_tag():
    base = build_record(
        request_id="r-1",
        agent_id="a-1",
        outcome="ok",
        finished_at="2026-01-06T00:00:00+00:00",
        cost_usd=None,
        pricing_source="unknown",
    )
    ok, reason = validate_record({**base, "task_class": "UPPER"})
    assert not ok
    assert "task_class" in reason
    ok, reason = validate_record({**base, "tags": ["has space"]})
    assert not ok
    assert "tag" in reason


# ------------------------------ pre-publication amendment: new field set

_BASE = dict(
    request_id="r-1",
    agent_id="a-1",
    outcome="ok",
    finished_at="2026-01-06T00:00:00+00:00",
    cost_usd=0.5,
    pricing_source="harness_reported",
)


def test_build_record_has_no_permission_denials_slot():
    with pytest.raises(TypeError):
        build_record(**_BASE, permission_denials=0)


@needs_real_captures
def test_no_adapter_emits_permission_denials():
    for record in all_fixture_records():
        assert "permission_denials" not in record


@spec_present
def test_oracle_new_fields_pass_both_validators():
    import jsonschema

    validator = jsonschema.Draft202012Validator(_schema("alr-0.1.schema.json"))
    for basis in ("metered", "api-equivalent"):
        record = build_record(**_BASE, cost_basis=basis, attempt=2, supersedes="prev-id")
        validator.validate(record)
        assert validate_record(record) == (True, "")


@spec_present
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cost_basis", "api-key"),
        ("cost_basis", 1),
        ("attempt", 0),
        ("attempt", 1.5),
        ("attempt", "1"),
        ("attempt", True),
        ("supersedes", 7),
    ],
)
def test_oracle_new_fields_rejected_by_both_validators(field, value):
    import jsonschema

    record = {**build_record(**_BASE), field: value}
    ok, reason = validate_record(record)
    assert not ok
    assert field in reason
    errors = list(
        jsonschema.Draft202012Validator(_schema("alr-0.1.schema.json")).iter_errors(record)
    )
    assert errors


def test_new_fields_null_equals_omitted():
    record = build_record(**_BASE, cost_basis=None, attempt=None, supersedes=None)
    for field in ("cost_basis", "attempt", "supersedes"):
        assert field not in record
    explicit_nulls = {**record, "cost_basis": None, "attempt": None, "supersedes": None}
    assert validate_record(explicit_nulls) == (True, "")


def test_build_record_rejects_bad_new_fields():
    with pytest.raises(ValueError):
        build_record(**_BASE, cost_basis="subscription")
    for bad in (0, -1, 1.0, True):
        with pytest.raises(ValueError):
            build_record(**_BASE, attempt=bad)
    for bad in ("", 3):
        with pytest.raises(ValueError):
            build_record(**_BASE, supersedes=bad)


def test_cost_basis_resolution_and_never_guessed(monkeypatch):
    from alr_emit.costmap import resolve_cost_basis

    parsed = parse_transcript(TRAPS, session_id="filename-derived")
    # nothing declared: omitted, even though a harness figure is present
    assert "cost_basis" not in record_from_transcript(parsed, agent_id="t")
    monkeypatch.setenv("ALR_EMIT_COST_BASIS", "api-equivalent")
    assert record_from_transcript(parsed, agent_id="t")["cost_basis"] == "api-equivalent"
    # explicit argument beats the environment
    assert (
        record_from_transcript(parsed, agent_id="t", cost_basis="metered")["cost_basis"]
        == "metered"
    )
    # an unrecognised environment value is ignored, never guessed or fatal
    monkeypatch.setenv("ALR_EMIT_COST_BASIS", "subscription")
    assert resolve_cost_basis() is None
    with pytest.raises(ValueError):
        resolve_cost_basis("subscription")


def test_hook_cost_basis_flag(monkeypatch, tmp_path):
    transcript = tmp_path / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl"
    shutil.copy(TRAPS, transcript)
    sink_path = tmp_path / "records.jsonl"
    event = json.loads(
        (FIXTURES / "claude-code" / "hook-event-sessionend.json").read_text()
    )
    event["transcript_path"] = str(transcript)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert main(["--sink", str(sink_path), "--grain", "session", "--cost-basis", "api-equivalent"]) == 0
    record = json.loads(sink_path.read_text().splitlines()[0])
    assert record["cost_basis"] == "api-equivalent"
    assert validate_record(record) == (True, "")


@pytest.mark.smoke
def test_sink_lineage_index(tmp_path):
    sink = JsonlSink(tmp_path / "records.jsonl")
    assert sink.lineage() == {}  # missing file is an empty index
    a1 = build_record(**_BASE, alr_id="a1", harness="h")
    a2 = build_record(**_BASE, alr_id="a2", harness="h", attempt=5)
    other = build_record(**{**_BASE, "request_id": "r-2"}, alr_id="b1", harness="x")
    for document in (a1, a2, other):
        sink(document)
    sink({"alr_schema": "alr-grade/0.1", "request_id": "r-1"})  # not a record
    with sink.path.open("a", encoding="utf-8") as fh:
        fh.write("not json\n")
    assert sink.lineage() == {"r-1": (6, "a2"), "r-2": (2, "b1")}
    assert sink.lineage("h") == {"r-1": (6, "a2")}


# ------------------------------------- v0.1 amendment (lineage rules)


@spec_present
def test_oracle_empty_supersedes_rejected_by_both_validators():
    import jsonschema

    record = {**build_record(**_BASE), "supersedes": ""}
    assert validate_record(record)[0] is False
    validator = jsonschema.Draft202012Validator(_schema("alr-0.1.schema.json"))
    assert list(validator.iter_errors(record))


def test_self_supersession_rejected():
    with pytest.raises(ValueError):
        build_record(**_BASE, alr_id="same", supersedes="same")
    record = {**build_record(**_BASE, alr_id="same"), "supersedes": "same"}
    assert validate_record(record) == (False, "supersedes must not name the record itself")


@spec_present
def test_oracle_targeted_cost_correction_passes_both_validators():
    import jsonschema

    correction = build_cost_correction(
        request_id="r-1", cost_usd=1.2, reason="reprice one record",
        alr_id="a-1", cost_basis="api-equivalent",
    )
    assert correction["alr_id"] == "a-1"
    assert correction["cost_basis"] == "api-equivalent"
    jsonschema.Draft202012Validator(_schema("alr-cost-0.1.schema.json")).validate(correction)
    assert validate_cost_correction(correction) == (True, "")
    legacy = build_cost_correction(request_id="r-1", cost_usd=1.2, reason="reprice")
    assert "alr_id" not in legacy and "cost_basis" not in legacy


@spec_present
@pytest.mark.parametrize(("field", "value"), [("alr_id", ""), ("alr_id", 7),
                                              ("cost_basis", "api-key")])
def test_oracle_bad_cost_correction_fields_rejected_by_both_validators(field, value):
    import jsonschema

    correction = {**build_cost_correction(request_id="r-1", cost_usd=1.0, reason="x"),
                  field: value}
    ok, reason = validate_cost_correction(correction)
    assert not ok and field in reason
    validator = jsonschema.Draft202012Validator(_schema("alr-cost-0.1.schema.json"))
    assert list(validator.iter_errors(correction))
    with pytest.raises(ValueError):
        build_cost_correction(request_id="r-1", cost_usd=1.0, reason="x", **{field: value})


def test_sink_protocol_does_not_require_lineage():
    from alr_emit.adapters.sdk import record_from_sdk_usage
    from alr_emit.sink import Sink

    assert "lineage" not in Sink.__dict__
    seen = []

    def plain_function_sink(document):
        seen.append(document)

    sink: Sink = plain_function_sink
    record = record_from_sdk_usage({"input_tokens": 3}, agent_id="test-agent", sink=sink)
    assert seen == [record]


@pytest.mark.parametrize("value", ["2026-10-03T10:00:00", "2026-02-30T10:00:00Z", "soon"])
def test_offsetless_or_bad_timestamps_rejected(value):
    record = {**build_record(**_BASE), "emitted_at": value}
    assert validate_record(record) == (
        False, "emitted_at must be an RFC 3339 date-time with an offset")
    record = {**build_record(**_BASE), "started_at": value}
    assert validate_record(record)[0] is False
    grade = {**build_grade(request_id="r-1", grade=3, grader="g"), "graded_at": value}
    assert validate_grade(grade)[0] is False
    correction = {**build_cost_correction(request_id="r-1", cost_usd=1.0, reason="x"),
                  "occurred_at": value}
    assert validate_cost_correction(correction)[0] is False


def test_emitted_timestamps_carry_an_offset():
    record = build_record(**_BASE)
    assert validate_record(record) == (True, "")
    assert record["emitted_at"].endswith("+00:00")


# --------------------- amendment: turn_index, parent link, widened tags


def test_new_fields_validated_like_the_schema():
    base = _min_record()
    for good in ({"turn_index": 1}, {"turn_index": None}, {"parent_request_id": "q0"},
                 {"parent_request_id": None}, {"parent_inclusion": "separate"},
                 {"parent_inclusion": "cost_in_parent"},
                 {"parent_inclusion": "included_in_parent"}, {"parent_inclusion": None}):
        assert validate_record({**base, **good}) == (True, ""), good
    for bad in ({"turn_index": 0}, {"turn_index": True}, {"turn_index": "1"},
                {"parent_request_id": ""}, {"parent_request_id": 1},
                {"parent_inclusion": "included"}, {"parent_inclusion": 1}):
        assert validate_record({**base, **bad})[0] is False, bad


@pytest.mark.parametrize("tag", ["effort:ACME-26-C-0001", "phase:ACME-26-C-0001.1:x", "x" * 128])
def test_widened_tag_pattern_accepts(tag):
    record = _min_record()
    assert validate_record({**record, "tags": [tag]}) == (True, "")


@pytest.mark.parametrize("tag", ["has space", "a/b", "", "x" * 129])
def test_widened_tag_pattern_rejects(tag):
    assert validate_record({**_min_record(), "tags": [tag]})[0] is False


def _min_record():
    return {
        "alr_id": "r1", "alr_schema": "alr/0.1", "request_id": "q1", "agent_id": "a1",
        "outcome": "ok", "emitted_at": "2026-08-13T00:00:00Z",
        "finished_at": "2026-08-13T00:00:00Z", "tokens": {}, "cost_usd": None,
        "cost_is_partial": False, "pricing_source": "computed", "synthetic": False,
    }


# --------------------- validate_tag_event


def _tag_event(**overrides):
    event = {
        "alr_schema": "alr-tag/0.1", "tag_id": "t1", "tag": "effort:ACME-26-C-0001",
        "action": "add", "request_id": "q1", "tagged_by": "h1",
        "tagged_at": "2026-08-13T00:00:00Z",
    }
    event.update(overrides)
    return event


def test_validate_tag_event_accepts_and_null_equals_omitted():
    from alr_emit import validate_tag_event
    assert validate_tag_event(_tag_event()) == (True, "")
    assert validate_tag_event(_tag_event(alr_id=None, reason=None)) == (True, "")
    assert validate_tag_event(_tag_event(alr_id="r1", reason="why", extra=1)) == (True, "")
    assert validate_tag_event(_tag_event(action="remove")) == (True, "")


@pytest.mark.parametrize(
    "bad",
    [
        {"alr_schema": "alr-grade/0.1"}, {"action": "toggle"}, {"action": None},
        {"tag": "has space"}, {"tag": "a/b"}, {"tag": ""}, {"tag": "x" * 129}, {"tag": 5},
        {"tag_id": 3}, {"request_id": None}, {"tagged_by": 1},
        {"tagged_at": "2026-08-13T00:00:00"}, {"tagged_at": "nope"},
        {"alr_id": ""}, {"alr_id": 4}, {"reason": 7},
    ],
)
def test_validate_tag_event_rejects(bad):
    from alr_emit import validate_tag_event
    assert validate_tag_event(_tag_event(**bad))[0] is False


@pytest.mark.parametrize("missing", ["tag_id", "tag", "action", "request_id", "tagged_by", "tagged_at"])
def test_validate_tag_event_requires(missing):
    from alr_emit import validate_tag_event
    event = _tag_event()
    del event[missing]
    assert validate_tag_event(event)[0] is False
    assert validate_tag_event([])[0] is False
