"""``alr export --redact``: one document with its names replaced by tokens.

Each string that could name a person, a project, a machine or a file is
replaced by a keyed-hash token, by the dashboard's rule (``Redactor.token``:
the same input and the same key give the same token, in every run). The
same value gets the same token in every document, so a reader can still
join a record to its tag events, grades and cost corrections, a plan to its
acceptances, and a project tag to a plan's project. Numbers, booleans, nulls,
timestamps and the shape of each document are kept.

The rule fails closed: a string stays readable only when it is the schema
name, a member of an enumerated word list the package validators define for
that field (outcome, cost basis, and so on), or a plain public model,
provider or harness name. Every other string is a token, and so is the name
of any member the spec does not define (and of every key inside an extension
member, a tool call or an extra token count).

What is replaced, by document type:

- ``alr/0.1``: ``alr_id``, ``supersedes``, ``request_id``, ``parent_request_id``,
  ``agent_id``, ``session_id``, ``conversation_id``, ``chain_id``,
  ``task_class``, ``tags`` (a readable key stays, every value is a token),
  the credential's ``id`` and ``label``, ``billing_basis``, ``cost_allocation``,
  ``pricing_version``, ``runtime``, ``harness_version`` and every string inside
  ``tokens``. The model, provider and harness names stay when they are plain
  public names and become tokens otherwise. Every other string (an extra
  member, a tool call detail) is a token.
- ``alr-tag/0.1``: the ids, the tag (as in a record), ``tagged_by``, ``reason``.
- ``alr-grade/0.1``: the ids, ``grader``, ``comment``.
- ``alr-cost/0.1``: the ids, ``reason``, ``source``.
- ``alr-plan/0.1``: ``project``, ``issued_by``, ``reason``, each task name,
  baseline role and note, and each dropped task.
- ``alr-acceptance/0.1``: ``project``, ``task``, ``accepted_by``, ``evidence``,
  ``reason``.

The result is written in RFC 8785 form (``alr_emit.jcs``), so equal input
and an equal key give equal bytes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from alr_emit import jcs
from alr_emit.dashboard.redact import Redactor
from alr_emit.plans import (
    BASELINE_METHODS,
    CHANGES,
    DROP_CHANGES,
    is_full_date,
    is_timestamp,
)
from alr_emit.record import (
    COST_BASES,
    ORIGIN_KINDS,
    OUTCOMES,
    PARENT_INCLUSIONS,
    PRICING_SOURCES,
    TOKEN_KEYS,
)
from alr_emit.validate import CREDENTIAL_KINDS, TAG_ACTIONS
from alr_emit.viewer import corpus as corpus_mod

Handler = Callable[[Redactor, Any], Any]

# The one value of ``turn_index_space`` the spec names (``commands.INDEX_SPACE``; a test
# pins the two together). Any other spelling is a free word and becomes a token.
TURN_INDEX_SPACES = ("eager",)


def _text(fn: Callable[[Redactor, str], str]) -> Handler:
    """A handler that applies ``fn`` to a string and leaves anything else as it is."""
    def handle(red: Redactor, value: Any) -> Any:
        return fn(red, value) if isinstance(value, str) and value else value
    return handle


def _named(kind: str) -> Handler:
    """A string replaced by the dashboard's value token for ``kind``."""
    return _text(lambda red, v: red.reserved_value(kind, v))


def _token(kind: str) -> Handler:
    return _text(lambda red, v: red.token(kind, v))


def _plain(column: str) -> Handler:
    """A name that stays readable when it is a plain public name."""
    return _text(lambda red, v: red.dict_value(column, v))


def _enum(words: tuple[str, ...]) -> Handler:
    """A word that stays readable only when it is one of ``words``; any other is a token."""
    return _text(lambda red, v: v if v in words else red.reserved_value("enum", v))


def _scrub(red: Redactor, value: Any) -> Any:
    """Every string and every member name inside ``value`` as a token (an extension)."""
    if isinstance(value, str):
        return red.reserved_value("extra", value) if value else value
    if isinstance(value, list):
        return [_scrub(red, v) for v in value]
    if isinstance(value, dict):
        return {red.token("key", k): _scrub(red, v) for k, v in value.items()}
    return value


def _number(red: Redactor, value: Any) -> Any:
    """A number, boolean or null as it is; a string or a container in its place is scrubbed."""
    if isinstance(value, (str, list, dict)):
        return _scrub(red, value)
    return value


def _when(red: Redactor, value: Any) -> Any:
    """A timestamp or a date as it is; any other string in its place is a token."""
    if isinstance(value, str):
        if not value or is_timestamp(value) or is_full_date(value):
            return value
        return red.reserved_value("when", value)
    return _number(red, value)


def _plain_list(column: str) -> Handler:
    inner = _plain(column)

    def handle(red: Redactor, value: Any) -> Any:
        return [inner(red, v) for v in value] if isinstance(value, list) else _scrub(red, value)
    return handle


def _tags(red: Redactor, value: Any) -> Any:
    return [red.tag(t) if isinstance(t, str) and t else t for t in value] \
        if isinstance(value, list) else value


def _tag(red: Redactor, value: Any) -> Any:
    return red.tag(value) if isinstance(value, str) and value else value


def _members(red: Redactor, item: dict[str, Any], handlers: dict[str, Handler]) -> dict[str, Any]:
    """``item`` with each member the spec defines run through its handler; a member it does
    not define is an extension: its name and everything inside it are tokens."""
    return {(k if k in handlers else red.token("key", k)):
            (handlers[k](red, v) if k in handlers else _scrub(red, v))
            for k, v in item.items()}


def _credential(red: Redactor, value: Any) -> Any:
    if not isinstance(value, dict):
        return _scrub(red, value)
    return _members(red, value, {"id": _token("credential"), "label": _token("credential"),
                                 "kind": _enum(CREDENTIAL_KINDS)})


def _tokens(red: Redactor, value: Any) -> Any:
    """The token counts: the named counts as numbers, anything else an extension."""
    if not isinstance(value, dict):
        return _scrub(red, value)
    return _members(red, value, dict.fromkeys(TOKEN_KEYS, _number))


def _each(handlers: dict[str, Handler]) -> Handler:
    """A handler for a list of objects (or one object): the named members take their
    handler, every other member (name and value) is scrubbed."""
    def one(red: Redactor, item: Any) -> Any:
        return _members(red, item, handlers) if isinstance(item, dict) else _scrub(red, item)

    def handle(red: Redactor, value: Any) -> Any:
        return [one(red, v) for v in value] if isinstance(value, list) else one(red, value)
    return handle


_SCHEMA = _text(lambda red, v: v)        # the document's own schema name, as it is
_NUM = _number
_WHEN = _when

_REQUEST = _token("req")
_ALR = _token("alr")
_PRINCIPAL = _token("principal")
_PROJECT = _named("project")
_TASK = _named("task")


def _handler_tables() -> tuple[dict[str, Handler], ...]:
    """The member handlers of each document type, in one function so the producer inventory
    can name them (tests/test_every_shape_validates.py): the tables hold document-shaped
    literals, and a module-level one has no function name to inventory."""
    _RECORD: dict[str, Handler] = {
        "alr_schema": _SCHEMA,
        "alr_id": _ALR, "supersedes": _ALR, "request_id": _REQUEST, "parent_request_id": _REQUEST,
        "agent_id": _token("agent"), "session_id": _token("session"),
        "conversation_id": _named("conversation"), "chain_id": _named("chain"),
        "task_class": _token("task_class"), "tags": _tags, "credential": _credential,
        "model": _plain("model"), "models": _plain_list("model"), "provider": _plain("provider"),
        "harness": _plain("harness"),
        "harness_version": _named("harness_version"), "runtime": _named("runtime"),
        "billing_basis": _named("billing_basis"), "pricing_version": _named("pricing_version"),
        "cost_allocation": _named("cost_allocation"), "tokens": _tokens, "tool_calls": _scrub,
        "outcome": _enum(OUTCOMES), "pricing_source": _enum(PRICING_SOURCES),
        "origin_kind": _enum(ORIGIN_KINDS), "cost_basis": _enum(COST_BASES),
        "parent_inclusion": _enum(PARENT_INCLUSIONS), "turn_index_space": _enum(TURN_INDEX_SPACES),
        **{k: _WHEN for k in ("emitted_at", "finished_at", "assigned_at", "started_at")},
        **{k: _NUM for k in (
            "cost_usd", "cost_is_partial", "synthetic", "wall_ms", "llm_calls", "turns",
            "tool_call_count", "notional_value_usd", "cost_share_usd", "attempt", "turn_index")},
    }

    _TAG_EVENT: dict[str, Handler] = {
        "alr_schema": _SCHEMA, "action": _enum(TAG_ACTIONS), "tagged_at": _WHEN,
        "tag_id": _token("tagid"), "request_id": _REQUEST, "alr_id": _ALR, "tag": _tag,
        "tagged_by": _PRINCIPAL, "reason": _named("reason"),
    }

    _GRADE: dict[str, Handler] = {
        "alr_schema": _SCHEMA, "grade": _NUM, "graded_at": _WHEN,
        "grade_id": _named("grade_id"), "request_id": _REQUEST, "grader": _PRINCIPAL,
        "comment": _named("comment"),
    }

    _COST: dict[str, Handler] = {
        "alr_schema": _SCHEMA, "cost_usd": _NUM, "occurred_at": _WHEN,
        "cost_basis": _enum(COST_BASES),
        "correction_id": _token("corr"), "request_id": _REQUEST, "alr_id": _ALR,
        "reason": _named("reason"), "source": _named("source"),
    }

    _TASK_MEMBERS: dict[str, Handler] = {
        "task": _TASK, "budget_usd": _NUM, "planned_start": _WHEN, "planned_finish": _WHEN,
        "baseline_method": _enum(BASELINE_METHODS), "change": _enum(CHANGES),
        "baseline_note": _named("note"),
        "human_baseline": _each({"role": _named("role"), "hours": _NUM, "rate_usd": _NUM}),
    }

    _PLAN: dict[str, Handler] = {
        "alr_schema": _SCHEMA, "cost_basis": _enum(COST_BASES), "plan_version": _NUM,
        "issued_at": _WHEN,
        "project": _PROJECT, "issued_by": _PRINCIPAL, "reason": _named("reason"),
        "tasks": _each(_TASK_MEMBERS),
        "dropped_tasks": _each({"task": _TASK, "change": _enum(DROP_CHANGES)}),
    }

    _ACCEPTANCE: dict[str, Handler] = {
        "alr_schema": _SCHEMA, "seq": _NUM, "accepted_at": _WHEN, "withdrawn": _NUM, "grade": _NUM,
        "project": _PROJECT, "task": _TASK, "accepted_by": _PRINCIPAL,
        "evidence": _named("evidence"), "reason": _named("reason"),
    }
    return _RECORD, _TAG_EVENT, _GRADE, _COST, _PLAN, _ACCEPTANCE


_RECORD, _TAG_EVENT, _GRADE, _COST, _PLAN, _ACCEPTANCE = _handler_tables()

HANDLERS = {
    corpus_mod.RECORD: _RECORD, corpus_mod.TAG: _TAG_EVENT, corpus_mod.GRADE: _GRADE,
    corpus_mod.COST: _COST, corpus_mod.PLAN: _PLAN, corpus_mod.ACCEPTANCE: _ACCEPTANCE,
}


class RedactionFailed(Exception):
    """A document that cannot be written redacted; ``why`` is a fixed phrase."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


def redact_line(red: Redactor, kind: str, raw: bytes) -> bytes:
    """One usable document's line, redacted, in canonical form, with its newline.

    The line is read again as the reader reads it and judged as the same kind
    it was; if it is not (a field that cannot carry a token and stay valid),
    ``RedactionFailed``.
    """
    text = (raw[:-1] if raw.endswith(b"\r") else raw).decode("utf-8")
    try:
        doc = jcs.parse_strict(text)
    except jcs.ParseError:
        raise RedactionFailed("it has no canonical form (a number outside the I-JSON range, "
                              "or a repeated key)") from None
    redacted = _members(red, doc, HANDLERS[kind])
    try:
        line = jcs.canonicalize(redacted).encode("utf-8")
    except jcs.CanonicalizationError:
        raise RedactionFailed("it has no canonical form") from None
    # Read back as the reader reads it: it must be the same kind of usable document.
    again, why = corpus_mod.parse_line(line)
    if again is None:
        raise RedactionFailed(f"the redacted line cannot be read ({why})")
    got, reason = corpus_mod.judge(again)
    if got != kind:
        raise RedactionFailed(f"the redacted line is not a valid {kind} ({reason or got})")
    return line + b"\n"
