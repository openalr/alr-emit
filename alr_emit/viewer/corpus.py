"""Load record files and resolve them into what the viewer shows.

A corpus is every document read from one or more JSONL files: records
(``alr/0.1``), grades (``alr-grade/0.1``), cost corrections
(``alr-cost/0.1``) and tag events (``alr-tag/0.1``). Loading never drops a line silently: a line that is
not JSON, not an object, invalid against the spec, or an unknown
document type is counted and named in ``Corpus.problems`` (or
``Corpus.other`` for documents of another schema).

Plans (``alr-plan/0.1``) and acceptances (``alr-acceptance/0.1``, SPEC §9)
are read from the same files and kept apart in ``Corpus.plans`` and
``Corpus.acceptances`` (the invalid ones in ``Corpus.plan_problems``). They
are not records and never change a total, a problem count or the count of
documents of another schema: ``alr summary`` is the same with or without them.

Resolution follows the spec:

- supersession (SPEC §4.1): only current records are shown;
- cost corrections (SPEC §3.2.1): a corrected record's figure is
  replaced by the correction's, booked under the correction's basis;
- grades (SPEC §3.1): the latest per request by ``graded_at``;
- tags: a record's own ``tags``, then the tag events (``viewer.tags``);
- parent inclusion: a child record (``parent_request_id``) whose
  ``parent_inclusion`` is ``cost_in_parent`` books no cost (its tokens
  still count); one that is ``included_in_parent`` counts neither
  (``Corpus.counts_tokens``). Absent, or ``separate``, counts both.

A record set that repeats an ``alr_id`` is invalid (SPEC §2) and no copy
may be picked silently. When every copy is the same record (the same text
once each is written in RFC 8785 canonical form, ``alr_emit.jcs``: key
order, number spelling and whitespace aside), the copies are read as ONE
record and the id is kept in ``Corpus.collapsed`` with every copy's place,
which ``alr check`` names as a warning. Otherwise (two different records
under one id, or a copy that has no canonical form) every copy is left out
and named as a problem.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

from alr_emit import jcs, jsonl, plans
from alr_emit.display import exception_detail
from alr_emit.jsonl import (
    NOT_FINITE,
    NOT_JSON,
    NOT_UNICODE,
    NOT_UTF8,
    REPEATED_KEY,
    TOO_DEEP,
    escaped,
    escaped_id,
    raw_lines,
)
from alr_emit.validate import readable_record, validate_cost_correction, validate_grade
from alr_emit.viewer.resolve import (
    effective_costs,
    effective_tags,
    inclusion,
    instant,
    reserved_tags,
    tag_key,
)
from alr_emit.viewer.tags import validate_tag_event

RECORD_SCHEMA = "alr/0.1"
GRADE_SCHEMA = "alr-grade/0.1"
COST_SCHEMA = "alr-cost/0.1"
TAG_SCHEMA = "alr-tag/0.1"
PARENT_INCLUSIONS = ("separate", "cost_in_parent", "included_in_parent")

_VALIDATORS = {
    RECORD_SCHEMA: readable_record,   # a consumer reads past what the spec says to report
    GRADE_SCHEMA: validate_grade,
    COST_SCHEMA: validate_cost_correction,
    TAG_SCHEMA: validate_tag_event,
}


def parent_inclusion(record: dict[str, Any]) -> str | None:
    """The record's inclusion in its parent, or None when it has no parent link.

    A ``parent_inclusion`` on a record without ``parent_request_id`` is
    ignored (SPEC §2.2): such a record counts in full.
    """
    if not record.get("parent_request_id"):
        return None
    return inclusion(record)


@dataclass
class Problem:
    """One document the viewer could not use, and why."""

    source: str     # "<file>:<line>" or "alr_id <id>"
    reason: str

    def __str__(self) -> str:
        return f"{self.source}: {self.reason}"


@dataclass
class Booking:
    """One cost figure booked against a record (a view of SPEC §3.2.1).

    ``cost_usd`` None means the figure is unknown (never zero).
    ``correction_id`` is set when the figure comes from a correction.
    """

    basis: str | None
    cost_usd: float | None
    correction_id: str | None = None


@dataclass
class Corpus:
    """Everything read, and the current view of it."""

    records: dict[str, dict[str, Any]] = field(default_factory=dict)   # alr_id -> record
    grades: list[dict[str, Any]] = field(default_factory=list)
    corrections: list[dict[str, Any]] = field(default_factory=list)
    tag_events: list[dict[str, Any]] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    other: Counter = field(default_factory=Counter)                     # alr_schema -> count
    current: set[str] = field(default_factory=set)
    bookings: dict[str, list[Booking]] = field(default_factory=dict)    # alr_id -> bookings
    # correction_id -> the alr_ids an applied correction takes (its booking sits on the latest)
    correction_targets: dict[str, set[str]] = field(default_factory=dict)
    latest_grade: dict[str, dict[str, Any]] = field(default_factory=dict)  # request_id -> grade
    ignored_links: dict[str, str] = field(default_factory=dict)
    ambiguous_corrections: dict[str, str] = field(default_factory=dict)
    ignored_corrections: dict[str, str] = field(default_factory=dict)
    tags: dict[str, list[str]] = field(default_factory=dict)            # alr_id -> effective tags
    unmatched_tags: list[tuple[dict[str, Any], str]] = field(default_factory=list)  # (event, reason)
    lineage_of: dict[str, str] = field(default_factory=dict)            # alr_id -> current alr_id
    current_by_request: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # alr_id -> reserved keys that hold two values on a current record (SPEC §2.3);
    # such a record is never allocated to either value and never split.
    ambiguous_tags: dict[str, list[str]] = field(default_factory=dict)
    # The configured ``required_tags`` (key names); WARN ONLY, set by the caller.
    required_tags: list[str] = field(default_factory=list)
    # Plans and acceptances (SPEC §9), valid, with their ``file:line``; and the
    # invalid ones. None of them changes a record, a total or ``problems``.
    plans: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    acceptances: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    plan_problems: list[Problem] = field(default_factory=list)
    # alr_id -> the ``file:line`` of every copy, for an id repeated as exact
    # copies (the same canonical form) and read as one record; a warning only.
    collapsed: dict[str, list[str]] = field(default_factory=dict)

    def missing_required(self, include_synthetic: bool = False) -> dict[str, list[str]]:
        """Per required key, the alr_ids of current records that carry no tag with it.

        Warn only (SPEC §2.3): nothing is refused or dropped for a missing
        key. A key that holds two values is present (and reported as ambiguous).
        Each record is listed at most once per key, even if a caller's list repeats one.
        """
        out: dict[str, list[str]] = {}
        for record in self.current_records(include_synthetic):
            alr_id = record["alr_id"]
            held = {tag_key(t) for t in self.tags.get(alr_id, [])}
            for key in self.required_tags:
                if key not in held:
                    ids = out.setdefault(key, [])
                    if not ids or ids[-1] != alr_id:   # records are visited once each
                        ids.append(alr_id)
        return out

    def counts_tokens(self, record: dict[str, Any]) -> bool:
        """False for a child whose tokens are already inside its parent's."""
        return parent_inclusion(record) != "included_in_parent"

    def current_records(self, include_synthetic: bool = False) -> list[dict[str, Any]]:
        """Current records, oldest first by ``finished_at`` (then ``alr_id``)."""
        out = [self.records[a] for a in self.current]
        if not include_synthetic:
            out = [r for r in out if not r.get("synthetic")]
        out.sort(key=lambda r: (instant(r["finished_at"]), r["alr_id"]))
        return out

    def is_corrected(self, alr_id: str) -> bool:
        return any(b.correction_id is not None for b in self.bookings.get(alr_id, []))


def expand_paths(paths: Iterable[str | os.PathLike[str]]) -> list[Path]:
    """Files to read: a directory contributes its ``*.jsonl`` files, sorted."""
    out: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            out.extend(sorted(p for p in path.glob("*.jsonl") if p.is_file()))
        else:
            out.append(path)
    return out


# A line the reader refuses before it knows the line's schema (or knowing it is a
# plan or an acceptance) might hold a plan or an acceptance: a writer cannot prove
# its key is free. Only a JSON value that is not an object is known to be neither.
# A number that is not finite is refused at two points: a NaN, Infinity or
# -Infinity literal while the line is first parsed, in exact mode, before its
# schema is known (so it might be a plan or an acceptance); a number too large for
# a float (1e999) only when a line that is neither is parsed again as the strict
# reader parses it (in a plan or an acceptance it is a finite Decimal). The reason
# is the same, so both count as unreadable here; the second kind refuses a writer
# beside a damaged record line, which alr check lists.
UNREADABLE = (NOT_UTF8, NOT_JSON, TOO_DEEP, NOT_FINITE, REPEATED_KEY, NOT_UNICODE)


def _exact(doc: dict[str, Any]) -> bool:
    return plans.schema_of(doc) is not None


def parse_line(raw: bytes) -> tuple[Any, str | None]:
    """One sink line: ``(object, None)``, ``(None, why it is not a JSON object)``,
    or ``(None, None)`` for a blank line.

    The one parse of a sink line, ``jsonl.parse_line`` (every rule of the
    strict reader), with ONE number mode for plans and acceptances: the line
    is parsed exactly (every JSON number with a fraction or an exponent is a
    ``Decimal``), and a line whose parsed ``alr_schema`` is a plan or an
    acceptance (``plans.schema_of``) is that exact object. Its schema, its
    validity and its key are decided from it, by the viewer and by the
    writers alike: an integer member whose exact value is not integral is
    invalid, never rounded. Any other line (a record, a grade, a correction,
    a tag event, another schema) is parsed as the strict reader parses it.
    """
    return jsonl.parse_line(raw, exact=_exact)


def sink_lines(path: Path) -> Iterator[tuple[int, Any, str | None]]:
    """Each non-blank line of a JSONL file: ``(line number, object, None)`` or
    ``(line number, None, why it is not a JSON object)``.

    The one reader of sink lines, ``jsonl.read_lines``'s split and
    ``parse_line``'s number mode: the viewer's loader (``read_documents``) and
    the writers of plans and acceptances (``viewer.plan_cli``) both read
    through it, so they never disagree about what a line is, nor about a
    plan's or an acceptance's numbers. A damaged line (not valid UTF-8, among
    the rest) is named by its fixed reason, and the lines after it are still
    read. Opening or reading the file raises ``OSError``; the caller says what
    it means.
    """
    return ((number, doc, reason) for number, doc, reason, _raw in _sink_lines(path))


def _sink_lines(path: Path) -> Iterator[tuple[int, Any, str | None, bytes]]:
    """``sink_lines``, each with the line's bytes as read."""
    for number, raw in raw_lines(path):
        doc, reason = parse_line(raw)
        if doc is None and reason is None:
            continue                          # a blank line
        yield number, doc, reason, raw


def read_documents(paths: Iterable[Path]) -> tuple[list[tuple[str, dict[str, Any]]], list[Problem]]:
    """Every JSON object in the files, with its ``file:line``; the rest as problems.

    A damaged line is reported by position and a fixed reason, never by its
    text; the lines around it are still read (``alr_emit.jsonl``).
    """
    docs, problems, _texts = _read(paths)
    return docs, problems


def _read(paths: Iterable[Path]) -> tuple[list[tuple[str, dict[str, Any]]], list[Problem],
                                          dict[str, bytes]]:
    """``read_documents``, and the line of each record (``alr/0.1``) by its
    ``file:line``: the text a repeated ``alr_id``'s copies are compared on."""
    docs: list[tuple[str, dict[str, Any]]] = []
    problems: list[Problem] = []
    texts: dict[str, bytes] = {}
    for path in paths:
        try:
            for number, doc, reason, raw in _sink_lines(path):
                where = f"{path}:{number}"
                if doc is None:
                    problems.append(Problem(where, reason or NOT_JSON))
                else:
                    docs.append((where, doc))
                    if doc.get("alr_schema") == RECORD_SCHEMA:
                        texts[where] = raw
        except OSError as exc:
            problems.append(Problem(str(path), f"cannot read: {exc.strerror or exception_detail(exc)}"))
    return docs, problems, texts


def canonical_form(doc: dict[str, Any], raw: bytes | None = None) -> str | None:
    """The RFC 8785 canonical text of a record (``alr_emit.jcs``), or None when
    it has none (a number outside the I-JSON range, among the rest).

    With ``raw`` (the record's line as read) the line itself is parsed by
    ``jcs.parse_strict``, so every number is judged on its exact literal;
    without it (documents built in memory) the parsed values are written."""
    try:
        if raw is not None:
            text = (raw[:-1] if raw.endswith(b"\r") else raw).decode("utf-8")
            return jcs.canonical_text(text)
        return jcs.canonicalize(doc)
    except (UnicodeDecodeError, jcs.ParseError, jcs.CanonicalizationError):
        return None


def _exact_copies(copies: list[tuple[str, dict[str, Any]]], texts: dict[str, bytes]) -> bool:
    """True when every copy has a canonical form and they are all the same."""
    forms = {canonical_form(doc, texts.get(where)) for where, doc in copies}
    return len(forms) == 1 and None not in forms


# What ``judge`` says a document is: a problem, an invalid plan or acceptance, a
# document of another schema, or one of the usable kinds of the 0.1 family.
PROBLEM = "problem"
PLAN_PROBLEM = "plan_problem"
OTHER = "other"
RECORD = "record"
GRADE = "grade"
TAG = "tag"
COST = "cost"
PLAN = "plan"
ACCEPTANCE = "acceptance"
USABLE_KINDS = (RECORD, GRADE, TAG, COST, PLAN, ACCEPTANCE)


def judge(doc: dict[str, Any]) -> tuple[str, str]:
    """What one parsed document is to the viewer: ``(kind, reason)``.

    ``kind`` is one of the usable kinds (``USABLE_KINDS``, ``reason`` empty), or
    PROBLEM (``reason`` is the text ``Corpus.problems`` carries), PLAN_PROBLEM
    (an invalid plan or acceptance, in ``Corpus.plan_problems``) or OTHER (a
    document of another schema; ``reason`` is its schema in a safe form). The
    one judgement ``build`` and ``alr export`` share: a repeated ``alr_id`` is
    decided after it, over the records.
    """
    schema = doc.get("alr_schema")
    if schema is None:
        return PROBLEM, "no alr_schema"
    if not isinstance(schema, str):
        return PROBLEM, "alr_schema is not text"
    if plans.schema_of(doc) is not None:
        # Plans and acceptances (SPEC §9) sit beside the records and change no
        # total: they are kept apart, never counted as records, problems or
        # documents of another schema (``alr check`` validates them).
        ok, reason = plans.validate(doc)
        if not ok:
            return PLAN_PROBLEM, f"invalid {schema}: {reason}"
        return (PLAN if schema == plans.PLAN_SCHEMA else ACCEPTANCE), ""
    validator = _VALIDATORS.get(schema)
    if validator is None:
        # Counted under a safe form of the name: it is echoed in messages.
        return OTHER, escaped(schema)
    ok, reason = validator(doc)
    if ok and schema == RECORD_SCHEMA and doc.get("parent_inclusion") is not None and (
        doc["parent_inclusion"] not in PARENT_INCLUSIONS
    ):
        ok, reason = False, f"parent_inclusion must be one of {PARENT_INCLUSIONS} or null"
    if not ok:
        return PROBLEM, f"invalid {schema}: {reason}"
    return {RECORD_SCHEMA: RECORD, GRADE_SCHEMA: GRADE, TAG_SCHEMA: TAG}.get(schema, COST), ""


def build(docs: Iterable[tuple[str, dict[str, Any]]], problems: list[Problem] | None = None,
          texts: dict[str, bytes] | None = None) -> Corpus:
    """Sort, validate and resolve documents into a ``Corpus``.

    ``texts`` holds each record's line by its ``file:line`` (``load`` passes
    them): copies of a repeated ``alr_id`` are compared on their lines' canonical
    form. A record without its line is compared on its parsed values."""
    texts = texts or {}
    corpus = Corpus(problems=list(problems or []))
    seen: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for where, doc in docs:
        kind, reason = judge(doc)
        if kind == PROBLEM:
            corpus.problems.append(Problem(where, reason))
        elif kind == PLAN_PROBLEM:
            corpus.plan_problems.append(Problem(where, reason))
        elif kind == PLAN:
            corpus.plans.append((where, doc))
        elif kind == ACCEPTANCE:
            corpus.acceptances.append((where, doc))
        elif kind == OTHER:
            corpus.other[reason] += 1
        elif kind == RECORD:
            seen.setdefault(doc["alr_id"], []).append((where, doc))
        elif kind == GRADE:
            corpus.grades.append(doc)
        elif kind == TAG:
            corpus.tag_events.append(doc)
        else:
            corpus.corrections.append(doc)

    for alr_id, copies in seen.items():
        if len(copies) == 1:
            corpus.records[alr_id] = copies[0][1]
        elif _exact_copies(copies, texts):
            # Exact copies are one record (a warning, never a problem): the first is kept.
            corpus.records[alr_id] = copies[0][1]
            corpus.collapsed[alr_id] = [w for w, _ in copies]
        else:
            places = ", ".join(w for w, _ in copies)
            corpus.problems.append(Problem(
                f"alr_id {escaped_id(alr_id)}",
                f"repeated {len(copies)} times ({places}); every copy left out",
            ))

    totals = effective_costs(corpus.records.values(), corpus.corrections)
    corpus.current = set(totals.current)
    for alr_id in sorted(corpus.current):
        record = corpus.records[alr_id]
        corpus.current_by_request.setdefault(record["request_id"], []).append(record)
    corpus.lineage_of = dict(totals.lineage_of)
    corpus.ignored_links = dict(totals.ignored_links)
    corpus.ambiguous_corrections = dict(totals.ambiguous)
    corpus.ignored_corrections = dict(totals.ignored_corrections)

    # Book each figure against one record, so it can be grouped by day,
    # model or tag. A correction is booked against the latest of its
    # targets (its other targets book nothing); an untaken record books
    # its own figure. Per request and basis these sum to SPEC §3.2.1.
    taken: set[str] = set()
    by_cid = {str(c.get("correction_id")): c for c in corpus.corrections}
    for cid, (targets, basis) in sorted(totals.applied_targets.items()):
        taken |= targets
        corpus.correction_targets[cid] = set(targets)
        latest = max(targets, key=lambda a: (instant(corpus.records[a]["emitted_at"]), a))
        corpus.bookings.setdefault(latest, []).append(
            Booking(basis, by_cid[cid].get("cost_usd"), cid))
        for other in targets - {latest}:
            corpus.bookings.setdefault(other, [])
    for alr_id in corpus.current - taken:
        record = corpus.records[alr_id]
        if parent_inclusion(record) in ("cost_in_parent", "included_in_parent"):
            corpus.bookings[alr_id] = []   # its cost is inside its parent's figure
            continue
        corpus.bookings[alr_id] = [Booking(record.get("cost_basis"), record.get("cost_usd"))]

    tagging = effective_tags(corpus.records.values(), corpus.tag_events)
    for alr_id in corpus.current:
        own = list(dict.fromkeys(corpus.records[alr_id].get("tags") or []))
        held = tagging.tags.get(alr_id, set())
        corpus.tags[alr_id] = [t for t in own if t in held] + sorted(held - set(own))
    for alr_id in corpus.current:
        keys = reserved_tags(corpus.tags[alr_id]).ambiguous
        if keys:
            corpus.ambiguous_tags[alr_id] = keys
    events_by_id = {e["tag_id"]: e for e in corpus.tag_events}
    corpus.unmatched_tags = [(events_by_id[tid], reason)
                             for tid, reason in sorted(tagging.unmatched.items())]

    for grade in corpus.grades:
        rid = grade["request_id"]
        held = corpus.latest_grade.get(rid)
        if held is None or (instant(grade["graded_at"]), grade["grade_id"]) > (
            instant(held["graded_at"]), held["grade_id"]
        ):
            corpus.latest_grade[rid] = grade
    return corpus


def load(paths: Iterable[str | os.PathLike[str]]) -> Corpus:
    """Read and resolve the given files (directories contribute ``*.jsonl``)."""
    docs, problems, texts = _read(expand_paths(paths))
    return build(docs, problems, texts)
