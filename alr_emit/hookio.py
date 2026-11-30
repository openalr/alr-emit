"""Reading a hook payload from standard input: one helper for every hook entry point.

A hook's payload is UTF-8 JSON. ``sys.stdin`` decodes with the platform's
locale (cp1252 on a Windows console, ASCII under a bare C locale), which
turns a non-ASCII prompt, path or reply into mojibake or an error before the
JSON parser sees it. This reads the raw bytes from ``sys.stdin.buffer`` and
decodes them as UTF-8 itself.
"""

from __future__ import annotations

import json
import sys
from typing import Any


def read_stdin_text() -> str:
    """Standard input as text, decoded as UTF-8 (undecodable bytes become U+FFFD,
    a leading byte-order mark is dropped). A stdin object with no ``buffer``
    (a text stand-in) is read as it is."""
    stream = sys.stdin
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        text = stream.read()
        return text if isinstance(text, str) else bytes(text).decode("utf-8", "replace")
    return buffer.read().decode("utf-8-sig", errors="replace")


def read_stdin_json() -> Any:
    """The JSON document on standard input. Raises ``ValueError`` (which
    ``json.JSONDecodeError`` is) when it is not one."""
    return json.loads(read_stdin_text())
