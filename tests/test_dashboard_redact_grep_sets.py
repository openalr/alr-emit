"""The redaction grep over every input set.

For every set the dashboard tests build (``dashboard_sets.build_sets()``), the hostile corpus
(``dashboard_hostile_corpus``) and the corpus of ``test_dashboard_redact_grep``: build with
``--redact`` and check the output two ways.

The structural check (``structural``) is DEFAULT-DENY. It walks EVERY leaf of the decoded
document (``leaves``): every value that is not a dict or a list, every key of every dict,
arrays by index. Every leaf must be covered by exactly ONE rule of ONE table, ``RULES``, and
hold it. A rule is of one of four kinds:

* ``HASHED``: the redacted form, a token ``<kind>_<hex>`` of the field's kind;
* ``BOUND``: equal to a value the test computes itself, from the INPUT files (``input_sources``:
  a name column's values, the days of the records' ``finished_at`` in the build's zone, the
  ``alr_schema`` values, the integers a page cannot hold) or from the build's own pinned
  settings (``header_sources``: the zone asked for, the engine's version, the price book's
  version, label and dates read from the book file, the pinned clock; ``build`` pins the clock
  and the configured required keys);
* ``FIXED``: a member of a closed set the table declares (the engine's codes and wording, the
  engine's schema names, the product's keys);
* ``NUMERIC``: a number the engine computes (a count, an index, money), or no number; in
  ``ev``, a money figure is an exact decimal string (``DECIMAL``), never a float.

``ev`` (earned value) is walked like every other key: its project, task and principal strings
and its request ids are ``HASHED`` (a principal is a token of kind ``principal``), its dates and
instants are ``BOUND`` to the input's plans and acceptances (``as_of`` to the build's clock),
its words are ``FIXED`` and its figures, counts and flags are ``NUMERIC`` or ``FIXED``; the
``ev-hostile`` set (``_ev_hostile``) plants a hostile value in a leaf of each kind.

A leaf no rule covers fails, naming its path; a leaf whose rules it holds none of (or more
than one) fails, naming its field and value; and a rule no leaf of the hostile corpus builds
holds fails (``test_every_rule_holds_a_leaf_of_the_hostile_corpus``), so the table is pinned
to the data both ways. ``REDACTED`` maps each term of DATA_CONTRACT.md's Redaction,
"Replaced", to the rules it names, and is pinned to the paragraph.

The byte search runs on top. It collects from the INPUT every string that could name someone
(``collect``: every tag's value, every key that is not the engine's own, every free tag, every
agent, session, request, record, grade, correction and tag-event id, every label, model,
provider, harness and version, every grader, tagger, reason and comment text, every schema
name, every line that is not JSON, every input path and its parts); then reads EVERY output
file byte for byte and finds none of them, raw or in any spelling a file could carry it in
(``spellings``: JSON-escaped, ``\\u``-escaped, HTML entities, percent-encoded, and each of
those as ``data.js`` spells a string of the document).

Only a leaf that holds a ``BOUND`` or ``FIXED`` rule is cut out of the search (a tag's
readable key alone, of a hashed tag), and only where it stands: a name only in its own name
column and only if the input's column holds it, a day only in ``dicts.day`` and only if an
input record finished on it, the bundled origin only in ``price_book.origin`` and only when
the build used the bundled book. Any other value, in any field, is searched whole. ``data.js``
must be exactly ``site.data_js`` of the decoded document, so it holds nothing the leaves do
not. The redacted build of no input at all (``REFERENCE``) is used only for the product's own
text outside the data fields: the three static files, which the input never reaches.

What the contract lets stay readable is listed in ``READABLE``: each item keyed by its words in
DATA_CONTRACT.md (Redaction, "Readable" and "Not redacted, by design", and the readable
stand-ins of "Replaced"), with the rules of ``RULES`` it stands behind and the input values it
takes out of the search; it is pinned to the contract both ways and to ``redact.py``. The
schemas' closed word lists and time fields are read from ``spec/schema`` (``SCHEMA_CLOSED``,
``SCHEMA_TIMES``).

The short-value rule (``SHORT``): a value shorter than 4 characters is matched only as a
whole JSON string (``"ab"``, in each spelling) and as a whole string of the decoded document,
never as a substring, because a 2-letter value is a substring of nearly any text.

The positive control: the same search over the plain build of the same input finds values,
or the search proves nothing. The planted leaks (``PLANTS``, ``HEADER_PLANTS``,
``CROSSED_PLANTS``): a redactor that lets one input value through, into a dictionary, a header
field or a field that takes only values of a shape, is caught by both checks.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime
import functools
import hashlib
import html
import json
import re
import tempfile
import urllib.parse
from pathlib import Path

import pytest
from dashboard_hostile_corpus import BOOK_NAME, DIR_NAME, write_corpus, write_lines
from dashboard_page_support import rec, run
from dashboard_sets import FIXTURES, build_sets
from test_dashboard_redact_grep import docs_and_files
from test_ev import acc, plan, spend

from alr_emit.dashboard import builder, redact, site
from alr_emit.dashboard.builder import (
    BASIS_COLUMNS,
    DATA_VERSION,
    MAX_SAFE_INTEGER,
    SUPPLIED_INTEGER_FIELDS,
)
from alr_emit.record import TOKEN_KEYS
from alr_emit.validate import TAG_ACTIONS
from alr_emit.viewer import cli as viewer_cli
from alr_emit.viewer import corpus as corpus_mod
from alr_emit.viewer import ev as ev_mod
from alr_emit.viewer import pricesig
from alr_emit.viewer import summary as summary_mod
from alr_emit.viewer.pricebook import BUNDLED
from alr_emit.viewer.resolve import RESERVED_TAG_KEYS
from alr_emit.viewer.summary import AMBIGUOUS_VALUE

# ------------------------------------------------------------------ the contract and the schemas

CONTRACT = " ".join((Path(redact.__file__).parent / "DATA_CONTRACT.md")
                    .read_text(encoding="utf-8").split())


def _paragraph(head: str) -> str:
    """One paragraph of DATA_CONTRACT.md, Redaction, its whitespace made single spaces."""
    return CONTRACT.split(head, 1)[1].split(" **", 1)[0].split(" ## ", 1)[0]


PARAGRAPHS = {
    "Replaced": _paragraph("**Replaced:**"),
    "Readable": _paragraph("**Readable:**").split(". ", 1)[0],     # the list, not its why
    "Not redacted": _paragraph("Not redacted, by design:").split(". ", 1)[0],
}


def _schema_words():
    """From the schemas (spec/schema, one source): each field's closed list of words (an enum
    or a const) and the fields that hold a time or a date."""
    closed: dict[str, set[str]] = {}
    times: set[str] = set()
    for path in sorted((Path(redact.__file__).parents[2] / "spec" / "schema").glob("*.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        defs = schema.get("$defs", {})

        def visit(node, name, defs=defs):
            if isinstance(node, list):
                for item in node:
                    visit(item, name)
                return
            if not isinstance(node, dict):
                return
            ref = node.get("$ref", "")
            if ref.startswith("#/$defs/"):
                visit(defs[ref.rsplit("/", 1)[1]], name)
            if name is not None:
                if node.get("format") in ("date", "date-time"):
                    times.add(name)
                words = [*node.get("enum", ()), *([node["const"]] if "const" in node else ())]
                closed.setdefault(name, set()).update(w for w in words if isinstance(w, str))
            for key, sub in node.items():
                if key == "properties":
                    for prop, value in sub.items():
                        visit(value, prop)
                elif key in ("items", "anyOf", "oneOf", "allOf", "if", "then", "else"):
                    visit(sub, name)

        visit(schema, None)
    return {k: frozenset(v) for k, v in closed.items() if v}, frozenset(times)


SCHEMA_CLOSED, SCHEMA_TIMES = _schema_words()

TIME = re.compile(r"\d{4}-\d\d-\d\d(?:[Tt][\d:.]+(?:[Zz]|[+-]\d\d:\d\d))?")
DAY = re.compile(r"\d{4}-\d\d-\d\d")
OPEN_SCHEMA = re.compile(r"alr(?:-[a-z]+)?/\d+\.\d+")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+:-]{0,63}")
# shaped like a token of any kind the redactor writes (redact.TOKEN_KINDS, one source)
LOOKS_LIKE_TOKEN = re.compile(
    "(?:" + "|".join(sorted(redact.TOKEN_KINDS, key=lambda k: (-len(k), k)))
    + r"|[a-z]+)_[0-9a-f]{12,}")
BUNDLED_ORIGIN = f"bundled {BUNDLED}"
TAG_FIELDS = (".tag_dict[]", ".health.unmatched_tag_events[].tag")
NAME_COLUMNS = ("model", "provider", "harness", "harness_version", "outcome")
TAG_KEY_WORDS = ("project", "task", "client", "cost_center", "work_type", "effort", "phase")


def _is_name(v) -> bool:
    return isinstance(v, str) and bool(NAME.fullmatch(v)) and not LOOKS_LIKE_TOKEN.search(v)


def _ambiguous(tag) -> bool:
    if not isinstance(tag, str):
        return False
    key, sep, value = tag.partition(":")
    return bool(sep) and key in RESERVED_TAG_KEYS and value == AMBIGUOUS_VALUE


# The engine's own codes and fixed text, never a record value. ``ENGINE_WORDS`` pins the codes
# to the source that writes them.
ENGINE_WORDS = {
    "reasons": frozenset({"cross-request", "cross-agent", "self", "cycle", "mixed-basis",
                          "targets-inside-parent", "partially-overridden", "request_id-unseen",
                          "alr_id-unseen"}),
    "redact_key": frozenset({"per-build", "supplied"}),
    "session_events": "not in the input shape yet; metering gaps are not reported",
}
# The engine's schema names (header.schemas): its four, from the corpus module.
ENGINE_SCHEMAS = frozenset({corpus_mod.RECORD_SCHEMA, corpus_mod.GRADE_SCHEMA,
                            corpus_mod.COST_SCHEMA, corpus_mod.TAG_SCHEMA})
# The columns the engine guards for an integer a page cannot hold (builder._guarded's callers).
GUARDED_COLUMNS = frozenset({*(f"tok_{k}" for k in TOKEN_KEYS), *SUPPLIED_INTEGER_FIELDS,
                             *(f"sh_{side}_{name}" for side in ("add", "take")
                               for _, name in BASIS_COLUMNS)})

# ------------------------------------------------------------------ the bound sources

CLOCK = "2026-11-03T09:30:00-10:00"     # the build's clock, as ``build`` pins it
# ev's instant: the same clock reading, in UTC to the microsecond (the test's own spelling)
EV_AS_OF = (datetime.datetime.fromisoformat(CLOCK).astimezone(datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
BUNDLED_BOOK = Path(redact.__file__).parents[1] / "viewer" / BUNDLED
BOOK_LABEL = "estimate at public API list prices as of {as_of}; not a bill"   # the engine's
RFC3339 = re.compile(r"\d{4}-\d\d-\d\d[Tt](\d\d:\d\d:\d\d)(?:\.\d+)?(?:[Zz]|[+-](\d\d):(\d\d))")


def is_rfc3339(value: str, kind: str) -> bool:
    """``value`` is an RFC 3339 ``full-date`` (``kind`` ``date``) or ``date-time``."""
    match = (DAY if kind == "date" else RFC3339).fullmatch(value)
    if not match:
        return False
    try:
        datetime.date.fromisoformat(value[:10])
        if kind != "date":
            datetime.time.fromisoformat(match[1])
    except ValueError:
        return False
    return kind == "date" or match[2] is None or (int(match[2]) < 24 and int(match[3]) < 60)


@dataclasses.dataclass(frozen=True)
class Source:
    """A field bound to its source: it may hold only the value its source gives (``among``: one
    of the values of the source, a set) and, for a ``time`` of kind ``date`` or ``date-time``,
    only a valid RFC 3339 one. No source: refused."""

    time: str | None = None
    among: bool = False

    def holds(self, value, source) -> bool:
        if source is None or not isinstance(value, str):
            return False
        if not (value in source if self.among else value == source):
            return False
        return self.time is None or is_rfc3339(value, self.time)


def book_source(path: Path | None) -> dict[str, str]:
    """The price book's version, dates and label, read from the book file itself: the one the
    build was given, else the bundled one (the tests' prices directory holds no book)."""
    raw = (path or BUNDLED_BOOK).read_bytes()
    data = json.loads(raw.decode("utf-8"))
    return {"version": f"{data['alr_schema']} as of {data['as_of']}", "as_of": data["as_of"],
            "published_at": data["published_at"], "label": BOOK_LABEL.format(as_of=data["as_of"]),
            "format": data["alr_schema"], "sha256": hashlib.sha256(raw).hexdigest(),
            # the bundled book is signed by the built-in key; a --price-book file is unsigned
            "signing_key_kind": "unsigned" if path else "built_in"}


def _flag(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def header_sources(flags) -> dict[str, str]:
    """What each bound header field of a build must EQUAL, from what the build was asked: the
    origin is the bundled book's only when the build was given no book."""
    args = [str(f) for f in flags]
    tz = _flag(args, "--tz") or "local"
    assert tz in ("local", "utc"), tz
    book = _flag(args, "--price-book")
    return {".header.generated_at": CLOCK, ".header.engine_version": builder._engine_version(),
            ".header.tz": tz, ".ev.as_of": EV_AS_OF,
            **{f".header.price_book.{k}": v
               for k, v in book_source(Path(book) if book else None).items()},
            **({} if book else {".header.price_book.origin": BUNDLED_ORIGIN})}


def _day(text: str, tz: str) -> str | None:
    """The day of the RFC 3339 time ``text`` in ``tz`` (the test's own reading, not the engine's)."""
    if not is_rfc3339(text, "date-time"):
        return None
    whole = re.sub(r"\.\d+", "", text[:10] + "T" + text[11:].upper()).replace("Z", "+00:00")
    moment = datetime.datetime.fromisoformat(whole)
    moment = moment.astimezone(datetime.timezone.utc) if tz == "utc" else moment.astimezone()
    return moment.date().isoformat()


def _big_integers(node) -> set[str]:
    if isinstance(node, dict):
        return set().union(*map(_big_integers, node.values()))
    if isinstance(node, list):
        return set().union(*map(_big_integers, node))
    return {str(node)} if type(node) is int and abs(node) > MAX_SAFE_INTEGER else set()


EV_TIMES = ("issued_at", "accepted_at")              # a plan's and an acceptance's instant
EV_DAYS = ("planned_start", "planned_finish")        # a plan task's dates


def input_sources(paths, tz: str) -> dict[str, frozenset]:
    """What the fields bound to the INPUT may hold, read by the test from the input files: each
    name column's values (``outcome``: only a word of its schema's closed list), the days of
    the records' ``finished_at`` in the build's ``tz``, the ``alr_schema`` values, every
    integer a page cannot hold, as the build lists it, and the instants and dates the input's
    plans and acceptances state (``EV_TIMES``, ``EV_DAYS``), as they are written."""
    found: dict[str, set] = {name: set() for name in (
        *(f"input {c}" for c in NAME_COLUMNS), "input days", "input schemas", "input unsafe",
        *(f"input {c}" for c in (*EV_TIMES, *EV_DAYS)))}
    for path in map(Path, paths):
        if not path.is_file():
            continue
        for line in path.read_bytes().decode("utf-8", "replace").splitlines():
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if not isinstance(doc, dict):
                continue
            for c in NAME_COLUMNS:
                if isinstance(doc.get(c), str):
                    found[f"input {c}"].add(doc[c])
            if isinstance(doc.get("finished_at"), str) and _day(doc["finished_at"], tz):
                found["input days"].add(_day(doc["finished_at"], tz))
            if isinstance(doc.get("alr_schema"), str):
                found["input schemas"].add(doc["alr_schema"])
            found["input unsafe"] |= _big_integers(doc)
            for c in EV_TIMES:
                if isinstance(doc.get(c), str):
                    found[f"input {c}"].add(doc[c])
            for task in doc.get("tasks") if isinstance(doc.get("tasks"), list) else ():
                for c in EV_DAYS:
                    if isinstance(task, dict) and isinstance(task.get(c), str):
                        found[f"input {c}"].add(task[c])
    found["input outcome"] &= SCHEMA_CLOSED["outcome"]
    return {name: frozenset(values) for name, values in found.items()}


def sources_of(paths, flags, required=()) -> dict:
    """Every source of one build: its header's, its input's and its pinned required keys."""
    header = header_sources(flags)
    return {**header, **input_sources(paths, header[".header.tz"]),
            "required tags": frozenset(required)}


# ------------------------------------------------------------------ RULES: the one table

HASHED, BOUND, FIXED, NUMERIC = "hashed", "bound", "fixed", "numeric"
_SEGMENT = r"[^.\[\]{}]+"


def _fields(*globs: str) -> re.Pattern:
    """The fields a rule covers: each a field of the walk (``leaves``), ``*`` one product key."""
    return re.compile("|".join(re.escape(g).replace(r"\*", _SEGMENT) for g in globs))


@dataclasses.dataclass(frozen=True)
class Rule:
    """One row of ``RULES``: its ``kind``, the ``fields`` it covers and what a value there must
    be (``holds(value, sources)``). A value that holds a BOUND or FIXED rule is cut out of the
    byte search unless ``cut`` is False (an open pattern is searched); ``mask`` cuts a part."""

    kind: str
    fields: re.Pattern
    holds: object
    cut: bool = True
    mask: object = None

    def covers(self, field: str) -> bool:
        return bool(self.fields.fullmatch(field))

    @property
    def cuts(self) -> bool:
        return self.kind in (BOUND, FIXED) and self.cut

    def searched(self, value):
        """What of a value that holds this rule is searched: ``None`` for nothing."""
        if self.mask is not None:
            return self.mask(value)
        return None if self.cuts else value


def _token(kind: str):
    assert kind in redact.TOKEN_KINDS, kind
    shape = re.compile(rf"{re.escape(kind)}_[0-9a-f]{{12,}}")
    return lambda v: isinstance(v, str) and bool(shape.fullmatch(v))


def hashed(kind: str, nullable: bool = False):
    tok = _token(kind)
    return lambda v, s: (nullable and v is None) or tok(v)


def fixed(words):
    words = frozenset(words)
    return lambda v, s: isinstance(v, str) and v in words


EQUAL = Source()     # equal to its source


def bound(name: str, source: Source = EQUAL, also=lambda v: True):
    return lambda v, s: source.holds(v, s.get(name)) and also(v)


def _number(v, s) -> bool:
    return v is None or type(v) in (int, float)


def _flag_value(v, s) -> bool:
    return type(v) is bool


def _tag_hashed(tag, s) -> bool:
    if _token("tag")(tag):
        return True       # a free tag
    if not isinstance(tag, str):
        return False
    key, sep, value = tag.partition(":")
    return bool(sep) and (key in TAG_KEYS or _token("key")(key)) and (
        value == "" or _token("val")(value))


def _tag_mask(tag: str) -> str:
    """A hashed tag is searched with its readable key cut out."""
    key, sep, rest = tag.partition(":")
    return MASK + sep + rest if sep and key in TAG_KEYS else tag


TAG_KEYS = frozenset(TAG_KEY_WORDS)
_SOURCE = re.compile(r"file_[0-9a-f]{12,}(?::\d+)?|alr_id alr_[0-9a-f]{12,}")
_CORRECTIONS = (".health.ambiguous_cost_corrections[].correction_id",
                ".health.ignored_cost_corrections[].correction_id")
_HEALTH_LISTS = ("ambiguous_cost_corrections", "ignored_cost_corrections",
                 "ignored_supersedes_links", "unmatched_tag_events")
# The per-basis money of the health screen: ``{"cost_usd": ..., "complete": ...}`` per basis.
_BY_BASIS = (".health.spend.*.*.", ".health.spend.ambiguous_reserved.*.*.",
             ".health.untagged_sessions[].by_basis.*.", ".health.required_tags_missing[].by_basis.*.")


# The redactor as shipped, taken when this module is imported, before any test breaks it on
# purpose (_leak_agent, _leak_document monkeypatch Redactor's methods).
_REAL_REDACTOR = {name: value for name, value in vars(redact.Redactor).items()
                  if callable(value)}


@contextlib.contextmanager
def _real_redactor():
    """The shipped redactor's methods in force for the block, whatever a test has patched;
    the patched ones are put back after it."""
    current = {name: vars(redact.Redactor).get(name) for name in _REAL_REDACTOR}
    try:
        for name, value in _REAL_REDACTOR.items():
            setattr(redact.Redactor, name, value)
        yield
    finally:
        for name, value in current.items():
            setattr(redact.Redactor, name, value)


@functools.cache
def product_keys() -> frozenset[str]:
    """The keys the product writes: ``KEY_WORDS`` and every key of the redacted document of no
    input at all (what REFERENCE holds), built here in-process with the shipped redactor, so the
    cached set does not depend on which test calls it first."""
    with tempfile.TemporaryDirectory() as tmp, _real_redactor():
        empty = Path(tmp) / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        doc = builder.build_data([empty], include_synthetic=True, redact=True, required_tags=[])
    return KEY_WORDS | {key for _, key in keys(doc)}


def _product_key(v, s) -> bool:
    return isinstance(v, str) and v in product_keys()


# ev (earned value, DATA_CONTRACT.md "Earned value"): the keys it writes, a closed set each of
# which the contract's section names (test_every_ev_key_is_named_by_the_contract).
EV_KEYS = frozenset({
    "ev_version", "as_of", "places", "plans", "no_plan", "ambiguous_project_spend",
    "unplanned_spend", *(label for label in ev_mod.BASIS_LABELS.values()),
    "cost_usd", "lower_bound", "records", "project", "spend", "acceptances", "cost_basis",
    "versions_held", "versions_missing", "versions_in_conflict", "status", "plan_version",
    "issued_at", "issued_by", "bac", "ev", "ac", "ac_unstated_basis",
    "ac_straddling_corrections", "count", "request_ids", "ac_split", "unassigned", "ambiguous",
    "unplanned", "task", "dropped", "change", "pv", "cpi", "cpi_upper_bound", "spi", "tasks",
    "budget_usd", "planned_start", "planned_finish", "accepted", "acceptance", "seq",
    "accepted_at", "accepted_by", "withdrawn", "grade", "unplanned_acceptances", "first_plan",
    "available", "moved", "budget_v1", "budget_in_force", "changes", "worth", "baseline_usd",
    "baseline_method", "estimate", "no_human_effort", "leverage", "leverage_upper_bound",
    "baseline_methods", "share_allocation", "over_share_sessions",
    "by_tag", "client", "cost_center", "work_type", "value",
    *summary_mod.NAMED_ALLOCATIONS, summary_mod.OTHER_ALLOCATION})
# The keys of a plan's by_tag (planned budget beside AC per planned value).
_BY_TAG = tuple(f"by_tag.{key}[]" for key in ("client", "cost_center", "work_type"))
# A money figure of ev: an exact decimal string (``ev.money``: ``format(Decimal, "f")``).
DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
EV_WORDS = frozenset({ev_mod.UNDEFINED, ev_mod.UNAVAILABLE, ev_mod.NO_HUMAN_EFFORT})
_EV_ACCEPTANCES = (".ev.plans[].tasks[].acceptance.",
                   ".ev.plans[].unplanned_acceptances[].acceptance.")
# Each spend of ev: ``{"cost_usd", "lower_bound", "records"}``, and where turn shares apply
# ``share_allocation`` (a fixed method word to a count) and ``over_share_sessions`` (a count).
_EV_SPENDS = (".ev.ambiguous_project_spend.*.", ".ev.unplanned_spend.*.",
              ".ev.no_plan[].spend.*.",
              *(f".ev.plans[].{p}." for p in (
                  "ac", "ac_unstated_basis", "ac_split.unassigned", "ac_split.ambiguous",
                  "ac_split.unplanned[]", "tasks[].ac", "worth.ac", "worth.tasks[].ac",
                  *(f"{b}.ac" for b in _BY_TAG))))


def _plan_fields(*names: str) -> tuple[str, ...]:
    return tuple(f".ev.plans[].{name}" for name in names)


def _decimal(v, s) -> bool:
    return v is None or (isinstance(v, str) and bool(DECIMAL.fullmatch(v)))


def _null(v, s) -> bool:
    return v is None


def _ev_flag(v, s) -> bool:
    return v is None or type(v) is bool


def _ev_bound(name: str, kind: str, nullable: bool):
    held = bound(f"input {name}", Source(kind, among=True))
    return lambda v, s: (nullable and v is None) or held(v, s)


HEADER_SOURCES = {
    ".header.generated_at": Source("date-time"), ".header.engine_version": Source(),
    ".header.tz": Source(), ".header.price_book.as_of": Source("date"),
    ".header.price_book.published_at": Source("date-time"),
    # the label and the version: the date in the engine's wording
    ".header.price_book.label": Source(), ".header.price_book.version": Source(),
    # the book's schema name, the sha256 of its bytes and the kind of key that signed it
    ".header.price_book.format": Source(), ".header.price_book.sha256": Source(),
    ".header.price_book.signing_key_kind": Source(),
}

# THE table. Every leaf of a redacted document is covered by exactly one of these and holds
# it; every rule holds a leaf of the hostile corpus builds.
RULES = {
    # (a) HASHED: the redacted form
    **{f"{c}, hashed": Rule(HASHED, _fields(f".dicts.{c}[]"), hashed(c))
       for c in ("agent", "session", "task_class", "credential", "model", "provider", "harness",
                 "harness_version")},
    "a tag, hashed": Rule(HASHED, _fields(*TAG_FIELDS), _tag_hashed, mask=_tag_mask),
    "a reserved value, hashed": Rule(HASHED, _fields(".reserved_dicts{}[]"), hashed("val")),
    "an input path, hashed": Rule(HASHED, _fields(".header.inputs[].path"), hashed("file")),
    "an input sha256, hashed": Rule(HASHED, _fields(".header.inputs[].sha256"),
                                    hashed("sha", nullable=True)),
    "a supplied book's origin, hashed": Rule(HASHED, _fields(".header.price_book.origin"),
                                             hashed("file")),
    "an alr_id, hashed": Rule(HASHED, _fields(
        ".health.ignored_supersedes_links[].alr_id", ".health.unmatched_tag_events[].alr_id",
        ".health.unsafe_integers[].alr_id"), hashed("alr", nullable=True)),
    "a request_id, hashed": Rule(HASHED, _fields(
        ".health.unmatched_tag_events[].request_id", ".health.unsafe_integers[].request_id"),
        hashed("req")),
    "a correction_id, hashed": Rule(HASHED, _fields(*_CORRECTIONS), hashed("corr")),
    "a tag_id, hashed": Rule(HASHED, _fields(".health.unmatched_tag_events[].tag_id"),
                             hashed("tagid")),
    "an untagged session, hashed": Rule(HASHED, _fields(".health.untagged_sessions[].session"),
                                        hashed("session", nullable=True)),
    "a schema name, hashed": Rule(HASHED, _fields(".health.other_schemas{key}"),
                                  hashed("schema")),
    "a problem's source, hashed": Rule(HASHED, _fields(".health.problems[].source"),
                                       lambda v, s: isinstance(v, str)
                                       and bool(_SOURCE.fullmatch(v))),
    # (b) BOUND: equal to what the test computes from the input or the build's pinned settings
    **{f"{field}, bound": Rule(BOUND, _fields(field), bound(field, source))
       for field, source in HEADER_SOURCES.items()},
    "the bundled book's origin, bound": Rule(BOUND, _fields(".header.price_book.origin"),
                                             bound(".header.price_book.origin")),
    **{f"{c}, a plain name bound to the input": Rule(
        BOUND, _fields(f".dicts.{c}[]"), bound(f"input {c}", Source(among=True), _is_name))
       for c in NAME_COLUMNS},
    "a day, bound to the input": Rule(BOUND, _fields(".dicts.day[]"),
                                      bound("input days", Source("date", among=True))),
    "an open schema name, bound to the input": Rule(
        BOUND, _fields(".health.other_schemas{key}"),
        bound("input schemas", Source(among=True),
              lambda v: bool(redact._OPEN_SCHEMA.fullmatch(v)))),
    "an unsafe integer, bound to the input": Rule(
        BOUND, _fields(".health.unsafe_integers[].value"),
        bound("input unsafe", Source(among=True))),
    # the configured required keys come from the config, not from a record file: bound to the
    # pinned config and searched as they are
    "a required key, bound to the config": Rule(
        BOUND, _fields(".health.required_tags[]", ".health.required_tags_missing[].key"),
        bound("required tags", Source(among=True)), cut=False),
    # (c) FIXED: a member of a closed set declared here
    "the data version": Rule(FIXED, _fields(".data_version", ".header.data_version"),
                             fixed({DATA_VERSION})),
    # the id of the public key that signed the book (the built-in one; a --price-book file is
    # unsigned): a hash of a public key, never the key, and never an organization key's name
    "the signing key's id": Rule(FIXED, _fields(".header.price_book.signing_key_id"),
                                 lambda v, s: v is None or v == pricesig.key_id(
                                     pricesig.PRODUCTION_KEY)),
    "the redaction key's kind": Rule(FIXED, _fields(".header.redact_key"),
                                     fixed(ENGINE_WORDS["redact_key"])),
    "the session-events note": Rule(FIXED, _fields(".health.session_events"),
                                    fixed({ENGINE_WORDS["session_events"]})),
    "a health list's reason": Rule(FIXED, _fields(*(f".health.{name}[].reason"
                                                    for name in _HEALTH_LISTS)),
                                   fixed(ENGINE_WORDS["reasons"])),
    "a tag event's action": Rule(FIXED, _fields(".health.unmatched_tag_events[].action"),
                                 fixed(TAG_ACTIONS)),
    "an unsafe integer's column": Rule(FIXED, _fields(".health.unsafe_integers[].column"),
                                       fixed(GUARDED_COLUMNS)),
    "the engine's schema names": Rule(FIXED, _fields(".header.schemas[]"), fixed(ENGINE_SCHEMAS)),
    "the withheld wording": Rule(FIXED, _fields(".health.problems[].source",
                                                ".health.problems[].reason"),
                                 fixed({redact.WITHHELD})),
    # a pattern of the engine's own wordings: open (a file's error text, a token), so searched
    "a problem's fixed reason": Rule(FIXED, _fields(".health.problems[].reason"), lambda v, s: (
        isinstance(v, str) and v != redact.WITHHELD
        and any(p.fullmatch(v) for p in redact._FIXED_REASONS)), cut=False),
    "`<key>:(ambiguous)`": Rule(FIXED, _fields(*TAG_FIELDS), lambda v, s: _ambiguous(v)),
    "the empty reserved value": Rule(FIXED, _fields(".reserved_dicts{}[]"), fixed({""})),
    "a reserved key": Rule(FIXED, _fields(".reserved_dicts{key}"), fixed(RESERVED_TAG_KEYS)),
    # (a key of ev is the next rule's: ev's own closed set, EV_KEYS)
    "a key the product writes": Rule(FIXED, re.compile(
        r"(?!\.health\.other_schemas\{key\}\Z|\.reserved_dicts\{key\}\Z|\.ev[.\[{]).*\{key\}"),
        _product_key),
    "a key ev writes": Rule(FIXED, re.compile(r"\.ev(?:[.\[{].*)?\{key\}"), fixed(EV_KEYS)),
    "a flag": Rule(FIXED, _fields(".header.include_synthetic", ".header.redact",
                                  *(f"{p}complete" for p in _BY_BASIS)), _flag_value,
                 cut=False),     # true or false: no text to cut
    # (d) NUMERIC: a number the engine computes; the byte search still reads it
    "a row count": Rule(NUMERIC, _fields(
        ".rows", ".header.rows", ".header.inputs[].bytes", ".header.price_book.models",
        ".health.untagged_sessions[].records", ".health.required_tags_missing[].records"),
        _number),
    "a column": Rule(NUMERIC, _fields(".columns.*[]", ".sparse.*.default", ".sparse.*.at[]",
                                      ".sparse.*.values[]"), _number),
    "the tag index": Rule(NUMERIC, _fields(".tags.offsets[]", ".tags.values[]"), _number),
    "a health count": Rule(NUMERIC, _fields(".health.counts.*", ".health.other_schemas{}"),
                           _number),
    "a figure": Rule(NUMERIC, _fields(*(f"{p}cost_usd" for p in _BY_BASIS)), _number),
    "a row or an index": Rule(NUMERIC, _fields(".health.unsafe_integers[].row",
                                               ".health.untagged_sessions[].session_index"),
                              _number),
    # (e) ev, earned value: every leaf of the data key ev, by the same four kinds
    "an ev project, hashed": Rule(HASHED, _fields(".ev.plans[].project", ".ev.no_plan[].project"),
                                  hashed("val")),
    "an ev planned tag value, hashed": Rule(HASHED, _fields(*_plan_fields(
        *(f"{b}.value" for b in _BY_TAG))), hashed("val", nullable=True)),
    "an ev task, hashed": Rule(HASHED, _fields(*(f"{p}.task" for p in _plan_fields(
        "tasks[]", "ac_split.unplanned[]", "unplanned_acceptances[]", "first_plan.moved[]",
        "worth.tasks[]"))), hashed("val")),
    "a principal, hashed": Rule(HASHED, _fields(".ev.plans[].issued_by",
                                                *(f"{a}accepted_by" for a in _EV_ACCEPTANCES)),
                                hashed("principal", nullable=True)),
    "an ev request_id, hashed": Rule(HASHED, _fields(
        ".ev.plans[].ac_straddling_corrections.request_ids[]"), hashed("req")),
    "ev's as_of, bound": Rule(BOUND, _fields(".ev.as_of"), bound(".ev.as_of", Source("date-time"))),
    **{f"an ev {name}, bound to the input": Rule(BOUND, _fields(*fields),
                                                 _ev_bound(name, kind, nullable))
       for name, kind, nullable, fields in (
           ("issued_at", "date-time", True, (".ev.plans[].issued_at",)),
           ("accepted_at", "date-time", False, tuple(f"{a}accepted_at" for a in _EV_ACCEPTANCES)),
           ("planned_start", "date", True, (".ev.plans[].tasks[].planned_start",)),
           ("planned_finish", "date", True, (".ev.plans[].tasks[].planned_finish",)))},
    "an ev plan's status": Rule(FIXED, _fields(".ev.plans[].status"),
                                fixed({ev_mod.IN_FORCE, ev_mod.NOT_ISSUED})),
    "an ev plan's basis": Rule(FIXED, _fields(".ev.plans[].cost_basis"),
                               fixed(b for b in ev_mod.BASIS_LABELS if b)),
    "an ev change": Rule(FIXED, _fields(*_plan_fields("first_plan.moved[].changes[].change",
                                                      "ac_split.unplanned[].dropped.change")),
                         fixed(SCHEMA_CLOSED["change"])),
    "an ev baseline method": Rule(FIXED, _fields(*_plan_fields(
        "worth.baseline_methods[]", "worth.tasks[].baseline_method")),
        fixed(SCHEMA_CLOSED["baseline_method"])),
    "an ev ratio's word": Rule(FIXED, _fields(*_plan_fields(
        "pv", "cpi", "spi", "first_plan.cpi", "worth.leverage", "worth.tasks[].leverage")),
        fixed(EV_WORDS)),
    "an ev flag": Rule(FIXED, _fields(
        *(f"{p}lower_bound" for p in _EV_SPENDS), *(f"{a}withdrawn" for a in _EV_ACCEPTANCES),
        *_plan_fields("cpi_upper_bound", "tasks[].accepted", "unplanned_acceptances[].accepted",
                      "first_plan.available", "first_plan.cpi_upper_bound",
                      "first_plan.moved[].changes[].dropped", "worth.estimate",
                      "worth.leverage_upper_bound", "worth.tasks[].estimate",
                      "worth.tasks[].no_human_effort", "worth.tasks[].leverage_upper_bound")),
        _ev_flag, cut=False),     # true, false or null: no text to cut
    "an ev figure, a decimal string": Rule(NUMERIC, _fields(
        *(f"{p}cost_usd" for p in _EV_SPENDS),
        *_plan_fields("bac", "ev", "pv", "cpi", "spi", "tasks[].budget_usd", "tasks[].pv",
                      "first_plan.bac", "first_plan.ev", "first_plan.cpi",
                      "first_plan.moved[].budget_v1", "first_plan.moved[].budget_in_force",
                      "worth.baseline_usd", "worth.leverage", "worth.tasks[].baseline_usd",
                      "worth.tasks[].leverage", *(f"{b}.budget_usd" for b in _BY_TAG))),
        _decimal),
    "an ev count or version": Rule(NUMERIC, _fields(
        ".ev.ev_version", ".ev.places", ".ev.no_plan[].acceptances",
        *(f"{p}records" for p in _EV_SPENDS),
        *(f"{p}{k}" for p in _EV_SPENDS for k in ("share_allocation.*", "over_share_sessions")),
        *(f"{a}{k}" for a in _EV_ACCEPTANCES for k in ("seq", "grade")),
        *_plan_fields("plan_version", "versions_held[]", "versions_missing[][]",
                      "versions_in_conflict[]", "ac_straddling_corrections.count",
                      "ac_split.unplanned[].dropped.plan_version",
                      "first_plan.moved[].changes[].plan_version",
                      *(f"{b}.tasks" for b in _BY_TAG))), _number),
    # a part SPEC 9.3 gives no value: a plan not issued yet, no acceptance, no drop
    "an ev part left null": Rule(NUMERIC, _fields(*_plan_fields(
        "ac", "ac_unstated_basis", "ac_straddling_corrections", "ac_split", "tasks",
        "unplanned_acceptances", "first_plan", "worth", "by_tag", "tasks[].acceptance",
        "unplanned_acceptances[].acceptance", "ac_split.unplanned[].dropped")), _null),
}


# ------------------------------------------------------------------ READABLE: the contract


def _never(field: str, value: str) -> bool:
    return False


@dataclasses.dataclass(frozen=True)
class Readable:
    """One readable item of DATA_CONTRACT.md: the ``paragraph`` that names it; the ``rules`` of
    ``RULES`` it stands behind; and the input ``(field, value)`` pairs it ``takes`` out of the
    search, because the output may show them; for the "Readable" paragraph, the ``item`` of
    its list that names it, word for word."""

    paragraph: str
    rules: tuple = ()
    takes: object = _never
    item: str = ""


# The items of the contract's "Readable" list, word for word (plain words included): each is
# named by the READABLE entries below, and the list is pinned to them both ways.
ITEM_DAY = "`day`"
ITEM_TAG_KEYS = "the tag keys `project`, `task`, `client`, `cost_center`, `work_type`, `effort` and `phase`"
ITEM_WORDING = ("the engine's fixed wording, the tag entry `<key>:(ambiguous)` and the empty "
                'reserved value `""` among them')
ITEM_BUNDLED = "the `bundled` price book origin"
ITEM_NAMES = ("a `model`, `provider`, `harness`, `harness_version` or `outcome` value that "
              f"matches `{NAME.pattern}` and does not look like a token")
EV_DATES_ITEM = ("the dates and instants in `ev` ("
                 + ", ".join(f"`{c}`" for c in ("as_of", *EV_TIMES, *EV_DAYS)) + ")")

# The allowlist: each item keyed by its words in DATA_CONTRACT.md (Redaction: "Readable", "Not
# redacted, by design", and the readable stand-ins of "Replaced"), pinned to them both ways by
# test_the_allowlist_is_the_contracts_and_the_redactors, and to the rules of RULES that cut.
READABLE = {
    "`day`": Readable("Readable", ("a day, bound to the input",), item=ITEM_DAY),
    # the engine's tag keys: a tag "project:<value>" keeps "project", in a tag field only
    **{f"`{key}`": Readable("Readable", ("a tag, hashed",),
                            lambda f, v, k=key: f == "tag_key" and v == k, item=ITEM_TAG_KEYS)
       for key in TAG_KEY_WORDS},
    "the engine's fixed wording": Readable(
        "Readable", ("the data version", "the redaction key's kind", "the session-events note",
                     "a health list's reason", "a tag event's action",
                     "an unsafe integer's column", "the withheld wording",
                     "a problem's fixed reason", "a key the product writes", "a reserved key",
                     # ev's: its keys, its status, basis, change and method words, its ratio words
                     "a key ev writes", "an ev plan's status", "an ev plan's basis",
                     "an ev change", "an ev baseline method", "an ev ratio's word"),
        # a word of a schema's closed list (an enum or a const) is the vocabulary, not a value
        lambda f, v: v in SCHEMA_CLOSED.get(f, ()), item=ITEM_WORDING),
    "`<key>:(ambiguous)`": Readable("Readable", ("`<key>:(ambiguous)`",), item=ITEM_WORDING),
    '`""`': Readable("Readable", ("the empty reserved value",), item=ITEM_WORDING),
    "`bundled`": Readable("Readable", ("the bundled book's origin, bound",), item=ITEM_BUNDLED),
    # a plain public name, in its own name column only ("models" is the record's list of them)
    **{f"`{c}`": Readable("Readable", (f"{c}, a plain name bound to the input",),
                          lambda f, v, c=c: f in ({c, "models"} if c == "model" else {c})
                          and _is_name(v), item=ITEM_NAMES)
       for c in NAME_COLUMNS},
    # the shape of a plain name (``NAME``)
    f"`{NAME.pattern}`": Readable("Readable", item=ITEM_NAMES),
    # the header's own fields: each bound to its source (``Source``, ``header_sources``)
    "`generated_at`": Readable("Not redacted", (".header.generated_at, bound",)),
    "`engine_version`": Readable("Not redacted", (".header.engine_version, bound",)),
    "the price book's date and label": Readable("Not redacted", tuple(
        f".header.price_book.{k}, bound" for k in ("as_of", "published_at", "label", "version"))),
    # the book in use, named: a schema name, a hash of the book's bytes, a fixed word and a hash
    # of a public key (an organization key's name is never in a redacted document)
    ("the price book's name (its `format`, `sha256`, `signing_key_kind` and `signing_key_id`, "
     "never an organization key's `signing_key_name`)"): Readable("Not redacted", (
         *(f".header.price_book.{k}, bound" for k in ("format", "sha256", "signing_key_kind")),
         "the signing key's id")),
    "`tz`": Readable("Not redacted", (".header.tz, bound",)),
    "row counts": Readable("Not redacted", ("a row count",)),
    "input byte sizes": Readable("Not redacted", ("a row count",)),
    "the figures": Readable("Not redacted", ("a figure", "an unsafe integer, bound to the input")),
    # a time or a day, in a field the schemas say holds one (the input side of ``finished_s``)
    "timestamps in `finished_s`": Readable(
        "Not redacted", ("a column",), lambda f, v: f in SCHEMA_TIMES and bool(TIME.fullmatch(v))),
    # ev's instant (the build's clock) and the plans' and acceptances' own dates, each bound
    EV_DATES_ITEM: Readable("Not redacted", ("ev's as_of, bound", *(
        f"an ev {name}, bound to the input" for name in (*EV_TIMES, *EV_DAYS)))),
    "`alr-<kind>/<n>.<n>`": Readable(
        "Replaced", ("an open schema name, bound to the input", "the engine's schema names"),
        lambda f, v: f == "alr_schema" and bool(OPEN_SCHEMA.fullmatch(v))),
    "`withheld by --redact`": Readable("Replaced", ("the withheld wording",)),
    # a fixed reason holds no input value; it is searched as is
    "`tag <redacted> does not match the schema pattern`": Readable(
        "Replaced", ("a problem's fixed reason",)),
}

SHORT = 4
SITE_FILES = set(site.SITE_FILES)
MASK = chr(1)


def allowed(field: str, value: str) -> bool:
    """True when DATA_CONTRACT.md lets ``value`` (from input ``field``) stay readable."""
    return any(item.takes(field, value) for item in READABLE.values())


# ------------------------------------------------------------------ REDACTED: the contract's terms

# DATA_CONTRACT.md, Redaction, "Replaced": each term of the paragraph and the rules of RULES
# that cover the fields it names.
REDACTED = {
    **{f"`{c}`": (f"{c}, hashed",) for c in ("agent", "session", "task_class", "credential")},
    "`tag_dict`": ("a tag, hashed", "`<key>:(ambiguous)`"),
    "every free tag (no `:`)": ("a tag, hashed",),
    "`reserved_dicts`": ("a reserved value, hashed", "the empty reserved value", "a reserved key"),
    **{f"`{c}`": ((f"{c}, hashed",) if c != "outcome" else ())
       + (f"{c}, a plain name bound to the input",) for c in NAME_COLUMNS},
    "the input paths": ("an input path, hashed",),
    "`sha256`": ("an input sha256, hashed",),
    "`origin`": ("a supplied book's origin, hashed", "the bundled book's origin, bound"),
    "`alr_id`": ("an alr_id, hashed",),
    "`request_id`": ("a request_id, hashed",),
    "`correction_id`": ("a correction_id, hashed",),
    "`tag_id`": ("a tag_id, hashed",),
    "`untagged_sessions`": ("an untagged session, hashed",),
    "every tag,": ("a tag, hashed", "`<key>:(ambiguous)`"),
    "every schema name": ("a schema name, hashed", "an open schema name, bound to the input"),
    "`source` that is neither a known input file nor `alr_id <id>`": (
        "a problem's source, hashed", "the withheld wording"),
    "`reason`": ("a problem's fixed reason", "the withheld wording"),
    # in ev: names as the reserved dictionaries' tokens, principals and request ids as tokens
    "in `ev`, each plan's `project`, each `no_plan` entry's `project`": (
        "an ev project, hashed",),
    "every `task`": ("an ev task, hashed",),
    "every `by_tag` `value`": ("an ev planned tag value, hashed",),
    "every `issued_by` and `accepted_by`": ("a principal, hashed",),
    "every `ac_straddling_corrections.request_ids` entry (the `req` token": (
        "an ev request_id, hashed",),
}

# The key words of the document: the product's own text outside the data fields. A key is one
# of them (and is cut out of the search) unless it stands in a map keyed by a value.
KEY_WORDS = frozenset({
    *RESERVED_TAG_KEYS, *(label or column for label, column in BASIS_COLUMNS),
    # the fields of a health-list entry, a spend item and a sparse column
    "complete", "cost_usd", "row", "records", "session_index", "by_basis", "at", "default",
    "values", "alr_id", "request_id", "correction_id", "tag_id", "tag", "action", "reason",
    "source", "column", "value", "session", "key"})

MAP_FIELDS = frozenset({".reserved_dicts", ".health.other_schemas"})   # keyed by a value


def leaves(doc, path: str = "", field: str = ""):
    """``(path, field, value)`` for EVERY leaf of ``doc``: every value that is not a dict or a
    list, and every key of every dict (field ``<field>{key}``). ``path`` names the leaf, arrays
    by index; ``field`` is its rule's field: every index ``[]``, every entry of a map keyed by
    a value (``MAP_FIELDS``) ``{}``."""
    if isinstance(doc, dict):
        keyed = field in MAP_FIELDS
        for key, value in doc.items():
            yield f"{path}{{key {json.dumps(key)}}}", field + "{key}", key
            if keyed:
                yield from leaves(value, f"{path}[{json.dumps(key)}]", field + "{}")
            else:
                yield from leaves(value, f"{path}.{key}", f"{field}.{key}")
    elif isinstance(doc, list):
        for i, value in enumerate(doc):
            yield from leaves(value, f"{path}[{i}]", field + "[]")
    else:
        yield path, field, doc


def strings(doc) -> list[tuple[str, str]]:
    """``(field, text)`` for every string value of ``doc`` (not its keys)."""
    return [(field, value) for _, field, value in leaves(doc)
            if isinstance(value, str) and not field.endswith("{key}")]


def keys(doc, path: str = "") -> set[tuple[str, str]]:
    """``(field, key)`` for every key of ``doc`` that is the product's (not a map's)."""
    found: set[tuple[str, str]] = set()
    if isinstance(doc, dict):
        keyed = path in MAP_FIELDS
        for key, value in doc.items():
            if path != ".health.other_schemas":
                found.add((path, key))
            found |= keys(value, path + "{}" if keyed else f"{path}.{key}")
    elif isinstance(doc, list):
        for value in doc:
            found |= keys(value, path + "[]")
    return found


@functools.lru_cache(maxsize=1 << 12)
def covering(field: str) -> tuple[str, ...]:
    """The rules of ``RULES`` that cover ``field``."""
    return tuple(name for name, rule in RULES.items() if rule.covers(field))


def holding(field: str, value, sources=None) -> list[str]:
    """The rules covering ``field`` that ``value`` holds."""
    return [name for name in covering(field) if RULES[name].holds(value, sources or {})]


def field_holds(field: str, value, sources=None) -> bool:
    """``value`` holds exactly one rule of ``field``."""
    return len(holding(field, value, sources)) == 1


def structural(doc, sources=None) -> list[tuple[str, object]]:
    """Each leaf of a redacted document that is not what its rules let it be: a leaf no rule
    covers, named by its path; a leaf that holds none of its rules (or more than one), named by
    its field and value. ``sources`` is what the bound fields must equal (``sources_of``)."""
    bad = []
    for path, field, value in leaves(doc):
        if not covering(field):
            bad.append(("(a leaf no rule covers) " + path, value))
            continue
        held = holding(field, value, sources)
        if len(held) > 1:
            bad.append((f"(more than one rule: {', '.join(held)}) {field}", value))
        elif not held:
            bad.append((field, value))
    return sorted(set(bad), key=repr)


def rules_held(doc, sources=None) -> set[str]:
    """The rules some leaf of ``doc`` holds."""
    return {name for _, field, value in leaves(doc) for name in holding(field, value, sources)}


# ------------------------------------------------------------------ collecting the input


def _tag(tag: str, out: set) -> None:
    key, sep, value = tag.partition(":")
    if not sep:
        out.add(("tag", tag))
        return
    out.add(("tag_key", key))
    if value:
        out.add(("tag_value", value))
    if key not in TAG_KEYS:
        out.add(("tag", tag))


def _walk(obj, field: str, out: set) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            _walk(value, key, out)
    elif isinstance(obj, list):
        for value in obj:
            _walk(value, field, out)
    elif isinstance(obj, str) and obj:
        if field in ("tags", "tag"):
            _tag(obj, out)
        else:
            out.add((field, obj))


def _parts(path: Path, bases) -> tuple[str, ...]:
    for base in bases:
        try:
            return path.relative_to(base).parts
        except ValueError:
            continue
    return (path.name,)


def collect(paths, bases, extra_paths=()) -> set[tuple[str, str]]:
    """``(field, value)`` for every string of the input that could name someone: each path
    whole and each of its parts below its set's directory (or below the repository, for a
    fixture file), and every string of every line of every records file."""
    out: set[tuple[str, str]] = set()
    records = [Path(p) for p in paths]
    for path in [*records, *map(Path, extra_paths)]:
        out.add(("path", str(path)))
        out.update(("path", part) for part in _parts(path, bases))
        if path not in records or not path.is_file():
            continue
        for line in path.read_bytes().decode("utf-8", "replace").splitlines():
            if not line.strip():
                continue
            try:
                doc = json.loads(line)
            except ValueError:
                out.add(("line", line.strip()))
                continue
            _walk(doc, "", out)
    return out


def needles(collected) -> tuple[set[str], set[str]]:
    """``(long, short)``: every value some input field holds that ``READABLE`` does not let
    that field show. A value one field may show is still looked for when another field holds
    it: it is cut out of the output only where it stands in its own readable field."""
    values = {v for f, v in collected if not allowed(f, v)}
    return {v for v in values if len(v) >= SHORT}, {v for v in values if len(v) < SHORT}


# ------------------------------------------------------------------ the spellings


def in_data_js(text: str) -> str:
    """How ``data.js`` spells ``text`` when it is part of a string of the document."""
    return site.script_safe_string(site.script_safe_json(text)[1:-1])[1:-1]


def _quote(text: str, plus: bool) -> str:
    fn = urllib.parse.quote_plus if plus else urllib.parse.quote
    return fn(text, safe="", errors="surrogatepass")


@functools.cache
def spellings(text: str) -> frozenset[str]:
    """``text`` in every spelling an emitted file could carry it in, lower-cased."""
    bases = {
        text,
        json.dumps(text)[1:-1],
        json.dumps(text, ensure_ascii=False)[1:-1],
        site.script_safe_json(text)[1:-1],
        "".join(f"\\u{ord(c):04x}" for c in text),
        html.escape(text, quote=True),
        "".join(f"&#{ord(c)};" for c in text),
        "".join(f"&#x{ord(c):x};" for c in text),
        _quote(text, plus=False),
        _quote(text, plus=True),
    }
    return frozenset(s.lower() for b in bases for s in (b, in_data_js(b)) if s)


@functools.cache
def whole_spellings(text: str) -> frozenset[str]:
    """``text`` as a whole JSON string, as a page file and as ``data.js`` would carry it."""
    quoted = {site.script_safe_json(text), json.dumps(text, ensure_ascii=False)}
    return frozenset(s.lower() for q in quoted for s in (q, site.script_safe_string(q)[1:-1]))


# A redaction token holds 12 or more random hex digits; a short hex value (b100, cafe) can sit
# inside one by chance. Each haystack is searched with the hex of every token cut out, and so
# is the needle, unless the needle itself holds a token-shaped run (it is then searched as is).
# (A run starts only where no letter stands before it: the same matches, found in linear time
# in a long run of letters, which a 10 kB value is.)
TOKEN_RUN = re.compile(r"(?<![a-z])([a-z]+_)[0-9a-f]{12,}")


@functools.lru_cache(maxsize=1 << 16)
def _scrub(text: str) -> str:
    return TOKEN_RUN.sub(r"\1", text)


@functools.lru_cache(maxsize=1 << 16)
def _holds_token(text: str) -> bool:
    return bool(TOKEN_RUN.search(text))


class Haystack:
    """One text, lower-cased, as is and with token hex cut out."""

    def __init__(self, text: str):
        self.raw = text.lower()
        self.scrubbed = _scrub(self.raw)

    def count(self, form: str) -> int:
        if _holds_token(form):
            return self.raw.count(form)
        form = _scrub(form)
        return self.scrubbed.count(form) if form else 0


def unreadable_part(field: str, value: str, sources=None) -> str | None:
    """What of ``value`` (a leaf of ``field`` of the decoded document) is searched: ``None``
    when the one rule it holds cuts it, the part a rule's mask leaves, else the whole value (a
    value that holds no rule of its field, or more than one, is searched whole)."""
    held = holding(field, value, sources)
    return RULES[held[0]].searched(value) if len(held) == 1 else value


def masked(doc, field: str = "", sources=None):
    """``doc`` with every leaf that holds a rule that cuts it cut out where it stands (a key
    replaced by a mark), from ``sources``."""
    if isinstance(doc, dict):
        keyed = field in MAP_FIELDS
        out = {}
        for i, (key, value) in enumerate(doc.items()):
            part = unreadable_part(field + "{key}", key, sources)
            name = f"{MASK}{i}" if part is None else f"{part}{MASK}{i}"
            out[name] = masked(value, field + "{}" if keyed else f"{field}.{key}", sources)
        return out
    if isinstance(doc, list):
        return [masked(v, field + "[]", sources) for v in doc]
    if isinstance(doc, str):
        part = unreadable_part(field, doc, sources)
        return MASK if part is None else part
    return doc


class Build:
    """Every file of one built directory, read byte for byte, and its decoded document;
    ``sources`` is what its bound fields must equal (``sources_of``)."""

    def __init__(self, out: Path, sources=None):
        self.sources = sources
        self.names = sorted(p.name for p in out.iterdir())
        self.text = {name: (out / name).read_bytes().decode("utf-8") for name in self.names}
        self.doc = site.read_data_js(self.text["data.js"]) if "data.js" in self.text else {}


STATIC = ("index.html", "dashboard.js", "dashboard.css")


def survivors(build: Build, reference: Build, values) -> list[tuple[str, str]]:
    """Each ``(where, value)`` where the build holds a value outside the fields that may.

    ``values`` is what ``needles`` returns: the long values and the short ones. The static
    files are product text with no data field: a value counts there only where the file holds
    it more often than the reference does. ``data.js`` is searched with every leaf that holds
    a rule that cuts it cut out, and every string leaf of the decoded document (keys included)
    is searched field by field the same way.
    """
    long_values, short_values = values
    found = []
    for name in STATIC:
        text = build.text.get(name, "")
        if text == reference.text.get(name):
            continue      # the same text as the reference holds nothing the reference does not
        hay, ref = Haystack(text), Haystack(reference.text.get(name, ""))
        for value in long_values:
            if any(hay.count(f) > ref.count(f) for f in spellings(value)):
                found.append((name, value))
        for value in short_values:
            if any(hay.count(f) > ref.count(f) for f in whole_spellings(value)):
                found.append((name, value))
    if build.text.get("data.js") != site.data_js(build.doc):
        found.append(("data.js", "(bytes that are not the document)"))
    key_words = KEY_WORDS | {key for _, key in keys(reference.doc)}
    for field, key in sorted(keys(build.doc)):
        in_ev = field == ".ev" or field.startswith((".ev.", ".ev["))
        if key not in key_words and not (in_ev and key in EV_KEYS):
            found.append(("(a key the product does not write) " + field, key))
    literal = site.script_safe_string(site.script_safe_json(
        masked(build.doc, sources=build.sources)))
    hay = Haystack(literal)
    for value in long_values:
        if any(hay.count(f) for f in spellings(value)):
            found.append(("data.js", value))
    for value in short_values:
        if any(hay.count(f) for f in whole_spellings(value)):
            found.append(("data.js", value))
    by_field: dict[str, list[str]] = {}
    for _, field, text in leaves(build.doc):
        if not isinstance(text, str):
            continue
        part = unreadable_part(field, text, build.sources)
        if part is not None:
            by_field.setdefault(field, []).append(part)
    for field, parts in by_field.items():
        hay = Haystack(MASK.join(parts))
        whole = {part.lower() for part in parts}
        for value in long_values:
            if value.lower() in whole or any(hay.count(f) for f in spellings(value)):
                found.append((field, value))
        for value in short_values:
            if value.lower() in whole:
                found.append((field, value))
    return sorted(set(found))


# ------------------------------------------------------------------ the sets


def _hostile(d: Path):
    corpus = write_corpus(d)
    return corpus["files"], ["--price-book", corpus["book"]]


def _qzx(d: Path):
    return docs_and_files(d), []


# The ev-hostile set: a hostile value in an ev leaf of each kind. Projects and tasks are
# shaped like the tokens they become, principals and the request id carry markup, quotes and
# a slash, the instants carry offsets and a fraction, and a budget is a long exact decimal.
EV_PROJECT = "hq-ev.val_0123456789abcdef"
EV_NOPLAN = "hq-ev-noplan:2026-10-09"
EV_TASK = "hq-ev-task:principal_00aa11bb22cc"
EV_DROP = "hq-ev-drop"
EV_UNPLANNED = "hq-ev-unplanned.req_00aa11bb22cc"
EV_OWNER = "hq-ev <b>\"owner\"</b> & 'o'/x"
EV_REVIEWER = "hq-ev reviewer@example; <i>"       # an address shape with no dotted domain
EV_REQUEST = "hq-ev-request <&>\"r\"/1"
EV_BUDGET = "1234567.1234567890123456789"         # a budget no float can hold
EV_ISSUED = "2026-10-01T05:45:00.5+05:45"
EV_ACCEPTED = "2026-10-21T00:00:00-11:00"
EV_STRINGS = (EV_PROJECT, EV_NOPLAN, EV_TASK, EV_DROP, EV_UNPLANNED, EV_OWNER, EV_REVIEWER,
              EV_REQUEST)


def _ev_hostile(d: Path):
    """Plans (re-planned with a drop; one not issued yet), acceptances (one of no task the
    plan holds, one of a task whose baseline states no human effort), spend of each kind
    (planned, dropped, of no plan, ambiguous, of no project, of unknown cost) and a
    request-scoped correction straddling the build's clock."""
    tasks = [{"task": EV_TASK, "budget_usd": 0.5, "planned_start": "2026-10-02",
              "planned_finish": "2026-10-20", "baseline_method": "quote",
              "human_baseline": [{"role": "r", "hours": 2, "rate_usd": 50}]},
             {"task": "hq-ev-zero", "budget_usd": 1, "human_baseline": [],
              "baseline_method": "estimate", "baseline_note": "counted elsewhere"}]
    first = {**plan(1, project=EV_PROJECT, issued_at="2026-09-30T00:00:00-11:00",
                    tasks=[*tasks, {"task": EV_DROP, "budget_usd": 2}]), "issued_by": EV_OWNER}
    second = {**plan(2, project=EV_PROJECT, issued_at=EV_ISSUED,
                     tasks=tasks, dropped=[{"task": EV_DROP, "change": "scope"}]),
              "issued_by": EV_OWNER}
    later = {**plan(project="hq-ev-later", issued_at="2026-12-01T00:00:00Z"),
             "issued_by": EV_OWNER}
    straddle = [spend(1, project=EV_PROJECT, task=EV_TASK, emitted=e, request_id=EV_REQUEST)
                for e in ("2026-10-12T00:00:00Z", "2026-11-05T00:00:00Z")]
    docs = [
        *(json.dumps(p).replace('"budget_usd": 0.5', '"budget_usd": ' + EV_BUDGET)
          for p in (first, second)),
        later,
        acc(EV_TASK, 1, EV_ACCEPTED, project=EV_PROJECT, by=EV_REVIEWER),
        acc("hq-ev-zero", 1, EV_ACCEPTED, project=EV_PROJECT, by=EV_REVIEWER),
        acc(EV_UNPLANNED, 1, "2026-10-22T00:00:00+14:00", project=EV_PROJECT, by=EV_REVIEWER),
        spend(1.5, project=EV_PROJECT, task=EV_TASK, emitted="2026-10-10T00:00:00Z"),
        spend(0.5, project=EV_PROJECT, task=EV_DROP, emitted="2026-10-11T00:00:00Z"),
        spend(None, project=EV_PROJECT, task=EV_UNPLANNED, emitted="2026-10-11T00:00:00Z"),
        spend(1, project=EV_NOPLAN, emitted="2026-10-11T00:00:00Z"),
        spend(2, project=[EV_PROJECT, "hq-ev-other"], emitted="2026-10-11T00:00:00Z"),
        spend(3, project=None, emitted="2026-10-11T00:00:00Z"),
        *straddle,
        {"alr_schema": "alr-cost/0.1", "correction_id": "hq-ev-correction",
         "request_id": EV_REQUEST, "cost_usd": 3, "reason": "rebilled",
         "occurred_at": "2026-11-06T00:00:00Z", "cost_basis": "metered"},
    ]
    return [write_lines(d / "ev-hostile.jsonl", docs)], []


def grep_sets():
    sets = [(name, lambda d, b=build: (b(d), [])) for name, build in build_sets()]
    return [*sets, ("hostile-corpus", _hostile), ("redact-grep-corpus", _qzx),
            ("ev-hostile", _ev_hostile)]


GREP_SETS = grep_sets()


def build(out: Path, paths, extra, *flags, required=()) -> Build:
    """Build with the clock pinned to ``CLOCK`` and the configured required keys to
    ``required``; the result carries its sources (``sources_of``)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(builder, "generated_at", lambda: CLOCK)
        patch.setattr(viewer_cli, "_required_tags", lambda: list(required))
        code, text = run("dashboard", "--out", out, "--include-synthetic", *flags, *extra, *paths)
    assert code == 0, text
    return Build(out, sources_of(paths, [*flags, *extra], required))


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    """REFERENCE: a redacted build of no input at all; the product's own text."""
    tmp = tmp_path_factory.mktemp("grep-reference")
    empty = tmp / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    return build(tmp / "site", [empty], [], "--redact")


def input_of(d: Path, make):
    d.mkdir(parents=True)
    paths, extra = make(d)
    book = [Path(extra[1])] if extra else []
    return paths, extra, collect(paths, (d, FIXTURES.parent), book)


@pytest.mark.parametrize("name,make", GREP_SETS, ids=[n for n, _ in GREP_SETS])
def test_no_input_value_survives_a_redacted_build_in_any_file_or_spelling(tmp_path, reference,
                                                                          name, make):
    paths, extra, collected = input_of(tmp_path / "in", make)
    values = needles(collected)
    assert values[0], "the set must give the search something to find"
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert set(red.names) == SITE_FILES
    for static in STATIC:
        assert red.text[static] == reference.text[static], static   # the input never reaches them
    assert structural(red.doc, red.sources) == []
    assert survivors(red, reference, values) == []
    plain = build(tmp_path / "plain", paths, extra)
    assert survivors(plain, reference, values), \
        "the plain build of the same input must show values, or the search proves nothing"


def test_the_hostile_corpus_is_found_in_every_category_in_a_plain_build(tmp_path, reference):
    paths, extra, collected = input_of(tmp_path / "in", _hostile)
    plain = build(tmp_path / "plain", paths, extra)
    found = {v for _, v in survivors(plain, reference, needles(collected))}
    fields = {f for f, v in collected if v in found}
    for field in ("agent_id", "session_id", "label", "request_id", "alr_id", "model", "provider",
                  "harness", "harness_version", "tag_value", "tag", "path", "task_class",
                  "correction_id", "tag_id", "alr_schema"):
        assert field in fields, field
    assert any(DIR_NAME in v for v in found) and any(v.endswith(BOOK_NAME) for v in found)
    assert structural(plain.doc, plain.sources), "a plain build must fail the structural check"


# ------------------------------------------------------------------ the planted leaks

# Four plants: an agent id the empty build holds, the same text as a readable model, the
# engine's fixed wording, and a day; then a spelling nothing else holds (the control).
PLANTS = ("bundled pricebook.json", "model-a", "withheld by --redact", "2026-10-05")
CONTROL = "hq-mask-control.json"
TIME_ID = "2026-10-06T12:00:00Z"     # an agent id that is a valid RFC 3339 time
CROSSED = "hq-agent-crossed"         # an agent id of the hostile corpus
# Agent ids shaped like a day, a schema name and an integer
DAY_ID, SCHEMA_ID, DIGITS_ID = "1999-01-02", "alr-crossed/9.9", "987654321"


def _planted(d: Path):
    paths, extra = _hostile(d)
    plant = write_lines(d / "plant.jsonl", [
        rec(request_id=f"hq-plant-{i}", agent_id=value, model="model-a",
            finished_at="2026-10-05T12:00:00Z", emitted_at="2026-10-05T12:00:01Z")
        for i, value in enumerate((*PLANTS, CONTROL, TIME_ID, DAY_ID, SCHEMA_ID, DIGITS_ID))])
    return [*paths, plant], extra


def _leak_agent(monkeypatch, value: str) -> None:
    """The redactor, broken: it writes the agent id ``value`` into ``dicts.agent`` as is."""
    real = redact.Redactor.dict_value

    def leaky(self, column, text):
        return text if column == "agent" and text == value else real(self, column, text)

    monkeypatch.setattr(redact.Redactor, "dict_value", leaky)


@pytest.mark.parametrize("value", [*PLANTS, CONTROL])
def test_a_planted_agent_id_leak_fails_both_checks(tmp_path, reference, monkeypatch, value):
    paths, extra, collected = input_of(tmp_path / "in", _planted)
    _leak_agent(monkeypatch, value)
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert value in red.doc["dicts"]["agent"]                    # the plant took effect
    assert (".dicts.agent[]", value) in structural(red.doc, red.sources)
    assert (".dicts.agent[]", value) in survivors(red, reference, needles(collected))


def test_the_planted_input_passes_both_checks_when_nothing_leaks(tmp_path, reference):
    paths, extra, collected = input_of(tmp_path / "in", _planted)
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert structural(red.doc, red.sources) == []
    assert survivors(red, reference, needles(collected)) == []
    # each planted text stands in the field that may show it, and is not found there
    assert "model-a" in red.doc["dicts"]["model"] and "2026-10-05" in red.doc["dicts"]["day"]
    assert redact.WITHHELD in {p["reason"] for p in red.doc["health"]["problems"]}
    # every bound header field holds exactly its source (the supplied book's, the pinned clock)
    shown = dict(strings(red.doc))
    assert {field: shown[field] for field in HEADER_SOURCES} == {
        field: red.sources[field] for field in HEADER_SOURCES}
    assert red.sources[".header.price_book.as_of"] == "2026-10-01"     # the corpus's own book
    assert ".header.price_book.origin" not in red.sources              # a supplied book


def _leak_document(monkeypatch, change) -> None:
    """The redactor, broken: ``change(doc)`` edits the redacted document it returns."""
    real = redact.Redactor.document

    def leaky(self, doc, bundled_origin=""):
        out = copy.deepcopy(real(self, doc, bundled_origin))
        change(out)
        return out

    monkeypatch.setattr(redact.Redactor, "document", leaky)


def _set(field: str, value):
    """A change that writes ``value`` into the field ``field`` (``.a.b``) of the document."""
    *parents, last = field[1:].split(".")

    def change(out):
        node = out
        for name in parents:
            node = node[name]
        node[last] = value

    return change


# Header plants: an input agent id written into each bound header field; and into each time
# field, an agent id shaped like a valid time (a date for the book's ``as_of``).
HEADER_PLANTS = [
    *((field, CROSSED) for field in (
        ".header.tz", ".header.engine_version", ".header.price_book.label",
        ".header.price_book.version", ".header.generated_at", ".header.price_book.as_of",
        ".header.price_book.published_at")),
    (".header.generated_at", TIME_ID), (".header.price_book.published_at", TIME_ID),
    (".header.price_book.as_of", "2026-10-05"),
]


@pytest.mark.parametrize("field,value", HEADER_PLANTS)
def test_an_agent_id_leaked_into_a_bound_header_field_fails_both_checks(tmp_path, reference,
                                                                         monkeypatch, field,
                                                                         value):
    paths, extra, collected = input_of(tmp_path / "in", _planted)
    assert ("agent_id", value) in collected and not allowed("agent_id", value)
    _leak_document(monkeypatch, _set(field, value))
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert dict(strings(red.doc))[field] == value                # the plant took effect
    assert (field, value) in structural(red.doc, red.sources)
    assert (field, value) in survivors(red, reference, needles(collected))


def _append(*names: str, value):
    def change(out):
        node = out
        for name in names[:-1]:
            node = node[name]
        node[names[-1]].append(value)
    return change


def _schema_key(value):
    def change(out):
        out["health"]["other_schemas"][value] = 1
    return change


def _unsafe_value(value):
    def change(out):
        out["health"]["unsafe_integers"][0]["value"] = value
    return change


# Five more: an input agent id appended to a field that took any value of a shape (a name
# column, the day dictionary, the header's schema names); and the two more of that class, an
# open schema name and an unsafe integer.
CROSSED_PLANTS = [
    (".dicts.model[]", CROSSED, _append("dicts", "model", value=CROSSED)),
    (".dicts.harness[]", CROSSED, _append("dicts", "harness", value=CROSSED)),
    (".dicts.outcome[]", CROSSED, _append("dicts", "outcome", value=CROSSED)),
    (".dicts.day[]", DAY_ID, _append("dicts", "day", value=DAY_ID)),
    (".header.schemas[]", SCHEMA_ID, _append("header", "schemas", value=SCHEMA_ID)),
    (".health.other_schemas{key}", SCHEMA_ID, _schema_key(SCHEMA_ID)),
    (".health.unsafe_integers[].value", DIGITS_ID, _unsafe_value(DIGITS_ID)),
]


@pytest.mark.parametrize("field,value,change", CROSSED_PLANTS,
                         ids=[f"{f}={v}" for f, v, _ in CROSSED_PLANTS])
def test_an_input_value_crossed_into_a_field_of_a_shape_fails_both_checks(tmp_path, reference,
                                                                           monkeypatch, field,
                                                                           value, change):
    paths, extra, collected = input_of(tmp_path / "in", _planted)
    assert ("agent_id", value) in collected and not allowed("agent_id", value)
    _leak_document(monkeypatch, change)
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert value in [v for _, f, v in leaves(red.doc) if f == field]     # the plant took effect
    assert (field, value) in structural(red.doc, red.sources)
    assert (field, value) in survivors(red, reference, needles(collected))


# A key the table does not know, added to the built data: its leaf has no rule.
NEW_KEYS = [
    (_set(".health.hq_new", {"note": 7}), ".health.hq_new.note", 7, (".health{key}", "hq_new")),
    # a product key word, in a place the product does not write it
    (_set(".header.price_book.agent", "agent_0123456789abcdef"), ".header.price_book.agent",
     "agent_0123456789abcdef", None),
    # a key ev does not write, in ev
    (_set(".ev.hq_new", "4.10"), ".ev.hq_new", "4.10", (".ev{key}", "hq_new")),
]


@pytest.mark.parametrize("change,path,value,key", NEW_KEYS, ids=[p for _, p, _, _ in NEW_KEYS])
def test_a_new_key_in_the_built_data_fails_naming_its_path(tmp_path, monkeypatch, change, path,
                                                           value, key):
    paths, extra, _ = input_of(tmp_path / "in", _planted)
    _leak_document(monkeypatch, change)
    red = build(tmp_path / "red", paths, extra, "--redact")
    bad = structural(red.doc, red.sources)
    assert ("(a leaf no rule covers) " + path, value) in bad
    assert key is None or key in bad


# ------------------------------------------------------------------ ev, earned value


def _ev_values(doc) -> dict[str, list]:
    """Each ev field of ``doc`` and the values its leaves hold."""
    out: dict[str, list] = {}
    for _, field, value in leaves(doc.get("ev", {}), ".ev", ".ev"):
        out.setdefault(field, []).append(value)
    return out


def test_a_hostile_value_in_an_ev_leaf_of_each_kind_passes_both_builds(tmp_path, reference):
    """The ev-hostile set: the plain build holds each planted value in its ev leaf (the plants
    took effect) and the search finds every planted string there; the redacted build holds
    every one only as a token, and passes both checks."""
    paths, extra, collected = input_of(tmp_path / "in", _ev_hostile)
    plain = build(tmp_path / "plain", paths, extra)
    shown = _ev_values(plain.doc)
    for field, value in ((".ev.plans[].project", EV_PROJECT), (".ev.no_plan[].project", EV_NOPLAN),
                         (".ev.plans[].tasks[].task", EV_TASK),
                         (".ev.plans[].ac_split.unplanned[].task", EV_DROP),
                         (".ev.plans[].unplanned_acceptances[].task", EV_UNPLANNED),
                         (".ev.plans[].issued_by", EV_OWNER),
                         (".ev.plans[].tasks[].acceptance.accepted_by", EV_REVIEWER),
                         (".ev.plans[].ac_straddling_corrections.request_ids[]", EV_REQUEST),
                         (".ev.plans[].tasks[].budget_usd", EV_BUDGET),
                         (".ev.plans[].issued_at", EV_ISSUED),
                         (".ev.plans[].tasks[].acceptance.accepted_at", EV_ACCEPTED),
                         (".ev.plans[].status", ev_mod.NOT_ISSUED),
                         (".ev.plans[].worth.tasks[].leverage", ev_mod.NO_HUMAN_EFFORT),
                         (".ev.plans[].ac_split.unplanned[].dropped.change", "scope")):
        assert value in shown.get(field, []), (field, value)
    found = {(f, v) for f, v in survivors(plain, reference, needles(collected))}
    for value in EV_STRINGS:
        assert any(f.startswith(".ev") and v == value for f, v in found), value
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert structural(red.doc, red.sources) == []
    assert survivors(red, reference, needles(collected)) == []
    text = json.dumps(red.doc["ev"])
    assert not [value for value in EV_STRINGS if json.dumps(value)[1:-1] in text]
    principals = [v for f in (".ev.plans[].issued_by", ".ev.plans[].tasks[].acceptance.accepted_by")
                  for v in _ev_values(red.doc)[f] if v is not None]
    assert principals and all(_token("principal")(v) for v in principals), principals


def _in_force(out) -> dict:
    return next(p for p in out["ev"]["plans"] if p["status"] == ev_mod.IN_FORCE)


def _ev_leak(where: str, value):
    """A change that writes the plain ``value`` into one ev leaf of the redacted document."""
    def change(out):
        entry = _in_force(out)
        if where == "issued_by":
            entry["issued_by"] = value
        elif where == "project":
            entry["project"] = value
        elif where == "task":
            entry["tasks"][0]["task"] = value
        elif where == "accepted_by":
            next(t for t in entry["tasks"] if t["acceptance"])["acceptance"]["accepted_by"] = value
        elif where == "request_ids":
            entry["ac_straddling_corrections"]["request_ids"][0] = value
        elif where == "no_plan":
            out["ev"]["no_plan"][0]["project"] = value
        elif where == "budget_usd":
            entry["tasks"][0]["budget_usd"] = value
    return change


EV_LEAKS = [
    ("issued_by", ".ev.plans[].issued_by", EV_OWNER),
    ("project", ".ev.plans[].project", EV_PROJECT),
    ("task", ".ev.plans[].tasks[].task", EV_TASK),
    ("accepted_by", ".ev.plans[].tasks[].acceptance.accepted_by", EV_REVIEWER),
    ("request_ids", ".ev.plans[].ac_straddling_corrections.request_ids[]", EV_REQUEST),
    ("no_plan", ".ev.no_plan[].project", EV_NOPLAN),
    # a principal crossed into a figure: not a decimal string, and searched
    ("budget_usd", ".ev.plans[].tasks[].budget_usd", EV_OWNER),
]


@pytest.mark.parametrize("where,field,value", EV_LEAKS, ids=[w for w, _, _ in EV_LEAKS])
def test_an_ev_value_leaked_by_the_redactor_fails_both_checks(tmp_path, reference, monkeypatch,
                                                              where, field, value):
    paths, extra, collected = input_of(tmp_path / "in", _ev_hostile)
    _leak_document(monkeypatch, _ev_leak(where, value))
    red = build(tmp_path / "red", paths, extra, "--redact")
    assert value in _ev_values(red.doc)[field]                   # the plant took effect
    assert (field, value) in structural(red.doc, red.sources)
    assert (field, value) in survivors(red, reference, needles(collected))


def test_the_product_keys_do_not_depend_on_a_redactor_a_test_has_broken(monkeypatch):
    """product_keys is cached at its first call; that call may come while a test has the
    redactor broken on purpose. It is built with the shipped redactor all the same."""
    expected = product_keys()
    product_keys.cache_clear()
    _leak_document(monkeypatch, _in_force)       # on the empty document: no plan in force
    try:
        assert product_keys() == expected
    finally:
        product_keys.cache_clear()


def test_every_ev_key_is_named_by_the_contract():
    section = CONTRACT.split("## Earned value", 1)[1].split(" ## ", 1)[0]
    assert sorted(k for k in EV_KEYS if f"`{k}`" not in section) == []
    assert {ev_mod.IN_FORCE, ev_mod.NOT_ISSUED} | EV_WORDS <= {
        w.strip('`"') for w in re.findall(r"`[^`]+`", section)}


def test_the_header_is_bound_to_what_the_build_was_asked(tmp_path, reference):
    paths, extra, collected = input_of(tmp_path / "in", _planted)
    red = build(tmp_path / "red", paths, extra, "--redact", "--tz", "utc")
    assert red.doc["header"]["tz"] == red.sources[".header.tz"] == "utc"
    assert structural(red.doc, red.sources) == []
    assert survivors(red, reference, needles(collected)) == []
    # the days are bound in the build's own zone: the input's days in UTC
    assert set(red.doc["dicts"]["day"]) <= red.sources["input days"]
    # judged against another build's header sources (local, the bundled book), each differs
    other = {**red.sources, **header_sources([])}
    assert {(f, red.sources[f]) for f in HEADER_SOURCES if red.sources[f] != other[f]} == \
        set(structural(red.doc, other)) - set(structural(red.doc, red.sources))
    assert {f for f, _ in structural(red.doc, other)} >= {
        ".header.tz", ".header.price_book.as_of", ".header.price_book.published_at",
        ".header.price_book.label", ".header.price_book.version"}
    # with no source at all, every bound field fails closed
    assert {f for f, _ in structural(red.doc)} >= {*HEADER_SOURCES, ".dicts.day[]"}


def test_a_bound_time_must_be_rfc3339_and_equal_its_source():
    when, day = Source("date-time"), Source("date")
    assert when.holds(CLOCK, CLOCK) and day.holds("2026-10-01", "2026-10-01")
    assert not when.holds(CLOCK, "2026-11-03T09:30:01-10:00") and not when.holds(CLOCK, None)
    for bad in ("2026-10-05", "2026-13-01T00:00:00Z", "2026-10-01T25:00:00Z",
                "2026-10-01T00:00:00+24:00", "2026-10-01 00:00:00Z", "2026-10-01T00:00:00"):
        assert not when.holds(bad, bad), bad                     # equal, but not RFC 3339
    for bad in ("2026-02-30", "2026-10-01T00:00:00Z", "20261001"):
        assert not day.holds(bad, bad), bad
    assert unreadable_part(".header.tz", "local", {".header.tz": "local"}) is None
    assert unreadable_part(".header.tz", "hq-agent-crossed", {".header.tz": "local"}) == \
        "hq-agent-crossed"
    assert unreadable_part(".header.tz", "local") == "local"     # no source: searched


# ------------------------------------------------------------------ the table, both ways


def _coverage(d: Path):
    """The hostile corpus and the plants with what the table's other rules need: an ambiguous
    and an empty reserved value, a plain provider and harness version, an open schema name,
    and the ev-hostile set (every leaf kind of ev); built with the bundled book."""
    paths, _ = _planted(d)
    paths += _ev_hostile(d)[0]
    more = write_lines(d / "coverage.jsonl", [
        rec(request_id="hq-cov-0", tags=["project:hq-cov-a", "project:hq-cov-b"]),
        rec(request_id="hq-cov-1", tags=["project:"]),
        rec(request_id="hq-cov-2", provider="prov-plain", harness_version="1.2.3"),
        # an open schema name (a plan is no longer one, data version 3: it is counted apart)
        {"alr_schema": "alr-hqcov/0.1", "note": "hq-cov-3"},
    ])
    return [*paths, more], []


def test_every_rule_holds_a_leaf_of_the_hostile_corpus(tmp_path, reference):
    """Two-way: the hostile corpus as its grep set builds it (its own book), and with the
    coverage lines (the bundled book, two required keys): every leaf holds exactly one rule,
    and every rule is held by a leaf."""
    held: set[str] = set()
    for name, make, required in (("own-book", _hostile, ()),
                                 ("coverage", _coverage, ("project", "hq-required-key"))):
        paths, extra, collected = input_of(tmp_path / name / "in", make)
        red = build(tmp_path / name / "red", paths, extra, "--redact", required=required)
        assert structural(red.doc, red.sources) == [], name
        assert survivors(red, reference, needles(collected)) == [], name
        held |= rules_held(red.doc, red.sources)
    assert set(RULES) - held == set()


# ------------------------------------------------------------------ the search itself


def _terms(text: str) -> set[str]:
    return set(re.findall(r"`[^`]+`", text))


def _items(sentence: str) -> set[str]:
    """The items of a contract list: ``a; b; and c`` or ``a, b, and c``; a separator inside
    parentheses is part of its item (``x (a, b)`` is one item)."""
    sep = "; " if "; " in sentence else ", "
    parts, depth, start = [], 0, 0
    for i, char in enumerate(sentence):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0 and sentence.startswith(sep, i):
            parts.append(sentence[start:i])
            start = i + len(sep)
    parts.append(sentence[start:])
    return {re.sub(r"^and ", "", part.strip()).rstrip(".") for part in parts}


def test_the_allowlist_is_the_contracts_and_the_redactors():
    # each item stands in the paragraph it names...
    for term, item in READABLE.items():
        assert term in PARAGRAPHS[item.paragraph], term
    # ...and every readable term of the contract is an item (the reverse)
    for name in ("Readable", "Not redacted"):
        assert _terms(PARAGRAPHS[name]) <= {t for k in READABLE for t in _terms(k)}, name
    # every item of the Readable list, plain words included, is the item of an entry, and each
    # entry's words stand in its item
    readable = {t: item for t, item in READABLE.items() if item.paragraph == "Readable"}
    assert _items(PARAGRAPHS["Readable"]) == {item.item for item in readable.values()}
    for term, item in readable.items():
        assert term in item.item, term
    assert not any(item.item for item in READABLE.values() if item.paragraph != "Readable")
    assert _items(PARAGRAPHS["Not redacted"]) == {
        t for t, item in READABLE.items() if item.paragraph == "Not redacted"}
    assert "the engine's fixed wording" in PARAGRAPHS["Readable"]
    # the items name rules of the table, and every rule that cuts a value out of the search
    # is named by an item: nothing is readable that the contract does not name
    named = {rule for item in READABLE.values() for rule in item.rules}
    assert named <= set(RULES)
    assert {name for name, rule in RULES.items() if rule.cuts} <= named
    # the redactor's own lists, one by one
    assert TAG_KEYS == redact.READABLE_TAG_KEYS == {
        t[1:-1] for t, item in READABLE.items() if item.item == ITEM_TAG_KEYS}
    assert {t[1:-1] for t, item in READABLE.items() if item.item == ITEM_NAMES and item.rules} \
        == set(NAME_COLUMNS) == redact.READABLE_NAME_COLUMNS
    assert NAME.pattern == redact._SAFE_NAME.pattern and f"`{NAME.pattern}`" in READABLE
    assert LOOKS_LIKE_TOKEN.pattern == redact._LOOKS_LIKE_TOKEN.pattern
    assert f"`{redact.WITHHELD}`" in READABLE and f"`<key>:{AMBIGUOUS_VALUE}`" in READABLE
    assert BUNDLED_ORIGIN.startswith("bundled ")


def test_the_schema_words_are_read_from_the_schemas():
    assert {"finished_at", "emitted_at", "started_at", "planned_start"} <= SCHEMA_TIMES
    assert {"metered", "api-equivalent"} <= SCHEMA_CLOSED["cost_basis"]
    assert {"add", "remove"} <= SCHEMA_CLOSED["action"]
    assert {"ok", "error"} <= SCHEMA_CLOSED["outcome"]
    assert "agent_id" not in SCHEMA_CLOSED and "session_id" not in SCHEMA_TIMES
    # what the allowlist takes out of the search is field-scoped
    assert allowed("cost_basis", "metered") and not allowed("agent_id", "metered")
    assert allowed("finished_at", "2026-10-05T12:00:00Z")
    assert not allowed("agent_id", "2026-10-05") and not allowed("session_id", "2026-10-05")
    assert allowed("alr_schema", "alr-x/0.1") and not allowed("agent_id", "alr-x/0.1")


def test_every_replaced_term_of_the_contract_is_covered():
    replaced = PARAGRAPHS["Replaced"]
    for term, rules in REDACTED.items():
        assert term in replaced, term
        assert rules and set(rules) <= set(RULES), term
    # every term is a field the structural check covers, a readable item, or the section name
    covered = {t for key in [*REDACTED, *READABLE] for t in _terms(key)}
    assert _terms(replaced) - covered == {"`health`"}
    # every HASHED rule is a term of the paragraph
    assert {n for n, rule in RULES.items() if rule.kind == HASHED} <= {
        n for rules in REDACTED.values() for n in rules}


# The input a few unit checks bind to: a model, an outcome, a day, a schema, an integer.
SOME_SOURCES = {**header_sources([]), "input model": frozenset({"model-a"}),
                "input outcome": frozenset({"ok"}), "input days": frozenset({"2026-10-05"}),
                "input schemas": frozenset({"alr-plan/0.1"}),
                "input unsafe": frozenset({"100000000000000000000"})}


@pytest.mark.parametrize("field,value", [
    (".dicts.agent[]", "model-a"), (".dicts.agent[]", "2026-10-05"),
    (".dicts.agent[]", "withheld by --redact"), (".dicts.agent[]", "bundled pricebook.json"),
    (".dicts.agent[]", "task_0123456789abcdef"), (".dicts.session[]", "agent_0123456789abcdef"),
    (".dicts.model[]", "model a"), (".tag_dict[]", "project:p1"), (".tag_dict[]", "team:x"),
    (".tag_dict[]", "task:(ambiguous)x"), (".reserved_dicts{}[]", "p1"),
    (".health.problems[].source", "hq.jsonl:3"), (".header.inputs[].path", "file_x"),
    (".health.unmatched_tag_events[].request_id", "alr_0123456789abcdef"),
    # a value of the right shape that the input does not hold
    (".dicts.model[]", CROSSED), (".dicts.harness[]", CROSSED), (".dicts.outcome[]", CROSSED),
    (".dicts.outcome[]", "error"), (".dicts.day[]", DAY_ID), (".header.schemas[]", SCHEMA_ID),
    (".health.other_schemas{key}", SCHEMA_ID), (".health.unsafe_integers[].value", DIGITS_ID),
    (".health.unsafe_integers[].column", "tok_hq"), (".columns.agent[]", "x"),
    (".header.redact", 1), ("{key}", "nobody"), (".reserved_dicts{key}", "team"),
    # ev: a float, an exponent or a word is not a decimal figure; a plain principal or task
    (".ev.plans[].bac", 4.1), (".ev.plans[].bac", "1e-7"), (".ev.plans[].bac", "4.10 "),
    (".ev.plans[].bac", "undefined"), (".ev.plans[].issued_by", "owner-1"),
    (".ev.plans[].tasks[].task", "agent_0123456789abcdef"), (".ev.plans[].status", "draft"),
    (".ev.as_of", CLOCK), (".ev.plans[].issued_at", "2026-10-01T00:00:00Z"),
    (".ev.plans[].ac", {}), (".ev{key}", "agent"), (".ev.plans[]{key}", "dicts"),
    (".dicts{key}", "bac"),
])
def test_the_structural_check_refuses_a_value_its_field_may_not_hold(field, value):
    assert not field_holds(field, value, SOME_SOURCES)


@pytest.mark.parametrize("field,value", [
    (".dicts.agent[]", "agent_0123456789abcdef"), (".dicts.model[]", "model-a"),
    (".dicts.model[]", "model_0123456789abcdef"), (".tag_dict[]", "effort:val_0123456789abcd"),
    (".tag_dict[]", "key_0123456789ab:"), (".tag_dict[]", "project:(ambiguous)"),
    (".tag_dict[]", "tag_0123456789abcdef"), (".reserved_dicts{}[]", ""),
    (".health.problems[].source", "file_0123456789ab:3"),
    (".health.problems[].reason", "withheld by --redact"),
    (".header.price_book.origin", f"bundled {BUNDLED}"), (".dicts.outcome[]", "ok"),
    (".dicts.day[]", "2026-10-05"), (".header.schemas[]", "alr/0.1"),
    (".health.other_schemas{key}", "alr-plan/0.1"),
    (".health.other_schemas{key}", "schema_0123456789ab"),
    (".health.unsafe_integers[].value", "100000000000000000000"),
    (".health.unsafe_integers[].column", "tok_input"), (".columns.agent[]", 3),
    (".header.redact", True), ("{key}", "dicts"), (".reserved_dicts{key}", "project"),
    # ev: a decimal figure, a ratio's word, a principal token, the clock, a null part
    (".ev.plans[].bac", "4.10"), (".ev.plans[].ev", "-0.5"), (".ev.plans[].bac", None),
    (".ev.plans[].cpi", "undefined"), (".ev.plans[].issued_by", "principal_0123456789abcdef"),
    (".ev.plans[].tasks[].task", "val_0123456789abcdef"), (".ev.as_of", EV_AS_OF),
    (".ev.plans[].ac", None), (".ev{key}", "plans"), (".ev.plans[]{key}", "bac"),
])
def test_the_structural_check_accepts_what_the_contract_shows(field, value):
    assert field_holds(field, value, SOME_SOURCES)


def test_a_readable_value_is_cut_out_only_in_its_own_field():
    s = SOME_SOURCES
    assert unreadable_part(".dicts.model[]", "model-a", s) is None
    assert unreadable_part(".dicts.model[]", "model-a") == "model-a"    # bound to no input
    assert unreadable_part(".dicts.agent[]", "model-a", s) == "model-a"
    assert unreadable_part(".dicts.day[]", "2026-10-05", s) is None
    assert unreadable_part(".dicts.day[]", DAY_ID, s) == DAY_ID
    assert unreadable_part(".dicts.agent[]", "2026-10-05", s) == "2026-10-05"
    assert unreadable_part(".health.problems[].reason", redact.WITHHELD) is None
    assert unreadable_part(".dicts.session[]", redact.WITHHELD) == redact.WITHHELD
    assert unreadable_part(".header.price_book.origin", f"bundled {BUNDLED}", s) is None
    assert unreadable_part(".header.price_book.origin", f"bundled {BUNDLED}") == \
        f"bundled {BUNDLED}"                                            # a supplied book
    assert unreadable_part(".dicts.agent[]", f"bundled {BUNDLED}", s) == f"bundled {BUNDLED}"
    assert unreadable_part(".tag_dict[]", "project:val_0123456789ab") == MASK + ":val_0123456789ab"
    assert unreadable_part(".tag_dict[]", "project:(ambiguous)") is None
    assert unreadable_part(".dicts.agent[]", "project:(ambiguous)") == "project:(ambiguous)"
    assert unreadable_part(".header.schemas[]", SCHEMA_ID) == SCHEMA_ID


def test_the_engine_words_are_the_engines():
    package = Path(redact.__file__).parents[1]
    resolve = (package / "viewer" / "resolve.py").read_text(encoding="utf-8")
    written = set(re.findall(r'(?:ignored|unmatched|ambiguous|ignored_corrections)\[[^]]+\] = '
                             r'"([^"]+)"', resolve))
    assert written == ENGINE_WORDS["reasons"]
    builder = (package / "dashboard" / "builder.py").read_text(encoding="utf-8")
    assert f'"session_events": "{ENGINE_WORDS["session_events"]}"' in builder
    redactor = (package / "dashboard" / "redact.py").read_text(encoding="utf-8")
    assert '"supplied" if self.supplied_key else "per-build"' in redactor
    assert ENGINE_WORDS["redact_key"] == {"supplied", "per-build"}
    # the columns the engine guards (GUARDED_COLUMNS): its four calls of ``_guarded``
    assert builder.count("_guarded(") == 5      # the definition and four calls
    for call in ('for key in SUPPLIED_INTEGER_FIELDS:\n            cols[key].append(_guarded(',
                 '_guarded(unsafe, record, "tok_" + key', 'column = "sh_add_" + name',
                 'column = "sh_take_" + name'):
        assert call in builder, call


def test_every_leaf_of_a_document_is_covered():
    doc = {"dicts": {"agent": ["x"]}, "nobody": {"knows": "y"}}
    assert structural(doc) == [("(a leaf no rule covers) .nobody.knows", "y"),
                               (".dicts.agent[]", "x"), (".nobody{key}", "knows"),
                               ("{key}", "nobody")]


def test_a_leaf_held_by_two_rules_fails_naming_the_leaf_and_both_rules(monkeypatch):
    """Exactly ONE rule: with a second rule on ``.dicts.agent[]`` patched into the table, a
    leaf that holds both fails, named by its field and value and by both rules; such a leaf
    is searched whole."""
    agent_leaf = "agent_0123456789abcdef"
    covering.cache_clear()
    monkeypatch.setitem(RULES, "a second agent rule",
                        Rule(HASHED, _fields(".dicts.agent[]"), hashed("agent")))
    try:
        assert holding(".dicts.agent[]", agent_leaf) == ["agent, hashed", "a second agent rule"]
        doc = {"dicts": {"agent": [agent_leaf, "x"]}}
        assert structural(doc) == [
            ("(more than one rule: agent, hashed, a second agent rule) .dicts.agent[]",
             agent_leaf),
            (".dicts.agent[]", "x")]
        assert not field_holds(".dicts.agent[]", agent_leaf)
        assert unreadable_part(".dicts.agent[]", agent_leaf) == agent_leaf
    finally:
        covering.cache_clear()
    monkeypatch.undo()
    assert structural({"dicts": {"agent": [agent_leaf]}}) == []      # one rule again: it holds


@pytest.mark.parametrize("encode", [
    lambda t: t, lambda t: t.upper(), lambda t: json.dumps(t)[1:-1],
    lambda t: "".join(f"\\u{ord(c):04X}" for c in t), lambda t: html.escape(t),
    lambda t: "".join(f"&#{ord(c)};" for c in t), lambda t: "".join(f"&#x{ord(c):x};" for c in t),
    lambda t: urllib.parse.quote(t, safe="", errors="surrogatepass"),
    lambda t: urllib.parse.quote_plus(t, safe="", errors="surrogatepass"),
    lambda t: in_data_js(t), lambda t: in_data_js(html.escape(t)),
])
@pytest.mark.parametrize("value", ["agent qzx/<b>&\"x\"", "hq" + chr(0x202E) + chr(0x2028) + "x",
                                   "hq" + chr(0) + "z" + chr(0xD800)])
def test_the_search_finds_a_value_in_each_spelling(value, encode):
    hay = Haystack("a b " + encode(value) + " c")
    assert any(hay.count(f) for f in spellings(value))
    assert not any(Haystack("a b c").count(f) for f in spellings(value))


def test_the_short_rule_matches_a_whole_json_string_only():
    for text in ('x = "ab";', 'JSON.parse("{\\"k\\":\\"ab\\"}")'):
        assert any(Haystack(text).count(f) for f in whole_spellings("ab")), text
    for text in ("tab grab", '"abc"', '"xab"'):
        assert not any(Haystack(text).count(f) for f in whole_spellings("ab")), text
    assert needles({("agent_id", "ab"), ("agent_id", "abcd")}) == ({"abcd"}, {"ab"})


def test_a_value_one_field_may_show_is_still_looked_for_under_another():
    assert needles({("harness", "claude-code"), ("agent_id", "claude-code")}) == ({"claude-code"},
                                                                                  set())
    assert needles({("harness", "claude-code")}) == (set(), set())


def test_a_short_hex_value_is_not_found_inside_a_token_but_a_token_shaped_value_is():
    hay = Haystack('"agent_0b1000000000ffff"')
    assert not hay.count("b100")
    assert hay.count("agent_0b1000000000ffff")
    assert Haystack('"b100"').count("b100")


def test_the_allowlist_lets_only_contract_names_stay():
    assert allowed("model", "claude-sonnet-5") and allowed("outcome", "ok")
    assert allowed("tag_key", "project") and not allowed("tag_key", "team")
    assert not allowed("model", "agent_0123456789abcdef")              # shaped like a token
    assert not allowed("model", "hq-agent_0123456789abcdef-x")         # holding a token run
    assert not allowed("model", "dir/x/model") and not allowed("model", "a b")
    assert not allowed("agent_id", "claude-sonnet-5")                  # not a name field
    assert not allowed("model", "m" * 65)
    assert not allowed("agent_id", redact.WITHHELD) and not allowed("agent_id", "bundled")
