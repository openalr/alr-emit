"""Showing a value that came from outside alr (a record, a journal, a state
or config file) to a person: the ``alr`` viewer's output and every command
reply a harness shows its user.

``clean`` is the one rule both use, so a hostile value cannot move the
cursor, clear the screen, reorder text or start a line of its own on either.
"""

from __future__ import annotations

import unicodedata
from typing import Any

# The Unicode categories never shown raw: control (Cc: C0, DEL, C1, tab and
# newline too), format (Cf: the bidi marks, overrides and isolates, zero-width
# characters, the BOM, the soft hyphen) and the line and paragraph separators
# (Zl, Zp), which a Unicode-aware reader takes as a line break.
HIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})


def clean(text: Any) -> str:
    """``text`` as a string with every control, format and line-separator
    character shown as ``?``. The ordinary space is kept; a ``clean`` string
    is one line."""
    text = str(text)
    if text.isascii() and text.isprintable():
        return text
    return "".join("?" if unicodedata.category(ch) in HIDDEN else ch for ch in text)


# The longest exception detail an operator note shows.
NOTE_DETAIL_MAX_CHARS = 64
_CUT = "..."


def _keep_tail(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters from the front: the end (a file's
    own name) is the part that tells two notes apart."""
    if len(text) <= limit:
        return text
    if limit <= len(_CUT):           # no room for the marker
        return text[len(text) - limit:] if limit > 0 else ""
    return _CUT + text[len(text) - (limit - len(_CUT)):]


def exception_detail(exc: BaseException, limit: int = NOTE_DETAIL_MAX_CHARS) -> str:
    """Why something failed, for an operator note: the exception's class and,
    when the exception names one, the file it came from (``path`` or
    ``filename``). Never its message, which may quote a configured value.

    Every operator note that quotes an exception uses this helper (a scan in
    tests/test_exception_notes.py holds it over the package; alr's own refusal
    sentences are shown whole through ``refusal_text`` instead). The result
    is ``clean`` (one line, nothing reordered) and at most
    ``limit`` characters, cut from the front of the file name so its end
    stays (``ConfigError in .../project/.alr/config.toml``)."""
    name = clean(type(exc).__name__)
    where = getattr(exc, "path", None) or getattr(exc, "filename", None)
    if not where:
        return _keep_tail(name, limit)
    head = f"{name} in "
    room = limit - len(head)
    if room <= len(_CUT):            # no room for any of the file name: cut the whole
        return _keep_tail(head + clean(where), limit)
    return head + _keep_tail(clean(where), room)


class Lines(str):
    """A refusal sentence of more than one line: alr's own line breaks, kept
    apart from the values the lines name. As a string it is the lines joined
    by a newline; ``refusal_text`` shows each line ``clean``, so a newline
    inside a named value is shown as ``?`` and never starts a line."""

    lines: tuple[str, ...]

    def __new__(cls, *parts: str):  # a Lines (ruff wants typing.Self: 3.11 and later)
        lines = tuple(line for part in parts
                      for line in (part.lines if isinstance(part, Lines) else (str(part),)))
        text = super().__new__(cls, "\n".join(lines))
        text.lines = lines
        return text

    @classmethod
    def around(cls, head: str, text: str, tail: str = "") -> str:
        """``head + text + tail``, keeping ``text``'s own lines when it is a
        ``Lines`` (``head`` joins its first line, ``tail`` its last)."""
        if not isinstance(text, Lines):
            return head + text + tail
        first, *rest = text.lines or ("",)
        if not rest:
            return cls(head + first + tail)
        return cls(head + first, *rest[:-1], rest[-1] + tail)


def shown(text: str) -> str:
    """``text`` as alr shows it: each line ``clean``. Only the lines of a
    ``Lines`` start a line; a newline inside a plain string is a value's,
    shown as ``?``."""
    lines = text.lines if isinstance(text, Lines) else (text,)
    return "\n".join(clean(line) for line in lines)


def refusal_message(refusal: BaseException) -> str:
    """The message of an ``alr`` refusal, to hand on to another refusal: its
    ``Lines`` when it has more than one line, so the breaks stay alr's."""
    if len(refusal.args) == 1 and isinstance(refusal.args[0], Lines):
        return refusal.args[0]
    return str(refusal)


def refusal_text(refusal: BaseException) -> str:
    """An ``alr`` refusal as shown: alr wrote its sentence to tell the operator
    what to do, so it is shown whole and ``clean`` (the values it names cannot
    move the cursor, reorder the text or start a line). Only alr's own breaks,
    the lines of a ``Lines`` message, start a line."""
    return shown(refusal_message(refusal))
