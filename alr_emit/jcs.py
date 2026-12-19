"""One canonical form of JSON: RFC 8785 (the JSON Canonicalization Scheme).

Two functions, and the rules they share with another implementation (the
shared vectors in ``jcs-vectors/`` pin them case by case):

- ``parse_strict(text)`` reads RFC 8259 JSON and nothing more: no ``NaN`` or
  ``Infinity``, no leading zeros, no ``1.``, ``.5``, ``+1`` or ``1e``. It
  refuses an object that repeats a key, a lone surrogate (escaped or raw),
  and a number whose EXACT decimal value lies outside the I-JSON range
  (RFC 7493: at most 2^53-1 in magnitude). The range is decided from the
  literal's digits and exponent, never from a value built out of them, so
  ``1e999999999999999999`` costs nothing and is refused, ``1e-1000000`` is in
  range (it reads as 0), and ``9007199254740991.00000000000000001`` is
  refused: the comparison is exact, at any length. ``-0`` in every spelling
  is in range.
- ``canonicalize(value)`` writes the canonical text: each number as
  ECMAScript's ``Number.prototype.toString`` writes its IEEE double (the
  shortest digits that read back to the same double, with ECMAScript's
  exponent rules), strings with only the escapes RFC 8785 requires (``\\"``,
  ``\\\\``, ``\\b``, ``\\f``, ``\\n``, ``\\r``, ``\\t``, and a lower-case
  ``\\u00xx`` for any other control character) and no Unicode
  normalization, object members sorted by their keys' UTF-16 code units,
  arrays in order, and no whitespace. A float is written as it is: there is
  no tolerance for money or anything else.

An error names a fixed kind (``ParseError.kind``) and never quotes the input.
The nesting limit (``MAX_DEPTH``) is this implementation's own, not part of
the shared rules; it is far above what any record needs.

This module imports nothing from the package, so any module may use it.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

# The I-JSON range (RFC 7493 section 2.2): integers up to 2^53-1 in magnitude.
IJSON_MAX_INT = 2**53 - 1
_MAX_DIGITS = str(IJSON_MAX_INT)            # "9007199254740991", 16 digits

# Objects and arrays together; this implementation's own limit.
MAX_DEPTH = 1000

NOT_JSON = "not_json"
DUPLICATE_KEY = "duplicate_key"
INVALID_SURROGATE = "invalid_surrogate"
OUT_OF_RANGE = "out_of_range"
TOO_DEEP = "too_deep"

_MESSAGES = {
    NOT_JSON: "not JSON",
    DUPLICATE_KEY: "an object repeats a key",
    INVALID_SURROGATE: "text holds a lone surrogate",
    OUT_OF_RANGE: "a number is outside the I-JSON range",
    TOO_DEEP: "nested too deeply",
}


class ParseError(ValueError):
    """``parse_strict`` refused the text; ``kind`` says why. Never quotes the text."""

    def __init__(self, kind: str) -> None:
        super().__init__(_MESSAGES[kind])
        self.kind = kind


class CanonicalizationError(ValueError):
    """``canonicalize`` was given a value that has no canonical form."""


# ------------------------------------------------------------------ the range

# A JSON number literal (RFC 8259 section 6).
_NUMBER = re.compile(r"(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?(?:[eE]([+-]?)([0-9]+))?")
# Past this many digits an exponent outweighs any mantissa a text can hold.
_HUGE_EXPONENT_DIGITS = 30


def literal_in_range(literal: str) -> bool:
    """True when the JSON number ``literal`` is at most 2^53-1 in magnitude,
    judged exactly on its decimal value without building it.

    ``ValueError`` when ``literal`` is not a JSON number."""
    match = _NUMBER.fullmatch(literal)
    if match is None:
        raise ValueError("not a JSON number")
    _sign, whole, frac, exp_sign, exp_digits = match.groups()
    frac = frac or ""
    digits = (whole + frac).lstrip("0")
    if not digits:
        return True                          # zero, whatever its exponent
    stripped = digits.rstrip("0")
    # value = stripped * 10**shift, where shift is exponent - len(frac) + zeros dropped
    exp_text = (exp_digits or "0").lstrip("0") or "0"
    negative_exp = exp_sign == "-"
    if len(exp_text) > _HUGE_EXPONENT_DIGITS:
        # Larger than any digit count in the text: the sign alone decides.
        return negative_exp
    exponent = int(exp_text) * (-1 if negative_exp else 1)
    shift = exponent - len(frac) + (len(digits) - len(stripped))
    # Digits before the decimal point of the value: len(stripped) + shift.
    places = len(stripped) + shift
    if places != len(_MAX_DIGITS):
        return places < len(_MAX_DIGITS)
    width = max(len(stripped), len(_MAX_DIGITS))
    return stripped.ljust(width, "0") <= _MAX_DIGITS.ljust(width, "0")


def in_range(value: Any) -> bool:
    """True when a built number (int or float) is a finite value at most
    2^53-1 in magnitude; False for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return abs(value) <= IJSON_MAX_INT


# -------------------------------------------------------------- the parse

class _Refused(ValueError):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _Refused(DUPLICATE_KEY)
    return out


def _constant(_name: str) -> Any:
    raise _Refused(NOT_JSON)                 # NaN, Infinity and -Infinity are not JSON


def _int(literal: str) -> int:
    if not literal_in_range(literal):
        raise _Refused(OUT_OF_RANGE)
    return int(literal)


def _float(literal: str) -> float:
    if not literal_in_range(literal):
        raise _Refused(OUT_OF_RANGE)
    return float(literal)                    # correctly rounded; in range, so finite


# A JSON string (an unterminated one runs to the end of the text), or one bracket.
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"?|[\[\]{}]', re.DOTALL)
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _too_deep(text: str) -> bool:
    depth = 0
    for match in _TOKEN.finditer(text):
        token = match.group()
        if token in ("[", "{"):
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif token in ("]", "}"):
            depth -= 1
    return False


def _holds_a_surrogate(value: Any) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if _SURROGATE.search(item):
                return True
        elif isinstance(item, dict):
            stack.extend(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


# The standard library reads each scalar (string, number, literal) and nothing else:
# its container scanner recurses once per level, and on some Python versions that
# counts against the interpreter's recursion limit, so a document at MAX_DEPTH fails
# under a deep caller (a test runner's frames). The containers are walked here, with
# an explicit stack, so depth costs no interpreter stack on any version.
_SCALARS = json.JSONDecoder(parse_constant=_constant, parse_int=_int, parse_float=_float)
_WHITESPACE = " \t\n\r"


def _skip(text: str, i: int) -> int:
    n = len(text)
    while i < n and text[i] in _WHITESPACE:
        i += 1
    return i


def _read_key(text: str, i: int) -> tuple[str, int]:
    """The member name at ``i`` and the position of its value, past the colon."""
    if i >= len(text) or text[i] != '"':
        raise _Refused(NOT_JSON)
    key, i = _SCALARS.raw_decode(text, i)
    i = _skip(text, i)
    if i >= len(text) or text[i] != ":":
        raise _Refused(NOT_JSON)
    return key, _skip(text, i + 1)


def _walk(text: str) -> Any:
    n = len(text)
    # One frame per open container: [members so far, pending key, is an object].
    stack: list[list[Any]] = []
    i = _skip(text, 0)
    while True:
        if i >= n:
            raise _Refused(NOT_JSON)
        char = text[i]
        if char in "[{":
            closer = "]" if char == "[" else "}"
            i = _skip(text, i + 1)
            if i < n and text[i] == closer:
                value: Any = [] if char == "[" else {}
                i += 1
            else:
                key = None
                if char == "{":
                    key, i = _read_key(text, i)
                stack.append([[], key, char == "{"])
                continue
        else:
            value, i = _SCALARS.raw_decode(text, i)
        # ``value`` is complete: hand it to the open containers, closing each that ends.
        while True:
            if not stack:
                if _skip(text, i) != n:
                    raise _Refused(NOT_JSON)
                return value
            frame = stack[-1]
            if frame[2]:
                frame[0].append((frame[1], value))
            else:
                frame[0].append(value)
            i = _skip(text, i)
            end = text[i] if i < n else ""
            if end == ",":
                i = _skip(text, i + 1)
                if frame[2]:
                    frame[1], i = _read_key(text, i)
                break
            if end == ("}" if frame[2] else "]"):
                i += 1
                stack.pop()
                value = _pairs(frame[0]) if frame[2] else frame[0]
                continue
            raise _Refused(NOT_JSON)


def parse_strict(text: str) -> Any:
    """The JSON value ``text`` holds, under the module's rules; ``ParseError``
    otherwise. A number without a fraction or an exponent is an ``int``, any
    other number a ``float`` (the double nearest its exact value)."""
    if not isinstance(text, str):
        raise ParseError(NOT_JSON)
    if _too_deep(text):
        raise ParseError(TOO_DEEP)
    try:
        value = _walk(text)
    except _Refused as exc:
        raise ParseError(exc.kind) from None
    except ValueError:
        raise ParseError(NOT_JSON) from None
    if _holds_a_surrogate(value):
        raise ParseError(INVALID_SURROGATE)
    return value


# ------------------------------------------------------------- the writing

def number_to_string(value: float) -> str:
    """ECMAScript's ``Number.prototype.toString`` of a finite double."""
    if not math.isfinite(value):
        raise CanonicalizationError("a number is not finite")
    if value == 0:
        return "0"                           # -0 too
    sign = "-" if value < 0 else ""
    # repr is the shortest text that reads back to the same double.
    mantissa, _, exp = repr(abs(value)).partition("e")
    whole, _, frac = mantissa.partition(".")
    digits = (whole + frac).lstrip("0")
    point = len(whole) - (len(whole + frac) - len((whole + frac).lstrip("0")))
    digits = digits.rstrip("0") or "0"
    # value = 0.<digits> * 10**n
    n = point + (int(exp) if exp else 0)
    k = len(digits)
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        text = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        lead = digits if k == 1 else digits[0] + "." + digits[1:]
        text = f"{lead}e{'+' if e >= 0 else '-'}{abs(e)}"
    return sign + text


_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n",
            "\r": "\\r", "\t": "\\t"}
_NEEDS_ESCAPE = re.compile(r'["\\\x00-\x1f]')


def _string(value: str) -> str:
    if _SURROGATE.search(value):
        raise CanonicalizationError("text holds a lone surrogate")
    return '"' + _NEEDS_ESCAPE.sub(
        lambda m: _ESCAPES.get(m.group(), f"\\u{ord(m.group()):04x}"), value) + '"'


def _number(value: int | float) -> str:
    if not in_range(value):
        raise CanonicalizationError("a number is outside the I-JSON range")
    if isinstance(value, int):
        return str(value)                    # exact: every such int is a double
    return number_to_string(value)


def _utf16(key: str) -> bytes:
    # Big-endian code units compare byte by byte as the units compare.
    return key.encode("utf-16-be", "surrogatepass")


def canonicalize(value: Any) -> str:
    """The RFC 8785 text of ``value`` (``None``, ``bool``, ``int``, ``float``,
    ``str``, ``list`` and ``dict`` with text keys); ``CanonicalizationError``
    for any value that has none. Iterative, so depth costs no stack."""
    out: list[str] = []
    # Work items: a value to write, or a literal piece of text.
    stack: list[tuple[bool, Any]] = [(False, value)]
    depth_of: list[int] = [0]
    while stack:
        literal, item = stack.pop()
        depth = depth_of.pop()
        if literal:
            out.append(item)
            continue
        if item is None:
            out.append("null")
        elif item is True:
            out.append("true")
        elif item is False:
            out.append("false")
        elif isinstance(item, (int, float)):
            out.append(_number(item))
        elif isinstance(item, str):
            out.append(_string(item))
        elif isinstance(item, (list, dict)):
            if depth >= MAX_DEPTH:
                raise CanonicalizationError("nested too deeply")
            if isinstance(item, list):
                pieces: list[tuple[bool, Any]] = []
                for i, element in enumerate(item):
                    if i:
                        pieces.append((True, ","))
                    pieces.append((False, element))
                opener, closer = "[", "]"
            else:
                if not all(isinstance(k, str) for k in item):
                    raise CanonicalizationError("an object key is not text")
                pieces = []
                for i, key in enumerate(sorted(item, key=_utf16)):
                    if i:
                        pieces.append((True, ","))
                    pieces.append((True, _string(key) + ":"))
                    pieces.append((False, item[key]))
                opener, closer = "{", "}"
            out.append(opener)
            stack.append((True, closer))
            depth_of.append(depth)
            for piece in reversed(pieces):
                stack.append(piece)
                depth_of.append(depth + 1)
        else:
            raise CanonicalizationError("a value has no JSON form")
    return "".join(out)


def canonical_text(text: str) -> str:
    """``canonicalize(parse_strict(text))``: the canonical form of JSON text."""
    return canonicalize(parse_strict(text))
