"""Plans and acceptances (SPEC §9): pure builders, validators and readers.

Nothing here touches a file. ``alr plan`` and ``alr accept`` (``viewer.plan_cli``)
read the sink, call these functions and append what they return; the viewer's
loader (``viewer.corpus``) validates what it reads with the same functions.

The plan file
-------------
A plan file is JSON on every Python (``read_plan_json``), or TOML where the
standard library reads it (``tomllib``, Python 3.11+; ``read_plan_toml``). On
3.10 a TOML file is refused and the JSON form is named: the package takes no
dependency and carries no TOML parser of its own. Both forms hold the same
members. A CSV file (``read_plan_csv``, every Python) is a third input form,
one row per task and baseline role, for people who start from a spreadsheet;
it is read into the same members, so the plan built from it is the same
document.

Money
-----
``budget_usd``, ``hours`` and ``rate_usd`` are read as exact ``Decimal``:

- a string (``"1234.50"``) or an integer (``8``), in either form;
- in JSON, a number with a fraction (``1234.5``) is read from the digits
  written (the reader's ``parse_float`` hook keeps the text; no binary float
  is ever made), by the same grammar as the string form: ASCII digits (0-9),
  an optional point and digits. An exponent (``1e3``), ``NaN`` and ``Infinity`` are
  refused;
- in TOML, a float (``1234.5``) is refused: ``tomllib`` has already made a
  binary float of it, so ``0.1`` is no longer one tenth.

A negative figure is refused, ``budget_usd`` takes at most two decimal places,
and a figure carries at most 15 significant digits, so a consumer that reads
the JSON number as a binary double gets the same decimal back, and at most 30
decimal places. A figure is
written as the JSON number it was given (``"6.0"`` and ``6.0`` are written
``6.0``, ``8`` is written ``8``), never through a float.

A plan line read from the sink, whoever wrote it, is valid only when each of
its figures is below 10**15 with at most 30 decimal places
(``MAX_FIGURE_DIGITS``, ``MAX_FIGURE_PLACES``); budgets and baselines are then
summed exactly (``figure_sum``, ``figure_product``), never rounded.

Dates
-----
``planned_start`` and ``planned_finish`` are an RFC 3339 full-date or a
date-time with an offset, given as a string (or, in TOML, a date or offset
date-time); both or neither. The finish is not before the start, with the
bounds of SPEC §9.3: a full-date start begins at the start of its UTC day, a
full-date finish ends at the end of its UTC day.

Identity
--------
A plan's key is (project, cost_basis, plan_version), an acceptance's is
(project, task, seq). Two documents under one key with the same content are
one document (a resend); with different content they are a conflict, and
the key is treated as missing (SPEC §9.1 Identity, §9.2 Order). Content is
compared by value: numbers by their decimal value, and an optional member
that is null is the same as one that is absent.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import (
    MAX_EMAX,
    MIN_EMIN,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import Any

from alr_emit.display import clean, exception_detail

try:
    import tomllib as _tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - exercised on 3.10 only
    _tomllib = None  # type: ignore[assignment]

PLAN_SCHEMA = "alr-plan/0.1"
ACCEPTANCE_SCHEMA = "alr-acceptance/0.1"
SCHEMAS = (PLAN_SCHEMA, ACCEPTANCE_SCHEMA)
COST_BASES = ("metered", "api-equivalent")
CHANGES = ("scope", "re_estimate", "basis", "schedule")
DROP_CHANGES = ("scope", "re_estimate", "basis")          # a drop moves money: never schedule
BASELINE_METHODS = ("estimate", "historical", "quote", "measured")
MAX_SIGNIFICANT = 15
BUDGET_PLACES = 2
# A valid figure (budget_usd, hours, rate_usd, written by any producer) is below
# 10**MAX_FIGURE_DIGITS and has at most MAX_FIGURE_PLACES decimal places. The
# writer's own 15 significant digits keep every figure it writes below that
# integer bound; the places bound holds the shortest decimal form of any binary
# double from 1e-13 up (17 digits) that a foreign producer may write. Within both
# bounds every sum and product of figures is exact in EXACT_CONTEXT, so a
# reader neither overflows nor rounds; outside them a figure is no figure (a
# line holding ``1e999999999`` is invalid and named, never summed).
MAX_FIGURE_DIGITS = 15
MAX_FIGURE_PLACES = 30
# A product of two figures has at most 2 * (15 + 30) digits; the 20 more leave
# room for the carries of a sum of up to 10**20 of them. Inexact is a trap: a
# figure sum is never rounded silently.
EXACT_CONTEXT = Context(prec=2 * (MAX_FIGURE_DIGITS + MAX_FIGURE_PLACES) + 20,
                        Emax=MAX_EMAX, Emin=MIN_EMIN,
                        traps=[InvalidOperation, DivisionByZero, Overflow, Inexact])

# The tag grammar (SPEC §2.3): a tag is at most 128 characters, key included.
PROJECT_RE = re.compile(r"[A-Za-z0-9:_.-]{1,120}")
TASK_RE = re.compile(r"[A-Za-z0-9:_.-]{1,123}")
# Digits are ASCII [0-9] only (RFC 3339 DIGIT): the regex digit class would match
# any Unicode decimal digit, and ``Decimal`` and ``int`` would read it.
_FULL_DATE_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_TIMESTAMP_RE = re.compile(
    r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
    r"[Tt]([01][0-9]|2[0-3]):[0-5][0-9]:([0-5][0-9]|60)"
    r"(\.[0-9]+)?([Zz]|[+-]([01][0-9]|2[0-3]):[0-5][0-9])")
_DECIMAL_RE = re.compile(r"[0-9]+(\.[0-9]+)?")

PLAN_KEYS_IN_FILE = ("tasks", "dropped_tasks")
# A task's accounting tags (SPEC 2.3 reserved keys, written as bare members: SPEC 5 leaves
# a document open-world and reserves only the alr_ prefix). Each value is a tag value of
# its key, checked as /alr-tag checks a tag (``tagmodel.check_tag``). They are planned
# facts, checked and reported, never applied to a turn; a task without client or
# cost_center takes its project's from the project list at report and check time, and
# the document keeps only what the file gave. work_type has no default.
TASK_TAG_KEYS = ("client", "cost_center", "work_type")
TASK_KEYS = ("task", "budget_usd", "planned_start", "planned_finish", "human_baseline",
             "baseline_method", "baseline_note", "change", *TASK_TAG_KEYS)
ROLE_KEYS = ("role", "hours", "rate_usd")
DROP_KEYS = ("task", "change")
# The members whose difference makes a task differ from the previous version
# (SPEC §9.1.2); baseline_note is not one of them.
DIFF_MEMBERS = ("budget_usd", "planned_start", "planned_finish", "human_baseline",
                "baseline_method")
# The longest a plan's free text may be, in characters, in every form (JSON, TOML, CSV,
# a workbook, the interview): a task's baseline_note, a baseline role's role, the plan's
# reason and its issued_by. Longer is refused, naming the field and the task, never
# quoting the text. (A task, client, cost_center or work_type value is a tag value,
# bounded by the tag grammar: the whole tag at most TAG_MAX_CHARS, 128 characters.)
MAX_FREE_TEXT_CHARS = 1000


class PlanError(ValueError):
    """A plan or acceptance input that cannot be written; the message says why."""


class PlanChangeError(PlanError):
    """A re-plan whose tasks' ``change`` or ``dropped_tasks`` do not explain its difference
    from the previous version (SPEC §9.1.2)."""


# ------------------------------------------------------------------ output

def short(value: Any, limit: int = 60) -> str:
    """A value for a message: a str by ``json.dumps`` (ASCII, every other character
    escaped), anything else by ``repr`` and ``clean``, cut to ``limit`` characters."""
    text = clean(repr(value)) if not isinstance(value, str) else json.dumps(value)
    return text if len(text) <= limit else text[:limit] + f"... ({len(str(value))} characters)"


def _number(value: Decimal | float) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise PlanError("a figure is not a finite number")
        return format(value, "f")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PlanError("a figure is not a finite number")
        return json.dumps(value)
    return str(value)


def dumps(doc: Any, *, sort_keys: bool = False, indent: int | None = None,
          _level: int = 0) -> str:
    """JSON text for a document that may hold ``Decimal`` figures.

    Compact (``,`` and ``:``) by default, as the sink writes records; strings
    are ASCII-escaped, so no raw control or bidi character reaches a file or
    a terminal. A ``Decimal`` is written as its own digits, never via float.
    """
    pad = "" if indent is None else "\n" + " " * (indent * (_level + 1))
    end = "" if indent is None else "\n" + " " * (indent * _level)
    sep = ","
    colon = ":" if indent is None else ": "
    if doc is None:
        return "null"
    if doc is True:
        return "true"
    if doc is False:
        return "false"
    if isinstance(doc, (int, float, Decimal)):
        return _number(doc)
    if isinstance(doc, str):
        return json.dumps(doc)
    if isinstance(doc, (list, tuple)):
        if not doc:
            return "[]"
        return "[" + sep.join(pad + dumps(v, sort_keys=sort_keys, indent=indent,
                                          _level=_level + 1) for v in doc) + end + "]"
    if isinstance(doc, Mapping):
        if not doc:
            return "{}"
        keys = sorted(doc) if sort_keys else list(doc)
        return "{" + sep.join(
            pad + json.dumps(str(k)) + colon
            + dumps(doc[k], sort_keys=sort_keys, indent=indent, _level=_level + 1)
            for k in keys) + end + "}"
    raise PlanError(f"cannot write a {type(doc).__name__} as JSON")


# ------------------------------------------------------------------ content

def _canon(value: Any) -> Any:
    """A hashable form of a document for comparing content by value."""
    if isinstance(value, Mapping):
        return ("o", tuple(sorted((str(k), _canon(v)) for k, v in value.items()
                                  if v is not None)))
    if isinstance(value, (list, tuple)):
        return ("a", tuple(_canon(v) for v in value))
    if isinstance(value, bool):
        return ("b", value)
    if isinstance(value, (int, Decimal)):
        return ("n", Decimal(value))
    if isinstance(value, float):
        return ("n", Decimal(repr(value)) if math.isfinite(value) else repr(value))
    return ("s", value)


def same_content(a: Any, b: Any, *, ignore: Iterable[str] = ()) -> bool:
    """True when two documents hold the same content (``ignore``: top-level members left out)."""
    skip = set(ignore)
    if isinstance(a, Mapping) and isinstance(b, Mapping) and skip:
        a = {k: v for k, v in a.items() if k not in skip}
        b = {k: v for k, v in b.items() if k not in skip}
    return _canon(a) == _canon(b)


# ------------------------------------------------------------------ input values

def money(value: Any, name: str, *, places: int | None = None) -> Decimal:
    """A figure as an exact ``Decimal``: a string, an integer, or a JSON number's text.

    A Python float (what ``tomllib`` makes of a TOML float) is refused (module doc).
    """
    if isinstance(value, bool):
        raise PlanError(f"{name}: a boolean is not a figure")
    if isinstance(value, float):
        raise PlanError(f"{name}: {value!r} is a TOML float, which is binary and may not be "
                        f"the decimal you wrote; write it as a string ({name} = \"1234.50\") "
                        "or as an integer, or write the plan as JSON")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, JsonNumber):
        text = value.text
    elif isinstance(value, str):
        text = value
    else:
        raise PlanError(f"{name}: write a figure as a string or an integer, not "
                        f"{type(value).__name__}")
    if text.startswith("-"):
        raise PlanError(f"{name}: {short(text)} is negative; a figure is 0 or more")
    if not _DECIMAL_RE.fullmatch(text):
        raise PlanError(f"{name}: {short(text)} is not a decimal figure (digits, an optional "
                        "point and digits; no sign, exponent, separator or space)")
    figure = Decimal(text)
    digits = text.replace(".", "").lstrip("0") or "0"
    if len(digits) > MAX_SIGNIFICANT:
        raise PlanError(f"{name}: {short(text)} has more than {MAX_SIGNIFICANT} significant "
                        "digits; a consumer reading it as a binary double would not get it back")
    for limit in (places, MAX_FIGURE_PLACES):
        if limit is not None and "." in text and len(text.split(".", 1)[1]) > limit:
            raise PlanError(f"{name}: {short(text)} has more than {limit} decimal places")
    return figure


def valid_project(value: Any) -> bool:
    return isinstance(value, str) and PROJECT_RE.fullmatch(value) is not None


def valid_task(value: Any) -> bool:
    return isinstance(value, str) and TASK_RE.fullmatch(value) is not None


def check_project(value: Any, name: str = "project") -> str:
    if not valid_project(value):
        raise PlanError(f"{name} {short(value)} cannot be a project: tag value (letters, "
                        "digits and : _ . - only, 1 to 120 characters)")
    return value


def valid_tag_value(key: str, value: Any) -> bool:
    """Whether ``value`` is a non-empty value of a ``key:`` tag, by the check /alr-tag
    applies to a tag (``tagmodel.check_tag``)."""
    from alr_emit.tagmodel import check_tag

    return isinstance(value, str) and value != "" and check_tag(f"{key}:{value}") is None


def check_tag_value(key: str, value: Any, name: str | None = None) -> str:
    """A task's ``client``, ``cost_center`` or ``work_type``, or ``PlanError``."""
    if not valid_tag_value(key, value):
        raise PlanError(f"{name or key} {short(value)} cannot be a {key}: tag value (letters, "
                        f"digits and : _ . - only, 1 to {127 - len(key)} characters)")
    return value


def planned_tag(task: Mapping[str, Any], key: str) -> str | None:
    """A held task's own ``client``, ``cost_center`` or ``work_type``: its value when it is
    a valid tag value, else None (a foreign document's member of another shape is no
    planned value; the document itself stays valid, SPEC 5)."""
    value = task.get(key)
    return value if valid_tag_value(key, value) else None


def check_task(value: Any, name: str = "task") -> str:
    if not valid_task(value):
        raise PlanError(f"{name} {short(value)} cannot be a task: tag value (letters, digits "
                        "and : _ . - only, 1 to 123 characters)")
    return value


def is_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not _TIMESTAMP_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return False
    return True


def is_full_date(value: Any) -> bool:
    if not isinstance(value, str) or not _FULL_DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


_DATETIME_PARTS = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})(\.[0-9]+)?"
    r"([Zz]|([+-])([0-9]{2}):([0-9]{2}))?")


def parse_datetime(text: str) -> datetime:
    """An RFC 3339 date-time (naive when it has no offset); the same on every Python.

    Written out by hand because ``datetime.fromisoformat`` on 3.10 reads
    neither ``Z`` nor a fraction of other than 3 or 6 digits. A leap second
    (``:60``) reads as the instant after ``:59``.
    """
    m = _DATETIME_PARTS.fullmatch(text)
    if not m:
        raise ValueError(f"not a date-time: {text!r}")
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    micro = int((Decimal(m.group(7)) * 1_000_000).to_integral_value(rounding="ROUND_DOWN")) \
        if m.group(7) else 0
    tz = None
    if m.group(8):
        if m.group(8) in "Zz":
            tz = timezone.utc
        else:
            delta = timedelta(hours=int(m.group(10)), minutes=int(m.group(11)))
            tz = timezone(-delta if m.group(9) == "-" else delta)
    leap = second == 60
    stamp = datetime(year, month, day, hour, minute, 59 if leap else second, micro, tz)
    return stamp + timedelta(seconds=1) if leap else stamp


def date_bound(text: str, *, finish: bool) -> datetime:
    """A planned date as an instant: a full-date covers its whole UTC day (SPEC §9.3).

    A full-date finish gives the instant its day ends (the next midnight,
    exclusive); see ``finish_before_start``.
    """
    if is_full_date(text):
        start = datetime.combine(date.fromisoformat(text), datetime.min.time(), timezone.utc)
        return start + timedelta(days=1) if finish else start
    return parse_datetime(text)


def finish_before_start(start: str, finish: str) -> bool:
    """Whether ``planned_finish`` is before ``planned_start`` (SPEC §9.1, §9.3 bounds)."""
    begins = date_bound(start, finish=False)
    if is_full_date(finish):                 # its day ends at the next midnight, exclusive
        return date_bound(finish, finish=True) <= begins
    return date_bound(finish, finish=True) < begins


def planned_date(value: Any, name: str) -> str:
    """A planned date (a string; in TOML also a date or an offset date-time), as text."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise PlanError(f"{name}: a date-time needs a UTC offset (Z or +hh:mm)")
        offset = value.utcoffset()
        text = value.isoformat()
        if offset == timedelta(0):
            text = text[:-6] + "Z"
        return text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and (is_full_date(value) or is_timestamp(value)):
        return value
    raise PlanError(f"{name}: {short(value)} is not an RFC 3339 full-date (2026-10-23) or a "
                    "date-time with an offset (2026-10-23T09:00:00Z)")


def check_free_text_length(value: str, name: str) -> str:
    """``value`` when it is at most ``MAX_FREE_TEXT_CHARS`` characters; else
    ``PlanError`` naming ``name`` (the field, and the task it belongs to), never quoting
    the text."""
    if len(value) > MAX_FREE_TEXT_CHARS:
        raise PlanError(f"{name} is longer than {MAX_FREE_TEXT_CHARS} characters; shorten "
                        "it")
    return value


def _free_text(value: Any, name: str, *, required: bool = False,
               capped: bool = False) -> str | None:
    """Free text: a string (``required``: present and not blank). ``capped``: a plan's or
    an acceptance's free text, at most ``MAX_FREE_TEXT_CHARS`` characters."""
    if value is None:
        if required:
            raise PlanError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise PlanError(f"{name}: write text as a string")
    if required and not value.strip():
        raise PlanError(f"{name} must not be empty")
    return check_free_text_length(value, name) if capped else value


def principal(value: Any, name: str) -> str:
    """An issuing or accepting principal: non-empty, no leading or trailing whitespace,
    no control, bidi or invisible character; inner spaces (U+0020) are allowed."""
    from alr_emit.projects import visible

    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{name}: an empty principal")
    check_free_text_length(value, name)
    if value != value.strip():
        raise PlanError(f"{name}: {short(value)} has leading or trailing whitespace")
    if visible(value) != value:
        raise PlanError(f"{name}: {short(value)} holds a control, bidi or invisible character "
                        "(or a space other than U+0020)")
    return value


# ------------------------------------------------------------------ the plan file (JSON or TOML)

class JsonNumber:
    """A JSON number with a fraction, an exponent or a sign, kept as the text written.

    The plan reader gives ``json.loads`` ``parse_float`` and ``parse_int`` hooks
    that make one, so a JSON figure never passes through a binary float (and
    ``-0`` keeps its sign). ``money`` reads its
    text by the same grammar as a figure written as a string; any other member
    refuses it, as it refuses every non-string.
    """

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text

    def __eq__(self, other: object) -> bool:
        return isinstance(other, JsonNumber) and other.text == self.text

    def __hash__(self) -> int:
        return hash(self.text)


class PlanInputUnsupported(PlanError):
    """A plan file this Python cannot read (a usage error: exit 2)."""


def _no_constant(name: str) -> Any:
    raise PlanError(f"{name} is not a figure (JSON has no {name})")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise PlanError(f"{short(key)} is given twice in one JSON object")
        out[key] = value
    return out


def _json_int(text: str) -> int | JsonNumber:
    """A JSON integer: an ``int``, or, with a sign, its text, so ``money`` sees that
    ``-0`` is written negative (``int`` would make it 0), as it sees ``-0.0``."""
    return JsonNumber(text) if text.startswith("-") else int(text)


def read_plan_json(text: str) -> dict[str, Any]:
    """A JSON plan file: every figure exact, a repeated key refused (module doc)."""
    try:
        data = json.loads(text, parse_float=JsonNumber, parse_int=_json_int,
                          parse_constant=_no_constant, object_pairs_hook=_object)
    except PlanError as exc:                 # alr's own sentence (a repeated key, NaN)
        raise PlanError(f"not a JSON plan file: {exc}") from exc
    except ValueError as exc:
        raise PlanError(f"not a JSON plan file: {exception_detail(exc)}") from exc
    if not isinstance(data, dict):
        raise PlanError("not a JSON plan file: the file is one JSON object")
    return data


def _no_toml() -> PlanInputUnsupported:
    return PlanInputUnsupported(
        "a TOML plan file needs Python 3.11 or later (tomllib), and this is Python "
        f"{sys.version_info[0]}.{sys.version_info[1]}; write the plan as JSON instead "
        "(alr plan template --format json prints one)")


def read_plan_toml(text: str) -> dict[str, Any]:
    """A TOML plan file, with ``tomllib`` (Python 3.11+); refused where there is none."""
    if _tomllib is None:
        raise _no_toml()
    try:
        return _tomllib.loads(text)
    except _tomllib.TOMLDecodeError as exc:
        raise PlanError(f"not a TOML plan file: {exception_detail(exc)}") from exc


def plan_file_form(name: str) -> str:
    """``json``, ``csv``, ``xlsx`` or ``toml`` by the file's name; ``PlanInputUnsupported``
    when this Python cannot read it (a TOML file without tomllib, or another suffix). An
    ``.xlsx`` workbook is bytes, read by ``plan_workbook``, never by ``read_plan_file``."""
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if suffix in ("json", "csv", "xlsx"):
        return suffix
    if suffix == "toml":
        if _tomllib is None:
            raise _no_toml()
        return suffix
    raise PlanInputUnsupported("name a plan file ending in .json, .csv or .xlsx (or .toml, "
                               "on Python 3.11+)")


def read_plan_file(text: str, name: str) -> dict[str, Any]:
    """A plan file by its name: ``.json`` and ``.csv`` on every Python, ``.toml`` where
    tomllib exists."""
    form = plan_file_form(name)
    if form == "xlsx":
        raise PlanInputUnsupported("a workbook is read from its bytes (plan_workbook.read_plan)")
    if form == "csv":
        return read_plan_csv(text).data
    return read_plan_json(text) if form == "json" else read_plan_toml(text)


# ------------------------------------------------------------------ the plan file as CSV
#
# A CSV plan is an input form of the command line only: it is read into the same
# members a JSON plan file holds, and the plan built from it is the same document.
#
# One header row names columns from CSV_COLUMNS, in any order (task and budget_usd
# are required; role, hours and rate_usd come together or not at all). Then one
# row per (task, baseline role). Rows with the same task, consecutive or not, are
# one task: its task-level members (CSV_TASK_COLUMNS) are given on its first row and
# are blank or identical on its later rows. A row whose role, hours and rate_usd are
# all blank adds no role; a task with no role is human_baseline [] (stated: no human
# effort of its own). A blank cell is a member left out. Cells are read as the text
# written, so a figure keeps its digits ("6.00" stays 6.00), as a JSON string does.
# A row whose cells are all blank is skipped. Every refusal names the 1-based line
# and the column.
#
# A revision carries the members a JSON plan file carries for one: a task's
# ``change`` is a task-level column (on its first row, as the other task-level
# members), and each task of the previous version the file drops is a row of its
# own whose ``dropped`` cell is true, holding only its task and its ``change``
# (one row per dropped task, read into ``dropped_tasks`` as {task, change}).
# Every other row's ``dropped`` cell is blank or false (any case, as a spreadsheet
# checkbox column writes on every unchecked row); any other value is refused.
#
# A task's client, cost_center and work_type (TASK_TAG_KEYS) are task-level columns
# too, given on its first row. The plan-level ``project`` column names the plan's
# project on any row: every non-blank cell must be the same project, and equal to
# --project when that is given; without --project the column stands in for it. A JSON
# or TOML plan file holds no project (the command line names it).
CSV_NOT_DROPPED = "false"

CSV_TASK_COLUMNS = ("budget_usd", "planned_start", "planned_finish", "baseline_method",
                    "baseline_note", "change", *TASK_TAG_KEYS)
CSV_ROLE_COLUMNS = ("role", "hours", "rate_usd")
CSV_COLUMNS = ("project", "task", *CSV_TASK_COLUMNS, *CSV_ROLE_COLUMNS, "dropped")
# the cells a dropped task's row holds
CSV_DROP_COLUMNS = ("project", "task", "change", "dropped")
BOM = chr(0xFEFF)        # the byte-order mark a spreadsheet may write first


class CsvPlanError(PlanError):
    """A CSV plan file that cannot be read: the line (1-based) and the column say where.
    ``unit`` names what the number counts: a CSV file's ``line``, a workbook's ``row``."""

    def __init__(self, line: int, column: str | None, why: str, unit: str = "line") -> None:
        where = f"{unit} {line}" + (f", column {column}" if column else "")
        super().__init__(f"{where}: {why}")
        self.line = line
        self.column = column
        self.why = why


@dataclass
class CsvPlan:
    """A CSV plan file read: ``data`` holds the members a JSON plan file would,
    ``first_line`` the line of each task's first row, and ``project`` the project
    its ``project`` column names (None when no cell names one)."""

    data: dict[str, Any]
    first_line: dict[str, int]
    project: str | None = None


def _csv_rows(text: str) -> list[tuple[int, list[str]]]:
    """Every row of ``text`` with the 1-based line it starts on."""
    import csv
    import io

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    rows: list[tuple[int, list[str]]] = []
    start = 1
    while True:
        try:
            row = next(reader)
        except StopIteration:
            return rows
        except csv.Error as exc:
            raise CsvPlanError(start, None, "not CSV: " + _csv_error_sentence(exc)) from exc
        rows.append((start, row))
        start = reader.line_num + 1


def _csv_error_sentence(exc: Exception) -> str:
    """What the CSV reader could not read, in a fixed sentence (its own text is chosen
    from, never printed): a cell too long, a NUL character, else the quoting."""
    text = str(exc)
    if "field larger than field limit" in text:
        return "a cell is longer than the CSV reader takes"
    if "NUL" in text:
        return "a cell holds a NUL character"
    return "a quote is not closed, or a cell holds a stray quote"


def _csv_header(row: list[str], line: int = 1) -> list[str]:
    """The header row's columns, each refusal at ``line`` (the header's own line or row)."""
    seen: list[str] = []
    for i, name in enumerate(row, 1):
        if not name:
            raise CsvPlanError(line, None, f"header cell {i} is blank; name its column ("
                               + ", ".join(CSV_COLUMNS) + ") or remove the cell (a "
                               "trailing comma leaves one)")
        if name not in CSV_COLUMNS:
            raise CsvPlanError(line, short(name), "an unknown column (a CSV plan's columns are "
                               + ", ".join(CSV_COLUMNS) + f"; header cell {i})")
        if name in seen:
            raise CsvPlanError(line, name, "the header names this column twice")
        seen.append(name)
    for required in ("task", "budget_usd"):
        if required not in seen:
            raise CsvPlanError(line, required, "the header names no such column; a CSV plan "
                               "needs task and budget_usd")
    roles = [c for c in CSV_ROLE_COLUMNS if c in seen]
    if roles and len(roles) != len(CSV_ROLE_COLUMNS):
        missing = next(c for c in CSV_ROLE_COLUMNS if c not in seen)
        raise CsvPlanError(line, missing, "the header names " + ", ".join(roles) + " but not "
                           + missing + "; role, hours and rate_usd come together")
    if "dropped" in seen and "change" not in seen:
        raise CsvPlanError(line, "change", "the header names dropped but not change; a dropped "
                           "task's row gives its change")
    return seen


def _csv_cell(check: Any, line: int, column: str, *args: Any, **kwargs: Any) -> Any:
    """``check(*args, **kwargs)``, its ``PlanError`` refused at ``line`` and ``column``."""
    try:
        return check(*args, **kwargs)
    except CsvPlanError:
        raise
    except PlanError as exc:
        raise CsvPlanError(line, column, str(exc)) from exc


def read_plan_csv(text: str, project: str | None = None) -> CsvPlan:
    """A CSV plan file (the comment above ``CSV_TASK_COLUMNS``), checked cell by cell
    with the validators every plan file goes through; raises ``CsvPlanError``.
    ``project`` is --project, when given: every ``project`` cell must equal it."""
    return read_plan_rows(_csv_rows(text[1:] if text.startswith(BOM) else text),
                          project=project)


def read_plan_rows(rows: list[tuple[int, list[str]]], *, project: str | None = None,
                   unit: str = "line") -> CsvPlan:
    """A plan given as rows of cells (a CSV file's, or a workbook's Plan tab), each with
    the number that names it (``unit``: ``line`` or ``row``); ``read_plan_csv``'s rules."""
    try:
        return _read_rows(rows, project)
    except CsvPlanError as exc:
        if unit == "line":
            raise
        raise CsvPlanError(exc.line, exc.column, exc.why, unit) from exc


def _read_rows(rows: list[tuple[int, list[str]]], project: str | None) -> CsvPlan:
    if not rows or not any(rows[0][1]):
        raise CsvPlanError(1, None, "no header row (the first row names the columns: "
                           + ", ".join(CSV_COLUMNS) + ")")
    header = _csv_header(rows[0][1], rows[0][0])
    named: tuple[str, int] | None = None            # the project cells name, and where
    order: list[str] = []
    tasks: dict[str, dict[str, Any]] = {}
    first: dict[str, int] = {}
    given: dict[str, dict[str, str]] = {}
    drops: dict[str, str] = {}                      # a dropped task's change, in file order
    for line, row in rows[1:]:
        if not any(row):
            continue                                # a blank row, as spreadsheets leave
        if len(row) != len(header):
            column = (header[len(row)] if len(row) < len(header)
                      else f"{len(header) + 1} (beyond the header)")
            raise CsvPlanError(line, column, f"{len(row)} cells, and the header names "
                               f"{len(header)}")
        cells = dict(zip(header, row))
        named = _csv_project(cells.get("project", ""), line, project, named)
        name = cells["task"]
        if not name:
            raise CsvPlanError(line, "task", "task is required on every row")
        _csv_cell(check_task, line, "task", name, "task")
        if name in drops:
            raise CsvPlanError(line, "task", f"task {name} is dropped on line {first[name]}; "
                               "a dropped task has that one row and no other")
        dropped = cells.get("dropped", "")
        if dropped and dropped.lower() != CSV_NOT_DROPPED:
            _csv_drop(name, cells, line, name in tasks and first[name])
            drops[name] = cells["change"]
            first[name] = line
            continue
        if name not in tasks:
            order.append(name)
            first[name] = line
            given[name] = {c: cells.get(c, "") for c in CSV_TASK_COLUMNS}
            tasks[name] = _csv_task(name, given[name], line)
        else:
            for column in CSV_TASK_COLUMNS:
                value = cells.get(column, "")
                if value and value != given[name][column]:
                    raise CsvPlanError(line, column, f"{short(value)} differs from the task's "
                                       f"first row (line {first[name]}); give it there, and "
                                       "leave it blank or the same on the task's later rows")
        role_cells = [cells.get(c, "") for c in CSV_ROLE_COLUMNS]
        if any(role_cells):
            blank = next((c for c, v in zip(CSV_ROLE_COLUMNS, role_cells) if not v), None)
            if blank is not None:
                raise CsvPlanError(line, blank, "a baseline role needs role, hours and "
                                   f"rate_usd, and {blank} is blank")
            role, hours, rate = role_cells
            _csv_cell(_free_text, line, "role", role, "role", required=True)
            _csv_cell(check_free_text_length, line, "role", role, f"task {name}: role")
            _csv_cell(money, line, "hours", hours, "hours")
            _csv_cell(money, line, "rate_usd", rate, "rate_usd")
            tasks[name]["human_baseline"].append({"role": role, "hours": hours,
                                                  "rate_usd": rate})
    if not order:
        raise CsvPlanError(rows[0][0], None, "no task rows after the header; a plan holds "
                           "at least one task")
    for name in order:
        _csv_task_rules(tasks[name], first[name])
    data: dict[str, Any] = {"tasks": [tasks[name] for name in order]}
    if drops:
        data["dropped_tasks"] = [{"task": name, "change": change}
                                 for name, change in drops.items()]
    return CsvPlan(data, first, named[0] if named else None)


def _csv_project(cell: str, line: int, project: str | None,
                 named: tuple[str, int] | None) -> tuple[str, int] | None:
    """A row's ``project`` cell: blank, or the one project of the file (and --project)."""
    if not cell:
        return named
    _csv_cell(check_project, line, "project", cell, "project")
    if project is not None and cell != project:
        raise CsvPlanError(line, "project", f"{short(cell)} is not --project {project}; a "
                           "project cell names the plan's project, or is left blank")
    if named is not None and cell != named[0]:
        raise CsvPlanError(line, "project", f"{short(cell)} differs from project {named[0]} "
                           f"on line {named[1]}; a plan is for one project")
    return named or (cell, line)


def _csv_drop(name: str, cells: Mapping[str, str], line: int, held_at: int | bool) -> None:
    """A dropped task's row: ``dropped`` true, its ``change``, and no other cell."""
    if cells["dropped"].lower() != "true":
        raise CsvPlanError(line, "dropped", f"{short(cells['dropped'])} is not true or false; "
                           "a dropped task's row says true, and every other row leaves it "
                           "blank or says false")
    if held_at:
        raise CsvPlanError(line, "task", f"task {name} is held on line {held_at} and dropped "
                           "here; a task is held or dropped, not both")
    for column, value in cells.items():
        if value and column not in CSV_DROP_COLUMNS:
            raise CsvPlanError(line, column, "a dropped task's row holds only task, change "
                               "and dropped; leave this cell blank")
    change = cells.get("change", "")
    if not change:
        raise CsvPlanError(line, "change", "a dropped task needs its change ("
                           + ", ".join(DROP_CHANGES) + ")")
    if change not in DROP_CHANGES:
        raise CsvPlanError(line, "change", f"{short(change)} is not one of "
                           + ", ".join(DROP_CHANGES) + " (a drop moves money, so never schedule)")


def _csv_task(name: str, cells: Mapping[str, str], line: int) -> dict[str, Any]:
    """A task's members from its first row, each cell checked where it stands."""
    entry: dict[str, Any] = {"task": name}
    if not cells["budget_usd"]:
        raise CsvPlanError(line, "budget_usd", "budget_usd is required on a task's first row")
    _csv_cell(money, line, "budget_usd", cells["budget_usd"], "budget_usd",
              places=BUDGET_PLACES)
    entry["budget_usd"] = cells["budget_usd"]
    for column in ("planned_start", "planned_finish"):
        if cells[column]:
            _csv_cell(planned_date, line, column, cells[column], column)
            entry[column] = cells[column]
    entry["human_baseline"] = []
    if cells["baseline_method"]:
        if cells["baseline_method"] not in BASELINE_METHODS:
            raise CsvPlanError(line, "baseline_method", f"{short(cells['baseline_method'])} is "
                               "not one of " + ", ".join(BASELINE_METHODS))
        entry["baseline_method"] = cells["baseline_method"]
    if cells["baseline_note"]:
        entry["baseline_note"] = _csv_cell(check_free_text_length, line, "baseline_note",
                                           cells["baseline_note"],
                                           f"task {name}: baseline_note")
    if cells["change"]:
        if cells["change"] not in CHANGES:
            raise CsvPlanError(line, "change", f"{short(cells['change'])} is not one of "
                               + ", ".join(CHANGES))
        entry["change"] = cells["change"]
    for key in TASK_TAG_KEYS:
        if cells[key]:
            entry[key] = _csv_cell(check_tag_value, line, key, key, cells[key])
    return entry


def _csv_task_rules(entry: Mapping[str, Any], line: int) -> None:
    """The rules that span a task's cells, refused at its first row."""
    start, finish = entry.get("planned_start"), entry.get("planned_finish")
    if (start is None) != (finish is None):
        raise CsvPlanError(line, "planned_finish" if finish is None else "planned_start",
                           "give planned_start and planned_finish together, or neither")
    if start is not None and finish_before_start(start, finish):
        raise CsvPlanError(line, "planned_finish", f"{finish} is before planned_start {start}")
    if "baseline_method" not in entry:
        what = "baseline roles" if entry["human_baseline"] else (
            "no baseline role, which states no human effort of its own (human_baseline [])")
        raise CsvPlanError(line, "baseline_method", f"the task has {what} and needs a "
                           "baseline_method (" + ", ".join(BASELINE_METHODS) + ")")
    if not entry["human_baseline"] and not (entry.get("baseline_note") or "").strip():
        raise CsvPlanError(line, "baseline_note", "the task has no baseline role, which "
                           "states no human effort of its own (human_baseline []), and needs "
                           "a non-empty baseline_note saying why")
    # The task as a version-1 task: whether a change belongs on it is the builder's rule,
    # which knows the version (plan_cli names the task's line for it).
    _csv_cell(_task_from_file, line, "task",
              {k: v for k, v in entry.items() if k != "change"}, 1, 1)


# ------------------------------------------------------------------ building a plan

def _only(entry: Mapping[str, Any], allowed: tuple[str, ...], where: str, noun: str) -> None:
    unknown = [k for k in entry if k not in allowed]
    if unknown:
        raise PlanError(f"{where}: unknown key{'s' if len(unknown) > 1 else ''} "
                        + ", ".join(short(k) for k in unknown)
                        + f" ({noun} holds " + ", ".join(allowed) + ")")


def _task_from_file(entry: Any, n: int, version: int) -> dict[str, Any]:
    where = f"task {n}"
    if not isinstance(entry, Mapping):
        raise PlanError(f"{where}: not a task object (a [[tasks]] table in TOML)")
    # A member given as JSON null is the member omitted (SPEC §9).
    entry = {k: v for k, v in entry.items() if v is not None}
    _only(entry, TASK_KEYS, where, "a task")
    if "task" not in entry:
        raise PlanError(f"{where}: task is required")
    name = check_task(entry["task"], f"{where}: task")
    where = f"task {name}"
    if "budget_usd" not in entry:
        raise PlanError(f"{where}: budget_usd is required")
    out: dict[str, Any] = {"task": name,
                           "budget_usd": money(entry["budget_usd"], f"{where}: budget_usd",
                                               places=BUDGET_PLACES)}
    has_start, has_finish = "planned_start" in entry, "planned_finish" in entry
    if has_start != has_finish:
        raise PlanError(f"{where}: give planned_start and planned_finish together, or neither")
    if has_start:
        start = planned_date(entry["planned_start"], f"{where}: planned_start")
        finish = planned_date(entry["planned_finish"], f"{where}: planned_finish")
        if finish_before_start(start, finish):
            raise PlanError(f"{where}: planned_finish {finish} is before planned_start {start}")
        out["planned_start"], out["planned_finish"] = start, finish
    if "human_baseline" in entry:
        roles = entry["human_baseline"]
        if not isinstance(roles, list):
            raise PlanError(f"{where}: human_baseline is a list of roles"
                            " or the empty list []")
        baseline = []
        for i, role in enumerate(roles, 1):
            if not isinstance(role, Mapping):
                raise PlanError(f"{where}: human_baseline entry {i} is not an object")
            _only(role, ROLE_KEYS, f"{where}: human_baseline entry {i}",
                  "a human_baseline entry")
            missing = [k for k in ROLE_KEYS if k not in role]
            if missing:
                raise PlanError(f"{where}: human_baseline entry {i} needs "
                                + ", ".join(missing))
            text = _free_text(role["role"], f"{where}: role {i}", required=True,
                              capped=True)
            baseline.append({"role": text,
                             "hours": money(role["hours"], f"{where}: role {i} hours"),
                             "rate_usd": money(role["rate_usd"], f"{where}: role {i} rate_usd")})
        out["human_baseline"] = baseline
    if "baseline_method" in entry:
        method = entry["baseline_method"]
        if method not in BASELINE_METHODS:
            raise PlanError(f"{where}: baseline_method {short(method)} is not one of "
                            + ", ".join(BASELINE_METHODS))
        out["baseline_method"] = method
    elif "human_baseline" in out:
        raise PlanError(f"{where}: a human_baseline needs a baseline_method "
                        f"({', '.join(BASELINE_METHODS)})")
    if "baseline_note" in entry:
        out["baseline_note"] = _free_text(entry["baseline_note"], f"{where}: baseline_note",
                                          capped=True)
    if out.get("human_baseline") == [] and not (out.get("baseline_note") or "").strip():
        raise PlanError(f"{where}: human_baseline = [] (no human effort of its own) needs a "
                        "non-empty baseline_note saying why")
    for key in TASK_TAG_KEYS:
        if key in entry:
            out[key] = check_tag_value(key, entry[key], f"{where}: {key}")
    if "change" in entry:
        if version == 1:
            raise PlanError(f"{where}: a version-1 plan has nothing to change from; "
                            "remove change")
        if entry["change"] not in CHANGES:
            raise PlanError(f"{where}: change {short(entry['change'])} is not one of "
                            + ", ".join(CHANGES))
        out["change"] = entry["change"]
    return out


def differs(task: Mapping[str, Any], before: Mapping[str, Any] | None) -> bool:
    """Whether ``task`` differs from the same task of the previous version (SPEC §9.1.2)."""
    if before is None:
        return True
    return any(not same_content(task.get(k), before.get(k)) for k in DIFF_MEMBERS)


def moves_money(task: Mapping[str, Any], before: Mapping[str, Any] | None) -> bool:
    """Whether the difference moved money, so ``schedule`` may not explain it (SPEC §9.1.2).

    A new task moves its budget in. A first baseline statement (the previous
    version had neither ``human_baseline`` nor ``baseline_method``) does not
    move money by itself.
    """
    if before is None:
        return True
    if not same_content(task.get("budget_usd"), before.get("budget_usd")):
        return True
    had_baseline = before.get("human_baseline") is not None
    had_method = before.get("baseline_method") is not None
    if had_baseline and not same_content(task.get("human_baseline"), before.get("human_baseline")):
        return True
    if had_method and not same_content(task.get("baseline_method"), before.get("baseline_method")):
        return True
    return had_method and not had_baseline and task.get("human_baseline") is not None


def build_plan(data: Mapping[str, Any], *, project: str, cost_basis: str, plan_version: int,
               issued_at: str, issued_by: str, reason: str | None = None,
               previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """A schema-valid ``alr-plan/0.1`` document from a parsed plan file.

    ``previous`` is version ``plan_version - 1`` (required for a re-plan):
    every task that differs from it must carry a ``change``, a task that
    does not differ must not, ``schedule`` never explains a money move, and
    ``dropped_tasks`` is computed from it, each drop's ``change`` taken from
    the file's ``[[dropped_tasks]]``. Raises ``PlanError``.
    """
    if not isinstance(data, Mapping):
        raise PlanError("a plan file is one JSON object or TOML document")
    _only(data, PLAN_KEYS_IN_FILE, "plan file",
          "a plan file (project, basis, version, who and when come from the command line)")
    check_project(project)
    if cost_basis not in COST_BASES:
        raise PlanError(f"cost_basis {short(cost_basis)} is not one of {', '.join(COST_BASES)}")
    if isinstance(plan_version, bool) or not isinstance(plan_version, int) or plan_version < 1:
        raise PlanError("plan_version is an integer of 1 or more")
    if (previous is None) != (plan_version == 1):
        raise PlanError("a re-plan needs its previous version; version 1 has none")
    tasks_in = data.get("tasks")
    if not isinstance(tasks_in, list) or not tasks_in:
        raise PlanError("a plan holds at least one task (tasks)")
    tasks = [_task_from_file(t, n, plan_version) for n, t in enumerate(tasks_in, 1)]
    names = [t["task"] for t in tasks]
    # one pass (Counter), never a count per name: a plan of many tasks stays linear
    repeated = sorted(n for n, times in Counter(names).items() if times > 1)
    if repeated:
        raise PlanError("a task is given more than once: " + ", ".join(repeated))
    drops_in = data.get("dropped_tasks")             # null is omitted, as in a document
    doc: dict[str, Any] = {"alr_schema": PLAN_SCHEMA, "project": project,
                           "cost_basis": cost_basis, "plan_version": plan_version,
                           "issued_at": issued_at,
                           "issued_by": principal(issued_by, "issued_by"), "tasks": tasks}
    if previous is None:
        if drops_in is not None:
            raise PlanError("a version-1 plan drops nothing; remove dropped_tasks")
    else:
        doc["tasks"], dropped = _changes(tasks, drops_in, previous)
        if dropped:
            doc["dropped_tasks"] = dropped
    if reason is not None:
        doc["reason"] = _free_text(reason, "reason", capped=True)
    ok, why = validate_plan(doc)
    if not ok:                       # a builder bug, never a write
        raise PlanError(f"the plan built is not valid: {why}")
    return doc


def _changes(tasks: list[dict[str, Any]], drops_in: Any,
             previous: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    before = {t["task"]: t for t in previous.get("tasks") or []}
    for task in tasks:
        old = before.get(task["task"])
        name = task["task"]
        if differs(task, old):
            if "change" not in task:
                what = "is new" if old is None else "differs from version " + str(
                    previous["plan_version"])
                raise PlanChangeError(f"task {name} {what}: give its change "
                                      f"({', '.join(CHANGES)})")
            if task["change"] == "schedule" and moves_money(task, old):
                raise PlanChangeError(f"task {name}: change schedule moves no money, but this "
                                      "task's budget or baseline moved (or it is new); use "
                                      "scope, re_estimate or basis")
        elif "change" in task:
            raise PlanChangeError(f"task {name} does not differ from version "
                                  f"{previous['plan_version']}: remove its change")
    held = {t["task"] for t in tasks}
    gone = [name for name in before if name not in held]
    given: dict[str, str] = {}
    if drops_in is not None:
        if not isinstance(drops_in, list):
            raise PlanError("dropped_tasks is a list of {task, change} entries")
        for n, entry in enumerate(drops_in, 1):
            if not isinstance(entry, Mapping):
                raise PlanError(f"dropped task {n}: not an object")
            _only(entry, DROP_KEYS, f"dropped task {n}", "a dropped task")
            name = check_task(entry.get("task"), f"dropped task {n}: task")
            if name in given:
                raise PlanError(f"dropped task {name} is given twice")
            if name in held:
                raise PlanError(f"task {name} is both held and dropped")
            if name not in before:
                raise PlanError(f"dropped task {name} is not in version "
                                f"{previous['plan_version']}")
            change = entry.get("change")
            if change not in DROP_CHANGES:
                raise PlanError(f"dropped task {name}: change {short(change)} is not one of "
                                + ", ".join(DROP_CHANGES) + " (a drop moves money, so never "
                                "schedule)")
            given[name] = change
    missing = [name for name in gone if name not in given]
    if missing:
        raise PlanChangeError("version " + str(previous["plan_version"]) + " holds "
                              + ", ".join(missing) + ", which this file drops: give each a "
                              "dropped_tasks entry with its change ("
                              + ", ".join(DROP_CHANGES) + ")")
    # Nothing changed: the same tasks with the same content (notes included;
    # the order of the tasks is not content), and nothing dropped.
    if not gone and all(t["task"] in before and same_content(t, before[t["task"]])
                        for t in tasks):
        raise PlanError(f"nothing changed from version {previous['plan_version']}")
    return tasks, [{"task": name, "change": given[name]} for name in gone]


def plan_payload(doc: Mapping[str, Any]) -> dict[str, Any]:
    """A plan's content apart from when it was issued and its version number."""
    return {k: v for k, v in doc.items() if k not in ("issued_at", "plan_version")}


# ------------------------------------------------------------------ building an acceptance

def build_acceptance(*, project: str, task: str, seq: int, accepted_at: str,
                     accepted_by: str, withdrawn: bool = False, grade: int | None = None,
                     evidence: str | None = None, reason: str | None = None) -> dict[str, Any]:
    """A schema-valid ``alr-acceptance/0.1`` document. Raises ``PlanError``."""
    check_project(project)
    check_task(task)
    if withdrawn and grade is not None:
        raise PlanError("a withdrawal carries no grade")
    if withdrawn and not (reason or "").strip():
        raise PlanError("a withdrawal needs a reason")
    if grade is not None and (isinstance(grade, bool) or grade not in range(1, 6)):
        raise PlanError("grade is an integer from 1 to 5")
    doc: dict[str, Any] = {"alr_schema": ACCEPTANCE_SCHEMA, "project": project, "task": task,
                           "seq": seq, "accepted_at": accepted_at,
                           "accepted_by": principal(accepted_by, "accepted_by"),
                           "withdrawn": withdrawn}
    if grade is not None:
        doc["grade"] = grade
    if evidence is not None:
        doc["evidence"] = _free_text(evidence, "evidence", capped=True)
    if reason is not None:
        doc["reason"] = _free_text(reason, "reason", capped=True)
    ok, why = validate_acceptance(doc)
    if not ok:
        raise PlanError(f"the acceptance built is not valid: {why}")
    return doc


def acceptance_payload(doc: Mapping[str, Any]) -> dict[str, Any]:
    """An acceptance's content apart from when it was made and its place in the order."""
    return {k: v for k, v in doc.items() if k not in ("accepted_at", "seq")}


# ------------------------------------------------------------------ validators

def _number_ok(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, Decimal) and value.is_finite()


def figure_out_of_bounds(value: Decimal | float) -> str:
    """Why a finite figure (``_number_ok``) is outside the figure bounds, or "".

    Judged from the number's exponent, never by building its digits, so
    ``1e999999999`` costs nothing.
    """
    if isinstance(value, Decimal):
        figure = value
    elif isinstance(value, float):
        figure = Decimal(repr(value))
    else:
        figure = Decimal(value)
    if not figure.is_zero() and figure.adjusted() >= MAX_FIGURE_DIGITS:
        return f"is 10**{MAX_FIGURE_DIGITS} or more"
    exponent = figure.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -MAX_FIGURE_PLACES:
        return f"has more than {MAX_FIGURE_PLACES} decimal places"
    return ""


def figure_sum(figures: Iterable[Any]) -> Decimal:
    """The exact sum of valid figures (``EXACT_CONTEXT``: never rounded, never overflowing)."""
    with localcontext(EXACT_CONTEXT):
        total = Decimal(0)
        for figure in figures:
            total += figure if isinstance(figure, Decimal) else Decimal(str(figure))
        return total


def figure_product(a: Any, b: Any) -> Decimal:
    """The exact product of two valid figures (``EXACT_CONTEXT``)."""
    with localcontext(EXACT_CONTEXT):
        return ((a if isinstance(a, Decimal) else Decimal(str(a)))
                * (b if isinstance(b, Decimal) else Decimal(str(b))))


MAX_INT_DIGITS = 4300      # the JSON reader refuses a longer integer literal


def as_int(value: Any) -> int | None:
    """An integer member, or None when it is not an integer.

    As in JSON Schema, a number whose exact value is integral is that integer
    (``1``, ``1.0`` and ``1e0`` are all 1); any other value, such as
    ``1.00000000000000001`` read exactly, is not an integer and is never
    rounded. An integral value of more than ``MAX_INT_DIGITS`` digits (spelled
    with an exponent, since the reader refuses so long a literal) is not one
    either, and is judged without building it.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            return None
        if not value.is_zero() and value.adjusted() >= MAX_INT_DIGITS:
            return None
        return int(value)
    if isinstance(value, float) and _number_ok(value) and value == int(value):
        return int(value)
    return None


def _plan_date_ok(value: Any) -> bool:
    return is_full_date(value) or is_timestamp(value)


def _validate_task(task: Any, version: int | None) -> str:
    if not isinstance(task, dict):
        return "a task must be an object"
    if not valid_task(task.get("task")):
        return "a task's task must match the tag grammar (1 to 123 characters)"
    name = task["task"]
    budget = task.get("budget_usd")
    if not _number_ok(budget) or budget < 0:
        return f"task {name}: budget_usd must be a number >= 0"
    why = figure_out_of_bounds(budget)
    if why:
        return f"task {name}: budget_usd {why}"
    start, finish = task.get("planned_start"), task.get("planned_finish")
    if (start is None) != (finish is None):
        return f"task {name}: planned_start and planned_finish go together"
    if start is not None:
        if not _plan_date_ok(start) or not _plan_date_ok(finish):
            return f"task {name}: planned dates must be RFC 3339 full-dates or date-times"
        if finish_before_start(start, finish):
            return f"task {name}: planned_finish is before planned_start"
    baseline = task.get("human_baseline")
    if baseline is not None:
        if not isinstance(baseline, list):
            return f"task {name}: human_baseline must be an array or null"
        for role in baseline:
            if not isinstance(role, dict):
                return f"task {name}: a human_baseline entry must be an object"
            if not isinstance(role.get("role"), str) or not role["role"]:
                return f"task {name}: a human_baseline role must be a non-empty string"
            for member in ("hours", "rate_usd"):
                if not _number_ok(role.get(member)) or role[member] < 0:
                    return f"task {name}: human_baseline {member} must be a number >= 0"
                why = figure_out_of_bounds(role[member])
                if why:
                    return f"task {name}: human_baseline {member} {why}"
        if task.get("baseline_method") is None:
            return f"task {name}: a human_baseline needs a baseline_method"
        if baseline == [] and not (isinstance(task.get("baseline_note"), str)
                                   and task["baseline_note"].strip()):
            return f"task {name}: human_baseline [] needs a non-empty baseline_note"
    method = task.get("baseline_method")
    if method is not None and method not in BASELINE_METHODS:
        return f"task {name}: baseline_method must be one of {BASELINE_METHODS} or null"
    note = task.get("baseline_note")
    if note is not None and not isinstance(note, str):
        return f"task {name}: baseline_note must be a string or null"
    change = task.get("change")
    if change is not None:
        if change not in CHANGES:
            return f"task {name}: change must be one of {CHANGES} or null"
        if version == 1:
            return f"task {name}: a version-1 plan's tasks carry no change"
    return ""


def validate_plan(doc: Any) -> tuple[bool, str]:
    """Validate an ``alr-plan/0.1`` document (SPEC §9.1); ``(ok, reason)``."""
    if not isinstance(doc, dict):
        return False, "a plan must be an object"
    for member in ("alr_schema", "project", "cost_basis", "plan_version", "issued_at",
                   "issued_by", "tasks"):
        if member not in doc:
            return False, f"missing required field {member!r}"
    if doc["alr_schema"] != PLAN_SCHEMA:
        return False, f"alr_schema must be {PLAN_SCHEMA!r}"
    if not valid_project(doc["project"]):
        return False, "project must match the tag grammar (1 to 120 characters)"
    if doc["cost_basis"] not in COST_BASES:
        return False, f"cost_basis must be one of {COST_BASES}"
    version = as_int(doc["plan_version"])
    if version is None or version < 1:
        return False, "plan_version must be an integer >= 1"
    if not is_timestamp(doc["issued_at"]):
        return False, "issued_at must be an RFC 3339 date-time with an offset"
    if not isinstance(doc["issued_by"], str) or not doc["issued_by"]:
        return False, "issued_by must be a non-empty string"
    tasks = doc["tasks"]
    if not isinstance(tasks, list) or not tasks:
        return False, "tasks must be an array of at least one task"
    for task in tasks:
        why = _validate_task(task, version)
        if why:
            return False, why
    names = {t["task"] for t in tasks}          # a set: the dropped-task test below is O(1)
    if len(names) != len(tasks):
        return False, "two tasks carry the same task"
    dropped = doc.get("dropped_tasks")
    if dropped is not None:
        if not isinstance(dropped, list):
            return False, "dropped_tasks must be an array or null"
        if version == 1 and dropped:
            return False, "a version-1 plan lists no dropped_tasks"
        for entry in dropped:
            if not isinstance(entry, dict) or not valid_task(entry.get("task")):
                return False, "a dropped task must be an object with a task"
            if entry.get("change") not in DROP_CHANGES:
                return False, f"a dropped task's change must be one of {DROP_CHANGES}"
            if entry["task"] in names:
                return False, f"task {entry['task']} is both held and dropped"
    reason = doc.get("reason")
    if reason is not None and not isinstance(reason, str):
        return False, "reason must be a string or null"
    return True, ""


def validate_acceptance(doc: Any) -> tuple[bool, str]:
    """Validate an ``alr-acceptance/0.1`` document (SPEC §9.2); ``(ok, reason)``."""
    if not isinstance(doc, dict):
        return False, "an acceptance must be an object"
    for member in ("alr_schema", "project", "task", "seq", "accepted_at", "accepted_by",
                   "withdrawn"):
        if member not in doc:
            return False, f"missing required field {member!r}"
    if doc["alr_schema"] != ACCEPTANCE_SCHEMA:
        return False, f"alr_schema must be {ACCEPTANCE_SCHEMA!r}"
    if not valid_project(doc["project"]):
        return False, "project must match the tag grammar (1 to 120 characters)"
    if not valid_task(doc["task"]):
        return False, "task must match the tag grammar (1 to 123 characters)"
    seq = as_int(doc["seq"])
    if seq is None or seq < 1:
        return False, "seq must be an integer >= 1"
    if not is_timestamp(doc["accepted_at"]):
        return False, "accepted_at must be an RFC 3339 date-time with an offset"
    if not isinstance(doc["accepted_by"], str) or not doc["accepted_by"]:
        return False, "accepted_by must be a non-empty string"
    if not isinstance(doc["withdrawn"], bool):
        return False, "withdrawn must be a boolean"
    grade = doc.get("grade")
    if grade is not None:
        if as_int(grade) is None or not 1 <= as_int(grade) <= 5:
            return False, "grade must be an integer from 1 to 5 or null"
        if doc["withdrawn"]:
            return False, "a withdrawal carries no grade"
    for member in ("evidence", "reason"):
        if doc.get(member) is not None and not isinstance(doc[member], str):
            return False, f"{member} must be a string or null"
    return True, ""


def schema_of(doc: Any) -> str | None:
    """``PLAN_SCHEMA`` or ``ACCEPTANCE_SCHEMA`` for a parsed document of that schema, else None.

    The one test of whether a sink line is a plan or an acceptance: the
    viewer's loader (``viewer.corpus.build``) and the writers' reader
    (``viewer.plan_cli.read_plan_documents``) both call it, on the PARSED
    ``alr_schema`` member, never on the line's raw text (which a producer may
    spell with JSON escapes, such as ``alr-plan\\/0.1``).
    """
    if not isinstance(doc, dict):
        return None
    schema = doc.get("alr_schema")
    return schema if isinstance(schema, str) and schema in SCHEMAS else None


def validate(doc: Any) -> tuple[bool, str]:
    """Validate a plan or an acceptance by its ``alr_schema``."""
    schema = doc.get("alr_schema") if isinstance(doc, dict) else None
    if schema == PLAN_SCHEMA:
        return validate_plan(doc)
    if schema == ACCEPTANCE_SCHEMA:
        return validate_acceptance(doc)
    return False, f"alr_schema must be {PLAN_SCHEMA!r} or {ACCEPTANCE_SCHEMA!r}"


# ------------------------------------------------------------------ reading what is held

def plan_key(doc: Mapping[str, Any]) -> tuple[str, str, int] | None:
    """(project, cost_basis, plan_version) of a plan-shaped document, valid or not."""
    version = as_int(doc.get("plan_version"))
    if not isinstance(doc.get("project"), str) or not isinstance(doc.get("cost_basis"), str) \
            or version is None:
        return None
    return doc["project"], doc["cost_basis"], version


def acceptance_key(doc: Mapping[str, Any]) -> tuple[str, str, int] | None:
    """(project, task, seq) of an acceptance-shaped document, valid or not."""
    seq = as_int(doc.get("seq"))
    if not isinstance(doc.get("project"), str) or not isinstance(doc.get("task"), str) \
            or seq is None:
        return None
    return doc["project"], doc["task"], seq


@dataclass
class Held:
    """The documents held under one key: one (or a resend of it), or a conflict."""

    key: tuple[str, str, int]
    docs: list[dict[str, Any]] = field(default_factory=list)      # distinct contents
    where: list[str] = field(default_factory=list)                # every place it was read

    @property
    def conflict(self) -> bool:
        return len(self.docs) > 1

    @property
    def doc(self) -> dict[str, Any] | None:
        """The document, or None when the key is in conflict (treated as missing)."""
        return self.docs[0] if len(self.docs) == 1 else None


def index(items: Iterable[tuple[str, dict[str, Any]]], keyer) -> dict[tuple, Held]:
    """Valid documents by key; a resend is kept once, different contents are a conflict."""
    out: dict[tuple, Held] = {}
    for where, doc in items:
        key = keyer(doc)
        if key is None:
            continue
        held = out.setdefault(key, Held(key))
        held.where.append(where)
        if not any(same_content(doc, d) for d in held.docs):
            held.docs.append(doc)
    return out


def versions(plans: Mapping[tuple, Held], project: str, cost_basis: str) -> list[Held]:
    """The held versions of one plan, ordered by plan_version (never by issued_at)."""
    return sorted((h for k, h in plans.items() if k[0] == project and k[1] == cost_basis),
                  key=lambda h: h.key[2])


def latest(plans: Mapping[tuple, Held], project: str, cost_basis: str) -> Held | None:
    """The greatest version held without a conflict (a conflicting one is missing)."""
    usable = [h for h in versions(plans, project, cost_basis) if not h.conflict]
    return usable[-1] if usable else None


def gaps(held: Iterable[Held]) -> list[tuple[int, int]]:
    """Versions (or seqs) missing below the greatest one held, as intervals.

    Each gap is ONE ``(first, last)`` interval (both ends missing, ``first <=
    last``) between two consecutive held numbers, or below the least one: found
    from the sorted held numbers alone, never by counting through the missing
    ones, so a version far from the one before it costs nothing.
    """
    out: list[tuple[int, int]] = []
    below = 0
    for number in sorted({h.key[2] for h in held}):
        if number > below + 1:
            out.append((below + 1, number - 1))
        below = number
    return out


def gap_text(intervals: Iterable[tuple[int, int]]) -> str:
    """Gaps for people: ``3``, or ``2 to 5`` for an interval, joined by commas."""
    return ", ".join(str(first) if first == last else f"{first} to {last}"
                     for first, last in intervals)


def acceptance_state(acceptances: Mapping[tuple, Held], project: str,
                     task: str) -> tuple[bool, Held | None]:
    """(accepted, the deciding acceptance): the greatest seq held without a conflict."""
    usable = sorted((h for k, h in acceptances.items()
                     if k[0] == project and k[1] == task and not h.conflict),
                    key=lambda h: h.key[2])
    if not usable:
        return False, None
    last = usable[-1]
    return not last.doc["withdrawn"], last


def unexplained_changes(doc: Mapping[str, Any], previous: Mapping[str, Any]) -> list[str]:
    """What a consumer reports as an unexplained change (SPEC §9.1.2), one line each."""
    before = {t["task"]: t for t in previous.get("tasks") or []}
    out = []
    for task in doc.get("tasks") or []:
        old = before.get(task["task"])
        if not differs(task, old):
            continue
        change = task.get("change")
        if change is None:
            out.append(f"task {task['task']} differs from version {previous['plan_version']} "
                       "without a change")
        elif change == "schedule" and old is not None and moves_money(task, old):
            out.append(f"task {task['task']} carries change schedule but its money moved")
    return out
