"""Shared builders for the ``alr export`` tests: documents of every 0.1 type, a
corpus file writer, a runner, and the frozen JSON Schemas (jsonschema)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from alr_emit.viewer import cli

SCHEMA_DIR = Path(__file__).resolve().parent / "fixtures" / "openalr_tools" / "schema"
SCHEMA_FILES = {
    "alr/0.1": "alr-0.1.schema.json", "alr-grade/0.1": "alr-grade-0.1.schema.json",
    "alr-cost/0.1": "alr-cost-0.1.schema.json", "alr-tag/0.1": "alr-tag-0.1.schema.json",
    "alr-plan/0.1": "alr-plan-0.1.schema.json",
    "alr-acceptance/0.1": "alr-acceptance-0.1.schema.json",
}


def record(n: int, *, project: str = "pa", task: str = "ta", day: int = 4, **extra) -> dict:
    doc = {
        "alr_schema": "alr/0.1", "alr_id": f"alr-{n}", "request_id": f"req-{n}",
        "agent_id": f"agent-{n}", "outcome": "ok",
        "emitted_at": f"2026-03-{day:02d}T05:06:08Z", "finished_at": f"2026-03-{day:02d}T05:06:07Z",
        "tokens": {"input": 10 * n, "output": n}, "cost_usd": 0.5 * n,
        "cost_is_partial": False, "pricing_source": "harness_reported", "synthetic": False,
        "model": "m-large", "harness": "claude-code", "session_id": f"sess-{n}",
        "tags": [f"project:{project}", f"task:{task}"], "origin_kind": "human",
        "cost_basis": "metered",
    }
    doc.update(extra)
    return doc


def tag_event(n: int, request: int, tag: str, **extra) -> dict:
    return {"alr_schema": "alr-tag/0.1", "tag_id": f"tag-{n}", "tag": tag, "action": "add",
            "request_id": f"req-{request}", "tagged_by": "person-a",
            "tagged_at": "2026-03-05T00:00:00Z", **extra}


def grade(n: int, request: int, **extra) -> dict:
    return {"alr_schema": "alr-grade/0.1", "grade_id": f"grade-{n}", "request_id": f"req-{request}",
            "grade": 4, "grader": "person-b", "graded_at": "2026-03-05T01:00:00Z", **extra}


def cost_fix(n: int, request: int, **extra) -> dict:
    return {"alr_schema": "alr-cost/0.1", "correction_id": f"fix-{n}", "request_id": f"req-{request}",
            "cost_usd": 3.25, "reason": "invoice", "occurred_at": "2026-03-05T02:00:00Z", **extra}


def plan(project: str = "pa", **extra) -> dict:
    return {"alr_schema": "alr-plan/0.1", "project": project, "cost_basis": "metered",
            "plan_version": 1, "issued_at": "2026-03-01T00:00:00Z", "issued_by": "person-c",
            "tasks": [{"task": "ta", "budget_usd": 12.5, "planned_start": "2026-03-01",
                       "planned_finish": "2026-03-09",
                       "human_baseline": [{"role": "engineer", "hours": 8, "rate_usd": 100}],
                       "baseline_method": "estimate", "baseline_note": "a rough note"}],
            **extra}


def acceptance(project: str = "pa", task: str = "ta", **extra) -> dict:
    return {"alr_schema": "alr-acceptance/0.1", "project": project, "task": task, "seq": 1,
            "accepted_at": "2026-03-08T00:00:00Z", "accepted_by": "person-d", "withdrawn": False,
            "grade": 5, "evidence": "commit 1234", "reason": "done", **extra}


def line(doc: dict, spaced: bool = False) -> bytes:
    """A document as one line; ``spaced`` is not canonical (spaces, member order)."""
    if spaced:
        return json.dumps(doc, separators=(", ", ": ")).encode("utf-8")
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


def write(path: Path, *lines: bytes, tail: bytes = b"") -> Path:
    path.write_bytes(b"".join(ln + b"\n" for ln in lines) + tail)
    return path


def run(argv, capsys):
    """``alr export ...``: (exit status, standard output, standard error)."""
    out = io.StringIO()
    try:
        code = cli.main(["export", *argv], out=out)
    except SystemExit as exc:
        code = exc.code
    return code, out.getvalue(), capsys.readouterr().err


def validators():
    import jsonschema

    from alr_emit.viewer.resolve import is_rfc3339

    checker = jsonschema.FormatChecker(formats=())
    checker.checks("date-time")(lambda v: not isinstance(v, str) or is_rfc3339(v))
    out = {}
    for name, file in SCHEMA_FILES.items():
        schema = json.loads((SCHEMA_DIR / file).read_text(encoding="utf-8"))
        cls = jsonschema.validators.validator_for(schema)
        out[name] = cls(schema, format_checker=checker)
    return out


def assert_schema_valid(raw_lines) -> int:
    """Every line validates against its frozen JSON Schema; returns the count."""
    checks = validators()
    count = 0
    for raw in raw_lines:
        doc = json.loads(raw)
        errors = [e.message for e in checks[doc["alr_schema"]].iter_errors(doc)]
        assert errors == [], (raw, errors)
        count += 1
    return count
