"""A small fixed record file for the ``--json`` tests (and nothing else)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from test_viewer import BOOK, rec, write_jsonl

from alr_emit.amendments import build_grade
from alr_emit.viewer import cli

SESSION = "sess-json-1"


def corpus_file(tmp_path: Path) -> tuple[Path, Path]:
    """A record file with a session of three turns (one metered, one with no
    cost that is estimated from the price book, one with no rate), a grade, a
    line that is not JSON and a document of another schema; and a price book."""
    t1 = rec(request_id="r-1", session_id=SESSION, turn_index=1, model="model-a",
             finished_at="2026-10-01T12:00:00Z", cost_usd=0.5, cost_basis="metered",
             tokens={"input": 1500, "output": 250, "cache_read": 20, "cache_write": 5},
             tags=["project:x", "effort:ACME-26-C-0001"])
    t2 = rec(request_id="r-2", session_id=SESSION, turn_index=2, model="model-a",
             finished_at="2026-10-01T12:10:00Z",
             tokens={"input": 2_000_000, "output": 10})
    t3 = rec(request_id="r-3", session_id=SESSION, turn_index=3, model="model-z",
             finished_at="2026-10-02T09:00:00Z", outcome="error",
             tokens={"input": 7})
    other = rec(request_id="r-4", session_id="sess-other", model="model-b",
                finished_at="2026-10-02T10:00:00Z", cost_usd=1.25, cost_basis="api-equivalent",
                tokens={"input": 10, "output": 1})
    grade = build_grade(request_id="r-1", grade=4, grader="me", graded_at="2026-10-02T00:00:00Z")
    foreign = {"alr_schema": "something-else/9", "x": 1}
    path = write_jsonl(tmp_path / "r.jsonl", [t1, t2, t3, other, grade, foreign, "{not json"])
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    return path, book


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()
