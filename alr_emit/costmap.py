"""Per-harness cost-honesty mapping.

The rule (uniform today, keyed by harness so future exceptions stay
local): a harness-reported ``total_cost_usd > 0`` is the ONLY thing that
becomes a ``cost_usd`` figure, with ``pricing_source:
"harness_reported"``. A reported ``0.0`` means the harness did not meter
(subscription auth, no price book, …) and is treated as UNREPORTED —
``cost_usd: null`` + ``pricing_source: "unknown"``. This package never
computes or invents a cost.

Harness names seen here (``claude-code``, ``grok-cli``) are documented
examples, NOT a closed enum — an unlisted harness gets the same default
rule.

``cost_basis`` (``metered`` = money charged, ``api-equivalent`` = a
valuation at API list prices) is never guessed either: a harness's cost
field reads the same whether the operator pays per call or runs under a
subscription, so the basis comes only from the operator's own
declaration — an explicit argument or ``$ALR_EMIT_COST_BASIS``. With
neither, the field is omitted.
"""

from __future__ import annotations

import os

from alr_emit.record import COST_BASES

# The cost basis a record's cost is reported on (metered or api-equivalent), when no flag gives it.
ENV_COST_BASIS = "ALR_EMIT_COST_BASIS"


def map_cost(
    total_cost_usd: float | None, harness: str | None = None
) -> tuple[float | None, str]:
    """Map a harness-reported cost figure to ``(cost_usd, pricing_source)``.

    ``None`` (absent) and ``0.0`` (reported-but-unmetered) both take the
    null path: ``(None, "unknown")``. A real positive figure passes
    through untouched: ``(figure, "harness_reported")``. ``harness`` is
    accepted so a future harness whose semantics differ can be handled
    here without touching any adapter; every harness currently shares
    the default rule.
    """
    if total_cost_usd is None:
        return None, "unknown"
    if not isinstance(total_cost_usd, (int, float)) or isinstance(total_cost_usd, bool):
        return None, "unknown"
    if total_cost_usd <= 0:
        return None, "unknown"
    return float(total_cost_usd), "harness_reported"


def resolve_cost_basis(cost_basis: str | None = None) -> str | None:
    """Resolve the declared cost basis: arg > ``$ALR_EMIT_COST_BASIS`` > None.

    An explicit argument outside the enum raises ``ValueError``. An
    unrecognised environment value is ignored (returns None) — a
    misconfigured environment must never break an emit, and an unknown
    basis is omitted rather than guessed.
    """
    if cost_basis is not None:
        if cost_basis not in COST_BASES:
            raise ValueError(
                f"cost_basis must be one of {COST_BASES} or None, got {cost_basis!r}"
            )
        return cost_basis
    env = os.environ.get(ENV_COST_BASIS, "").strip()
    return env if env in COST_BASES else None
