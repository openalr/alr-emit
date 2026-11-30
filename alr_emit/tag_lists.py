"""The client and cost-center lists: their codes, their names, and the valid values.

Records and plans carry only CODES (the reserved ``client:`` and ``cost_center:``
tags, SPEC 2.3). A controller keeps the codes and the names shown beside them in two
CSV files beside the project list (``alr_emit.projects``), with that file's reader
rules: a header row is required, column order is free, the file is UTF-8 with or
without a byte order mark, with LF or CRLF line ends; every problem and warning is
named by file and line, and a duplicate code is used by none of its rows.

- ``alr-clients.csv``: columns ``client`` (required) and ``name``;
- ``alr-cost-centers.csv``: columns ``cost_center`` (required) and ``name``.

Each is found as the project list is: ``--clients FILE``, then ``ALR_CLIENTS``, then
the state directory (``--cost-centers FILE``, ``ALR_COST_CENTERS``, the state
directory), with the same handling of an empty option and of a symbolic link. Names
come from these files only, never from records or repositories. There is no TOML
table of names.

The valid values of a key (``valid_values``) are its file's codes and its config
list (``clients``, ``cost_centers``; a trusted repository may only add to them), and
for ``work_type`` the spec's starter list and ``work_types``. ``tag_checks`` (warn or
refuse) governs a value on none of them, in ``/alr-tag`` and in a plan's import. A
client or cost-center check runs only when its valid set holds a value: with no file
and no list there is nothing to check against, and every value is accepted silently,
as before these lists existed (``work_type`` always has its starter list).
"""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alr_emit.display import clean, exception_detail
from alr_emit.projects import (
    Discovery,
    Problem,
    ProjectsError,
    _cell,
    _line_break_warning,
    _unreadable,
    discover_file,
)
from alr_emit.reserved import WORK_TYPE_STARTER

# The client list file (CSV, alr-clients.csv) read when --clients does not name one.
ENV_CLIENTS = "ALR_CLIENTS"
# The cost-center list (alr-cost-centers.csv) read when --cost-centers names none.
ENV_COST_CENTERS = "ALR_COST_CENTERS"
NAME_MAX_CHARS = 60


@dataclass(frozen=True)
class ListFile:
    """One list file: its tag key, file name, option, variable, columns and config key."""

    key: str
    file_name: str
    option: str
    variable: str
    config_key: str

    @property
    def columns(self) -> tuple[str, ...]:
        return (self.key, "name")


LIST_FILES: dict[str, ListFile] = {
    "client": ListFile("client", "alr-clients.csv", "--clients", ENV_CLIENTS, "clients"),
    "cost_center": ListFile("cost_center", "alr-cost-centers.csv", "--cost-centers",
                            ENV_COST_CENTERS, "cost_centers"),
}
# The keys whose valid values tag_checks governs, in report order.
CHECKED_KEYS = ("client", "cost_center", "work_type")


@dataclass(frozen=True)
class Code:
    """One usable row: its code, the name shown beside it (or None) and its line."""

    code: str
    name: str | None
    line: int


@dataclass
class CodeList:
    """A loaded list with where it came from."""

    discovery: Discovery
    rows: dict[str, Code] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)

    def names(self) -> dict[str, str]:
        return {c: r.name for c, r in self.rows.items() if r.name}


def _variable(spec: ListFile, env: Mapping[str, str]) -> str | None:
    # Read by name, one constant each, so every variable read is plain to see.
    if spec.variable == ENV_CLIENTS:
        return env.get(ENV_CLIENTS)
    return env.get(ENV_COST_CENTERS)


def discover(key: str, explicit: str | None = None,
             env: Mapping[str, str] | None = None) -> Discovery:
    """Find ``key``'s list file (``projects.discover``'s rules); ``ProjectsError`` for a
    named file that is missing or an empty option."""
    spec = LIST_FILES[key]
    env = os.environ if env is None else env
    return discover_file(explicit, _variable(spec, env), env, option=spec.option,
                         variable=spec.variable, file_name=spec.file_name)


def _shown_name(text: str | None) -> str | None:
    if text is None:
        return None
    name = " ".join(clean(text).split())
    if not name:
        return None
    return name if len(name) <= NAME_MAX_CHARS else name[:NAME_MAX_CHARS - 3].rstrip() + "..."


def load(key: str, path: str | os.PathLike[str]) -> tuple[dict[str, Code], list[Problem]]:
    """Read ``key``'s list file: (rows by code, problems). Never writes anything."""
    from alr_emit.plans import valid_tag_value

    spec = LIST_FILES[key]
    name = str(path)
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        return {}, [Problem(name, None, f"cannot read: {exc.strerror or exception_detail(exc)}")]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return {}, [Problem(name, 1, f"not valid UTF-8 (byte {exc.start})")]
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    problems: list[Problem] = []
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
        return {}, [Problem(name, 1, f"empty file: a header row with a {key} column is "
                                     "required")]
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
    if key not in index:
        problems.append(Problem(name, header_line, f"no {key} column in the header row"))
        return {}, problems
    unknown = [c for c in index if c not in spec.columns]
    if unknown:
        problems.append(Problem(name, header_line,
                                f"ignored unknown column{'s' if len(unknown) > 1 else ''}: "
                                + ", ".join(repr(c) for c in unknown), "warning"))
    found: dict[str, list[Code]] = {}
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
            continue
        if len(row) > len(header) and any(c.strip() for c in row[len(header):]):
            problems.append(Problem(name, start, f"{len(row)} cells under a header of "
                                                 f"{len(header)}: the extra cells are not read"))
        code = _cell(row, index, key)
        if code is None:
            problems.append(Problem(name, start, f"the {key} code is empty"))
            continue
        if not valid_tag_value(key, code):
            problems.append(Problem(name, start, f"{key} code {code!r} cannot be a tag value "
                                                 "(letters, digits and : _ . - only)"))
            continue
        found.setdefault(code, []).append(Code(code, _shown_name(_cell(row, index, "name")),
                                               start))
    rows: dict[str, Code] = {}
    for code, copies in found.items():
        if len(copies) == 1:
            rows[code] = copies[0]
            continue
        where = ", ".join(str(c.line) for c in copies)
        for c in copies:
            problems.append(Problem(name, c.line, f"duplicate {key} code {code!r} (lines "
                                                  f"{where}); no copy is used", duplicate=code))
    problems.sort(key=lambda p: (p.line or 0, p.message))
    return rows, problems


def open_list(key: str, explicit: str | None = None,
              env: Mapping[str, str] | None = None) -> CodeList:
    """``discover`` then ``load``; an absent default is an empty list. Raises
    ``ProjectsError`` as ``discover`` does."""
    found = discover(key, explicit, env)
    if found.path is None:
        return CodeList(found, {}, list(found.problems))
    rows, problems = load(key, found.path)
    return CodeList(found, rows, [*found.problems, *problems])


def quiet_list(key: str, env: Mapping[str, str] | None = None) -> CodeList | None:
    """``open_list`` with no option, or None when the variable names a missing file (a
    hook, which has no option to refuse, then checks against the config list only)."""
    try:
        return open_list(key, None, env)
    except ProjectsError:
        return None


def list_trouble(key: str, loaded: CodeList | None) -> str | None:
    """Why ``key``'s list cannot be trusted for a check, naming the file (never a value):
    the variable names a file that cannot be found (``quiet_list`` gave None), or the
    file holds a problem (a header without the code column, a duplicate code, a code that
    is no tag value, ...). None when the list is sound or there is no list at all. A
    check fails closed on it: ``tag_checks = "refuse"`` refuses, "warn" warns, so a
    broken file never silently turns a check off."""
    spec = LIST_FILES[key]
    if loaded is None:
        return f"{spec.variable} names a {key} list that cannot be found"
    bad = [p for p in loaded.problems if p.level == "problem"]
    if not bad:
        return None
    path = loaded.discovery.path or loaded.discovery.looked_at
    return (f"{Path(path).name} has {len(bad)} problem{'s' if len(bad) != 1 else ''} "
            "(alr check names each by line)")


def trouble_words(key: str, trouble: str) -> str:
    """The check's own sentence when ``key``'s list cannot be trusted."""
    return f"the {key}: value cannot be checked: {trouble}"


def problem_lines(env: Mapping[str, str] | None = None) -> tuple[list[str], bool]:
    """``alr check``'s lines for the two list files: each problem and warning by file and
    line, and whether one is a problem (a missing named file is one too)."""
    from alr_emit.display import refusal_text
    from alr_emit.projects import visible

    lines: list[str] = []
    for key in LIST_FILES:
        try:
            loaded = open_list(key, None, env)
        except ProjectsError as exc:
            lines.append(f"problem: {visible(refusal_text(exc))}")
            continue
        lines += [f"{p.level}: {visible(str(p))}" for p in loaded.problems]
    return lines, any(line.startswith("problem: ") for line in lines)


def problem_items(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """``problem_lines`` as data for ``alr check --json``: ``{key, file, line, level,
    message}`` each (a missing named file has no line)."""
    from alr_emit.display import refusal_text

    out: list[dict[str, Any]] = []
    for key in LIST_FILES:
        try:
            loaded = open_list(key, None, env)
        except ProjectsError as exc:
            out.append({"key": key, "file": None, "line": None, "level": "problem",
                        "message": refusal_text(exc)})
            continue
        out += [{"key": key, "file": p.path, "line": p.line, "level": p.level,
                 "message": p.message} for p in loaded.problems]
    return out


def configured(values: Mapping[str, Any], config_key: str) -> list[str]:
    raw = values.get(config_key) or []
    return [v for v in raw if isinstance(v, str)] if isinstance(raw, list) else []


def valid_values(key: str, values: Mapping[str, Any],
                 lists: Mapping[str, CodeList | None] | None = None,
                 env: Mapping[str, str] | None = None) -> list[str]:
    """The valid values of ``key`` in order: its file's codes and its config list, or for
    ``work_type`` the starter list and ``work_types``. ``values`` is the config's values;
    ``lists`` the loaded files by key (read here, quietly, when not given)."""
    if key == "work_type":
        return list(dict.fromkeys([*WORK_TYPE_STARTER, *configured(values, "work_types")]))
    spec = LIST_FILES[key]
    loaded = lists[key] if lists is not None and key in lists else quiet_list(key, env)
    codes = list(loaded.rows) if loaded is not None else []
    return list(dict.fromkeys([*codes, *configured(values, spec.config_key)]))


def unlisted(key: str, value: str, valid: list[str]) -> bool:
    """Whether ``tag_checks`` acts on ``value``: on none of ``key``'s valid values, where
    that set holds any (a client or cost center with no list is not checked)."""
    if key != "work_type" and not valid:
        return False
    return value not in valid


def unlisted_words(key: str, loaded: CodeList | None = None) -> str:
    """The check's own sentence for ``key`` (it names the key, never the value), naming
    the list file actually read (``loaded``: the --clients / ALR_CLIENTS file, or the
    OpenALR home's) by its path; with no file read, the file's name."""
    if key == "work_type":
        return "the work_type: value is on neither the starter list nor the configured work_types"
    from alr_emit.projects import visible

    spec = LIST_FILES[key]
    path = loaded.discovery.path if loaded is not None else None
    used = visible(str(path)) if path is not None else spec.file_name
    return f"the {key}: value is on neither {used} nor the configured {spec.config_key}"
