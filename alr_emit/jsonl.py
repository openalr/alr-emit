"""One strict reader of JSONL, shared by every reader of a record or journal file.

A line is split on ``\\n`` only (never on the other Unicode line breaks, which
may sit inside a JSON string), a trailing ``\\r`` is dropped, and a byte order
mark at the very start of a file is skipped. Each line is then either a JSON
object or a *reason* it is not. A reason is a fixed phrase: it never carries
any of the line's text, so a damaged line cannot leak into a message.

A line is damaged when it is not valid UTF-8, not JSON, nested deeper than
``MAX_DEPTH`` levels, holds text that is not valid Unicode (a ``\\u`` escape
of a lone surrogate, RFC 8259 §8.2: no reader could print it), holds a
number that is not finite (``NaN``, ``Infinity``, ``1e999``), repeats a key
within one object (the reader would otherwise pick one value silently), or
is JSON but not an object. A blank line is not damaged; it is skipped.
A reader may name documents to be read in exact number mode (``exact``:
the viewer's plans and acceptances, ``viewer.corpus.parse_line``).

The depth limit is the reader's own (RFC 8259 §9 lets a parser set one): it
is counted before the line is parsed, so the verdict is the same on every
Python version, at any call depth and under any stack size. Records are
flat; 64 levels is far more than any of them needs.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

BOM = b"\xef\xbb\xbf"
# Objects and arrays together; the outermost object is level 1.
MAX_DEPTH = 64

NOT_UTF8 = "not valid UTF-8"
NOT_JSON = "not JSON (a partly written line?)"
NOT_OBJECT = "not a JSON object"
TOO_DEEP = "nested too deeply"
NOT_FINITE = "holds a number that is not finite"
REPEATED_KEY = "repeats a key within one object"
NOT_UNICODE = "holds text that is not valid Unicode"


class _Rejected(ValueError):
    """A parse refused for a stated reason (the reason is the message)."""


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _Rejected(REPEATED_KEY)
    return out


def _constant(_name: str) -> Any:
    raise _Rejected(NOT_FINITE)


def _float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _Rejected(NOT_FINITE)
    return value


# A JSON string (an unterminated one runs to the end of the text), or one bracket.
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"?|[\[\]{}]', re.DOTALL)


def too_deep(text: str, limit: int = MAX_DEPTH) -> bool:
    """True when ``text`` opens more than ``limit`` objects and arrays at once.

    Brackets inside strings (escaped quotes included) do not count. The scan
    never parses and never recurses, so it decides before ``json`` would."""
    depth = 0
    for match in _TOKEN.finditer(text):
        token = match.group()
        if token in ("[", "{"):
            depth += 1
            if depth > limit:
                return True
        elif token in ("]", "}"):
            depth -= 1
    return False


def check_depth(text: str) -> str:
    """``text``, or ``ValueError(TOO_DEEP)`` when it is nested past the limit;
    for a reader of a whole JSON file (not a JSONL line)."""
    if too_deep(text):
        raise ValueError(TOO_DEEP)
    return text


# Only a \u escape can put a surrogate into decoded text (UTF-8 bytes cannot).
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F]")
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _holds_a_surrogate(doc: Any) -> bool:
    """True when any key or string in ``doc`` holds a surrogate code point
    (a pair that is whole decodes to one character and holds none)."""
    stack = [doc]
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            if _SURROGATE.search(value):
                return True
        elif isinstance(value, dict):
            stack.extend(value)
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


def not_unicode(text: str, doc: Any) -> bool:
    """True when ``doc``, parsed from ``text``, holds a lone surrogate; for a
    reader of a whole JSON file, which refuses it as ``parse_line`` does."""
    return bool(_SURROGATE_ESCAPE.search(text)) and _holds_a_surrogate(doc)


# A value echoed in a message is cut to this many characters (escapes included).
ECHO_MAX = 40
ESCAPED_MARK = " (escaped)"


def escaped(value: str, limit: int = ECHO_MAX) -> str:
    """``value`` as it may appear in a message: unchanged when it is short and
    every character is printable; otherwise every control character, line
    break, other non-printable character and backslash is written as an
    escape (``\\xNN``, ``\\uNNNN``, ``\\\\``), the result is cut to ``limit``
    characters, and ``ESCAPED_MARK`` follows it. It can never start a line
    or reach a terminal as a control sequence."""
    if len(value) <= limit and value.isprintable() and "\\" not in value:
        return value
    return _escape(value, limit, str.isprintable)


# An id (a record, request, tag or correction id) is shown whole up to this
# many characters, the length a tag may have.
ID_MAX = 128


def _plain(ch: str) -> bool:
    return " " <= ch <= "~"


def escaped_id(value: str) -> str:
    """An id as it may appear in a message: whole and unmarked when every
    character is plain printable ASCII and it is at most ``ID_MAX`` long;
    otherwise every other character (and a backslash) is written as an
    escape, the result is cut to ``ECHO_MAX`` characters, and
    ``ESCAPED_MARK`` follows it, as ``escaped`` does."""
    if len(value) <= ID_MAX and all(_plain(ch) for ch in value):
        return value
    return _escape(value, ECHO_MAX, _plain)


def _escape(value: str, limit: int, keep: Callable[[str], bool]) -> str:
    out: list[str] = []
    used = 0
    cut = False
    for ch in value:
        if ch == "\\":
            piece = "\\\\"
        elif keep(ch):
            piece = ch
        elif ord(ch) < 0x100:
            piece = f"\\x{ord(ch):02x}"
        elif ord(ch) < 0x10000:
            piece = f"\\u{ord(ch):04x}"
        else:
            piece = f"\\U{ord(ch):08x}"
        if used + len(piece) > limit:
            cut = True
            break
        out.append(piece)
        used += len(piece)
    return "".join(out) + ("..." if cut else "") + ESCAPED_MARK


def _loads(text: str, parse_float: Callable[[str], Any]) -> Any:
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant,
                      parse_float=parse_float)


def parse_line(raw: bytes, *, exact: Callable[[dict[str, Any]], bool] | None = None,
               ) -> tuple[dict[str, Any] | None, str | None]:
    """``(object, None)``, ``(None, reason)``, or ``(None, None)`` for a blank line.

    ``exact`` names the documents read in exact number mode: the line is
    first parsed with every number that has a fraction or an exponent as a
    ``Decimal``, under the same rules, and an object for which ``exact`` is
    true is that exact object. Any other line is parsed again as without
    ``exact``. A ``NaN``, ``Infinity`` or ``-Infinity`` literal is refused
    during the first parse, before ``exact`` has seen the object, so the
    refusal does not say whether the line was one ``exact`` names. A number
    too large for a float (``1e999``) is a finite ``Decimal`` in the first
    parse, so it is refused only on a line parsed again without ``exact``.
    """
    if raw.endswith(b"\r"):
        raw = raw[:-1]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, NOT_UTF8
    if not text.strip():
        return None, None
    if too_deep(text):
        return None, TOO_DEEP
    try:
        doc = None
        if exact is not None:
            doc = _loads(text, Decimal)
            if not (isinstance(doc, dict) and exact(doc)):
                doc = None
        if doc is None:
            doc = _loads(text, _float)
    except _Rejected as exc:
        return None, str(exc)
    except RecursionError:
        return None, TOO_DEEP
    except ValueError:
        return None, NOT_JSON
    if not isinstance(doc, dict):
        return None, NOT_OBJECT
    if not_unicode(text, doc):
        return None, NOT_UNICODE
    return doc, None


def read_lines(path: str | os.PathLike[str], *,
               exact: Callable[[dict[str, Any]], bool] | None = None,
               ) -> Iterator[tuple[int, dict[str, Any] | None, str | None]]:
    """``(line number, object, reason)`` for each non-blank line of ``path``.

    Exactly one of ``object`` and ``reason`` is set. Raises ``OSError`` when
    the file cannot be opened or read; the caller decides what that means.
    ``exact`` is passed to ``parse_line``.
    """
    for number, raw in raw_lines(path):
        doc, reason = parse_line(raw, exact=exact)
        if doc is None and reason is None:
            continue
        yield number, doc, reason


def raw_lines(path: str | os.PathLike[str]) -> Iterator[tuple[int, bytes]]:
    """``(line number, bytes)`` for each line of ``path``, split as ``read_lines``
    splits it: on ``\\n`` only, the byte order mark at the very start skipped.
    A trailing ``\\r`` is left for ``parse_line`` to drop. Raises ``OSError``."""
    with open(path, "rb") as fh:
        for number, raw in enumerate(fh, start=1):
            if number == 1 and raw.startswith(BOM):
                raw = raw[len(BOM):]
            yield number, raw.rstrip(b"\n")
