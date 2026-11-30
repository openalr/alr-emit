"""Turn a period of resolved records into a balanced journal.

Every figure comes from the viewer's own resolution (``Corpus``):
supersession (SPEC §4.1), cost corrections (SPEC §3.2.1) and parent
inclusion (SPEC §4) are done there, and this module only reads the
bookings it leaves on each current record. It does not resolve anything
itself.

Amounts are ``Decimal`` from the moment a figure is read; a float never
takes part in arithmetic.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

from alr_emit.display import clean
from alr_emit.reserved import RESERVED_TAG_KEYS
from alr_emit.viewer.corpus import Corpus
from alr_emit.viewer.glmap import GLMap
from alr_emit.viewer.resolve import reserved_tags
from alr_emit.viewer.summary import day_of

# The journal's dimension columns: four of the reserved keys, in column order.
# ``work_type`` is reserved but is not a ledger dimension: no column, no GL-map
# line, and two values of it never make a record ambiguous here.
RESERVED_KEYS = ("project", "task", "cost_center", "client")
assert set(RESERVED_KEYS) <= set(RESERVED_TAG_KEYS)
# The QuickBooks Online journal-entry CSV import columns this profile writes
# are the six the README's "QuickBooks Online" section cites and says how far
# they are verified. No other column is written because none other is cited.
QBO_COLUMNS = ("Journal No.", "Journal Date", "Account Name", "Journal/Description", "Debits",
               "Credits", "Name")
# A cell a spreadsheet may run as a formula: the same set as the dashboard's
# CSV rule (dashboard.js, FORMULA_START), "|" included. It begins with a tab, a carriage
# return or a line feed, or its first character after any leading white space
# (JavaScript's \s: the space, tab, line breaks, NBSP, U+1680, U+2000-U+200A,
# U+2028, U+2029, U+202F, U+205F, U+3000 and U+FEFF) is = + - @ |, or one of
# the full-width forms of = + - @ (U+FF1D U+FF0B U+FF0D U+FF20).
# Every character past ASCII is built from its code point (no raw invisible character).
_JS_SPACE = "\t\n\v\f\r " + "".join(map(chr, (0x00A0, 0x1680))) + chr(0x2000) + "-" + chr(0x200A) \
    + "".join(map(chr, (0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF)))
_FULL_WIDTH = "".join(map(chr, (0xFF1D, 0xFF0B, 0xFF0D, 0xFF20)))
FORMULA_START = re.compile(f"(?:[\t\r\n]|[{_JS_SPACE}]*[=+\\-@|{_FULL_WIDTH}])")
PROFILES = ("generic", "qbo")
GENERIC_COLUMNS = ("date", "entry_ref", "account", "project", "task", "cost_center",
                   "client", "provider", "dimension", "debit", "credit", "memo")
QBO_JOURNAL_NO_MAX = 21     # the API's DocNumber limit, applied to the import by inference
# QuickBooks Online imports fewer than 1,000 rows per file. Whether the header row
# counts is not stated, so it is assumed to: 998 data rows plus the header is 999 lines.
QBO_MAX_ROWS = 998
DATE_FORMATS = {"YYYY-MM-DD": "%Y-%m-%d", "MM/DD/YYYY": "%m/%d/%Y", "DD/MM/YYYY": "%d/%m/%Y"}
DELIMITERS = {"comma": ",", "semicolon": ";"}
PRECISION = 60
CENT = Decimal("0.01")


class JournalError(Exception):
    """A journal that cannot be built; nothing is written."""


@dataclass(frozen=True)
class Layout:
    """How a journal file is spelled: the date format and the cell separator.

    The defaults are ISO dates and a comma; they change how the file is
    written, never an amount, an account or the entry reference.
    """

    date_format: str = "YYYY-MM-DD"
    delimiter: str = "comma"

    def __post_init__(self) -> None:
        if self.date_format not in DATE_FORMATS:
            raise JournalError(f"unknown date format {self.date_format!r}; one of "
                               + ", ".join(DATE_FORMATS))
        if self.delimiter not in DELIMITERS:
            raise JournalError(f"unknown delimiter {self.delimiter!r}; one of "
                               + ", ".join(DELIMITERS))

    def day(self, when: date) -> str:
        return when.strftime(DATE_FORMATS[self.date_format])

    def writer(self, buffer: io.StringIO):
        return csv.writer(buffer, lineterminator="\n", delimiter=DELIMITERS[self.delimiter])


DEFAULT_LAYOUT = Layout()


def parse_period(text: str) -> tuple[date, date]:
    """``START..END`` as two ISO dates, both days included."""
    parts = text.split("..")
    if len(parts) != 2 or not all(parts):
        raise JournalError(f"period must be START..END with ISO dates (YYYY-MM-DD..YYYY-MM-DD), "
                           f"got {text!r}")
    try:
        start, end = (date.fromisoformat(p) for p in parts)
    except ValueError:
        raise JournalError(f"period must be START..END with ISO dates (YYYY-MM-DD..YYYY-MM-DD), "
                           f"got {text!r}") from None
    if end < start:
        raise JournalError(f"period ends before it starts: {text!r}")
    return start, end


def to_decimal(value: Any) -> Decimal:
    """A figure as an exact ``Decimal``, always read through its text.

    A float is read through its shortest text (``0.005`` is exactly
    ``0.005``), never through its binary value (``Decimal(0.005)`` is a
    little over half a cent, and would round the other way).
    """
    if isinstance(value, bool):
        raise TypeError(f"not an amount: {value!r}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, float, str)):
        result = Decimal(str(value))
    else:
        raise TypeError(f"not an amount: {value!r}")
    if not result.is_finite():
        raise ValueError(f"not a finite amount: {value!r}")
    return result


@dataclass
class Line:
    account: str
    dims: dict[str, str]
    amount: Decimal                 # signed: debit positive, credit negative
    memo: str = ""


AMBIGUOUS_LABEL = "(ambiguous)"
LISTED_IDS = 20


@dataclass
class Report:
    """What the export did not post, or posted with a caveat. Nothing is dropped silently."""

    api_equivalent: Decimal = Decimal(0)
    api_equivalent_ids: set = field(default_factory=set)
    unstated: Decimal = Decimal(0)
    unstated_ids: set = field(default_factory=set)
    unknown_ids: set = field(default_factory=set)
    partial_ids: set = field(default_factory=set)
    ambiguous_ids: set = field(default_factory=set)
    unmapped_ids: set = field(default_factory=set)
    late_corrections: list = field(default_factory=list)   # (correction id, text)
    unreadable: int = 0             # lines or records of the files that could not be used


@dataclass
class Journal:
    entry_ref: str
    entry_date: date
    start: date
    end: date
    map_version: str
    lines: list[Line] = field(default_factory=list)
    posted: Decimal = Decimal(0)
    rounding: Decimal = Decimal(0)
    records: int = 0
    report: Report = field(default_factory=Report)
    default_account: str = ""
    ambiguous_account: str = ""
    rounding_account: str = ""
    marks: tuple = ()               # the map's A/P and A/R account marks
    label: str = ""                 # the text every memo of this journal starts with

    @property
    def qbo_ref(self) -> str:
        """``ALR-<12 hex>``: the entry reference's own digest, short enough for a Journal No."""
        return "ALR-" + self.entry_ref[-12:]


def cents(amount: Decimal) -> Decimal:
    """Round to whole cents, half to even. Applied once to each journal line."""
    return amount.quantize(CENT, rounding=ROUND_HALF_EVEN)


def _match(record: dict[str, Any], split: dict[str, list[str]], gl_map: GLMap):
    for line in gl_map.lines:
        if line.key == "provider":
            if record.get("provider") == line.value:
                return line
        elif line.value in split.get(line.key, []):
            return line
    return None


def _fingerprint(record: dict[str, Any], day: str, corpus: Corpus) -> str:
    """One record's contribution to the record-set hash (see the README)."""
    alr_id = record["alr_id"]
    bookings = sorted(
        ([b.basis, None if b.cost_usd is None else _fmt(to_decimal(b.cost_usd)), b.correction_id]
         for b in corpus.bookings.get(alr_id, [])), key=lambda item: json.dumps(item))
    return json.dumps([alr_id, day, bookings, bool(record.get("cost_is_partial")),
                       sorted(corpus.tags.get(alr_id, [])), record.get("provider") or ""],
                      separators=(",", ":"), ensure_ascii=True)


def entry_reference(start: date, end: date, map_version: str, prints: list[str]) -> str:
    """``ALR-<start>-<end>-<12 hex>``: stable for a period, a map version and a record set."""
    set_hash = hashlib.sha256("\n".join(sorted(prints)).encode("utf-8")).hexdigest()
    digest = hashlib.sha256(
        f"{start.isoformat()}|{end.isoformat()}|{map_version}|{set_hash}".encode()).hexdigest()
    return f"ALR-{start:%Y%m%d}-{end:%Y%m%d}-{digest[:12]}"


def _figure(basis: str | None, cost: Any) -> str:
    return f"{basis or 'unstated'} " + ("unknown" if cost is None else _fmt(to_decimal(cost)))


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


@dataclass
class _Group:
    amount: Decimal = Decimal(0)
    ids: set = field(default_factory=set)
    partial: set = field(default_factory=set)


def build_journal(corpus: Corpus, gl_map: GLMap, start: date, end: date, tz: str) -> Journal:
    groups: dict[tuple, _Group] = {}
    report = Report(unreadable=len(corpus.problems))
    posted_ids: set = set()
    prints: list[str] = []
    corrections = {str(c.get("correction_id")): c for c in corpus.corrections}
    with localcontext() as ctx:
        ctx.prec = PRECISION
        for record in corpus.current_records(include_synthetic=False):
            day = date.fromisoformat(day_of(record["finished_at"], tz))
            if not start <= day <= end:
                continue
            alr_id = record["alr_id"]
            prints.append(_fingerprint(record, day.isoformat(), corpus))
            reserved = reserved_tags(corpus.tags.get(alr_id, []))
            split = reserved.values
            ambiguous = any(k in RESERVED_KEYS for k in reserved.ambiguous)
            hit = None if ambiguous else _match(record, split, gl_map)
            if ambiguous:
                account, reason, dimension = gl_map.ambiguous_account, "ambiguous", ""
            elif hit:
                account, reason, dimension = hit.account, "mapped", hit.dimension
            else:
                account, reason, dimension = gl_map.default_account, "default", ""
            dims = tuple((k, AMBIGUOUS_LABEL if len(split.get(k, [])) > 1 else
                          (split[k][0] if k in split else "")) for k in RESERVED_KEYS) + (
                ("provider", record.get("provider") or ""), ("dimension", dimension))
            for booking in corpus.bookings.get(alr_id, []):
                if booking.correction_id is not None:
                    when = day_of(corrections[booking.correction_id]["occurred_at"], tz)
                    if date.fromisoformat(when) > end:
                        report.late_corrections.append((booking.correction_id, (
                            f"{booking.correction_id}  record {alr_id}  "
                            f"{_figure(record.get('cost_basis'), record.get('cost_usd'))} -> "
                            f"{_figure(booking.basis, booking.cost_usd)} USD")))
                if booking.cost_usd is None:
                    report.unknown_ids.add(alr_id)
                    continue
                cost = to_decimal(booking.cost_usd)
                if booking.basis == "api-equivalent":
                    report.api_equivalent += cost
                    report.api_equivalent_ids.add(alr_id)
                elif booking.basis != "metered":
                    report.unstated += cost
                    report.unstated_ids.add(alr_id)
                else:
                    group = groups.setdefault((account, reason, dims), _Group())
                    group.amount += cost
                    group.ids.add(alr_id)
                    posted_ids.add(alr_id)
                    if booking.correction_id is None and record.get("cost_is_partial"):
                        group.partial.add(alr_id)
                        report.partial_ids.add(alr_id)
                    if reason == "ambiguous":
                        report.ambiguous_ids.add(alr_id)
                    elif reason == "default":
                        report.unmapped_ids.add(alr_id)
        journal = Journal(entry_ref=entry_reference(start, end, gl_map.version, prints), entry_date=end,
                          start=start, end=end, map_version=gl_map.version,
                          records=len(posted_ids), report=report,
                          default_account=gl_map.default_account,
                          ambiguous_account=gl_map.ambiguous_account,
                          rounding_account=gl_map.rounding_account, marks=gl_map.marks)
        label = f"ALR {start.isoformat()}..{end.isoformat()} map {gl_map.version}"
        journal.label = label
        total = Decimal(0)
        lines_total = Decimal(0)
        for (account, reason, dims), group in sorted(groups.items()):
            total += group.amount
            amount = cents(group.amount)
            if not amount:
                continue            # under half a cent: it stays in the rounding remainder
            memo = f"{label}: {_plural(len(group.ids), 'record')}"
            if group.partial:
                memo += f"; PARTIAL cost on {len(group.partial)} of {len(group.ids)} records"
            if reason == "default":
                memo += "; no map line, default account"
            elif reason == "ambiguous":
                memo += "; ambiguous reserved key, not split"
            journal.lines.append(Line(account, dict(dims), amount, memo))
            lines_total += amount
        posted = cents(total)
        # The entry is built whenever the exact total rounds to a cent or more,
        # even when every line rounds to 0.00 (then the rounding line carries it
        # all). An exact total that itself rounds to 0.00 posts nothing, even
        # when lines survive (figures of both signs): there is no offset to write.
        if not posted:
            journal.lines.clear()
        else:
            remainder = posted - lines_total
            if remainder:
                journal.lines.append(Line(
                    gl_map.rounding_account, {}, remainder,
                    f"{label}: rounding remainder (cents, half to even, once per line)"))
            memo = f"{label}: offset"
            if report.api_equivalent_ids:
                memo += (f"; api-equivalent value not posted (memo): {_fmt(report.api_equivalent)}"
                         f" USD over {_plural(len(report.api_equivalent_ids), 'record')}")
            journal.lines.append(Line(gl_map.offset_account, {}, -posted, memo))
            journal.posted = posted
            journal.rounding = remainder
            if sum((line.amount for line in journal.lines), Decimal(0)) != 0:
                raise JournalError("the journal does not balance; nothing was written")
    return journal


def _listed(ids: set) -> str:
    ordered = sorted(ids)
    text = ", ".join(ordered[:LISTED_IDS])
    return text + (f" (+{len(ordered) - LISTED_IDS} more)" if len(ordered) > LISTED_IDS else "")


def report_lines(journal: Journal) -> list[str]:
    """The export's report: what posted, and every caveat, with the record ids."""
    r = journal.report
    head = (f"entry {journal.entry_ref}: {len(journal.lines)} lines, "
            f"{_cents_text(journal.posted)} posted "
            f"from {_plural(journal.records, 'record')} (map {journal.map_version}, "
            f"{journal.start.isoformat()}..{journal.end.isoformat()})")
    out = [head]

    def add(text: str, ids: set) -> None:
        if ids:
            out.append(text)
            out.append(f"  {_listed(ids)}")

    add(f"api-equivalent value not posted (memo): {_fmt(r.api_equivalent)} USD over "
        f"{_plural(len(r.api_equivalent_ids), 'record')}", r.api_equivalent_ids)
    add(f"unstated basis, not posted: {_plural(len(r.unstated_ids), 'record')}, "
        f"{_fmt(r.unstated)} USD", r.unstated_ids)
    add(f"unknown cost, not posted: {_plural(len(r.unknown_ids), 'record')}", r.unknown_ids)
    add(f"partial cost flagged: {_plural(len(r.partial_ids), 'record')}", r.partial_ids)
    add(f"ambiguous reserved key, posted to {journal.ambiguous_account!r}: "
        f"{_plural(len(r.ambiguous_ids), 'record')}", r.ambiguous_ids)
    add(f"no map line, posted to default account {journal.default_account!r}: "
        f"{_plural(len(r.unmapped_ids), 'record')}", r.unmapped_ids)
    if r.late_corrections:
        out.append(f"correction after the period: {len(r.late_corrections)} (an adjusting entry "
                   "in the open period is not generated here)")
        out.extend("  " + text for _, text in sorted(r.late_corrections)[:LISTED_IDS])
        if len(r.late_corrections) > LISTED_IDS:
            out.append(f"  (+{len(r.late_corrections) - LISTED_IDS} more)")
    if journal.rounding:
        out.append(f"rounding remainder posted to {journal.rounding_account!r}: "
                   f"{_fmt(abs(journal.rounding))} USD")
    if r.unreadable:            # the line alr summary prints (render.problem_footer)
        out.append(f"{r.unreadable} lines or records could not be used; "
                   "'alr check' lists them.")
    return out


def _fmt(amount: Decimal) -> str:
    """A figure as plain digits with no trailing zeros (memo and report text)."""
    return format(amount.normalize() if amount else Decimal(0), "f")


def _cents_text(amount: Decimal) -> str:
    """A whole-cent amount as plain digits with two places."""
    return format(amount.quantize(CENT), "f")


def _safe(text: str) -> str:
    """A text cell a spreadsheet will not run as a formula."""
    return "'" + text if FORMULA_START.match(text) else text


def _debit_credit(line: Line) -> tuple[str, str]:
    return (_cents_text(line.amount) if line.amount > 0 else "",
            _cents_text(-line.amount) if line.amount < 0 else "")


def render_generic(journal: Journal, layout: Layout = DEFAULT_LAYOUT) -> str:
    buffer = io.StringIO()
    writer = layout.writer(buffer)
    writer.writerow(GENERIC_COLUMNS)
    for line in journal.lines:
        dims = line.dims
        debit, credit = _debit_credit(line)
        writer.writerow([
            layout.day(journal.entry_date), journal.entry_ref, _safe(line.account),
            *(_safe(dims.get(k, "")) for k in ("project", "task", "cost_center", "client",
                                                "provider", "dimension")),
            debit, credit, _safe(line.memo),
        ])
    return buffer.getvalue()


@dataclass
class Entry:
    """One balanced journal entry as it is written: its number and its lines."""

    ref: str
    lines: list[Line]


def split_entries(journal: Journal, max_rows: int = QBO_MAX_ROWS) -> list[list[Entry]]:
    """The journal cut into balanced entries, packed into files of at most ``max_rows`` rows.

    The body lines (everything but the offset) are cut into runs of at most
    ``max_rows - 1`` lines (of near-equal size); each run becomes its own entry with its own offset
    line, the exact negative of the run's sum, so every entry balances on its
    own and no entry spans two files. Entries are then packed into files in
    order, a file taking whole entries while they fit.
    """
    if max_rows < 2:
        raise JournalError("a file must be allowed at least two rows")
    body, offset = journal.lines[:-1], journal.lines[-1]
    count = -(-len(body) // (max_rows - 1))
    base, extra = divmod(len(body), count)
    runs, at = [], 0
    for index in range(count):                  # runs of near-equal size, none a stray tail
        size = base + (1 if index < extra else 0)
        runs.append(body[at:at + size])
        at += size
    entries: list[Entry] = []
    for number, run in enumerate(runs, 1):
        lines = list(run)
        total = sum((line.amount for line in run), Decimal(0))
        if total:
            memo = f"{journal.label}: offset, entry {number} of {len(runs)}"
            if number == 1 and journal.report.api_equivalent_ids:
                memo = offset.memo.replace(f"{journal.label}: offset",
                                           f"{journal.label}: offset, entry 1 of {len(runs)}", 1)
            lines.append(Line(offset.account, {}, -total, memo))
        if sum((line.amount for line in lines), Decimal(0)) != 0:
            raise JournalError("an entry does not balance; nothing was written")
        entries.append(Entry(f"{journal.qbo_ref}-{number}", lines))
    files: list[list[Entry]] = []
    rows = 0
    for entry in entries:
        if files and rows + len(entry.lines) <= max_rows:
            files[-1].append(entry)
            rows += len(entry.lines)
        else:
            files.append([entry])
            rows = len(entry.lines)
    return files


def data_rows(journal: Journal) -> int:
    """How many data rows the journal writes as one entry."""
    return len(journal.lines)


def _render_qbo_entries(journal: Journal, entries: list[Entry], layout: Layout) -> str:
    buffer = io.StringIO()
    writer = layout.writer(buffer)
    writer.writerow(QBO_COLUMNS)
    marks = {mark.account: mark for mark in journal.marks}
    for entry in entries:
        if len(entry.ref) > QBO_JOURNAL_NO_MAX:
            raise JournalError(f"journal number {entry.ref!r} is longer than "
                               f"{QBO_JOURNAL_NO_MAX} characters; too many entries for one export")
        for line in entry.lines:
            debit, credit = _debit_credit(line)
            parts = [line.memo] + [f"{k}={v}" for k, v in line.dims.items() if v]
            mark = marks.get(line.account)
            # A marked account with no name: the line goes out with an empty
            # Name, and qbo_name_warnings says so (requested, not required).
            name = mark.name if mark is not None else ""
            writer.writerow([entry.ref, layout.day(journal.entry_date), _safe(line.account),
                             _safe(" | ".join(p for p in parts if p)), debit, credit, _safe(name)])
    return buffer.getvalue()


def qbo_name_warnings(journal: Journal) -> list[str]:
    """One warning per account the map marks Accounts Payable or Receivable
    with no ``name`` that a line of the journal posts to. QuickBooks Online
    requests a Name (a vendor or customer) on such lines; it is not in the
    import's required columns, so the export is written and warns."""
    used = {line.account for line in journal.lines}
    out = []
    for mark in journal.marks:
        if mark.name or mark.account not in used:
            continue
        kind = "Accounts Payable" if mark.account_type == "ap" else "Accounts Receivable"
        out.append(f"warning: account {mark.account!r} is marked {kind} in the map and its "
                   f"lines have no Name; QuickBooks Online requests a Name (a vendor or "
                   f"customer) on such lines, though it is not a required column: add "
                   f"name = \"...\" to [{clean(mark.table)}]")
    return out


def render_qbo(journal: Journal, layout: Layout = DEFAULT_LAYOUT) -> str:
    """The QuickBooks Online journal-entry import; dimensions ride in Journal/Description."""
    return _render_qbo_entries(journal, [Entry(journal.qbo_ref, journal.lines)], layout)


def render_qbo_files(journal: Journal, max_rows: int = QBO_MAX_ROWS,
                     layout: Layout = DEFAULT_LAYOUT) -> list[str]:
    """The same journal as several files, each whole entries and each balanced."""
    return [_render_qbo_entries(journal, entries, layout)
            for entries in split_entries(journal, max_rows)]


def render_journal(journal: Journal, profile: str, layout: Layout = DEFAULT_LAYOUT) -> str:
    if profile == "generic":
        return render_generic(journal, layout)
    if profile == "qbo":
        return render_qbo(journal, layout)
    raise JournalError(f"unknown profile {profile!r}; one of {', '.join(PROFILES)}")
