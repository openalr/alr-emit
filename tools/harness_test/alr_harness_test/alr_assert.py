"""Assertions over what alr wrote: records, changes and replies, as files.

``Evidence`` reads a run's three files. A check takes the rows of one file and
its own arguments and either returns or raises ``Failed`` with a short reason
(the reason is what the results table shows). Assertions are on counts, tags,
turn indexes and journal lines; nothing here reads a model's words.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .sandbox import RunSandbox

FILES = ("records", "changes", "replies")


class Failed(AssertionError):
    """A check did not hold. ``str(exc)`` is a short, table-sized reason."""


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """The JSON object lines of ``path``; a missing file is no rows. A line
    that is not a JSON object is a failure, not something to skip."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise Failed(f"{path.name} line {n} is not JSON") from exc
        if not isinstance(row, dict):
            raise Failed(f"{path.name} line {n} is not an object")
        rows.append(row)
    return rows


class Evidence:
    """The files one run produced."""

    def __init__(self, box: RunSandbox) -> None:
        self.box = box

    def records(self) -> list[dict[str, Any]]:
        return read_jsonl(self.box.sink)

    def _journal(self, name: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for path in sorted(self.box.sessions.glob(f"*/*/{name}")):
            rows.extend(read_jsonl(path))
        return rows

    def changes(self) -> list[dict[str, Any]]:
        return self._journal("changes.jsonl")

    def replies(self) -> list[dict[str, Any]]:
        return self._journal("replies.jsonl")

    def rows(self, which: str) -> list[dict[str, Any]]:
        if which not in FILES:
            raise ValueError(f"unknown file {which!r}; one of {', '.join(FILES)}")
        return getattr(self, which)()


Rows = list[dict[str, Any]]


def _row(rows: Rows, index: int, label: str) -> dict[str, Any]:
    try:
        return rows[index]
    except IndexError:
        raise Failed(f"{label}: no row at {index} (have {len(rows)})") from None


def count(rows: Rows, *, n: int, label: str = "rows") -> None:
    if len(rows) != n:
        raise Failed(f"{label}: expected {n}, found {len(rows)}")


def count_at_least(rows: Rows, *, n: int, label: str = "rows") -> None:
    if len(rows) < n:
        raise Failed(f"{label}: expected at least {n}, found {len(rows)}")


def field_equals(rows: Rows, *, index: int, field: str, value: Any, label: str = "row") -> None:
    got = _row(rows, index, label).get(field, "<absent>")
    if got != value:
        raise Failed(f"{label}[{index}].{field}: expected {value!r}, found {got!r}")


def field_startswith(rows: Rows, *, index: int, field: str, prefix: str, label: str = "row") -> None:
    got = _row(rows, index, label).get(field)
    if not isinstance(got, str) or not got.startswith(prefix):
        raise Failed(f"{label}[{index}].{field}: expected to start with {prefix!r}, found {_short(got)}")


def field_contains(rows: Rows, *, index: int, field: str, text: str, label: str = "row") -> None:
    got = _row(rows, index, label).get(field)
    if not isinstance(got, str) or text not in got:
        raise Failed(f"{label}[{index}].{field}: expected {text!r} in it, found {_short(got)}")


def sequence(rows: Rows, *, field: str, values: list[Any], label: str = "rows") -> None:
    got = [r.get(field) for r in rows]
    if got != values:
        raise Failed(f"{label}.{field}: expected {values!r}, found {got!r}")


def _short(value: Any, limit: int = 40) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


CHECKS: dict[str, Callable[..., None]] = {
    "count": count,
    "count_at_least": count_at_least,
    "field_equals": field_equals,
    "field_startswith": field_startswith,
    "field_contains": field_contains,
    "sequence": sequence,
}


def run_check(evidence: Evidence, which: str, check: str, args: dict[str, Any]) -> None:
    """Run one named check on one file; raises ``Failed``."""
    fn = CHECKS.get(check)
    if fn is None:
        raise ValueError(f"unknown check {check!r}; one of {', '.join(sorted(CHECKS))}")
    fn(evidence.rows(which), label=which, **args)


# A refusal as alr journals it: the code but not the detail, which often
# quotes what was typed. The screen shows "<head>: <detail>; nothing changed".
_REFUSAL = re.compile(r"(?P<head>.*: refused \([^()]*\)); nothing changed")
# alr journals a value from outside as an inert token: each character it
# does not keep becomes "?". On the screen that place holds the character.
_TOKEN_MARK = "?"


def _pattern(text: str) -> str:
    return "".join("." if ch == _TOKEN_MARK else re.escape(ch) for ch in text)


def journal_line_pattern(line: str) -> re.Pattern[str] | None:
    """The part of one journalled reply line that is also on the screen, as a
    pattern over the screen with white space collapsed; None for a blank line.

    A refusal line keeps its head and its "nothing changed" tail, and the
    detail between them, which the journal leaves out, may be anything."""
    want = " ".join(line.split())
    if not want:
        return None
    refused = _REFUSAL.fullmatch(want)
    if refused is not None:
        return re.compile(_pattern(refused["head"]) + r"(?:: .*?)?; nothing changed")
    return re.compile(_pattern(want))


def reply_on_screen(evidence: Evidence, screen: str, which: int | str = "last") -> None:
    """Cross-check: every line of a journalled reply is on the screen, as far
    as the journal keeps it (see ``journal_line_pattern``). White space is
    collapsed so the terminal's wrapping does not matter."""
    replies = evidence.replies()
    if not replies:
        raise Failed("replies: none to compare with the screen")
    index = -1 if which == "last" else int(which)
    reply = _row(replies, index, "replies").get("reply")
    if not isinstance(reply, str):
        raise Failed("replies: the row has no reply text")
    flat = " ".join(screen.split())
    for line in reply.splitlines():
        pattern = journal_line_pattern(line)
        if pattern is not None and pattern.search(flat) is None:
            raise Failed(f"screen lacks the journalled line {_short(' '.join(line.split()), 50)}")
