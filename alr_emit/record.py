"""Builder for OpenALR Agent Labor Records (``alr/0.1``).

One record describes one executed agent request/task, metadata only —
never prompt or response content. The builder exposes exactly the public
``alr/0.1`` field set: the twelve required fields plus the named optional
fields. There is no pass-through parameter, so a field the schema does
not name cannot enter a record through this API.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from alr_emit.tagmodel import one_value_per_reserved_key

ALR_SCHEMA = "alr/0.1"

OUTCOMES = ("ok", "error", "timeout", "blocked", "hitl_escalated", "interrupted")
PRICING_SOURCES = ("harness_reported", "computed", "unknown")
ORIGIN_KINDS = ("human", "agent", "system")
PARENT_INCLUSIONS = ("separate", "cost_in_parent", "included_in_parent")
COST_BASES = ("metered", "api-equivalent")
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write", "reasoning")


def utc_now_iso() -> str:
    """Current UTC time as an ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _clean_tokens(tokens: Mapping[str, int] | None) -> dict[str, int]:
    if tokens is None:
        return {}
    out: dict[str, int] = {}
    for key, value in tokens.items():
        if key not in TOKEN_KEYS:
            raise ValueError(
                f"unknown token counter {key!r}; allowed: {', '.join(TOKEN_KEYS)}"
            )
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"token counter {key!r} must be an int >= 0, got {value!r}")
        out[key] = value
    return out


def build_record(
    *,
    request_id: str,
    agent_id: str,
    outcome: str,
    finished_at: str,
    cost_usd: float | None,
    pricing_source: str,
    tokens: Mapping[str, int] | None = None,
    cost_is_partial: bool = False,
    synthetic: bool = False,
    alr_id: str | None = None,
    emitted_at: str | None = None,
    runtime: str | None = None,
    model: str | None = None,
    models: Sequence[str] | None = None,
    chain_id: str | None = None,
    conversation_id: str | None = None,
    harness: str | None = None,
    harness_version: str | None = None,
    assigned_at: str | None = None,
    started_at: str | None = None,
    wall_ms: int | None = None,
    llm_calls: int | None = None,
    turns: int | None = None,
    tool_calls: Sequence[Any] | None = None,
    tool_call_count: int | None = None,
    session_id: str | None = None,
    notional_value_usd: float | None = None,
    task_class: str | None = None,
    tags: Sequence[str] | None = None,
    origin_kind: str | None = None,
    cost_basis: str | None = None,
    billing_basis: str | None = None,
    pricing_version: str | None = None,
    attempt: int | None = None,
    supersedes: str | None = None,
    turn_index: int | None = None,
    parent_request_id: str | None = None,
    parent_inclusion: str | None = None,
    provider: str | None = None,
    credential: Mapping[str, Any] | None = None,
    cost_share_usd: float | None = None,
    cost_allocation: str | None = None,
) -> dict[str, Any]:
    """Build an ``alr/0.1`` record dict.

    Required fields are explicit parameters; ``alr_id`` (uuid4) and
    ``emitted_at`` (now, UTC) are generated when not supplied. Optional
    fields left at ``None`` are omitted from the result — the schema
    treats null and omitted as equivalent.

    Cost honesty: ``cost_usd`` must be a figure the harness actually
    reported (``pricing_source="harness_reported"``) or ``None`` with
    ``pricing_source="unknown"``. This builder never computes a cost.
    ``cost_basis`` says what that figure is — ``"metered"`` (money
    charged) or ``"api-equivalent"`` (a valuation at API list prices) —
    and is only set when the caller actually knows it.

    ``attempt`` is the 1-based ordinal of this record among the records
    the emitter produced for the same ``request_id``, fixed at emission.
    ``supersedes`` is the ``alr_id`` of an earlier record this one
    restates and replaces; set it ONLY when that is literally true —
    records sharing a ``request_id`` without it are summed by consumers.

    ``turn_index`` (1-based, fixed at emission), ``parent_request_id``
    and ``parent_inclusion`` are the spec's turn and parent-link fields;
    ``parent_inclusion`` is refused without ``parent_request_id``.

    ``provider`` (SPEC §2.2) is the service that served and billed the
    calls, as the adapter saw it exposed; never guessed. ``credential``
    (SPEC §2.4) names the billing credential: ``alr_emit.billing`` sanitizes it
    here too, so a member that looks like key material is dropped with a
    warning and an object with neither ``id`` nor ``label`` is omitted.

    A ``cost_in_parent`` record's cost is inside its parent's: it is built
    with ``cost_usd`` null, and its share of the parent's cost, when known,
    goes in ``cost_share_usd`` (SPEC §2.2; never added to any total).
    ``cost_share_usd`` is refused on any other record. ``cost_allocation``
    names how an allocated ``cost_usd`` or ``cost_share_usd`` was obtained;
    it is refused when the record carries neither.

    ``tags`` keep one value per reserved key (SPEC 2.3): given two, the
    later replaces the earlier and the replaced tag is named on stderr
    (``tagmodel.one_value_per_reserved_key``); this never refuses a record.
    """
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    if pricing_source not in PRICING_SOURCES:
        raise ValueError(
            f"pricing_source must be one of {PRICING_SOURCES}, got {pricing_source!r}"
        )
    if origin_kind is not None and origin_kind not in ORIGIN_KINDS:
        raise ValueError(
            f"origin_kind must be one of {ORIGIN_KINDS} or None, got {origin_kind!r}"
        )
    if cost_usd is not None and (
        not isinstance(cost_usd, (int, float)) or isinstance(cost_usd, bool)
    ):
        raise ValueError(f"cost_usd must be a number or None, got {cost_usd!r}")
    if cost_basis is not None and cost_basis not in COST_BASES:
        raise ValueError(
            f"cost_basis must be one of {COST_BASES} or None, got {cost_basis!r}"
        )
    if attempt is not None and (
        not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1
    ):
        raise ValueError(f"attempt must be an int >= 1 or None, got {attempt!r}")
    if supersedes is not None and (not isinstance(supersedes, str) or not supersedes):
        raise ValueError(f"supersedes must be a non-empty string or None, got {supersedes!r}")
    if turn_index is not None and (
        not isinstance(turn_index, int) or isinstance(turn_index, bool) or turn_index < 1
    ):
        raise ValueError(f"turn_index must be an int >= 1 or None, got {turn_index!r}")
    if parent_request_id is not None and (
        not isinstance(parent_request_id, str) or not parent_request_id
    ):
        raise ValueError(
            f"parent_request_id must be a non-empty string or None, got {parent_request_id!r}"
        )
    if parent_inclusion is not None:
        if parent_inclusion not in PARENT_INCLUSIONS:
            raise ValueError(
                f"parent_inclusion must be one of {PARENT_INCLUSIONS} or None, "
                f"got {parent_inclusion!r}"
            )
        if parent_request_id is None:
            raise ValueError("parent_inclusion requires parent_request_id")
    if parent_inclusion == "cost_in_parent" and cost_usd is not None:
        raise ValueError(
            "a cost_in_parent record carries cost_usd null: pass its share as cost_share_usd"
        )
    if cost_share_usd is not None:
        if parent_inclusion != "cost_in_parent":
            raise ValueError("cost_share_usd is only for a cost_in_parent record")
        if (not isinstance(cost_share_usd, (int, float)) or isinstance(cost_share_usd, bool)
                or cost_share_usd < 0):
            raise ValueError(f"cost_share_usd must be a number >= 0 or None, got {cost_share_usd!r}")
    if cost_allocation is not None:
        if not isinstance(cost_allocation, str) or not cost_allocation:
            raise ValueError(f"cost_allocation must be a non-empty string or None, got {cost_allocation!r}")
        if cost_usd is None and cost_share_usd is None:
            raise ValueError("cost_allocation needs a cost_usd or a cost_share_usd")
    if supersedes is not None and supersedes == alr_id:
        raise ValueError("supersedes must not name the record's own alr_id")
    if provider is not None and (not isinstance(provider, str) or not provider):
        raise ValueError(f"provider must be a non-empty string or None, got {provider!r}")
    if credential is not None:
        from alr_emit.billing import sanitize_credential

        credential = sanitize_credential(credential)

    record: dict[str, Any] = {
        "alr_id": alr_id if alr_id is not None else str(uuid.uuid4()),
        "alr_schema": ALR_SCHEMA,
        "request_id": request_id,
        "agent_id": agent_id,
        "outcome": outcome,
        "emitted_at": emitted_at if emitted_at is not None else utc_now_iso(),
        "finished_at": finished_at,
        "tokens": _clean_tokens(tokens),
        "cost_usd": cost_usd,
        "cost_is_partial": bool(cost_is_partial),
        "pricing_source": pricing_source,
        "synthetic": bool(synthetic),
    }

    optionals: dict[str, Any] = {
        "runtime": runtime,
        "model": model,
        "models": list(models) if models is not None else None,
        "chain_id": chain_id,
        "conversation_id": conversation_id,
        "harness": harness,
        "harness_version": harness_version,
        "assigned_at": assigned_at,
        "started_at": started_at,
        "wall_ms": wall_ms,
        "llm_calls": llm_calls,
        "turns": turns,
        "tool_calls": list(tool_calls) if tool_calls is not None else None,
        "tool_call_count": tool_call_count,
        "session_id": session_id,
        "notional_value_usd": notional_value_usd,
        "task_class": task_class,
        "tags": one_value_per_reserved_key(tags) if tags is not None else None,
        "origin_kind": origin_kind,
        "cost_basis": cost_basis,
        "billing_basis": billing_basis,
        "pricing_version": pricing_version,
        "attempt": attempt,
        "supersedes": supersedes,
        "turn_index": turn_index,
        "parent_request_id": parent_request_id,
        "parent_inclusion": parent_inclusion,
        "provider": provider,
        "credential": credential,
        "cost_share_usd": cost_share_usd,
        "cost_allocation": cost_allocation,
    }
    for key, value in optionals.items():
        if value is not None:
            record[key] = value
    return record
