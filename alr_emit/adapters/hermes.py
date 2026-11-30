"""Hermes gateway adapter: one alr/0.1 record per completed gateway turn.

Hermes observer hooks are synchronous and run inside the gateway's agent
worker thread, so capture stays synchronous and small: per-API-call
token deltas and tool calls accumulate into a per-turn capture, and the
turn-flush hook builds one record and hands it to a sink callable.

Unit of record: ONE record per completed gateway turn — a turn is one
unit of agent labor at the grain the spec meters. ``request_id`` is
caller-supplied per turn (when the gateway correlates turns to outside
work) or a generated uuid4.

Turn grain: every record for a primary turn carries ``turn_index``, the
1-based ordinal of that turn among the session's turns (per agent id) in
START order (rc-0.1b, the eager index): it is
fixed at the turn's ``pre_llm_call`` (``start_turn``), or, where that hook
did not fire, at the turn's first API or tool call; only a turn seen by
neither takes it at emission. Auxiliary calls never take one. A turn whose
index ``pre_llm_call`` fixed is journalled then (tags in force, native key
``turn_id``) and its record carries those tags and ``turn_index_space:
"eager"``; any other record carries the tags in force at emission and no
marker. ``subagent_start`` also hands the child the parent's tag state. The
installed commands (``/alr-tag``, ``/alr-ctl``, ``/alr-turns``, ``/alr-grade``,
``/alr-help``, ``/alr``) are native plugin
commands (``run_command``): no model call, no turn. A new observer
process continues a session's count: on first sight of a session it
reads the default JSONL sink ONCE (the last 8 MiB, bad lines skipped)
for the highest ``turn_index`` already recorded for it. KNOWN
LIMITATIONS: with a custom ``record_sink`` callable there is nothing to
read back, and a session whose records all lie before the last 8 MiB is
not found, so in both cases a resumed session's count starts again at 1
(and a child turn's derived request id repeats).

Subagents: a ``delegate_task`` child runs as its own session in the
same process, so its turns reach the same hooks. ``subagent_start``
links the child session to its parent; each turn of a linked child is
its own record with ``session_id`` = the ROOT session (the top-level
parent, through any nesting; the Claude Code adapter's convention, so
nothing is counted twice), ``request_id`` = ``<root session>:sub:<child
session>:t<NNNN>`` and ``turn_index`` counted within the CHILD session.
``parent_request_id`` is the request id of the turn of the IMMEDIATE
parent session that was open when the link arrived (that turn's id is
fixed then, so a caller-supplied id given later at flush is not used for
it), with ``parent_inclusion`` = ``separate``: the child's API calls are
its own. The spawning turn is the one ``subagent_start`` names in
``parent_turn_id`` when the observer holds it (open, or emitted and still
remembered); otherwise it is inferred as the parent session's most
recently active open turn and the extension carries ``parent_turn:
"inferred"``. If no parent turn was open, neither field is set and the
extension carries ``parent_turn: "not-open-at-link"``. The immediate
parent session also rides in the extension object ``hermes_subagent``
(SPEC section 5: consumers ignore unknown fields): ``parent_session_id``
and ``child_session_id``.

Auxiliary calls (titling, compression, vision, approval, MoA, ...) fire
``post_auxiliary_call``, never ``post_api_request``. Inside an open turn
their usage folds into that turn; outside one (or after the turn's
record was emitted) each becomes its own record, keyed by the call's
``api_request_id``. Such a record is not a turn: no ``turn_index``. A late
call naming an emitted turn the observer still remembers takes THAT turn's
tags (never a tag set after it); with no turn named, or one not remembered
as emitted, it takes the tags in force at emission.

Orphans: a turn that never sees ``post_llm_call`` (an interrupted turn,
a detached background fork) is flushed by ``on_session_finalize``, by
``subagent_stop`` for a child's turns, at interpreter exit
(``flush_all``), or once it has been idle longer than the turn TTL.

Plugin-host isolation: under ``plugins.isolation: host`` hook kwargs
cross a JSON wire; anything that is not plain data arrives as a
placeholder object. The observer reads only documented scalar fields
and the ``usage`` dict, and ignores anything else.

Provider (SPEC §2.2): the ``provider`` kwarg of ``post_api_request`` and
``post_auxiliary_call`` (Hermes's own id, e.g. ``xai``), mapped to the
OpenTelemetry ``gen_ai.provider.name`` value where one applies (``xai`` ->
``x_ai``) and otherwise kept verbatim. A record carries it only when every
usage-bearing call of its turn named the same one; a call that named none
(or ``custom`` / ``auto``), or two different ones, leave it omitted. The
``provider`` configuration key overrides it; ``credential`` comes only from
configuration (``alr_emit.billing``).

Error posture: a metering failure must NEVER break the gateway's reply
path. Every capture, build, and sink failure is swallowed with a
one-line note on stderr — a missed record is an accounting gap, not an
incident.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from alr_emit.jsonl import parse_line
from alr_emit.costmap import map_cost, resolve_cost_basis
from alr_emit.display import clean, exception_detail
from alr_emit import billing, commands, taghook
from alr_emit.record import TOKEN_KEYS, build_record, utc_now_iso
from alr_emit.sink import JsonlSink, Sink

HARNESS = "hermes"
# The project directory for Hermes when the session gives none (its project config and tags).
ENV_PROJECT_DIR = "ALR_EMIT_PROJECT_DIR"
RUNTIME = "gateway"

# Idle seconds after which an open turn is flushed as an orphan.
ENV_TURN_TTL = "ALR_EMIT_HERMES_TURN_TTL_S"
DEFAULT_TURN_TTL_S = 3600.0
# How many emitted turn ids are remembered, so late auxiliary usage for
# an already-emitted turn becomes its own record (with that turn's tags)
# instead of an orphan.
_FLUSHED_MEMORY = 1024

# Most of the sink's tail read once per session to continue its turn count.
_RESUME_TAIL_BYTES = 8 * 1024 * 1024

# Extension object a linked child's record carries (SPEC section 5).
EXTENSION_FIELD = "hermes_subagent"

# Hermes hook usage payload field -> alr/0.1 token counter.
_TOKEN_FIELDS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_tokens",
    "cache_write": "cache_write_tokens",
    "reasoning": "reasoning_tokens",
}


def _note(message: str) -> None:
    try:
        print(f"alr-emit-hermes: {clean(message)}", file=sys.stderr)
    except Exception:
        pass  # even the note must not raise into the gateway


def _as_nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _as_str(value: Any) -> str:
    """A hook id field as a string; anything else (None, a placeholder) is ''."""
    return value if isinstance(value, str) else ""


def resolve_turn_ttl(value: Any = None) -> float | None:
    """Turn TTL in seconds: arg > ``$ALR_EMIT_HERMES_TURN_TTL_S`` > 3600.

    A value <= 0 disables the TTL flush; an unparseable value means the
    default (a misconfigured environment must never break an emit).
    """
    raw = value if value is not None else os.environ.get(ENV_TURN_TTL, "").strip()
    if raw in (None, ""):
        return DEFAULT_TURN_TTL_S
    ttl = _as_float(raw)
    if ttl is None or ttl != ttl:  # NaN
        return DEFAULT_TURN_TTL_S
    return ttl if ttl > 0 else None


def _iso_timestamp(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat(
            timespec="milliseconds"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None


@dataclass
class TurnCapture:
    """Accumulated usage for one in-flight gateway turn."""

    turn_id: str
    session_id: str = ""
    model: str = ""
    models: list[str] = field(default_factory=list)
    task_class: str | None = None
    last_seen: float = 0.0
    tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TOKEN_KEYS, 0))
    llm_calls: int = 0
    tool_calls: Counter = field(default_factory=Counter)
    cost_usd: float = 0.0
    started_at: float | None = None
    ended_at: float | None = None
    # Fixed early only when a child links to this turn as its parent.
    request_id: str | None = None
    turn_index: int | None = None
    # True once pre_llm_call fixed the index (and journalled the turn start).
    eager: bool = False
    # The providers the turn's usage-bearing calls named (hook kwarg
    # ``provider``), and whether one of them named none.
    providers: list[str] = field(default_factory=list)
    provider_unknown: bool = False

    def note_model(self, model: Any, *, primary: bool) -> None:
        if not isinstance(model, str) or not model:
            return
        if primary or not self.model:
            self.model = model
        if model not in self.models:
            self.models.append(model)

    def note_provider(self, provider: Any) -> None:
        name = billing.hermes_provider(provider)
        if name is None:
            self.provider_unknown = True
        elif name not in self.providers:
            self.providers.append(name)

    @property
    def provider(self) -> str | None:
        """The turn's provider: the one every call named; None when a call
        named none or two calls named different ones (never guessed)."""
        if self.provider_unknown or len(self.providers) != 1:
            return None
        return self.providers[0]

    def note_times(self, started_at: Any, ended_at: Any) -> None:
        started = _as_float(started_at)
        if started is not None and (self.started_at is None or started < self.started_at):
            self.started_at = started
        ended = _as_float(ended_at)
        if ended is not None and (self.ended_at is None or ended > self.ended_at):
            self.ended_at = ended

    def add_usage(self, usage: Any, *, xai: bool = False) -> None:
        """Sum one call's usage. ``xai`` (the call's provider or model names xAI,
        ``billing.xai_usage``): its reasoning tokens are reported beside the output tokens
        and billed at the output rate, so they are added into ``output`` as well (``reasoning``
        stays the breakdown). A ``cost_in_usd_ticks`` in the usage (xAI's billed figure, USD x
        10^10) is read when no ``cost_usd`` is."""
        values = usage if isinstance(usage, dict) else {}
        call = {counter: _as_nonnegative_int(values.get(hook_field))
                for counter, hook_field in _TOKEN_FIELDS.items()}
        if xai:
            billing.fold_xai_reasoning(call)
        for counter, value in call.items():
            self.tokens[counter] += value
        self.llm_calls += _as_nonnegative_int(values.get("request_count", 1))
        cost = _as_float(values.get("cost_usd"))
        if cost is None:
            ticks = values.get("cost_in_usd_ticks")
            if isinstance(ticks, int) and not isinstance(ticks, bool) and ticks > 0:
                cost = ticks / 10**10
        if cost is not None and cost > 0:
            self.cost_usd += cost


@dataclass(frozen=True)
class _ChildLink:
    """A delegated child session, the root session it books under, and the
    session that spawned it (recorded, never booked under). ``parent_request_id``
    is the spawning turn's request id, None when no turn was open at link time."""

    root_session_id: str
    child_session_id: str
    parent_session_id: str
    parent_request_id: str | None = None
    parent_inferred: bool = False


@dataclass(frozen=True)
class _Emitted:
    """What the observer remembers of a flushed turn: its record's request id
    (None while the record is being built, or when none was emitted) and the
    tags that record carried (a late auxiliary record takes them)."""

    request_id: str | None = None
    tags: tuple[str, ...] = ()


class AlrEmitObserver:
    """Gateway-side observer accumulating turns and emitting alr/0.1 records.

    Wire these hooks into the gateway's observer surface (the shipped
    plugin shim does):

    - ``capture_api_usage`` on ``post_api_request`` (token deltas, model
      label, optional per-call ``cost_usd`` in the usage payload)
    - ``capture_auxiliary_usage`` on ``post_auxiliary_call``
    - ``capture_tool_call`` on ``post_tool_call``
    - ``flush_turn`` on ``post_llm_call`` (emits the turn's record)
    - ``link_subagent`` on ``subagent_start``
    - ``close_subagent`` on ``subagent_stop`` (flushes the child's
      unflushed turns)
    - ``finalize_session`` on ``on_session_finalize`` (flushes leftovers
      from empty or interrupted turns, the session's children included)
    - ``flush_all`` at shutdown

    ``record_sink`` is any callable accepting a dict (default: the
    built-in JSONL sink). Cost honesty: a gateway-reported cost > 0
    ships as ``pricing_source: "harness_reported"``; absent or zero
    means unmetered — ``cost_usd: null`` + ``pricing_source:
    "unknown"``. This adapter never computes a cost. ``cost_basis``
    (``metered`` / ``api-equivalent``) resolves constructor arg >
    ``$ALR_EMIT_COST_BASIS`` > omitted; it is never guessed.

    ``turn_ttl_s`` (arg > ``$ALR_EMIT_HERMES_TURN_TTL_S`` > 3600; <= 0
    disables) flushes a turn idle that long, checked on every hook
    call. A turn that resumes after its TTL flush continues in a new
    record: split, never double-counted.
    """

    def __init__(
        self,
        *,
        agent_id: str | None = None,
        record_sink: Sink | None = None,
        origin_kind: str = "human",
        harness_version: str | None = None,
        cost_basis: str | None = None,
        turn_ttl_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        project_dir: str | None = None,
        cwd_provider: Callable[[], Any] | None = None,
    ) -> None:
        # Import here keeps resolve_agent_id single-sourced without making
        # this module depend on the claude_code CLI surface at class use.
        from alr_emit.adapters.claude_code import resolve_agent_id

        self.agent_id = resolve_agent_id(agent_id)
        self.record_sink: Sink = record_sink if record_sink is not None else JsonlSink()
        self.origin_kind = origin_kind
        self.harness_version = harness_version
        self.cost_basis = resolve_cost_basis(cost_basis)
        self.turn_ttl_s = resolve_turn_ttl(turn_ttl_s)
        self._clock = clock
        # Where the project config is read from (``.alr/config.toml``): the
        # Hermes session's own working directory (``ctx.session_cwd()``, set by
        # the plugin), else this configured path (arg > $ALR_EMIT_PROJECT_DIR),
        # never the gateway process's directory once a provider is set.
        self.project_dir = project_dir or os.environ.get(ENV_PROJECT_DIR) or None
        self.cwd_provider = cwd_provider
        self.project_skipped: str | None = None  # why the project layer was skipped
        self._turns: dict[str, TurnCapture] = {}
        self._links: dict[str, _ChildLink] = {}
        self._attempts: Counter = Counter()
        self._turn_counts: dict[str, int] = {}
        self._flushed: OrderedDict[str, _Emitted] = OrderedDict()
        self._last_session: str | None = None  # the root session a command applies to
        self._lock = threading.RLock()

    # ------------------------------------------------------------ helpers

    def _cwd(self) -> str:
        """The directory project config comes from: the ``cwd_provider``'s
        answer, else the configured path, else "" (no project layer). Never the
        gateway process's directory, which is not the session's: with neither
        a provider answer nor a path, the project layer is skipped and the
        reason noted once (``project_skipped``)."""
        if self.cwd_provider is not None:
            try:
                value = self.cwd_provider()
                if value:
                    return os.fspath(value)
            except Exception as exc:  # noqa: BLE001 - never fail a hook over a directory
                _note(f"session cwd unavailable ({type(exc).__name__})")
        if self.project_dir:
            return os.fspath(self.project_dir)
        reason = ("Hermes gave no session directory" if self.cwd_provider is not None
                  else "this Hermes offers no session directory (ctx.session_cwd)")
        if self.project_skipped is None:
            self.project_skipped = reason
            _note(f"project config skipped: {reason} and ${ENV_PROJECT_DIR} is not set; "
                  "the gateway's own directory is not the session's")
        return ""

    def _open_turn(self, turn_id: str, session_id: str) -> TurnCapture:
        """The open capture for ``turn_id`` (created on first sight); lock held."""
        turn = self._turns.get(turn_id)
        if turn is None:
            turn = self._turns[turn_id] = TurnCapture(turn_id=turn_id, session_id=session_id)
        if session_id and not turn.session_id:
            turn.session_id = session_id
        turn.last_seen = self._clock()
        return turn

    def _expire_idle_turns(self) -> None:
        """Flush every turn idle longer than the TTL (called on each hook)."""
        if self.turn_ttl_s is None:
            return
        try:
            cutoff = self._clock() - self.turn_ttl_s
            with self._lock:
                expired = [
                    self._turns.pop(turn_id)
                    for turn_id, turn in list(self._turns.items())
                    if turn.last_seen < cutoff
                ]
            for turn in sorted(expired, key=lambda t: t.started_at or 0.0):
                self._emit(turn)
        except Exception as exc:
            _note(f"TTL flush failed ({exception_detail(exc)}); skipping")

    def _root_of(self, session_id: str) -> str | None:
        link = self._links.get(session_id)
        return link.root_session_id if link is not None else None

    def _resume_count(self, session_id: str) -> int:
        """Highest ``turn_index`` the default sink already holds for the session.

        A custom sink callable cannot be read back: 0. Any failure is
        swallowed (the count then starts at 1). Lock held.
        """
        sink = self.record_sink
        if not isinstance(sink, JsonlSink):
            return 0
        try:
            link = self._links.get(session_id)
            root = link.root_session_id if link is not None else session_id
            child = session_id if link is not None else None
            with sink.path.open("rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                start = max(0, size - _RESUME_TAIL_BYTES)
                fh.seek(start)
                data = fh.read()
            # "\n" only: the sink writes non-ASCII raw, and str.splitlines()
            # would also split inside a string at U+2028, U+0085 and the like.
            lines = data.decode("utf-8", errors="replace").split("\n")
            if start > 0:
                lines = lines[1:]  # the first line is cut mid-way
            best = 0
            for line in lines:
                doc, _ = parse_line(line.encode("utf-8"))
                if doc is None or doc.get("alr_schema") != "alr/0.1":
                    continue
                index = doc.get("turn_index")
                if not isinstance(index, int) or isinstance(index, bool):
                    continue
                if (
                    doc.get("harness") != HARNESS
                    or doc.get("agent_id") != self.agent_id
                    or doc.get("session_id") != root
                ):
                    continue
                ext = doc.get(EXTENSION_FIELD)
                if (ext.get("child_session_id") if isinstance(ext, dict) else None) != child:
                    continue
                best = max(best, index)
            return best
        except FileNotFoundError:
            return 0
        except Exception as exc:
            _note(f"turn count resume failed for session {session_id!r} "
                  f"({exception_detail(exc)}); starting at 1")
            return 0

    def _journal_count(self, session_id: str) -> int:
        """The highest turn the session's journal holds (a custom sink cannot be
        read back, the journal can); 0 on any failure."""
        try:
            turns = taghook.context(HARNESS, session_id, self._cwd()).store().turns_of(
                commands.TURN_LINE)
            return max((x["n"] for x in turns), default=0)
        except Exception:  # noqa: BLE001 - the count then rests on the sink alone
            return 0

    def _take_turn_index(self, turn: TurnCapture) -> int | None:
        """The capture's ``turn_index``, assigned on first call; lock held.

        None for a capture with no session (a turn_index needs a session_id).
        """
        if turn.turn_index is not None:
            return turn.turn_index
        session_id = turn.session_id
        if not session_id:
            return None
        if session_id not in self._turn_counts:
            self._turn_counts[session_id] = max(self._resume_count(session_id),
                                                self._journal_count(session_id))
        self._turn_counts[session_id] += 1
        turn.turn_index = self._turn_counts[session_id]
        return turn.turn_index

    def _child_request_id(self, link: _ChildLink, turn_index: int) -> str:
        return f"{link.root_session_id}:sub:{link.child_session_id}:t{turn_index:04d}"

    def _pin_parent(
        self, session_id: str, parent_turn_id: str
    ) -> tuple[str | None, bool]:
        """The spawning turn's request id and whether it was inferred; lock held.

        The turn the hook names (``parent_turn_id``), open or emitted and
        still remembered; failing that, the session's most recently active
        open turn (inferred); failing that, (None, False).
        """
        if parent_turn_id:
            if parent_turn_id in self._turns:
                return self._pin_turn(self._turns[parent_turn_id], session_id), False
            emitted = self._flushed.get(parent_turn_id)
            if emitted is not None and emitted.request_id:
                return emitted.request_id, False
        open_turns = [t for t in self._turns.values() if t.session_id == session_id]
        if not open_turns:
            return None, False
        turn = max(open_turns, key=lambda t: t.last_seen)
        return self._pin_turn(turn, session_id), True

    def _pin_turn(self, turn: TurnCapture, session_id: str) -> str:
        """Fix and return an open turn's request id; lock held.

        A child's turn also takes its ``turn_index`` now, since its
        derived request id carries it.
        """
        if turn.request_id is None:
            link = self._links.get(turn.session_id or session_id)
            if link is not None:
                index = self._take_turn_index(turn)
                turn.request_id = self._child_request_id(link, index or 1)
            else:
                turn.request_id = str(uuid.uuid4())
        return turn.request_id

    # ------------------------------------------------------------ capture

    def capture_api_usage(
        self,
        *,
        turn_id: Any = "",
        session_id: Any = "",
        usage: Any = None,
        model: Any = "",
        started_at: Any = None,
        ended_at: Any = None,
        provider: Any = None,
        **_: Any,
    ) -> None:
        """Sum one API call's token deltas (and any reported cost) into the turn."""
        self._expire_idle_turns()
        turn_id, session_id = _as_str(turn_id), _as_str(session_id)
        if not turn_id:
            return
        try:
            with self._lock:
                self._flushed.pop(turn_id, None)  # a turn resumed after a TTL flush
                turn = self._open_turn(turn_id, session_id)
                self._take_turn_index(turn)  # start order, if pre_llm_call did not fix it
                self._note_root(turn.session_id)
                turn.note_model(model, primary=True)
                turn.note_provider(provider)
                turn.add_usage(usage, xai=billing.xai_usage(provider, model))
                turn.note_times(started_at, ended_at)
        except Exception as exc:
            _note(f"usage capture failed for turn {turn_id!r} ({exception_detail(exc)}); skipping")

    def capture_auxiliary_usage(
        self,
        *,
        turn_id: Any = "",
        session_id: Any = "",
        api_request_id: Any = "",
        aux_task: Any = "",
        usage: Any = None,
        model: Any = "",
        response_model: Any = None,
        started_at: Any = None,
        ended_at: Any = None,
        provider: Any = None,
        **_: Any,
    ) -> None:
        """Book one auxiliary-call attempt (``post_auxiliary_call``).

        No usage (the attempt raised, or was handed back as a stream)
        books nothing. Inside an open or not-yet-seen turn the usage
        folds into that turn; outside a turn, or for a turn whose record
        was already emitted, the attempt is emitted at once as its own
        record with ``request_id`` = the call's ``api_request_id``. That
        record takes the tags of the emitted turn it names, when the
        observer still remembers that turn; otherwise the tags in force now.
        """
        self._expire_idle_turns()
        if not isinstance(usage, dict):
            return
        turn_id, session_id = _as_str(turn_id), _as_str(session_id)
        call_model = _as_str(response_model) or _as_str(model)
        try:
            with self._lock:
                if turn_id and turn_id not in self._flushed:
                    turn = self._open_turn(turn_id, session_id)
                    turn.note_model(call_model, primary=False)
                    turn.note_provider(provider)
                    turn.add_usage(usage, xai=billing.xai_usage(provider, call_model))
                    turn.note_times(started_at, ended_at)
                    return
                own_turn = self._flushed.get(turn_id) if turn_id else None
                if own_turn is not None and own_turn.request_id is None:
                    own_turn = None  # no record emitted for it: no tags to take
            request_id = _as_str(api_request_id) or None
            single = TurnCapture(
                turn_id=request_id or "", session_id=session_id, last_seen=self._clock()
            )
            task = _as_str(aux_task)
            single.task_class = f"aux:{task}" if task else "aux"
            single.note_model(call_model, primary=True)
            single.note_provider(provider)
            single.add_usage(usage, xai=billing.xai_usage(provider, call_model))
            single.note_times(started_at, ended_at)
        except Exception as exc:
            _note(f"auxiliary capture failed ({exception_detail(exc)}); skipping")
            return
        self._emit(
            single,
            request_id=request_id,
            count_attempt=request_id is not None,
            standalone=True,
            own_turn=own_turn,
        )

    def capture_tool_call(
        self,
        *,
        turn_id: Any = "",
        session_id: Any = "",
        tool_name: Any = "",
        **_: Any,
    ) -> None:
        """Count one tool invocation under the turn.

        A tool event for a turn whose record was already emitted is
        dropped, as ``capture_auxiliary_usage`` does: reopening the turn
        would emit a spurious zero-token record later. Its count is lost
        (an accounting gap, never a double count).
        """
        self._expire_idle_turns()
        turn_id, session_id, tool_name = (
            _as_str(turn_id), _as_str(session_id), _as_str(tool_name)
        )
        if not turn_id or not tool_name:
            return
        try:
            with self._lock:
                if turn_id in self._flushed:
                    return
                turn = self._open_turn(turn_id, session_id)
                self._take_turn_index(turn)
                turn.tool_calls[tool_name] += 1
        except Exception as exc:
            _note(f"tool capture failed for turn {turn_id!r} ({exception_detail(exc)}); skipping")

    def _note_root(self, session_id: str) -> None:
        """Remember the latest root session (lock held): a native command names none."""
        if session_id and session_id not in self._links:
            self._last_session = session_id

    def start_turn(self, *, turn_id: Any = "", session_id: Any = "", **_: Any) -> None:
        """Fix a turn's ``turn_index`` at its start (``pre_llm_call``) and journal it.

        Idempotent: a second ``pre_llm_call`` for the same turn changes nothing.
        A turn already emitted is not reopened.
        """
        self._expire_idle_turns()
        turn_id, session_id = _as_str(turn_id), _as_str(session_id)
        if not turn_id:
            return
        try:
            with self._lock:
                if turn_id in self._flushed:
                    return
                turn = self._open_turn(turn_id, session_id)
                index = self._take_turn_index(turn)
                first = not turn.eager and index is not None
                turn.eager = turn.eager or index is not None
                self._note_root(turn.session_id)
                own = turn.session_id
            if first:
                line = commands.turn_start(taghook.context(HARNESS, own, self._cwd()), index, turn_id)
                if line is None or line.get("prompt_id") not in (None, turn_id):
                    with self._lock:
                        turn.eager = False  # the journal holds another turn's line for n
        except Exception as exc:
            _note(f"turn start failed for turn {turn_id!r} ({exception_detail(exc)}); skipping")

    def run_command(self, name: str, raw: Any = "", *, session_id: Any = None) -> str:
        """Answer one native plugin command (``register_command``): no model call.

        ``raw`` is the argument text; the session is the one the handler names,
        else the latest root session this observer saw.
        """
        try:
            text = raw if isinstance(raw, str) else " ".join(str(x) for x in raw or ())
            parsed = commands.recognize(f"/{name} {text}")
            if parsed is None:
                return "alr: refused (usage): a command is one line; nothing changed"
            sid = _as_str(session_id) or self._last_session
            if not sid and commands.is_help(*parsed):
                # The help screen needs no session: before the first turn it answers too.
                return taghook.answer(HARNESS, "", parsed, cwd=self._cwd(), agent_id=self.agent_id)
            if not sid:
                return ("alr: refused (no_session): no Hermes session has started a turn "
                        "in this process yet; nothing changed")
            records = None
            if parsed[0] == "alr-turns" and isinstance(self.record_sink, JsonlSink):
                records = list(self.record_sink.last_records(HARNESS).values())
            return taghook.answer(HARNESS, sid, parsed, cwd=self._cwd(), records=records,
                                  agent_id=self.agent_id)
        except Exception as exc:
            _note(f"command {name!r} failed ({exception_detail(exc)})")
            return f"alr: refused (internal): {type(exc).__name__}; nothing changed"

    # ---------------------------------------------------------- subagents

    def link_subagent(
        self,
        *,
        parent_session_id: Any = None,
        child_session_id: Any = None,
        parent_turn_id: Any = None,
        **_: Any,
    ) -> None:
        """Link a delegated child session to its root session (``subagent_start``).

        The immediate parent is kept for the record's extension object,
        and the spawning turn is fixed now as the child records'
        ``parent_request_id``: the turn ``parent_turn_id`` names when the
        observer holds it, else the parent session's most recently active
        open turn (marked ``parent_turn: "inferred"``)."""
        self._expire_idle_turns()
        parent, child = _as_str(parent_session_id), _as_str(child_session_id)
        parent_turn = _as_str(parent_turn_id)
        if not parent or not child or parent == child:
            return
        try:
            with self._lock:
                root = self._root_of(parent) or parent
                if root != child:
                    self._links[child] = _ChildLink(
                        root, child, parent, *self._pin_parent(parent, parent_turn)
                    )
        except Exception as exc:
            _note(f"subagent link failed for {child!r} ({exception_detail(exc)}); skipping")
            return
        try:
            taghook.inherit(HARNESS, parent, child, cwd=self._cwd())  # the parent's tag state at spawn
        except Exception as exc:
            _note(f"subagent tag inheritance failed for {child!r} ({exception_detail(exc)}); skipping")

    def close_subagent(self, *, child_session_id: Any = None, **_: Any) -> None:
        """Flush a finished child's unflushed turns (``subagent_stop``)."""
        self._expire_idle_turns()
        child = _as_str(child_session_id)
        if child:
            self._flush_where(lambda turn: turn.session_id == child, "subagent stop")

    # -------------------------------------------------------------- flush

    def _record_for(
        self,
        turn: TurnCapture,
        *,
        request_id: str | None,
        cost_usd: Any,
        standalone: bool = False,
        own_turn: _Emitted | None = None,
    ) -> dict[str, Any] | None:
        reported = _as_float(cost_usd)
        if reported is None:
            reported = turn.cost_usd
        mapped_cost, pricing_source = map_cost(
            reported if reported > 0 else None, HARNESS
        )

        wall_ms = None
        if turn.started_at is not None and turn.ended_at is not None:
            wall_ms = max(0, int((turn.ended_at - turn.started_at) * 1000))

        session_id = turn.session_id or None
        extension = None
        turn_index = parent_request_id = parent_inclusion = None
        with self._lock:
            link = self._links.get(turn.session_id)
            if not standalone:
                turn_index = self._take_turn_index(turn)
            if link is not None:
                extension = {
                    "parent_session_id": link.parent_session_id,
                    "child_session_id": link.child_session_id,
                }
                session_id = link.root_session_id
                if not standalone:
                    if link.parent_request_id is not None:
                        parent_request_id = link.parent_request_id
                        parent_inclusion = "separate"
                        if link.parent_inferred:
                            extension["parent_turn"] = "inferred"
                    else:
                        extension["parent_turn"] = "not-open-at-link"
                    if turn.request_id is None and request_id is None:
                        request_id = self._child_request_id(link, turn_index or 1)
            if turn.request_id is not None:
                if request_id is not None and request_id != turn.request_id:
                    _note(f"turn {turn.turn_id!r}: request id {request_id!r} ignored; a subagent "
                          f"already names this turn as its parent by {turn.request_id!r}")
                request_id = turn.request_id
            parent_session = link.parent_session_id if link is not None else None

        if standalone and own_turn is not None:
            # a late aux call of an emitted turn: that turn's tags, never later ones
            stamp = taghook.TurnStamp(list(own_turn.tags) or None, False, "own_turn")
        elif standalone:
            stamp = taghook.TurnStamp(taghook.tags_now(HARNESS, session_id, self._cwd()), False, "emit")
        else:
            stamp = taghook.turn_stamp(
                HARNESS, turn.session_id or session_id,
                turn_index if turn.eager else None, native_key=turn.turn_id or None,
                cwd=self._cwd(),
                parent=(parent_session, None, None) if parent_session else None)
            if not stamp.emitting:
                return None  # a turn started while metering was stopped: a recorded gap

        record = build_record(
            request_id=request_id or str(uuid.uuid4()),
            agent_id=self.agent_id,
            outcome="ok",
            finished_at=_iso_timestamp(turn.ended_at) or utc_now_iso(),
            cost_usd=mapped_cost,
            pricing_source=pricing_source,
            tokens={k: v for k, v in turn.tokens.items() if v > 0},
            harness=HARNESS,
            harness_version=self.harness_version,
            runtime=RUNTIME,
            origin_kind=self.origin_kind,
            model=turn.model or None,
            models=list(turn.models) if len(turn.models) > 1 else None,
            session_id=session_id,
            started_at=_iso_timestamp(turn.started_at),
            wall_ms=wall_ms,
            llm_calls=turn.llm_calls or None,
            turns=1,
            tool_calls=[
                {"name": name, "count": count}
                for name, count in sorted(turn.tool_calls.items())
            ]
            or None,
            tool_call_count=sum(turn.tool_calls.values()),
            task_class=turn.task_class,
            cost_basis=self.cost_basis,
            turn_index=turn_index,
            parent_request_id=parent_request_id,
            parent_inclusion=parent_inclusion,
            tags=stamp.tags,
            **billing.resolve(turn.provider, cwd=self._cwd()),
        )
        taghook.apply_stamp(record, stamp)
        if extension is not None:
            record[EXTENSION_FIELD] = extension
        return record

    def _emit(
        self,
        turn: TurnCapture,
        *,
        request_id: str | None = None,
        cost_usd: Any = None,
        count_attempt: bool = False,
        standalone: bool = False,
        own_turn: _Emitted | None = None,
    ) -> None:
        """Build and sink one record for a capture already removed from the open set."""
        try:
            if turn.turn_id and not count_attempt:
                with self._lock:
                    self._flushed[turn.turn_id] = _Emitted()
                    while len(self._flushed) > _FLUSHED_MEMORY:
                        self._flushed.popitem(last=False)
            record = self._record_for(
                turn, request_id=request_id, cost_usd=cost_usd, standalone=standalone,
                own_turn=own_turn,
            )
            if record is None:
                return
            if turn.turn_id and not count_attempt:
                with self._lock:
                    self._flushed[turn.turn_id] = _Emitted(
                        record["request_id"], tuple(record.get("tags") or ()))
            if count_attempt and request_id is not None:
                with self._lock:
                    self._attempts[request_id] += 1
                    record["attempt"] = self._attempts[request_id]
        except Exception as exc:
            _note(f"record build failed for turn {turn.turn_id!r} ({exception_detail(exc)}); skipping")
            return
        try:
            self.record_sink(record)
        except Exception as exc:
            _note(
                f"sink failed for request {record.get('request_id')!r} ({exception_detail(exc)}); "
                "record dropped"
            )
            return
        if record.get("turn_index_space"):
            taghook.mark_emitted(HARNESS, turn.session_id, record.get("turn_index"),
                                self._cwd())

    def flush_turn(
        self,
        *,
        turn_id: Any = "",
        session_id: Any = "",
        request_id: Any = None,
        cost_usd: Any = None,
        **_: Any,
    ) -> None:
        """Build and emit one record for a completed turn."""
        self._expire_idle_turns()
        turn_id, session_id = _as_str(turn_id), _as_str(session_id)
        if not turn_id:
            return
        try:
            with self._lock:
                turn = self._turns.pop(turn_id, None)
            if turn is None:
                return
            if session_id and not turn.session_id:
                turn.session_id = session_id
        except Exception as exc:
            _note(f"record build failed for turn {turn_id!r} ({exception_detail(exc)}); skipping")
            return
        self._emit(turn, request_id=_as_str(request_id) or None, cost_usd=cost_usd)

    def _flush_where(self, predicate: Callable[[TurnCapture], bool], why: str) -> None:
        try:
            with self._lock:
                leftovers = [
                    self._turns.pop(turn_id)
                    for turn_id, turn in list(self._turns.items())
                    if predicate(turn)
                ]
            leftovers.sort(key=lambda turn: turn.started_at or 0.0)
            for turn in leftovers:
                self._emit(turn)
        except Exception as exc:
            _note(f"{why} flush failed ({exception_detail(exc)}); skipping")

    def finalize_session(self, *, session_id: Any = "", **_: Any) -> None:
        """Flush turns missed by empty or interrupted turn finalization.

        Also flushes the open turns of every child session booked under
        this one, then forgets those links.
        """
        self._expire_idle_turns()
        session_id = _as_str(session_id)
        if not session_id:
            return
        self._flush_where(
            lambda turn: turn.session_id == session_id
            or self._root_of(turn.session_id) == session_id,
            "session finalize",
        )
        try:
            with self._lock:
                # A later turn of this session (a resume) reads the sink again.
                self._turn_counts.pop(session_id, None)
                for child, link in list(self._links.items()):
                    if link.root_session_id == session_id:
                        del self._links[child]
                        self._turn_counts.pop(child, None)
        except Exception as exc:
            _note(f"session finalize cleanup failed for {session_id!r} ({exception_detail(exc)})")

    def flush_all(self) -> None:
        """Flush every open turn (process shutdown)."""
        self._flush_where(lambda turn: True, "shutdown")
