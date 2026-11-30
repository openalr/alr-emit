"""The project list, ``alr-projects.csv``: project code -> readable name.

Records carry only the project CODE (the reserved ``project:`` tag,
SPEC §2.3). Names live in one hand-maintained CSV that a controller or a project
manager can keep in a spreadsheet. This module only READS that file: it
never writes the CSV and never rewrites a record.

The file
--------
A header row is required. The columns are::

    project,name,client,cost_center,owner,status,opened,closed

Column order is free. ``project`` is required and non-empty; the others may
be empty. ``status`` is ``open`` or ``closed``. ``opened`` and ``closed``
are RFC 3339 full-dates (``2026-03-31``), and ``closed`` is not before
``opened``. A column the loader does not know is ignored, with one warning
naming it. The file is UTF-8 with or without a byte order mark, with CRLF
or LF line ends. Cells are trimmed of surrounding white space.

Nothing is fixed or dropped silently. A duplicate ``project`` code, a
missing ``project`` column, a bad ``status`` or date, a code that no
``project:`` tag could carry: each is a PROBLEM named ``file:line``. A row
whose code cannot be used (empty, invalid, duplicated) is left out of
``rows`` and named; a duplicated code leaves out every copy, so a name is
never picked at random. A row with a bad field keeps its other fields; the
bad field reads as empty. A row the CSV reader cannot read (a quote never
closed, a character after a closing quote) is a problem at that row, and
no row from there on is read: a stray quote never folds the rows after it
into one cell. A cell that holds a line break is a WARNING naming its lines
(a quoted cell may hold one, but two stray quotes that pair up are valid
CSV and join the rows between them into one cell).

Where it is found
-----------------
``--projects FILE``, then the ``ALR_PROJECTS`` environment variable, then
``alr-projects.csv`` in the state directory (``ALR_EMIT_HOME``, else
``~/.alr-emit``). A missing default file is not an error (there is no
lookup); a missing file NAMED by the option or the variable is. A default
path that is a symbolic link out of the state directory is followed, and
the problem list says so.

What it may and may not decide
------------------------------
Names come only from this file, never from records. ``client`` and
``cost_center`` are display and journal DEFAULTS: a record's own reserved
tag always wins (``default_for`` is the one place that says so).
"""

from __future__ import annotations

import csv
import io
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from alr_emit.display import exception_detail
from alr_emit.tags import _emit_home, valid_tag
from alr_emit.viewer.resolve import reserved_tags

FILE_NAME = "alr-projects.csv"
# The project list file (CSV) alr projects reads, when --projects does not name one.
ENV_PROJECTS = "ALR_PROJECTS"
COLUMNS = ("project", "name", "client", "cost_center", "owner", "status", "opened", "closed")
STATUSES = ("open", "closed")
# Keys a project row may default for a record that carries no tag of its own.
DEFAULTABLE = ("client", "cost_center")

_FULL_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ProjectsError(Exception):
    """A project list that was NAMED (option or variable) and cannot be read."""


@dataclass(frozen=True)
class Problem:
    """One thing wrong with the file; ``level`` is ``problem`` or ``warning``.

    ``duplicate`` is the project code when the problem is that the code is
    duplicated (so a caller can tell a duplicated code from an absent one).
    """

    path: str
    line: int | None
    message: str
    level: str = "problem"
    duplicate: str | None = None

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where}: {self.message}"


@dataclass(frozen=True)
class Project:
    """One usable row of the file (empty cells read as None)."""

    code: str
    name: str | None
    client: str | None
    cost_center: str | None
    owner: str | None
    status: str | None
    opened: str | None
    closed: str | None
    line: int


@dataclass(frozen=True)
class Discovery:
    """Where the list was looked for: ``path`` None means there is no list."""

    path: Path | None
    source: str                 # the option, the variable, or "default"
    looked_at: Path             # the path tried (for a message when absent)
    problems: tuple[Problem, ...] = ()


def default_path(env: Mapping[str, str], file_name: str = FILE_NAME) -> Path:
    """The default location: the OpenALR home's ``alr-projects.csv`` (or ``file_name``)."""
    return _emit_home(env) / file_name


def discover(explicit: str | None = None, env: Mapping[str, str] | None = None) -> Discovery:
    """Find the project list: ``--projects``, ``ALR_PROJECTS``, then the default.

    Raises ``ProjectsError`` for a named file that does not exist, and for an
    option given as an empty (or white space) name: the option was named, so
    it never falls through to the variable or the default. An empty
    ``ALR_PROJECTS`` reads as unset.
    """
    env = os.environ if env is None else env
    return discover_file(explicit, env.get(ENV_PROJECTS), env, option="--projects",
                         variable=ENV_PROJECTS, file_name=FILE_NAME)


def discover_file(explicit: str | None, from_variable: str | None, env: Mapping[str, str], *,
                  option: str, variable: str, file_name: str) -> Discovery:
    """``discover``'s rules for any list file beside the project list (``tag_lists``):
    ``option``, then ``variable`` (its value, ``from_variable``, read by the caller),
    then ``file_name`` in the state directory."""
    if explicit is not None and not explicit.strip():
        raise ProjectsError(f"{option}: an empty file name; name a file or leave the option out")
    for source, raw in ((option, explicit), (variable, from_variable)):
        if raw:
            path = Path(raw).expanduser()
            if not path.is_file():
                raise ProjectsError(f"{source}: {path} does not exist or is not a file")
            return Discovery(path, source, path)
    path = default_path(env, file_name)
    if not path.exists() and not path.is_symlink():
        return Discovery(None, "default", path)
    problems: list[Problem] = []
    if path.is_symlink():
        home = _emit_home(env)
        try:
            target = path.resolve(strict=True)
        except OSError:
            return Discovery(None, "default", path,
                             (Problem(str(path), None, "the default path is a broken symbolic link"),))
        if not target.is_relative_to(home.resolve()):
            problems.append(Problem(
                str(path), None, f"the default path is a symbolic link out of {home} to {target}; "
                                 "it was followed"))
    if not path.is_file():
        return Discovery(None, "default", path,
                         (*problems, Problem(str(path), None, "the default path is not a file")))
    return Discovery(path, "default", path, tuple(problems))


def _cell(row: list[str], index: dict[str, int], column: str) -> str | None:
    i = index.get(column)
    if i is None or i >= len(row):
        return None
    return row[i].strip() or None


def _date(text: str | None) -> date | None:
    if text is None or not _FULL_DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _unreadable(start: int, exc: csv.Error) -> str:
    return f"not readable as CSV: {exception_detail(exc)}; no row from line {start} on is read"


def _line_break_warning(name: str, start: int, end: int, row: list[str],
                        header: list[str] | None) -> Problem | None:
    """A WARNING for a row whose cells hold a line break, or None.

    A quoted cell may hold a line break (a spreadsheet's Alt-Enter), so it
    is never a problem. Two stray quotes that pair up are valid CSV too, and
    they fold the rows between them into one cell; the warning names the
    lines so that a reader can tell which it is.
    """
    columns = [header[i].strip() if header is not None and i < len(header) else str(i + 1)
               for i, cell in enumerate(row) if "\n" in cell or "\r" in cell]
    if not columns:
        return None
    span = f"line {start}" if end <= start else f"lines {start} to {end}"
    return Problem(name, start, f"a cell holds a line break ({span}, column "
                                + ", ".join(repr(c) for c in columns)
                                + "); if that is not meant, a stray pair of quotes "
                                  "has joined rows into one cell", "warning")


def load(path: str | os.PathLike[str]) -> tuple[dict[str, Project], list[Problem]]:
    """Read a project list: (rows by code, problems). Never writes anything.

    The problems include warnings (``level == "warning"``); filter on
    ``level`` for the ones that fail a check.
    """
    name = str(path)
    problems: list[Problem] = []
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        return {}, [Problem(name, None, f"cannot read: {exc.strerror or exception_detail(exc)}")]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return {}, [Problem(name, 1, f"not valid UTF-8 (byte {exc.start})")]
    # strict: a stray quote is an error at its row, never a cell that swallows
    # every row after it.
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    header: list[str] | None = None
    start = 1
    try:
        while header is None:
            start = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if any(c.strip() for c in row):
                header = row
    except csv.Error as exc:
        return {}, [Problem(name, start, _unreadable(start, exc))]
    if header is None:
        return {}, [Problem(name, 1, "empty file: a header row with a project column is required")]
    header_line = reader.line_num
    broken = _line_break_warning(name, start, header_line, header, None)
    if broken is not None:
        problems.append(broken)
    index: dict[str, int] = {}
    for i, cell in enumerate(header):
        column = cell.strip()
        if column in index:
            problems.append(Problem(name, header_line, f"duplicate column {column!r}"))
        else:
            index[column] = i
    if "project" not in index:
        problems.append(Problem(name, header_line, "no project column in the header row"))
        return {}, problems
    unknown = [c for c in index if c not in COLUMNS]
    if unknown:
        problems.append(Problem(name, header_line,
                                f"ignored unknown column{'s' if len(unknown) > 1 else ''}: "
                                + ", ".join(repr(c) for c in unknown), "warning"))

    found: dict[str, list[Project]] = {}
    lines: dict[str, list[int]] = {}
    while True:
        start = reader.line_num + 1
        try:
            row = next(reader, None)
        except csv.Error as exc:
            problems.append(Problem(name, start, _unreadable(start, exc)))
            break
        if row is None:
            break
        broken = _line_break_warning(name, start, reader.line_num, row, header)
        if broken is not None:
            problems.append(broken)
        if not any(c.strip() for c in row):
            continue                        # a blank line, or a spreadsheet's empty row
        if len(row) > len(header) and any(c.strip() for c in row[len(header):]):
            problems.append(Problem(name, start, f"{len(row)} cells under a header of "
                                                 f"{len(header)}: the extra cells are not read"))
        code = _cell(row, index, "project")
        if code is None:
            problems.append(Problem(name, start, "the project code is empty"))
            continue
        if not valid_tag(f"project:{code}"):
            problems.append(Problem(name, start, f"project code {code!r} cannot be a tag value "
                                                 "(letters, digits and : _ . - only, up to 120)"))
            continue
        status = _cell(row, index, "status")
        if status is not None and status not in STATUSES:
            problems.append(Problem(name, start, f"status {status!r} is not open or closed"))
            status = None
        dates: dict[str, str | None] = {}
        for column in ("opened", "closed"):
            value = _cell(row, index, column)
            if value is not None and _date(value) is None:
                problems.append(Problem(name, start, f"{column} {value!r} is not a full-date "
                                                     "(YYYY-MM-DD)"))
                value = None
            dates[column] = value
        opened, closed = _date(dates["opened"]), _date(dates["closed"])
        if opened and closed and closed < opened:
            problems.append(Problem(name, start, f"closed {dates['closed']} is before opened "
                                                 f"{dates['opened']}"))
            dates["closed"] = None
        found.setdefault(code, []).append(Project(
            code, _cell(row, index, "name"), _cell(row, index, "client"),
            _cell(row, index, "cost_center"), _cell(row, index, "owner"), status,
            dates["opened"], dates["closed"], start))
        lines.setdefault(code, []).append(start)

    rows: dict[str, Project] = {}
    for code, copies in found.items():
        if len(copies) == 1:
            rows[code] = copies[0]
            continue
        where = ", ".join(str(n) for n in lines[code])
        for n in lines[code]:
            problems.append(Problem(name, n, f"duplicate project code {code!r} (lines {where}); "
                                             "no copy is used", duplicate=code))
    problems.sort(key=lambda p: (p.line or 0, p.message))
    return rows, problems


def lookup(rows: Mapping[str, Project], code: str) -> str | None:
    """The readable name for a project code, or None (no row, or an empty name).

    Names come from the project list only; a caller shows the bare code
    when this is None, never a blank.
    """
    row = rows.get(code)
    return row.name if row is not None else None


def default_for(key: str, record_tags: Iterable[str], row: Project | None) -> Any:
    """The value of ``client`` or ``cost_center`` for a record: its own tag wins.

    ``record_tags`` are the record's EFFECTIVE tags. When they carry the
    reserved key, that is the answer, even if the project row says
    otherwise, and even when the key is ambiguous on the record (the
    engine's ``AMBIGUOUS``: a default never settles a conflict). Only a
    record with no such tag takes the project row's default, which may be
    None. The list never rewrites a record.
    """
    if key not in DEFAULTABLE:
        raise ValueError(f"{key!r} has no project default; one of {', '.join(DEFAULTABLE)}")
    own = reserved_tags(record_tags).reserved
    if key in own:
        return own[key]
    return getattr(row, key) if row is not None else None


_HIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
# Invisible characters outside those categories: the Hangul fillers (letters
# that draw nothing) and the variation selectors (marks that only pick a
# glyph form), as (first, last) code point ranges.
_HIDDEN_RANGES = (
    (0x115F, 0x1160),       # Hangul choseong and jungseong fillers
    (0x3164, 0x3164),       # Hangul filler
    (0xFE00, 0xFE0F),       # variation selectors 1-16
    (0xFFA0, 0xFFA0),       # halfwidth Hangul filler
    (0xE0100, 0xE01EF),     # variation selectors 17-256
)


def _hidden(ch: str) -> bool:
    point = ord(ch)
    if any(first <= point <= last for first, last in _HIDDEN_RANGES):
        return True
    category = unicodedata.category(ch)
    return category in _HIDDEN_CATEGORIES or (category == "Zs" and ch != " ")


def visible(text: Any) -> str:
    """``text`` for a terminal: control, bidi and other invisible characters escaped.

    Anything from the CSV or a record is untrusted. The invisible ones
    include the Hangul fillers and the variation selectors. Each such character
    becomes ``\\uXXXX`` (``\\UXXXXXXXX`` above the BMP); a space is kept, any
    other space character is escaped.
    """
    out = []
    for ch in str(text):
        if _hidden(ch):
            out.append(f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}")
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class ProjectList:
    """A loaded list with its origin, for callers that want one object."""

    discovery: Discovery
    rows: dict[str, Project] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)

    def lookup(self, code: str) -> str | None:
        return lookup(self.rows, code)


def open_list(explicit: str | None = None, env: Mapping[str, str] | None = None) -> ProjectList:
    """``discover`` then ``load``; an absent default is an empty list."""
    found = discover(explicit, env)
    if found.path is None:
        return ProjectList(found, {}, list(found.problems))
    rows, problems = load(found.path)
    return ProjectList(found, rows, [*found.problems, *problems])
