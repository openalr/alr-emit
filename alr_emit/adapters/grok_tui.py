"""Grok Build interactive (TUI) adapter: one alr/0.1 record per turn.

The interactive CLI keeps, per session, a directory
``$GROK_HOME/sessions/<url-encoded cwd>/<session id>/`` holding
``usage.json`` (``session{}`` totals and per-turn ``turns[]``, each turn
with its own ``costUsdTicks``), ``events.jsonl`` (turn and tool stream),
``summary.json`` (``session_kind: subagent`` on a child) and, on a
parent, ``subagents/<child id>/meta.json``. A hook (``Stop`` per turn,
``SubagentStop`` per child, ``SessionEnd`` at exit) tells the emitter which session to read; no hook
payload carries usage or cost.

Records
-------
* One record per real ``turns[]`` entry. Its IDENTITY is Grok's own: ``request_id`` =
  ``<session id>:t<NNNN>`` with Grok's ``turnNumber`` (also carried as
  ``x_grok_turn_number``), whatever numbering ``turn_index`` is in, as records written
  before real-turn numbering already are. Whether a turn is already recorded is decided by
  (session, Grok turn number, end instant) against the record file (``_identify``); a
  recorded turn keeps its record's ``request_id`` and ``turn_index`` (openalr SPEC 2.2,
  ``turn_index`` FIXED at emission). Grok's number is not proven never to repeat within a
  session id (no capture of a resume, compaction, ``/clear`` or fork), so a turn whose number
  the file already holds with another end instant is a different turn:
  ``<session id>:t<NNNN>~<end, UTC>``. ``session_id`` set; a turn record carries no parent
  link. Each turn carries its own reported cost, so the session total is the sum of its
  turn records; there is no session record.
* ``turn_index`` (only it, and ``turn_index_space``, follow our numbering). A session the
  record file holds a turn record of in ``grok-turn-number`` (a producer-defined space), or
  in no stated space (written before records said theirs), keeps Grok's ``turnNumber``;
  any other is numbered by real turns (``eager``): 1, 2, 3, ... counted from Grok's own
  entries in order, a turn the file holds re-anchoring the count on its recorded index.
  Neither the session state nor the journal's position moves it, so a state loss, or a
  re-run with no state, gives every turn the id and index it already has.
* A turn with no model calls, no tokens and no cost emits no record and takes no index. A
  prompt blocked by a ``UserPromptSubmit`` hook (``/alr-tag``) is such a turn: Grok keeps
  it in ``turns[]`` with ``modelCalls`` 0 and an ``events.jsonl`` ``turn_ended {outcome:
  cancelled, cancellation_category: hook_denied}``. (A blocked prompt is recognised by that
  ``hook_denied`` end, or, with no matching end, by being empty.)
* The tag hook's journal gives a turn only its tags, the eager marker and its cancelled or
  pairing marks, joined to the turn by identity (``_journal_map``), never by a number of
  another numbering. A disagreement is noted on stderr and kept where a reader sees it: on
  the record (``x_grok_pairing``) when the turn has one, else on the turn's journal line
  (``pairing``); ``/alr-turns`` shows either.
* Timing (``started_at``, ``wall_ms``, ``tool_call_count``) comes from
  ``events.jsonl``. It has one ``turn_started`` .. ``turn_ended`` span per
  submit, so the k-th span is the k-th journalled submit; a ``turns[]`` entry
  is matched to its span by its end instant (``turn_ended`` within
  ``PAIR_TOLERANCE_S`` of ``endedAt``), searching forward from the place the
  order gives it. A span with no entry (a turn cancelled before Grok wrote any
  usage) is passed over, never shifting later turns: a cancelled one is closed,
  any other noted in the journal. ``turn_number`` cannot be used: it does not
  count a cancelled attempt (1.0.50: three blocked prompts and the next turn
  all carry 1). An entry no span's end matches keeps its place in the order and
  is left without timing rather than given another turn's.
* Cost = ``costUsdTicks`` / 10^10 (ticks are USD x 10^10), as
  ``harness_reported``. A zero figure is "unreported" exactly as in the
  headless adapter (``cost_usd: null``, ``unknown``).
* Tokens use the SAME convention as the headless adapter, where
  ``input`` EXCLUDES cache reads (a headless result's ``total_tokens``
  is input + cache_read + output). The interactive files count cached
  reads INSIDE ``inputTokens`` (``totalTokens`` = input + output), so
  ``input`` = ``inputTokens`` - ``cachedReadTokens`` and ``cache_read`` =
  ``cachedReadTokens``. xAI reports ``reasoningTokens`` BESIDE ``outputTokens`` (the
  completion) and bills them at the output rate, so ``output`` = ``outputTokens`` +
  ``reasoningTokens`` and ``reasoning`` is kept as the breakdown of ``output``.
  (``cacheCreationTokens`` was 0 in every capture; it is carried as
  ``cache_write`` and not subtracted from ``input``.)
* A subagent is a sibling session registered under the parent's
  ``subagents/<child>/meta.json``. Its records are
  ``<parent session>:sub:<child id>:t<NNNN>`` with the parent's
  ``session_id``, no ``turn_index``, ``parent_request_id`` = the parent
  turn that spawned it: the one whose window (``turn_started`` .. ``endedAt``)
  holds the child's ``started_at``, else the one the ``SubagentStart`` hook saw in
  progress, else the first that ended after the child began (the parent session id
  only if none of these is known; Grok writes no session record, so it names
  nothing), and
  ``parent_inclusion: "included_in_parent"``: the parent's ``usage.json``
  already counts the child's calls (measured), so the child's own figures
  are detail and are never added again.
* A fork (``summary.json`` ``session_kind: fork``, with ``parent_session_id`` and
  ``forked_at``) is a new session whose ``usage.json`` begins with byte-equal copies of its
  parent's turns. A turn that ended at or before ``forked_at`` is the parent's: it is never
  booked again (no record, no index, no journal change), and an exact (``endedAt``,
  ``costUsdTicks``) match with one of the parent's own ``usage.json`` turns confirms it. The
  fork's own turns are numbered from 1. Fail closed (``_fork_view``): a missing, malformed or
  self-naming link, or a parent whose turns cannot be read, books no pre-fork turn and is a
  recorded problem (stderr, and ``x_grok_pairing`` on the fork's records or ``pairing`` on its
  unrecorded journal lines); with no usable ``forked_at`` nothing of the session is booked. A
  subagent registered under a fork is walked only if it started after ``forked_at``.
* The first-event guard (``_first_event_guard``): a fork's ``events.jsonl`` starts at its own
  first turn, and a turn ends after it starts, so a ``usage.json`` turn that ended at or before
  the session's first ``turn_started`` is not the session's own. With no fork link in
  ``summary.json`` (none yet, or never), such a turn is held: never booked, and every pass
  notes it (stderr, and ``x_grok_pairing`` or the journal line, where ``/alr-turns`` shows it).
  With no usable first ``turn_started`` (``events.jsonl`` missing, unreadable or holding none)
  every turn of the session is held until one appears. A link that appears later finds the
  held turns pre-fork, so they stay unbooked. The guard holds with a link too: a ``forked_at``
  earlier than the first ``turn_started`` never books a turn that ended before it, and a fork
  whose parent cannot be read is held like one with no link. A turn placed as another
  session's (by the fork view or the guard) that the record file already holds a record of
  (an earlier pass or release booked it) is named as a problem on every pass: that record
  stays and counts twice; nothing is deleted or changed (``_on_record``).

Tags and the eager marker (rc-0.1b): the
``alr-emit-grok-tag`` dispatcher journals every submit at ``UserPromptSubmit``. A root
turn the journal holds takes that line's tags and, in a session on real turns, carries
``turn_index_space: "eager"``; one without (no hook saw it start) takes the tags in force
at emission (``turn_index_space`` is on every turn record either way). A child's
turns inherit: the child's own state written at ``SubagentStart`` (the
parent's state then), else the parent turn's journal line, else the parent's
state now. A turn journalled while metering was stopped (personal profile)
is a recorded gap: no record.

A turn the user cancelled (``events.jsonl`` ``turn_ended {outcome: cancelled}``,
not ``hook_denied``) before Grok reported any usage has no record to wait for: the
emitter closes it in the journal as cancelled (``/alr-turns`` shows ``cancelled``, not
``not yet emitted``) and writes nothing for it. A cancelled turn keeps its journal index
(the next turn's record takes the next one) and never has a record of its own: usage it
did report (an entry Grok closes at the cancel, or when the next prompt arrives) is added
to the next turn's record, and ``x_grok_cancelled_turns`` lists each cancelled turn with its
own figures (so the turn's own are the record's less those), or, when the session ends with no
later turn, booked on its own at ``SessionEnd`` or ``backfill`` as ``interrupted`` with
no ``turn_index``.

Idempotency: a turn already in the sink with the same figures is skipped;
one whose figures changed is restated ONCE (``supersedes``, next
``attempt``); a further change is left alone with a stderr note.
``Stop`` emits the session's turns and its children; ``SubagentStop`` (or the
child's own ``SessionEnd``, whichever comes first) writes the finished child's records at once (its parent's turns wait for the parent's own
``Stop``), with the parent's tags and a link to the parent turn that spawned it, and
takes the child as complete. A child still running at a ``Stop`` is written as partial
and restated once when it has finished; a child already written as complete is never
restated as partial (its ``meta.json`` may lag its stop).
Grok's files are only ever read. Every failure exits 0 with a one-line
stderr note.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from alr_emit.costmap import map_cost, resolve_cost_basis
from alr_emit.display import clean, exception_detail
from alr_emit import atomicfile, billing, commands, hookio, taghook
from alr_emit.record import build_record
from alr_emit.streams import own_streams
from alr_emit.sink import JsonlSink, SinkLockTimeout

HARNESS = "grok-cli"
TICKS_PER_USD = 10**10
PAIR_TOLERANCE_S = 1.0  # events turn_ended vs usage endedAt: 6-8 ms apart in every capture
# Grok's own home, where its session journals are read (default ~/.grok).
ENV_HOME = "GROK_HOME"
# The Grok version written on each record, when --harness-version does not give it.
ENV_HARNESS_VERSION = "ALR_EMIT_HARNESS_VERSION"
TURN_KEY = "x_grok_turn_number"  # Grok's usage turnNumber: a record's turn identity
SPACE_KEY = "turn_index_space"  # openalr: the numbering space turn_index is in
SPACE_REAL_TURNS = commands.INDEX_SPACE  # "eager": real turns 1..n, a command takes none
SPACE_GROK = "grok-turn-number"  # producer-defined: Grok's own usage turnNumber
_UNJOURNALLED = object()  # a submit the journal does not hold
PAIRING_KEY = "x_grok_pairing"  # a record whose turn the journal did not pair cleanly
FORK_CHECK = "fork check: "  # starts the pairing note a failed or held fork check leaves
HELD_CHECK = "turn check: "  # the same, for a session nothing says is a fork (held at its boundary)

__all__ = [
    "HARNESS",
    "locate_session",
    "session_records",
    "emit_records",
    "is_subagent",
    "main",
]



_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~")


def _percent_encode(text: str) -> str:
    """Percent-encode every byte but the unreserved set, as Grok names a session's cwd directory.

    Equal to ``urllib.parse.quote(text, safe="")``; kept local so the package imports no
    networking module.
    """
    return "".join(chr(b) if b in _UNRESERVED else f"%{b:02X}" for b in text.encode("utf-8"))

def _note(message: str) -> None:
    print(f"alr-emit-grok-tui: {clean(message)}", file=sys.stderr)


def grok_home(path: str | os.PathLike[str] | None = None) -> Path:
    """``path`` > ``$GROK_HOME`` > ``~/.grok``."""
    if path:
        return Path(path)
    env = os.environ.get(ENV_HOME)
    return Path(env) if env else Path.home() / ".grok"


def locate_session(
    home: Path, session_id: str, cwds: list[str] | None = None
) -> Path | None:
    """The session directory, or None.

    Tries ``sessions/<url-encoded cwd>/<id>/`` for each cwd, then scans
    ``sessions/*/<id>/`` (fixed depth, no recursion).
    """
    root = home / "sessions"
    for cwd in cwds or []:
        for form in (cwd, cwd.rstrip("/")):
            if form:
                cand = root / _percent_encode(form) / session_id
                if cand.is_dir():
                    return cand
    try:
        for cwd_dir in sorted(root.iterdir()):
            cand = cwd_dir / session_id
            if cwd_dir.is_dir() and cand.is_dir():
                return cand
    except OSError:
        pass
    return None


def _read_json(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _instant(value: Any) -> datetime | None:
    """Parse an RFC 3339 instant with up to nanosecond fractions (truncated to us)."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    head, sep, tail = text.partition(".")
    if sep:
        digits = ""
        for i, ch in enumerate(tail):
            if not ch.isdigit():
                break
            digits += ch
        rest = tail[len(digits):]
        text = f"{head}.{digits[:6].ljust(6, '0')}{rest}"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _safe_id(value: Any) -> bool:
    """A session or child id usable as ONE path component."""
    return (
        isinstance(value, str)
        and bool(value)
        and "/" not in value
        and "\\" not in value
        and ".." not in value
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _tokens(bucket: dict[str, Any]) -> dict[str, int]:
    inp = bucket.get("inputTokens")
    cached = bucket.get("cachedReadTokens")
    inp = inp if _is_int(inp) and inp > 0 else 0
    cached = cached if _is_int(cached) and cached > 0 else 0
    out: dict[str, int] = {}
    uncached = max(inp - cached, 0)
    for key, value in (
        ("input", uncached),
        ("output", bucket.get("outputTokens")),
        ("cache_read", cached),
        ("cache_write", bucket.get("cacheCreationTokens")),
        ("reasoning", bucket.get("reasoningTokens")),
    ):
        if _is_int(value) and value > 0:
            out[key] = value
    # Grok's own client talks to xAI only: xAI reports reasoning beside the completion
    # tokens and bills it at the output rate (``billing.fold_xai_reasoning``).
    return billing.fold_xai_reasoning(out)


def _read_events(sess: Path) -> list[dict[str, Any]]:
    """The ``events.jsonl`` turns in order: ``started`` / ``ended`` instants and ``tools`` count.

    One entry per ``turn_started``, cancelled attempts included; see the
    module docstring for why they are paired by order, not ``turn_number``.
    """
    turns: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    try:
        fh = (sess / "events.jsonl").open(encoding="utf-8")
    except OSError:
        return turns
    with fh:
        for line in fh:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "turn_started":
                current = {"started": _instant(event.get("ts")), "ended": None, "tools": 0,
                           "outcome": None, "category": None}
                turns.append(current)
            elif kind == "tool_started" and current is not None:
                current["tools"] += 1
            elif kind == "turn_ended" and current is not None:
                current["ended"] = _instant(event.get("ts"))
                current["outcome"] = event.get("outcome")
                current["category"] = event.get("cancellation_category")
                current = None
    return turns


def _paired(turn: dict[str, Any], ev: dict[str, Any] | None) -> dict[str, Any]:
    """``ev`` when its ``turn_ended`` matches the turn's ``endedAt``, else nothing.

    A turn with no ``endedAt`` at all (a cancelled one, with no usage reported) has
    nothing to check: its place in the order is the only pairing there is.
    """
    finished = _instant(turn.get("endedAt"))
    if finished is None:
        return ev or {}
    ended = (ev or {}).get("ended")
    if finished is None or ended is None or abs((finished - ended).total_seconds()) > PAIR_TOLERANCE_S:
        return {}
    return ev


def _align(turns: list[Any], events: list[dict[str, Any]]) -> list[int]:
    """The ``events.jsonl`` span of each ``usage.json`` turn entry, by identity.

    ``events.jsonl`` holds one span per submit (blocked and cancelled ones included), so the
    k-th span is the k-th journalled submit. A turn entry is matched to the first span from
    its expected place on whose ``turn_ended`` its ``endedAt`` falls (``PAIR_TOLERANCE_S``):
    a span with no entry (a turn cancelled before Grok wrote any usage) is passed over
    instead of shifting every later turn onto the previous submit. An entry with no matching
    span keeps the place the order gives it."""
    out: list[int] = []
    shift = 0
    nxt = 0
    for i, turn in enumerate(turns):
        k = max(i + shift, nxt)
        finished = _instant(turn.get("endedAt")) if isinstance(turn, dict) else None
        if finished is not None:
            for j in range(k, len(events)):
                ended = events[j].get("ended")
                if ended is not None and abs((finished - ended).total_seconds()) <= PAIR_TOLERANCE_S:
                    k = j
                    break
        out.append(k)
        nxt = k + 1
        shift = k - i
    return out


def _turn_id(request_prefix: str, number: int) -> str:
    return f"{request_prefix}:t{number:04d}"


def _turn_record(
    turn: dict[str, Any],
    ev: dict[str, Any],
    *,
    request_prefix: str,
    session_id: str,
    agent_id: str | None,
    harness_version: str | None,
    cost_basis: str | None,
    parent_request_id: str | None = None,
    partial: bool = False,
    tags: list[str] | None = None,
    cwd: str | None = None,
    index: int | None = None,
    request_id: str | None = None,
) -> dict[str, Any] | None:
    number = turn.get("turnNumber")
    finished = _instant(turn.get("endedAt"))
    if not _is_int(number) or number < 1 or finished is None:
        return None
    from alr_emit.adapters.claude_code import resolve_agent_id

    ticks = turn.get("costUsdTicks")
    figure = ticks / TICKS_PER_USD if _is_int(ticks) else None
    cost_usd, pricing_source = map_cost(figure, HARNESS)

    usage = turn.get("modelUsage")
    models = list(usage) if isinstance(usage, dict) and usage else None
    model = turn.get("primaryModelId") or (models[0] if models else None)
    calls = turn.get("modelCalls")
    tokens = _tokens(turn)
    if _no_activity(turn):
        return None  # a cancelled attempt (a blocked prompt): no call, nothing to record
    started = ev.get("started")
    wall_ms = (
        max(int((finished - started).total_seconds() * 1000), 0)
        if started is not None
        else None
    )
    record = build_record(
        request_id=request_id or _turn_id(request_prefix, number),
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=_iso(finished),
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        cost_is_partial=partial,
        tokens=tokens,
        harness=HARNESS,
        harness_version=harness_version,
        runtime="cli",
        origin_kind="human",
        session_id=session_id,
        model=model if isinstance(model, str) else None,
        models=models,
        started_at=_iso(started),
        wall_ms=wall_ms,
        llm_calls=calls if _is_int(calls) else None,
        tool_call_count=ev["tools"] if "tools" in ev else None,
        cost_basis=resolve_cost_basis(cost_basis),
        turn_index=(index or number) if parent_request_id is None else None,
        parent_request_id=parent_request_id,
        parent_inclusion="included_in_parent" if parent_request_id is not None else None,
        tags=tags,
        # The Grok TUI is xAI's own client: the harness names the provider.
        **billing.resolve(billing.X_AI, cwd=cwd),
    )
    # The turn's identity in Grok's own files: what a restatement must share with the record
    # it replaces (``emit_records``), whatever numbering the request id took.
    record[TURN_KEY] = number
    return record


def _no_activity(turn: dict[str, Any]) -> bool:
    """No model call, no tokens, no cost: nothing to record."""
    return turn.get("modelCalls") == 0 and not _tokens(turn) and not turn.get("costUsdTicks")


def _user_cancelled(ev: dict[str, Any]) -> bool:
    """An ``events.jsonl`` span the user cancelled (Ctrl-C), not a prompt a hook blocked."""
    return ev.get("outcome") == "cancelled" and ev.get("category") != "hook_denied"


# The cancelled turns' usage a record carries, each with its own figures (``_carry``).
CARRIED_KEY = "x_grok_cancelled_turns"


def _carry(record: dict[str, Any], carried: list[tuple[dict[str, Any], str, int | None]]) -> None:
    """Add the usage of cancelled turns (no record of their own) to the next turn's record.

    Tokens and model calls are summed, and the cost is the sum of the known figures, so the
    record's totals hold every token and cent. A known total with any unknown part (the turn's
    own cost or a carried one) is ``cost_is_partial: true``: never a complete figure. With
    every part unknown the cost stays null.
    ``x_grok_cancelled_turns`` lists each cancelled turn with its OWN figures: its Grok
    ``turn_number``, its ``tokens`` (each counter the record carries), ``cost_usd`` (null when
    Grok reported none: it was never added) and ``llm_calls``. The record's figures less the
    listed ones (nothing for a null cost) are the turn's own."""
    tokens = dict(record.get("tokens") or {})
    cost = record.get("cost_usd")
    # A figure is complete only when every part of it is known: the turn's own cost and each
    # carried one. An unknown part (no costUsdTicks, or 0, which is unreported) is never
    # added, and then a known total is a lower bound: cost_is_partial.
    unknown_part = cost is None
    partial = bool(record.get("cost_is_partial"))
    calls = record.get("llm_calls") if _is_int(record.get("llm_calls")) else 0
    models = list(record.get("models") or [])
    listed = []
    for turn, _rid, _n in carried:
        own = _tokens(turn)
        for key, value in own.items():
            tokens[key] = tokens.get(key, 0) + value
        ticks = turn.get("costUsdTicks")
        figure, _ = map_cost(ticks / TICKS_PER_USD if _is_int(ticks) else None, HARNESS)
        if figure is None:
            unknown_part = True
        else:
            cost = figure if cost is None else cost + figure
        turn_calls = turn["modelCalls"] if _is_int(turn.get("modelCalls")) else 0
        calls += turn_calls
        for model in (turn.get("modelUsage") or {}) if isinstance(turn.get("modelUsage"), dict) else ():
            if model not in models:
                models.append(model)
        listed.append({"turn_number": turn.get("turnNumber"), "tokens": own,
                       "cost_usd": figure, "llm_calls": turn_calls})
    record["tokens"] = tokens
    record["cost_usd"] = cost
    if cost is not None:
        record["pricing_source"] = "harness_reported"
        partial = partial or unknown_part   # a known amount with an unknown part: a lower bound
    record["cost_is_partial"] = partial
    record["llm_calls"] = calls or record.get("llm_calls")
    if models:
        record["models"] = models
    record[CARRIED_KEY] = listed


def _hook_blocked(turn: dict[str, Any], ev: dict[str, Any]) -> bool:
    """A prompt a hook blocked (``/alr-*``): Grok keeps it as a cancelled
    attempt, but the tag hook gave it no turn index, so neither does the emitter.
    Without a paired events entry the empty turn itself is the sign."""
    if not _no_activity(turn):
        return False  # it cost something: a real turn whatever the stream says
    return not ev or ev.get("category") == "hook_denied"


def is_subagent(sess: Path) -> bool:
    """Whether the Grok session directory ``sess`` is a subagent's: its ``summary.json``
    says ``session_kind`` is ``subagent``. A missing or unreadable summary, or any other
    kind, is False."""
    summary = _read_json(sess / "summary.json")
    return isinstance(summary, dict) and summary.get("session_kind") == "subagent"


_is_subagent = is_subagent  # the name this module used before it was public


# Characters ``viewer.render.clean`` leaves that still hide or reorder text on one line: the
# Arabic letter mark, zero-width and directional marks, line and paragraph separators, the BOM,
# and lone surrogates (a JSON ``\ud800`` decodes to one, and no UTF-8 stream can carry it).
_HIDDEN = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in (
    (0x061C, 0x061C), (0x200B, 0x200F), (0x2028, 0x2029), (0xFEFF, 0xFEFF),
    (0xD800, 0xDFFF))) + "]")


def _shown(value: Any, limit: int = 80) -> str:
    """``value`` (read from Grok's files) made safe to print on one line and short."""
    from alr_emit.viewer.render import clean

    text = _HIDDEN.sub("?", clean(value))
    return text if len(text) <= limit else text[:limit] + "..."


def _instant_ns(value: Any) -> int | None:
    """An RFC 3339 instant as integer nanoseconds since the epoch, or None.

    Exact to the nanosecond (``_instant`` truncates to microseconds), so an end compared with
    ``forked_at`` is never moved across it by rounding."""
    if not isinstance(value, str) or not value or not value.isascii():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    head, sep, tail = text.partition(".")
    digits = ""
    if sep:
        for ch in tail:
            if ch not in "0123456789":
                break
            digits += ch
        if not digits:
            return None
    try:
        whole = datetime.fromisoformat(head + tail[len(digits):])
    except ValueError:
        return None
    if whole.tzinfo is None:
        whole = whole.replace(tzinfo=timezone.utc)
    seconds = (whole - _EPOCH) // timedelta(seconds=1)
    return seconds * 10**9 + int(digits[:9].ljust(9, "0") or "0")


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FORK_KIND = "fork"  # summary.json session_kind of a session made by /fork
FORK_LINK = ("parent_session_id", "forked_at")  # a fork's summary.json link to its parent


class _Fork:
    """What a forked session may book.

    ``turns``: its ``usage.json`` entries that are its own (in order); ``cut``: ``forked_at``
    in nanoseconds, None when it is unknown (then nothing of the session is booked);
    ``problem``: why a check failed or could not run, None when every check passed;
    ``parent_ok``: whether the parent's turns were read (the copies were checked against
    them); ``held``: the entries placed as the parent's (at or before ``forked_at``, or an
    exact copy after it), never booked."""

    def __init__(self, turns: list[Any], cut: int | None, problem: str | None,
                 parent_ok: bool = False, held: list[Any] | None = None) -> None:
        self.turns = turns
        self.cut = cut
        self.problem = problem
        self.parent_ok = parent_ok
        self.held = held or []

    def owns_child(self, started: Any) -> bool:
        """Whether a subagent registered under the fork started after ``forked_at``: one that
        started at or before it ran in the parent's turn (or cannot be placed) and is not the
        fork's."""
        at = _instant_ns(started)
        return self.cut is not None and at is not None and at > self.cut


def _link_id(value: Any) -> bool:
    """A ``parent_session_id`` usable as ONE path component of the session store."""
    return (_safe_id(value) and value not in (".", "~") and len(value) <= 128
            and value.isprintable() and value.strip() == value)


def _same(a: Any, b: Any) -> bool:
    """Exactly equal: same type and value (``True`` is not ``1``, ``1.0`` is not ``1``)."""
    return type(a) is type(b) and a == b


def _parent_turns(sess: Path, own: str, parent: Any) -> tuple[list[tuple[Any, Any]] | None, str]:
    """The parent's ``usage.json`` turns as (``endedAt``, ``costUsdTicks``), or None and why.

    The parent is looked for only as a session directory of the same store (a sibling under
    the fork's cwd directory, else under another cwd directory, fixed depth) that resolves
    inside the store and is not the fork itself. Nothing is followed further: a fork of a fork
    is checked against its own parent only, so a cycle of forks reads one file."""
    if not _link_id(parent):
        return None, "parent_session_id is missing or malformed"
    if parent in (own, sess.name):
        return None, "parent_session_id names the fork itself"
    store = sess.parent.parent
    try:
        found = None
        if (sess.parent / parent).is_dir():
            found = sess.parent / parent
        else:
            for cwd_dir in sorted(store.iterdir()):
                if cwd_dir.is_dir() and (cwd_dir / parent).is_dir():
                    found = cwd_dir / parent
                    break
        if found is None:
            return None, "the parent session is not in the session store"
        where = found.resolve()
        if where.parent.parent != store.resolve() or where == sess.resolve():
            return None, "the parent session resolves outside the session store or to the fork"
    except (OSError, ValueError, RuntimeError):
        return None, "the parent session cannot be looked up"
    usage = _read_json(found / "usage.json")
    if not isinstance(usage, dict) or not isinstance(usage.get("turns"), list):
        return None, "the parent's usage.json cannot be read"
    return [(t.get("endedAt"), t.get("costUsdTicks")) for t in usage["turns"]
            if isinstance(t, dict)], ""


def _fork_view(sess: Path, own: str, turns: list[Any]) -> _Fork | None:
    """None when the session is not a fork; else the turns it may book.

    A fork's ``usage.json`` begins with copies of its parent's turns. A turn that ended at or
    before ``forked_at`` is the parent's and is never booked here; each is confirmed by an
    exact (``endedAt``, ``costUsdTicks``) match with one of the parent's own turns. A turn
    after ``forked_at`` is the fork's own, unless it exactly matches one of the parent's turns
    (a copy the link misdates): that one is held back too. Fail closed: when the link
    (``parent_session_id``, ``forked_at``) is missing or malformed, or the parent's turns cannot
    be read, no pre-fork turn is booked and the problem is returned; with no usable
    ``forked_at`` no turn of the session is booked at all, as any of them may be the parent's.
    A summary.json that exists but cannot be read is a fork check that cannot run: the same.
    """
    path = sess / "summary.json"
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None  # no summary at all: nothing says it is a fork
    except (OSError, ValueError):
        return _Fork([], None, "summary.json cannot be read; nothing of the session is booked")
    try:
        summary = json.loads(raw.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError included
        return _Fork([], None, "summary.json is not valid UTF-8 JSON; "
                               "nothing of the session is booked")
    if not isinstance(summary, dict):
        return _Fork([], None, "summary.json is not an object; nothing of the session is booked")
    kind = summary.get("session_kind")
    if kind is not None and not isinstance(kind, str):
        return _Fork([], None, "summary.json session_kind is not a string; "
                               "nothing of the session is booked")
    if not ((kind is not None and kind.strip().casefold() == FORK_KIND)
            or any(key in summary for key in FORK_LINK)):
        return None
    cut = _instant_ns(summary.get("forked_at"))
    if cut is None:
        return _Fork([], None, "forked_at is missing or malformed; "
                               "nothing of the session is booked")
    parent_turns, why = _parent_turns(sess, own, summary.get("parent_session_id"))
    problems = [] if parent_turns is not None else [
        f"{why}; the turns ending at or before forked_at are not booked (unconfirmed)"]
    keep: list[Any] = []
    before: list[Any] = []
    copied: list[Any] = []
    after = False
    for turn in turns:
        end = _instant_ns(turn.get("endedAt")) if isinstance(turn, dict) else None
        if end is None:  # it cannot be placed: the fork's only after a turn of the fork's own
            if after:
                keep.append(turn)
            continue
        if end <= cut:
            before.append(turn)
            continue
        after = True
        if parent_turns is not None and any(
                _same(turn.get("endedAt"), e) and _same(turn.get("costUsdTicks"), c)
                for e, c in parent_turns):
            copied.append(turn)
            continue
        keep.append(turn)
    if parent_turns is not None:
        pool = list(parent_turns)
        unmatched = 0
        for turn in before:
            hit = next((j for j, (e, c) in enumerate(pool)
                        if _same(turn.get("endedAt"), e) and _same(turn.get("costUsdTicks"), c)),
                       None)
            if hit is None:
                unmatched += 1
            else:
                pool.pop(hit)
        if unmatched:
            problems.append(f"{unmatched} turn(s) ending at or before forked_at do not match "
                            "the parent's (endedAt, cost); not booked")
    if copied:
        problems.append(f"{len(copied)} turn(s) after forked_at match the parent's "
                        "(endedAt, cost); not booked")
    return _Fork(keep, cut, "; ".join(problems) or None, parent_ok=parent_turns is not None,
                 held=before + copied)


_EVENT_LINE_LIMIT = 1 << 20  # an events.jsonl line longer than this is not read


def _first_turn_start(sess: Path) -> tuple[int | None, str]:
    """The ``ts`` of the session's first ``events.jsonl`` ``turn_started``, in nanoseconds,
    or None and why it cannot be had.

    The first ``turn_started`` in file order. A line that is not one JSON object in UTF-8, or
    is longer than ``_EVENT_LINE_LIMIT``, is passed over; a first ``turn_started`` with no
    usable ``ts`` is no first event (nothing later is put in its place). Passing a line over can
    only move the first event later, which holds more, never less."""
    try:
        fh = (sess / "events.jsonl").open("rb")
    except FileNotFoundError:
        return None, "events.jsonl is missing"
    except OSError:
        return None, "events.jsonl cannot be read"
    try:
        with fh:
            while True:
                line = fh.readline(_EVENT_LINE_LIMIT)
                if not line:
                    return None, "events.jsonl holds no turn_started"
                if len(line) >= _EVENT_LINE_LIMIT and not line.endswith(b"\n"):
                    while line and not line.endswith(b"\n"):  # the rest of an over-long line
                        line = fh.readline(_EVENT_LINE_LIMIT)
                    continue
                try:
                    event = json.loads(line.decode("utf-8"))
                except ValueError:  # UnicodeDecodeError included
                    continue
                if isinstance(event, dict) and event.get("type") == "turn_started":
                    at = _instant_ns(event.get("ts"))
                    if at is None:
                        return None, "the first turn_started in events.jsonl has no usable ts"
                    return at, ""
    except OSError:
        return None, "events.jsonl cannot be read"


def _first_event_guard(sess: Path, turns: list[Any], why_unlinked: str | None
                       ) -> tuple[list[Any], list[Any], str | None]:
    """The entries the session may book, the entries held, and the problem (None: none held).

    An entry whose ``endedAt`` is at or before the session's first ``events.jsonl``
    ``turn_started`` cannot be the session's own turn (a turn ends after it starts), whatever
    ``forked_at`` says: it is held, never booked, and the problem says so on every pass. With
    no confirmed fork link (``why_unlinked`` says why: none, or a parent that cannot be read)
    it may be a copy of another session's turn, and with no first event to compare with
    (``events.jsonl`` missing, unreadable or holding no usable ``turn_started``) every entry is
    held. A confirmed link (``why_unlinked`` None: the parent's turns were read and every copy
    checked against them) books as the fork view decided when there is no first event. An
    entry whose end can be read but not placed to the nanosecond is held too; one with no
    readable end books nothing anyway and is left."""
    first, why = _first_turn_start(sess)
    if first is None:
        held = [t for t in turns if isinstance(t, dict)]
        if why_unlinked is None or not held:
            return turns, [], None
        if why_unlinked == NO_FORK_LINK:  # nothing says it is a fork: say what was held and why
            return [], held, (f"{why}; all {len(held)} turn(s) held ({why_unlinked}, "
                              "so any may be another session's)")
        return [], held, (f"possible fork copy: {why_unlinked} and {why}; "
                          f"all {len(held)} turn(s) held")
    keep: list[Any] = []
    held = []
    for turn in turns:
        if isinstance(turn, dict):
            end = _instant_ns(turn.get("endedAt"))
            if (end is not None and end <= first) or (
                    end is None and _instant(turn.get("endedAt")) is not None):
                held.append(turn)
                continue
        keep.append(turn)
    if not held:
        return turns, [], None
    count = (f"{len(held)} turn(s) ending at or before the session's first turn_started")
    if why_unlinked is None:
        return keep, held, f"{count} are not the fork's own; held"
    if why_unlinked == NO_FORK_LINK:
        return keep, held, f"{count} held ({why_unlinked}, so they may be another session's)"
    return keep, held, f"possible fork copy: {why_unlinked}; {count} held"


NO_FORK_LINK = "no fork link in summary.json yet"
PARENT_UNREAD = "the fork's parent cannot be read"


def _on_record(held: list[Any], request_prefix: str, last: dict[str, dict[str, Any]]
               ) -> list[int]:
    """The Grok turn numbers of ``held`` entries (placed as another session's, never booked
    here) that the record file already holds a record of: the same turn number and end
    instant under this session's request ids. Nothing is changed or deleted."""
    if not held or not last:
        return []
    recorded = _recorded(last.values(), request_prefix)
    out: list[int] = []
    for turn in held:
        number = turn.get("turnNumber") if isinstance(turn, dict) else None
        if _is_int(number) and number not in out and any(
                _ends_match(rec.get("finished_at"), turn.get("endedAt"))
                for rec in recorded.get(number, [])):
            out.append(number)
    return sorted(out)


def session_records(
    sess: Path,
    *,
    session_id: str | None = None,
    children: bool = False,
    agent_id: str | None = None,
    harness_version: str | None = None,
    cost_basis: str | None = None,
    cwd: str | None = None,
    only_child: str | None = None,
    last: dict[str, dict[str, Any]] | None = None,
    final: bool = False,
) -> list[dict[str, Any]]:
    """The turn records of one session directory (and, with ``children``, its subagents).

    ``last`` is the sink's current record per request (``emit_records``' argument): a
    session it already holds under Grok's ``turnNumber`` ids keeps that numbering.

    With ``only_child`` (a subagent that has just stopped) the session's own turns are read
    for their links and tags but not returned, and that child is taken as finished.

    Records are unlinked (no ``attempt``/``supersedes``); ``emit_records``
    chains them to the sink.
    """
    if harness_version is None:
        harness_version = os.environ.get(ENV_HARNESS_VERSION) or None
    sid = session_id or sess.name
    if not _safe_id(sid):
        _note(f"unsafe session id {sid!r}; skipping")
        return []
    return _walk(
        sess, sid, sid, sid, children, agent_id, harness_version, cost_basis, None,
        {sess.resolve()},
        cwd=cwd,
        only_child=only_child,
        last=last,
        final=final,
    )


def sink_numbering(records: Any, session_id: str) -> str | None:
    """The numbering space ``records`` (current records) hold this session's turns in.

    ``SPACE_GROK`` when any turn record of the session states Grok's ``turnNumber`` space, or
    states no space at all (it was written before records said theirs: Grok's numbers then);
    ``SPACE_REAL_TURNS`` when its turn records state another space; None when there is none.
    """
    prefix = f"{session_id}:t"
    found = None
    for rec in records:
        if not (isinstance(rec, dict) and isinstance(rec.get("request_id"), str)
                and rec["request_id"].startswith(prefix)):
            continue
        if rec.get(SPACE_KEY, SPACE_GROK) == SPACE_GROK:
            return SPACE_GROK
        found = SPACE_REAL_TURNS
    return found


def _number_of(request_id: str) -> int | None:
    """The turn number a ``...:tNNNN`` request id ends with."""
    head, sep, tail = request_id.rpartition(":t")
    # ASCII digits only: str.isdigit takes another script's digits (int() reads
    # some as numbers and raises on others), and those are no turn number.
    return int(tail) if sep and tail.isascii() and tail.isdigit() else None


def _ends_match(a: Any, b: Any) -> bool:
    """Two end instants of one turn (``PAIR_TOLERANCE_S``)."""
    x, y = _instant(a), _instant(b)
    return x is not None and y is not None and abs((x - y).total_seconds()) <= PAIR_TOLERANCE_S


def _recorded(records: Any, session_id: str) -> dict[int, list[dict[str, Any]]]:
    """The record file's turn records of a session, by Grok turn number: the record's
    ``x_grok_turn_number``, or, for a record written before it was carried, the number its
    request id ends with (that code took the request id from Grok's ``turnNumber``)."""
    prefix = f"{session_id}:t"
    out: dict[int, list[dict[str, Any]]] = {}
    for rec in records:
        rid = rec.get("request_id") if isinstance(rec, dict) else None
        if not (isinstance(rid, str) and rid.startswith(prefix)):
            continue
        number = rec.get(TURN_KEY)
        if not _is_int(number):
            number = _number_of(rid)
        if _is_int(number):
            out.setdefault(number, []).append(rec)
    return out


_THIS_RUN = "_this_run"  # an identity handed out by this run, not a record in the file


def _identify(turn: dict[str, Any], request_prefix: str,
              recorded: dict[int, list[dict[str, Any]]],
              taken: set[str]) -> tuple[str, dict[str, Any] | None]:
    """A root turn's ``request_id`` and the record file's record of it (None: not recorded).

    The identity is Grok's own turn number (``turnNumber``) with the turn's end instant as
    the second discriminator: a turn the file holds a record of (same number, same end) keeps
    that record's request id. Any other turn's id is ``<session>:t<turnNumber>``; should that
    id already name another turn (Grok's number repeated within one session id), the turn's
    end instant is added to it: ``<session>:t<turnNumber>~<end, UTC>``."""
    number = turn["turnNumber"]
    for rec in reversed(recorded.get(number, [])):
        if _ends_match(rec.get("finished_at"), turn.get("endedAt")):
            return rec["request_id"], (None if rec.get(_THIS_RUN) else rec)
    request_id = _turn_id(request_prefix, number)
    if request_id in taken:
        finished = _instant(turn.get("endedAt"))
        request_id += "~" + finished.strftime("%Y%m%dT%H%M%S.%fZ") if finished else ""
    taken.add(request_id)
    recorded.setdefault(number, []).append(
        {"request_id": request_id, "finished_at": turn.get("endedAt"), _THIS_RUN: True})
    return request_id, None


def _journal_map(own: str, cwd: str | None, turns: list[Any], events: list[dict[str, Any]],
                 spans: list[int], span_of: dict[str, int],
                 recorded_before: bool) -> tuple[str, dict[int, Any]]:
    """The journal's numbering, and the tag hook's journal entry for each ``events.jsonl``
    span: a journalled turn's ``n``, None for a command the hook answered (no key: the journal
    holds no submit there).

    The join is by identity, never by a turn number of another numbering. A journal the hook
    keeps under Grok's own ``turnNumber`` (a session journalled before real-turn numbering)
    names each turn by that number. A real-turn journal holds every submit in order, as
    ``events.jsonl`` holds one span per submit; it is anchored on the last turn an emitter
    bound to its record (``commands.bind_turn``). A journal with no bound turn is the
    session's first submits, unless the record file already holds turns of the session: then
    the journal began after those were recorded (the session state was lost, or the hook came
    later), and it is the session's last submits."""
    mode, submits, bound = taghook.grok_journal(own, cwd)
    if mode == commands.NUMBERING_HARNESS:
        return mode, {spans[i]: turn["turnNumber"] for i, turn in enumerate(turns)
                      if isinstance(turn, dict) and _is_int(turn.get("turnNumber"))}
    offset = None
    for p, n in enumerate(submits):
        if n is not None and bound.get(n) in span_of:
            offset = span_of[bound[n]] - p
    if offset is None:
        offset = 0
        if recorded_before:
            spans_seen = max(len(events), max(spans, default=-1) + 1)
            offset = max(spans_seen - len(submits), 0)
    return mode, {p + offset: n for p, n in enumerate(submits)}


def _walk(
    sess: Path,
    root_session: str,
    request_prefix: str,
    session_label: str,
    children: bool,
    agent_id: str | None,
    harness_version: str | None,
    cost_basis: str | None,
    parent_request_id: str | None,
    seen: set[Path],
    partial: bool = False,
    cwd: str | None = None,
    parent_session: str | None = None,
    only_child: str | None = None,
    last: dict[str, dict[str, Any]] | None = None,
    parent_n: int | None = None,
    final: bool = False,
) -> list[dict[str, Any]]:
    own = sess.name if parent_session is not None else root_session
    usage = _read_json(sess / "usage.json")
    if not isinstance(usage, dict) or not isinstance(usage.get("turns"), list):
        _note(f"{sess}: no usable usage.json; skipping")
        return []
    try:
        events = _read_events(sess)
    except (OSError, ValueError):  # not UTF-8 (UnicodeDecodeError), or cut off mid-read
        # The timing reader refuses the whole stream, so nothing of the session is booked: say
        # so once, with every entry counted (a guard note about some of them would understate).
        problem = (f"events.jsonl unreadable; "
                   f"{sum(1 for t in usage['turns'] if isinstance(t, dict))} turn(s) held")
        _note(f"session {_shown(own)}: {problem}")
        if parent_session is not None:  # a subagent: show it on the spawning turn too
            _note_child_problem(parent_session, parent_n, own, problem, cwd)
        return []
    # A fork's usage.json copies its parent's turns: only the fork's own are read on (every
    # entry point, hook, subagent stop and backfill, comes through here).
    fork = _fork_view(sess, own, usage["turns"])
    turns = usage["turns"] if fork is None else fork.turns
    # A turn ending at or before the session's first turn_started is never its own, whatever the
    # link says (a forked_at earlier than that first turn included).
    if fork is None:
        turns, held, problem = _first_event_guard(sess, turns, NO_FORK_LINK)
    else:
        why = None if fork.parent_ok else PARENT_UNREAD
        turns, held, guard = _first_event_guard(sess, turns, why)
        if fork.cut is None:  # nothing placed by forked_at: the first event places the copies
            held = _first_event_guard(sess, usage["turns"], why)[1]
        problem = "; ".join(p for p in (fork.problem, guard) if p) or None
    # The turns placed as another session's (an earlier record of one counts twice): those the
    # fork view placed, and those ending before the first event. A turn held only because there
    # is no first event is not placed at all, so it is not named.
    placed = (fork.held if fork is not None else []) + (
        held if _first_turn_start(sess)[0] is not None else [])
    again = _on_record(placed, request_prefix, last or {})
    if again:  # an earlier pass (or release) booked a copy: it stays, and it is not silent
        problem = "; ".join(p for p in (problem, (
            "a record written earlier for a copied parent turn stays and counts twice: "
            f"session {_shown(own)} turn(s) {', '.join(str(n) for n in again)}")) if p)
    if problem:
        _note(f"{'fork ' if fork is not None else ''}session {_shown(own)}: {problem}")
    spans = _align(turns, events)
    common = {"request_prefix": request_prefix, "session_id": root_session,
              "agent_id": agent_id, "harness_version": harness_version,
              "cost_basis": cost_basis, "cwd": cwd}
    links = _Links()
    if parent_session is None:
        records, windows, ends, links = _root_turns(
            own, cwd, turns, events, spans, last or {}, only_child is None, common, final=final,
            fork_problem=(f"{FORK_CHECK if fork is not None else HELD_CHECK}{problem}"
                          if problem else None))
    else:
        if problem:  # the child books nothing of what is held: show it on the spawning turn too
            _note_child_problem(parent_session, parent_n, own, problem, cwd)
        records, windows, ends = _child_turns(
            own, cwd, turns, events, spans, parent_session, parent_n,
            parent_request_id, partial, common)
    if not children:
        return records

    meta_root = sess / "subagents"
    try:
        metas = sorted(p for p in meta_root.iterdir() if p.is_dir())
    except OSError:
        return records
    for child_dir in metas:
        meta = _read_json(child_dir / "meta.json")
        if not isinstance(meta, dict):
            continue
        child_id = meta.get("child_session_id") or meta.get("subagent_id") or child_dir.name
        if not _safe_id(child_id):
            _note(f"subagent id {child_id!r} is unsafe; skipping")
            continue
        if only_child is not None and child_id != only_child:
            continue
        if fork is not None and not fork.owns_child(meta.get("started_at")):
            continue  # spawned in the parent's turn (or not placeable): never the fork's
        child_sess = sess.parent / child_id
        if not child_sess.is_dir() or child_sess.resolve() in seen:
            _note(f"subagent {child_id}: session dir not found; skipping")
            continue
        seen.add(child_sess.resolve())
        started = _instant(meta.get("started_at"))
        hooked = taghook.spawn_turn(HARNESS, child_id, cwd) if parent_session is None else None
        parent_link = _spawning_turn(request_prefix, windows, ends, started,
                                     links.request_id(hooked))
        records.extend(
            _walk(
                child_sess, root_session, f"{request_prefix}:sub:{child_id}",
                session_label, True, agent_id, harness_version, cost_basis,
                parent_link, seen,
                partial=meta.get("status") != "completed" and child_id != only_child,
                cwd=cwd,
                parent_session=own,
                last=last,
                parent_n=links.journal_n(parent_link),
            )
        )
    return records


def _note_child_problem(parent_session: str, parent_n: int | None, child: str, problem: str,
                        cwd: str | None) -> None:
    """Keep a subagent's guard problem on the journal line of the parent turn that spawned it
    (``/alr-turns`` shows it there), after any problem that line already holds. No figure is
    touched: the child's held turns are not booked either way."""
    if not _is_int(parent_n):
        return
    text = f"subagent {_shown(child)}: {problem}"
    try:
        line = commands.journal_line(taghook.context(HARNESS, parent_session, cwd), parent_n)
    except Exception:  # noqa: BLE001 - status bookkeeping never fails an emission
        return
    held = line.get("pairing") if isinstance(line, dict) else None
    if isinstance(held, str) and held:
        if text in held:
            return
        text = f"{held}; {text}"
    taghook.note_pairing(HARNESS, parent_session, parent_n, text, cwd)


class _Links:
    """A root session's journalled turns and their request ids: what links a subagent to the
    parent turn that spawned it, and what its tags are inherited from."""

    def __init__(self, pairs: dict[int, str] | None = None,
                 pending: dict[int, str] | None = None, grok_numbered: str | None = None
                 ) -> None:
        self.pairs = pairs or {}  # journal n -> the request id of its turn's record
        self.pending = pending or {}  # journal n -> the id a turn with no entry yet will take
        self.grok_numbered = grok_numbered  # the session, when the journal's n is Grok's own

    def request_id(self, n: Any) -> str | None:
        if not _is_int(n):
            return None
        found = self.pairs.get(n) or self.pending.get(n)
        if found is None and self.grok_numbered is not None:
            found = _turn_id(self.grok_numbered, n)
        return found

    def journal_n(self, request_id: str | None) -> int | None:
        return next((n for n, rid in {**self.pending, **self.pairs}.items()
                     if rid == request_id), None)


def _root_turns(own: str, cwd: str | None, turns: list[Any], events: list[dict[str, Any]],
                spans: list[int], last: dict[str, dict[str, Any]], emit_own: bool,
                common: dict[str, Any], fork_problem: str | None = None, final: bool = False
                ) -> tuple[list[dict[str, Any]], list, list, _Links]:
    """The records of a root session's turns, with their windows and end instants (for
    linking children), and the request id of each journalled turn (``_Links``).

    ``fork_problem`` (a fork whose check failed or could not run, ``_fork_view``) is kept on
    every record written here, as ``x_grok_pairing``, where ``/alr-turns`` shows it.

    A record's identity, ``request_id`` and ``turn_index`` come from Grok's files and the
    record file alone (``_identify``; see the module docstring); the tag hook's journal gives
    only tags, the cancelled and pairing marks, and the eager marker, joined to the turn by
    identity (``_journal_map``)."""
    recorded = _recorded(last.values(), own)
    taken = set(last)
    space = sink_numbering(last.values(), own) or SPACE_REAL_TURNS
    ids: dict[int, tuple[str, dict[str, Any] | None]] = {}
    span_of: dict[str, int] = {}
    for i, turn in enumerate(turns):
        if (isinstance(turn, dict) and _is_int(turn.get("turnNumber"))
                and _instant(turn.get("endedAt")) is not None and not _no_activity(turn)):
            ids[i] = _identify(turn, own, recorded, taken)
            span_of[ids[i][0]] = spans[i]
    mode, jmap = _journal_map(own, cwd, turns, events, spans, span_of,
                              any(not r.get(_THIS_RUN) for rs in recorded.values() for r in rs))

    records: list[dict[str, Any]] = []
    windows: list[tuple[datetime, datetime, str]] = []
    ends: list[tuple[datetime, str]] = []
    pairs: dict[int, str] = {}
    index = 0  # the running real-turn index
    done = -1  # the last events.jsonl span accounted for
    # A turn the user cancelled takes its journal index and never a record of its own: usage
    # Grok reported for it is carried into the next turn's record (``_carry``).
    after_cancel = False
    cancelled_n: int | None = None  # the journal index of the last turn closed as cancelled
    carry: list[tuple[dict[str, Any], str, int | None]] = []
    for i, turn in enumerate(turns):
        k = spans[i]
        for j in range(done + 1, k):  # submits with no usage.json entry
            entry_j = jmap.get(j, _UNJOURNALLED)
            _unentered_submit(own, cwd, events[j], entry_j, emit_own)
            if _is_int(entry_j) and _user_cancelled(events[j]):
                index += 1  # the cancelled turn holds its journal index
                after_cancel, cancelled_n = True, entry_j
        done = k
        if not isinstance(turn, dict):
            continue
        ev = _paired(turn, events[k] if k < len(events) else None)  # {} when unpaired
        entry = jmap.get(k, _UNJOURNALLED)
        n = entry if _is_int(entry) else None
        if i not in ids:  # no record: a blocked prompt, a cancelled attempt, an unusable entry
            if n is not None and _user_cancelled(ev):
                index += 1
                after_cancel, cancelled_n = True, n
            if n is not None and emit_own and _no_activity(turn):
                user_cancelled = _user_cancelled(ev)
                if not user_cancelled:  # a failed or blocked turn the hook took for a turn
                    if _NO_CALL_TALLY is not None:  # a backfill sums these in one line
                        _NO_CALL_TALLY.append(own)
                    else:
                        _note(f"{own}: turn entry {i + 1} has no model call, but the hook "
                              f"journalled it as turn {n}; no record is written for it")
                    taghook.note_pairing(HARNESS, own, n, "usage.json shows no model call for "
                                         "this turn; no record is written for it", cwd)
                if ev.get("outcome") == "cancelled":
                    # A real turn the user cancelled before Grok reported any usage: it will
                    # never have a record, so close it in the journal rather than leave it pending.
                    taghook.mark_cancelled(HARNESS, own, n, ev.get("category") or "cancelled",
                                           cwd)
            continue
        request_id, prev = ids[i]
        if prev is None and (_user_cancelled(ev) or (entry is None and after_cancel)):
            # Usage of a turn the user cancelled: on its own cancelled span, or ending on the
            # command submitted next (Grok closes the cancelled entry when the next prompt
            # arrives). The turn keeps its journal index and stays closed as cancelled.
            if n is not None:
                index += 1
                cancelled_n = n
                if emit_own:
                    taghook.mark_cancelled(HARNESS, own, n, ev.get("category") or "cancelled",
                                           cwd)
            after_cancel = True
            carry.append((turn, request_id, cancelled_n))
            continue
        pairing = None
        if entry is None:  # the hook answered a command at this submit
            pairing = "usage reported where the journal holds a command; tags taken at emission"
            _note(f"{own}: turn entry {i + 1} has usage but the journal has a command there; "
                  "its tags are taken at emission")
        stamp = taghook.turn_stamp(HARNESS, own, n, cwd=cwd)
        # Real turns are counted in order from Grok's own entries, and a turn the record file
        # holds re-anchors the count on the index it was recorded with: the journal's position
        # and the session state play no part.
        if prev is not None and space == SPACE_REAL_TURNS and _is_int(prev.get("turn_index")):
            index = prev["turn_index"]
        else:
            index += 1
        after_cancel = False
        if not stamp.emitting:
            continue  # a carried cancelled usage waits for the next metered turn
        record = _turn_record(
            turn, ev, **common, tags=stamp.tags, request_id=request_id,
            index=index if space == SPACE_REAL_TURNS else turn["turnNumber"])
        if record is None:
            continue
        if carry:
            _carry(record, carry)
            carry = []
        finished = _instant(record["finished_at"])
        if finished is not None:
            ends.append((finished, request_id))
        taghook.apply_stamp(record, stamp)
        record[SPACE_KEY] = space  # the record says its numbering: the file alone decides it
        if prev is not None:  # a restatement keeps the recorded turn's index and space
            # (an rc-0.1b record states its space only in the legacy field: it keeps that)
            for key in ("turn_index", SPACE_KEY, commands.LEGACY_SPACE_FIELD):
                if key in prev:
                    record[key] = prev[key]
                else:
                    record.pop(key, None)
        if fork_problem:
            pairing = f"{pairing}; {fork_problem}" if pairing else fork_problem
        if pairing:
            record[PAIRING_KEY] = pairing
        if n is not None:
            pairs[n] = request_id
        if emit_own:
            if stamp.eager:
                taghook.mark_emitted(HARNESS, own, n, cwd)
                taghook.bind_turn(HARNESS, own, n, request_id, cwd)
            records.append(record)
        start = _instant(record.get("started_at"))
        if start is not None and finished is not None:
            windows.append((start, finished, request_id))
    if carry and emit_own and final:
        # The session ended with a cancelled turn's usage and no later turn to carry it: it is
        # booked on its own, ``interrupted``, with no turn index (the cancelled turn keeps its
        # journal index and stays closed as cancelled), so no spend is lost.
        for turn, request_id, at_n in carry:
            stamp = taghook.turn_stamp(HARNESS, own, at_n, cwd=cwd)
            record = _turn_record(turn, {}, **common, tags=stamp.tags, request_id=request_id)
            if record is not None:
                record["outcome"] = "interrupted"
                for key in ("turn_index", SPACE_KEY, commands.LEGACY_SPACE_FIELD):
                    record.pop(key, None)
                records.append(record)
    if emit_own:
        # Turns Grok started and never wrote a usage entry for: a cancelled one is closed.
        for k in range(done + 1, len(events)):
            entry = jmap.get(k, _UNJOURNALLED)
            if _is_int(entry) and events[k].get("outcome") == "cancelled":
                taghook.mark_cancelled(HARNESS, own, entry,
                                       events[k].get("category") or "cancelled", cwd)
        if fork_problem:  # a journalled turn with no record keeps the problem on its line
            for n in sorted({v for v in jmap.values() if _is_int(v)} - set(pairs)):
                taghook.note_pairing(HARNESS, own, n, fork_problem, cwd)

    # A journalled turn Grok has written no entry for yet (the turn a subagent is spawned in,
    # while it runs) will take Grok's next turn number.
    entered = set(spans)
    pending: dict[int, str] = {}
    for k, n in jmap.items():
        if _is_int(n) and n not in pairs and k not in entered:
            before = [t.get("turnNumber") for i, t in enumerate(turns)
                      if isinstance(t, dict) and spans[i] < k and _is_int(t.get("turnNumber"))]
            pending[n] = _turn_id(own, max(before, default=0) + 1)
    return records, windows, ends, _Links(
        pairs, pending, own if mode == commands.NUMBERING_HARNESS else None)


def _child_turns(own: str, cwd: str | None, turns: list[Any], events: list[dict[str, Any]],
                 spans: list[int], parent_session: str, parent_n: int | None,
                 parent_request_id: str | None, partial: bool,
                 common: dict[str, Any]) -> tuple[list[dict[str, Any]], list, list]:
    """A subagent's turn records: no ``turn_index``, linked to the parent turn that spawned
    it, tagged from its own state, else that parent turn's journal line."""
    records: list[dict[str, Any]] = []
    windows: list[tuple[datetime, datetime, str]] = []
    ends: list[tuple[datetime, str]] = []
    for i, turn in enumerate(turns):
        if not isinstance(turn, dict):
            continue
        k = spans[i]
        ev = _paired(turn, events[k] if k < len(events) else None)
        stamp = taghook.turn_stamp(HARNESS, own, None, cwd=cwd,
                                   parent=(parent_session, parent_n, None))
        if not stamp.emitting:
            continue
        record = _turn_record(turn, ev, **common, parent_request_id=parent_request_id,
                              partial=partial, tags=stamp.tags)
        if record is None:
            continue
        finished = _instant(record["finished_at"])
        if finished is not None:
            ends.append((finished, record["request_id"]))
        taghook.apply_stamp(record, stamp)
        records.append(record)
        start = _instant(record.get("started_at"))
        if start is not None and finished is not None:
            windows.append((start, finished, record["request_id"]))
    return records, windows, ends


def _unentered_submit(own: str, cwd: str | None, ev: dict[str, Any], entry: Any,
                      emit_own: bool) -> None:
    """A journalled turn's submit before the last ``usage.json`` entry that has no entry of
    its own: a turn cancelled before Grok wrote any usage is closed; any other is noted in the
    journal (and on stderr)."""
    if not _is_int(entry) or not emit_own:
        return  # a command the hook answered, or a submit the journal does not hold
    if ev.get("outcome") == "cancelled":
        taghook.mark_cancelled(HARNESS, own, entry, ev.get("category") or "cancelled", cwd)
    else:
        _note(f"{own}: turn {entry} ended ({ev.get('outcome')}) with no usage.json entry; "
              "noted in the journal")
        taghook.note_pairing(HARNESS, own, entry, "no usage.json entry for this submit", cwd)


def _spawning_turn(
    request_prefix: str,
    windows: list[tuple[datetime, datetime, str]],
    ends: list[tuple[datetime, str]],
    started: datetime | None,
    hooked: str | None,
) -> str:
    """The request id of the parent turn a child was spawned in; the session id only as a last resort.

    In order of evidence: the turn whose measured window holds the child's start; the turn the
    spawn hook saw in progress (``SubagentStart`` fires inside it); the first turn that ended
    after the child started (turns do not overlap). Grok writes no session record, so a bare
    session id would name nothing.
    """
    if started is not None:
        for lo, hi, request_id in windows:
            if lo <= started <= hi:
                return request_id
    if hooked is not None:
        return hooked
    if started is not None:
        for end, request_id in ends:
            if end >= started:
                return request_id
    return request_prefix


def _figures(record: dict[str, Any]) -> tuple:
    return (
        json.dumps(record.get("tokens", {}), sort_keys=True),
        record.get("cost_usd"),
        record.get("llm_calls"),
        record.get("cost_is_partial"),
        record.get("parent_request_id"),
        record.get("parent_inclusion"),
    )


def _same_turn(previous: dict[str, Any], record: dict[str, Any]) -> bool:
    """Whether ``record`` restates the same work as ``previous`` (``supersedes`` never
    crosses turns): the same session, the same Grok turn number (where both carry it) and
    the same end instant (Grok's number alone is not proven never to repeat in a session)."""
    if previous.get("session_id") != record.get("session_id"):
        return False
    a, b = previous.get(TURN_KEY), record.get(TURN_KEY)
    if a is not None and b is not None and a != b:
        return False
    return _ends_match(previous.get("finished_at"), record.get("finished_at"))


def emit_records(
    records: list[dict[str, Any]],
    sink: JsonlSink,
    last: dict[str, dict[str, Any]],
) -> int:
    """Append what the sink does not already hold; the caller holds the sink lock.

    ``last`` is the sink's current record per ``request_id`` and is kept
    up to date. Returns the number of records appended.
    """
    appended = 0
    for record in records:
        previous = last.get(record["request_id"])
        if previous is not None:
            if not _same_turn(previous, record):
                _note(
                    f"{record['request_id']}: the sink's record is a different turn's; "
                    "not restated"
                )
                continue
            if _figures(previous) == _figures(record):
                continue
            if record.get("cost_is_partial") and not previous.get("cost_is_partial"):
                # A child written as finished (at its SubagentStop) is never taken back to
                # partial because its meta.json still said running at a later Stop.
                continue
            attempt = previous.get("attempt")
            attempt = attempt if _is_int(attempt) else 1
            if attempt >= 2:
                _note(
                    f"{record['request_id']}: figures changed again after one "
                    "restatement; left as is"
                )
                continue
            record["attempt"] = attempt + 1
            record["supersedes"] = previous["alr_id"]
        else:
            record["attempt"] = 1
        sink(record)
        last[record["request_id"]] = record
        appended += 1
    return appended


def _hook_main(args: argparse.Namespace, sink: JsonlSink) -> int:
    try:
        event = hookio.read_stdin_json()
    except ValueError as exc:
        _note(f"unreadable hook payload ({exception_detail(exc)}); skipping")
        return 0
    if not isinstance(event, dict):
        _note("hook payload is not an object; skipping")
        return 0
    name = str(
        event.get("hook_event_name")
        or event.get("hookEventName")
        or os.environ.get("GROK_HOOK_EVENT")
        or ""
    )
    kind = name.replace("_", "").lower()
    if kind not in ("stop", "sessionend", "subagentstop"):
        return 0
    session_id = (
        event.get("session_id") or event.get("sessionId") or os.environ.get("GROK_SESSION_ID")
    )
    if not _safe_id(session_id):
        _note("hook payload has a missing or unsafe session id; skipping")
        return 0
    cwds = [
        c for c in (event.get("cwd"), event.get("workspaceRoot")) if isinstance(c, str) and c
    ]
    if kind == "subagentstop" or (kind == "sessionend" and event.get("subagentType")):
        # A child's own SessionEnd (Grok 1.0.50 fires it in the child's session, with its
        # subagentType, as the child completes) is the same signal as SubagentStop; both
        # may arrive, and the second finds the child already written.
        return _subagent_stop(event, session_id, cwds, args, sink)
    if event.get("subagentType"):
        return 0  # a subagent is emitted through its parent's session
    sess = locate_session(grok_home(args.grok_home), session_id, cwds)
    if sess is None:
        _note(f"session {session_id} not found under {grok_home(args.grok_home)}; skipping")
        return 0
    if _is_subagent(sess):
        return 0  # a subagent is emitted through its parent's session
    try:
        with sink.locked(timeout=_lock_timeout()):
            last = sink.last_records(HARNESS)
            records = session_records(
                sess,
                session_id=session_id,
                children=True,
                agent_id=args.agent_id,
                harness_version=args.harness_version,
                cost_basis=args.cost_basis,
                cwd=cwds[0] if cwds else None,
                last=last,
                final=kind == "sessionend",
            )
            emit_records(drop_purged(records, last, _purge_cutoff(sink)), sink, last)
    except SinkLockTimeout as exc:
        _note(f"sink lock busy ({exception_detail(exc)}); nothing emitted for session "
              f"{session_id} (a later hook or backfill restates it)")
    return 0


def _parent_session(child_sess: Path, child_id: str, hint: str | None) -> Path | None:
    """The session that registered ``child_id`` under ``subagents/<child>/meta.json``, or None.

    A sibling directory of the child's own; the hook's session id is tried first.
    """
    root = child_sess.parent
    names = [hint] if _safe_id(hint) else []
    try:
        names += sorted(p.name for p in root.iterdir() if p.is_dir() and p != child_sess)
    except OSError:
        pass
    for name in names:
        if (root / name / "subagents" / child_id / "meta.json").is_file():
            return root / name
    return None


def _subagent_stop(
    event: dict[str, Any],
    session_id: str,
    cwds: list[str],
    args: argparse.Namespace,
    sink: JsonlSink,
) -> int:
    """A subagent finished: write its records now, not at the parent's next ``Stop``.

    ``SubagentStop`` names the child (``subagentId``, else the session it fires in); the parent
    is the session that registered it. The parent's own turns are read for the link and tags
    but left to its own ``Stop``.
    """
    child_id = event.get("subagentId") or event.get("subagent_id") or session_id
    if not _safe_id(child_id):
        _note("SubagentStop has an unsafe subagent id; skipping")
        return 0
    home = grok_home(args.grok_home)
    child_sess = locate_session(home, child_id, cwds)
    if child_sess is None:
        _note(f"subagent {child_id} not found under {home}; skipping")
        return 0
    parent = _parent_session(child_sess, child_id, session_id if session_id != child_id else None)
    if parent is None:
        _note(f"subagent {child_id}: no parent session registers it; left to the parent's Stop")
        return 0
    try:
        with sink.locked(timeout=_lock_timeout()):
            last = sink.last_records(HARNESS)
            records = session_records(
                parent,
                session_id=parent.name,
                children=True,
                only_child=child_id,
                agent_id=args.agent_id,
                harness_version=args.harness_version,
                cost_basis=args.cost_basis,
                cwd=cwds[0] if cwds else None,
                last=last,
            )
            emit_records(drop_purged(records, last, _purge_cutoff(sink)), sink, last)
    except SinkLockTimeout as exc:
        _note(f"sink lock busy ({exception_detail(exc)}); nothing emitted for subagent "
              f"{child_id} (the parent's next Stop restates it)")
    return 0


def _lock_timeout() -> float:
    from alr_emit.adapters.claude_code import hook_lock_timeout

    return hook_lock_timeout()


_NO_CALL_TALLY: list[str] | None = None  # set by a backfill: one summary line, not one per turn


PURGES_FILE = "purges.json"  # in alr's state directory: when a purge ran, by record file


def _purges_path(env: Any = None) -> Path:
    from alr_emit import paths

    return paths.state_root(env) / PURGES_FILE


def _sink_key(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def note_purged(path: Path, env: Any = None, when: str | None = None) -> None:
    """Keep the time ``alr uninstall grok --purge`` deleted this emitter's records from the
    record file ``path``, in alr's state directory (never beside the record file). This
    emitter then never writes again a record of a turn that ended at or before it
    (``drop_purged``)."""
    target = _purges_path(env)
    stamp = when or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    held = _read_json(target)
    held = held if isinstance(held, dict) else {}
    entry = held.get(_sink_key(path))
    entry = dict(entry) if isinstance(entry, dict) else {}
    entry[HARNESS] = stamp
    held[_sink_key(path)] = entry
    target.parent.mkdir(parents=True, exist_ok=True)
    # atomic through a random same-directory temp (never a fixed purges.json.tmp)
    atomicfile.write_atomic(target, json.dumps(held, sort_keys=True) + "\n")


def purged_at(path: Path, env: Any = None) -> datetime | None:
    """When this emitter's records were last purged from the record file ``path`` (None: never)."""
    held = _read_json(_purges_path(env))
    entry = held.get(_sink_key(path)) if isinstance(held, dict) else None
    return _instant(entry.get(HARNESS)) if isinstance(entry, dict) else None


def _purge_cutoff(sink: JsonlSink) -> datetime | None:
    """When this harness's records were last purged from the sink's file (None: never)."""
    return purged_at(sink.path)


def drop_purged(records: list[dict[str, Any]], last: dict[str, dict[str, Any]],
                cutoff: datetime | None) -> list[dict[str, Any]]:
    """``records`` without those a purge deleted: a record of work that ended at or before the
    purge (``cutoff``) and that the file no longer holds is never written again. A record the
    file still holds is kept (a restatement), and so is any turn that ended after the purge."""
    if cutoff is None:
        return records
    out = []
    for record in records:
        finished = _instant(record.get("finished_at"))
        if record.get("request_id") in last or (finished is not None and finished > cutoff):
            out.append(record)
    return out


def _needs_replay(sid: str, last: dict[str, dict[str, Any]]) -> bool:
    """A session whose journal holds a metered turn with no record in the file: its hook
    journalled the turn and nothing wrote it (Grok was killed, or a hook did not run)."""
    try:
        ctx = taghook.context(HARNESS, sid, "")
        if not ctx.session_id:
            return False
        journal = commands.live_journal(ctx.store())
        bound = commands.journal_bindings(ctx)
    except Exception:  # noqa: BLE001 - an unreadable journal: not chosen by default
        return False
    for n, line in journal.items():
        if line.get("cancelled") or line.get("emitting") is False:
            continue
        if bound.get(n) not in last:
            return True
    return False


def _active_since(sess: Path, since: datetime) -> bool:
    usage = _read_json(sess / "usage.json")
    turns = usage.get("turns") if isinstance(usage, dict) else None
    for turn in turns if isinstance(turns, list) else []:
        ended = _instant(turn.get("endedAt")) if isinstance(turn, dict) else None
        if ended is not None and ended >= since:
            return True
    return False


def _since(value: str) -> datetime:
    """``--since``: a date (``2026-11-05``, midnight UTC) or an RFC 3339 instant."""
    moment = _instant(value if "T" in value else f"{value}T00:00:00Z")
    if moment is None:
        raise argparse.ArgumentTypeError(f"not a date or an RFC 3339 instant: {value!r}")
    return moment


def _backfill_main(args: argparse.Namespace, sink: JsonlSink) -> int:
    """Replay what needs it, idempotently.

    By default only sessions whose journal holds a metered turn with no record (``_needs_replay``:
    a killed Grok's last turn). ``--session`` names one session, ``--since`` takes every session
    with a turn that ended since then, ``--all`` every session. Records a purge deleted are never
    written again unless ``--include-purged`` (``drop_purged``)."""
    global _NO_CALL_TALLY
    home = grok_home(args.grok_home)
    root = home / "sessions"
    emitted = sessions = replayed = 0
    _NO_CALL_TALLY = []
    try:
        with sink.locked():
            last = sink.last_records(HARNESS)
            cutoff = None if args.include_purged else _purge_cutoff(sink)
            try:
                cwd_dirs = sorted(p for p in root.iterdir() if p.is_dir())
            except OSError:
                cwd_dirs = []
            for cwd_dir in cwd_dirs:
                for sess in sorted(p for p in cwd_dir.iterdir() if p.is_dir()):
                    if not (sess / "usage.json").is_file() or _is_subagent(sess):
                        continue
                    sessions += 1
                    if args.session is not None:
                        chosen = sess.name == args.session
                    elif args.since is not None:
                        chosen = _active_since(sess, args.since)
                    else:
                        chosen = args.all or _needs_replay(sess.name, last)
                    if not chosen:
                        continue
                    replayed += 1
                    try:
                        records = session_records(
                            sess, children=True, agent_id=args.agent_id,
                            harness_version=args.harness_version, cost_basis=args.cost_basis,
                            cwd="", last=last, final=True,
                        )
                        emitted += emit_records(drop_purged(records, last, cutoff), sink, last)
                    except Exception as exc:  # one bad session never blocks the rest
                        _note(f"{sess}: {exception_detail(exc)}; skipping")
        tally = _NO_CALL_TALLY
    finally:
        _NO_CALL_TALLY = None
    extra = (f"; {len(tally)} journalled turn(s) in {len(set(tally))} session(s) made no "
             "model call and have no record") if tally else ""
    print(f"alr-emit-grok-tui: emitted {emitted} record(s) from {replayed} of {sessions} "
          f"session(s) under {clean(root)}{extra}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Console entry point. Never exits nonzero over accounting."""
    parser = argparse.ArgumentParser(
        prog="alr-emit-grok-tui",
        description="Emit OpenALR records from Grok interactive sessions "
        "(hook mode reads the payload on stdin).",
    )
    parser.add_argument("--sink", default=None,
                        help="Sink JSONL path (default: $ALR_EMIT_SINK or ~/.alr-emit/records.jsonl).")
    parser.add_argument("--agent-id", default=None,
                        help="Agent id for emitted records (default: $ALR_EMIT_AGENT_ID or username).")
    parser.add_argument("--cost-basis", choices=["metered", "api-equivalent"], default=None,
                        help="What the harness cost figure is. Default: $ALR_EMIT_COST_BASIS, else omitted.")
    parser.add_argument("--harness-version", default=None,
                        help="Grok Build version to stamp (the session files do not carry it; "
                        f"default: ${ENV_HARNESS_VERSION}, else omitted).")
    parser.add_argument("--grok-home", default=None,
                        help="Grok home (default: $GROK_HOME or ~/.grok).")
    sub = parser.add_subparsers(dest="command")
    backfill = sub.add_parser(
        "backfill",
        help="Replay, idempotently, the sessions under GROK_HOME whose journalled turns have "
        "no record (a Grok killed before exit); records a purge deleted are not written again.")
    backfill.add_argument("home", nargs="?", default=None, help="Grok home to replay.")
    which = backfill.add_mutually_exclusive_group()
    which.add_argument("--session", default=None, help="Replay this session id only.")
    which.add_argument("--since", type=_since, default=None,
                       help="Replay every session with a turn that ended since this date "
                       "(YYYY-MM-DD, UTC) or RFC 3339 instant.")
    which.add_argument("--all", action="store_true", help="Replay every session.")
    backfill.add_argument("--include-purged", action="store_true",
                          help="Also write again records an 'alr uninstall grok --purge' deleted.")
    args = parser.parse_args(argv)
    sink = JsonlSink(args.sink)
    try:
        if args.command == "backfill":
            own_streams()  # the summary names a path; never hook mode (its stdout is a protocol)
            if args.home:
                args.grok_home = args.home
            return _backfill_main(args, sink)
        return _hook_main(args, sink)
    except Exception as exc:  # never break the user's session over accounting
        _note(f"emit failed ({exception_detail(exc)}); skipping")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
