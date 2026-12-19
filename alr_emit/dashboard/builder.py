"""Build the dashboard data document (see ``DATA_CONTRACT.md``).

One engine: resolution is the viewer's. Rows come from
``Corpus.current_records``; each record's verdict, tokens and per-basis
figures from ``summary.contribution`` (the same per-record reading that
``summary._add`` folds into a summary row); days from ``summary.day_of``;
tags from ``Corpus.tags``, as the tag rows ``summary.keys_for`` books them;
the reserved keys from ``resolve.reserved_tags``; the shares the by-tag and reserved-key views
move from ``summary.share_plan`` and ``summary.tag_shares``; grades from
``Corpus.latest_grade``. This module only lays those facts out as columns.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from fractions import Fraction
from importlib import metadata
from pathlib import Path
from typing import Any

from alr_emit.dashboard.redact import MIN_KEY_BYTES, Redactor
from alr_emit.display import clean
from alr_emit.paths import home_dir
from alr_emit.record import TOKEN_KEYS
from alr_emit.viewer import corpus as corpus_mod
from alr_emit.viewer import ev as ev_mod
from alr_emit.viewer import render as render_mod
from alr_emit.viewer import summary as summary_mod
from alr_emit.viewer import orgkeys
from alr_emit.viewer.pricebook import (
    SOURCE_FILE,
    PriceBook,
    bundled_price_book,
    load_price_book,
    signing_key_id,
)
from alr_emit.viewer.resolve import AMBIGUOUS as ENGINE_AMBIGUOUS
from alr_emit.viewer.resolve import RESERVED_TAG_KEYS, instant, reserved_tags
from alr_emit.viewer.summary import (
    BASES,
    UNTAGGED,
    day_of,
    generated_at,
    keys_for,
    reported_sessions,
)

DATA_VERSION = "10"

# SPEC reserved keys: a tag "key:value" is a first-class dimension. The keys, the
# split and the ambiguity rule are the engine's (``resolve.reserved_tags``).
RESERVED_KEYS = RESERVED_TAG_KEYS
# Column name of a reserved key: a prefix no other column uses, so that
# "cost_center" can never be read as one of the cost_<basis> columns.
RESERVED_PREFIX = "rk_"

# A JavaScript number holds an integer exactly only up to 2**53 - 1. An integer a record
# supplies (a token count, a turn count, a duration, a turn index) above it is emitted as this
# value and listed in health.unsafe_integers (DATA_CONTRACT.md, Unsafe integers).
MAX_SAFE_INTEGER = 2**53 - 1

# The record-supplied integer columns besides the tokens (``tok_*``): each is guarded the same way.
SUPPLIED_INTEGER_FIELDS = ("turn_index", "turns", "wall_ms")

NULL = -1        # a dictionary column: no value
AMBIGUOUS = -2   # a reserved-key column: two or more different values

# The parent_request column: the parent request's ``request`` ordinal, or one of these.
NO_PARENT = -1               # the record names no parent_request_id
PARENT_NOT_IN_DOCUMENT = -2  # it names one that no row of this document holds

# Bases in column order. None is the unstated basis.
BASIS_COLUMNS = (("metered", "metered"), ("api-equivalent", "api_equivalent"), (None, "unstated"))
assert tuple(b for b, _ in BASIS_COLUMNS) == BASES

VERDICT_KINDS = ("booked", "included", "in-parent", "for-parent", "own", "empty",
                 "in-reported-session")

# Per-row 0/1 buckets, named as the fields of summary.Contribution.
BUCKET_COLUMNS = ("included", "unknown", "no_tokens", "in_session", "unpriced",
                  "for_parent", "estimated", "est_lower")

STRING_COLUMNS = ("day", "agent", "model", "provider", "harness", "harness_version",
                  "session", "task_class", "outcome", "credential")

# The local-rate columns (DATA_CONTRACT.md, Local rates): only in a plain document built with a
# local rates file in use; never in a redacted one.
LOCAL_COLUMNS = ("local_cost", "local_lower", "local_file")


# A column is stored sparse when at most this share (1 in SPARSE_RATIO) of its
# rows differ from its most common value. A fixed, size-independent rule.
SPARSE_RATIO = 5


def encode_columns(cols: dict[str, list]) -> tuple[dict[str, list], dict[str, dict[str, Any]]]:
    """Split ``cols`` into dense columns and sparse ones (see DATA_CONTRACT.md, Encoding).

    A sparse column is ``{"default": D, "at": [row, ...], "values": [v, ...]}``:
    every row not in ``at`` holds ``D``, row ``at[j]`` holds ``values[j]``. ``D``
    is the column's most common value (ties: first seen). Lossless: the value's
    type is part of its identity, so ``0`` and ``0.0`` are never merged.
    """
    dense: dict[str, list] = {}
    sparse: dict[str, dict[str, Any]] = {}
    for name, values in cols.items():
        n = len(values)
        if not n:
            dense[name] = values
            continue
        if len(set(map(type, values))) == 1:
            # One type: equal values are identical values, so count them as they are.
            default, held = Counter(values).most_common(1)[0]
        else:
            counts = Counter((type(v).__name__, v) for v in values)
            (_, default), held = counts.most_common(1)[0]
        if (n - held) * SPARSE_RATIO > n:
            dense[name] = values
            continue
        kind = type(default)
        at = [i for i, v in enumerate(values) if not (v == default and type(v) is kind)]
        sparse[name] = {"default": default, "at": at, "values": [values[i] for i in at]}
    return dense, sparse


def nano_dollars(usd: float) -> int | float:
    """``usd`` as whole nano-dollars: the double ``usd * 1e9`` rounded half toward +infinity,
    exactly as the page rounds a cost (``Math.round``). A figure that is not finite has no
    whole number of nano-dollars and is returned as it is."""
    scaled = usd * 1e9
    if not math.isfinite(scaled):
        return scaled
    return math.floor(Fraction(scaled) + Fraction(1, 2))


def _guarded(unsafe: list[dict[str, Any]], record: dict[str, Any], column: str, value: Any,
             row: int) -> Any:
    """``value`` for ``column``, saturated and listed in ``unsafe`` if a page could not hold it."""
    if type(value) is int and abs(value) > MAX_SAFE_INTEGER:
        unsafe.append({"row": row, "column": column, "alr_id": record["alr_id"],
                       "request_id": record["request_id"], "value": str(value)})
        return MAX_SAFE_INTEGER if value > 0 else -MAX_SAFE_INTEGER
    return value


class _Dict:
    """An insertion-ordered string dictionary.

    ``""`` is no value, except in a reserved-key dictionary (``keep_empty``): there
    the engine's split decides, and it reads ``project:`` as the value ``""``.
    """

    def __init__(self, keep_empty: bool = False) -> None:
        self.values: list[str] = []
        self._index: dict[str, int] = {}
        self._keep_empty = keep_empty

    def add(self, value: Any) -> int:
        if value is None or (value == "" and not self._keep_empty):
            return NULL
        value = str(value)
        found = self._index.get(value)
        if found is None:
            found = self._index[value] = len(self.values)
            self.values.append(value)
        return found


def _engine_version() -> str:
    try:
        return metadata.version("alr-emit")
    except metadata.PackageNotFoundError:
        return "unknown"


def _hash_inputs(paths: Iterable[str | os.PathLike[str]]) -> list[dict[str, Any]]:
    out = []
    for path in corpus_mod.expand_paths(paths):
        entry: dict[str, Any] = {"path": str(path), "sha256": None, "bytes": None}
        try:
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
                    size += len(chunk)
            entry["sha256"], entry["bytes"] = digest.hexdigest(), size
        except OSError:
            pass   # the engine names it as a "cannot read" problem
        out.append(entry)
    return out


# A home directory is replaced only where it starts a path: never inside a longer
# path (with the home H, "/data" + H + "/x" is not under H).
_PATH_START = r"(?<![\w.~\\/-])"


def home_relative(text: str, home: str, *, windows: bool | None = None) -> str:
    """``text`` with each path under ``home`` written ``~`` and the rest (``~/x/records.jsonl``;
    on Windows ``~\\x\\records.jsonl``, either separator, the drive in any case).

    A path outside ``home`` and a relative path are left as they are. ``home`` empty,
    relative or a root (``/``, ``C:\\``) changes nothing. Pure: no file is looked at, so a
    Windows-shaped path is read the Windows way on any OS when ``windows`` is true
    (default: the running OS's way).
    """
    if windows is None:
        windows = os.name == "nt"
    seps = "[\\\\/]" if windows else "/"
    parts = [p for p in re.split(seps, home) if p]
    drive = windows and bool(re.match(r"[A-Za-z]:[\\/]", home))
    unc = windows and not drive and home[:2] in ("\\\\", "//")
    absolute = drive or unc or (not windows and home.startswith("/"))
    if not absolute or len(parts) < (2 if drive else 3 if unc else 1):
        return text
    lead = "" if drive else seps + "{2}" if unc else seps
    pattern = _PATH_START + lead + (seps + "+").join(re.escape(p) for p in parts)
    pattern += "(?=" + seps + "|$|:\\d)"
    return re.sub(pattern, "~", text, flags=re.IGNORECASE if windows else 0)


def _homes(env: dict[str, str] | None = None) -> list[str]:
    """Every name of the user's home a written path may start with: ``HOME`` and
    ``USERPROFILE`` (they differ under Git Bash), each also with its links resolved."""
    env = dict(os.environ) if env is None else env
    given = {env.get("HOME") or "", env.get("USERPROFILE") or "", str(home_dir(env))} - {""}
    names = set(given)
    for name in given:
        try:
            names.add(os.path.realpath(name))
        except (OSError, ValueError):
            pass
    return sorted(names, key=len, reverse=True)


def home_relative_document(document: dict[str, Any], homes: Iterable[str] | None = None, *,
                           windows: bool | None = None) -> dict[str, Any]:
    """The plain document with every file path it names under the user's home written
    ``~``-relative (``home_relative``): each input's ``path``, the price book's ``origin``,
    and each problem's ``source`` and wording. Nothing else is touched; ``document`` is
    not changed. ``alr dashboard`` writes this, so a shared page never shows the home
    directory; a redacted document needs none of it (its paths are tokens already).
    """
    homes = _homes() if homes is None else list(homes)

    def shown(text: Any) -> Any:
        if not isinstance(text, str):
            return text
        for home in homes:
            text = home_relative(text, home, windows=windows)
        return text

    header = dict(document["header"])
    header["inputs"] = [{**x, "path": shown(x["path"])} for x in header["inputs"]]
    header["price_book"] = {**header["price_book"], "origin": shown(header["price_book"]["origin"])}
    health = dict(document["health"])
    health["problems"] = [{**p, "source": shown(p["source"]), "reason": shown(p["reason"])}
                          for p in health["problems"]]
    return {**document, "header": header, "health": health}


def _credential(record: dict[str, Any]) -> str | None:
    cred = record.get("credential")
    if not isinstance(cred, dict):
        return None
    return cred.get("label") or cred.get("id")


def build_data(paths: Iterable[str | os.PathLike[str]],
               price_book: str | os.PathLike[str] | PriceBook | None = None,
               tz: str = "local", include_synthetic: bool = False,
               redact: bool = False, redact_key: bytes | None = None,
               required_tags: list[str] | None = None,
               as_of: datetime | None = None,
               project_names: dict[str, str] | None = None) -> dict[str, Any]:
    """Load ``paths`` with the viewer engine; return the data document.

    ``project_names`` (``alr_emit.project_names.load``: code -> name, display only) puts
    ``project_names`` in the document: the name of each project code ``reserved_dicts``
    holds that has one. Absent when no code has a name, and never in a redacted build.

    ``ev`` is ``viewer.ev.report(corpus, as_of)`` as it is (``alr ev --json``): earned
    value per plan as of ``as_of`` (an aware datetime; default the header's
    ``generated_at``, the one clock reading of the build).

    ``required_tags`` is the configured list; ``None`` reads it exactly as ``alr check``
    does (the viewer's own ``_required_tags``: user config, then the nearest project
    config; a config that cannot be read is a note on stderr and no list).

    ``redact`` replaces every string that could name a person, project or file with a
    keyed hash (``redact.py``); ``redact_key`` makes the tokens stable across builds
    (default: a random key per build, thrown away; a supplied key must be at least
    ``MIN_KEY_BYTES`` random bytes). Figures are the plain document's.
    """
    if redact_key is not None and not redact:
        raise ValueError("redact_key is only meaningful with redact=True")
    if tz not in ("local", "utc"):
        raise ValueError(f"tz must be 'local' or 'utc', got {tz!r}")
    paths = list(paths)
    if redact_key is not None and not redact_key:
        raise ValueError("redact_key must not be empty")
    if redact_key is not None and len(redact_key) < MIN_KEY_BYTES:
        raise ValueError(f"redact_key must be at least {MIN_KEY_BYTES} bytes, got "
                         f"{len(redact_key)}; use random bytes")
    book = price_book if isinstance(price_book, PriceBook) else load_price_book(price_book)
    corpus = corpus_mod.load(paths)
    if required_tags is None:
        # ONE source: the viewer's own read.
        from alr_emit.viewer.cli import _required_tags
        required_tags = _required_tags()
    corpus.required_tags = list(required_tags)
    records = corpus.current_records(include_synthetic=include_synthetic)
    covered = reported_sessions(corpus, records)
    # The shares the engine's by-tag and reserved-key views move, planned over the same records.
    plan = summary_mod.share_plan(corpus, records)

    n = len(records)
    dicts = {name: _Dict() for name in STRING_COLUMNS}
    reserved_dicts = {k: _Dict(keep_empty=True) for k in RESERVED_KEYS}
    tag_dict = _Dict()
    cols: dict[str, list] = {name: [] for name in STRING_COLUMNS}
    # The request column is an ordinal, not a string dictionary: "same request"
    # (distinct counts) and "child of" (parent_request, the drill's nesting) are
    # all v0 needs, and 200,000 uuids are about a fifth of the document.
    cols["request"] = []
    cols["parent_request"] = []   # filled after the rows: see below
    request_ordinal: dict[Any, int] = {}
    parent_ids: list[Any] = []
    for key in RESERVED_KEYS:
        cols[RESERVED_PREFIX + key] = []
    for key in ("finished_s", "turn_index", "turns", "wall_ms", "grade", "partial", "synthetic",
                "sub"):
        cols[key] = []
    for key in TOKEN_KEYS:
        cols["tok_" + key] = []
    for _, name in BASIS_COLUMNS:
        cols["cost_" + name] = []
        cols["bk_" + name] = []
        cols["inc_" + name] = []
    for _, name in BASIS_COLUMNS:
        cols["sh_add_" + name] = []
        cols["sh_take_" + name] = []
    cols["sh_alloc"] = []
    cols["sh_partial"] = []
    cols["sh_over"] = []
    cols["verdict"] = []
    for key in BUCKET_COLUMNS:
        cols[key] = []
    cols["est_cost"] = []
    # The local rates beside the signed book (the CLI's price book carries them): a view, shown
    # beside the estimate, never in a list-price column and never in a redacted document.
    local = getattr(book, "local_overlay", None)
    local_files = [] if redact or local is None else list(local.files)
    if local_files:
        for key in LOCAL_COLUMNS:
            cols[key] = []
    tag_offsets = [0]
    tag_values: list[int] = []
    unsafe: list[dict[str, Any]] = []

    for record in records:
        alr_id = record["alr_id"]
        cols["day"].append(dicts["day"].add(day_of(record["finished_at"], tz)))
        cols["agent"].append(dicts["agent"].add(record.get("agent_id")))
        cols["model"].append(dicts["model"].add(record.get("model")))
        cols["provider"].append(dicts["provider"].add(record.get("provider")))
        cols["harness"].append(dicts["harness"].add(record.get("harness")))
        cols["harness_version"].append(dicts["harness_version"].add(record.get("harness_version")))
        cols["session"].append(dicts["session"].add(record.get("session_id")))
        cols["request"].append(request_ordinal.setdefault(record["request_id"],
                                                          len(request_ordinal)))
        parent_ids.append(record.get("parent_request_id"))
        cols["task_class"].append(dicts["task_class"].add(record.get("task_class")))
        cols["outcome"].append(dicts["outcome"].add(record.get("outcome")))
        cols["credential"].append(dicts["credential"].add(_credential(record)))
        cols["finished_s"].append(int(instant(record["finished_at"]).timestamp()))
        for key in SUPPLIED_INTEGER_FIELDS:
            cols[key].append(_guarded(unsafe, record, key, record.get(key), len(cols[key])))
        cols["partial"].append(1 if record.get("cost_is_partial") else 0)
        cols["synthetic"].append(1 if record.get("synthetic") else 0)
        # alr turns' own verdict (render.is_sub): the page counts no turns of a sub row
        cols["sub"].append(1 if render_mod.is_sub(corpus, record) else 0)
        grade = corpus.latest_grade.get(record["request_id"])
        cols["grade"].append(grade["grade"] if grade else None)

        # The tag rows the engine books the record in (``summary.keys_for``): a reserved
        # key holding two values is the one row ``<key>:(ambiguous)``, never each value.
        # No tags is no entry; the page names that row itself.
        tags = corpus.tags.get(alr_id)
        booked = keys_for(record, "tag", tz, tags)
        if booked == [UNTAGGED] and not tags:
            booked = []
        for t in booked:
            tag_values.append(tag_dict.add(t))
        tag_offsets.append(len(tag_values))
        split = reserved_tags(tags or []).reserved
        for key in RESERVED_KEYS:
            value = split.get(key)
            cols[RESERVED_PREFIX + key].append(
                AMBIGUOUS if value is ENGINE_AMBIGUOUS else reserved_dicts[key].add(value))

        mine = summary_mod.contribution(corpus, record, book, covered)
        verdict = mine.verdict
        cols["verdict"].append(VERDICT_KINDS.index(verdict.kind))
        # The engine's own 0/1 buckets (summary.contribution): a reader sums
        # them, it never derives them from the verdict.
        for key in BUCKET_COLUMNS:
            cols[key].append(getattr(mine, key))
        cols["est_cost"].append(mine.estimate_cost)
        if local_files:
            # The engine's one reading (summary.local_rate_figure, what summary._add folds).
            figure = summary_mod.local_rate_figure(record, mine, book)
            cols["local_cost"].append(None if figure is None else figure.cost_usd)
            cols["local_lower"].append(
                1 if figure is not None and summary_mod.local_rate_is_lower_bound(record, figure)
                else 0)
            cols["local_file"].append(NULL if figure is None else next(
                i for i, f in enumerate(local_files) if f.path == figure.entry.path))

        # Tokens and per-basis figures are the engine's own per-record reading
        # (summary.contribution, which summary._add folds): an included child
        # holds 0 tokens and no booking there, and so here.
        for key in TOKEN_KEYS:
            cols["tok_" + key].append(
                _guarded(unsafe, record, "tok_" + key, mine.tokens[key], len(cols["tok_" + key])))
        for basis, name in BASIS_COLUMNS:
            figure = mine.reported.get(basis)
            cols["cost_" + name].append(None if figure is None else figure.cost_or_none)
            cols["bk_" + name].append(0 if figure is None else figure.records)
            cols["inc_" + name].append(0 if figure is None or figure.complete else 1)

        # The shares the engine moves on each tag row of this record and on its row of each
        # reserved key (summary.tag_shares, what summary._add_shares applies): added when the
        # record is a cost_in_parent child whose share counts, taken when shares come off its
        # cost. Only a tag or reserved-key row reads them; no other group and no total does (a
        # share is a breakdown). sh_alloc says the added share is an allocation, not a
        # measurement (summary.share_allocation: cost_allocation set); sh_partial says the added
        # share is a lower bound (its record is cost_is_partial), which a reserved-key row marks.
        shares = summary_mod.tag_shares(plan, record, mine)
        cols["sh_alloc"].append(
            1 if shares.added and summary_mod.share_allocation(record) is not None else 0)
        cols["sh_partial"].append(1 if shares.added and record.get("cost_is_partial") else 0)
        # sh_over says the shares taken off this row's cost exceed it by more than the tolerance:
        # the one decision (ev.shares_over, summary.shares_exceed on the unrounded sums), made
        # here so the page decides nothing and compares no amounts for this warning.
        cols["sh_over"].append(1 if shares.taken and ev_mod.shares_over(plan, record, mine) else 0)
        for basis, name in BASIS_COLUMNS:
            added = shares.added.get(basis)
            column = "sh_add_" + name
            cols[column].append(None if added is None else _guarded(
                unsafe, record, column, nano_dollars(added), len(cols[column])))
            parts = shares.taken.get(basis)
            column = "sh_take_" + name
            cols[column].append(None if parts is None else _guarded(
                unsafe, record, column, sum(nano_dollars(p) for p in parts), len(cols[column])))

    # After every row has its ordinal, so a parent that comes later is found.
    cols["parent_request"] = [
        NO_PARENT if not pid else request_ordinal.get(pid, PARENT_NOT_IN_DOCUMENT)
        for pid in parent_ids]

    health = _health(corpus, records, cols, include_synthetic, unsafe, dicts)
    dense, sparse = encode_columns(cols)
    # One clock reading: the header's generated_at, and ev's instant unless one is given.
    built_at = generated_at()
    document = {
        "data_version": DATA_VERSION,
        "header": _header(paths, book, tz, include_synthetic, redact, n, built_at, local_files),
        "rows": n,
        "dicts": {name: d.values for name, d in dicts.items()},
        "reserved_dicts": {k: d.values for k, d in reserved_dicts.items()},
        "tag_dict": tag_dict.values,
        "columns": dense,
        "sparse": sparse,
        "tags": {"offsets": tag_offsets, "values": tag_values},
        "health": health,
        # Earned value (SPEC §9.3): the engine's one report, as ``alr ev --json`` prints it.
        "ev": ev_mod.report(corpus, datetime.fromisoformat(built_at) if as_of is None else as_of),
    }
    named = {code: project_names[code] for code in document["reserved_dicts"].get("project", [])
             if project_names and isinstance(project_names.get(code), str)}
    if named and not redact:
        document["project_names"] = dict(sorted(named.items()))
    if redact:
        redactor = Redactor(redact_key, (str(p) for p in corpus_mod.expand_paths(paths)))
        document = redactor.document(document, bundled_price_book().origin)
    return document


def _local_rates_header(local_files: list) -> list[dict[str, Any]]:
    """Each local rates file in use, in the order ``local_file`` counts them: its name alone
    (never its directory, as its pricing_version names it), its SHA-256, whose file it is
    (``user`` or ``repo``), its pricing_version and how many entries it holds. Names are
    shown one-line (``display.clean``), as ``alr summary`` shows them."""
    return [{"path": clean(Path(f.path).name), "sha256": f.sha256, "source": f.origin,
             "pricing_version": clean(f.pricing_version), "entries": len(f.entries)}
            for f in local_files]


SIGNING_KEY_KINDS = ("built_in", "organization", "unsigned", "not_verified")


def _signing_key(book: PriceBook, redact: bool) -> dict[str, Any]:
    """The key that signed the book in use, as ``alr prices show`` names it: its kind (one of
    ``SIGNING_KEY_KINDS``), its id (``pricesig.key_id``: a hash of the PUBLIC key, never the key
    text) and, for an organization key, its configured name. A redacted build leaves the name
    out (a name can name an organization); the kind and the id stay, as a public key's id names
    no person, project or file."""
    key = signing_key_id(book)
    if key is None:
        return {"signing_key_kind": "unsigned" if book.source == SOURCE_FILE else "not_verified",
                "signing_key_id": None}
    signer = orgkeys.configured().by_id(key)
    if signer is None:
        return {"signing_key_kind": "built_in", "signing_key_id": key}
    named = {} if redact else {"signing_key_name": clean(signer.name)}
    return {"signing_key_kind": "organization", "signing_key_id": key, **named}


def _header(paths: list, book: PriceBook, tz: str, include_synthetic: bool,
            redact: bool, rows: int, built_at: str, local_files: list | None = None
            ) -> dict[str, Any]:
    price_book = {"version": book.version, "format": book.schema, "as_of": book.as_of,
                  "published_at": book.published_at, "origin": book.origin,
                  "models": len(book.models), "label": book.label,
                  # The exact bytes the book was read from; with the key below it names the book.
                  "sha256": book.sha256, **_signing_key(book, redact)}
    if local_files:
        # Only when a local rates file is in use: without one the header is as before.
        price_book["local_rates"] = _local_rates_header(local_files)
    return {
        "data_version": DATA_VERSION,
        "generated_at": built_at,
        "engine_version": _engine_version(),
        "inputs": _hash_inputs(paths),
        "price_book": price_book,
        "tz": tz,
        "include_synthetic": include_synthetic,
        "redact": redact,
        "rows": rows,
        "schemas": [corpus_mod.RECORD_SCHEMA, corpus_mod.GRADE_SCHEMA,
                    corpus_mod.COST_SCHEMA, corpus_mod.TAG_SCHEMA],
    }


def _fold_basis(cols, rows) -> dict[str, dict[str, Any]]:
    """Fold the engine's per-row cost columns the way ``summary._add`` folds ``Row.reported``.

    Each basis is ``cost_<basis>`` (the known dollars, null when none is known),
    ``bk_<basis>`` (bookings of that basis; a basis with none is absent) and
    ``inc_<basis>`` (1 when the engine's figure is incomplete). Bases are never
    summed. The completeness flag is the engine's own, already on the column.
    """
    out: dict[str, dict[str, Any]] = {}
    for basis, name in BASIS_COLUMNS:
        bookings = sum(cols["bk_" + name][i] for i in rows)
        if not bookings:
            continue
        known = [cols["cost_" + name][i] for i in rows if cols["cost_" + name][i] is not None]
        label = "unstated" if basis is None else basis
        out[label] = {
            "cost_usd": None if not known else round(sum(known), 10),
            "complete": not any(cols["inc_" + name][i] for i in rows),
        }
    return out


def _top_untagged_sessions(records, cols, dicts) -> list[dict[str, Any]]:
    """The sessions contributing the most untagged spend, at most ten.

    Untagged is a current row with no ``project`` value. Order is spend at
    stake (the sum of the known dollars, used only to order; the dollars
    themselves stay per basis and are never summed on the page), then the
    session id. A row that names no session is its own
    contributor, ``session`` null and ``session_index`` ``-1``.
    """
    sessions = cols["session"]
    project = cols[RESERVED_PREFIX + "project"]
    values = dicts["session"].values
    by_code: dict[int, list[int]] = {}
    for i in range(len(records)):
        if project[i] != NULL:
            continue
        by_code.setdefault(sessions[i], []).append(i)
    ranked = []
    for code, rows in by_code.items():
        money = _fold_basis(cols, rows)
        stake = sum(fig["cost_usd"] or 0.0 for fig in money.values())
        # A zero stake ties; the session id breaks it, so the order does not
        # depend on which dictionary index a session happened to get.
        name = "" if code == NULL else values[code]
        ranked.append((-stake, name, code, rows, money))
    ranked.sort()
    out = []
    for _, _, code, rows, money in ranked[:10]:
        out.append({
            "session": None if code == NULL else values[code],
            "session_index": code,
            "records": len(rows),
            "by_basis": money,
        })
    return out


def _spend_of(records, cols, predicate) -> dict[str, dict[str, Any]]:
    """Per-basis dollars of the current rows ``predicate(row)`` keeps."""
    return _fold_basis(cols, [i for i in range(len(records)) if predicate(i)])


def _required_missing(corpus, records, cols, include_synthetic) -> list[dict[str, Any]]:
    """Per configured required key that some current record lacks: the records and the dollars.

    The records are the engine's own (``Corpus.missing_required``, what ``alr check``
    lists; a key held with two values counts as carried). Dollars are the per-basis
    fold of exactly those rows, never summed across bases. Config order; a key no
    record misses is absent.
    """
    missing = corpus.missing_required(include_synthetic=include_synthetic)
    row_of = {record["alr_id"]: i for i, record in enumerate(records)}
    out = []
    # The config's list is already one entry per key (config.py); this is a no-op for it,
    # kept only for an explicit ``required_tags=`` that repeats a key.
    for key in dict.fromkeys(corpus.required_tags):
        ids = missing.get(key)
        if not ids:
            continue
        rows = [row_of[a] for a in ids]
        out.append({"key": key, "records": len(rows), "by_basis": _fold_basis(cols, rows)})
    return out


def _health(corpus, records, cols, include_synthetic, unsafe, dicts) -> dict[str, Any]:
    """Every problem the engine reports, with a count; nothing is dropped (nothing silent)."""
    left_out = 0 if include_synthetic else sum(
        1 for a in corpus.current if corpus.records[a].get("synthetic"))
    n = len(records)
    counts = {
        "records_read": len(corpus.records),
        "records_current": len(corpus.current),
        "records_superseded": len(corpus.records) - len(corpus.current),
        "synthetic_left_out": left_out,
        "grades": len(corpus.grades),
        "cost_corrections": len(corpus.corrections),
        "tag_events": len(corpus.tag_events),
        "problems": len(corpus.problems),
        "other_schema_documents": sum(corpus.other.values()),
        # plans and acceptances are documents beside the records, never problems
        "plans": len(corpus.plans),
        "acceptances": len(corpus.acceptances),
        "invalid_plans_and_acceptances": len(corpus.plan_problems),
        "ignored_supersedes_links": len(corpus.ignored_links),
        "ambiguous_cost_corrections": len(corpus.ambiguous_corrections),
        "ignored_cost_corrections": len(corpus.ignored_corrections),
        "unmatched_tag_events": len(corpus.unmatched_tags),
        "rows": n,
        "unsafe_integers": len(unsafe),
        "rows_unknown_cost": sum(cols["unknown"]),
        "rows_unpriced": sum(cols["unpriced"]),
        "rows_included_in_parent": sum(cols["included"]),
        "rows_cost_is_partial": sum(cols["partial"]),
        "rows_unstated_basis": sum(1 for b in cols["bk_unstated"] if b),
        "rows_without_project": sum(1 for b in cols[RESERVED_PREFIX + "project"] if b == NULL),
        "rows_ungraded": sum(1 for g in cols["grade"] if g is None),
        "rows_without_session": sum(1 for s in cols["session"] if s == NULL),
        **{f"rows_ambiguous_{k}": sum(1 for v in cols[RESERVED_PREFIX + k] if v == AMBIGUOUS)
           for k in RESERVED_KEYS},
    }
    # Dollars per basis for the items the Data health screen orders by spend at
    # stake. Each folds the engine's own per-row cost columns (what
    # summary.contribution reports and summary._add folds), never a sum across
    # bases. An item with no dollars (a load problem) is absent here and the
    # screen shows its count.
    spend = {
        "untagged": _spend_of(records, cols,
                              lambda i: cols[RESERVED_PREFIX + "project"][i] == NULL),
        "cost_is_partial": _spend_of(records, cols, lambda i: cols["partial"][i]),
        "unknown_cost": _spend_of(records, cols, lambda i: cols["unknown"][i]),
        "unknown_basis": _spend_of(records, cols, lambda i: cols["bk_unstated"][i]),
        "ambiguous_reserved": {
            key: _spend_of(records, cols,
                           lambda i, key=key: cols[RESERVED_PREFIX + key][i] == AMBIGUOUS)
            for key in RESERVED_KEYS
        },
    }
    return {
        "counts": counts,
        "required_tags": list(corpus.required_tags),
        "required_tags_missing": _required_missing(corpus, records, cols, include_synthetic),
        "problems": [{"source": p.source, "reason": p.reason} for p in corpus.problems],
        "other_schemas": dict(sorted(corpus.other.items())),
        "ignored_supersedes_links": [{"alr_id": a, "reason": r}
                                     for a, r in sorted(corpus.ignored_links.items())],
        "ambiguous_cost_corrections": [{"correction_id": c, "reason": r}
                                       for c, r in sorted(corpus.ambiguous_corrections.items())],
        "ignored_cost_corrections": [{"correction_id": c, "reason": r}
                                     for c, r in sorted(corpus.ignored_corrections.items())],
        "unmatched_tag_events": [
            {"tag_id": e.get("tag_id"), "request_id": e.get("request_id"),
             "alr_id": e.get("alr_id"), "tag": e.get("tag"), "action": e.get("action"),
             "reason": reason}
            for e, reason in corpus.unmatched_tags],
        "unsafe_integers": unsafe,
        "session_events": "not in the input shape yet; metering gaps are not reported",
        "spend": spend,
        "untagged_sessions": _top_untagged_sessions(records, cols, dicts),
    }
