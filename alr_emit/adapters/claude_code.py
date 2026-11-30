"""Claude Code adapter: hook-mode emitter, transcript parser, backfill.

TURN grain (the default; ``--grain turn``) emits one record per user
turn (``<session>:t<NNNN>``, subagents ``<session>:sub:<agentId>:t<NNNN>``)
plus one session record that carries the harness-reported cost, because
Claude Code writes its ``cost-state`` snapshot only at exit or resume.
See ``parse_turns`` and the "Turn grain" section of the README. The rest
of this docstring describes SESSION grain (``--grain session``).

Session-grain unit of record: ONE alr/0.1 record per Claude Code session, PLUS one per
subagent transcript.

- A session's record has ``request_id`` = the session UUID.
- Claude Code writes each subagent's transcript to its own file,
  ``<project>/<session>/subagents/[<subdir>/...]agent-<agentId>.jsonl``
  (a ``*.meta.json`` file beside it is metadata, not a transcript).
  Every line of that file carries the PARENT's ``sessionId``, so the
  subagent's record takes its identity from the PATH: ``request_id`` =
  ``<parent session id>:sub:<agentId>``, ``session_id`` = the parent
  session id (the spec's link to the parent), and the same ``agent_id``
  as the session. Its tokens, models, turns, tool calls and timing come
  from the subagent's own transcript, parsed like a session's, except
  that any assistant message whose ``message.id`` the parent transcript
  also carries is left out (and a turn whose every reply was left out is
  not counted): older builds wrote subagent messages INLINE in the
  session transcript (``isSidechain`` lines), those count in the
  session's record, and a message is never counted twice. A subagent
  transcript whose ``sessionId`` disagrees with its parent session is
  skipped with a note — booked under neither id.

Cost rule: this adapter never computes a cost; the only figure is the
harness-reported total in the transcript. Real transcripts (Claude Code
2.1.251 through 2.1.296) carry it ONLY in ``cost-state`` lines
(``{"type": "cost-state", "totalCostUSD": …, "modelUsage": …,
"hasUnknownModelCost": …}``): each is a cumulative snapshot of the
session so far, so the LAST ``cost-state`` line's ``totalCostUSD`` is
the session's cost (never summed), and its ``hasUnknownModelCost:
true`` sets the record's ``cost_is_partial``. Its ``modelUsage`` is
never read (the token breakdown comes from the assistant messages). A
``type: "result"`` line carrying ``total_cost_usd`` has never been
observed in a real transcript; it is still read (summed when several)
for a transcript with no ``cost-state`` line, and a ``cost-state``
figure wins when both appear. Before this was known, hook mode read
only result lines, so every record it made from a real transcript had
``cost_usd: null`` (a real 2.1.296 capture shows it). A SESSION's
total is the whole session's cost, its subagents INCLUDED. So a
subagent's record always has ``cost_usd: null`` with
``pricing_source: "unknown"`` (any cost-state or result line in its
transcript is ignored; real subagent transcripts carry none) and carries
the token breakdown of that cost; the session's record carries the
figure. Nothing can be costed twice, on either layout.

A request that continues after an emit re-emits with the SAME
``request_id``, a FRESH ``alr_id``, and ``supersedes`` naming the
previous record for that ``request_id`` — the new record restates the
whole transcript, so it explicitly replaces the old one (consumers sum
records that do NOT name each other). ``attempt`` numbers a request's
records 1, 2, … in emission order. Lineage is keyed by ``request_id``,
so a subagent's re-emits chain among themselves and never into the
session's series. The CLI reads both from the JSONL sink at emit time,
holding the sink's advisory lock (``JsonlSink.locked``) across that read
and its appends, so concurrent emits into one sink take turns and chain.
Transcripts are read only once the lock is held, so whichever emit holds
it last restates the freshest view; and under the lock a restatement
whose ``finished_at`` is EARLIER than the current record for its
``request_id`` (the sink's, or one this backfill run already wrote) is
not emitted (a note says so; backfill counts them). Only a
transcript-derived end blocks: a stored record without ``started_at``
had no timestamped line, so its ``finished_at`` is the emission time and
never blocks. A hook (``SessionEnd``, ``Stop``, ``SubagentStop``) waits for that lock
at most ``$ALR_EMIT_LOCK_TIMEOUT_S`` seconds (default 10; an unparseable
value means 10); on timeout it emits NOTHING — never unlocked — notes the
session on stderr and exits 0, leaving an accounting gap the next
``SessionEnd`` or a backfill restates. Backfill waits without a limit.
Library callers of ``record_from_transcript`` pass them explicitly (or
omit them). Where no lock is available (``sink.LOCK_AVAILABLE`` False), two
concurrent emits for one request can read the same lineage: if a
previous record exists both supersede it — a fork, resolved by
``emitted_at`` (SPEC §4.1), so the work is counted once — but on a FIRST
emit neither names the other, and the request is counted twice. Nothing
is ever edited in place.

Console entry point ``alr-emit-claude``:

- Hook mode (default, no args): reads the Claude Code hook event JSON
  from stdin, resolves the transcript from ``transcript_path`` (never
  by globbing), parses it, and appends the session's record to the
  sink. It then emits each subagent transcript under
  ``<dirname(transcript_path)>/<session>/subagents/`` — a path derived
  from ``transcript_path``, never searched for — skipping any subagent
  whose token totals and ``finished_at`` match its last record in the
  sink. If the session transcript cannot be parsed, its subagents are
  still emitted, found from the event's ``session_id``. Each subagent is
  guarded separately, and every failure exits 0 with a one-line note on
  stderr — a broken emitter must never break the user's session; a
  missed emit is an accounting gap, not an incident.
- ``--event SubagentStop``: the event names one subagent
  (``agent_id``, ``agent_transcript_path``) over the parent's
  ``session_id`` / ``transcript_path``; ONE record is emitted for that
  transcript, by the same rules (unchanged-skip, dedup against the
  parent transcript, null cost). ``agent_id`` must match the file's
  ``agent-<agentId>.jsonl`` name, or the event is skipped. The event's
  ``agent_type`` and ``last_assistant_message`` are never recorded.
  ``SessionEnd`` still sweeps every subagent, so both hooks together
  emit each unchanged subagent once.
- ``alr-emit-claude backfill [ROOT]``: mines every ``*.jsonl``
  transcript under ROOT (default ``~/.claude/projects``) into the
  sink, routed by ``classify_transcript`` on the file's absolute path:
  an ``agent-<agentId>.jsonl`` under a session's ``subagents/``
  directory is a subagent (deduplicated against the sibling
  ``<session>.jsonl`` when it exists), other files there are skipped,
  and every other file is a session. The whole run holds the sink lock.
  Re-running appends records that supersede the earlier ones for the
  same ``request_id``; it never edits or deduplicates the sink.

Cost basis: the transcript does not say whether its cost figure was
charged or is a subscription valuation, so ``cost_basis`` comes only
from ``--cost-basis`` / ``$ALR_EMIT_COST_BASIS`` (omitted otherwise).

Provider (SPEC §2.2): a ``claude -p`` result's ``modelUsage`` rows name it
(``firstParty`` -> ``anthropic``, ``bedrock`` -> ``aws.bedrock``,
``vertex`` -> ``gcp.vertex_ai``; rows that disagree or an unknown name:
not used). Otherwise, in a hook, the session's process environment does:
``CLAUDE_CODE_USE_BEDROCK`` truthy -> ``aws.bedrock``,
``CLAUDE_CODE_USE_VERTEX`` truthy -> ``gcp.vertex_ai``, no provider switch
-> ``anthropic``; an unknown switch or two of them -> omitted. A backfill
replays old sessions, whose environment today's process does not know, so
there it is omitted. The ``provider`` configuration key overrides all of
this; ``credential`` comes only from configuration (``alr_emit.billing``).
"""

from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from alr_emit.costmap import map_cost, resolve_cost_basis
from alr_emit.display import clean, exception_detail
from alr_emit import billing, commands, hookio, otel, taghook
from alr_emit.record import build_record, utc_now_iso
from alr_emit.streams import own_streams
from alr_emit.sink import JsonlSink, SinkLockTimeout

HARNESS = "claude-code"
# The agent id on each record, in place of the OS user name.
ENV_AGENT_ID = "ALR_EMIT_AGENT_ID"
# Hooks run inside the user's session, so their wait for the sink lock is
# bounded; backfill, an operator command, waits without a limit.
ENV_LOCK_TIMEOUT = "ALR_EMIT_LOCK_TIMEOUT_S"
DEFAULT_LOCK_TIMEOUT_S = 10.0
# Set to off (or 0, no) to keep a session's cost on the session record, never shared over its turns.
ENV_ALLOCATE = "ALR_EMIT_COST_ALLOCATION"  # "off": never share a session cost over its turns
# Seconds a Stop hook waits for its turn's last transcript line (default 3; 0 turns the wait off).
ENV_SETTLE = "ALR_EMIT_SETTLE_S"
DEFAULT_SETTLE_S = 3.0
SETTLE_POLL_S = 0.05

# Per-file subagent layout:
# <project>/<session>/subagents/[<subdir>/...]agent-<agentId>.jsonl
SUBAGENT_DIR = "subagents"
SUBAGENT_PREFIX = "agent-"
TRANSCRIPT_SUFFIX = ".jsonl"
FOREIGN_SESSION = "foreign sessionId"
# The transcript line type carrying the harness's cumulative session cost.
COST_STATE_TYPE = "cost-state"


def _tags_for(session_id: str | None, cwd: str | os.PathLike[str] | None) -> list[str] | None:
    """The tags to stamp on a record built now (None when there are none)."""
    # cwd None: the process cwd (a hook runs in the project); "": no project
    # file (backfill replays old sessions, so today's cwd says nothing).
    return taghook.tags_now(HARNESS, session_id, cwd)


def _billing_for(cwd: str | os.PathLike[str] | None,
                 reported: billing.ReportedProvider = billing.NOT_REPORTED,
                 ) -> dict[str, Any]:
    """``provider`` / ``credential`` for a record built now (``alr_emit.billing``).

    ``reported`` is what the harness's own output said (a ``claude -p``
    result's ``modelUsage``, ``billing.claude_code_reported_provider``).
    When it reported a provider, that is the provider; when it reported
    one that cannot be resolved (conflicting rows, an unknown name, some
    rows silent), the provider is unknown and NOT taken from the
    environment. Only when it reported nothing does the process
    environment's ``CLAUDE_CODE_USE_BEDROCK`` / ``CLAUDE_CODE_USE_VERTEX``
    switches decide, which hold for a hook (it runs in the session's
    environment) but say nothing about an old session a backfill replays
    (``cwd`` ""): there the provider is omitted. The configuration's
    ``provider`` overrides every case.
    """
    if reported.reported:
        detected = reported.provider
    elif cwd != "":
        detected = billing.claude_code_env_provider()
    else:
        detected = None
    return billing.resolve(detected, cwd=cwd)


class ForeignSubagentTranscript(ValueError):
    """A subagent transcript whose ``sessionId`` is not its parent directory's.
    ``path`` is the transcript, the part of it an operator note shows."""

    def __init__(self, message: str, path: Any = None) -> None:
        super().__init__(message)
        self.path = path


def subagent_request_id(parent_session_id: str, agent: str) -> str:
    """The ``request_id`` of a subagent's record: ``<parent>:sub:<agentId>``."""
    return f"{parent_session_id}:sub:{agent}"


def agent_from_name(name: str) -> str | None:
    """The ``<agentId>`` of a file named ``agent-<agentId>.jsonl``, else None."""
    if not (name.startswith(SUBAGENT_PREFIX) and name.endswith(TRANSCRIPT_SUFFIX)):
        return None
    return name[len(SUBAGENT_PREFIX) : -len(TRANSCRIPT_SUFFIX)] or None


class TranscriptKind(NamedTuple):
    """How backfill treats one ``*.jsonl`` file (see ``classify_transcript``)."""

    kind: str  # "session" | "subagent" | "skip"
    parent: str | None = None  # subagent: the parent session id
    agent: str | None = None  # subagent: the agentId
    session_dir: Path | None = None  # subagent: <project>/<session>
    reason: str = ""  # skip: why


def _first_session_id(path: Path) -> str | None:
    """The first ``sessionId`` a transcript's lines carry, if any."""
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("sessionId"), str):
                    return entry["sessionId"]
    except OSError:
        return None
    return None


def classify_transcript(path: str | os.PathLike[str]) -> TranscriptKind:
    """Decide whether a ``*.jsonl`` file is a session or a subagent transcript.

    Judged on the file's ABSOLUTE path, so any backfill root sees the
    layout. A ``subagents`` ancestor A anchors the layout when its parent
    directory D is a session: D's name is the file's ``sessionId``, or D
    has a sibling ``<D's name>.jsonl``. The nearest anchor whose D is
    named by the ``sessionId`` wins, else the nearest anchor at all.

    - No ``subagents`` ancestor: a session (as before).
    - An anchor and the name ``agent-<agentId>.jsonl``: a subagent of D.
    - An anchor but another name: skipped (metadata or a sidecar, never
      a session).
    - ``agent-<agentId>.jsonl`` under ``subagents`` with no anchor:
      skipped (no session to book it under).
    - Any other file whose ``subagents`` ancestors anchor nothing (for
      example a backup root that is itself named ``subagents``): a session.
    """
    path = Path(os.path.abspath(path))
    anchors = [a for a in path.parents if a.name == SUBAGENT_DIR]
    if not anchors:
        return TranscriptKind("session")
    agent = agent_from_name(path.name)
    session_id = _first_session_id(path)
    anchor = next(
        (a for a in anchors if session_id is not None and a.parent.name == session_id), None
    ) or next(
        (
            a
            for a in anchors
            if a.parent.name
            and (a.parent.parent / f"{a.parent.name}{TRANSCRIPT_SUFFIX}").is_file()
        ),
        None,
    )
    if anchor is None:
        if agent is None:
            return TranscriptKind("session")
        return TranscriptKind(
            "skip", reason="no session directory above its subagents/ directory"
        )
    if agent is None:
        return TranscriptKind(
            "skip", reason="not a subagent transcript (agent-<id>.jsonl) in a subagents/ dir"
        )
    return TranscriptKind("subagent", anchor.parent.name, agent, anchor.parent)


def resolve_agent_id(agent_id: str | None = None) -> str:
    """Resolve the emitting agent's id: arg > $ALR_EMIT_AGENT_ID > username."""
    if agent_id:
        return agent_id
    env = os.environ.get(ENV_AGENT_ID)
    if env:
        return env
    try:
        return getpass.getuser()
    except Exception:  # no identity resolvable in this environment
        return "unknown"


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        # Python 3.10's fromisoformat does not accept a trailing 'Z'.
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # A time without an offset is skipped, never guessed: the spec requires
    # an offset on every timestamp the record carries.
    return parsed if parsed.tzinfo is not None else None


def _is_conversational_user_line(entry: dict[str, Any]) -> bool:
    """A user line counts as a turn only if it carries real user text.

    Transcript user lines whose content is purely tool_result blocks are
    the harness returning tool output to the model, not the human
    speaking — they do NOT count as turns.
    """
    message = entry.get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return True
    if isinstance(content, list):
        return any(
            isinstance(block, dict) and block.get("type") == "text" for block in content
        )
    return False


def _cache_write_tokens(usage: dict[str, Any]) -> int:
    """Cache-write total for one message.

    ``cache_creation_input_tokens`` is the authoritative total when
    present; the nested ``cache_creation`` 5m/1h split is a breakdown of
    that same total, so it is only summed as a fallback — never added on
    top (that would double-count).
    """
    total = usage.get("cache_creation_input_tokens")
    if isinstance(total, int) and not isinstance(total, bool):
        return max(total, 0)
    nested = usage.get("cache_creation")
    if isinstance(nested, dict):
        return sum(
            v
            for v in nested.values()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0
        )
    return 0


def parse_transcript(
    transcript_path: str | os.PathLike[str], session_id: str | None = None
) -> dict[str, Any] | None:
    """Parse one Claude Code session transcript into a summary dict.

    Returns None when the file is missing or contains no parseable
    lines. Hardened against the known transcript traps: streamed
    rewrites repeating a ``message.id`` (the LAST occurrence wins),
    malformed/blank lines (skipped), ``sessionId``-bearing lines
    (override the caller/filename-derived session id), custom-title
    stamps (survived, never split the session), sidechain messages
    (still counted in usage), harness bookkeeping lines with no usage
    (``queue-operation``, ``attachment``, ``atis-latch``,
    ``last-prompt``, ``mode``, ``permission-mode``, ``file-history-
    snapshot``, ``ai-title``, ``system``, … — parsed past), ``cost-state``
    lines (the LAST one's ``totalCostUSD`` is the session cost; its
    ``hasUnknownModelCost`` sets ``cost_is_partial``), and result lines
    carrying ``total_cost_usd`` (summed when several; used only when no
    ``cost-state`` line carries a figure).
    """
    return _parse_transcript(transcript_path, session_id)[0]


class _ParseInfo(NamedTuple):
    session_ids: list[str]  # every distinct sessionId, in first-seen order
    message_ids: frozenset[str]  # every assistant message.id the file carries
    dropped: frozenset[str]  # excluded message.ids the file carried


def transcript_message_ids(transcript_path: str | os.PathLike[str]) -> frozenset[str]:
    """Every assistant ``message.id`` a transcript carries (empty if unreadable)."""
    return _parse_transcript(transcript_path)[1].message_ids


def _parse_transcript(
    transcript_path: str | os.PathLike[str],
    session_id: str | None = None,
    exclude: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any] | None, _ParseInfo]:
    """``parse_transcript``, skipping assistant messages whose id is in ``exclude``.

    A turn whose every assistant reply is excluded is not counted; with
    nothing excluded the summary is exactly ``parse_transcript``'s.
    """
    path = Path(transcript_path)
    session_ids: list[str] = []
    message_ids: set[str] = set()
    dropped: set[str] = set()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None, _ParseInfo(session_ids, frozenset(), frozenset())

    # message.id -> latest occurrence; dict preserves first-seen order.
    assistant_by_id: dict[str, dict[str, Any]] = {}
    anonymous_assistant: list[dict[str, Any]] = []
    turns = 0
    turn_open = turn_kept = turn_dropped = False
    cost_sum: float | None = None
    cost_state: float | None = None
    cost_state_partial = False
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    harness_version: str | None = None
    parsed_any = False

    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        parsed_any = True

        ts = _parse_timestamp(entry.get("timestamp"))
        if ts is not None:
            if first_ts is None or ts < first_ts:
                first_ts = ts
            if last_ts is None or ts > last_ts:
                last_ts = ts

        if isinstance(entry.get("sessionId"), str):
            session_id = entry["sessionId"]
            if session_id not in session_ids:
                session_ids.append(session_id)
        if isinstance(entry.get("version"), str):
            harness_version = entry["version"]

        entry_type = entry.get("type")
        if entry_type == "user":
            if _is_conversational_user_line(entry):
                if turn_open and (turn_kept or not turn_dropped):
                    turns += 1
                turn_open, turn_kept, turn_dropped = True, False, False
        elif entry_type == "assistant":
            message = entry.get("message")
            if isinstance(message, dict):
                message_id = message.get("id")
                if isinstance(message_id, str):
                    message_ids.add(message_id)
                    if message_id in exclude:
                        dropped.add(message_id)
                        turn_dropped = True
                        continue
                    assistant_by_id[message_id] = message
                else:
                    anonymous_assistant.append(message)
                turn_kept = True
        elif entry_type == COST_STATE_TYPE:
            # A cumulative snapshot: the last one with a figure wins.
            cost = entry.get("totalCostUSD")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                cost_state = float(cost)
                cost_state_partial = entry.get("hasUnknownModelCost") is True
        elif entry_type == "result":
            cost = entry.get("total_cost_usd")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                cost_sum = (cost_sum or 0.0) + float(cost)

    if turn_open and (turn_kept or not turn_dropped):
        turns += 1
    info = _ParseInfo(session_ids, frozenset(message_ids), frozenset(dropped))
    if not parsed_any:
        return None, info

    tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    output_by_model: dict[str, int] = {}
    models: list[str] = []
    tool_call_count = 0
    for message in [*assistant_by_id.values(), *anonymous_assistant]:
        usage = message.get("usage")
        if isinstance(usage, dict):
            for src, dst in (
                ("input_tokens", "input"),
                ("output_tokens", "output"),
                ("cache_read_input_tokens", "cache_read"),
            ):
                value = usage.get(src)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    tokens[dst] += value
            tokens["cache_write"] += _cache_write_tokens(usage)
        model = message.get("model")
        if isinstance(model, str):
            if model not in models:
                models.append(model)
            output = 0
            if isinstance(usage, dict):
                raw_output = usage.get("output_tokens")
                if isinstance(raw_output, int) and not isinstance(raw_output, bool):
                    output = max(raw_output, 0)
            output_by_model[model] = output_by_model.get(model, 0) + output
        content = message.get("content")
        if isinstance(content, list):
            tool_call_count += sum(
                1
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool_use"
            )

    primary_model = None
    if output_by_model:
        primary_model = max(output_by_model, key=lambda m: output_by_model[m])

    wall_ms = None
    if first_ts is not None and last_ts is not None:
        wall_ms = int((last_ts - first_ts).total_seconds() * 1000)

    summary = {
        "session_id": session_id,
        "tokens": {k: v for k, v in tokens.items() if v > 0},
        "model": primary_model,
        "models": models or None,
        "turns": turns,
        "tool_call_count": tool_call_count,
        "total_cost_usd": cost_state if cost_state is not None else cost_sum,
        "cost_is_partial": cost_state is not None and cost_state_partial,
        "wall_ms": wall_ms,
        "started_at": first_ts.isoformat() if first_ts else None,
        "finished_at": last_ts.isoformat() if last_ts else None,
        "harness_version": harness_version,
    }
    return summary, info


def parse_subagent_transcript(
    transcript_path: str | os.PathLike[str],
    parent_session_id: str,
    agent: str,
    *,
    parent_message_ids: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """Parse one subagent transcript into a summary dict.

    The summary is ``parse_transcript``'s, with ``session_id`` = the
    parent session id and ``request_id`` = ``<parent>:sub:<agentId>``,
    except that:

    - every assistant message whose ``message.id`` is in
      ``parent_message_ids`` (the parent transcript's own, see
      ``transcript_message_ids``) is left out of tokens, models, turns
      and tool calls — the session's record already counts it;
      ``dropped_messages`` says how many were left out;
    - ``total_cost_usd`` is always None (and ``cost_is_partial`` False):
      a subagent record never carries a cost, because the session's
      harness total is the whole session's cost, subagents included.

    Returns None when the file is missing or holds no parseable lines.
    Raises ``ForeignSubagentTranscript`` when any line's ``sessionId`` is
    not the parent's: such a transcript is booked under neither id.
    """
    parsed, info = _parse_transcript(
        transcript_path, parent_session_id, frozenset(parent_message_ids)
    )
    foreign = [sid for sid in info.session_ids if sid != parent_session_id]
    if foreign:
        raise ForeignSubagentTranscript(
            f"{FOREIGN_SESSION} {foreign[0]!r} != parent session "
            f"{parent_session_id!r} in {transcript_path}; not emitted", transcript_path
        )
    if parsed is None:
        return None
    parsed["session_id"] = parent_session_id
    parsed["request_id"] = subagent_request_id(parent_session_id, agent)
    parsed["total_cost_usd"] = None
    parsed["cost_is_partial"] = False
    parsed["dropped_messages"] = len(info.dropped)
    return parsed


def _request_id(parsed: dict[str, Any]) -> str:
    """A parsed summary's ``request_id``: its own (a subagent's), else the session id."""
    return parsed.get("request_id") or parsed.get("session_id") or ""


def record_from_transcript(
    parsed: dict[str, Any],
    *,
    agent_id: str | None = None,
    cost_basis: str | None = None,
    attempt: int | None = None,
    supersedes: str | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Build the alr/0.1 record for one parsed transcript summary.

    Emits ``outcome: "ok"``: the record meters labor performed, it does
    not judge task success — callers may pass a different outcome to
    ``build_record`` when they have one. ``request_id`` is the summary's
    own (a subagent's ``<parent>:sub:<agentId>``) or else the session id.
    ``attempt`` / ``supersedes`` are that request's lineage (see the
    module docstring); ``cost_basis`` resolves arg >
    ``$ALR_EMIT_COST_BASIS`` > omitted.
    """
    cost_usd, pricing_source = map_cost(parsed.get("total_cost_usd"), HARNESS)
    session_id = parsed.get("session_id") or ""
    return build_record(
        request_id=_request_id(parsed),
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=parsed.get("finished_at") or utc_now_iso(),
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        cost_is_partial=bool(parsed.get("cost_is_partial", False)),
        tokens=parsed.get("tokens"),
        harness=HARNESS,
        harness_version=parsed.get("harness_version"),
        runtime="cli",
        origin_kind="human",
        session_id=session_id,
        model=parsed.get("model"),
        models=parsed.get("models"),
        turns=parsed.get("turns"),
        tool_call_count=parsed.get("tool_call_count"),
        wall_ms=parsed.get("wall_ms"),
        started_at=parsed.get("started_at"),
        cost_basis=resolve_cost_basis(cost_basis),
        attempt=attempt,
        supersedes=supersedes,
        tags=_tags_for(session_id, cwd),
        **_billing_for(cwd),
    )


def record_from_print_result(
    result: dict[str, Any],
    *,
    agent_id: str | None = None,
    cost_basis: str | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Map a ``claude -p --output-format json`` terminal object to a record.

    Trap: ``modelUsage`` may list a background utility model FIRST — the
    primary ``model`` is the key that did the WORK (max by ``costUSD``,
    then ``outputTokens``), never "first key". Only explicit
    ``modelCalls`` values are summed into ``llm_calls``; tokens and
    turns are never call-count proxies.

    Tokens come from the top-level ``usage`` only; its ``iterations``
    list is never added to it. On 2.1.296 that ``usage`` is the parent
    conversation's tokens alone, while ``total_cost_usd`` (and
    ``modelUsage``) include any subagent, so the record pairs the whole
    session's cost with the parent's tokens (measured on the 2.1.296
    fixtures; README "Known limitations").
    """
    session_id = result.get("session_id") or result.get("sessionId") or ""
    cost_usd, pricing_source = map_cost(result.get("total_cost_usd"), HARNESS)

    usage = result.get("usage") or {}
    tokens: dict[str, int] = {}
    for src, dst in (
        ("input_tokens", "input"),
        ("output_tokens", "output"),
        ("cache_read_input_tokens", "cache_read"),
        ("cache_creation_input_tokens", "cache_write"),
        ("reasoning_tokens", "reasoning"),
    ):
        value = usage.get(src)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            tokens[dst] = value

    model_usage = result.get("modelUsage") or {}
    models = list(model_usage) or None
    primary_model = None
    if model_usage:
        primary_model = max(
            model_usage,
            key=lambda m: (
                model_usage[m].get("costUSD") or 0,
                model_usage[m].get("outputTokens") or 0,
            ),
        )
    llm_calls = None
    explicit_calls = [
        mu["modelCalls"]
        for mu in model_usage.values()
        if isinstance(mu, dict)
        and isinstance(mu.get("modelCalls"), int)
        and not isinstance(mu.get("modelCalls"), bool)
    ]
    if explicit_calls:
        llm_calls = sum(explicit_calls)

    return build_record(
        request_id=session_id,
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=utc_now_iso(),
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        cost_is_partial=bool(result.get("cost_is_partial", False)),
        tokens=tokens,
        harness=HARNESS,
        runtime="cli",
        origin_kind="human",
        session_id=session_id,
        model=primary_model,
        models=models,
        turns=result.get("num_turns"),
        llm_calls=llm_calls,
        cost_basis=resolve_cost_basis(cost_basis),
        tags=_tags_for(session_id, cwd),
        **_billing_for(cwd, billing.claude_code_reported_provider(model_usage)),
    )


# --------------------------------------------------------------------------
# Turn grain (the default): one record per user turn
# --------------------------------------------------------------------------

GRAIN_TURN = "turn"
GRAIN_SESSION = "session"
SYNTHETIC_MODEL = "<synthetic>"
# Fixed namespace for the deterministic ``alr_id`` of turn and session records.
_ID_NAMESPACE = uuid.UUID("0b1c6a52-4f0f-5d0e-9a53-6f0a7c1d2e34")


def turn_request_id(session_id: str, turn_index: int) -> str:
    """``<session id>:t<NNNN>``: a turn's ``request_id`` (index zero-padded to 4)."""
    return f"{session_id}:t{turn_index:04d}"


def subagent_turn_request_id(parent_session_id: str, agent: str, turn_index: int) -> str:
    """``<session id>:sub:<agentId>:t<NNNN>``: a subagent turn's ``request_id``."""
    return f"{subagent_request_id(parent_session_id, agent)}:t{turn_index:04d}"


def _deterministic_alr_id(request_id: str, attempt: int) -> str:
    """The same request and attempt always get the same ``alr_id``.

    Keyed by ``request_id`` (it holds the session id and the turn index;
    a subagent's also holds its agentId, so its turns never collide with
    the parent's) and the restatement ordinal.
    """
    return str(uuid.uuid5(_ID_NAMESPACE, f"{request_id}#{attempt}"))


def eager_turn_index_at_ups(lines: list[dict[str, Any]], prompt_id: str | None,
                            numbering: str | None = None) -> int:
    """The eager ``turn_index`` of the turn a ``UserPromptSubmit`` opens.

    ``lines`` is the transcript as it stands when the hook fires. If an
    opening line (``opening_flags``) already carries ``prompt_id``, its 1-based
    position among the opening lines; else turns opened so far + 1. Either
    way it is the index ``parse_turns`` gives that turn later, whether or not
    Claude Code has written the new prompt's line yet.
    """
    opened = 0
    for entry, opens in zip(lines, opening_flags(lines, numbering)):
        if opens:
            opened += 1
            if prompt_id and entry.get("promptId") == prompt_id:
                return opened
    return opened + 1


# The two turn numberings a session can be pinned to (``session_numbering``).
# ``model-call``: a prompt that never reaches the model takes no index.
# ``every-prompt``: every user line with words takes one (sessions first
# numbered before that rule; their records keep their indexes).
NUMBERING_CALL = commands.NUMBERING_CALL
NUMBERING_LEGACY = commands.NUMBERING_LEGACY

# Built-in slash commands known to run locally (no model call). A FAST PATH
# only: the transcript decides (``opening_flags``), so a command missing here
# costs nothing. ``/compact`` is not here: it makes a summary call.
LOCAL_COMMANDS = frozenset({
    "add-dir", "agents", "bug", "clear", "config", "context", "cost", "doctor",
    "exit", "export", "help", "hooks", "ide", "login", "logout", "mcp", "memory", "model",
    "permissions", "plugin", "quit", "release-notes", "resume", "status", "terminal-setup",
    "theme", "usage", "vim",
})
# Transcript lines a harness writes for a slash command or a background-task notice.
_NO_CALL_PREFIXES = (
    "<task-notification>", "<local-command-caveat>", "<local-command-stdout>",
    "<local-command-stderr>", "<command-name>", "<command-message>",
)
_SLASH = re.compile(r"\s*/([A-Za-z0-9][A-Za-z0-9_.:-]*)(?=\s|$)")
# The ``origin.kind`` Claude Code writes on a background task's notice line.
NOTICE_ORIGIN = "task-notification"


def _origin_kind(entry: dict[str, Any]) -> str | None:
    origin = entry.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    return kind if isinstance(kind, str) and kind else None


def prompt_makes_model_call(prompt: Any) -> bool:
    """The hook's fast path: False for a prompt known never to reach the model
    (a ``<task-notification>`` notice or a listed built-in such as ``/cost``).
    Anything else is assumed to make a call; when it does not (an unlisted
    built-in), the transcript corrects the journal (``taghook``)."""
    if not isinstance(prompt, str):
        return True
    text = prompt.lstrip()
    if text.startswith(_NO_CALL_PREFIXES):
        return False
    m = _SLASH.match(prompt)
    return not (m and m.group(1) in LOCAL_COMMANDS)


def _user_text(entry: dict[str, Any]) -> str | None:
    if entry.get("type") != "user":
        return None
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                return text if isinstance(text, str) else ""
            if isinstance(block, str) and block.strip():
                return block
    return None


def _command_line(entry: dict[str, Any]) -> bool:
    """A user line a harness wrote for a slash command or a notice: its caveat,
    name, message or output, or a task notification. Whether it opens a turn
    depends on whether the model answered it (``opening_flags``)."""
    text = _user_text(entry)
    if text is None:
        return False
    if _origin_kind(entry) == NOTICE_ORIGIN:
        return True
    return not prompt_makes_model_call(text)


def is_user_turn(entry: dict[str, Any]) -> bool:
    """A user line that opens a turn on its own: it carries the person's words.

    ``message.content`` is a string, or a list holding a ``text`` block or
    a non-blank bare string. A list of ``tool_result`` blocks only is the
    harness returning tool output to the model: not a turn. A command or
    notice line (``_command_line``) is not one either; it opens a turn only
    when an assistant reply follows it (``opening_flags``).
    """
    return _user_text(entry) is not None and not _command_line(entry)


def _real_reply(entry: dict[str, Any]) -> bool:
    if entry.get("type") != "assistant":
        return False
    message = entry.get("message")
    if not isinstance(message, dict):
        return False
    # A <synthetic> placeholder with no usage is one the API never produced.
    return message.get("model") != SYNTHETIC_MODEL or any(extract_usage(message).values())


def _harness_note(entry: dict[str, Any]) -> bool:
    """A user line the harness writes ahead of an injected prompt: ``isMeta`` true and no
    ``origin`` (Claude Code's ``<system-reminder>`` line before a message from another
    session or a background task's notice)."""
    return entry.get("isMeta") is True and entry.get("origin") is None


def _note_of_next(entries: list[dict[str, Any]], i: int) -> bool:
    """Whether line ``i`` is a harness note that belongs to the next user line: the next
    line with words carries the same ``promptId`` and no assistant reply comes between."""
    entry = entries[i]
    pid = entry.get("promptId")
    if not _harness_note(entry) or not isinstance(pid, str) or not pid:
        return False
    for later in entries[i + 1:]:
        if _real_reply(later):
            return False
        if _user_text(later) is not None:
            return later.get("promptId") == pid
    return False


def opening_flags(entries: list[dict[str, Any]], numbering: str | None = None) -> list[bool]:
    """For each transcript line, whether it opens a turn.

    ``every-prompt`` numbering: every user line with words. ``model-call``
    (the default): a line with the person's words (``is_user_turn``); and the
    FIRST line of a run of command or notice lines that share a ``promptId``
    when the model answered it, that is when an assistant reply follows before
    the next user line of another prompt (a custom command, ``/compact``, a
    notice the model answers). No static list decides this.

    A harness note (``isMeta`` true, no ``origin``) followed by the next user
    line of the same ``promptId`` is part of that prompt and opens nothing on
    its own: the pair opens at most one turn, decided by its second line. So a
    message from another session opens one turn, and a notice the model does
    not answer opens none.
    """
    flags = [False] * len(entries)
    if numbering == NUMBERING_LEGACY:
        return [_user_text(e) is not None for e in entries]
    run_pid: Any = None
    in_run = False
    for i, entry in enumerate(entries):
        if _user_text(entry) is None:
            continue
        if _note_of_next(entries, i):
            in_run = False
            continue
        if not _command_line(entry):
            flags[i] = True
            in_run = False
            continue
        pid = entry.get("promptId")
        if in_run and pid == run_pid:
            continue  # the same command's caveat, name or output
        in_run, run_pid = True, pid
        for later in entries[i + 1:]:
            if _real_reply(later):
                flags[i] = True
                break
            if _user_text(later) is not None and not (
                    _command_line(later) and later.get("promptId") == pid):
                break
    return flags


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(int(value), 0)


def extract_usage(message: dict[str, Any]) -> dict[str, int]:
    """One message's token counters, with the cache write split 5m / 1h.

    ``cache_write`` is the flat total, always 5m + 1h. When the nested
    ``cache_creation`` object carries a split, it is trusted and any
    residual of the top-level total is kept in 5m so no token is lost;
    with no split the whole write is 5m.
    """
    usage = message.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    nested = usage.get("cache_creation")
    if not isinstance(nested, dict):
        nested = {}
    total = _count(usage.get("cache_creation_input_tokens"))
    write_5m = _count(nested.get("ephemeral_5m_input_tokens"))
    write_1h = _count(nested.get("ephemeral_1h_input_tokens"))
    if write_5m or write_1h:
        if total > write_5m + write_1h:
            write_5m += total - (write_5m + write_1h)
        total = write_5m + write_1h
    else:
        write_5m, write_1h = total, 0
    return {
        "input": _count(usage.get("input_tokens")),
        "output": _count(usage.get("output_tokens")),
        "cache_read": _count(usage.get("cache_read_input_tokens")),
        "cache_write": total,
        "cache_write_5m": write_5m,
        "cache_write_1h": write_1h,
    }


def _tool_use_count(message: dict[str, Any]) -> int:
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(
        1 for block in content if isinstance(block, dict) and block.get("type") == "tool_use"
    )


class _Msg(NamedTuple):
    message: dict[str, Any]
    ts: datetime | None
    version: str | None


class _OpenTurn:
    def __init__(self, index: int, ts: datetime | None, version: str | None,
                 prompt_id: str | None = None, origin_kind: str | None = None) -> None:
        self.index = index
        self.started = ts
        self.version = version
        self.prompt_id = prompt_id
        self.origin_kind = origin_kind
        self.messages: dict[str, _Msg] = {}


class Turn(NamedTuple):
    """One parsed turn. ``llm_calls == 0`` means it has no record to emit."""

    index: int  # 1-based over every turn the file opened
    started: datetime | None
    ends_before: datetime | None  # the next turn's opening time (its window's end)
    finished: datetime | None
    tokens: dict[str, int]  # input / output / cache_read / cache_write, zeros left out
    cache_write_5m: int
    cache_write_1h: int
    model: str | None
    models: list[str]
    llm_calls: int
    tool_call_count: int
    harness_version: str | None
    prompt_id: str | None = None  # the opening line's promptId (the UPS payload's prompt_id)
    # True when the session's reported cost cannot include this turn: a later process
    # reported it and the process that ran this turn ended with no report (``_reports``).
    outside_report: bool = False
    origin_kind: str | None = None  # the opening line's ``origin.kind``


class TurnParse(NamedTuple):
    session_id: str | None
    session_ids: list[str]
    message_ids: frozenset[str]
    dropped: frozenset[str]  # excluded message ids the file carried
    turns: list[Turn]  # every turn opened, in order
    pre_turn: int  # assistant messages before the first turn
    late_rewrites: int  # rewrites dropped because the next turn had opened
    cost_state: float | None  # the LAST cost-state figure
    cost_partial: bool
    first_ts: datetime | None
    last_ts: datetime | None
    harness_version: str | None
    prompt_ids: frozenset[str] = frozenset()  # every user line's promptId
    # Journal lines to write as a turn is emitted (``align_to_journal``): turn index ->
    # the prompt id of the line it takes over.
    journal_plan: dict[int, str | None] | None = None

    @property
    def emittable(self) -> list[Turn]:
        return [t for t in self.turns if t.llm_calls > 0]


def _summarize(open_turn: _OpenTurn, ends_before: datetime | None) -> Turn:
    tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    write_5m = write_1h = tools = 0
    output_by_model: dict[str, int] = {}
    models: list[str] = []
    finished: datetime | None = None
    version = open_turn.version
    kept = 0
    for msg in open_turn.messages.values():
        usage = extract_usage(msg.message)
        model = msg.message.get("model")
        if model == SYNTHETIC_MODEL and not any(usage.values()):
            continue  # a placeholder the API never produced
        kept += 1
        for key in tokens:
            tokens[key] += usage[key]
        write_5m += usage["cache_write_5m"]
        write_1h += usage["cache_write_1h"]
        tools += _tool_use_count(msg.message)
        if isinstance(model, str) and model:
            if model not in models:
                models.append(model)
            output_by_model[model] = output_by_model.get(model, 0) + usage["output"]
        if msg.ts is not None and (finished is None or msg.ts > finished):
            finished = msg.ts
        if msg.version:
            version = msg.version
    primary = max(output_by_model, key=lambda m: output_by_model[m]) if output_by_model else None
    return Turn(
        index=open_turn.index,
        started=open_turn.started,
        ends_before=ends_before,
        finished=finished,
        tokens={k: v for k, v in tokens.items() if v > 0},
        cache_write_5m=write_5m,
        cache_write_1h=write_1h,
        model=primary,
        models=models,
        llm_calls=kept,
        tool_call_count=tools,
        harness_version=version,
        prompt_id=open_turn.prompt_id,
        origin_kind=open_turn.origin_kind,
    )


def _outside_report(started: datetime | None, line: int,
                    reports: list[tuple[int, Any]]) -> bool:
    """Whether the session's reported cost cannot include the turn opened at ``line``.

    Claude Code writes a ``cost-state`` line when a process exits, stamped with
    that process's ``startTime`` (epoch ms), and a resumed process carries the
    figure on from the last line it finds. A process that was killed wrote none,
    so a later process's figure does not include it. The turn is outside the
    report when ``cost-state`` lines follow it and every one of them was written
    by a process that started after the turn did. Any following line without a
    ``startTime``, or no following line yet, leaves it inside (not known).
    """
    if started is None:
        return False
    after = [start for at, start in reports if at > line]
    if not after or not all(
            isinstance(s, (int, float)) and not isinstance(s, bool) for s in after):
        return False
    began = started.timestamp() * 1000
    return all(s > began for s in after)


def parse_turns(
    transcript_path: str | os.PathLike[str],
    session_id: str | None = None,
    exclude: frozenset[str] = frozenset(),
    numbering: str | None = None,
) -> TurnParse | None:
    """Split one transcript into turns. None when unreadable or empty.

    - A turn opens on ``opening_flags`` under ``numbering`` (default
      ``model-call``); custom-title lines never split.
    - Within a transcript the LAST occurrence of a ``message.id`` wins
      (streamed rewrites). A rewrite that lands after the NEXT turn has
      opened is dropped: the earlier turn keeps its occurrence.
    - Assistant messages before the first turn belong to no turn.
    - A ``<synthetic>`` message with all-zero usage is dropped; one WITH
      usage is an ordinary message. A turn left with no messages has
      ``llm_calls == 0`` and no record.
    - Messages whose id is in ``exclude`` (a subagent's copies of the
      parent's own messages) are left out.
    - The LAST ``cost-state`` line's ``totalCostUSD`` is the session's cost.
    """
    try:
        raw = Path(transcript_path).read_text(encoding="utf-8")
    except OSError:
        return None
    session_ids: list[str] = []
    message_ids: set[str] = set()
    dropped: set[str] = set()
    opened: list[_OpenTurn] = []
    current: _OpenTurn | None = None
    owner: dict[str, _OpenTurn | None] = {}  # message key -> turn holding it (None: pre-turn)
    pre_turn: set[str] = set()
    late = 0
    cost_state: float | None = None
    cost_partial = False
    first_ts = last_ts = None
    harness_version: str | None = None
    prompt_ids: set[str] = set()
    opened_at: list[int] = []  # each opened turn's line
    reports: list[tuple[int, Any]] = []  # each cost-state line: (line, its process's startTime)
    numbered: list[tuple[int, dict[str, Any]]] = []
    for line_no, line in enumerate(raw.splitlines()):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            numbered.append((line_no, entry))
    parsed_any = bool(numbered)
    flags = opening_flags([e for _, e in numbered], numbering)
    for (line_no, entry), opens in zip(numbered, flags):
        ts = _parse_timestamp(entry.get("timestamp"))
        if ts is not None:
            first_ts = ts if first_ts is None or ts < first_ts else first_ts
            last_ts = ts if last_ts is None or ts > last_ts else last_ts
        if isinstance(entry.get("sessionId"), str):
            session_id = entry["sessionId"]
            if session_id not in session_ids:
                session_ids.append(session_id)
        version = entry.get("version") if isinstance(entry.get("version"), str) else None
        if version:
            harness_version = version
        kind = entry.get("type")
        if kind == "user":
            if isinstance(entry.get("promptId"), str) and entry["promptId"]:
                prompt_ids.add(entry["promptId"])
            if opens:
                pid = entry.get("promptId")
                current = _OpenTurn(len(opened) + 1, ts, version,
                                    pid if isinstance(pid, str) and pid else None,
                                    _origin_kind(entry))
                opened.append(current)
                opened_at.append(line_no)
        elif kind == "assistant":
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            mid = message.get("id")
            if isinstance(mid, str) and mid:
                message_ids.add(mid)
                if mid in exclude:
                    dropped.add(mid)
                    continue
                key = mid
            else:
                key = f"anon-line-{line_no}"
            if current is None:
                pre_turn.add(key)
                owner[key] = None
                continue
            held = owner.get(key)
            if held is not None and held is not current:
                late += 1  # a late rewrite: the earlier turn keeps its occurrence
                continue
            pre_turn.discard(key)
            current.messages[key] = _Msg(message, ts, version)
            owner[key] = current
        elif kind == COST_STATE_TYPE:
            cost = entry.get("totalCostUSD")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                cost_state = float(cost)
                cost_partial = entry.get("hasUnknownModelCost") is True
            reports.append((line_no, entry.get("startTime")))
    if not parsed_any:
        return None
    turns = [
        _summarize(t, opened[i + 1].started if i + 1 < len(opened) else None)
        ._replace(outside_report=_outside_report(t.started, opened_at[i], reports))
        for i, t in enumerate(opened)
    ]
    return TurnParse(
        session_id=session_id,
        session_ids=session_ids,
        message_ids=frozenset(message_ids),
        dropped=frozenset(dropped),
        turns=turns,
        pre_turn=len(pre_turn),
        late_rewrites=late,
        cost_state=cost_state,
        cost_partial=cost_partial,
        first_ts=first_ts,
        last_ts=last_ts,
        harness_version=harness_version,
        prompt_ids=frozenset(prompt_ids),
    )


def parse_subagent_turns(
    transcript_path: str | os.PathLike[str],
    parent_session_id: str,
    *,
    parent_message_ids: frozenset[str] = frozenset(),
    numbering: str | None = None,
) -> TurnParse | None:
    """``parse_turns`` for a subagent file, under the parent's session id.

    Messages the parent transcript also carries are left out. Raises
    ``ForeignSubagentTranscript`` when a line's ``sessionId`` is not the
    parent's. Any cost-state line in it is ignored by the callers: the
    session's figure covers its subagents.
    """
    parsed = parse_turns(transcript_path, parent_session_id, frozenset(parent_message_ids),
                         numbering)
    if parsed is None:
        return None
    foreign = [sid for sid in parsed.session_ids if sid != parent_session_id]
    if foreign:
        raise ForeignSubagentTranscript(
            f"{FOREIGN_SESSION} {foreign[0]!r} != parent session "
            f"{parent_session_id!r} in {transcript_path}; not emitted", transcript_path
        )
    return parsed


def parent_turn_of(parent: TurnParse | None, child: TurnParse) -> Turn | None:
    """The parent turn whose window holds the child's first line, or None.

    A turn's window runs from its opening line to the next turn's
    opening line (the last turn's has no end). Only turns that have a
    record count, so the link never names a request that does not exist.
    """
    start = child.first_ts
    if parent is None or start is None:
        return None
    for turn in parent.emittable:
        if turn.started is None or start < turn.started:
            continue
        if turn.ends_before is None or start < turn.ends_before:
            return turn
    return None


def parent_for_child(
    parent: TurnParse | None, child: TurnParse, session_id: str
) -> str:
    """The request id of ``parent_turn_of``, else the session."""
    turn = parent_turn_of(parent, child)
    return turn_request_id(session_id, turn.index) if turn is not None else session_id


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _turn_record(
    turn: Turn,
    *,
    request_id: str,
    session_id: str,
    parent_request_id: str,
    with_index: bool,
    agent_id: str | None,
    attempt: int,
    supersedes: str | None,
    fallback_version: str | None,
    tags: list[str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    cost: dict[str, Any] | None = None,
    cost_basis: str | None = None,
    problems: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    started = turn.started
    finished = turn.finished or started
    wall_ms = None
    if started is not None and turn.finished is not None:
        wall_ms = int((turn.finished - started).total_seconds() * 1000)
    record = build_record(
        request_id=request_id,
        alr_id=_deterministic_alr_id(request_id, attempt),
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=_iso(finished) or utc_now_iso(),
        # The turn's cost is inside the session's: its figure is a SHARE of it
        # (``cost_usd`` stays null). A measured share carries no allocation; an
        # allocated one names the method. Both are measured against, or
        # allocated from, the harness's own figure. A turn outside the session's
        # reported figure (``Turn.outside_report``) is ``separate``: its own cost,
        # a measured figure or null (a reader estimates it), never a share.
        cost_usd=cost["cost_usd"] if cost and turn.outside_report else None,
        cost_share_usd=cost["cost_usd"] if cost and not turn.outside_report else None,
        cost_allocation=cost.get("allocation") if cost and not turn.outside_report else None,
        pricing_source="harness_reported" if cost else "unknown",
        cost_basis=resolve_cost_basis(cost_basis) if cost else None,
        tokens=turn.tokens,
        harness=HARNESS,
        harness_version=turn.harness_version or fallback_version,
        runtime="cli",
        origin_kind="human",
        session_id=session_id,
        model=turn.model,
        models=turn.models or None,
        turns=1,
        llm_calls=turn.llm_calls,
        tool_call_count=turn.tool_call_count,
        wall_ms=wall_ms,
        started_at=_iso(started),
        attempt=attempt,
        supersedes=supersedes,
        turn_index=turn.index if with_index else None,
        parent_request_id=parent_request_id,
        parent_inclusion="separate" if turn.outside_report else "cost_in_parent",
        tags=tags,
        **_billing_for(cwd),
    )
    if turn.outside_report:
        problems = list(problems or []) + [{"problem": PROBLEM_OUTSIDE_REPORT}]
    # An extension object (open-world fields never start with ``alr_``).
    record["claude_code_usage"] = {
        "cache_write_5m": turn.cache_write_5m,
        "cache_write_1h": turn.cache_write_1h,
    }
    if cost and cost.get("by_query_source"):
        # Extension: the measured sum by the call that made it (main thread,
        # session title, prompt suggestion, subagent, ...).
        record["claude_code_cost"] = {
            "by_query_source": {k: v for k, v in sorted(cost["by_query_source"].items())}}
    if problems:
        # Extension: why the measured figures may be incomplete or unmatched.
        record.setdefault("claude_code_cost", {})["problems"] = problems
    return record


def session_partial(parsed: TurnParse) -> bool:
    """The session's reported figure is known to be incomplete: the harness says
    so (``hasUnknownModelCost``), or a turn with a record ran in a process that
    ended with no cost report (``Turn.outside_report``: a kill)."""
    return parsed.cost_partial or any(t.outside_report for t in parsed.emittable)


def _session_record(
    parsed: TurnParse,
    *,
    session_id: str,
    turn_count: int,
    agent_id: str | None,
    cost_basis: str | None,
    attempt: int,
    supersedes: str | None,
    tags: list[str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    cost_usd, pricing_source = map_cost(parsed.cost_state, HARNESS)
    wall_ms = None
    if parsed.first_ts is not None and parsed.last_ts is not None:
        wall_ms = int((parsed.last_ts - parsed.first_ts).total_seconds() * 1000)
    return build_record(
        request_id=session_id,
        alr_id=_deterministic_alr_id(session_id, attempt),
        agent_id=resolve_agent_id(agent_id),
        outcome="ok",
        finished_at=_iso(parsed.last_ts) or utc_now_iso(),
        cost_usd=cost_usd,
        pricing_source=pricing_source,
        cost_is_partial=session_partial(parsed),
        tokens=None,
        harness=HARNESS,
        harness_version=parsed.harness_version,
        runtime="cli",
        origin_kind="human",
        session_id=session_id,
        turns=turn_count,
        wall_ms=wall_ms,
        started_at=_iso(parsed.first_ts),
        cost_basis=resolve_cost_basis(cost_basis),
        attempt=attempt,
        supersedes=supersedes,
        tags=tags,
        **_billing_for(cwd),
    )


def _token_sum(tokens: Any) -> int:
    return sum(v for v in tokens.values() if isinstance(v, int)) if isinstance(tokens, dict) else 0


def _measured_cost(measured: dict[str, dict[str, Any]], turn: Turn) -> dict[str, Any] | None:
    """The turn's cost measured by telemetry, keyed by its ``prompt_id``."""
    entry = measured.get(turn.prompt_id) if turn.prompt_id else None
    if not entry:
        return None
    return {"cost_usd": entry["cost_usd"], "by_query_source": entry["by_query_source"]}


def _held_share(held: dict[str, Any]) -> Any:
    """A held turn record's share; an older record carried it in ``cost_usd``."""
    share = held.get("cost_share_usd")
    return share if share is not None else held.get("cost_usd")


def _same_cost(held: dict[str, Any], cost: dict[str, Any]) -> bool:
    old = held.get("cost_share_usd")
    return (isinstance(old, (int, float))
            and (held.get("cost_allocation") or None) == (cost.get("allocation") or None)
            and abs(old - cost["cost_usd"]) < 1e-9)


ALLOCATION_TOKEN_WEIGHTED = "token-weighted"     # by raw tokens: the fallback when unpriced
ALLOCATION_PRICE_WEIGHTED = "price-weighted"     # by tokens at list price
PROBLEM_TELEMETRY_UNMATCHED = "telemetry_prompt_unmatched"
# A turn whose process ended with no cost report (killed) while a later process
# reported the session's figure: the figure does not include it.
PROBLEM_OUTSIDE_REPORT = "process_ended_without_cost_report"


def _journal_prompt_ids(session_id: str, cwd: Any) -> set[str]:
    try:
        lines = taghook.context(HARNESS, session_id, cwd).store().turns_of(commands.TURN_LINE)
    except Exception:  # noqa: BLE001 - the check then rests on the transcript alone
        return set()
    return {x["prompt_id"] for x in lines if isinstance(x.get("prompt_id"), str)}


def check_telemetry(
    parsed: TurnParse, measured: dict[str, dict[str, Any]], session_id: str, cwd: Any = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    """Telemetry sums keyed by a ``prompt.id`` the session knows, and the problem if any.

    The join (telemetry ``prompt.id`` == the hooks' ``prompt_id`` == the
    transcript's ``promptId``) is assumed, not proven by this code. It is
    checked on every emission: a telemetry ``prompt.id`` that matches no
    prompt of the transcript or the turn journal is a recorded problem
    (``PROBLEM_TELEMETRY_UNMATCHED``, with the unmatched count and cost) and a
    stderr note. Its cost is never dropped: it stays in the session total that
    the allocation (price-weighted, or token-weighted when a turn has no price)
    shares over the turns with no measured cost.
    When NO telemetry id matches, the join does not hold for this session and
    every turn falls back to the allocation.
    """
    if not measured:
        return measured, None
    known = set(parsed.prompt_ids) | {t.prompt_id for t in parsed.turns if t.prompt_id}
    unmatched = [pid for pid in measured if pid not in known]
    if unmatched:
        known |= _journal_prompt_ids(session_id, cwd)
        unmatched = [pid for pid in measured if pid not in known]
    if not unmatched:
        return measured, None
    cost = sum(measured[pid]["cost_usd"] for pid in unmatched)
    problem = {"problem": PROBLEM_TELEMETRY_UNMATCHED, "unmatched_prompts": len(unmatched),
               "unmatched_cost_usd": cost}
    matched = {pid: v for pid, v in measured.items() if pid not in unmatched}
    print(f"alr-emit-claude: {clean(session_id)}: {len(unmatched)} telemetry prompt.id(s) match no "
          f"prompt of the session (${cost:.6f}); "
          + ("no telemetry id matches: every turn falls back to the allocation"
             if not matched else "left in the session total for the allocation"),
          file=sys.stderr)
    return matched, problem


def _price_weights(turns: list[Turn]) -> tuple[dict[int, float] | None, str]:
    """Each turn's tokens at list price: every token type (input, output, cache read,
    cache write) times its rate in the price book in use, for the turn's model on the
    UTC date of the turn's end. The book and the lookup are the cost estimate's
    (``viewer.pricebook.load_price_book`` and ``PriceBook.rates_on`` on the date
    ``pricing_day`` reads from the record's ``finished_at``).

    ``(None, why)`` when the book cannot be read, or a turn's model has no price on
    its date, or a token type it used has no rate: the session then falls back to
    the raw-token split (``_allocations``).
    """
    from alr_emit.viewer import pricebook

    try:
        book = pricebook.load_price_book()
    except Exception as exc:  # noqa: BLE001 - no book: the raw-token split, said so
        return None, f"no price book could be read ({exception_detail(exc)})"
    weights: dict[int, float] = {}
    for turn in turns:
        day = pricebook.pricing_day({"finished_at": _iso(turn.finished or turn.started)})
        rates = book.rates_on(turn.model, day)
        if rates is None:
            return None, (f"the price book has no price for {clean(str(turn.model))} "
                          f"on {day or 'an unknown date'}")
        weight = 0.0
        for key in pricebook.RATE_KEYS:
            count = turn.tokens.get(key, 0) or 0
            if not count:
                continue
            if rates.get(key) is None:
                return None, (f"the price book has no {key} rate for "
                              f"{clean(str(turn.model))} on {day}")
            weight += count * float(rates[key])
        weights[turn.index] = weight
    return weights, ""


def _allocations(parsed: TurnParse, measured: dict[str, dict[str, Any]],
                 session_id: str = "") -> tuple[dict[int, float], str]:
    """The session cost left after the measured turns, shared over the turns
    that have no measured cost, and the allocation the shares carry.

    Each turn's weight is its tokens at list price (``_price_weights``):
    ``ALLOCATION_PRICE_WEIGHTED``. When any of those turns has no price, the
    whole session is split by raw tokens instead (all counters, as before):
    ``ALLOCATION_TOKEN_WEIGHTED``, and a stderr note says why. Either way each
    share is the rest times the turn's weight over the weights' sum, so the
    shares add up to the rest.

    Needs the session's FINAL ``cost-state`` figure, so it is asked only when
    the session ends; with no figure, no unmetered turn, or no tokens, nothing.
    """
    total, _ = map_cost(parsed.cost_state, HARNESS)
    if total is None:
        return {}, ""
    # A turn the reported figure cannot include (``Turn.outside_report``) takes no share of it.
    turns = [t for t in parsed.emittable if not t.outside_report]
    rest = total - sum(measured[t.prompt_id]["cost_usd"] for t in turns
                       if t.prompt_id in measured)
    open_turns = [t for t in turns if t.prompt_id not in measured]
    if rest <= 0 or sum(_token_sum(t.tokens) for t in open_turns) <= 0:
        return {}, ""
    priced, why = _price_weights(open_turns)
    if priced is not None and sum(priced.values()) > 0:
        weights, allocation = priced, ALLOCATION_PRICE_WEIGHTED
    else:
        weights = {t.index: float(_token_sum(t.tokens)) for t in open_turns}
        allocation = ALLOCATION_TOKEN_WEIGHTED
        print(f"alr-emit-claude: {clean(session_id)}: the session's cost is split over its "
              f"turns by raw tokens ({ALLOCATION_TOKEN_WEIGHTED}), not by price: "
              f"{why or 'the priced tokens weigh nothing'}", file=sys.stderr)
    weight = sum(weights.values())
    return {t.index: rest * weights[t.index] / weight for t in open_turns}, allocation


def _kept_cost(held: dict[str, Any] | None) -> dict[str, Any] | None:
    """A restatement for other reasons keeps the figure the turn already carried."""
    if held is None or not isinstance(_held_share(held), (int, float)):
        return None
    return {"cost_usd": _held_share(held), "allocation": held.get("cost_allocation"),
            "by_query_source": (held.get("claude_code_cost") or {}).get("by_query_source")}


def _emit_turn_set(
    parsed: TurnParse,
    *,
    session_id: str,
    id_for: Any,
    parent_request_id: str,
    with_index: bool,
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
    parent_turn: Turn | None = None,
    withheld: dict[str, Any] | None = None,
) -> int:
    """Emit each turn that has no record yet, or that grew once. Returns the count written.

    ``withheld`` (a session's own turns) is filled with whether the allocation ran and the
    share of each turn metered off (``turns``), which has no record to carry it.

    The sink is the idempotency store: a ``request_id`` already there with
    the same figures is skipped. A turn that grew since (more messages or
    more tokens) is superseded ONCE; growth after that is a stderr note.

    Tags: a session turn takes journal line ``turn.index`` (written
    at its ``UserPromptSubmit``; then the record also carries
    ``turn_index_space: "eager"``), else the state now. A subagent's turn
    (``with_index`` False) inherits the spawning parent turn's line: the
    one whose ``prompt_id`` its opening line carries, else ``parent_turn``.
    A turn journalled while metering was stopped is a recorded gap: no record.
    """
    written = 0
    cwd = getattr(args, "cwd", None)
    spool = otel.Spool()
    measured = otel.turn_costs(session_id, spool) if with_index else {}
    problems = []
    if with_index:
        full = spool.problem(session_id)
        if full:
            problems.append(full)
        measured, unmatched = check_telemetry(parsed, measured, session_id, cwd)
        if unmatched:
            problems.append(unmatched)
    allocate = (getattr(args, "allocate_cost", True)
                and os.environ.get(ENV_ALLOCATE, "").strip().lower() not in ("off", "0", "no"))
    shares, allocation = (_allocations(parsed, measured, session_id) if with_index and allocate
                          else ({}, ""))
    if withheld is not None:
        withheld.update(ran=bool(shares), turns=[])
    for turn in parsed.emittable:
        cost = _measured_cost(measured, turn)
        if cost is None and turn.index in shares:
            cost = {"cost_usd": shares[turn.index], "allocation": allocation}
        plan = parsed.journal_plan or {}
        if with_index and turn.index in plan and id_for(turn.index) not in last:
            # Its first record: journal the turn under its own prompt id first
            # (``align_to_journal``), with the tags in force when it started.
            taghook.journal_at_close(
                HARNESS, session_id, turn.index, turn.prompt_id, plan[turn.index],
                at=_iso(turn.started),
                tags=taghook.tags_at(HARNESS, session_id, turn.started, cwd), cwd=cwd)
        if with_index:
            stamp = taghook.turn_stamp(HARNESS, session_id, turn.index,
                                       native_key=turn.prompt_id, cwd=cwd)
        else:
            stamp = taghook.turn_stamp(
                HARNESS, None, None, cwd=cwd,
                parent=(session_id, parent_turn.index if parent_turn else None,
                        turn.prompt_id))
        if not stamp.emitting:
            # A turn metered off has no record: its share is withheld, and the session
            # record states it as unallocated (``_emit_session_cost``).
            if withheld is not None and cost is not None:
                withheld["turns"].append({"turn_index": turn.index, "cost_usd": cost["cost_usd"]})
            continue
        request_id = id_for(turn.index)
        held = last.get(request_id)
        attempt, supersedes = 1, None
        if held is not None:
            grew = turn.llm_calls > (held.get("llm_calls") or 0) or _token_sum(
                turn.tokens
            ) > _token_sum(held.get("tokens"))
            if turn.outside_report:
                # Its own cost (measured, else null): restate when that, or the
                # inclusion it was written with, changed.
                old = held.get("cost_usd")
                new = cost["cost_usd"] if cost is not None else None
                priced = (held.get("parent_inclusion") != "separate"
                          or (old is None) != (new is None)
                          or (old is not None and abs(old - new) >= 1e-9))
            else:
                # Telemetry can arrive after the turn's Stop: restate once the sum moved.
                priced = cost is not None and not _same_cost(held, cost)
                # A record from before shares carries its turn figure in ``cost_usd``:
                # restate it once so the figure moves to ``cost_share_usd``.
                priced = priced or isinstance(held.get("cost_usd"), (int, float))
            if not grew and not priced:
                continue
            if grew and not priced and (held.get("supersedes") or (held.get("attempt") or 1) > 1):
                print(
                    f"alr-emit-claude: {clean(request_id)} grew again after its restatement; "
                    "not restated",
                    file=sys.stderr,
                )
                continue
            attempt, supersedes = lineage.get(request_id, (2, held["alr_id"]))[0], held["alr_id"]
        tags = stamp.tags
        if held is not None:
            # A restatement restates the figures, never the tags of the attempt it restates.
            tags = list(held["tags"]) if isinstance(held.get("tags"), list) and held["tags"] else None
        elif with_index and stamp.basis == "emit":
            # No journal line: the tags in force when the turn started, never the tags now.
            tags = taghook.tags_at(HARNESS, session_id, turn.started, cwd)
        record = _turn_record(
            turn,
            request_id=request_id,
            session_id=session_id,
            parent_request_id=parent_request_id,
            with_index=with_index,
            agent_id=args.agent_id,
            attempt=attempt,
            supersedes=supersedes,
            fallback_version=parsed.harness_version,
            tags=tags,
            cwd=cwd,
            cost=cost if cost is not None or turn.outside_report else _kept_cost(held),
            cost_basis=getattr(args, "cost_basis", None),
            problems=problems,
        )
        taghook.apply_stamp(record, stamp)
        sink(record)
        last[request_id] = record
        lineage[request_id] = (attempt + 1, record["alr_id"])
        written += 1
        if stamp.eager:
            taghook.mark_emitted(HARNESS, session_id, turn.index, cwd)
    return written


UNALLOCATED_METERING_STOPPED = "metering_stopped"


def _unallocated(withheld: dict[str, Any] | None) -> dict[str, Any] | None:
    """The session record's statement of the shares no turn record carries, or None.

    An extension object: ``unallocated_usd`` (the withheld shares' sum),
    ``unallocated_reason`` and the ``unallocated_turns`` they belong to.
    """
    turns = (withheld or {}).get("turns") or []
    if not (withheld or {}).get("ran") or not turns:
        return None
    return {"unallocated_usd": sum(t["cost_usd"] for t in turns),
            "unallocated_reason": UNALLOCATED_METERING_STOPPED,
            "unallocated_turns": sorted(t["turn_index"] for t in turns)}


def _same_unallocated(held: dict[str, Any], unallocated: dict[str, Any] | None) -> bool:
    old = (held.get("claude_code_cost") or {}).get("unallocated_usd")
    new = (unallocated or {}).get("unallocated_usd")
    if old is None or new is None:
        return old is None and new is None
    return abs(old - new) < 1e-9


def _emit_session_cost(
    parsed: TurnParse,
    session_id: str,
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
    withheld: dict[str, Any] | None = None,
) -> int:
    """Emit the session's cost record from the LAST ``cost-state``, if it is news.

    No ``cost-state`` line, a figure that maps to no cost (``0``: a resumed process
    that ran no turn), or no turn with a record (a session that only ran
    local commands): no record. The same figure as the current
    record: nothing. A higher figure (the session resumed and exited
    again) restates it, with ``supersedes`` and the next ``attempt``;
    each restatement carries the later cumulative figure.

    ``withheld`` (from ``_emit_turn_set``, when the allocation ran): the shares
    of turns metered off, which no record carries, are stated on the session
    record as ``claude_code_cost.unallocated_usd`` with the reason, so the
    turn shares plus that amount add up to the session's cost. The same figure
    with another unallocated amount restates the record.
    """
    if parsed.cost_state is None or not parsed.emittable:
        return 0
    cost_usd, _ = map_cost(parsed.cost_state, HARNESS)
    if cost_usd is None:
        return 0  # a figure of 0 is no figure: a null-cost session record is never written
    unallocated = _unallocated(withheld)
    held = last.get(session_id)
    attempt, supersedes = 1, None
    if held is not None:
        old = held.get("cost_usd")
        raised = old is None or cost_usd > old
        flagged = (
            cost_usd == old and session_partial(parsed) and not held.get("cost_is_partial")
        )
        restated_gap = (
            cost_usd == old and withheld is not None and withheld.get("ran")
            and not _same_unallocated(held, unallocated)
        )
        if not (raised or flagged or restated_gap):
            return 0
        attempt, supersedes = lineage.get(session_id, (2, held["alr_id"]))[0], held["alr_id"]
    record = _session_record(
        parsed,
        session_id=session_id,
        turn_count=len(parsed.emittable),
        agent_id=args.agent_id,
        cost_basis=args.cost_basis,
        attempt=attempt,
        supersedes=supersedes,
        tags=_tags_for(session_id, getattr(args, "cwd", None)),
        cwd=getattr(args, "cwd", None),
    )
    if unallocated is not None:
        record["claude_code_cost"] = unallocated
    sink(record)
    last[session_id] = record
    lineage[session_id] = (attempt + 1, record["alr_id"])
    return 1


def _note_turn_parse(parsed: TurnParse, label: str) -> None:
    if parsed.pre_turn:
        print(
            f"alr-emit-claude: {clean(label)}: {parsed.pre_turn} assistant message(s) before the "
            "first turn belong to no turn; not recorded",
            file=sys.stderr,
        )
    if parsed.late_rewrites:
        print(
            f"alr-emit-claude: {clean(label)}: {parsed.late_rewrites} late rewrite(s) after the "
            "next turn opened dropped",
            file=sys.stderr,
        )


def _emit_session_turns(
    parsed: TurnParse,
    session_id: str,
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
) -> int:
    """A session's turns, then its cost record. Returns the records written."""
    _note_turn_parse(parsed, session_id)
    withheld: dict[str, Any] = {}
    written = _emit_turn_set(
        parsed,
        session_id=session_id,
        id_for=lambda i: turn_request_id(session_id, i),
        parent_request_id=session_id,
        with_index=True,
        args=args,
        sink=sink,
        lineage=lineage,
        last=last,
        withheld=withheld,
    )
    return written + _emit_session_cost(parsed, session_id, args, sink, lineage, last, withheld)


def _emit_subagent_turns(
    path: Path,
    parent_session_id: str,
    agent: str,
    parent: TurnParse | None,
    parent_ids: frozenset[str],
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
    numbering: str | None = None,
) -> int:
    """One subagent transcript's turns, numbered like its parent session's.
    Raises ``ForeignSubagentTranscript``."""
    child = parse_subagent_turns(path, parent_session_id, parent_message_ids=parent_ids,
                                 numbering=numbering)
    if child is None:
        print(
            f"alr-emit-claude: no parseable subagent transcript in {clean(path)}; skipping",
            file=sys.stderr,
        )
        return 0
    if child.dropped:
        print(
            f"alr-emit-claude: subagent {clean(subagent_request_id(parent_session_id, agent))}: "
            f"{len(child.dropped)} message(s) already in the parent transcript dropped",
            file=sys.stderr,
        )
    _note_turn_parse(child, subagent_request_id(parent_session_id, agent))
    return _emit_turn_set(
        child,
        session_id=parent_session_id,
        id_for=lambda i: subagent_turn_request_id(parent_session_id, agent, i),
        parent_request_id=parent_for_child(parent, child, parent_session_id),
        with_index=False,
        args=args,
        sink=sink,
        lineage=lineage,
        last=last,
        parent_turn=parent_turn_of(parent, child),
    )


def _held_session_turns(last: dict[str, dict[str, Any]], session_id: str) -> list[dict[str, Any]]:
    """The current records of a session's own turns (``<session>:tNNNN``)."""
    pattern = re.compile(re.escape(session_id) + r":t(\d{4,})", re.ASCII)   # int() reads any digit
    out = []
    for rid, rec in last.items():
        m = pattern.fullmatch(rid) if isinstance(rid, str) else None
        if m:
            out.append(dict(rec, _index=int(m.group(1))))
    return out


def _agrees(parsed: TurnParse, held: list[dict[str, Any]]) -> bool:
    """Every held turn record names a turn of ``parsed`` with a record and the
    same opening time: the records were numbered the way ``parsed`` numbers."""
    by_index = {t.index: t for t in parsed.turns}
    for rec in held:
        turn = by_index.get(rec["_index"])
        if turn is None or turn.llm_calls == 0 or rec.get("started_at") != _iso(turn.started):
            return False
    return True


def align_to_journal(
    parsed: TurnParse | None,
    journal: dict[int, dict[str, Any]],
    last: dict[str, dict[str, Any]],
    session_id: str,
) -> TurnParse | None:
    """Give each turn the index the turn journal reserved for its prompt.

    The hook reserves a turn's index at its ``UserPromptSubmit`` (journal line
    ``n``, keyed by the prompt id). The transcript can number the same prompt
    differently later: a line written after the reservation (a background
    task's notice arriving while the previous turn is still closing) can open
    a turn ahead of it. The reservation wins, so the turn takes exactly one
    index, the record and the journal agree, and the record is stamped from its
    own journal line. A turn moves only when its prompt id holds exactly one
    journal line, no other turn with a record holds that index, and no record
    was written for it yet under its transcript index (a written record keeps
    its ``request_id``). The turn with no record that held the index, if any,
    takes the moved turn's old one.

    An answered background-task notice (its opening line's ``origin.kind`` is
    ``task-notification``) whose prompt id holds no journal line takes over a
    reservation no turn can use (``_unusable_reservation``): one made by a
    prompt that opened no turn with a model call and never will, or by a prompt
    the transcript does not show YET. That last case is a guess: a prompt typed
    and queued while a turn runs journals its reservation when it is queued (the
    submit comes before the earlier turn closes) and its transcript line lands
    later, so a reservation whose prompt the transcript does not show yet may
    still be needed by that queued prompt, whose own turn is then left without a
    journal line. It takes the lowest such index after the turn
    before it and at most its own transcript index (a reservation is made before
    the lines that push the transcript's count up). ``journal_plan`` names the
    line it takes over, which the emitter rewrites for the notice's prompt id
    as the record is written (``_emit_turn_set``), so the journal and the
    records agree. With no such reservation and no journal line at its own
    index, the plan journals the notice there (its submit journalled nothing:
    the hook's fast path), so its record is in the journal's index space like
    every other turn's and every reader that keeps to that space lists it.
    """
    if parsed is None or not journal:
        return parsed
    by_prompt: dict[str, list[int]] = {}
    for n, line in journal.items():
        pid = line.get("prompt_id")
        if isinstance(pid, str) and pid:
            by_prompt.setdefault(pid, []).append(n)
    taken = {t.index for t in parsed.emittable}
    swap: dict[int, int] = {}
    for turn in parsed.emittable:
        reserved = by_prompt.get(turn.prompt_id or "")
        if not reserved or len(reserved) != 1 or reserved[0] == turn.index:
            continue
        n = reserved[0]
        if n in taken or n in swap or turn.index in swap:
            continue
        held = last.get(turn_request_id(session_id, turn.index))
        if held is not None and held.get("started_at") == _iso(turn.started):
            continue  # already written under its transcript index: it keeps it
        there = last.get(turn_request_id(session_id, n))
        if there is not None and there.get("started_at") != _iso(turn.started):
            continue  # another turn's record holds that index
        swap[turn.index], swap[n] = n, turn.index
    # Transcript order, each turn under the index it has now.
    turns = [t._replace(index=swap.get(t.index, t.index)) for t in parsed.turns]
    plan = _take_unusable_reservations(turns, journal, by_prompt, last, session_id)
    if not swap and not plan:
        return parsed
    return parsed._replace(turns=sorted(turns, key=lambda t: t.index),
                           journal_plan=plan or None)


def _unusable_reservation(line: dict[str, Any], turns: list[Turn]) -> bool:
    """Whether a journal line reserves an index no turn of its own prompt can use: the
    prompt opened no turn with a model call and has no turn still open (the last one
    opened), or the transcript shows no turn of it at all. The second case cannot tell
    a prompt that will never open a turn from one queued behind the running turn (its
    reservation is made when it is queued and its line lands in the transcript later),
    which may still need the index. A line written while metering was stopped is
    never taken over."""
    pid = line.get("prompt_id")
    if not isinstance(pid, str) or not pid or line.get("emitting") is False:
        return False
    last = len(turns) - 1
    return not any(t.prompt_id == pid and (t.llm_calls > 0 or i == last)
                   for i, t in enumerate(turns))


def _take_unusable_reservations(
    turns: list[Turn],
    journal: dict[int, dict[str, Any]],
    by_prompt: dict[str, list[int]],
    last: dict[str, dict[str, Any]],
    session_id: str,
) -> dict[int, str | None]:
    """Give each answered notice with no journal line of its own an unusable reservation
    (``align_to_journal``), in place on ``turns``; returns the journal plan."""
    plan: dict[int, str | None] = {}
    taken = {t.index for t in turns if t.llm_calls > 0}
    before = 0  # the index of the last turn with a record so far
    for pos, turn in enumerate(turns):
        if turn.llm_calls == 0:
            continue
        k = turn.index
        if (turn.origin_kind == NOTICE_ORIGIN and turn.prompt_id
                and turn.prompt_id not in by_prompt):
            held = last.get(turn_request_id(session_id, k))
            if held is None or held.get("started_at") != _iso(turn.started):
                for n in sorted(journal):
                    if not before < n <= k or n in plan or (n != k and n in taken):
                        continue
                    if not _unusable_reservation(journal[n], turns):
                        continue
                    there = last.get(turn_request_id(session_id, n))
                    if there is not None and there.get("started_at") != _iso(turn.started):
                        continue  # another turn's record holds that index
                    plan[n] = journal[n]["prompt_id"]
                    if n != k:
                        for i, other in enumerate(turns):
                            if other.index == n:
                                turns[i] = other._replace(index=k)
                        turns[pos] = turn._replace(index=n)
                        taken.discard(k)
                        taken.add(n)
                        k = n
                    break
                else:
                    if held is None and k not in journal:
                        plan[k] = None  # no line holds it: journal it under its own index
        before = max(before, k)
    return plan


def _journal_of(ctx: Any) -> dict[int, dict[str, Any]]:
    if ctx is None:
        return {}
    try:
        return commands.live_journal(ctx.store())
    except (ValueError, OSError):
        return {}


def session_numbering(
    transcript_path: str | os.PathLike[str],
    session_id: str | None,
    last: dict[str, dict[str, Any]],
    *,
    pin: bool = False,
) -> tuple[TurnParse | None, str]:
    """Parse a session under ITS turn numbering; ``(parse, numbering)``.

    The numbering is pinned per session, so a turn already emitted keeps its
    ``request_id``: the sink's current turn records of the session decide
    (the numbering under which every one of them names the same turn); when
    both numberings or neither fit them, the session state's pin
    (``commands.NUMBERING_FIELD``); a session with neither is numbered by the
    current rule, ``model-call``. With ``pin``, an existing session state is
    set to the numbering the records showed.
    """
    parsed = parse_turns(transcript_path, session_id=session_id, numbering=NUMBERING_CALL)
    sid = parsed.session_id if parsed is not None and parsed.session_id else session_id
    if not isinstance(sid, str) or not sid:
        return parsed, NUMBERING_CALL
    ctx = None
    pinned = None
    try:
        ctx = taghook.context(HARNESS, sid, "")
        pinned = commands.numbering_of(ctx)
    except (ValueError, OSError):
        ctx = None
    journal = _journal_of(ctx)
    parsed = align_to_journal(parsed, journal, last, sid)
    legacy = None
    fits = []
    held = _held_session_turns(last, sid)
    if parsed is not None and held:
        legacy = align_to_journal(
            parse_turns(transcript_path, session_id=session_id, numbering=NUMBERING_LEGACY),
            journal, last, sid)
        if _agrees(parsed, held):
            fits.append(NUMBERING_CALL)
        if legacy is not None and _agrees(legacy, held):
            fits.append(NUMBERING_LEGACY)
    if pinned in fits or not fits:
        numbering = pinned or NUMBERING_CALL
    elif len(fits) == 1:
        numbering = fits[0]
    else:
        numbering = NUMBERING_CALL
    if pin and ctx is not None and pinned is not None and len(fits) == 1 and numbering != pinned:
        try:
            commands.pin_numbering(ctx, numbering)
        except (ValueError, OSError) as exc:
            print(f"alr-emit-claude: numbering not pinned ({exception_detail(exc)})", file=sys.stderr)
    if numbering == NUMBERING_LEGACY:
        if legacy is None:
            legacy = align_to_journal(
                parse_turns(transcript_path, session_id=session_id, numbering=NUMBERING_LEGACY),
                journal, last, sid)
        return legacy, numbering
    return parsed, numbering


def _turn_hook_locked(
    transcript_path: str,
    event_session: Any,
    args: argparse.Namespace,
    sink: JsonlSink,
) -> None:
    """Stop / SessionEnd under the sink lock, turn grain."""
    lineage = sink.lineage(HARNESS)
    last = sink.last_records(HARNESS)
    parsed, numbering = session_numbering(transcript_path, event_session, last, pin=True)
    if parsed is None or not parsed.session_id:
        print(
            f"alr-emit-claude: no parseable session in {clean(transcript_path)}; skipping it",
            file=sys.stderr,
        )
        if not isinstance(event_session, str) or not event_session:
            return
        parsed, session_id, parent_ids = None, event_session, frozenset()
    else:
        session_id, parent_ids = parsed.session_id, parsed.message_ids
    if parsed is not None:
        _emit_session_turns(parsed, session_id, args, sink, lineage, last)
    sub_root = Path(transcript_path).parent / session_id / SUBAGENT_DIR
    try:
        if not sub_root.is_dir():
            return
        paths = sorted(sub_root.rglob(f"{SUBAGENT_PREFIX}*{TRANSCRIPT_SUFFIX}"))
    except Exception as exc:  # never break the session over a subagent
        print(f"alr-emit-claude: cannot list {clean(sub_root)} ({exception_detail(exc)}); skipping", file=sys.stderr)
        return
    for path in paths:
        try:
            agent = agent_from_name(path.name)
            if agent is None or not path.is_file():
                continue
            _emit_subagent_turns(
                path, session_id, agent, parsed, parent_ids, args, sink, lineage, last,
                numbering=numbering,
            )
        except Exception as exc:  # one bad subagent never blocks the others
            print(f"alr-emit-claude: subagent {clean(path)} ({exception_detail(exc)}); skipping", file=sys.stderr)


def _subagent_stop_turns(
    event: dict[str, Any],
    agent_path: str,
    agent_id: str,
    session_id: str,
    args: argparse.Namespace,
    sink: JsonlSink,
) -> None:
    """SubagentStop under the sink lock, turn grain: that child's turns."""
    transcript_path = event.get("transcript_path")
    lineage = sink.lineage(HARNESS)
    last = sink.last_records(HARNESS)
    parent, numbering = (
        session_numbering(transcript_path, session_id, last)
        if isinstance(transcript_path, str) and transcript_path
        else (None, None)
    )
    parent_ids = parent.message_ids if parent is not None else frozenset()
    try:
        _emit_subagent_turns(
            Path(agent_path), session_id, agent_id, parent, parent_ids, args, sink, lineage, last,
            numbering=numbering,
        )
    except Exception as exc:  # never break the session over accounting
        print(f"alr-emit-claude: subagent {clean(agent_path)} ({exception_detail(exc)}); skipping", file=sys.stderr)


def settle_timeout() -> float:
    """Seconds a ``Stop`` hook waits for its turn's last line: ``$ALR_EMIT_SETTLE_S``, else 3.

    A value that is not a finite number >= 0 falls back to the default; 0 turns the wait off.
    """
    raw = os.environ.get(ENV_SETTLE)
    try:
        value = float(raw) if raw else DEFAULT_SETTLE_S
    except ValueError:
        return DEFAULT_SETTLE_S
    return value if math.isfinite(value) and value >= 0 else DEFAULT_SETTLE_S


def _message_text(entry: dict[str, Any]) -> str:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
            and isinstance(b.get("text"), str)
        ).strip()
    return ""


class _SettleScan:
    """Reads a transcript incrementally (only the bytes appended since the last
    poll) and tracks whether the turn's last assistant text is written yet."""

    def __init__(self, transcript_path: Any, last_message: str, prompt_id: str | None) -> None:
        self.path = transcript_path
        self.wanted = last_message.strip()
        self.prompt_id = prompt_id
        self.offset = 0
        self.pending = b""
        self.found = False

    def _step(self, found: bool, raw: bytes) -> bool:
        try:
            entry = json.loads(raw)
        except ValueError:
            return found
        if not isinstance(entry, dict):
            return found
        if (self.prompt_id and entry.get("promptId") == self.prompt_id
                and _user_text(entry) is not None):
            return False  # restart after the turn's own opening line
        if entry.get("type") == "assistant":
            text = _message_text(entry)
            if text:
                return text == self.wanted  # the LAST text must be the marker, exactly
        return found

    def poll(self) -> bool:
        try:
            with open(self.path, "rb") as fh:
                size = os.fstat(fh.fileno()).st_size
                if size < self.offset:  # replaced or truncated: start over
                    self.offset, self.pending, self.found = 0, b"", False
                fh.seek(self.offset)
                data = fh.read()
        except (OSError, TypeError, ValueError):
            return False
        self.offset += len(data)
        lines = (self.pending + data).split(b"\n")
        self.pending = lines.pop()
        for raw in lines:
            if raw.strip():
                self.found = self._step(self.found, raw)
        # A last line not yet ended by a newline counts tentatively.
        return self._step(self.found, self.pending) if self.pending.strip() else self.found


def transcript_has_final_message(
    transcript_path: Any, last_message: str, prompt_id: str | None
) -> bool:
    """True when the transcript already holds the turn's last assistant text.

    Claude Code fires ``Stop`` before it has flushed the turn's last assistant
    line (a real 2.1.296 interactive capture records the lag at all four
    Stops). The turn's LAST assistant text must equal the
    marker exactly (an earlier text that is a prefix of it does not settle).
    Only lines after the opening line of ``prompt_id`` count when that line is
    present. An unreadable file is not settled.
    """
    return _SettleScan(transcript_path, last_message, prompt_id).poll()


def settle_transcript(event: dict[str, Any], timeout: float | None = None) -> bool:
    """Wait (bounded, no lock held) until a ``Stop`` event's turn is fully written.

    A turn's record is final at its OWN ``Stop``: emitting while the last
    assistant line is still unwritten would give the turn an incomplete record
    (restated later) or none (written one turn late). The event's
    ``last_assistant_message`` is the marker; an event without one has nothing
    to wait for. Each poll reads only what was appended since the last one.
    Returns True when settled, False after the timeout (the hook then emits
    what it has; a later hook restates a turn that grew once).
    """
    last = event.get("last_assistant_message")
    if not isinstance(last, str) or not last.strip():
        return True
    limit = settle_timeout() if timeout is None else timeout
    pid = event.get("prompt_id") if isinstance(event.get("prompt_id"), str) else None
    scan = _SettleScan(event.get("transcript_path"), last, pid)
    deadline = time.monotonic() + limit
    while True:
        if scan.poll():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(SETTLE_POLL_S)


def _hook_main(args: argparse.Namespace, sink: JsonlSink) -> int:
    try:
        event = hookio.read_stdin_json()
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"alr-emit-claude: unreadable hook event ({exception_detail(exc)}); skipping", file=sys.stderr)
        return 0

    event_name = event.get("hook_event_name")
    if event_name not in args.event:
        return 0
    cwd = event.get("cwd")
    args.cwd = cwd if isinstance(cwd, str) and cwd else None

    if event_name == "SubagentStop":
        return _subagent_stop_main(event, args, sink)

    transcript_path = event.get("transcript_path")
    if not transcript_path:
        print("alr-emit-claude: hook event has no transcript_path; skipping", file=sys.stderr)
        return 0

    event_session = event.get("session_id")
    # A session's cost is final only when it ends: share it over the turns then.
    args.allocate_cost = event_name == "SessionEnd"
    if event_name == "Stop" and args.grain == GRAIN_TURN:
        settle_transcript(event)
    try:
        with sink.locked(timeout=hook_lock_timeout()):
            if args.grain == GRAIN_SESSION:
                _session_end_locked(transcript_path, event_session, args, sink)
            else:
                _turn_hook_locked(transcript_path, event_session, args, sink)
    except SinkLockTimeout as exc:
        _note_lock_timeout(exc, event_session or transcript_path)
    return 0


def _session_end_locked(
    transcript_path: str,
    event_session: Any,
    args: argparse.Namespace,
    sink: JsonlSink,
) -> None:
    """SessionEnd/Stop under the sink lock: parse, then emit the session and sweep.

    Every transcript is read HERE, at lock time, so whichever hook holds
    the lock last also holds the freshest view of the session.
    """
    parsed, info = _parse_transcript(transcript_path, session_id=event_session)
    if parsed is None or not parsed.get("session_id"):
        print(
            f"alr-emit-claude: no parseable session in {clean(transcript_path)}; skipping it",
            file=sys.stderr,
        )
        # Its subagents are still found from the event's session id;
        # with no parent message ids, nothing is deduplicated.
        if not isinstance(event_session, str) or not event_session:
            return
        parsed, session_id, parent_ids = None, event_session, frozenset()
    else:
        session_id, parent_ids = parsed["session_id"], info.message_ids
    lineage = sink.lineage(HARNESS)
    last = sink.last_records(HARNESS)
    if (parsed is not None and not _no_model_call(parsed, session_id)
            and not _older_than_current(parsed, last)):
        _emit_record(parsed, args, sink, lineage, last)
    _hook_subagents(
        Path(transcript_path).parent, session_id, parent_ids, args, sink, lineage, last
    )


def _no_model_call(parsed: dict[str, Any], session_id: str) -> bool:
    """True (with a note) for a session-grain summary with no model call at all:
    a session that only ran local commands gets no record, as at turn grain."""
    models = [m for m in (parsed.get("models") or []) if m != SYNTHETIC_MODEL]
    if parsed.get("tokens") or models:
        return False
    print(f"alr-emit-claude: {clean(session_id)}: no model call in the session; no record",
          file=sys.stderr)
    return True


def _older_than_current(parsed: dict[str, Any], last: dict[str, dict[str, Any]]) -> bool:
    """True (with a note) when the current record for this request is NEWER.

    Defence in depth: a restatement whose ``finished_at`` is older than
    the current record's never supersedes it. ``last`` is the sink's last
    record per ``request_id``, kept current by ``_emit_record`` as a run
    emits. An equal or unknown ``finished_at`` is not older. Only a
    transcript-derived end can block: a stored record without
    ``started_at`` had no timestamped line, so its ``finished_at`` is the
    emission time, and it never blocks a restatement.
    """
    current = last.get(_request_id(parsed))
    if current is None or not current.get("started_at"):
        return False
    new = _parse_timestamp(parsed.get("finished_at"))
    held = _parse_timestamp(current.get("finished_at"))
    if new is None or held is None or new >= held:
        return False
    print(
        f"alr-emit-claude: {clean(_request_id(parsed))}: transcript ends "
        f"{clean(parsed['finished_at'])}, "
        f"older than its current record ({clean(current['finished_at'])}); not emitted",
        file=sys.stderr,
    )
    return True


def hook_lock_timeout() -> float:
    """Seconds a hook waits for the sink lock: ``$ALR_EMIT_LOCK_TIMEOUT_S``, else 10.

    A value that is not a finite number >= 0 falls back to the default.
    """
    raw = os.environ.get(ENV_LOCK_TIMEOUT)
    try:
        value = float(raw) if raw else DEFAULT_LOCK_TIMEOUT_S
    except ValueError:
        return DEFAULT_LOCK_TIMEOUT_S
    if not math.isfinite(value) or value < 0:
        return DEFAULT_LOCK_TIMEOUT_S
    return value


def _note_lock_timeout(exc: SinkLockTimeout, session_id: str) -> None:
    """A hook gave up on the lock: nothing was emitted, never unlocked."""
    print(
        f"alr-emit-claude: sink lock busy ({exception_detail(exc)}); "
        f"nothing emitted for session {clean(session_id)} "
        "(the next SessionEnd or a backfill restates it)",
        file=sys.stderr,
    )


def _subagent_stop_main(
    event: dict[str, Any], args: argparse.Namespace, sink: JsonlSink
) -> int:
    """``SubagentStop``: emit ONE record for ``agent_transcript_path``.

    The event's ``agent_id`` must match the transcript's
    ``agent-<agentId>.jsonl`` name; its ``session_id`` and
    ``transcript_path`` are the parent session's (dedup source). The
    event's ``agent_type`` and ``last_assistant_message`` are never read
    into a record.
    """
    agent_path = event.get("agent_transcript_path")
    agent_id = event.get("agent_id")
    session_id = event.get("session_id")
    if not (
        isinstance(agent_path, str) and agent_path
        and isinstance(agent_id, str) and agent_id
        and isinstance(session_id, str) and session_id
    ):
        print(
            "alr-emit-claude: SubagentStop event lacks agent_transcript_path, agent_id "
            "or session_id; skipping",
            file=sys.stderr,
        )
        return 0
    named = agent_from_name(Path(agent_path).name)
    if named != agent_id:
        print(
            f"alr-emit-claude: SubagentStop agent_id {agent_id!r} does not match "
            f"{clean(agent_path)}; skipping",
            file=sys.stderr,
        )
        return 0
    transcript_path = event.get("transcript_path")
    try:
        with sink.locked(timeout=hook_lock_timeout()):
            if args.grain != GRAIN_SESSION:
                _subagent_stop_turns(event, agent_path, agent_id, session_id, args, sink)
                return 0
            # Read at lock time (the parent's ids and, in _emit_subagent,
            # the subagent's transcript).
            parent_ids = (
                transcript_message_ids(transcript_path)
                if isinstance(transcript_path, str) and transcript_path
                else frozenset()
            )
            lineage = sink.lineage(HARNESS)
            last = sink.last_records(HARNESS)
            try:
                _emit_subagent(
                    Path(agent_path), session_id, agent_id, parent_ids,
                    args, sink, lineage, last,
                )
            except Exception as exc:  # never break the session over accounting
                print(
                    f"alr-emit-claude: subagent {clean(agent_path)} ({exception_detail(exc)}); skipping",
                    file=sys.stderr,
                )
    except SinkLockTimeout as exc:
        _note_lock_timeout(exc, session_id)
    return 0


def _unchanged_since(parsed: dict[str, Any], last: dict[str, Any] | None) -> bool:
    """True when ``last`` already states this transcript (same tokens and finish)."""
    if last is None or not parsed.get("finished_at"):
        return False
    return (
        last.get("tokens") == parsed.get("tokens")
        and last.get("finished_at") == parsed.get("finished_at")
    )


def _emit_subagent(
    path: Path,
    parent_session_id: str,
    agent: str,
    parent_ids: frozenset[str],
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
    *,
    skip_unchanged: bool = True,
) -> str:
    """Parse and emit one subagent transcript.

    Returns ``"emitted"``, ``"older"`` (refused: it ends before the
    current record, see ``_older_than_current``) or ``"skipped"``. With
    ``skip_unchanged`` (hook mode), a transcript unchanged since its last
    record is not re-emitted. Raises ``ForeignSubagentTranscript`` for a
    foreign ``sessionId``.
    """
    parsed = parse_subagent_transcript(
        path, parent_session_id, agent, parent_message_ids=parent_ids
    )
    if parsed is None:
        print(
            f"alr-emit-claude: no parseable subagent transcript in {clean(path)}; skipping",
            file=sys.stderr,
        )
        return "skipped"
    if parsed["dropped_messages"]:
        print(
            f"alr-emit-claude: subagent {clean(parsed['request_id'])}: "
            f"{parsed['dropped_messages']} message(s) already in the parent transcript "
            "dropped",
            file=sys.stderr,
        )
    if _older_than_current(parsed, last):
        return "older"
    if skip_unchanged and _unchanged_since(parsed, last.get(parsed["request_id"])):
        return "skipped"
    _emit_record(parsed, args, sink, lineage, last)
    return "emitted"


def _emit_record(
    parsed: dict[str, Any],
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Append the request's chained record and make it the current one in ``last``."""
    record = _lineage_record(parsed, args, lineage)
    sink(record)
    last[record["request_id"]] = record
    return record


def _hook_subagents(
    project_dir: Path,
    session_id: str,
    parent_ids: frozenset[str],
    args: argparse.Namespace,
    sink: JsonlSink,
    lineage: dict[str, tuple[int, str]],
    last: dict[str, dict[str, Any]],
) -> None:
    """Emit each subagent transcript of one session, each guarded separately.

    The directory is ``<project_dir>/<session_id>/subagents/``, derived
    from the hook's ``transcript_path``. A subagent whose transcript is
    unchanged since its last record in the sink (``last``), or older than
    it, is not re-emitted. Messages the parent transcript carries
    (``parent_ids``) are dropped. The caller holds the sink lock.
    """
    sub_root = project_dir / session_id / SUBAGENT_DIR
    try:
        if not sub_root.is_dir():
            return
        paths = sorted(sub_root.rglob(f"{SUBAGENT_PREFIX}*{TRANSCRIPT_SUFFIX}"))
    except Exception as exc:  # never break the session over a subagent
        print(f"alr-emit-claude: cannot list {clean(sub_root)} ({exception_detail(exc)}); skipping", file=sys.stderr)
        return
    for path in paths:
        try:
            agent = agent_from_name(path.name)
            if agent is None or not path.is_file():
                continue
            _emit_subagent(path, session_id, agent, parent_ids, args, sink, lineage, last)
        except Exception as exc:  # one bad subagent never blocks the others
            print(f"alr-emit-claude: subagent {clean(path)} ({exception_detail(exc)}); skipping", file=sys.stderr)


def _lineage_record(
    parsed: dict[str, Any],
    args: argparse.Namespace,
    lineage: dict[str, tuple[int, str]],
) -> dict[str, Any]:
    """Build the record, chained to the previous one for its ``request_id``.

    Keyed by ``request_id`` (a session's is its session id; a
    subagent's is ``<parent>:sub:<agentId>``), so a subagent's records
    never chain into the session's series. Updates ``lineage`` in place
    so a run emitting several records for one request (a backfill over
    duplicate transcripts) keeps chaining.
    """
    request_id = _request_id(parsed)
    attempt, previous = lineage.get(request_id, (1, None))
    record = record_from_transcript(
        parsed,
        agent_id=args.agent_id,
        cost_basis=args.cost_basis,
        attempt=attempt,
        supersedes=previous or None,
        cwd=getattr(args, "cwd", None),
    )
    lineage[request_id] = (attempt + 1, record["alr_id"])
    return record


def _backfill_turns(args: argparse.Namespace, sink: JsonlSink) -> int:
    """Backfill, turn grain: the hook logic replayed over every transcript.

    Idempotent by ``request_id`` (the sink is the store), so it is the
    backstop for turns whose ``Stop`` never fired and for a session whose
    ``SessionEnd`` never ran.
    """
    root = Path(args.root) if args.root else Path.home() / ".claude" / "projects"
    emitted = 0
    seen = 0
    parents: dict[Path, tuple[TurnParse | None, str | None]] = {}
    with sink.locked():
        lineage = sink.lineage(HARNESS)
        last = sink.last_records(HARNESS)
        for transcript in sorted(root.rglob("*.jsonl")):
            seen += 1
            kind = classify_transcript(transcript)
            if kind.kind == "skip":
                print(f"alr-emit-claude: {clean(transcript)}: {kind.reason}; skipping", file=sys.stderr)
                continue
            if kind.kind == "subagent":
                parent_file = kind.session_dir.parent / f"{kind.parent}{TRANSCRIPT_SUFFIX}"
                if parent_file not in parents:
                    parents[parent_file] = (
                        session_numbering(parent_file, kind.parent, last)
                        if parent_file.is_file() else (None, None)
                    )
                parent, numbering = parents[parent_file]
                try:
                    emitted += _emit_subagent_turns(
                        transcript, kind.parent, kind.agent, parent,
                        parent.message_ids if parent is not None else frozenset(),
                        args, sink, lineage, last, numbering=numbering,
                    )
                except ForeignSubagentTranscript as exc:
                    print("alr-emit-claude: subagent transcript of another session "
                          f"({exception_detail(exc)}); not emitted",
                          file=sys.stderr)
                continue
            parsed, _numbering = session_numbering(transcript, transcript.stem, last, pin=True)
            if parsed is None or not parsed.session_id:
                continue
            emitted += _emit_session_turns(parsed, parsed.session_id, args, sink, lineage, last)
    print(f"alr-emit-claude: emitted {emitted} record(s) from {seen} transcript(s) under {clean(root)}")
    return 0


def _backfill_main(args: argparse.Namespace, sink: JsonlSink) -> int:
    if args.grain != GRAIN_SESSION:
        return _backfill_turns(args, sink)
    root = Path(args.root) if args.root else Path.home() / ".claude" / "projects"
    emitted = 0
    refused = 0
    seen = 0
    parent_ids_by_file: dict[Path, frozenset[str]] = {}
    # One lock for the whole run: a hook that fires meanwhile waits, then
    # chains to what the backfill wrote.
    with sink.locked():
        lineage = sink.lineage(HARNESS)
        # The current record per request_id: the sink's, then this run's own
        # emits, so an older copy (a restored backup, or a duplicate that
        # sorts later) never supersedes a fresher record.
        last = sink.last_records(HARNESS)
        for transcript in sorted(root.rglob("*.jsonl")):
            seen += 1
            kind = classify_transcript(transcript)
            if kind.kind == "skip":
                print(f"alr-emit-claude: {clean(transcript)}: {kind.reason}; skipping", file=sys.stderr)
                continue
            if kind.kind == "subagent":
                parent_file = kind.session_dir.parent / f"{kind.parent}{TRANSCRIPT_SUFFIX}"
                if parent_file not in parent_ids_by_file:
                    parent_ids_by_file[parent_file] = (
                        transcript_message_ids(parent_file)
                        if parent_file.is_file()
                        else frozenset()
                    )
                try:
                    status = _emit_subagent(
                        transcript, kind.parent, kind.agent,
                        parent_ids_by_file[parent_file], args, sink, lineage, last,
                        skip_unchanged=False,
                    )
                except ForeignSubagentTranscript as exc:
                    print("alr-emit-claude: subagent transcript of another session "
                          f"({exception_detail(exc)}); not emitted",
                          file=sys.stderr)
                    continue
                emitted += status == "emitted"
                refused += status == "older"
                continue
            # A session. Backfill has no hook event; the filename stem is the
            # session id unless a sessionId-bearing line overrides it.
            parsed = parse_transcript(transcript, session_id=transcript.stem)
            if parsed is None or not parsed.get("session_id"):
                continue
            if _no_model_call(parsed, parsed["session_id"]):
                continue
            if _older_than_current(parsed, last):
                refused += 1
                continue
            _emit_record(parsed, args, sink, lineage, last)
            emitted += 1
    print(
        f"alr-emit-claude: emitted {emitted} record(s) from {seen} transcript(s) under {clean(root)}; "
        f"{refused} older restatement(s) refused"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Console entry point. Never lets an emitter failure escape as nonzero
    in hook mode — the user's session must not break over accounting."""
    parser = argparse.ArgumentParser(
        prog="alr-emit-claude",
        description="Emit OpenALR records from Claude Code sessions.",
    )
    parser.add_argument(
        "--sink",
        default=None,
        help="Sink JSONL path (default: $ALR_EMIT_SINK or ~/.alr-emit/records.jsonl).",
    )
    parser.add_argument(
        "--agent-id",
        default=None,
        help="Agent id for emitted records (default: $ALR_EMIT_AGENT_ID or username).",
    )
    parser.add_argument(
        "--cost-basis",
        choices=["metered", "api-equivalent"],
        default=None,
        help="What the harness cost figure is: metered (charged) or api-equivalent "
        "(a subscription valuation). Default: $ALR_EMIT_COST_BASIS, else omitted.",
    )
    parser.add_argument(
        "--grain",
        choices=[GRAIN_TURN, GRAIN_SESSION],
        default=GRAIN_TURN,
        help="Unit of record: one per user turn plus a session cost record "
        "(default), or one per session.",
    )
    subparsers = parser.add_subparsers(dest="command")
    hook = parser  # hook mode is the default (no subcommand)
    hook.add_argument(
        "--event",
        action="append",
        choices=["SessionEnd", "Stop", "SubagentStop"],
        default=None,
        help="Hook event(s) that trigger an emit (default: SessionEnd only). "
        "SessionEnd/Stop emit the session and its subagents; SubagentStop emits "
        "the one subagent the event names.",
    )
    backfill = subparsers.add_parser(
        "backfill",
        help="Mine existing transcripts into the sink (sessions and their "
        "subagents/agent-<id>.jsonl transcripts).",
    )
    backfill.add_argument(
        "root",
        nargs="?",
        default=None,
        help="Transcript root (default: ~/.claude/projects).",
    )
    backfill.add_argument(
        "--grain",
        choices=[GRAIN_TURN, GRAIN_SESSION],
        default=argparse.SUPPRESS,
        help="As the top-level --grain.",
    )

    args = parser.parse_args(argv)
    sink = JsonlSink(args.sink)

    if args.command == "backfill":
        own_streams()  # the summary names a path; never hook mode (its stdout is a protocol)
        args.cwd = ""
        return _backfill_main(args, sink)

    if args.event is None:
        args.event = ["SessionEnd"]
    try:
        return _hook_main(args, sink)
    except Exception as exc:  # never break the user's session over accounting
        print(f"alr-emit-claude: emit failed ({exception_detail(exc)}); skipping", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
