"""Pure helpers that DEFINE the eager turn-index rule.

Test support only. The hook paths apply the same rules:
Claude Code at ``UserPromptSubmit``, Hermes at ``pre_llm_call``.
"""

from __future__ import annotations

import copy
from typing import Any

import refuse_real_home  # noqa: F401  (refuses a real home at import, before any write)

from alr_emit.adapters.claude_code import is_user_turn


def eager_turn_index_at_ups(transcript_lines_visible: list[dict[str, Any]], prompt_id: str) -> int:
    """The index a turn takes at its ``UserPromptSubmit``.

    If a visible OPENING line (``is_user_turn``) carries ``prompt_id``, its 1-based position among
    the opening lines; else turns opened so far + 1. Off-by-one safe whether or not Claude Code has
    written the new prompt's line when the hook fires.
    """
    opened = 0
    for entry in transcript_lines_visible:
        if is_user_turn(entry):
            opened += 1
            if entry.get("promptId") == prompt_id:
                return opened
    return opened + 1


def with_pre_llm_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The fixture's events with a synthetic ``pre_llm_call`` before each turn's first call.

    The captured sequences predate the ``pre_llm_call`` registration, so the start of a turn is the
    first non-auxiliary event naming a new ``(session_id, turn_id)``.
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for event in events:
        kwargs = event["kwargs"]
        turn_id, session_id = kwargs.get("turn_id") or "", kwargs.get("session_id") or ""
        if event["hook"] in ("post_api_request", "post_tool_call", "post_llm_call") and turn_id:
            key = (session_id, turn_id)
            if key not in seen:
                seen.add(key)
                out.append(
                    {"hook": "pre_llm_call", "kwargs": {"turn_id": turn_id, "session_id": session_id}}
                )
        out.append(copy.deepcopy(event))
    return out


def eager_hermes_indexes(events: list[dict[str, Any]]) -> dict[tuple[str, str], int]:
    """``(session_id, turn_id) -> index``: per session, the count of ``pre_llm_call`` events whose
    ``turn_id`` is new, in the order the events arrive (START order, not flush order)."""
    counts: dict[str, int] = {}
    indexes: dict[tuple[str, str], int] = {}
    for event in events:
        if event["hook"] != "pre_llm_call":
            continue
        session_id, turn_id = event["kwargs"]["session_id"], event["kwargs"]["turn_id"]
        if (session_id, turn_id) in indexes:
            continue
        counts[session_id] = counts.get(session_id, 0) + 1
        indexes[(session_id, turn_id)] = counts[session_id]
    return indexes
