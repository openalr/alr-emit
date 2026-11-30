"""Price books (``alr-prices/0.3``, ``0.2`` and ``0.1``) and read-time cost ESTIMATES.

Records keep the honesty rule: a cost is harness-reported or null. The
viewer may ESTIMATE a null-cost record from a price book at read time.
An estimate is always labelled as one, shown in its own column, and
never added to a reported figure.

A price book is one ``alr-prices/0.2`` JSON document::

    {
      "alr_schema": "alr-prices/0.2",
      "as_of": "2026-10-12",
      "currency": "USD",
      "unit": "per_million_tokens",
      "published_at": "2026-10-12T00:00:00Z",
      "entries": [
        {"vendor": "anthropic", "model": "claude-sonnet-5-5", "effective_from": "2026-10-12",
         "input": 2.0, "output": 10.0, "cache_read": 0.1, "cache_write": 2.5,
         "source_url": "https://...", "accessed": "2026-10-12", "verified_by": "maintainer",
         "higher_tier_above_prompt_tokens": null}
      ]
    }

Every 0.2 entry names the UTC date its price takes effect
(``effective_from``). A model may have several entries, one per price
period: the pair (``model``, ``effective_from``) is unique and every
entry of one model names the same ``vendor``. A record is priced from
the entry with the latest ``effective_from`` on or before the UTC date
of its ``finished_at``; a record that finished before a model's first
period, or whose ``finished_at`` cannot be read, gets no rate. Unknown
keys are ignored, at the top level and in entries; the 0.1 alias key
``schema`` is not accepted in 0.2.

An ``alr-prices/0.3`` book is a 0.2 book whose ``alr_schema`` is
``"alr-prices/0.3"`` (the alias key ``schema`` is not accepted either);
every 0.2 rule above holds for it unchanged. Each 0.3 entry may also
carry ``added``, ``confirmed`` and ``deprecated`` (each a date or
null), ``redirects_to`` (a model id or null; an empty one reads as
null) and ``note`` (text or null; its length is not checked here, the
book generator caps it). A missing one and an explicit null both read
as null; a non-null one of the wrong type or shape refuses the book.
They are kept on the parsed entry and never change a price.

An ``alr-prices/0.1`` book (``alr_schema`` or ``schema``) is still read:
it has one entry per model, effective from the beginning of time, so its
rates apply to any record, with or without a readable ``finished_at``.

``model`` is the exact model id a harness records. A rate that is null
is not known (or not charged by that vendor): tokens of that kind are
left unpriced and the estimate is marked as a lower bound. ``reasoning``
tokens are never priced on their own: they are already counted in
``output`` (SPEC §2.1).

``higher_tier_above_prompt_tokens`` (an extension field, on every entry:
null when the vendor has no tier) names the prompt size from which the
vendor bills a request at a higher rate; an entry without the field is
read as "tier unknown". A record
does not say how large each request's prompt was, so the estimate uses
the base rates and is marked as a lower bound for such a model.

Which book is used: ``--price-book FILE`` when given (unsigned, for
that run); otherwise the newest valid book (latest ``as_of``, then
``published_at``) among the one bundled with the package and the ones
``alr prices update`` or ``alr prices import`` stored. A stored book is
checked again when it is read: one whose ``.sig`` no longer verifies,
or any stored book with no ``.sig`` (whatever its schema), is skipped
and named. Only the files the store writes are read as stored books
(``alr-prices-YYYY-MM-DD.json``, a regular file), the same files
``alr prices reset`` removes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

from alr_emit import paths
from alr_emit.display import exception_detail
from alr_emit.viewer import orgkeys, pricesig
from alr_emit.viewer.resolve import instant, is_rfc3339

PRICES_SCHEMA = "alr-prices/0.1"
PRICES_SCHEMA_DATED = "alr-prices/0.2"
PRICES_SCHEMA_META = "alr-prices/0.3"       # 0.2 plus per-model metadata keys on each entry
DATED_SCHEMAS = (PRICES_SCHEMA_DATED, PRICES_SCHEMA_META)
# The keys a 0.3 entry may carry about its model; a missing one reads as null.
METADATA_KEYS = ("added", "confirmed", "deprecated", "redirects_to", "note")
RATE_KEYS = ("input", "output", "cache_read", "cache_write")
ENTRY_STRINGS = ("vendor", "model", "source_url", "accessed", "verified_by")
BUNDLED = "pricebook.json"
# The directory alr prices update stores price books in (default: <alr home>/prices).
ENV_PRICES_DIR = "ALR_EMIT_PRICES_DIR"
SOURCE_BUNDLED, SOURCE_STORED, SOURCE_FILE = "bundled", "stored", "file"
# Provider prefixes a gateway puts before a model id, and the book's vendor for each.
VENDOR_PREFIXES = {"x-ai": "xai", "xai": "xai", "anthropic": "anthropic"}
# Routers that put a vendor's id behind their own name (``openrouter/x-ai/...``).
GATEWAY_PREFIXES = frozenset({"openrouter"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)   # strptime takes any script's digits
# The names the store gives a book and its signature (``prices_update.stored_name``), and
# nothing else: the stored books read here, and the files ``alr prices reset`` removes.
STORED_NAME_RE = re.compile(r"alr-prices-\d{4}-\d{2}-\d{2}\.json(?:\.sig)?", re.ASCII)


class PriceBookError(ValueError):
    """A price book that cannot be used."""


@dataclass
class Estimate:
    """An estimated cost for one record."""

    cost_usd: float
    lower_bound: bool       # some tokens unpriced, or a higher tier may apply


@dataclass
class PriceBook:
    as_of: str
    published_at: str
    models: dict[str, dict[str, Any]]       # each model's newest entry
    origin: str = ""
    notes: list[str] = field(default_factory=list)
    schema: str = PRICES_SCHEMA
    # Each model's entries, oldest period first; "" is a 0.1 entry (from the beginning of time).
    periods: dict[str, list[tuple[str, dict[str, Any]]]] = field(default_factory=dict)
    # Where the book came from: SOURCE_BUNDLED, SOURCE_STORED or SOURCE_FILE (--price-book).
    source: str = ""
    # The local rates read beside this book (``local_rates.LocalRates``), or None.
    # They never change this book or its estimates: they price only metered figures.
    local_overlay: Any = None
    # The SHA-256 (hex) of the exact bytes the book was read from, or None for a book made in
    # code. It names the book (the dashboard shows it); it is never used to price.
    sha256: str | None = None

    def __post_init__(self) -> None:
        if not self.periods:
            self.periods = {m: [("", e)] for m, e in self.models.items()}

    @property
    def version(self) -> str:
        return f"{self.schema} as of {self.as_of}"

    @property
    def label(self) -> str:
        return f"estimate at public API list prices as of {self.as_of}; not a bill"

    def rates_on(self, model: str | None, day: str | None) -> dict[str, Any] | None:
        """The entry that prices ``model`` on ``day`` (a UTC ``YYYY-MM-DD``), or None.

        The model is found as ``rates_for`` finds it; then its period with
        the latest ``effective_from`` on or before ``day`` is used. Before
        the first period there is no rate. With no ``day`` (a record whose
        ``finished_at`` cannot be read) only a 0.1 entry, which has no
        start, applies.
        """
        key = self._model_key(model)
        if key is None:
            return None
        found = None
        for start, entry in self.periods[key]:
            if start == "" or (day is not None and start <= day):
                found = entry
        return found

    def rates_for(self, model: str | None) -> dict[str, Any] | None:
        """The book's newest entry for ``model``: the exact id, else its bare id.

        Gateways (OpenRouter, Hermes) record a provider-prefixed id such as
        ``x-ai/grok-4.6``. The exact id wins; otherwise the part after the
        last ``/`` is looked up, and only through a vendor check: every
        segment before it must be a known vendor (``VENDOR_PREFIXES``;
        ``x-ai/`` and ``xai/`` are xAI) or a known gateway
        (``GATEWAY_PREFIXES``), at least one must name a vendor, and the
        entry must be that vendor's. Any other prefix (``meta/...``) is not
        priced from the bare id: an estimate is never taken from another
        vendor's entry. Every period of one model names the same vendor
        (the book is refused otherwise), so the check holds for each period.
        """
        key = self._model_key(model)
        return None if key is None else self.models[key]

    def _model_key(self, model: str | None) -> str | None:
        if not model:
            return None
        if model in self.models:
            return model
        if "/" not in model:
            return None
        *prefixes, bare = model.split("/")
        vendors = set()
        for prefix in prefixes:
            prefix = prefix.lower()
            if prefix in VENDOR_PREFIXES:
                vendors.add(VENDOR_PREFIXES[prefix])
            elif prefix not in GATEWAY_PREFIXES:
                return None
        found = self.models.get(bare)
        if found is None or len(vendors) != 1 or found.get("vendor") not in vendors:
            return None
        return bare

    def estimate(self, record: dict[str, Any]) -> Estimate | None:
        """Estimate one record from its ``model``, ``tokens`` and ``finished_at``; None if no rate."""
        rates = self.rates_on(record.get("model"), pricing_day(record))
        if rates is None:
            return None
        return price_with(rates, record)


def price_with(rates: dict[str, Any], record: dict[str, Any]) -> Estimate:
    """One record's tokens priced at ``rates`` (an entry's rates), as ``estimate`` prices them."""
    tokens = record.get("tokens") or {}
    total = 0.0
    # A tier marks a lower bound; so does an entry that does not say (absent = unknown).
    lower = ("higher_tier_above_prompt_tokens" not in rates
             or bool(rates["higher_tier_above_prompt_tokens"]))
    for key in RATE_KEYS:
        count = tokens.get(key, 0) or 0
        if not count:
            continue
        rate = rates.get(key)
        if rate is None:
            lower = True
            continue
        total += count * float(rate) / 1_000_000
    models = record.get("models") or []
    if any(m != record.get("model") for m in models):
        lower = True  # tokens of other models priced at the primary model's rates
    split = record.get("claude_code_usage")
    if isinstance(split, dict) and (split.get("cache_write_1h") or 0) > 0:
        lower = True  # 1-hour cache writes bill at 2x input; the book's rate is 5-minute
    return Estimate(total, lower)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _is_date(value: Any) -> bool:
    try:
        if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
            return False
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def pricing_day(record: dict[str, Any]) -> str | None:
    """The UTC date (``YYYY-MM-DD``) of a record's ``finished_at``; None if it cannot be read."""
    try:
        return instant(record.get("finished_at")).date().isoformat()
    except ValueError:
        return None


def _with_metadata(entry: dict[str, Any], where: str) -> dict[str, Any]:
    """A 0.3 entry with its metadata keys checked, each missing or null one read as null.

    Only a non-null value is checked. Each key is checked on its own
    entry only. The rules that span a model's entries (one ``added`` on
    all of them, ``confirmed`` only on the newest) are the book
    generator's, not the reader's.
    """
    for key in ("added", "confirmed", "deprecated"):
        value = entry.get(key)
        if value is not None and not _is_date(value):
            raise PriceBookError(f"{where}: {key!r} must be a date, YYYY-MM-DD, or null")
    target = entry.get("redirects_to")
    if target is not None and not isinstance(target, str):
        raise PriceBookError(f"{where}: 'redirects_to' must be a model id or null")
    note = entry.get("note")
    if note is not None and not isinstance(note, str):
        raise PriceBookError(f"{where}: 'note' must be text or null")
    parsed = {**entry, **{key: entry.get(key) for key in METADATA_KEYS}}
    if parsed["redirects_to"] == "":        # an empty target is no redirect
        parsed["redirects_to"] = None
    return parsed


def parse_price_book(data: Any, origin: str) -> PriceBook:
    """Check an ``alr-prices/0.3``, ``0.2`` or ``0.1`` document; raises ``PriceBookError``."""
    if not isinstance(data, dict):
        raise PriceBookError(f"{origin}: not a JSON object")
    schema = data.get("alr_schema", data.get("schema"))
    if schema in DATED_SCHEMAS and "schema" in data:
        raise PriceBookError(f"{origin}: an {schema} book names its schema in "
                             "'alr_schema' only; the 'schema' key is not accepted")
    if schema not in (PRICES_SCHEMA, *DATED_SCHEMAS):
        raise PriceBookError(f"{origin}: not an {PRICES_SCHEMA_META}, {PRICES_SCHEMA_DATED} "
                             f"or {PRICES_SCHEMA} price book")
    dated = schema in DATED_SCHEMAS
    for key in ("as_of", "published_at"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise PriceBookError(f"{origin}: {key!r} is required")
    if not _is_date(data["as_of"]):
        raise PriceBookError(f"{origin}: as_of must be a date, YYYY-MM-DD")
    if not is_rfc3339(data["published_at"]):
        raise PriceBookError(f"{origin}: published_at must be an RFC 3339 date-time with an offset")
    if data.get("currency") != "USD":
        raise PriceBookError(f"{origin}: currency must be 'USD'")
    if data.get("unit") != "per_million_tokens":
        raise PriceBookError(f"{origin}: unit must be 'per_million_tokens'")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise PriceBookError(f"{origin}: 'entries' must be a list")
    periods: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for i, entry in enumerate(entries):
        where = f"{origin}: entries[{i}]"
        if not isinstance(entry, dict):
            raise PriceBookError(f"{where} must be an object")
        for key in ENTRY_STRINGS:
            if not isinstance(entry.get(key), str) or not entry[key]:
                raise PriceBookError(f"{where}: {key!r} is required")
        for key in ("input", "output"):
            if not _number(entry.get(key)):
                raise PriceBookError(f"{where}: {key!r} must be a number >= 0")
        for key in ("cache_read", "cache_write"):
            if key not in entry:
                raise PriceBookError(f"{where}: {key!r} is required (null when none)")
            if entry[key] is not None and not _number(entry[key]):
                raise PriceBookError(f"{where}: {key!r} must be a number >= 0 or null")
        tier = entry.get("higher_tier_above_prompt_tokens")
        if tier is not None and (not isinstance(tier, int) or isinstance(tier, bool) or tier < 1):
            raise PriceBookError(f"{where}: higher_tier_above_prompt_tokens must be an int >= 1")
        model = entry["model"]
        start = ""
        if dated:
            start = entry.get("effective_from")
            if not isinstance(start, str) or not start:
                raise PriceBookError(f"{where}: 'effective_from' is required")
            if not _is_date(start):
                raise PriceBookError(f"{where}: effective_from must be a date, YYYY-MM-DD")
        if schema == PRICES_SCHEMA_META:
            entry = _with_metadata(entry, f"{where}: model {model!r}")
        known = periods.setdefault(model, [])
        if known and not dated:
            raise PriceBookError(f"{where}: model {model!r} is listed twice")
        if any(s == start for s, _ in known):
            raise PriceBookError(f"{where}: model {model!r} is listed twice with "
                                 f"effective_from {start}")
        if known and known[0][1]["vendor"] != entry["vendor"]:
            raise PriceBookError(f"{where}: model {model!r} names vendor {entry['vendor']!r}; "
                                 f"its other entries name {known[0][1]['vendor']!r}")
        known.append((start, entry))
    for known in periods.values():
        known.sort(key=lambda period: period[0])
    notes = data.get("notes")
    return PriceBook(
        as_of=data["as_of"],
        published_at=data["published_at"],
        models={m: known[-1][1] for m, known in periods.items()},
        origin=origin,
        notes=[str(n) for n in notes] if isinstance(notes, list) else [],
        schema=schema,
        periods=periods,
    )


def read_price_book(text: str | bytes, origin: str) -> PriceBook:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise PriceBookError(f"{origin}: not JSON") from exc
    book = parse_price_book(data, origin)
    raw = text if isinstance(text, bytes) else text.encode("utf-8")
    book.sha256 = hashlib.sha256(raw).hexdigest()
    return book


def bundled_price_book() -> PriceBook:
    # Read as bytes, so the book's sha256 is that of the file shipped (no newline translation).
    text = resources.files("alr_emit.viewer").joinpath(BUNDLED).read_bytes()
    book = read_price_book(text, f"bundled {BUNDLED}")
    book.source = SOURCE_BUNDLED
    return book


def prices_dir() -> Path:
    """Where ``alr prices update`` stores books: ``$ALR_EMIT_PRICES_DIR``, else ``<ALR_EMIT_HOME or ~/.alr-emit>/prices``."""
    env = os.environ.get(ENV_PRICES_DIR)
    return Path(env) if env else paths.emit_home() / "prices"


class UnsignedStoredBook(PriceBookError):
    """A stored book with no ``.sig`` beside it."""


def read_stored_book(path: Path) -> PriceBook:
    """One stored book, checked as when it was stored.

    Every stored book, whatever its schema, must have a ``.sig`` beside it
    that still verifies with the built-in key (or the organization key in the
    user config, ``orgkeys``), checked before the book is
    read: an unsigned book in the prices folder is never used (``--price-book``
    is the per-run path for an unsigned one). Raises ``OSError``,
    ``pricesig.SignatureError`` or ``PriceBookError`` (``UnsignedStoredBook``
    for a missing ``.sig``), each naming the book in its ``path``.
    """
    try:
        sig_path = Path(f"{path}.sig")
        if not sig_path.exists():
            raise UnsignedStoredBook(f"{path}: a book is stored with its signature, and "
                                     f"{sig_path.name} is missing (use --price-book for an "
                                     "unsigned book)")
        body = path.read_bytes()
        orgkeys.verify_book(body, sig_path.read_bytes(), str(path))
        book = read_price_book(body, str(path))
    except (pricesig.SignatureError, PriceBookError) as exc:
        exc.path = str(path)
        raise
    book.source = SOURCE_STORED
    return book


def _is_link(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)      # Windows junctions, Python 3.12+
    return path.is_symlink() or bool(is_junction and is_junction())


def stored_price_books() -> tuple[list[PriceBook], list[str]]:
    """Valid stored books, and a note naming each stored file that is not valid or not signed.

    Only what the store writes is read: a regular file directly in the
    directory, named as ``STORED_NAME_RE`` names a book (never its
    ``.sig``). Any other file is not a stored book and is not read; an
    entry with a book's name that is a link or a directory is named and
    not read. These are the files ``alr prices reset`` removes, so after
    a reset no stored book is left to be read.
    """
    books, notes = [], []
    directory = prices_dir()
    if not directory.is_dir():
        return books, notes
    try:
        names = sorted(entry.name for entry in os.scandir(directory)
                       if STORED_NAME_RE.fullmatch(entry.name) and not entry.name.endswith(".sig"))
    except OSError as exc:
        return books, [f"stored price books not read ({exception_detail(exc)})"]
    for name in names:
        path = directory / name
        if _is_link(path) or not path.is_file():
            notes.append(f"stored price book skipped ({path}: not a regular file)")
            continue
        try:
            books.append(read_stored_book(path))
        except UnsignedStoredBook as exc:
            notes.append(f"stored price book skipped, its signature is missing "
                         f"({exception_detail(exc)})")
        except pricesig.SignatureError as exc:
            notes.append(f"stored price book skipped, its signature is not valid "
                         f"({exception_detail(exc)})")
        except (OSError, PriceBookError) as exc:
            notes.append(f"stored price book skipped ({exception_detail(exc)})")
    return books, notes


def sort_key(book: PriceBook) -> tuple:
    """Newer books sort later: by ``as_of``, then ``published_at``."""
    return (book.as_of, instant(book.published_at))


def newest(books: list[PriceBook]) -> PriceBook:
    return max(books, key=sort_key)


def load_price_book(path: str | os.PathLike[str] | None = None) -> PriceBook:
    """The named book, or the newest valid one of the bundled and stored books."""
    if path is not None:
        try:
            text = Path(path).read_bytes()
        except OSError as exc:
            raise PriceBookError(f"{path}: cannot read: {exc.strerror or exception_detail(exc)}") from exc
        book = read_price_book(text, str(path))
        book.source = SOURCE_FILE
        return book
    stored, _ = stored_price_books()
    return newest([bundled_price_book(), *stored])


def signing_key_id(book: PriceBook) -> str | None:
    """The id (``pricesig.key_id``) of the key that verifies the book in use, or None.

    The key is the built-in one, or the organization key in the user config
    (``orgkeys``).

    A bundled book is checked against the ``.sig`` shipped beside it, a
    stored book against the ``.sig`` stored beside it (a stored book with
    no ``.sig`` is never used, so it never reaches here). A ``--price-book``
    file is used unsigned: None, as is a book whose signature can no
    longer be read or does not verify.
    """
    try:
        if book.source == SOURCE_BUNDLED:
            here = resources.files("alr_emit.viewer")
            body = here.joinpath(BUNDLED).read_bytes()
            sig_file = here.joinpath(BUNDLED + ".sig").read_bytes()
        elif book.source == SOURCE_STORED:
            body = Path(book.origin).read_bytes()
            sig_file = Path(f"{book.origin}.sig").read_bytes()
        else:
            return None
        return pricesig.key_id(orgkeys.verify_book(body, sig_file, book.origin))
    except (OSError, pricesig.SignatureError):
        return None
