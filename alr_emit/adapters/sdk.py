"""SDK adapter: map an Anthropic-SDK-shaped usage object to an alr/0.1 record.

Duck-typed: ``usage`` (and each nested part of it) may expose its fields
as attributes (a response ``usage`` object) or as dict keys. Absent
counters default to 0. Cost is only what the caller's harness actually
reported: absent, zero, or non-numeric ``cost_usd`` takes the null path
(``pricing_source: "unknown"``); this adapter never computes one.

Token mapping (the ``Usage`` / ``BetaUsage`` shape of ``anthropic``
0.116 through 1.13):

- ``input_tokens`` / ``output_tokens`` / ``cache_read_input_tokens`` /
  ``cache_creation_input_tokens`` -> ``input`` / ``output`` /
  ``cache_read`` / ``cache_write``;
- ``output_tokens_details.thinking_tokens`` -> ``reasoning``. It is a
  breakdown OF ``output`` (the API counts thinking inside
  ``output_tokens``), never an addition to it;
- beta ``iterations``: a ``compaction`` entry's tokens are documented as
  NOT included in the top-level counters, so they are added to the
  record's tokens, and so are an ``advisor_message`` entry's (a real
  response showed them outside the top-level counters). ``message`` and
  ``fallback_message`` entries are not added (whether the top-level
  counters already include fallback iterations is not settled); the
  models those entries name are listed in ``models``.

Billing facts with no ``alr/0.1`` field ride in one extension object,
``anthropic_usage`` (SPEC section 5: consumers ignore unknown fields),
present only when at least one of them is: ``service_tier``, ``speed``,
``inference_geo``, ``cache_write_5m`` / ``cache_write_1h`` (the
``cache_creation`` split of ``cache_write``), ``server_tool_use``
(``web_search_requests`` / ``web_fetch_requests``, billed per request,
not per token; no cost is derived from them), and ``iterations`` (per
entry: ``type``, ``model`` when named, and its four token counters).

Provider (SPEC §2.2): only what the caller or its client exposes. Pass
``provider=`` (an OpenTelemetry ``gen_ai.provider.name`` value such as
``anthropic`` or ``aws.bedrock``), or ``client=`` the SDK client itself:
its class names the provider (``Anthropic`` -> ``anthropic``,
``AnthropicBedrock`` -> ``aws.bedrock``, ``AnthropicVertex`` ->
``gcp.vertex_ai``; any other class: omitted). Nothing is read from the
client but its type, and no request is made. Neither given: omitted,
unless the ``provider`` configuration key sets one. ``credential`` comes
only from configuration (``alr_emit.billing``).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from alr_emit.costmap import map_cost, resolve_cost_basis
from alr_emit import billing
from alr_emit import tags as alr_tags
from alr_emit.record import build_record, utc_now_iso
from alr_emit.sink import Sink

HARNESS = "anthropic-sdk"
EXTENSION_FIELD = "anthropic_usage"

_COUNTER_MAP = (
    ("input_tokens", "input"),
    ("output_tokens", "output"),
    ("cache_read_input_tokens", "cache_read"),
    ("cache_creation_input_tokens", "cache_write"),
)
_STRING_FACTS = ("service_tier", "speed", "inference_geo")
_SERVER_TOOL_COUNTERS = ("web_search_requests", "web_fetch_requests")
# Iteration types whose tokens the top-level counters do NOT include.
# advisor_message verified on a real 1.13.0 response (2026-10-12);
# fallback_message is unverified and deliberately absent.
_ADDITIVE_ITERATIONS = frozenset({"compaction", "advisor_message"})


def _get(usage: Any, name: str) -> Any:
    if isinstance(usage, dict):
        return usage.get(name)
    return getattr(usage, name, None)


def _count(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _counters(part: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for src, dst in _COUNTER_MAP:
        value = _count(_get(part, src))
        if value:
            out[dst] = value
    return out


def _iterations(usage: Any) -> list[dict[str, Any]]:
    raw = _get(usage, "iterations")
    if not isinstance(raw, (list, tuple)):
        return []
    entries: list[dict[str, Any]] = []
    for item in raw:
        kind = _get(item, "type")
        if not isinstance(kind, str) or not kind:
            continue
        entry: dict[str, Any] = {"type": kind}
        model = _get(item, "model")
        if isinstance(model, str) and model:
            entry["model"] = model
        entry.update(_counters(item))
        entries.append(entry)
    return entries


def _extension(usage: Any, iterations: list[dict[str, Any]]) -> dict[str, Any]:
    ext: dict[str, Any] = {}
    for name in _STRING_FACTS:
        value = _get(usage, name)
        if isinstance(value, str) and value:
            ext[name] = value
    cache_creation = _get(usage, "cache_creation")
    if cache_creation is not None:
        for src, dst in (
            ("ephemeral_5m_input_tokens", "cache_write_5m"),
            ("ephemeral_1h_input_tokens", "cache_write_1h"),
        ):
            value = _count(_get(cache_creation, src))
            if value is not None:
                ext[dst] = value
    server = _get(usage, "server_tool_use")
    if server is not None:
        counts = {
            name: value
            for name in _SERVER_TOOL_COUNTERS
            if (value := _count(_get(server, name))) is not None
        }
        if counts:
            ext["server_tool_use"] = counts
    if iterations:
        ext["iterations"] = iterations
    return ext


def _parse_call(usage: Any, model: str | None) -> tuple[
    dict[str, int], str | None, list[str], dict[str, Any]
]:
    """(tokens, resolved model, every model named, extension) for one usage."""
    tokens = _counters(usage)
    details = _get(usage, "output_tokens_details")
    thinking = _count(_get(details, "thinking_tokens")) if details is not None else None
    if thinking:
        tokens["reasoning"] = thinking

    iterations = _iterations(usage)
    for entry in iterations:
        if entry["type"] in _ADDITIVE_ITERATIONS:
            for key in ("input", "output", "cache_read", "cache_write"):
                if entry.get(key):
                    tokens[key] = tokens.get(key, 0) + entry[key]

    resolved_model = model if model is not None else _get(usage, "model")
    if not isinstance(resolved_model, str) or not resolved_model:
        resolved_model = None
    models: list[str] = [resolved_model] if resolved_model else []
    for entry in iterations:
        name = entry.get("model")
        if name and name not in models:
            models.append(name)
    return tokens, resolved_model, models, _extension(usage, iterations)


def record_from_sdk_usage(
    usage: Any,
    *,
    agent_id: str | None = None,
    model: str | None = None,
    harness_version: str | None = None,
    cost_usd: float | None = None,
    request_id: str | None = None,
    cost_basis: str | None = None,
    attempt: int | None = None,
    session_id: str | None = None,
    turn_index: int | None = None,
    parent_request_id: str | None = None,
    parent_inclusion: str | None = None,
    sink: Sink | None = None,
    provider: str | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Build the alr/0.1 record for one SDK usage object or dict.

    ``request_id`` is caller-supplied or a generated uuid4; ``model``
    falls back to a ``model`` attribute/key on ``usage`` when present.
    ``cost_basis`` resolves arg > ``$ALR_EMIT_COST_BASIS`` > omitted;
    ``attempt`` is the caller's 1-based ordinal for a ``request_id`` it
    runs more than once (each run is distinct work, summed by consumers).
    ``session_id`` lets a caller that runs its own agent loop link the
    loop's per-call records. ``turn_index``, ``parent_request_id`` and
    ``parent_inclusion`` are the spec's turn and parent-link fields,
    validated as ``build_record`` does (``ValueError``; an inclusion needs
    a parent). For a whole turn of several calls use ``SdkSession``. When
    ``sink`` is given the record is also appended to it. ``provider`` /
    ``client``: see the module docstring.
    """
    from alr_emit.adapters.claude_code import resolve_agent_id

    tokens, resolved_model, models, extension = _parse_call(usage, model)
    mapped_cost, pricing_source = map_cost(cost_usd, HARNESS)
    # A cost_in_parent record's cost is inside its parent's: the caller's
    # figure is the record's share of it (``cost_usd`` stays null).
    share = None
    if parent_inclusion == "cost_in_parent" and parent_request_id is not None:
        mapped_cost, share = None, mapped_cost

    record = build_record(
        request_id=request_id or str(uuid.uuid4()),
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=utc_now_iso(),
        cost_usd=mapped_cost,
        pricing_source=pricing_source,
        tokens=tokens,
        harness=HARNESS,
        harness_version=harness_version,
        runtime="sdk",
        model=resolved_model,
        models=models if len(models) > 1 else None,
        session_id=session_id or None,
        cost_basis=resolve_cost_basis(cost_basis),
        attempt=attempt,
        turn_index=turn_index,
        parent_request_id=parent_request_id,
        parent_inclusion=parent_inclusion,
        cost_share_usd=share,
        tags=alr_tags.stamp(HARNESS, session_id or None),
        **billing.resolve(_caller_provider(provider, client)),
    )
    if extension:
        record[EXTENSION_FIELD] = extension
    if sink is not None:
        sink(record)
    return record


_INCLUSIONS = ("separate", "cost_in_parent", "included_in_parent")


def _caller_provider(provider: str | None, client: Any) -> str | None:
    """The caller's ``provider``, else the one its ``client``'s class names."""
    if provider is not None:
        return provider
    return billing.sdk_client_provider(client)


class SdkTurn:
    """One turn of a ``SdkSession``: the API calls of one tool loop.

    Made by ``SdkSession.turn()``. ``add`` once per API call, ``end`` once.
    The turn's clock starts when ``turn()`` was called, so call it before
    the first API request: ``started_at`` is that moment and ``wall_ms``
    runs to ``end()``.
    """

    def __init__(self, session: "SdkSession", index: int) -> None:
        self._session = session
        self.index = index
        self.request_id = f"{session.session_id}:t{index:04d}"
        self._calls: list[tuple[dict[str, int], str | None, list[str], dict[str, Any]]] = []
        self._started_at = datetime.now(timezone.utc)
        self._ended = False

    def add(self, usage: Any, model: str | None = None) -> None:
        """Count one API call (a usage object or dict, as ``record_from_sdk_usage`` takes)."""
        if self._ended:
            raise ValueError(f"turn {self.request_id} has ended; add() after end()")
        self._calls.append(_parse_call(usage, model))

    def end(self, outcome: str = "ok", cost_usd: float | None = None) -> dict[str, Any]:
        """Emit the turn's ONE record and return it.

        A turn with no call of its own (for example one that only ran a
        child loop) still emits a record, with zero tokens and
        ``llm_calls: 0``: turn indexes never skip, and a child's
        ``parent_request_id`` always names a record. ``cost_usd`` is the caller's own figure for the
        turn (never computed here); it is refused when the session links
        its turns ``cost_in_parent`` (the cost then lives in the parent).
        """
        if self._ended:
            raise ValueError(f"turn {self.request_id} has already ended")
        session = self._session
        if cost_usd is not None and session._link_inclusion == "cost_in_parent":
            raise ValueError(
                "this session's turns are cost_in_parent: pass cost_usd to close() "
                "(cost_in_session) or to the parent, not to end()"
            )
        self._ended = True
        session._open_turns.discard(self.index)
        return session._emit_turn(self, outcome, cost_usd)


class SdkSession:
    """Turn-grain emitter for a caller running its own agent loop.

    ``turn = session.turn()`` opens a turn (``turn_index`` 1, 2, ...;
    ``request_id`` ``<session_id>:t<NNNN>``); ``turn.add(usage)`` once per
    API call; ``turn.end()`` emits ONE record: tokens summed over the
    calls (each call's ``iterations`` rules applied per call exactly as
    ``record_from_sdk_usage`` does), ``llm_calls`` the number of calls,
    ``model`` the call model with the most output tokens (ties: first
    seen), ``models`` every model seen when more than one, ``turns: 1``.
    The ``anthropic_usage`` extension is ``{"calls": [...]}``: one object
    per call, in order, holding that call's ``model`` (when known) and
    that call's own extension facts (``service_tier``, ``cache_write_5m``,
    ``iterations``, ... as in ``record_from_sdk_usage``).

    Cost: the caller's own ``cost_usd`` for the turn, via ``map_cost``;
    otherwise null/unknown. The adapter never prices anything. Emitted
    records are also kept in ``session.records``.

    ``child = session.child(parent=turn)`` returns a ``SdkSession`` for a
    sub-loop (default session id ``<session_id>:sub:<n>``), whose turns
    carry ``parent_request_id`` = the spawning turn's ``request_id`` and
    ``parent_inclusion`` (``separate`` by default; ``cost_in_parent`` and
    ``included_in_parent`` allowed). It shares the sink and the record list.
    ``included_in_parent`` says the spawning turn's figures ALREADY hold
    the child's calls, so consumers add none of the child's tokens; a
    turn only sums the calls added to it, so use it only when you also
    added the child's usage to the parent turn. ``separate`` is the safe
    default.

    A session whose cost is one figure for the whole loop is created with
    ``cost_in_session=True``: every turn then carries ``parent_request_id``
    = the session id, ``parent_inclusion: "cost_in_parent"`` and null
    cost, and ``close(cost_usd=...)`` writes the SESSION COST RECORD
    (``request_id`` = the session id, zero tokens, the figure as the
    harness reported it). A session never closed leaves its turns linked
    to a record that does not exist: consumers then read their cost as
    unknown. Children of such a session are ``cost_in_parent`` to the
    spawning turn, whose cost is inside the session figure.
    """

    def __init__(
        self,
        agent_id: str | None = None,
        session_id: str | None = None,
        *,
        sink: Sink | None = None,
        harness_version: str | None = None,
        cost_basis: str | None = None,
        cost_in_session: bool = False,
        provider: str | None = None,
        client: Any = None,
    ) -> None:
        self.agent_id = agent_id
        self.provider = _caller_provider(provider, client)
        self.session_id = session_id or str(uuid.uuid4())
        self.sink = sink
        self.harness_version = harness_version
        self.cost_basis = cost_basis
        self.cost_in_session = bool(cost_in_session)
        self.records: list[dict[str, Any]] = []
        self._turn_count = 0
        self._children = 0
        self._closed = False
        self._started_at = datetime.now(timezone.utc)
        self._parent_request_id: str | None = None
        self._link_inclusion: str | None = None
        self._open_turns: set[int] = set()
        if self.cost_in_session:
            self._parent_request_id = self.session_id
            self._link_inclusion = "cost_in_parent"

    def turn(self) -> SdkTurn:
        """Open a turn; its ``started_at`` is now, so call it before the first API request."""
        if self._closed:
            raise ValueError(f"session {self.session_id} is closed")
        self._turn_count += 1
        self._open_turns.add(self._turn_count)
        return SdkTurn(self, self._turn_count)

    def child(
        self,
        parent: SdkTurn,
        inclusion: str | None = None,
        *,
        session_id: str | None = None,
        agent_id: str | None = None,
    ) -> "SdkSession":
        """A sub-loop session linked to ``parent``, one of this session's turns."""
        if not isinstance(parent, SdkTurn) or parent._session is not self:
            raise ValueError("parent must be a turn of this session")
        if inclusion is None:
            inclusion = "cost_in_parent" if self.cost_in_session else "separate"
        if inclusion not in _INCLUSIONS:
            raise ValueError(f"inclusion must be one of {_INCLUSIONS}, got {inclusion!r}")
        if self.cost_in_session and inclusion == "separate":
            raise ValueError(
                "children of a cost_in_session session are cost_in_parent "
                "(or included_in_parent) to the spawning turn"
            )
        self._children += 1
        kid = SdkSession(
            agent_id if agent_id is not None else self.agent_id,
            session_id or f"{self.session_id}:sub:{self._children}",
            sink=self.sink,
            harness_version=self.harness_version,
            cost_basis=self.cost_basis,
            provider=self.provider,
        )
        kid.records = self.records
        kid._parent_request_id = parent.request_id
        kid._link_inclusion = inclusion
        return kid

    def close(self, cost_usd: float | None = None, outcome: str = "ok") -> dict[str, Any]:
        """Write the session cost record (``cost_in_session=True`` sessions only)."""
        from alr_emit.adapters.claude_code import resolve_agent_id

        if not self.cost_in_session:
            raise ValueError(
                "close() needs SdkSession(cost_in_session=True): a session-level "
                "figure beside turns that carry their own cost would double-count"
            )
        if self._closed:
            raise ValueError(f"session {self.session_id} is already closed")
        if self._open_turns:
            raise ValueError(f"session {self.session_id} has turns still open "
                             f"({sorted(self._open_turns)}): end them before close()")
        self._closed = True
        mapped_cost, pricing_source = map_cost(cost_usd, HARNESS)
        now = datetime.now(timezone.utc)
        record = build_record(
            request_id=self.session_id,
            agent_id=resolve_agent_id(self.agent_id),
            outcome=outcome,
            finished_at=now.isoformat(),
            cost_usd=mapped_cost,
            pricing_source=pricing_source,
            tokens=None,
            harness=HARNESS,
            harness_version=self.harness_version,
            runtime="sdk",
            session_id=self.session_id,
            turns=self._turn_count,
            started_at=self._started_at.isoformat(),
            wall_ms=int((now - self._started_at).total_seconds() * 1000),
            cost_basis=resolve_cost_basis(self.cost_basis),
            tags=alr_tags.stamp(HARNESS, self.session_id),
            **billing.resolve(self.provider),
        )
        self._deliver(record)
        return record

    def _deliver(self, record: dict[str, Any]) -> None:
        self.records.append(record)
        if self.sink is not None:
            self.sink(record)

    def _emit_turn(self, turn: SdkTurn, outcome: str, cost_usd: float | None) -> dict[str, Any]:
        from alr_emit.adapters.claude_code import resolve_agent_id

        tokens: dict[str, int] = {}
        models: list[str] = []
        output_by_model: dict[str, int] = {}
        calls_ext: list[dict[str, Any]] = []
        for call_tokens, call_model, call_models, ext in turn._calls:
            for key, value in call_tokens.items():
                tokens[key] = tokens.get(key, 0) + value
            for name in call_models:
                if name not in models:
                    models.append(name)
            if call_model:
                output_by_model[call_model] = (
                    output_by_model.get(call_model, 0) + call_tokens.get("output", 0)
                )
            entry: dict[str, Any] = {}
            if call_model:
                entry["model"] = call_model
            entry.update(ext)
            calls_ext.append(entry)
        primary = None
        best = -1
        for name, out in output_by_model.items():  # insertion order = first seen
            if out > best:
                primary, best = name, out

        mapped_cost, pricing_source = map_cost(cost_usd, HARNESS)
        now = datetime.now(timezone.utc)
        started = turn._started_at
        record = build_record(
            request_id=turn.request_id,
            agent_id=resolve_agent_id(self.agent_id),
            outcome=outcome,
            finished_at=now.isoformat(),
            cost_usd=mapped_cost,
            pricing_source=pricing_source,
            tokens=tokens,
            harness=HARNESS,
            harness_version=self.harness_version,
            runtime="sdk",
            model=primary,
            models=models if len(models) > 1 else None,
            llm_calls=len(turn._calls),
            turns=1,
            turn_index=turn.index,
            started_at=started.isoformat(),
            wall_ms=int((now - started).total_seconds() * 1000),
            session_id=self.session_id,
            cost_basis=resolve_cost_basis(self.cost_basis),
            parent_request_id=self._parent_request_id,
            parent_inclusion=self._link_inclusion,
            tags=alr_tags.stamp(HARNESS, self.session_id),
            **billing.resolve(self.provider),
        )
        record[EXTENSION_FIELD] = {"calls": calls_ext}
        self._deliver(record)
        return record
