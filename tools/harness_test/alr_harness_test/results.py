"""A run's result as JSON, and the markdown results table made from runs.

One row per machine and harness, one column per scenario, then Notes. A cell
is ``pass``, or the failing assertion's short reason, or ``n/a`` for a
scenario that was not run.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

HARNESS_LABELS = {"claude-code": "Claude Code", "grok": "Grok Build", "hermes": "Hermes"}
REASON_MAX = 80
SCHEMA = "harness-test-result/1"


def build_result(header: Mapping[str, Any], scenarios: Iterable[Mapping[str, Any]],
                 notes: str = "") -> dict[str, Any]:
    """The JSON object a run writes: a header (machine, harness, version,
    started) and one entry per scenario (id, title, status, reason)."""
    for key in ("machine", "harness", "version"):
        if not header.get(key):
            raise ValueError(f"result header lacks {key}")
    return {"schema": SCHEMA, "header": dict(header),
            "scenarios": [{k: s.get(k, "") for k in ("id", "title", "status", "reason")} for s in scenarios],
            "notes": notes}


def write_result(path: Path | str, result: Mapping[str, Any]) -> None:
    Path(path).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_results(paths: Iterable[Path | str]) -> list[dict[str, Any]]:
    out = []
    for p in paths:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA:
            raise ValueError(f"{p}: not a harness-test result (schema {data.get('schema')!r})")
        out.append(data)
    return out


def _cell(text: str) -> str:
    one = " ".join(str(text).split()).replace("|", "\\|")
    return one if len(one) <= REASON_MAX else one[: REASON_MAX - 1] + "…"


def _status_cell(entry: Mapping[str, Any] | None) -> str:
    if entry is None or entry.get("status") == "not_run":
        return "n/a"
    if entry["status"] == "pass":
        return "pass"
    reason = str(entry.get("reason", "")).strip()
    return _cell(reason) if reason else "fail"


def render_table(runs: Sequence[Mapping[str, Any]]) -> str:
    """The markdown table for ``runs`` (result objects), rows in the order given."""
    ids: list[str] = []
    for run in runs:
        for s in run["scenarios"]:
            if s["id"] not in ids:
                ids.append(s["id"])
    head = ["Machine", "Harness (version)", *ids, "Notes"]
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    for run in runs:
        h = run["header"]
        by_id = {s["id"]: s for s in run["scenarios"]}
        label = HARNESS_LABELS.get(h["harness"], h["harness"])
        cells = [_cell(h["machine"]), f"{_cell(label)} ({_cell(h['version'])})",
                 *(_status_cell(by_id.get(i)) for i in ids), _cell(run.get("notes", ""))]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
