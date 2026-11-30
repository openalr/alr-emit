"""Grok Build adapter: map a grok harness result JSON to an alr/0.1 record.

Cost honesty is the whole point of this mapping: grok reports
``total_cost_usd: 0.0`` when it did not meter (subscription auth, no
price book), so ``0.0`` ≡ unreported — ``cost_usd: null`` +
``pricing_source: "unknown"``. Only a real positive figure ships as
``harness_reported``; a non-numeric figure takes the null path (never
an invalid record). Known token counters are always carried.

``modelUsage`` keys are the model labels; only explicit ``modelCalls``
values are summed into ``llm_calls`` — tokens and turns are never
call-count proxies. The primary ``model`` is the key that did the WORK
(max by ``costUSD``, then ``outputTokens``), never "first key".

``usage_is_incomplete: true`` (subagent usage not applied, nested
subagent usage incomplete, or the success-path drain timed out) means
the token totals may UNDER-count and grok omits every cost float. alr/0.1
has no token-completeness field, so the flag maps onto
``cost_is_partial: true``: any figure the record carries is known to be
incomplete. With no figure the cost stays ``null`` +
``pricing_source: "unknown"``; a figure that IS present alongside the
flag ships as ``harness_reported`` with ``cost_is_partial: true``, never
silently as a complete bill. Only a literal JSON ``true`` sets either
flag. Incomplete-with-no-tokens arrives with NO ``usage`` object; the
record then carries an empty ``tokens``.

Read from the result object (grok-cli 1.0.50 ``--output-format json``,
proven on real captures): ``sessionId``, ``total_cost_usd_ticks`` (USD x
10^10, the billed figure; ``total_cost_usd`` when it is absent),
``cost_is_partial``, ``usage_is_incomplete``, ``num_turns``, the five
``usage`` token buckets, and ``modelUsage.*.{modelCalls,costUSD,
outputTokens}``. xAI reports ``reasoning_tokens`` BESIDE ``output_tokens``
(``total_tokens`` = input + cache read + output, reasoning outside it) and
bills them at the output rate, so the record's ``output`` is output +
reasoning and ``reasoning`` stays the breakdown of it. Never read or
emitted: the answer (``text``), ``thought``, ``stopReason``, ``requestId``
and ``usage.total_tokens``. Under ``--resume`` grok keeps the ``sessionId`` and
reports per-invocation ``usage``, so each invocation's record shares the
request id and is summed (SPEC §4), never superseded.

Console entry point ``alr-emit-grok`` reads the harness JSON from a
file argument or stdin and appends one record to the sink; every
failure exits 0 with a one-line stderr note.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from typing import Any

from alr_emit.costmap import map_cost, resolve_cost_basis
from alr_emit.display import exception_detail
from alr_emit import billing, hookio
from alr_emit import tags as alr_tags
from alr_emit.record import build_record, utc_now_iso
from alr_emit.sink import JsonlSink, Sink

HARNESS = "grok-cli"
TICKS_PER_USD = 10**10  # the result's total_cost_usd_ticks: USD x 10^10

_TOKEN_MAP = (
    ("input_tokens", "input"),
    ("output_tokens", "output"),
    ("cache_read_input_tokens", "cache_read"),
    ("cache_creation_input_tokens", "cache_write"),
    ("reasoning_tokens", "reasoning"),
)


def record_from_grok_json(
    payload: dict[str, Any],
    *,
    agent_id: str | None = None,
    harness_version: str | None = None,
    request_id: str | None = None,
    cost_basis: str | None = None,
    sink: Sink | None = None,
) -> dict[str, Any]:
    """Build the alr/0.1 record for one grok harness result object.

    ``request_id`` defaults to the harness session id, else a uuid4.
    ``cost_basis`` resolves arg > ``$ALR_EMIT_COST_BASIS`` > omitted —
    the result document does not say whether its figure was charged.
    When ``sink`` is given the record is also appended to it.
    """
    from alr_emit.adapters.claude_code import resolve_agent_id

    session_id = payload.get("sessionId") or payload.get("session_id") or None
    # The billed figure in ticks (USD x 10^10) when the result carries it, else the USD one.
    ticks = payload.get("total_cost_usd_ticks")
    reported = (ticks / TICKS_PER_USD if isinstance(ticks, int) and not isinstance(ticks, bool)
                and ticks > 0 else payload.get("total_cost_usd"))
    cost_usd, pricing_source = map_cost(reported, HARNESS)

    usage = payload.get("usage") or {}
    tokens: dict[str, int] = {}
    for src, dst in _TOKEN_MAP:
        value = usage.get(src)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            tokens[dst] = value
    # Grok Build talks to xAI only: reasoning is reported beside the completion tokens.
    billing.fold_xai_reasoning(tokens)

    model_usage = payload.get("modelUsage") or {}
    models = list(model_usage) or None
    primary_model = None
    if model_usage:
        primary_model = max(
            model_usage,
            key=lambda m: (
                (model_usage[m] or {}).get("costUSD") or 0,
                (model_usage[m] or {}).get("outputTokens") or 0,
            ),
        )
    llm_calls = None
    explicit_calls = [
        mu["modelCalls"]
        for mu in model_usage.values()
        if isinstance(mu, dict)
        and isinstance(mu.get("modelCalls"), int)
        and not isinstance(mu.get("modelCalls"), bool)
    ]
    if explicit_calls:
        llm_calls = sum(explicit_calls)

    turns = payload.get("num_turns")
    if not isinstance(turns, int) or isinstance(turns, bool):
        turns = None

    record = build_record(
        request_id=request_id or session_id or str(uuid.uuid4()),
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=utc_now_iso(),
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        cost_is_partial=(
            payload.get("cost_is_partial") is True
            or payload.get("usage_is_incomplete") is True
        ),
        tokens=tokens,
        harness=HARNESS,
        harness_version=harness_version,
        runtime="cli",
        origin_kind="human",
        session_id=session_id,
        model=primary_model,
        models=models,
        turns=turns,
        llm_calls=llm_calls,
        cost_basis=resolve_cost_basis(cost_basis),
        tags=alr_tags.stamp(HARNESS, session_id),
        # Grok Build talks to xAI only: the harness itself names the provider.
        **billing.resolve(billing.X_AI),
    )
    if sink is not None:
        sink(record)
    return record


def main(argv: list[str] | None = None) -> int:
    """Console entry point. Never exits nonzero over accounting."""
    parser = argparse.ArgumentParser(
        prog="alr-emit-grok",
        description="Emit one OpenALR record from a grok harness result JSON.",
    )
    parser.add_argument(
        "input",
        nargs="?",
        default=None,
        help="Harness result JSON file (default: read stdin).",
    )
    parser.add_argument(
        "--sink",
        default=None,
        help="Sink JSONL path (default: $ALR_EMIT_SINK or ~/.alr-emit/records.jsonl).",
    )
    parser.add_argument(
        "--agent-id",
        default=None,
        help="Agent id for emitted records (default: $ALR_EMIT_AGENT_ID or username).",
    )
    parser.add_argument(
        "--cost-basis",
        choices=["metered", "api-equivalent"],
        default=None,
        help="What the harness cost figure is: metered (charged) or api-equivalent "
        "(a subscription valuation). Default: $ALR_EMIT_COST_BASIS, else omitted.",
    )
    args = parser.parse_args(argv)

    try:
        if args.input:
            with open(args.input, encoding="utf-8") as fh:
                payload = json.load(fh)
        else:
            payload = hookio.read_stdin_json()
        if not isinstance(payload, dict):
            raise ValueError("harness result must be a JSON object")
        record_from_grok_json(
            payload,
            agent_id=args.agent_id,
            cost_basis=args.cost_basis,
            sink=JsonlSink(args.sink),
        )
    except Exception as exc:  # never break the caller's run over accounting
        print(f"alr-emit-grok: emit failed ({exception_detail(exc)}); skipping", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
