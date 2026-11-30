"""Builders for OpenALR amendment events.

Amendments never edit a record in place. They are append-only events
joined to a record by ``request_id``. The LATEST grade for a request
wins, by ``graded_at``. A cost correction replaces the cost of the one
record it names in ``alr_id`` (or, without one, of the request's records
emitted by its ``occurred_at``); the latest correction per record wins,
by ``occurred_at``, and totals are kept per ``cost_basis`` (SPEC §3.2.1).
A tag event adds or removes ONE tag on a request's records (or on one
record's lineage, with ``alr_id``); per tag, the latest by ``tagged_at``
wins.
"""

from __future__ import annotations

import uuid
from typing import Any

from alr_emit.record import COST_BASES, utc_now_iso

GRADE_SCHEMA = "alr-grade/0.1"
COST_SCHEMA = "alr-cost/0.1"
TAG_SCHEMA = "alr-tag/0.1"


def build_grade(
    *,
    request_id: str,
    grade: int,
    grader: str,
    comment: str | None = None,
    grade_id: str | None = None,
    graded_at: str | None = None,
) -> dict[str, Any]:
    """Build an ``alr-grade/0.1`` quality-grade event.

    ``grade`` is an integer 1 (worst) to 5 (best); ``comment`` is an
    optional free-text rationale (omitted when None). Grades are
    append-only and latest-wins by ``graded_at``: to change a grade,
    emit a new event for the same ``request_id`` — never rewrite.
    """
    if not isinstance(grade, int) or isinstance(grade, bool) or not 1 <= grade <= 5:
        raise ValueError(f"grade must be an integer 1..5, got {grade!r}")
    event: dict[str, Any] = {
        "alr_schema": GRADE_SCHEMA,
        "grade_id": grade_id if grade_id is not None else str(uuid.uuid4()),
        "request_id": request_id,
        "grade": grade,
        "grader": grader,
        "graded_at": graded_at if graded_at is not None else utc_now_iso(),
    }
    if comment is not None:
        event["comment"] = comment
    return event


def build_cost_correction(
    *,
    request_id: str,
    cost_usd: float,
    reason: str,
    source: str | None = None,
    correction_id: str | None = None,
    occurred_at: str | None = None,
    alr_id: str | None = None,
    cost_basis: str | None = None,
) -> dict[str, Any]:
    """Build an ``alr-cost/0.1`` cost-correction event.

    ``cost_usd`` is REQUIRED and never null — a correction always knows
    its figure (an unknown cost stays null on the record itself, it is
    not "corrected" to a guess). ``alr_id`` names the one record (same
    ``request_id``) whose cost this replaces — pass it whenever you know
    it; without it the correction is request-scoped. ``cost_basis`` is the
    corrected figure's basis; omitted, it takes the corrected record's.
    Both are omitted when None. Corrections are append-only and
    latest-wins per record by ``occurred_at``.
    """
    if not isinstance(cost_usd, (int, float)) or isinstance(cost_usd, bool):
        raise ValueError(f"cost_usd must be a number, got {cost_usd!r}")
    if alr_id is not None and (not isinstance(alr_id, str) or not alr_id):
        raise ValueError(f"alr_id must be a non-empty string or None, got {alr_id!r}")
    if cost_basis is not None and cost_basis not in COST_BASES:
        raise ValueError(f"cost_basis must be one of {COST_BASES} or None, got {cost_basis!r}")
    event: dict[str, Any] = {
        "alr_schema": COST_SCHEMA,
        "correction_id": correction_id if correction_id is not None else str(uuid.uuid4()),
        "request_id": request_id,
        "cost_usd": cost_usd,
        "reason": reason,
        "occurred_at": occurred_at if occurred_at is not None else utc_now_iso(),
    }
    if source is not None:
        event["source"] = source
    if alr_id is not None:
        event["alr_id"] = alr_id
    if cost_basis is not None:
        event["cost_basis"] = cost_basis
    return event


TAG_ACTIONS = ("add", "remove")
# The extension field naming the move a tag event belongs to (``alr tag --move``,
# ``/alr-tag move``); the session event of a ``--from-now`` move carries it too.
MOVE_FIELD = "x_move"


def build_tag(
    *,
    request_id: str,
    tag: str,
    tagged_by: str,
    action: str = "add",
    alr_id: str | None = None,
    reason: str | None = None,
    tag_id: str | None = None,
    tagged_at: str | None = None,
    move_id: str | None = None,
) -> dict[str, Any]:
    """Build an ``alr-tag/0.1`` event that adds or removes one tag.

    Without ``alr_id`` the event applies to every record of
    ``request_id``; with it, only to that record's lineage. Tags are
    append-only and latest-wins per tag by ``tagged_at``: to undo an
    ``add``, emit a ``remove`` — never rewrite. ``alr_id`` and ``reason``
    are omitted when None. The tag's pattern is checked by the validator.

    ``move_id`` (omitted when None) is the ``x_move`` extension field (SPEC 5
    reserves only the ``alr_`` prefix): ``alr tag --move`` writes, for each turn, a
    ``remove`` of the old tag and an ``add`` of the new one, every line of one move
    carrying the same id. A reader that ignores ``x_`` fields still applies both
    lines, so it computes the same tags.
    """
    if action not in TAG_ACTIONS:
        raise ValueError(f"action must be one of {TAG_ACTIONS}, got {action!r}")
    if not isinstance(tag, str) or not tag:
        raise ValueError(f"tag must be a non-empty string, got {tag!r}")
    if alr_id is not None and (not isinstance(alr_id, str) or not alr_id):
        raise ValueError(f"alr_id must be a non-empty string or None, got {alr_id!r}")
    event: dict[str, Any] = {
        "alr_schema": TAG_SCHEMA,
        "tag_id": tag_id if tag_id is not None else str(uuid.uuid4()),
        "tag": tag,
        "action": action,
        "request_id": request_id,
        "tagged_by": tagged_by,
        "tagged_at": tagged_at if tagged_at is not None else utc_now_iso(),
    }
    if alr_id is not None:
        event["alr_id"] = alr_id
    if reason is not None:
        event["reason"] = reason
    if move_id is not None:
        event[MOVE_FIELD] = move_id
    return event
