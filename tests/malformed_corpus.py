"""A seeded generator of damaged JSONL files, for the reader tests.

``build_cases(seed)`` returns ``Case`` objects. Each case is a list of slots
(a good line, a bad line, a line of another schema, a blank line); the file
bytes and the expected line positions are computed from the slots, so a
test never counts lines by hand. Bad lines carry ``MARK`` where a reader
could be tempted to echo them back: no reader may print it.

Two scopes:

- ``record``: good lines are ``alr/0.1`` records, the bad ones break a
  record rule as well as the JSON rules;
- ``line``: only the JSON-line rules (any reader of a JSONL file); the good
  line comes from the caller (``good=``), so the same damage can be applied
  to a different file kind (the reply journal).

Large pieces (the 10 MiB line, the numbers past the interpreter's digit
limit) are generated here, at test time; nothing large is committed.
"""

from __future__ import annotations

import json
import random
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from alr_emit import jsonl
from alr_emit.record import build_record

SEED = 20261028
MARK = "LEAKMARK-9c41"
BIG_LINE_BYTES = 10 * 1024 * 1024
BOM = b"\xef\xbb\xbf"
# The interpreter refuses to parse an integer of more digits than this.
DIGIT_LIMIT = getattr(sys, "get_int_max_str_digits", lambda: 0)() or 4300

REQUIRED = ("alr_id", "alr_schema", "request_id", "agent_id", "outcome", "emitted_at",
            "finished_at", "tokens", "cost_usd", "cost_is_partial", "pricing_source",
            "synthetic")

GoodFactory = Callable[[random.Random, int], dict[str, Any]]


def _ident(rng: random.Random) -> str:
    h = f"{rng.getrandbits(128):032x}"
    return f"{h[:8]}-{h[8:12]}-4{h[13:16]}-8{h[17:20]}-{h[20:32]}"


def good_record(rng: random.Random, n: int) -> dict[str, Any]:
    """A valid record; every record of a file shares one session."""
    at = datetime(2026, 10, 1, 12, tzinfo=timezone.utc) + timedelta(minutes=n)
    return build_record(
        alr_id=_ident(rng), request_id=f"req-{n}", agent_id="agent-1", outcome="ok",
        finished_at=at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        emitted_at=(at + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        cost_usd=0.01 * n, pricing_source="harness_reported",
        tokens={"input": 100 + n, "output": 5}, harness="test-cli", model="model-a",
        session_id="sess-1")


def good_reply(rng: random.Random, n: int) -> dict[str, Any]:
    """A reply-journal entry as the session store writes it."""
    return {"schema": "alr-replies/0.1", "seq": n, "at": "2026-10-01T12:00:00.000Z",
            "session_id": "sess-1", "harness": "test-cli", "command": "/alr-turns",
            "applies_from_turn": None, "reply": f"reply {n}"}


def good_turn(rng: random.Random, n: int) -> dict[str, Any]:
    """A turn-journal line as the session store writes it."""
    return {"n": n, "at": "2026-10-01T12:00:00.000Z", "prompt_id": f"p-{n}",
            "tags": ["project:x"], "task_class": "interactive", "cause_seq": 0,
            "emitting": True}


def dumps(doc: Any) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class Slot:
    kind: str          # good | bad | other | blank
    raw: bytes
    # For a bad line the JSONL reader refuses: the reason every reader must give.
    reason: str | None = None


@dataclass
class Case:
    name: str
    scope: str                          # record | line
    slots: list[Slot]
    eol: bytes = b"\n"
    final_newline: bool = True
    bom: bool = False
    # An empty file, or a file whose bytes are not made of slots.
    raw_override: bytes | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def data(self) -> bytes:
        if self.raw_override is not None:
            return self.raw_override
        body = self.eol.join(s.raw for s in self.slots)
        if self.final_newline and self.slots:
            body += self.eol
        return (BOM if self.bom else b"") + body

    @property
    def bad_lines(self) -> tuple[int, ...]:
        return tuple(i for i, s in enumerate(self.slots, 1) if s.kind == "bad")

    @property
    def bad_reasons(self) -> tuple[tuple[int, str], ...]:
        return tuple((i, s.reason) for i, s in enumerate(self.slots, 1)
                     if s.kind == "bad" and s.reason)

    @property
    def good(self) -> int:
        return sum(1 for s in self.slots if s.kind == "good")

    @property
    def other(self) -> int:
        return sum(1 for s in self.slots if s.kind == "other")


def _wrong_type(field_name: str) -> Any:
    return {"tokens": "many", "cost_is_partial": "yes", "synthetic": "no",
            "cost_usd": "free"}.get(field_name, 12345)


def build_cases(seed: int = SEED, *, good: GoodFactory = good_record,
                scope: str = "record", big: int = BIG_LINE_BYTES) -> list[Case]:
    """Every damage class, each as good / damaged / good (or as stated)."""
    rng = random.Random(seed)
    counter = [0]

    def g() -> Slot:
        counter[0] += 1
        return Slot("good", dumps(good(rng, counter[0])))

    def bad(raw: bytes, reason: str | None = None) -> Slot:
        return Slot("bad", raw, reason)

    def nested_line(n: int, levels: int) -> dict[str, Any]:
        """A good line whose extension field holds objects and arrays in turn,
        so the whole line is ``levels`` deep (the line itself is level 1)."""
        value: Any = 1
        for i in range(levels - 1):
            value = {"a": value} if i % 2 else [value]
        return {**good(rng, n), "x_nested": value}

    def around(*middle: Slot) -> list[Slot]:
        return [g(), *middle, g()]

    cases: list[Case] = []

    def add(name: str, slots: list[Slot], sc: str = "line", **kw: Any) -> None:
        if scope == "line" and sc == "record":
            return
        cases.append(Case(name, sc, slots, **kw))

    probe = good(random.Random(seed), 1)
    probe_line = dumps(probe)

    # ---- JSON-line damage, any file kind ----------------------------------
    add("truncated_last_line", [g(), g(), bad(probe_line[: len(probe_line) // 2], jsonl.NOT_JSON)],
        final_newline=False)
    add("truncated_last_line_with_newline",
        [g(), g(), bad(probe_line[: len(probe_line) // 2], jsonl.NOT_JSON)])
    add("invalid_utf8", around(bad(b'{"note":"' + MARK.encode() + b'\xff\xfe\xc3("}', jsonl.NOT_UTF8)))
    add("invalid_utf8_inside_a_good_looking_record", around(bad(probe_line[:-1] + b',"x":"\xff"}', jsonl.NOT_UTF8)))
    add("bom_first_line", around(), bom=True)
    add("bom_mid_file", around(bad(BOM + probe_line, jsonl.NOT_JSON)))
    add("crlf_line_ends", around(), eol=b"\r\n")
    add("crlf_with_bad_line", around(bad(b"{not json " + MARK.encode() + b"}", jsonl.NOT_JSON)), eol=b"\r\n")
    add("nul_bytes", around(bad(b'{"a":"' + MARK.encode() + b'\x00\x00"}', jsonl.NOT_JSON)))
    add("nul_only_line", around(bad(b"\x00" * 64, jsonl.NOT_JSON)))
    add("array_instead_of_object", around(bad(b'[1,2,"' + MARK.encode() + b'"]', jsonl.NOT_OBJECT)))
    add("scalar_number", around(bad(b"12345", jsonl.NOT_OBJECT)))
    add("scalar_string", around(bad(b'"' + MARK.encode() + b'"', jsonl.NOT_OBJECT)))
    add("scalar_null", around(bad(b"null", jsonl.NOT_OBJECT)))
    add("scalar_bool", around(bad(b"true", jsonl.NOT_OBJECT)))
    first = next(iter(probe))
    duplicated = (b"{" + dumps({first: probe[first]})[1:-1] + b"," + probe_line[1:])
    add("duplicate_keys", around(bad(duplicated, jsonl.REPEATED_KEY)))
    add("duplicate_keys_with_conflicting_values",
        around(bad(b'{"seq":1,"seq":2,"note":"' + MARK.encode() + b'"}', jsonl.REPEATED_KEY)))
    add("deeply_nested_object", around(bad(b'{"a":' * 100000 + b"1" + b"}" * 100000, jsonl.TOO_DEEP)))
    add("deeply_nested_array", around(bad(b"[" * 100000 + b"]" * 100000, jsonl.TOO_DEEP)))
    add("unbalanced_open_brackets", around(bad(b"[" * 100000, jsonl.TOO_DEEP)))
    add("integer_past_the_digit_limit", around(bad(b'{"n":' + b"9" * (DIGIT_LIMIT + 50) + b"}", jsonl.NOT_JSON)))
    add("ten_mib_single_line", around(bad(b'{"note":"' + b"x" * big + b'"', jsonl.NOT_JSON)))
    add("ten_mib_line_of_junk", around(bad(b"j" * big, jsonl.NOT_JSON)))
    add("empty_file", [], raw_override=b"")
    add("only_blank_lines", [Slot("blank", b"") for _ in range(5)])
    add("blank_lines_around_good", [Slot("blank", b""), g(), Slot("blank", b"  \t"), g(),
                                    Slot("blank", b"")])
    add("lone_cr_inside_a_line", around(bad(b'{"a":1}\r{"b":2}', jsonl.NOT_JSON)))
    breaks = "a" + chr(0x2028) + "b" + chr(0x2029) + "c" + chr(0x85) + "d" + chr(0x1c) + "e"
    add("unicode_line_separator_in_a_string",
        [g(), Slot("good", dumps({**good(rng, 90), "x_note": breaks})), g()])
    add("no_trailing_newline_complete_line", [g(), g()], final_newline=False)
    # The depth limit: exactly at it is a good line, one level past it is damage.
    add("nested_to_the_depth_limit", [g(), Slot("good", dumps(nested_line(80, jsonl.MAX_DEPTH))), g()])
    add("nested_one_past_the_depth_limit",
        around(bad(dumps(nested_line(81, jsonl.MAX_DEPTH + 1)), jsonl.TOO_DEEP)))
    brackets = '[{"' * 200 + '\\"[{'
    add("brackets_inside_strings_do_not_count",
        [g(), Slot("good", dumps({**good(rng, 82), "x_note": brackets})), g()])

    # Text that is not valid Unicode: a \u escape of a lone surrogate.
    def escaped_note(n: int, escape: bytes, key: bytes = b"x_note") -> bytes:
        return (dumps(good(rng, n))[:-1] + b',"' + key + b'":"' + MARK.encode()
                + escape + b'"}')

    add("lone_high_surrogate", around(bad(escaped_note(83, b"\\ud800"), jsonl.NOT_UNICODE)))
    add("lone_low_surrogate", around(bad(escaped_note(84, b"\\udc00"), jsonl.NOT_UNICODE)))
    add("reversed_surrogate_pair",
        around(bad(escaped_note(85, b"\\udc00\\ud800"), jsonl.NOT_UNICODE)))
    add("lone_surrogate_in_a_key",
        around(bad(dumps(good(rng, 86))[:-1] + b',"x_\\uD800":1}', jsonl.NOT_UNICODE)))
    add("whole_surrogate_pair", [g(), Slot("good", escaped_note(87, b"\\ud83d\\ude00")), g()])

    if scope == "line":
        return cases

    # ---- record damage ----------------------------------------------------
    for name in REQUIRED:
        broken = dict(good(random.Random(seed + 1), 50))
        broken["agent_id" if name != "agent_id" else "harness"] = MARK
        broken[name] = _wrong_type(name)
        add(f"wrong_type_{name}", around(bad(dumps(broken))), "record")
        missing = dict(good(random.Random(seed + 2), 51))
        missing["agent_id" if name != "agent_id" else "harness"] = MARK
        del missing[name]
        add(f"missing_{name}", around(bad(dumps(missing))), "record")
    for name in REQUIRED:
        nulled = dict(good(random.Random(seed + 3), 52))
        nulled[name] = None
        if name == "cost_usd":     # null is a legal cost
            continue
        add(f"null_{name}", around(bad(dumps(nulled))), "record")
    tagged = dict(good(random.Random(seed + 4), 53))
    tagged["tags"] = ["ok", MARK + " not a tag!"]
    add("bad_tag_text", around(bad(dumps(tagged))), "record")
    for field_name in ("task_class", "parent_inclusion", "outcome", "pricing_source",
                       "cost_basis", "origin_kind"):
        row = dict(good(random.Random(seed + 5), 54))
        row[field_name] = MARK
        add(f"bad_value_{field_name}", around(bad(dumps(row))), "record")
    add("unknown_family", around(Slot("other", dumps({"alr_schema": "zzz-other/1", "n": 1}))),
        "record")
    add("unknown_version", around(Slot("other", dumps({"alr_schema": "alr/9.9", "n": 1}))),
        "record")
    add("unknown_grade_version", around(Slot("other", dumps({"alr_schema": "alr-grade/9"}))),
        "record")
    add("alr_schema_missing", around(bad(dumps({"request_id": "r", "note": MARK}))), "record")
    add("alr_schema_null", around(bad(dumps({"alr_schema": None, "note": MARK}))), "record")
    add("alr_schema_a_list", around(bad(dumps({"alr_schema": [MARK], "note": MARK}))), "record")
    add("alr_schema_an_object", around(bad(dumps({"alr_schema": {"a": MARK}}))), "record")
    add("alr_schema_a_number", around(bad(dumps({"alr_schema": 7, "note": MARK}))), "record")
    add("alr_schema_very_long",
        around(Slot("other", dumps({"alr_schema": "x" * 100000}))), "record")
    add("empty_object", around(bad(b"{}")), "record")

    # ---- numbers ----------------------------------------------------------
    wide = dict(good(random.Random(seed + 6), 55))
    wide["tokens"] = {"input": 9007199254740993, "output": 1}
    wide["cost_usd"] = 0.1000000000000000055511151231257827
    add("numbers_past_float_precision", around(Slot("good", dumps(wide))), "record")
    for label, text in (("overflowing_exponent", "1e999"), ("negative_overflow", "-1e999"),
                        ("not_a_number", "NaN"), ("infinity", "Infinity")):
        raw = dumps(dict(good(random.Random(seed + 7), 56), cost_usd=0))
        raw = raw.replace(b'"cost_usd":0', b'"cost_usd":' + text.encode())
        add(f"cost_{label}", around(bad(raw)), "record")
    big_int = dict(good(random.Random(seed + 8), 57))
    big_int["tokens"] = {"input": 10 ** 300, "output": 1}
    add("tokens_beyond_float_range", around(Slot("good", dumps(big_int))), "record")
    digits = dict(good(random.Random(seed + 9), 58))
    raw = dumps(digits).replace(b'"input":' + str(digits["tokens"]["input"]).encode(),
                                b'"input":' + b"9" * (DIGIT_LIMIT + 50))
    add("tokens_past_the_digit_limit", around(bad(raw)), "record")
    nested = dict(good(random.Random(seed + 10), 59))
    deep: Any = 1
    for _ in range(20):
        deep = {"a": deep}
    nested["x_nested"] = deep
    add("legitimately_nested_extension", around(Slot("good", dumps(nested))), "record")
    for label, stamp in (("leap_second", "2026-06-30T23:59:60Z"),
                         ("year_9999_with_offset", "9999-12-31T23:59:59-23:00"),
                         ("lowercase_t_and_z", "2026-10-01t12:00:00z")):
        row = dict(good(random.Random(seed + 12), 61))
        row["finished_at"] = stamp
        kind = "bad" if label == "year_9999_with_offset" else "good"
        add(f"timestamp_{label}", around(Slot(kind, dumps(row))), "record")
    deep900: Any = 1
    for _ in range(900):
        deep900 = {"a": deep900}
    near = dict(good(random.Random(seed + 13), 62))
    near["x_nested"] = deep900
    # Deeper than any record needs: past the reader's own limit.
    add("nested_extension_900_deep", around(bad(dumps(near), jsonl.TOO_DEEP)), "record")
    huge_ext = dict(good(random.Random(seed + 11), 60))
    huge_ext["x_blob"] = "y" * big
    add("ten_mib_extension_field", around(Slot("good", dumps(huge_ext))), "record")
    return cases
