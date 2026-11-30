"""SPEC §4.1 (supersession), §3.2.1 (effective cost) and §3.3 (tags), for the viewer.

A port of the spec's reference consumer, kept step for step so the two
can be checked against each other: the package's
tests run both over the spec's fixtures and examples and require
identical results. The additions are ``Totals.applied_targets`` (each
applied correction's target records and basis), which the viewer needs
to book a correction against a day, a model or a tag, and ``lineage_of``
(each record's current record), and ``inclusion`` is public.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from alr_emit.reserved import RESERVED_TAG_KEYS

TOKEN_KEYS = ("input", "output", "cache_read", "cache_write", "reasoning")

# RFC 3339 section 5.6 date-time; the offset is mandatory (SPEC §2).
_RFC3339 = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?"
    r"(?:([Zz])|([+-])(\d{2}):(\d{2}))$",
    re.ASCII,   # ``\d`` would also take other scripts' digits, which int() reads
)


class DuplicateAlrId(ValueError):
    """A record set repeats an ``alr_id`` (invalid, SPEC §2)."""


def instant(value: Any) -> datetime:
    """An RFC 3339 timestamp (offset required) as an aware UTC datetime.

    Raises ``ValueError`` for anything else. A leap second (``:60``) is
    read as ``:59.999999`` of that minute; fractions finer than a
    microsecond are truncated.
    """
    match = _RFC3339.fullmatch(value) if isinstance(value, str) else None  # no final newline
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
        utc = local.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:    # e.g. year 9999 west of UTC has no UTC form
        raise ValueError(f"not an RFC 3339 date-time with an offset: {value!r}") from exc
    return utc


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
    lineage_of: dict[str, str] = field(default_factory=dict)     # alr_id -> its current alr_id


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
    lineage_of: dict[str, str] = {}
    for members in lineages.values():
        tips = [m for m in members if m not in superseded_by_link]
        tip = max(tips, key=lambda m: (instant(by_id[m].get("emitted_at")), m))
        current.add(tip)
        lineage_of.update((m, tip) for m in members)
    return Resolution(records=by_id, current=current, ignored_links=ignored,
                      lineages=[set(m) for m in lineages.values()], lineage_of=lineage_of)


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
    applied_targets: dict[str, tuple[set[str], str | None]] = field(default_factory=dict)
    lineage_of: dict[str, str] = field(default_factory=dict)
    ambiguous: dict[str, str] = field(default_factory=dict)     # correction_id -> reason
    ignored_corrections: dict[str, str] = field(default_factory=dict)
    ignored_links: dict[str, str] = field(default_factory=dict)
    # request_id -> token key -> sum over the request's current records that
    # parent_inclusion does not mark included_in_parent (SPEC §4).
    tokens: dict[str, dict[str, int]] = field(default_factory=dict)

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


def inclusion(record: dict[str, Any]) -> str:
    """The record's ``parent_inclusion``; absent or null reads as ``separate``.

    The flag is IGNORED (``separate``) on a record with no ``parent_request_id``:
    a child with no parent link must not vanish from totals (SPEC §2.2).
    """
    value = record.get("parent_inclusion")
    link = record.get("parent_request_id")
    if not (isinstance(link, str) and link):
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
                    ignored_links=resolution.ignored_links,
                    lineage_of=resolution.lineage_of)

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
        inside = [m for m in targets if inclusion(by_id[m]) != "separate"]
        targets = [m for m in targets if inclusion(by_id[m]) == "separate"]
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
            totals.applied_targets[str(correction.get("correction_id"))] = (targets, basis)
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
        if inclusion(record) != "separate":
            continue  # its cost is inside the parent's figure (SPEC §4)
        add(record.get("request_id"), record.get("cost_basis"), record.get("cost_usd"))

    # Tokens (SPEC §4): every current record's, except what the parent includes.
    for alr_id in sorted(current):
        record = by_id[alr_id]
        if inclusion(record) == "included_in_parent":
            continue
        bucket = totals.tokens.setdefault(
            record.get("request_id"), {key: 0 for key in TOKEN_KEYS})
        for key, value in (record.get("tokens") or {}).items():
            if key in bucket and isinstance(value, int):
                bucket[key] += value
    return totals


# SPEC §2.3: the five reserved tag keys (the text before a tag's first ":") are
# RESERVED_TAG_KEYS, the package's one list (``alr_emit.reserved``).


class _Ambiguous:
    """The marker value of a reserved key that holds two or more values."""

    def __repr__(self) -> str:
        return "AMBIGUOUS"

    def __bool__(self) -> bool:  # an ambiguous key is never a usable value
        return False


AMBIGUOUS = _Ambiguous()


def tag_key(tag: Any) -> str | None:
    """A tag's key (text before its first ``:``), or ``None`` for a free tag."""
    if not isinstance(tag, str) or ":" not in tag:
        return None
    return tag.split(":", 1)[0]


def reserved_key(tag: Any) -> str | None:
    """The tag's key when it is one of the five reserved keys (SPEC §2.3)."""
    key = tag_key(tag)
    return key if key in RESERVED_TAG_KEYS else None


@dataclass
class ReservedTags:
    """A record's effective tags read as SPEC §2.3 reserved keys.

    ``reserved`` maps each reserved key the record carries to its value,
    or to ``AMBIGUOUS`` when the record carries two different values for
    it; ``values`` gives every value seen per key (sorted), so an
    ambiguous key can be reported with its competing values; ``free`` is
    every tag that carries no reserved key (free tags and tags with
    another key), in the order given.
    """

    reserved: dict[str, Any] = field(default_factory=dict)
    values: dict[str, list[str]] = field(default_factory=dict)
    free: list[str] = field(default_factory=list)

    @property
    def ambiguous(self) -> list[str]:
        """The reserved keys that hold two or more values, sorted."""
        return sorted(k for k, v in self.reserved.items() if v is AMBIGUOUS)


def reserved_tags(effective: Iterable[str]) -> ReservedTags:
    """THE engine's reserved-key reading of a record's effective tags (SPEC §2.3).

    Every reader (summary, check, the dashboard) calls this rather than
    splitting tags itself. Pass the record's EFFECTIVE tags (SPEC §3.3.1).
    A reserved key with two different values is ``AMBIGUOUS``: the record
    is never allocated to either value and is never split. A repeated
    identical tag is one value. Keys compare byte-wise (``Project:X`` is
    a free-form keyed tag, not the reserved ``project`` key).
    """
    out = ReservedTags()
    seen: dict[str, set[str]] = {}
    for tag in effective:
        key = reserved_key(tag)
        if key is None:
            out.free.append(tag)
        else:
            seen.setdefault(key, set()).add(tag.split(":", 1)[1])
    for key in RESERVED_TAG_KEYS:
        if key in seen:
            vals = sorted(seen[key])
            out.values[key] = vals
            out.reserved[key] = vals[0] if len(vals) == 1 else AMBIGUOUS
    return out


@dataclass
class TagResolution:
    """Outcome of SPEC §3.3."""

    tags: dict[str, set[str]]                   # alr_id -> effective tags
    unmatched: dict[str, str] = field(default_factory=dict)  # tag_id -> reason
    # alr_id -> reserved keys still holding two values (SPEC §2.3: never allocate)
    ambiguous: dict[str, list[str]] = field(default_factory=dict)


def effective_tags(
    records: Iterable[dict[str, Any]],
    tag_events: Iterable[dict[str, Any]] = (),
) -> TagResolution:
    """SPEC §3.3: each record's effective tags.

    The record's own ``tags`` are the baseline; the events that target it
    then decide each tag, latest ``tagged_at`` first (ties: the greater
    ``tag_id``, byte by byte). An ``add`` of a reserved-key tag also counts
    as a ``remove`` of every other tag with that key (step 4). An event that matches no record is KEPT in
    ``unmatched`` (``tag_id`` -> reason) and never applied or dropped.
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
        keys = reserved_tags(tags).ambiguous
        if keys:
            result.ambiguous[alr_id] = keys
    return result
