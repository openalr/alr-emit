# Vendored TEST FIXTURE, not part of the alr-emit package.
# Source repository: openalr
# Source path: tools/totals.py
# Source commit: 09dee8ba3873bd258d749715ae441c5a1953fc4b
# Source sha256 (of the bytes after this header): 68d69aba2870b2e078e5f87d9a760248b0ca28f934110157d79e783fc021bc64
# Pinned by tests/test_vendored_openalr_tools.py; refresh by re-copying, never by editing.
# --- end of provenance header; the source bytes follow unchanged ---
#!/usr/bin/env python3
"""OpenALR reference consumer: supersession, cost corrections, per-basis totals.

Usage: python totals.py FILE [FILE...]

Reads JSONL files of ``alr/0.1`` records and ``alr-cost/0.1`` corrections
(other documents are skipped) and prints each request's effective cost
per ``cost_basis`` as JSON. It implements SPEC §4.1 (resolving
supersession) and §3.2.1 (effective cost) step by step, so the spec's
algorithm is executable; it does not validate — run ``validate.py``
first.

Library API (``Totals.tokens`` / ``overall_cost`` /
``overall_tokens`` apply ``parent_inclusion`` (SPEC §4), and
``effective_tags(records, tag_events)`` resolves ``alr-tag/0.1`` events
(SPEC §3.3), reporting events that match nothing instead of dropping them;
third-amendment addition: ``session_gaps(session_events)`` resolves
``alr-session/0.1`` events into unmetered spans, sequence gaps and key
conflicts (SPEC §3.4.1, §3.4.2)):

- ``resolve(records)`` -> ``Resolution``: the current ``alr_id`` set and
  the links that were ignored (self, cross-request, cross-agent, cycle).
- ``effective_costs(records, corrections)`` -> ``Totals``: per request,
  per basis, the effective cost; plus applied and ambiguous corrections.
- ``cost_breakdown(records, corrections)`` -> ``CostBreakdown``: each
  request's own part of the cost once ``cost_share_usd`` shares are given
  to ``cost_in_parent`` children, and the non-zero remainders (SPEC §2.2).

The "unstated" basis (records without ``cost_basis``) is keyed ``None``.
Inputs must be valid (SPEC §2): ``resolve`` and ``effective_costs``
REFUSE a record set that repeats an ``alr_id`` (``DuplicateAlrId``) and
a timestamp that is not RFC 3339 with an offset (``ValueError``) — they
never pick a copy or guess a time.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

RECORD_SCHEMA = "alr/0.1"
COST_SCHEMA = "alr-cost/0.1"
TAG_SCHEMA = "alr-tag/0.1"
SESSION_SCHEMA = "alr-session/0.1"
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write", "reasoning")
# SPEC §2.3: a tag's key is the text before its first ':'.
RESERVED_TAG_KEYS = ("project", "task", "client", "cost_center", "work_type")


def tag_key(tag: Any) -> str | None:
    """The tag's key (text before the first ``:``), or ``None`` for a free tag."""
    if not isinstance(tag, str) or ":" not in tag:
        return None
    return tag.split(":", 1)[0]


def reserved_key(tag: Any) -> str | None:
    """The tag's key when it is one of the five reserved keys (SPEC §2.3)."""
    key = tag_key(tag)
    return key if key in RESERVED_TAG_KEYS else None


def ambiguous_reserved_keys(tags: Iterable[str]) -> list[str]:
    """Reserved keys carried by more than one tag (SPEC §2.3), sorted."""
    seen: dict[str, int] = {}
    for tag in set(tags):
        key = reserved_key(tag)
        if key is not None:
            seen[key] = seen.get(key, 0) + 1
    return sorted(k for k, n in seen.items() if n > 1)

# RFC 3339 section 5.6 date-time; the offset is mandatory (SPEC §2).
_RFC3339 = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?"
    r"(?:([Zz])|([+-])(\d{2}):(\d{2}))$"
)


class DuplicateAlrId(ValueError):
    """A record set repeats an ``alr_id`` (invalid, SPEC §2)."""


def instant(value: Any) -> datetime:
    """An RFC 3339 timestamp (offset required) as an aware UTC datetime.

    Raises ``ValueError`` for anything else. A leap second (``:60``) is
    read as ``:59.999999`` of that minute; fractions finer than a
    microsecond are truncated.
    """
    match = _RFC3339.match(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(f"not an RFC 3339 date-time with an offset: {value!r}")
    year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
    fraction = match.group(7) or ""
    micro = int((fraction + "000000")[:6])
    if second == 60:
        second, micro = 59, 999999
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError(f"not an RFC 3339 date-time with an offset: {value!r}")
    if match.group(8):
        offset = timedelta(0)
    else:
        oh, om = int(match.group(10)), int(match.group(11))
        if oh > 23 or om > 59:
            raise ValueError(f"not an RFC 3339 date-time with an offset: {value!r}")
        offset = timedelta(hours=oh, minutes=om)
        if match.group(9) == "-":
            offset = -offset
    try:
        local = datetime(year, month, day, hour, minute, second, micro,
                         tzinfo=timezone(offset))
    except ValueError as exc:
        raise ValueError(f"not an RFC 3339 date-time with an offset: {value!r}") from exc
    return local.astimezone(timezone.utc)


def is_rfc3339(value: Any) -> bool:
    """True when ``value`` is an RFC 3339 date-time with an offset."""
    try:
        instant(value)
    except ValueError:
        return False
    return True


@dataclass
class Resolution:
    """Outcome of SPEC §4.1 over one record set."""

    records: dict[str, dict[str, Any]]          # alr_id -> record (deduplicated)
    current: set[str]                           # alr_ids of current records
    ignored_links: dict[str, str] = field(default_factory=dict)  # alr_id -> reason
    lineages: list[set[str]] = field(default_factory=list)       # SPEC §4.1 step 2


def _index(records: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Records by ``alr_id``; refuses a set that repeats one (SPEC §2)."""
    by_id: dict[str, dict[str, Any]] = {}
    repeated: set[str] = set()
    for record in records:
        alr_id = record.get("alr_id")
        if alr_id in by_id:
            repeated.add(alr_id)
        by_id[alr_id] = record
        instant(record.get("emitted_at"))  # refuse an invalid time up front
    if repeated:
        raise DuplicateAlrId(f"record set repeats alr_id(s): {sorted(repeated)}")
    return by_id


def classify_links(
    by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    """Step 1 of SPEC §4.1: split ``supersedes`` links into kept and ignored.

    Returns ``(parent, ignored)``: ``parent`` maps an alr_id to the alr_id
    it validly supersedes; ``ignored`` maps an alr_id to the reason its
    link is ignored (``self``, ``cross-request``, ``cross-agent``,
    ``cycle``). Links to unseen alr_ids appear in neither (kept, no
    predecessor).
    """
    parent: dict[str, str] = {}
    ignored: dict[str, str] = {}
    for alr_id, record in by_id.items():
        target = record.get("supersedes")
        if not isinstance(target, str) or not target:
            continue
        if target == alr_id:
            ignored[alr_id] = "self"
            continue
        replaced = by_id.get(target)
        if replaced is None:
            continue
        if replaced.get("request_id") != record.get("request_id"):
            ignored[alr_id] = "cross-request"
        elif replaced.get("agent_id") != record.get("agent_id"):
            ignored[alr_id] = "cross-agent"
        else:
            parent[alr_id] = target

    # Each record has at most one outgoing link, so every cycle is found by
    # walking forward from each record; every link of a cycle is ignored.
    state: dict[str, int] = {}  # 1 = on the current walk, 2 = done
    for start in parent:
        path: list[str] = []
        node: str | None = start
        while node is not None and node in parent and state.get(node) is None:
            state[node] = 1
            path.append(node)
            node = parent[node]
        if node is not None and state.get(node) == 1:
            for member in path[path.index(node):]:
                ignored[member] = "cycle"
        for member in path:
            state[member] = 2
    for member, reason in ignored.items():
        if reason == "cycle":
            parent.pop(member, None)
    return parent, ignored


def resolve(records: Iterable[dict[str, Any]]) -> Resolution:
    """SPEC §4.1: the current records of a record set."""
    by_id = _index(records)
    parent, ignored = classify_links(by_id)

    # Step 2 by union-find. Node keys: ("r", alr_id) for records and
    # ("t", named alr_id, request_id, agent_id) for "names this alr_id",
    # which joins records racing to supersede the same record, held or not.
    up: dict[tuple, tuple] = {}

    def find(node: tuple) -> tuple:
        up.setdefault(node, node)
        while up[node] != node:
            up[node] = up[up[node]]
            node = up[node]
        return node

    def union(a: tuple, b: tuple) -> None:
        up[find(a)] = find(b)

    for alr_id, record in by_id.items():
        find(("r", alr_id))
        target = record.get("supersedes")
        if not isinstance(target, str) or ignored.get(alr_id) in ("self", "cycle"):
            continue
        union(("r", alr_id),
              ("t", target, record.get("request_id"), record.get("agent_id")))
        if alr_id in parent:
            union(("r", alr_id), ("r", parent[alr_id]))

    superseded_by_link = set(parent.values())
    lineages: dict[tuple, list[str]] = {}
    for alr_id in by_id:
        lineages.setdefault(find(("r", alr_id)), []).append(alr_id)
    current = set()
    for members in lineages.values():
        tips = [m for m in members if m not in superseded_by_link]
        current.add(max(tips, key=lambda m: (instant(by_id[m].get("emitted_at")), m)))
    return Resolution(records=by_id, current=current, ignored_links=ignored,
                      lineages=[set(m) for m in lineages.values()])


@dataclass
class BasisTotal:
    """One request's effective cost on one basis."""

    cost_usd: float = 0.0     # sum of the known figures
    complete: bool = True     # False when a contributing figure is null


@dataclass
class Totals:
    """Outcome of SPEC §3.2.1."""

    by_request: dict[str, dict[str | None, BasisTotal]]
    current: set[str]
    applied: list[str] = field(default_factory=list)            # correction_ids
    ambiguous: dict[str, str] = field(default_factory=dict)     # correction_id -> reason
    ignored_corrections: dict[str, str] = field(default_factory=dict)
    ignored_links: dict[str, str] = field(default_factory=dict)
    # request_id -> token key -> sum over the request's current records that
    # parent_inclusion does not mark included_in_parent (SPEC §4).
    tokens: dict[str, dict[str, int]] = field(default_factory=dict)
    # alr_id -> parent_request_id, for each current record whose parent link
    # resolves to no current record's request_id: it is read as ``separate``
    # and surfaced, whatever its parent_inclusion (SPEC §4, "Unresolved parent").
    unresolved_parents: dict[str, str] = field(default_factory=dict)
    # alr_id -> reason, for a figure the consumer ignores and reports (SPEC §2.2):
    # "cost-usd-on-cost-in-parent" (a number in cost_usd on a cost_in_parent
    # child) or "cost-share-without-cost-in-parent" (a cost_share_usd on a record
    # that is not a resolved cost_in_parent child). cost_share_usd is never added.
    figure_reports: dict[str, str] = field(default_factory=dict)

    def overall_cost(self) -> dict[str | None, BasisTotal]:
        """Per basis, the sum over every request (a parent and its children)."""
        overall: dict[str | None, BasisTotal] = {}
        for per_basis in self.by_request.values():
            for basis, bucket in per_basis.items():
                merged = overall.setdefault(basis, BasisTotal())
                merged.cost_usd += bucket.cost_usd
                merged.complete = merged.complete and bucket.complete
        return overall

    def overall_tokens(self) -> dict[str, int]:
        """Token sums over every request; ``reasoning`` is a breakdown of ``output``."""
        overall = {key: 0 for key in TOKEN_KEYS}
        for per_request in self.tokens.values():
            for key, value in per_request.items():
                overall[key] += value
        return overall


def _inclusion(record: dict[str, Any], known: Iterable[str] | None = None) -> str:
    """The record's ``parent_inclusion``; absent or null reads as ``separate``.

    The flag is IGNORED (``separate``) on a record with no ``parent_request_id``:
    a child with no parent link must not vanish from totals (SPEC §2.2). When
    ``known`` (the ``request_id`` of every current record) is given, the flag is
    ignored too if the link names none of them (an unresolved parent, SPEC §4).
    """
    value = record.get("parent_inclusion")
    link = record.get("parent_request_id")
    if not (isinstance(link, str) and link):
        return "separate"
    if known is not None and link not in known:
        return "separate"
    return value if isinstance(value, str) else "separate"


def effective_costs(
    records: Iterable[dict[str, Any]],
    corrections: Iterable[dict[str, Any]] = (),
) -> Totals:
    """SPEC §3.2.1: each request's effective cost per ``cost_basis``."""
    resolution = resolve(records)
    by_id, current = resolution.records, resolution.current
    totals = Totals(by_request={}, current=current,
                    ignored_links=resolution.ignored_links)

    known = {by_id[m].get("request_id") for m in current}
    for alr_id in sorted(current):
        record = by_id[alr_id]
        link = record.get("parent_request_id")
        if isinstance(link, str) and link and link not in known:
            totals.unresolved_parents[alr_id] = link

    for alr_id in sorted(current):
        record = by_id[alr_id]
        inclusion = _inclusion(record, known)
        cost = record.get("cost_usd")
        if (inclusion == "cost_in_parent" and isinstance(cost, (int, float))
                and not isinstance(cost, bool)):
            totals.figure_reports[alr_id] = "cost-usd-on-cost-in-parent"
        elif record.get("cost_share_usd") is not None and inclusion != "cost_in_parent":
            totals.figure_reports[alr_id] = "cost-share-without-cost-in-parent"

    current_by_request: dict[str, list[str]] = {}
    for alr_id in sorted(current):
        current_by_request.setdefault(by_id[alr_id].get("request_id"), []).append(alr_id)

    corrections = list(corrections)
    for correction in corrections:
        instant(correction.get("occurred_at"))  # refuse an invalid time up front

    # Steps 2-3: each correction's targets and basis.
    candidates = []
    for correction in corrections:
        cid = correction.get("correction_id")
        request_id = correction.get("request_id")
        named = correction.get("alr_id")
        if isinstance(named, str) and named:
            record = by_id.get(named)
            if record is not None and record.get("request_id") != request_id:
                totals.ignored_corrections[cid] = "cross-request"
                continue
            targets = [named] if named in current else []
        else:
            occurred = instant(correction.get("occurred_at"))
            targets = [m for m in current_by_request.get(request_id, [])
                       if instant(by_id[m].get("emitted_at")) <= occurred]
        # A record whose cost is inside its parent's is never a target (SPEC §3.2.1).
        inside = [m for m in targets if _inclusion(by_id[m], known) != "separate"]
        targets = [m for m in targets if _inclusion(by_id[m], known) == "separate"]
        if not targets:
            if inside:  # emptied by the exclusion: reported (SPEC §3.2.1)
                totals.ignored_corrections[cid] = "targets-inside-parent"
            continue
        basis = correction.get("cost_basis")
        if basis is None:
            bases = {by_id[m].get("cost_basis") for m in targets}
            if len(bases) > 1:
                totals.ambiguous[cid] = "mixed-basis"
                continue
            basis = bases.pop()
        candidates.append((correction, set(targets), basis))

    # Step 4: latest first; apply only corrections that take all their targets.
    candidates.sort(key=lambda c: (instant(c[0].get("occurred_at")),
                                   str(c[0].get("correction_id"))), reverse=True)
    taken: set[str] = set()
    applied = []
    for correction, targets, basis in candidates:
        overlap = targets & taken
        if not overlap:
            taken |= targets
            applied.append((correction, basis))
        elif overlap != targets:
            totals.ambiguous[correction.get("correction_id")] = "partially-overridden"

    # Step 5: per-basis sums.
    def add(request_id: str, basis: str | None, cost: Any) -> None:
        bucket = totals.by_request.setdefault(request_id, {}).setdefault(basis, BasisTotal())
        if cost is None:
            bucket.complete = False
        else:
            bucket.cost_usd += cost

    for correction, basis in sorted(applied, key=lambda a: str(a[0].get("correction_id"))):
        totals.applied.append(correction.get("correction_id"))
        add(correction.get("request_id"), basis, correction.get("cost_usd"))
    for alr_id in sorted(current - taken):
        record = by_id[alr_id]
        if _inclusion(record, known) != "separate":
            continue  # its cost is inside the parent's figure (SPEC §4)
        add(record.get("request_id"), record.get("cost_basis"), record.get("cost_usd"))

    # Tokens (SPEC §4): every current record's, except what the parent includes.
    for alr_id in sorted(current):
        record = by_id[alr_id]
        if _inclusion(record, known) == "included_in_parent":
            continue
        bucket = totals.tokens.setdefault(
            record.get("request_id"), {key: 0 for key in TOKEN_KEYS})
        for key, value in (record.get("tokens") or {}).items():
            if key in bucket and isinstance(value, int):
                bucket[key] += value
    return totals


@dataclass
class CostBreakdown:
    """Outcome of breaking costs down by ``cost_share_usd`` (SPEC §2.2)."""

    # request_id -> basis -> the cost left with the request's own dimensions:
    # its figure (effective cost, or its share as a cost_in_parent child) minus
    # its direct cost_in_parent children's shares in that basis.
    own: dict[str, dict[str | None, float]]
    # request_id -> basis -> a non-zero remainder of a request that has
    # share-carrying children; a negative one means the shares exceed the figure.
    remainders: dict[str, dict[str | None, float]] = field(default_factory=dict)

    def over_allocated(self) -> dict[str, dict[str | None, float]]:
        """The negative remainders: children's shares exceeding their parent."""
        return {r: {b: v for b, v in per.items() if v < 0}
                for r, per in self.remainders.items() if any(v < 0 for v in per.values())}


def cost_breakdown(
    records: Iterable[dict[str, Any]],
    corrections: Iterable[dict[str, Any]] = (),
) -> CostBreakdown:
    """SPEC §2.2 ``cost_share_usd``: each request's own part of the cost.

    A request's figure is its effective cost per basis (§3.2.1) plus, for a
    resolved ``cost_in_parent`` child, its shares. A share INCLUDES the
    child's own ``cost_in_parent`` descendants, so a grandchild's share is
    subtracted from its parent's share, never from the top ancestor's cost:
    the ``own`` amounts sum to the overall cost and no cost counts twice.
    Nothing here changes a total.
    """
    records = list(records)
    totals = effective_costs(records, corrections)
    by_id = {r.get("alr_id"): r for r in records}
    known = {by_id[m].get("request_id") for m in totals.current}
    figure: dict[str, dict[str | None, float]] = {
        request_id: {basis: bucket.cost_usd for basis, bucket in per_basis.items()}
        for request_id, per_basis in totals.by_request.items()
    }
    children: dict[str, dict[str | None, float]] = {}
    for alr_id in sorted(totals.current):
        record = by_id[alr_id]
        share = record.get("cost_share_usd")
        if (_inclusion(record, known) != "cost_in_parent"
                or not isinstance(share, (int, float)) or isinstance(share, bool)):
            continue
        basis = record.get("cost_basis")
        mine = figure.setdefault(record.get("request_id"), {})
        mine[basis] = mine.get(basis, 0.0) + share
        theirs = children.setdefault(record.get("parent_request_id"), {})
        theirs[basis] = theirs.get(basis, 0.0) + share
    result = CostBreakdown(own={})
    for request_id in sorted(set(figure) | set(children)):
        held, given = figure.get(request_id, {}), children.get(request_id, {})
        own = {basis: held.get(basis, 0.0) - given.get(basis, 0.0)
               for basis in set(held) | set(given)}
        result.own[request_id] = own
        if request_id in children:
            left = {b: v for b, v in own.items() if abs(v) > 1e-9}
            if left:
                result.remainders[request_id] = left
    return result


@dataclass
class TagResolution:
    """Outcome of SPEC §3.3."""

    tags: dict[str, set[str]]                   # alr_id -> effective tags
    unmatched: dict[str, str] = field(default_factory=dict)  # tag_id -> reason
    # alr_id -> reserved keys that still hold two values (SPEC §2.3: never allocate)
    ambiguous: dict[str, list[str]] = field(default_factory=dict)


def effective_tags(
    records: Iterable[dict[str, Any]],
    tag_events: Iterable[dict[str, Any]] = (),
) -> TagResolution:
    """SPEC §3.3: each record's effective tags.

    The record's own ``tags`` are the baseline; the events that target it
    then decide each tag, latest ``tagged_at`` first (ties: the greater
    ``tag_id``, byte by byte). An ``add`` of a reserved-key tag also counts
    as a ``remove`` of every other tag with that key (step 4: it replaces
    the record's value). An event that matches no record is KEPT in
    ``unmatched`` (``tag_id`` -> reason) and never applied or dropped; a
    record still holding two values of a reserved key is reported in
    ``ambiguous``.
    """
    resolution = resolve(records)
    by_id = resolution.records
    lineage_of = {m: members for members in resolution.lineages for m in members}
    by_request: dict[Any, list[str]] = {}
    for alr_id, record in by_id.items():
        by_request.setdefault(record.get("request_id"), []).append(alr_id)

    result = TagResolution(tags={a: set(r.get("tags") or ()) for a, r in by_id.items()})
    decided: dict[tuple[str, str], tuple] = {}  # (alr_id, tag) -> (sort key, action)
    # (alr_id, reserved key) -> [(sort key, tag)] of the adds that replace its value
    replacing: dict[tuple[str, str], list[tuple]] = {}
    for event in tag_events:
        tag_id = event.get("tag_id")
        request_id = event.get("request_id")
        named = event.get("alr_id")
        if isinstance(named, str) and named:
            record = by_id.get(named)
            if record is None:
                result.unmatched[tag_id] = "alr_id-unseen"
                continue
            if record.get("request_id") != request_id:
                result.unmatched[tag_id] = "cross-request"
                continue
            targets = lineage_of.get(named, {named})
        else:
            targets = by_request.get(request_id, [])
            if not targets:
                result.unmatched[tag_id] = "request_id-unseen"
                continue
        key = (instant(event.get("tagged_at")), str(tag_id).encode("utf-8"))
        reserved = reserved_key(event.get("tag")) if event.get("action") == "add" else None
        for alr_id in targets:
            slot = (alr_id, event.get("tag"))
            if slot not in decided or key > decided[slot][0]:
                decided[slot] = (key, event.get("action"))
            if reserved is not None:
                replacing.setdefault((alr_id, reserved), []).append((key, event.get("tag")))
    # Step 4: a reserved-key add is also a remove of every OTHER tag with its key.
    for (alr_id, reserved), adds in replacing.items():
        candidates = {t for t in result.tags[alr_id] if reserved_key(t) == reserved}
        candidates |= {t for (a, t) in decided if a == alr_id and reserved_key(t) == reserved}
        for tag in candidates:
            implied = [k for k, other in adds if other != tag]
            if not implied:
                continue
            latest = max(implied)
            slot = (alr_id, tag)
            if slot not in decided or latest > decided[slot][0]:
                decided[slot] = (latest, "remove")
    for (alr_id, tag), (_, action) in decided.items():
        if action == "add":
            result.tags[alr_id].add(tag)
        elif action == "remove":
            result.tags[alr_id].discard(tag)
    for alr_id, tags in result.tags.items():
        keys = ambiguous_reserved_keys(tags)
        if keys:
            result.ambiguous[alr_id] = keys
    return result


@dataclass
class UnmeteredSpan:
    """Turns of one session x agent that ran with metering stopped (SPEC §3.4.2)."""

    first_turn: int
    end_turn: int | None      # the first metered turn after the span; None: open
    opened_by: int            # seq of the event that stopped metering
    reason: str | None

    @property
    def count(self) -> int | None:
        """The number of unmetered turns; ``None`` while the span is open."""
        return None if self.end_turn is None else self.end_turn - self.first_turn


@dataclass
class SessionResolution:
    """Outcome of SPEC §3.4.1 and §3.4.2 item 2."""

    # (session_id, agent_id) -> the unmetered spans with at least one turn
    unmetered: dict[tuple[str, str], list[UnmeteredSpan]] = field(default_factory=dict)
    # (session_id, seq) of each event whose prev_seq names a seq not held
    sequence_gaps: list[tuple[str, int]] = field(default_factory=list)
    # (session_id, seq) keys held by two different events (treated as missing)
    conflicts: list[tuple[str, int]] = field(default_factory=list)

    def lower_bound(self, session_id: str) -> bool:
        """True when the session's totals MUST be marked lower bounds."""
        return any(spans for (sid, _), spans in self.unmetered.items() if sid == session_id)


def session_gaps(session_events: Iterable[dict[str, Any]]) -> SessionResolution:
    """SPEC §3.4: unmetered spans, sequence gaps and key conflicts.

    An identical resend under one ``(session_id, seq)`` is kept once; two
    different events under one key are a conflict, and that ``seq`` is
    treated as missing. A sequence gap never drops an event.
    """
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    conflicted: set[tuple[str, int]] = set()
    for event in session_events:
        instant(event.get("changed_at"))  # refuse an invalid time up front
        key = (event.get("session_id"), event.get("seq"))
        if key in by_key and by_key[key] != event:
            conflicted.add(key)
        by_key.setdefault(key, event)
    for key in conflicted:
        del by_key[key]
    result = SessionResolution(conflicts=sorted(conflicted))
    for (session_id, seq), event in sorted(by_key.items()):
        prev = event.get("prev_seq")
        if prev is not None and (session_id, prev) not in by_key:
            result.sequence_gaps.append((session_id, seq))
    streams: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (session_id, seq), event in sorted(by_key.items()):
        streams.setdefault((session_id, event.get("agent_id")), []).append(event)
    for stream_key, events in sorted(streams.items()):
        spans: list[UnmeteredSpan] = []
        opened: dict[str, Any] | None = None
        for event in events:  # already in seq order
            emitting = (event.get("to") or {}).get("emitting")
            if emitting is False and opened is None:
                opened = event
            elif emitting is True and opened is not None:
                span = UnmeteredSpan(opened["effective_from_turn"], event["effective_from_turn"],
                                     opened["seq"], opened.get("reason"))
                if span.count > 0:
                    spans.append(span)
                opened = None
        if opened is not None:
            spans.append(UnmeteredSpan(opened["effective_from_turn"], None,
                                       opened["seq"], opened.get("reason")))
        if spans:
            result.unmetered[stream_key] = spans
    return result


def main(argv: list[str] | None = None, out=sys.stdout) -> int:
    paths = sys.argv[1:] if argv is None else argv
    if not paths:
        print(__doc__.splitlines()[2], file=sys.stderr)
        return 2
    records, corrections, tag_events, session_events = [], [], [], []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                doc = json.loads(line)
                if not isinstance(doc, dict):
                    continue
                if doc.get("alr_schema") == RECORD_SCHEMA:
                    records.append(doc)
                elif doc.get("alr_schema") == COST_SCHEMA:
                    corrections.append(doc)
                elif doc.get("alr_schema") == TAG_SCHEMA:
                    tag_events.append(doc)
                elif doc.get("alr_schema") == SESSION_SCHEMA:
                    session_events.append(doc)
    try:
        totals = effective_costs(records, corrections)
        tagging = effective_tags(records, tag_events) if tag_events else None
        sessions = session_gaps(session_events) if session_events else None
    except ValueError as exc:  # includes DuplicateAlrId: an invalid set is refused
        print(f"totals: refused: {exc}", file=sys.stderr)
        return 1
    report = {
        "requests": {
            request_id: {
                "unstated" if basis is None else basis: {
                    "cost_usd": bucket.cost_usd, "complete": bucket.complete}
                for basis, bucket in sorted(per_basis.items(), key=lambda b: str(b[0]))
            }
            for request_id, per_basis in sorted(totals.by_request.items())
        },
        "applied_corrections": totals.applied,
        "ambiguous_corrections": totals.ambiguous,
        "ignored_corrections": totals.ignored_corrections,
        "ignored_links": totals.ignored_links,
    }
    if totals.unresolved_parents:
        report["unresolved_parents"] = dict(sorted(totals.unresolved_parents.items()))
    if totals.figure_reports:
        report["reported_figures"] = dict(sorted(totals.figure_reports.items()))
    if any(r.get("cost_share_usd") is not None for r in records):
        remainders = cost_breakdown(records, corrections).remainders
        if remainders:  # SPEC §2.2: a non-zero remainder is reported, never spread
            report["share_remainders"] = {
                request_id: {"unstated" if b is None else b: v
                             for b, v in sorted(per.items(), key=lambda i: str(i[0]))}
                for request_id, per in sorted(remainders.items())
            }
    if any("parent_inclusion" in r or "parent_request_id" in r for r in records):
        report["tokens"] = {
            "overall": totals.overall_tokens(),
            "requests": dict(sorted(totals.tokens.items())),
        }
    if tagging is not None:
        report["effective_tags"] = {a: sorted(t) for a, t in sorted(tagging.tags.items())}
        report["unmatched_tag_events"] = dict(sorted(tagging.unmatched.items()))
        report["ambiguous_reserved_keys"] = dict(sorted(tagging.ambiguous.items()))
    if sessions is not None:
        report["sessions"] = {
            "unmetered": {
                f"{sid} {aid}": [{"first_turn": sp.first_turn, "end_turn": sp.end_turn,
                                  "count": sp.count, "opened_by_seq": sp.opened_by,
                                  "reason": sp.reason} for sp in spans]
                for (sid, aid), spans in sorted(sessions.unmetered.items())
            },
            "lower_bound_sessions": sorted({sid for sid, _ in sessions.unmetered}),
            "sequence_gaps": [list(k) for k in sessions.sequence_gaps],
            "conflicts": [list(k) for k in sessions.conflicts],
        }
    print(json.dumps(report, indent=2, sort_keys=True), file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
