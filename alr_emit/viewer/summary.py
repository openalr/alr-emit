"""Group current records by day, model, harness, agent, tag or a reserved tag key.

Each row keeps reported cost per ``cost_basis`` (``metered``,
``api-equivalent``, unstated) and never adds one basis to another
(SPEC §2.2). Estimates sit in their own figure and are never added to a
reported one.

A child record (``parent_request_id``) follows its ``parent_inclusion``:
``included_in_parent`` adds neither tokens nor cost, ``cost_in_parent``
adds its tokens but never a cost, ``separate`` adds both.

A ``cost_in_parent`` record (a turn whose cost is reported once, on its
session) is estimated only while the cost it sits inside is unknown: its
parent (followed up through further ``cost_in_parent`` parents) holds no
known figure after corrections, or has not arrived. Such estimates stand
in for the parent's unknown cost and are labelled so; once the parent's
reported cost is held, they disappear and the reported cost counts.

A ``cost_in_parent`` record may state its share of the parent's cost
(``cost_share_usd``, SPEC §2.2). Shares are a breakdown, never a sum: the
total row never sees them. In the by-tag view and by a reserved key (one
arithmetic, SPEC §2.2 and §2.3) a turn's share is reported on the turn's own
tags, or under the turn's own value of the key, and taken off the cost the
parent's tags (or the parent's value) report, per cost basis, so the parent
keeps the REMAINDER (the parent's effective cost minus the shares). A share
is in its parent's basis: it counts only when the parent holds a known cost
in the basis the turn states. A non-zero remainder is reported on the row,
and a negative one is flagged only when the shares exceed the parent's cost by more than
``SHARE_TOLERANCE_USD`` (1e-9 USD), never clamped: the figure itself is never changed. A share whose ``cost_allocation`` is set (``price-weighted``, or
``token-weighted`` when a turn has no price) is an
allocation, not a measurement: a reserved key's row that holds one says so
(``share_allocation``). A numeric ``cost_usd`` on a ``cost_in_parent``
record (written before the share field) is informational and is never added
or used as a share.

Which null-cost records are estimated: a record whose booked figure is
unknown (SPEC §3.2.1). One exception covers records written before
rc-0.1a gave children a parent link: a record with neither
``parent_request_id`` nor ``turn_index`` is not estimated when another
current record of the same session carries a known figure, because an
older emitter that reported one cost for a whole session left its
subagents' records null, and estimating them would count that work
twice. Such records are counted as "inside a reported session".

By tag, a record whose effective tags give a reserved key (``project``,
``task``, ``client``, ``cost_center``, ``work_type``) two values is ambiguous for that key
(SPEC §2.3, ``resolve.reserved_tags``): it is booked under neither value but
once in the row ``<key>:(ambiguous)``, beside its other tags' rows.

By a reserved key (``project``, ``task``, ``client``, ``cost_center``, ``work_type``), each
record is in exactly one row: its value of that key, as
``resolve.reserved_tags`` reads its effective tags. A record holding two
values is in the row ``(ambiguous)``, never split and never under either
value; a record without the key is in ``(none)``. Cost shares then split a
session across the values its turns carry (SPEC §2.3, consumer reporting): a
``cost_in_parent`` turn's share is booked under the turn's own value
(``(ambiguous)`` or ``(none)`` as above), and the session record books its
effective cost minus its turns' shares under its own value. A session from
an older emitter (no turn records, or turns with no share) is booked whole.
The share added and the share taken are the same number, so the rows still
add up to the total, basis by basis; a negative remainder is the one row
that can read below zero, and it is flagged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any


from alr_emit.record import TOKEN_KEYS
from alr_emit.viewer.corpus import Corpus, parent_inclusion
from alr_emit.viewer.pricebook import Estimate, PriceBook
from alr_emit.viewer.resolve import (
    AMBIGUOUS,
    RESERVED_TAG_KEYS,
    instant,
    reserved_key,
    reserved_tags,
)

# One row per record: its value of the reserved key (SPEC §2.3); turn shares split a session.
RESERVED_DIMENSIONS = RESERVED_TAG_KEYS
# The dimensions whose rows move cost shares (SPEC §2.2): the tag rows and the reserved keys.
SHARE_DIMENSIONS = ("tag",) + RESERVED_DIMENSIONS
DIMENSIONS = ("day", "model", "harness", "agent", "tag") + RESERVED_DIMENSIONS
BASES = ("metered", "api-equivalent", None)
UNTAGGED = "(untagged)"
NONE = "(none)"
AMBIGUOUS_VALUE = "(ambiguous)"   # ``project:(ambiguous)``: no tag can spell it


@dataclass
class BasisFigure:
    cost_usd: float = 0.0
    complete: bool = True   # False when a contributing figure is null or partial
    records: int = 0
    known: int = 0          # records whose figure is known

    @property
    def cost_or_none(self) -> float | None:
        """The sum, or None when no contributing figure is known."""
        return self.cost_usd if self.known else None


@dataclass
class Row:
    key: str
    records: int = 0
    requests: set = field(default_factory=set)
    tokens: dict = field(default_factory=lambda: {k: 0 for k in TOKEN_KEYS})
    reported: dict = field(default_factory=dict)        # basis -> BasisFigure
    unknown_cost: int = 0       # records whose figure is unknown
    estimated: float = 0.0
    estimated_records: int = 0
    estimate_lower_bound: bool = False
    unpriced: int = 0           # unknown, and no rate in the price book
    in_reported_session: int = 0  # unknown, inside a session with a known figure
    included_children: int = 0  # child records whose tokens and cost are the parent's
    for_parent_records: int = 0     # estimated in place of a parent's unknown cost
    for_parent_estimated: float = 0.0
    empty: int = 0              # unknown cost and no tokens: nothing to estimate
    share_records: int = 0      # cost_in_parent records whose share is reported here
    remainder: dict = field(default_factory=dict)       # basis -> parent cost minus shares
    exact_remainder: dict = field(default_factory=dict)  # the same, as exact decimals: decides the flag
    # allocation method (``cost_allocation``) -> shares of that method reported here
    allocated: dict = field(default_factory=dict)
    # Estimated metered records a declared local rate prices: shown beside est., never in it.
    local_rate: float = 0.0
    local_rate_records: int = 0
    local_rate_lower_bound: bool = False
    local_rate_versions: set = field(default_factory=set)

    def as_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.local_rate_records:
            extra["local_rate"] = {
                "cost_usd": round(self.local_rate, 10), "records": self.local_rate_records,
                "lower_bound": self.local_rate_lower_bound, "pricing_source": "computed",
                "pricing_versions": sorted(self.local_rate_versions), "label": "local rate"}
        if self.share_records:
            extra["share_records"] = self.share_records
        if self.allocated:
            extra["share_allocation"] = dict(sorted(self.allocated.items()))
        remainder = {("unstated" if b is None else b): {"cost_usd": round(v, 10),
                                                        "negative": remainder_exceeds(self.exact_remainder[b])}
                     for b, v in sorted(self.remainder.items(), key=lambda i: BASES.index(i[0]))
                     if abs(v) > 1e-9}
        if remainder:
            extra["remainder"] = remainder
        return {
            **extra,
            "key": self.key,
            "records": self.records,
            "requests": len(self.requests),
            "tokens": dict(self.tokens),
            "reported": {
                ("unstated" if b is None else b): {
                    "cost_usd": None if f.cost_or_none is None else round(f.cost_usd, 10),
                    "complete": f.complete, "records": f.records,
                }
                for b, f in sorted(self.reported.items(), key=lambda i: BASES.index(i[0]))
            },
            "unknown_cost_records": self.unknown_cost,
            "included_in_parent_records": self.included_children,
            "estimate": {
                "cost_usd": round(self.estimated, 10),
                "records": self.estimated_records,
                "lower_bound": self.estimate_lower_bound,
                "unpriced_records": self.unpriced,
                "inside_reported_session": self.in_reported_session,
                "for_parent_records": self.for_parent_records,
                "for_parent_cost_usd": round(self.for_parent_estimated, 10),
                "no_token_records": self.empty,
            },
        }


@dataclass
class Summary:
    by: str
    rows: list[Row]
    total: Row
    tz: str
    price_book: PriceBook


def day_of(timestamp: str, tz: str) -> str:
    moment = instant(timestamp)
    if tz == "local":
        moment = moment.astimezone()
    return moment.date().isoformat()


def keys_for(record: dict[str, Any], by: str, tz: str,
             tags: list[str] | None = None) -> list[str]:
    if by == "day":
        return [day_of(record["finished_at"], tz)]
    if by == "model":
        return [record.get("model") or NONE]
    if by == "harness":
        return [record.get("harness") or NONE]
    if by == "agent":
        return [record.get("agent_id") or NONE]
    if by == "tag":
        own = list((record.get("tags") if tags is None else tags) or [])
        # A reserved key holding two values books under neither (SPEC §2.3),
        # in one ``<key>:(ambiguous)`` row; never split, never under both.
        ambiguous = set(reserved_tags(own).ambiguous)
        keys = []
        for tag in own:
            key = reserved_key(tag)
            keys.append(f"{key}:{AMBIGUOUS_VALUE}" if key in ambiguous else tag)
        return list(dict.fromkeys(keys)) or [UNTAGGED]
    if by in RESERVED_DIMENSIONS:
        # The engine's one reading (``resolve.reserved_tags``): one row per record,
        # ``(ambiguous)`` for two values (never split, never guessed), ``(none)`` for no value.
        reading = reserved_tags((record.get("tags") if tags is None else tags) or [])
        if by not in reading.reserved:
            return [NONE]
        value = reading.reserved[by]
        return [AMBIGUOUS_VALUE if value is AMBIGUOUS else value]
    raise ValueError(f"unknown dimension {by!r}; one of {', '.join(DIMENSIONS)}")


def is_legacy(record: dict[str, Any]) -> bool:
    """A record from before rc-0.1a's parent link and turn ordinal."""
    return not record.get("parent_request_id") and record.get("turn_index") is None


def reported_sessions(corpus: Corpus, records: list[dict[str, Any]]) -> set[str]:
    """Sessions in which some current record carries a known figure."""
    out = set()
    for record in records:
        sid = record.get("session_id")
        if sid and any(b.cost_usd is not None for b in corpus.bookings.get(record["alr_id"], [])):
            out.add(sid)
    return out


@dataclass
class Verdict:
    """How one record's cost reads.

    kind: ``booked`` (a figure, known or not, is booked on it), ``included``
    (inside the parent's tokens and cost), ``in-parent`` (its cost is inside a
    parent whose cost is known), ``for-parent`` (estimated in place of a
    parent's unknown cost), ``own`` (its own unknown cost, estimated),
    ``empty`` (unknown cost, no tokens), ``in-reported-session`` (legacy guard).
    """

    kind: str
    estimate: Estimate | None = None


def parent_cost_known(corpus: Corpus, record: dict[str, Any]) -> bool:
    """Whether the cost a ``cost_in_parent`` record sits inside is known."""
    parent_id = record.get("parent_request_id")
    seen: set[str] = set()
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parents = corpus.current_by_request.get(parent_id, [])
        if not parents:
            return False          # the parent has not arrived: its cost is not known
        if any(b.cost_usd is not None for p in parents
               for b in corpus.bookings.get(p["alr_id"], [])):
            return True
        if any(parent_inclusion(p) != "cost_in_parent" for p in parents):
            return False          # the parent holds its own cost, and it is unknown
        upward = {p.get("parent_request_id") for p in parents}
        if len(upward) != 1:
            return False
        parent_id = upward.pop()  # the parent's cost is inside ITS parent: go up
    return False


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# The slack under which a session's turn shares do not count as exceeding its cost: one
# nano-dollar. A harness writes a session's cost as a binary float (1.9589796999999995)
# while its turns' shares add up, as exact decimals, to the figure it meant (1.9589797);
# the difference (6.7e-16) is rounding, not an overrun.
SHARE_TOLERANCE_USD = Decimal("1e-9")


def shares_exceed(taken: Decimal, own: Decimal) -> bool:
    """True when the shares ``taken`` off a session exceed its ``own`` cost by more than
    ``SHARE_TOLERANCE_USD``. It decides only the warning (the flag and the note): it never
    changes, rounds or clamps a figure, and a negative remainder is shown as computed."""
    return taken - own > SHARE_TOLERANCE_USD


def remainder_exceeds(remainder: Decimal) -> bool:
    """``shares_exceed`` for an exact remainder (own cost minus shares taken): negative past the
    tolerance. The remainder is the row's ``exact_remainder``, summed as decimals from the
    figures as written (as ``alr ev`` sums them), never the float shown beside it."""
    return shares_exceed(Decimal(0), remainder)


@dataclass
class SharePlan:
    """Which shares to report, and off which parent record they come."""

    child: dict[str, tuple[str | None, float]] = field(default_factory=dict)
    # carrier alr_id -> basis -> the shares taken off its cost
    taken: dict[str, dict[str | None, float]] = field(default_factory=dict)
    # carrier alr_id -> basis -> each share taken off its cost, one per child, in plan order
    parts: dict[str, dict[str | None, list[float]]] = field(default_factory=dict)


def _book(corpus: Corpus, record: dict[str, Any]) -> dict[str | None, float]:
    """What a record's own cost is, per basis, for sharing: its booked figures,
    or, for a ``cost_in_parent`` record, its share."""
    if parent_inclusion(record) == "cost_in_parent":
        share = record.get("cost_share_usd")
        return {record.get("cost_basis"): float(share)} if _number(share) and share >= 0 else {}
    if parent_inclusion(record) == "included_in_parent":
        return {}
    out: dict[str | None, float] = {}
    for booking in corpus.bookings.get(record["alr_id"], []):
        if booking.cost_usd is not None:
            out[booking.basis] = out.get(booking.basis, 0.0) + booking.cost_usd
    return out


def share_plan(corpus: Corpus, records: list[dict[str, Any]]) -> SharePlan:
    """Pair each stated share with the parent record whose cost it breaks down.

    A share counts only when its parent request is held, and one of the
    parent's current records has a known cost (or share) in the child's
    basis, and that record is one of ``records`` (the ones summarized: a
    synthetic parent left out leaves its children's shares out too);
    otherwise it is left out, so the rows never report more than the
    summarized parent's figure.
    """
    plan = SharePlan()
    summarized = {r["alr_id"] for r in records}
    for record in records:
        if parent_inclusion(record) != "cost_in_parent":
            continue
        share = record.get("cost_share_usd")
        if not (_number(share) and share >= 0):
            continue
        basis = record.get("cost_basis")
        parents = sorted((p for p in corpus.current_by_request.get(
                              record.get("parent_request_id"), [])
                          if p["alr_id"] in summarized),
                         key=lambda p: p["alr_id"])
        carrier = next((p for p in parents if basis in _book(corpus, p)), None)
        if carrier is None:
            continue
        plan.child[record["alr_id"]] = (basis, float(share))
        per_basis = plan.taken.setdefault(carrier["alr_id"], {})
        per_basis[basis] = per_basis.get(basis, 0.0) + float(share)
        plan.parts.setdefault(carrier["alr_id"], {}).setdefault(basis, []).append(float(share))
    return plan


def _no_tokens(record: dict[str, Any]) -> bool:
    tokens = record.get("tokens") or {}
    return not any(tokens.get(k) for k in ("input", "output", "cache_read", "cache_write"))


def cost_verdict(corpus: Corpus, record: dict[str, Any], book: PriceBook,
                 covered_sessions: set[str]) -> Verdict:
    if not corpus.counts_tokens(record):
        return Verdict("included")
    if parent_inclusion(record) == "cost_in_parent":
        if parent_cost_known(corpus, record):
            return Verdict("in-parent")
        return Verdict("for-parent", book.estimate(record))
    bookings = corpus.bookings.get(record["alr_id"], [])
    if not (len(bookings) == 1 and bookings[0].cost_usd is None):
        return Verdict("booked")
    if _no_tokens(record):
        return Verdict("empty")
    sid = record.get("session_id")
    if sid and sid in covered_sessions and is_legacy(record):
        return Verdict("in-reported-session")
    return Verdict("own", book.estimate(record))


@dataclass
class RecordFigure:
    """One basis's bookings on one record."""

    costs: list[float] = field(default_factory=list)   # known figures, in booking order
    records: int = 0        # bookings of this basis (an unknown one counts)
    complete: bool = True   # False when a booking is unknown, or partial and uncorrected

    @property
    def cost_or_none(self) -> float | None:
        """The sum of the known figures, or None when none is known."""
        return sum(self.costs) if self.costs else None


@dataclass
class Contribution:
    """What one current record adds to any row it lands in.

    The one place the per-record rule lives: ``_add`` folds it into a
    ``Row`` by plain sums, and other readers (the dashboard) lay it out as
    they are. Each bucket is 0 or 1.
    """

    verdict: Verdict
    tokens: dict              # token key -> count; all 0 for an included child
    reported: dict            # basis -> RecordFigure; empty for an included child
    included: int = 0         # tokens and cost are the parent's
    unknown: int = 0          # its own figure is unknown
    no_tokens: int = 0        # unknown, and no tokens: nothing to estimate
    in_session: int = 0       # unknown, inside a session with a known figure
    unpriced: int = 0         # would be estimated, but no rate in the price book
    for_parent: int = 0       # estimated in place of a parent's unknown cost
    estimated: int = 0        # carries an estimate (own or for a parent)
    estimate_cost: float | None = None   # the estimate, when ``estimated``
    est_lower: int = 0        # estimated, and the estimate is a lower bound


def contribution(corpus: Corpus, record: dict[str, Any], book: PriceBook,
                 covered_sessions: set[str]) -> Contribution:
    verdict = cost_verdict(corpus, record, book, covered_sessions)
    if verdict.kind == "included":   # tokens and cost are the parent's
        return Contribution(verdict, {k: 0 for k in TOKEN_KEYS}, {}, included=1)
    tokens = record.get("tokens") or {}
    reported: dict = {}
    for booking in corpus.bookings.get(record["alr_id"], []):
        figure = reported.setdefault(booking.basis, RecordFigure())
        figure.records += 1
        if booking.cost_usd is None:
            figure.complete = False
        else:
            figure.costs.append(booking.cost_usd)
            if booking.correction_id is None and record.get("cost_is_partial"):
                figure.complete = False
    out = Contribution(verdict, {k: tokens.get(k, 0) or 0 for k in TOKEN_KEYS}, reported)
    if verdict.kind in ("booked", "in-parent"):
        return out
    if verdict.kind == "for-parent":
        if verdict.estimate is None:
            out.unpriced = 1
            return out
        out.for_parent = 1
    else:
        out.unknown = 1
        if verdict.kind == "empty":
            out.no_tokens = 1
            return out
        if verdict.kind == "in-reported-session":
            out.in_session = 1
            return out
        if verdict.estimate is None:
            out.unpriced = 1
            return out
    out.estimated = 1
    out.estimate_cost = verdict.estimate.cost_usd
    out.est_lower = 1 if verdict.estimate.lower_bound or record.get("cost_is_partial") else 0
    return out


def _add(row: Row, record: dict[str, Any], corpus: Corpus, book: PriceBook,
         covered_sessions: set[str], plan: SharePlan | None = None,
         reserved_row: bool = False) -> None:
    row.records += 1
    row.requests.add(record["request_id"])
    mine = contribution(corpus, record, book, covered_sessions)
    row.included_children += mine.included
    for key in TOKEN_KEYS:
        row.tokens[key] += mine.tokens[key]
    for basis, part in mine.reported.items():
        figure = row.reported.setdefault(basis, BasisFigure())
        figure.records += part.records
        figure.known += len(part.costs)
        for cost in part.costs:
            figure.cost_usd += cost
        if not part.complete:
            figure.complete = False
    if plan is not None:
        _add_shares(row, record, corpus, plan, tag_shares(plan, record, mine), reserved_row)
    row.unknown_cost += mine.unknown
    row.empty += mine.no_tokens
    row.in_reported_session += mine.in_session
    row.unpriced += mine.unpriced
    row.for_parent_records += mine.for_parent
    if mine.estimated:
        if mine.for_parent:
            row.for_parent_estimated += mine.estimate_cost
        row.estimated += mine.estimate_cost
        row.estimated_records += 1
        if mine.est_lower:
            row.estimate_lower_bound = True
    figure = local_rate_figure(record, mine, book)
    if figure is not None:
        row.local_rate += figure.cost_usd
        row.local_rate_records += 1
        row.local_rate_versions.add(figure.pricing_version)
        if local_rate_is_lower_bound(record, figure):
            row.local_rate_lower_bound = True


def local_rate_figure(record: dict[str, Any], mine: Contribution, book: PriceBook):
    """The local-rate figure one record adds beside est. (``local_rates.LocalEstimate``),
    or None. Only a record that is estimated, or would be but the book has no rate for
    its model, is looked at, and a declared local rate prices it only if it is metered.
    A view: nothing here changes a list-price figure or the record. The summary rows
    and the dashboard read this one function."""
    if not (mine.estimated or mine.unpriced):
        return None
    local = getattr(book, "local_overlay", None)
    return None if local is None else local.price(record, book)


def local_rate_is_lower_bound(record: dict[str, Any], figure) -> bool:
    """A local-rate figure is a lower bound when its pricing is, or the record is partial."""
    return bool(figure.lower_bound or record.get("cost_is_partial"))


@dataclass
class TagShares:
    """What the by-tag view moves on every tag row one record is booked in."""

    # basis -> the share the record states, booked on its rows (a cost_in_parent child)
    added: dict[str | None, float] = field(default_factory=dict)
    # basis -> each share taken off the record's cost on its rows (the carrier), in plan order
    taken: dict[str | None, list[float]] = field(default_factory=dict)


# The allocation methods a report names (SPEC §2.2 names ``token-weighted``; the Claude Code
# emitter writes ``price-weighted``, tokens at list price, and falls back to
# ``token-weighted``, raw tokens, when a turn has no price). The field is
# opaque and compared for equality only: any other method is reported as OTHER_ALLOCATION,
# so no producer's free text becomes a report key.
NAMED_ALLOCATIONS = ("price-weighted", "token-weighted")
OTHER_ALLOCATION = "other"


def share_allocation(record: dict[str, Any]) -> str | None:
    """How a ``cost_in_parent`` record's share was obtained (SPEC §2.2): None for a measured
    share (no ``cost_allocation``), else the method if it is one of ``NAMED_ALLOCATIONS``,
    else ``OTHER_ALLOCATION``."""
    method = record.get("cost_allocation")
    if not (isinstance(method, str) and method):
        return None
    return method if method in NAMED_ALLOCATIONS else OTHER_ALLOCATION


def allocation_words(method: str) -> str:
    """``share_allocation``'s answer in words: ``token-weighted allocation``."""
    return ("allocation by another method" if method == OTHER_ALLOCATION
            else f"{method} allocation")


def tag_shares(plan: SharePlan, record: dict[str, Any], mine: Contribution) -> TagShares:
    """The shares ``_add_shares`` moves for ``record`` on each of its tag rows, and on its
    one row of each reserved key.

    ``plan`` is ``share_plan`` of the summarized records and ``mine`` the
    record's ``contribution``. An included child moves none. Every other
    dimension and the total move none at all: a share is a breakdown.
    """
    out = TagShares()
    if mine.included:
        return out
    alr_id = record["alr_id"]
    if alr_id in plan.child:
        basis, amount = plan.child[alr_id]
        out.added[basis] = amount
    for basis, parts in plan.parts.get(alr_id, {}).items():
        out.taken[basis] = list(parts)
    return out


def _add_shares(row: Row, record: dict[str, Any], corpus: Corpus, plan: SharePlan,
                shares: TagShares, reserved_row: bool = False) -> None:
    """The share a record states goes on its own row; the shares taken from
    its cost come off it, and what is left is the row's remainder.

    ``reserved_row``: the row is a reserved key's. It counts each allocated share by
    its method (and says so), and a share whose record is ``cost_is_partial`` (a
    lower bound, SPEC §2.1; on a share, SPEC §2.2) makes the row's figure of that
    basis incomplete, as ``alr ev`` marks the same AC. The by-tag rows read as
    they always have."""
    alr_id = record["alr_id"]
    for basis, amount in shares.added.items():
        figure = row.reported.setdefault(basis, BasisFigure())
        figure.records += 1
        figure.known += 1
        figure.cost_usd += amount
        if reserved_row and record.get("cost_is_partial"):
            figure.complete = False
        row.share_records += 1
        method = share_allocation(record) if reserved_row else None
        if method is not None:
            row.allocated[method] = row.allocated.get(method, 0) + 1
    taken = plan.taken.get(alr_id) if shares.taken else None
    if taken:
        own = _book(corpus, record)
        for basis, amount in taken.items():
            figure = row.reported.setdefault(basis, BasisFigure())
            figure.cost_usd -= amount
            row.remainder[basis] = row.remainder.get(basis, 0.0) + own.get(basis, 0.0) - amount
            exact = Decimal(str(own.get(basis, 0.0))) - sum(
                (Decimal(str(part)) for part in plan.parts[alr_id][basis]), Decimal(0))
            row.exact_remainder[basis] = row.exact_remainder.get(basis, Decimal(0)) + exact


def summarize(corpus: Corpus, by: str, book: PriceBook, tz: str = "local",
              include_synthetic: bool = False) -> Summary:
    if by not in DIMENSIONS:
        raise ValueError(f"unknown dimension {by!r}; one of {', '.join(DIMENSIONS)}")
    records = corpus.current_records(include_synthetic=include_synthetic)
    covered = reported_sessions(corpus, records)
    # Tag rows and reserved-key rows move shares; every other dimension and the total do not.
    plan = share_plan(corpus, records) if by in SHARE_DIMENSIONS else None
    rows: dict[str, Row] = {}
    total = Row("total")
    for record in records:
        _add(total, record, corpus, book, covered)
        for key in keys_for(record, by, tz, corpus.tags.get(record["alr_id"])):
            _add(rows.setdefault(key, Row(key)), record, corpus, book, covered, plan,
                 reserved_row=by in RESERVED_DIMENSIONS)
    # rows that name no value go last: (none) and (untagged), and by a reserved key (ambiguous)
    last = (NONE, UNTAGGED, AMBIGUOUS_VALUE) if by in RESERVED_DIMENSIONS else (NONE, UNTAGGED)
    if by == "day":
        ordered = sorted(rows.values(), key=lambda r: r.key)
    else:  # biggest first; a figure of any basis or an estimate counts as size
        ordered = sorted(rows.values(), key=lambda r: (
            r.key in last,
            -(sum(f.cost_usd for f in r.reported.values()) + r.estimated),
            -(r.tokens["input"] + r.tokens["output"] + r.tokens["cache_read"]
              + r.tokens["cache_write"]),
            r.key,
        ))
    return Summary(by=by, rows=ordered, total=total, tz=tz, price_book=book)


def generated_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
