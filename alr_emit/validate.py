"""Stdlib-only validators mirroring the frozen OpenALR v0.1 JSON Schemas.

The package's runtime carries no dependencies, so these validators
re-state the schema rules in plain Python. The package's test suite
cross-checks every accepted document against the frozen JSON Schemas
with ``jsonschema`` (a dev-only dependency), so the two cannot drift
silently.

Each validator returns ``(ok, reason)``: ``(True, "")`` on acceptance,
``(False, "<human-readable reason>")`` on the FIRST failure found.
Unknown extra fields are allowed (the schemas are open-world);
optional fields present with value null are treated as omitted.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from alr_emit.record import (
    ALR_SCHEMA,
    COST_BASES,
    ORIGIN_KINDS,
    OUTCOMES,
    PRICING_SOURCES,
    TOKEN_KEYS,
)
from alr_emit.amendments import COST_SCHEMA, GRADE_SCHEMA, TAG_SCHEMA
from alr_emit.reserved import RESERVED_TAG_KEYS   # SPEC 2.3

TAG_ACTIONS = ("add", "remove")
CREDENTIAL_KINDS = ("api_key", "subscription", "workspace", "other")
PARENT_INCLUSIONS = ("separate", "cost_in_parent", "included_in_parent")

_RECORD_REQUIRED = (
    "alr_id",
    "alr_schema",
    "request_id",
    "agent_id",
    "outcome",
    "emitted_at",
    "finished_at",
    "tokens",
    "cost_usd",
    "cost_is_partial",
    "pricing_source",
    "synthetic",
)

_RECORD_OPTIONAL_STRINGS = (
    "runtime",
    "model",
    "chain_id",
    "conversation_id",
    "harness",
    "harness_version",
    "assigned_at",
    "started_at",
    "session_id",
    "task_class",
    "billing_basis",
    "pricing_version",
    "supersedes",
    "parent_request_id",
)

# Patterns copied byte-for-byte from the frozen alr-0.1 JSON Schema, so
# this validator can never accept a value jsonschema rejects. Each is used
# with ``fullmatch``: the schema's ``$`` (ECMA-262, no m flag) matches only at
# the very end, where Python's ``$`` under ``match`` also allows a final newline.
_TASK_CLASS_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,63}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")


def is_task_class(value: Any) -> bool:
    """True when ``value`` is a ``task_class`` the record schema accepts."""
    return isinstance(value, str) and _TASK_CLASS_RE.fullmatch(value) is not None


# RFC 3339 date-time with a mandatory offset (SPEC §2); the reference
# validator asserts the schemas' ``format: date-time`` the same way.
# ASCII: ``\d`` would also take other scripts' digits, which int() reads.
_RFC3339_RE = re.compile(
    r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])[Tt]([01]\d|2[0-3]):[0-5]\d:([0-5]\d|60)"
    r"(\.\d+)?([Zz]|[+-]([01]\d|2[0-3]):[0-5]\d)$",
    re.ASCII,
)


def _is_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not _RFC3339_RE.fullmatch(value):
        return False
    try:  # calendar check (e.g. Feb 30); time-of-day ranges are in the regex
        day = datetime.strptime(value[:10], "%Y-%m-%d")
        sign = re.search(r"([+-])(\d\d):(\d\d)$", value)
        offset = timedelta(0)
        if sign:
            offset = timedelta(hours=int(sign.group(2)), minutes=int(sign.group(3)))
            offset = -offset if sign.group(1) == "-" else offset
        # A time too near the ends of the calendar has no UTC form, and
        # every reader orders records by that form.
        day.replace(hour=int(value[11:13]), minute=int(value[14:16]),
                    tzinfo=timezone(offset)).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return False
    return True


_RECORD_OPTIONAL_COUNTS = (
    "wall_ms",
    "llm_calls",
    "turns",
    "tool_call_count",
)


def _is_str(value: Any) -> bool:
    return isinstance(value, str)

def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)

def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)

def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_record(record: Any) -> tuple[bool, str]:
    """Validate an ``alr/0.1`` record dict; returns ``(ok, reason)``.

    The frozen schema's verdict: a record this refuses is not a valid
    ``alr/0.1`` record.
    """
    return _check_record(record, reading=False)


def readable_record(record: Any) -> tuple[bool, str]:
    """Whether a consumer reads an ``alr/0.1`` record; returns ``(ok, reason)``.

    ``validate_record`` less the producer rules whose breach the spec tells
    a consumer to read past and report, as its reference consumer does: a
    ``cost_share_usd`` on a record whose ``parent_inclusion`` is not
    ``cost_in_parent`` is ignored (SPEC 2.2; ``record_notes`` reports it),
    and a reserved key that two tags carry is ambiguous for the record,
    which is allocated to neither value (SPEC 2.3; the viewer reports it).
    Everything else ``validate_record`` refuses is refused here too.
    """
    return _check_record(record, reading=True)


def _check_record(record: Any, *, reading: bool) -> tuple[bool, str]:
    if not isinstance(record, dict):
        return False, "record must be an object"
    for field in _RECORD_REQUIRED:
        if field not in record:
            return False, f"missing required field {field!r}"
    if record["alr_schema"] != ALR_SCHEMA:
        return False, f"alr_schema must be {ALR_SCHEMA!r}"
    for field in ("alr_id", "request_id", "agent_id", "emitted_at", "finished_at"):
        if not _is_str(record[field]):
            return False, f"{field} must be a string"
    for field in ("emitted_at", "finished_at"):
        if not _is_timestamp(record[field]):
            return False, f"{field} must be an RFC 3339 date-time with an offset"
    for field in ("assigned_at", "started_at"):
        if record.get(field) is not None and not _is_timestamp(record[field]):
            return False, f"{field} must be an RFC 3339 date-time with an offset or null"
    if record["outcome"] not in OUTCOMES:
        return False, f"outcome must be one of {OUTCOMES}"
    tokens = record["tokens"]
    if not isinstance(tokens, dict):
        return False, "tokens must be an object"
    for key in TOKEN_KEYS:
        if key in tokens and (not _is_int(tokens[key]) or tokens[key] < 0):
            return False, f"tokens.{key} must be an integer >= 0"
    if record["cost_usd"] is not None and not _is_number(record["cost_usd"]):
        return False, "cost_usd must be a number or null"
    if not _is_bool(record["cost_is_partial"]):
        return False, "cost_is_partial must be a boolean"
    if record["pricing_source"] not in PRICING_SOURCES:
        return False, f"pricing_source must be one of {PRICING_SOURCES}"
    if not _is_bool(record["synthetic"]):
        return False, "synthetic must be a boolean"

    for field in _RECORD_OPTIONAL_STRINGS:
        value = record.get(field)
        if value is not None and not _is_str(value):
            return False, f"{field} must be a string or null"
    for field in _RECORD_OPTIONAL_COUNTS:
        value = record.get(field)
        if value is not None and (not _is_int(value) or value < 0):
            return False, f"{field} must be an integer >= 0 or null"
    models = record.get("models")
    if models is not None:
        if not isinstance(models, list) or not all(_is_str(m) for m in models):
            return False, "models must be an array of strings or null"
    task_class = record.get("task_class")
    if task_class is not None and not _TASK_CLASS_RE.fullmatch(task_class):
        return False, "task_class does not match the schema pattern"
    tags = record.get("tags")
    if tags is not None:
        if not isinstance(tags, list) or not all(_is_str(t) for t in tags):
            return False, "tags must be an array of strings or null"
        for tag in tags:
            if not _TAG_RE.fullmatch(tag):
                return False, "a tag does not match the schema pattern"
        for key in RESERVED_TAG_KEYS:
            # The schema's maxContains 1 per reserved key (SPEC 2.3: MUST NOT).
            if not reading and sum(1 for tag in tags if tag.startswith(key + ":")) > 1:
                return False, f"tags carry two tags with the reserved key {key}:"
    tool_calls = record.get("tool_calls")
    if tool_calls is not None and not isinstance(tool_calls, list):
        return False, "tool_calls must be an array or null"
    value = record.get("notional_value_usd")
    if value is not None and not _is_number(value):
        return False, "notional_value_usd must be a number or null"
    origin_kind = record.get("origin_kind")
    if origin_kind is not None and origin_kind not in ORIGIN_KINDS:
        return False, f"origin_kind must be one of {ORIGIN_KINDS} or null"
    cost_basis = record.get("cost_basis")
    if cost_basis is not None and cost_basis not in COST_BASES:
        return False, f"cost_basis must be one of {COST_BASES} or null"
    attempt = record.get("attempt")
    if attempt is not None and (not _is_int(attempt) or attempt < 1):
        return False, "attempt must be an integer >= 1 or null"
    turn_index = record.get("turn_index")
    if turn_index is not None and (not _is_int(turn_index) or turn_index < 1):
        return False, "turn_index must be an integer >= 1 or null"
    space = record.get("turn_index_space")
    if space is not None and (not _is_str(space) or not space):
        return False, "turn_index_space must be a non-empty string or null"
    if record.get("parent_request_id") == "":
        return False, "parent_request_id must be a non-empty string or null"
    parent_inclusion = record.get("parent_inclusion")
    if parent_inclusion is not None and parent_inclusion not in PARENT_INCLUSIONS:
        return False, f"parent_inclusion must be one of {PARENT_INCLUSIONS} or null"
    share = record.get("cost_share_usd")
    if share is not None and (not _is_number(share) or share < 0):
        return False, "cost_share_usd must be a number >= 0 or null"
    if share is not None and parent_inclusion != "cost_in_parent" and not reading:
        # The schema's const: a share is only for a cost_in_parent child.
        return False, "cost_share_usd needs parent_inclusion cost_in_parent"
    allocation = record.get("cost_allocation")
    if allocation is not None and (not _is_str(allocation) or not allocation):
        return False, "cost_allocation must be a non-empty string or null"
    if allocation is not None and not _is_number(record["cost_usd"]) and not _is_number(share):
        # The schema's anyOf: an allocation qualifies a cost or a share.
        return False, "cost_allocation needs a numeric cost_usd or cost_share_usd"
    supersedes = record.get("supersedes")
    if supersedes == "":
        return False, "supersedes must be a non-empty string or null"
    if supersedes is not None and supersedes == record["alr_id"]:
        return False, "supersedes must not name the record itself"
    provider = record.get("provider")
    if provider is not None and (not _is_str(provider) or not provider):
        return False, "provider must be a non-empty string or null"
    credential = record.get("credential")
    if credential is not None:
        if not isinstance(credential, dict):
            return False, "credential must be an object or null"
        kind = credential.get("kind")
        if kind is not None and kind not in CREDENTIAL_KINDS:
            return False, f"credential.kind must be one of {CREDENTIAL_KINDS} or null"
        for member in ("id", "label"):
            value = credential.get(member)
            if value is not None and (not _is_str(value) or not value):
                return False, f"credential.{member} must be a non-empty string or null"
        if credential.get("id") is None and credential.get("label") is None:
            return False, "credential must carry an id or a label"
    return True, ""


def record_notes(record: dict[str, Any]) -> list[str]:
    """What a consumer SHOULD report about a READABLE record's cost fields.

    These records are read (``readable_record``), and neither figure is
    ever added: a share on a record that is not read as ``cost_in_parent``
    is ignored (``validate_record`` refuses one whose ``parent_inclusion``
    is not ``cost_in_parent``; one that says ``cost_in_parent`` with no
    ``parent_request_id`` is valid and read as ``separate``), and so is a
    number in ``cost_usd`` on a ``cost_in_parent`` record (valid, so files
    written before that rule stay readable). Returns one line per case, or
    an empty list.
    """
    notes = []
    inclusion = record.get("parent_inclusion") if record.get("parent_request_id") else None
    if inclusion != "cost_in_parent" and record.get("cost_share_usd") is not None:
        notes.append("cost_share_usd on a record that is not cost_in_parent: ignored")
    if inclusion == "cost_in_parent" and _is_number(record.get("cost_usd")):
        notes.append("a number in cost_usd on a cost_in_parent record: never added")
    return notes


def validate_grade(event: Any) -> tuple[bool, str]:
    """Validate an ``alr-grade/0.1`` event dict; returns ``(ok, reason)``."""
    if not isinstance(event, dict):
        return False, "grade event must be an object"
    for field in ("alr_schema", "grade_id", "request_id", "grade", "grader", "graded_at"):
        if field not in event:
            return False, f"missing required field {field!r}"
    if event["alr_schema"] != GRADE_SCHEMA:
        return False, f"alr_schema must be {GRADE_SCHEMA!r}"
    for field in ("grade_id", "request_id", "grader", "graded_at"):
        if not _is_str(event[field]):
            return False, f"{field} must be a string"
    if not _is_timestamp(event["graded_at"]):
        return False, "graded_at must be an RFC 3339 date-time with an offset"
    if not _is_int(event["grade"]) or not 1 <= event["grade"] <= 5:
        return False, "grade must be an integer 1..5"
    comment = event.get("comment")
    if comment is not None and not _is_str(comment):
        return False, "comment must be a string or null"
    return True, ""


def validate_cost_correction(event: Any) -> tuple[bool, str]:
    """Validate an ``alr-cost/0.1`` event dict; returns ``(ok, reason)``."""
    if not isinstance(event, dict):
        return False, "cost correction must be an object"
    for field in (
        "alr_schema",
        "correction_id",
        "request_id",
        "cost_usd",
        "reason",
        "occurred_at",
    ):
        if field not in event:
            return False, f"missing required field {field!r}"
    if event["alr_schema"] != COST_SCHEMA:
        return False, f"alr_schema must be {COST_SCHEMA!r}"
    for field in ("correction_id", "request_id", "reason", "occurred_at"):
        if not _is_str(event[field]):
            return False, f"{field} must be a string"
    if not _is_timestamp(event["occurred_at"]):
        return False, "occurred_at must be an RFC 3339 date-time with an offset"
    if not _is_number(event["cost_usd"]):
        return False, "cost_usd must be a number (never null in a correction)"
    source = event.get("source")
    if source is not None and not _is_str(source):
        return False, "source must be a string or null"
    alr_id = event.get("alr_id")
    if alr_id is not None and (not _is_str(alr_id) or not alr_id):
        return False, "alr_id must be a non-empty string or null"
    cost_basis = event.get("cost_basis")
    if cost_basis is not None and cost_basis not in COST_BASES:
        return False, f"cost_basis must be one of {COST_BASES} or null"
    return True, ""


def validate_tag_event(event: Any) -> tuple[bool, str]:
    """Validate an ``alr-tag/0.1`` event dict; returns ``(ok, reason)``."""
    if not isinstance(event, dict):
        return False, "tag event must be an object"
    for field in ("alr_schema", "tag_id", "tag", "action", "request_id", "tagged_by", "tagged_at"):
        if field not in event:
            return False, f"missing required field {field!r}"
    if event["alr_schema"] != TAG_SCHEMA:
        return False, f"alr_schema must be {TAG_SCHEMA!r}"
    for field in ("tag_id", "tag", "request_id", "tagged_by", "tagged_at"):
        if not _is_str(event[field]):
            return False, f"{field} must be a string"
    if not _TAG_RE.fullmatch(event["tag"]):
        return False, "tag does not match the schema pattern"
    if event["action"] not in TAG_ACTIONS:
        return False, f"action must be one of {TAG_ACTIONS}"
    if not _is_timestamp(event["tagged_at"]):
        return False, "tagged_at must be an RFC 3339 date-time with an offset"
    alr_id = event.get("alr_id")
    if alr_id is not None and (not _is_str(alr_id) or not alr_id):
        return False, "alr_id must be a non-empty string or null"
    reason = event.get("reason")
    if reason is not None and not _is_str(reason):
        return False, "reason must be a string or null"
    return True, ""


SESSION_SCHEMA = "alr-session/0.1"

_SESSION_REQUIRED = (
    "alr_schema",
    "session_id",
    "agent_id",
    "harness",
    "seq",
    "prev_seq",
    "effective_from_turn",
    "from",
    "to",
    "cause",
    "changed_at",
)


def _session_state_reason(side: str, state: Any) -> str:
    """Why a session event's ``from`` or ``to`` state is refused, else ``""``."""
    if not isinstance(state, dict):
        return f"{side} must be an object"
    for field in ("tags", "emitting"):
        if field not in state:
            return f"{side} is missing required field {field!r}"
    tags = state["tags"]
    if not isinstance(tags, list) or not all(_is_str(t) for t in tags):
        return f"{side}.tags must be an array of strings"
    if not all(_TAG_RE.fullmatch(t) for t in tags):
        return f"a tag in {side}.tags does not match the schema pattern"
    if len(set(tags)) != len(tags):
        return f"{side}.tags holds a tag twice"
    for key in RESERVED_TAG_KEYS:
        if sum(1 for tag in tags if tag.startswith(key + ":")) > 1:
            return f"{side}.tags carry two tags with the reserved key {key}:"
    task_class = state.get("task_class")
    if task_class is not None and not is_task_class(task_class):
        return f"{side}.task_class does not match the schema pattern"
    if not _is_bool(state["emitting"]):
        return f"{side}.emitting must be a boolean"
    return ""


def validate_session_event(event: Any) -> tuple[bool, str]:
    """Validate an ``alr-session/0.1`` event dict; returns ``(ok, reason)``.

    Beyond the schema, the cross-field rule SPEC 3.4 states: a ``prev_seq``
    is less than the event's own ``seq``. A ``prev_seq`` naming a ``seq``
    nobody holds (a gap) is not this document's fault and is accepted.
    """
    if not isinstance(event, dict):
        return False, "session event must be an object"
    for field in _SESSION_REQUIRED:
        if field not in event:
            return False, f"missing required field {field!r}"
    if event["alr_schema"] != SESSION_SCHEMA:
        return False, f"alr_schema must be {SESSION_SCHEMA!r}"
    for field in ("session_id", "agent_id", "harness", "cause"):
        if not _is_str(event[field]) or not event[field]:
            return False, f"{field} must be a non-empty string"
    for field in ("seq", "effective_from_turn"):
        if not _is_int(event[field]) or event[field] < 1:
            return False, f"{field} must be an integer >= 1"
    prev = event["prev_seq"]
    if prev is not None and (not _is_int(prev) or prev < 1):
        return False, "prev_seq must be an integer >= 1 or null"
    if prev is not None and prev >= event["seq"]:
        return False, "prev_seq must be less than seq"
    for side in ("from", "to"):
        why = _session_state_reason(side, event[side])
        if why:
            return False, why
    if not _is_timestamp(event["changed_at"]):
        return False, "changed_at must be an RFC 3339 date-time with an offset"
    for field in ("changed_by", "reason"):
        value = event.get(field)
        if value is not None and not _is_str(value):
            return False, f"{field} must be a string or null"
    return True, ""
