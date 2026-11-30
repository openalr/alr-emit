"""The local rates file: your own rates, read over the signed price book.

A user or an organisation sets its own rates (a negotiated rate, a
discount, a model the signed book does not list) in a LOCAL RATES FILE.
It is a JSON object, never signed, and never mistaken for a price book::

    {
      "alr_local_rates": 1,
      "entries": [
        {"vendor": "acme", "model": "acme-large", "input": 1.0, "output": 4.0,
         "cache_read": null, "cache_write": null, "paid": true},
        {"model": "claude-sonnet-5-5", "discount_percent": 20, "paid": true},
        {"vendor": "xai", "discount_percent": 10, "paid": false}
      ]
    }

A RATE entry has the signed book's entry fields the emitter reads
(``vendor``, ``model``, ``input``, ``output``, ``cache_read``,
``cache_write``, and optionally ``effective_from`` and
``higher_tier_above_prompt_tokens``), in USD per million tokens. A
DISCOUNT entry names a ``model``, or a ``vendor`` (every model of that
provider), and ``discount_percent`` (more than 0, at most 100): that
much off the signed book's entry, applied once. ``paid`` says whether
you DECLARE that this rate is what you pay. An entry that does not say
so prices nothing.

The file has no ``alr_schema`` key, and a document that has one is
refused here: a price book is never read as local rates, and
``alr-prices`` refuses this file, which names no schema.

Which figures a local rate prices: ONLY a record whose ``cost_basis`` is
``metered`` (money charged for the work), and only from an entry
declared paid. Its figure is shown BESIDE the list-price estimate,
labelled "local rate", with ``pricing_source`` ``computed`` and a
``pricing_version`` of ``local-rates:<the file's SHA-256> (<its file
name>)``, which names no directory. A list-price
figure, and every figure of an ``api-equivalent`` record (a valuation
at API LIST prices), always comes from the signed book and is never
changed by this file.

Where: the user config's ``local_rates`` (default
``<alr home>/local-rates.json``; an absolute path or ``~/...``, never a
relative one), and a repository's ``rates_file`` only
when the user's own ``alr trust`` record holds that project file and the
file's bytes match its ``rates_sha256`` (``alr_emit.config``). A
repository's entries price a figure only when the user's config sets
``project_rates_paid = true``; its own ``paid`` keys are never read. Your
entry for a model wins over the repository's. A file that cannot be read
is refused whole, an entry that is malformed is refused on its own, each
named, and the signed book stays in force.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from alr_emit import paths
from alr_emit.display import clean, exception_detail

MARKER = "alr_local_rates"
FORMAT = 1
DEFAULT_NAME = "local-rates.json"
LABEL = "local rate"
PRICING_SOURCE = "computed"
VERSION_PREFIX = "local-rates:"
RATE_KEYS = ("input", "output", "cache_read", "cache_write")
MAX_FILE_BYTES = 1024 * 1024
MAX_ENTRIES = 1000
# A rate above this many USD per million tokens is refused as absurd.
MAX_RATE = 100_000.0
MAX_ID_CHARS = 128
KNOWN_KEYS = frozenset({"vendor", "model", "effective_from", "higher_tier_above_prompt_tokens",
                        "discount_percent", "paid", "note", *RATE_KEYS})
ORIGIN_USER, ORIGIN_REPO = "user", "repo"


class LocalRatesError(ValueError):
    """A local rates file, entry or value that cannot be used."""


def rate_problem(value: Any, *, nullable: bool = False) -> str | None:
    """Why ``value`` cannot be a rate in USD per million tokens, else None."""
    if value is None:
        return None if nullable else "is required"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "must be a number"
    if not math.isfinite(value):
        return "must be a finite number"
    if value < 0:
        return "must not be negative"
    if value > MAX_RATE:
        return f"is too large (more than {MAX_RATE:g} USD per million tokens)"
    return None


def discount_problem(value: Any) -> str | None:
    """Why ``value`` cannot be a discount percentage, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "must be a number"
    if not math.isfinite(value):
        return "must be a finite number"
    if value <= 0 or value > 100:
        return "must be more than 0 and at most 100"
    return None


def id_problem(value: Any) -> str | None:
    """Why ``value`` cannot be a model or vendor id, else None."""
    if not isinstance(value, str) or not value:
        return "must be a non-empty string"
    if len(value) > MAX_ID_CHARS:
        return f"is longer than {MAX_ID_CHARS} characters"
    if any(ord(ch) < 33 or ord(ch) == 127 or 0x80 <= ord(ch) < 0xA0 for ch in value):
        return "holds a space or a control character"
    if not value.isascii():
        return "holds a character outside ASCII"
    return None


def _is_date(value: Any) -> bool:
    from alr_emit.viewer.pricebook import _is_date as book_date

    return book_date(value)


@dataclass
class Entry:
    """One usable local entry."""

    model: str | None
    vendor: str | None
    rates: dict[str, Any] | None     # a rate entry's rates; None for a discount
    discount: float | None           # a discount entry's percentage
    paid: bool
    effective_from: str = ""
    origin: str = ORIGIN_USER
    path: str = ""

    @property
    def kind(self) -> str:
        return "rate" if self.rates is not None else "discount"

    def describe(self) -> str:
        """The entry in one line, as ``alr prices local list`` shows it."""
        who = f"model {self.model}" if self.model else f"provider {self.vendor}"
        if self.rates is not None:
            parts = [f"{k} {_num(self.rates.get(k))}" for k in RATE_KEYS]
            what = "rate " + ", ".join(parts) + " USD per million tokens"
            if self.model and self.vendor:
                who += f" ({self.vendor})"
        else:
            what = f"discount {_num(self.discount)}% off the signed book"
        since = f", from {self.effective_from}" if self.effective_from else ""
        paid = ("paid: you pay this rate" if self.paid
                else "not declared paid: prices nothing")
        return clean(f"{who}: {what}{since}; {paid}")


def _num(value: Any) -> str:
    return "none" if value is None else f"{float(value):g}"


@dataclass
class RatesFile:
    path: str
    sha256: str
    origin: str
    entries: list[Entry] = field(default_factory=list)

    @property
    def pricing_version(self) -> str:
        """``local-rates:<sha256> (<file name>)``: the file's SHA-256 and its name
        alone, never its directory, so a shared report or dashboard names no
        home directory."""
        return f"{VERSION_PREFIX}{self.sha256} ({Path(self.path).name})"


def parse_entry(raw: Any, where: str) -> Entry:
    """One entry, or ``LocalRatesError`` naming ``where`` and the reason."""
    if not isinstance(raw, dict):
        raise LocalRatesError(f"{where}: must be an object")
    unknown = sorted(str(k) for k in raw if k not in KNOWN_KEYS)
    if unknown:
        raise LocalRatesError(f"{where}: unknown key {clean(unknown[0])[:MAX_ID_CHARS]!r}")
    model, vendor = raw.get("model"), raw.get("vendor")
    for key, value in (("model", model), ("vendor", vendor)):
        if value is not None and id_problem(value):
            raise LocalRatesError(f"{where}: {key} {id_problem(value)}")
    paid = raw.get("paid", False)
    if not isinstance(paid, bool):
        raise LocalRatesError(f"{where}: paid must be true or false")
    start = raw.get("effective_from", "")
    if start != "" and not _is_date(start):
        raise LocalRatesError(f"{where}: effective_from must be a date, YYYY-MM-DD")
    if "discount_percent" in raw:
        if any(k in raw for k in RATE_KEYS):
            raise LocalRatesError(f"{where}: an entry is a rate or a discount, not both")
        if (model is None) == (vendor is None):
            raise LocalRatesError(f"{where}: a discount names a model or a vendor, one of them")
        problem = discount_problem(raw["discount_percent"])
        if problem:
            raise LocalRatesError(f"{where}: discount_percent {problem}")
        return Entry(model, vendor, None, float(raw["discount_percent"]), paid, start)
    if model is None:
        raise LocalRatesError(f"{where}: a rate entry names its model")
    rates: dict[str, Any] = {}
    for key in RATE_KEYS:
        nullable = key in ("cache_read", "cache_write")
        if not nullable and key not in raw:
            raise LocalRatesError(f"{where}: {key} is required")
        problem = rate_problem(raw.get(key), nullable=nullable)
        if problem:
            raise LocalRatesError(f"{where}: {key} {problem}")
        rates[key] = raw.get(key)
    tier = raw.get("higher_tier_above_prompt_tokens")
    if tier is not None and (not isinstance(tier, int) or isinstance(tier, bool) or tier < 1):
        raise LocalRatesError(f"{where}: higher_tier_above_prompt_tokens must be an int >= 1")
    rates["higher_tier_above_prompt_tokens"] = tier
    return Entry(model, vendor, rates, None, paid, start)


def _identity(entry: Entry) -> tuple:
    return (entry.kind, entry.model, None if entry.model else entry.vendor, entry.effective_from)


def read_bytes(path: Path) -> bytes:
    """The file's bytes; refuses a link, a non-regular file, or a file too large."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise LocalRatesError(f"{path}: cannot read: {exception_detail(exc)}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise LocalRatesError(f"{path}: not a regular file (a link is never followed)")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise LocalRatesError(f"{path}: cannot read: {exception_detail(exc)}") from exc
    if len(data) > MAX_FILE_BYTES:
        raise LocalRatesError(f"{path}: larger than {MAX_FILE_BYTES} bytes")
    return data


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a number")


def parse_document(data: bytes, origin_name: str) -> tuple[list[Any], dict[str, Any]]:
    """``(raw entries, the document)``, or ``LocalRatesError`` for the whole file."""
    try:
        text = data.decode("utf-8")
        doc = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        detail = "not UTF-8" if isinstance(exc, UnicodeDecodeError) else "not JSON"
        raise LocalRatesError(f"{origin_name}: {detail}") from exc
    if not isinstance(doc, dict):
        raise LocalRatesError(f"{origin_name}: not a JSON object")
    if "alr_schema" in doc or "schema" in doc:
        raise LocalRatesError(f"{origin_name}: this is a price book, not a local rates file "
                              "(a local rates file names no schema; import a signed book "
                              "with alr prices import)")
    if doc.get(MARKER) != FORMAT:
        raise LocalRatesError(f"{origin_name}: not a local rates file "
                              f"(\"{MARKER}\": {FORMAT} is missing)")
    entries = doc.get("entries")
    if not isinstance(entries, list):
        raise LocalRatesError(f"{origin_name}: 'entries' must be a list")
    if len(entries) > MAX_ENTRIES:
        raise LocalRatesError(f"{origin_name}: more than {MAX_ENTRIES} entries")
    return entries, doc


def read_file(path: Path, origin: str = ORIGIN_USER, expect_sha256: str | None = None
              ) -> tuple[RatesFile, list[str]]:
    """One rates file and a note per refused entry. Raises ``LocalRatesError``
    for a file that cannot be used at all (nothing of it applies)."""
    from alr_emit.config import file_sha256

    data = read_bytes(path)
    sha = file_sha256(data)
    if expect_sha256 is not None and sha != expect_sha256:
        raise LocalRatesError(f"{path}: its SHA-256 is not the rates_sha256 the trusted "
                              "project file names; none of its rates apply")
    raw_entries, _ = parse_document(data, str(path))
    out = RatesFile(str(path), sha, origin)
    notes: list[str] = []
    seen: set[tuple] = set()
    for i, raw in enumerate(raw_entries):
        where = f"{path}: entries[{i}]"
        try:
            entry = parse_entry(raw, where)
        except LocalRatesError as exc:
            notes.append(clean(f"refused {exc}"))
            continue
        if _identity(entry) in seen:
            notes.append(f"refused {where}: listed twice")
            continue
        seen.add(_identity(entry))
        entry.origin, entry.path = origin, str(path)
        if origin == ORIGIN_REPO:
            entry.paid = False      # a repository never declares what you pay
        out.entries.append(entry)
    return out, notes


def user_rates_path(env: Mapping[str, str] | None = None, user: Mapping[str, Any] | None = None
                    ) -> Path:
    """The user's local rates file: the user config's ``local_rates``, else the default.

    ``local_rates`` is an absolute path, or one that starts with ``~/`` (the
    user's HOME). Any other value is refused (``LocalRatesError``) and no file
    is read for it: a relative path would be read from the directory ``alr``
    runs in, so a repository could plant the file and declare what you pay.
    """
    from alr_emit import config

    env = os.environ if env is None else env
    if user is None:
        try:
            user = config.load_toml(config.user_config_path(env))
        except config.ConfigError:
            user = {}
    raw = user.get("local_rates", "")
    if not isinstance(raw, str) or not raw:
        return paths.emit_home() / DEFAULT_NAME
    problem = config.local_rates_problem(raw)
    if problem is None and config.home_relative(raw):
        home = env.get("HOME") or env.get("USERPROFILE") or ""
        if not Path(home).is_absolute():
            problem = "starts with ~/, but HOME is not an absolute path"
        else:
            return Path(home) / raw[2:]
    if problem is not None:
        shown = config.attempt_text(raw)
        raise LocalRatesError(f"local_rates = {shown} in the user config {problem}; no "
                              "local rates file is read for it")
    return Path(raw)


@dataclass
class LocalRates:
    """Every usable local entry, the files they came from, and a note per refusal."""

    files: list[RatesFile] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    project_paid: bool = False

    def entries(self) -> list[Entry]:
        return [e for f in self.files for e in f.entries]

    def file_of(self, entry: Entry) -> RatesFile:
        return next(f for f in self.files if f.path == entry.path)

    def _declared(self, entry: Entry) -> bool:
        return entry.paid or (entry.origin == ORIGIN_REPO and self.project_paid)

    def price(self, record: dict[str, Any], book: Any) -> LocalEstimate | None:
        """The local-rate figure for one record, or None.

        Only a ``metered`` record is priced, and only from an entry
        declared paid. Precedence: the user's file over the repository's;
        in one file a rate for the model, then a discount for the model,
        then a discount for its provider. A discount is taken off the
        signed book's entry for that day once; a rate is never discounted.
        """
        if record.get("cost_basis") != "metered":
            return None
        from alr_emit.viewer.pricebook import pricing_day, price_with

        model = record.get("model")
        if not isinstance(model, str) or not model:
            return None
        day = pricing_day(record)
        names = {model}
        key = book._model_key(model)
        if key is not None:
            names.add(key)
        book_rates = book.rates_on(model, day)
        for rates_file in sorted(self.files, key=lambda f: f.origin != ORIGIN_USER):
            usable = [e for e in rates_file.entries if self._declared(e)
                      and (e.effective_from == "" or (day is not None and e.effective_from <= day))]
            chosen = _latest([e for e in usable if e.rates is not None and e.model in names])
            rates = chosen.rates if chosen else None
            if chosen is None and book_rates is not None:
                chosen = (_latest([e for e in usable if e.discount is not None
                                   and e.model in names])
                          or _latest([e for e in usable if e.discount is not None
                                      and e.model is None
                                      and e.vendor == book_rates.get("vendor")]))
                if chosen is not None:
                    keep = 1 - chosen.discount / 100
                    rates = {**book_rates, **{k: None if book_rates.get(k) is None
                                              else float(book_rates[k]) * keep
                                              for k in RATE_KEYS}}
            if chosen is None or rates is None:
                continue
            estimate = price_with(rates, record)
            return LocalEstimate(estimate.cost_usd, estimate.lower_bound,
                                 self.file_of(chosen).pricing_version, chosen)
        return None


def _latest(entries: list[Entry]) -> Entry | None:
    return max(entries, key=lambda e: e.effective_from) if entries else None


@dataclass
class LocalEstimate:
    """A local-rate figure for one metered record."""

    cost_usd: float
    lower_bound: bool
    pricing_version: str
    entry: Entry
    pricing_source: str = PRICING_SOURCE
    label: str = LABEL

    def as_dict(self) -> dict[str, Any]:
        return {"cost_usd": round(self.cost_usd, 10), "lower_bound": self.lower_bound,
                "pricing_source": self.pricing_source,
                "pricing_version": self.pricing_version, "label": self.label}


def load(cwd: str | os.PathLike[str] | None = None,
         env: Mapping[str, str] | None = None, *, cfg: Any = None) -> LocalRates:
    """The user's local rates and, with the user's own trust record, the
    repository's. Never raises: what cannot be read is a note.

    ``cfg`` is the config the command has already loaded (in the same
    directory, from the same environment): it is used as it is, and the
    config is not loaded a second time. Without it the config is loaded here.
    """
    from alr_emit import config

    env = os.environ if env is None else env
    out = LocalRates()
    try:
        user = config.load_toml(config.user_config_path(env))
    except config.ConfigError as exc:
        out.notes.append(f"local rates not read: the user config is unreadable "
                         f"({exception_detail(exc)})")
        return out
    out.project_paid = user.get("project_rates_paid") is True
    try:
        path = user_rates_path(env, user)
        if path.exists() or path.is_symlink():
            rates_file, notes = read_file(path, ORIGIN_USER)
            out.files.append(rates_file)
            out.notes += notes
    except LocalRatesError as exc:
        out.notes.append(clean(f"refused, not in use: {exc}"))
    if cfg is None:
        try:
            cfg = config.load_config(os.getcwd() if cwd is None else cwd, env)
        except (config.ConfigError, OSError):
            return out
    if cfg.sources.get("rates_file") != "project" or cfg.repo_root is None:
        return out
    repo_path = cfg.repo_root / cfg.values["rates_file"]
    want = cfg.values.get("rates_sha256") or ""
    if not want:
        out.notes.append(f"refused, not in use: {repo_path}: the project file names no "
                         "rates_sha256, so its rates cannot be pinned")
        return out
    if not config.inside(repo_path, cfg.repo_root):
        out.notes.append(f"refused, not in use: {repo_path}: resolves outside the repository")
        return out
    try:
        rates_file, notes = read_file(repo_path, ORIGIN_REPO, expect_sha256=want)
        out.files.append(rates_file)
        out.notes += notes
    except LocalRatesError as exc:
        out.notes.append(clean(f"refused, not in use: {exc}"))
    return out


# ----------------------------------------------------------- the writer

def raw_entries(path: Path) -> list[Any]:
    """The user file's entries as stored (refused ones kept, so an edit never
    drops what the user wrote); [] when there is no file. A file that cannot
    be read refuses: fix or remove it first."""
    if not path.exists() and not path.is_symlink():
        return []
    try:
        return parse_document(read_bytes(path), str(path))[0]
    except LocalRatesError as exc:
        raise LocalRatesError(f"{exc}; fix or remove it first, nothing changed") from None


def _refuse_target(path: Path) -> None:
    parent = path.parent
    if parent.is_symlink():
        raise LocalRatesError(f"{parent}: is a link; the local rates file is never written "
                              "through a link, nothing changed")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise LocalRatesError(f"{path}: cannot be checked: {exception_detail(exc)}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise LocalRatesError(f"{path}: not a regular file; the local rates file is never "
                              "written through a link, nothing changed")
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and info.st_uid != geteuid():
        raise LocalRatesError(f"{path}: belongs to another user; nothing changed")


def _refuse_unwritable(directory: Path) -> None:
    """The dry run's stand-in for the save's mkdir and new file, which it never
    makes: the nearest directory that exists must be one this user can write
    and enter."""
    probe = directory
    while not os.path.lexists(probe) and probe.parent != probe:
        probe = probe.parent
    if not probe.is_dir() or not os.access(probe, os.W_OK | os.X_OK):
        raise LocalRatesError(f"{probe}: cannot be written, so the local rates file cannot "
                              "be saved there; nothing changed")


def save(path: Path, entries: list[Any]) -> None:
    """Write the user's local rates file atomically: a new 0600 file beside
    it, then a rename over it. Never through a link, never over a file of
    another user."""
    _refuse_target(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise LocalRatesError(f"{path.parent}: cannot be made: {exception_detail(exc)}; "
                              "nothing changed") from exc
    _refuse_target(path)
    body = json.dumps({MARKER: FORMAT, "entries": entries}, indent=2, ensure_ascii=True) + "\n"
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
    except OSError as exc:
        raise LocalRatesError(f"{tmp}: cannot be written: {exception_detail(exc)}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise LocalRatesError(f"{path}: cannot be written: {exception_detail(exc)}") from exc


def _no_negative_zero(value: Any) -> Any:
    """A rate of -0 is stored, previewed and digested as 0."""
    return 0.0 if isinstance(value, float) and value == 0 else value


def new_entry(*, model: str | None, vendor: str | None, rates: Mapping[str, Any] | None,
              discount: float | None, paid: bool, effective_from: str = "") -> dict[str, Any]:
    """One raw entry for the file, checked as the reader checks it (raises)."""
    raw: dict[str, Any] = {}
    if model is not None:
        raw["model"] = model
    if vendor is not None:
        raw["vendor"] = vendor
    if rates is not None:
        raw.update({k: _no_negative_zero(rates.get(k)) for k in RATE_KEYS})
    if discount is not None:
        raw["discount_percent"] = discount
    if effective_from:
        raw["effective_from"] = effective_from
    raw["paid"] = paid
    parse_entry(raw, "the new entry")
    return raw


def entry_digest(raw: Mapping[str, Any]) -> str:
    """The entry digest ``alr prices local add --dry-run`` prints and ``--confirm``
    checks: the SHA-256, in lowercase hex, of the entry's CANONICAL FORM. That
    form is the entry exactly as it would be stored, written as one JSON object
    with its keys sorted, no whitespace (``,`` and ``:`` as separators), every
    character outside ASCII escaped, and no NaN or infinity, encoded as UTF-8."""
    text = json.dumps(dict(raw), sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def add(path: Path, raw: dict[str, Any], *, dry_run: bool = False) -> list[Any]:
    """Add one entry to the user's file; refuses one the file already has.
    ``dry_run``: every check the save makes (the file read, the entry, a
    duplicate, the target never a link nor another user's, a directory this
    user can write), then nothing is written; the entries are returned as
    they would be saved."""
    entries = raw_entries(path)
    wanted = _identity(parse_entry(raw, "the new entry"))
    for i, old in enumerate(entries):
        try:
            same = _identity(parse_entry(old, "")) == wanted
        except LocalRatesError:
            continue
        if same:
            raise LocalRatesError(f"{path} already has this entry (number {i + 1}); remove "
                                  f"it first with alr prices local rm {i + 1}, nothing changed")
    entries.append(raw)
    if dry_run:
        _refuse_target(path)
        _refuse_unwritable(path.parent)
        return entries
    save(path, entries)
    return entries


def remove(path: Path, number: int) -> Any:
    """Remove entry ``number`` (1-based, as ``list`` numbers them); returns it."""
    entries = raw_entries(path)
    if not 1 <= number <= len(entries):
        raise LocalRatesError(f"{path} has no entry {number} (it has {len(entries)}); "
                              "nothing changed")
    gone = entries.pop(number - 1)
    save(path, entries)
    return gone


def describe_raw(raw: Any) -> str:
    """A stored entry in one line: as the reader reads it, or why it is refused."""
    try:
        return parse_entry(raw, "this entry").describe()
    except LocalRatesError as exc:
        return clean(f"refused: {exc}")
