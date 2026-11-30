"""One OpenALR record as one RFC 5424 syslog message, octet-counted.

Pure functions, no I/O: nothing here opens a socket or reads a file.

The MSG part of the message is the record's JSONL line bytes exactly as
they are on disk (without the line terminator), never re-serialised, and
without a byte order mark. The header is fixed by RFC 5424 section 6:

    <PRI>VERSION SP TIMESTAMP SP HOSTNAME SP APP-NAME SP PROCID SP MSGID SP SD SP MSG

``frame`` prefixes the message with its length in octets and a space
(RFC 6587 section 3.4.1, RFC 5425 section 4.3).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

NILVALUE = "-"
VERSION = 1
APP_NAME = "alr"
SEVERITY_INFORMATIONAL = 6
FACILITY_USER = 1
MAX_FACILITY = 23

# RFC 5424 section 6: field name -> maximum length in octets.
LIMITS = {"HOSTNAME": 255, "APP-NAME": 48, "PROCID": 128, "MSGID": 32}

# The record's own end time; event documents carry one time field each.
_TIME_FIELDS = ("finished_at", "graded_at", "tagged_at", "occurred_at")

# RFC 3339's DIGIT is ASCII 0 to 9 only (``\d`` would admit any script's
# digits), and the whole value must match: no trailing newline.
_RFC3339 = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]+))?"
    r"(?:([Zz])|([+-])([0-9]{2}):([0-9]{2}))"
)


class NotARecord(ValueError):
    """A line that is not exactly one complete JSON object.

    ``reason`` is a fixed phrase; it never quotes the line.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def header_field(name: str, value: str) -> str:
    """``value`` as the header field ``name``, or ValueError.

    PRINTUSASCII only (octets 33 to 126), at least one and at most the
    field's limit (``LIMITS``).
    """
    limit = LIMITS[name]
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise ValueError(f"{name} must be 1 to {limit} characters")
    if not all(33 <= ord(ch) <= 126 for ch in value):
        raise ValueError(f"{name} must be printable ASCII without spaces")
    return value


def priority(facility: int) -> int:
    """PRI for ``facility`` at severity informational (RFC 5424 section 6.2.1)."""
    if isinstance(facility, bool) or not isinstance(facility, int) \
            or not 0 <= facility <= MAX_FACILITY:
        raise ValueError(f"facility must be an integer 0 to {MAX_FACILITY}")
    return facility * 8 + SEVERITY_INFORMATIONAL


def rfc5424_timestamp(value: Any) -> str:
    """A valid RFC 3339 date-time in RFC 5424's form, else NILVALUE.

    RFC 5424 wants an upper-case ``T`` and ``Z``, seconds 00 to 59 and at
    most six fraction digits: a longer fraction is cut, trailing zeros
    are dropped, and a leap second (``:60``), which RFC 5424 cannot
    carry, becomes NILVALUE.
    """
    match = _RFC3339.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return NILVALUE
    year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
    fraction = match.group(7) or ""
    try:
        datetime(year, month, day, hour, minute, second)
    except ValueError:
        return NILVALUE
    if match.group(8):
        offset = "Z"
    else:
        if int(match.group(10)) > 23 or int(match.group(11)) > 59:
            return NILVALUE
        offset = f"{match.group(9)}{match.group(10)}:{match.group(11)}"
    fraction = fraction[:6].rstrip("0")
    stamp = f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}"
    return stamp + (f".{fraction}" if fraction else "") + offset


def _msgid(doc: dict[str, Any]) -> str:
    schema = doc.get("alr_schema")
    if not isinstance(schema, str):
        return NILVALUE
    try:
        return header_field("MSGID", schema.partition("/")[0])
    except ValueError:
        return NILVALUE


def _timestamp(doc: dict[str, Any]) -> str:
    for key in _TIME_FIELDS:
        if key in doc:
            return rfc5424_timestamp(doc[key])
    return NILVALUE


def _refuse_constant(_name: str) -> Any:
    raise ValueError("not a JSON constant")


class _BeyondThisReader(ValueError):
    """Valid JSON that this Python cannot hold (an integer past its digit limit)."""


def _parse_int(digits: str) -> int:
    # The JSON grammar has already matched an integer here, so int() can fail
    # only on the interpreter's limit on integer digits; the limit is left as is.
    try:
        return int(digits)
    except ValueError:
        raise _BeyondThisReader("integer too long") from None


def check_line(line: bytes) -> tuple[bytes, dict[str, Any]]:
    """The line without its terminator, and the one object it holds, else NotARecord."""
    if line.endswith(b"\n"):
        line = line[:-1]
    if line.endswith(b"\r"):
        line = line[:-1]
    if not line.strip():
        raise NotARecord("empty")
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError:
        raise NotARecord("not valid UTF-8") from None
    try:
        doc = json.loads(text, parse_constant=_refuse_constant, parse_int=_parse_int)
    except _BeyondThisReader:
        raise NotARecord("not parseable by this reader") from None
    except (ValueError, RecursionError):
        raise NotARecord("not JSON") from None
    if not isinstance(doc, dict):
        raise NotARecord("not a JSON object")
    return line, doc


def _from_record(derive: Any, doc: dict[str, Any]) -> str:
    """A header field taken from the record, or NILVALUE if it cannot be.

    Both such fields (TIMESTAMP, MSGID) are optional in RFC 5424, so a record
    whose value cannot be used is still sent, with NILVALUE in its place;
    nothing a record holds can stop the run. The value must be printable
    ASCII, which also keeps the header encodable.
    """
    try:
        value = derive(doc)
    except Exception:  # noqa: BLE001 - totality: no record value may stop the run
        return NILVALUE
    if not isinstance(value, str) or not value or not all(33 <= ord(ch) <= 126 for ch in value):
        return NILVALUE
    return value


def build_message(line: bytes, *, facility: int = FACILITY_USER,
                  hostname: str | None = None) -> bytes:
    """The SYSLOG-MSG (header and MSG) for one JSONL line.

    Total over ``line``: any line gives a message or a NotARecord (the
    refusal the caller counts and reports by position); no other exception
    comes from the line's content. ``facility`` and ``hostname`` are the
    caller's settings and are checked first (ValueError).
    """
    pri = priority(facility)
    host = NILVALUE if hostname is None else header_field("HOSTNAME", hostname)
    body, doc = check_line(line)
    header = " ".join((
        f"<{pri}>{VERSION}",
        _from_record(_timestamp, doc),
        host,
        header_field("APP-NAME", APP_NAME),
        NILVALUE,                       # PROCID
        _from_record(_msgid, doc),
        NILVALUE,                       # STRUCTURED-DATA
    ))
    return header.encode("ascii") + b" " + body


def frame(message: bytes) -> bytes:
    """``MSG-LEN SP SYSLOG-MSG``: the octet-counted frame (RFC 6587 3.4.1)."""
    return str(len(message)).encode("ascii") + b" " + message
