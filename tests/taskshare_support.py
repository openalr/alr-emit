"""Synthetic sessions whose turns state shares of the session's cost (SPEC 2.2), for the
per-key split: a turn's share is booked under the turn's own value of a reserved key, and
the session keeps the remainder under its own value.

Every record, name and figure here is made up. Figures are binary-exact (halves and
quarters), so a sum and a difference are exact in a double and in a decimal alike.

Each fixture is a list of record documents, written by ``write`` and read by the engine.
The session record carries its cost; each turn is ``cost_in_parent`` with ``cost_usd``
null and its ``cost_share_usd``.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

from alr_emit.record import build_record
from alr_emit.viewer import cli

from reserved_key_support import as_written_tags

WHEN = "2026-10-02T10:00:00Z"
LATER = "2026-10-02T11:00:00Z"
TOKENS = {"input": 100, "output": 10}
TOKEN_WEIGHTED = "token-weighted"


def session(request_id: str, cost: float | None, tags, *, basis: str | None = "metered",
            sid: str | None = None, emitted: str = LATER) -> dict:
    """A session record: its effective cost is ``cost``; it is written after its turns."""
    doc = build_record(
        request_id=request_id, agent_id="agent-s", outcome="ok", finished_at=emitted,
        emitted_at=emitted, cost_usd=cost,
        pricing_source="harness_reported" if cost is not None else "unknown",
        harness="acme-cli", cost_basis=basis, session_id=sid or request_id,
        tokens={"input": 0, "output": 0})
    doc.update(as_written_tags({"tags": list(tags)}))
    return doc


def turn(parent: str, index: int, share: float | None, tags, *, basis: str | None = "metered",
         allocation: str | None = TOKEN_WEIGHTED, sid: str | None = None,
         emitted: str = WHEN) -> dict:
    """A turn of ``parent``: its cost is inside the session's; ``share`` is its part of it."""
    doc = build_record(
        request_id=f"{parent}:t{index}", agent_id="agent-s", outcome="ok", finished_at=emitted,
        emitted_at=emitted, cost_usd=None,
        pricing_source="harness_reported" if share is not None else "unknown",
        harness="acme-cli", cost_basis=basis if share is not None else None,
        session_id=sid or parent, tokens=dict(TOKENS), turn_index=index,
        parent_request_id=parent, parent_inclusion="cost_in_parent", cost_share_usd=share,
        cost_allocation=allocation if share is not None else None)
    doc.update(as_written_tags({"tags": list(tags)}))
    return doc


def write(path: Path, docs) -> Path:
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    return path


def summary_json(paths, by: str) -> dict:
    out = io.StringIO()
    assert cli.main(["summary", "--by", by, "--json", "--tz", "utc", *map(str, paths)],
                    out=out) == 0
    return json.loads(out.getvalue())


def summary_text(paths, by: str) -> str:
    out = io.StringIO()
    assert cli.main(["summary", "--by", by, "--tz", "utc", *map(str, paths)], out=out) == 0
    return out.getvalue()


def ev_json(paths, as_of: str = "2026-11-01T00:00:00Z") -> dict:
    out = io.StringIO()
    assert cli.main(["ev", "--json", "--as-of", as_of, *map(str, paths)], out=out) == 0
    return json.loads(out.getvalue())


def ev_text(paths, as_of: str = "2026-11-01T00:00:00Z") -> str:
    out = io.StringIO()
    assert cli.main(["ev", "--as-of", as_of, *map(str, paths)], out=out) == 0
    return out.getvalue()


def rows(doc: dict) -> dict:
    return {r["key"]: r for r in doc["rows"]}


def metered(row: dict) -> float | None:
    figure = row["reported"].get("metered")
    return None if figure is None else figure["cost_usd"]


# ------------------------------------------------------------------ the fixtures

def two_tasks(key: str = "task", allocation: str | None = TOKEN_WEIGHTED) -> list[dict]:
    """(a) One session of 10.00 that worked on two values of ``key``, tagged on different
    turns: the first turn's share 6.00 is under ``design``, the second's 3.00 under ``build``;
    the session itself carries ``build`` (its last value) and keeps the remainder 1.00."""
    proj = [] if key == "project" else ["project:P1"]
    return [
        session("s-a", 10.0, proj + [f"{key}:build"]),
        turn("s-a", 1, 6.0, proj + [f"{key}:design"], allocation=allocation),
        turn("s-a", 2, 3.0, proj + [f"{key}:build"], allocation=allocation),
    ]


def over_share(key: str = "task") -> list[dict]:
    """(b) Shares above the session's cost: 4.00 + 3.00 of a 5.00 session; the session's own
    value keeps -2.00."""
    proj = [] if key == "project" else ["project:P1"]
    return [
        session("s-b", 5.0, proj + [f"{key}:build"]),
        turn("s-b", 1, 4.0, proj + [f"{key}:design"]),
        turn("s-b", 2, 3.0, proj + [f"{key}:review"]),
    ]


def remainder_none(key: str = "task") -> list[dict]:
    """(c) The session carries no value of ``key``: its remainder 3.00 is under ``(none)``."""
    proj = [] if key == "project" else ["project:P1"]
    return [
        session("s-c", 8.0, proj),
        turn("s-c", 1, 5.0, proj + [f"{key}:design"]),
    ]


def ambiguous_turn(key: str = "task") -> list[dict]:
    """(d) A turn with two values of ``key``: its share 1.00 is under ``(ambiguous)``."""
    proj = [] if key == "project" else ["project:P1"]
    return [
        session("s-d", 4.0, proj + [f"{key}:build"]),
        turn("s-d", 1, 1.0, proj + [f"{key}:design", f"{key}:review"]),
    ]


def older_emitters(key: str = "task") -> list[dict]:
    """(e) Two older sessions, booked whole: one with no turn records (7.00), one whose turn
    states no share (2.00, its turn under ``design``)."""
    proj = [] if key == "project" else ["project:P1"]
    return [
        session("s-e1", 7.0, proj + [f"{key}:build"]),
        session("s-e2", 2.0, proj + [f"{key}:build"]),
        turn("s-e2", 1, None, proj + [f"{key}:design"]),
    ]


def two_bases(key: str = "task") -> list[dict]:
    """(i) A metered session of 10.00 with a metered share 6.00 under ``design``; an
    api-equivalent session of 4.00 with a share 1.00 under ``design``; and a turn that states
    an api-equivalent share of a metered session (2.00 session), which is in no basis the
    session holds and so moves nothing."""
    proj = [] if key == "project" else ["project:P1"]
    return [
        session("s-m", 10.0, proj + [f"{key}:build"]),
        turn("s-m", 1, 6.0, proj + [f"{key}:design"]),
        session("s-q", 4.0, proj + [f"{key}:build"], basis="api-equivalent"),
        turn("s-q", 1, 1.0, proj + [f"{key}:design"], basis="api-equivalent"),
        session("s-x", 2.0, proj + [f"{key}:build"]),
        turn("s-x", 1, 0.5, proj + [f"{key}:design"], basis="api-equivalent"),
    ]


def partial_share(key: str = "task") -> list[dict]:
    """A 10.00 session under ``build`` with two measured turns: the first's share 3.00 under
    ``design`` is ``cost_is_partial`` (a lower bound); the second's 2.00 under ``build`` is
    whole. ``build`` holds the whole share and the remainder 5.00 (the control)."""
    proj = [] if key == "project" else ["project:P1"]
    docs = [
        session("s-p", 10.0, proj + [f"{key}:build"]),
        turn("s-p", 1, 3.0, proj + [f"{key}:design"], allocation=None),
        turn("s-p", 2, 2.0, proj + [f"{key}:build"], allocation=None),
    ]
    docs[1]["cost_is_partial"] = True
    return docs


FIXTURES = {"two_tasks": two_tasks, "over_share": over_share, "remainder_none": remainder_none,
            "ambiguous_turn": ambiguous_turn, "older_emitters": older_emitters,
            "two_bases": two_bases}

# Each fixture's total per basis, by hand: shares never change a total.
TOTALS = {
    "two_tasks": {"metered": 10.0},
    "over_share": {"metered": 5.0},
    "remainder_none": {"metered": 8.0},
    "ambiguous_turn": {"metered": 4.0},
    "older_emitters": {"metered": 9.0},
    "two_bases": {"metered": 12.0, "api-equivalent": 4.0},
}


def plan(tasks=("design", "build", "review"), basis: str = "metered") -> dict:
    """A plan for project P1 issued before every record, one task per name."""
    return {"alr_schema": "alr-plan/0.1", "project": "P1", "cost_basis": basis,
            "plan_version": 1, "issued_at": "2026-10-01T00:00:00Z", "issued_by": "owner-1",
            "tasks": [{"task": t, "budget_usd": 10} for t in tasks]}
