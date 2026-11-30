"""Harness wiring for the rc-0.1b commands and turn-start stamping
(rc-0.1b). The command core is ``commands``;
this module only adapts each harness's hook format to it.

Entry points (rc-0.1a's, extended; no parallel ones):

- ``alr-emit-claude-tag`` serves Claude Code's ``UserPromptExpansion``
  (matcher: the installed command names, reading ``command_name`` and
  ``command_args``; the stub ``.md`` commands make the names
  expandable) and ``UserPromptSubmit`` (reading ``prompt``). A command is
  answered with a block decision whose ``reason`` is the answer, so it never
  reaches the model and opens no turn. Any other prompt is a TURN START: the
  hook journals turn ``n`` = turns the transcript opened so far + 1 (the
  adapter's own counting rule applied early; the line carrying this
  prompt's ``prompt_id``, when already written, gives its position), with
  the native key ``prompt_id``, and prints nothing.
- ``alr-emit-grok-tag`` is Grok's ONE ``UserPromptSubmit`` dispatcher.
  A command is answered as a block reason and takes NO turn index (it is
  resend-safe: a resend changes nothing); any other prompt journals its
  turn with the native key ``promptId``, so real turns are numbered
  consecutively from 1 whatever Grok's own ``turnNumber`` counts. The
  journal's numbering is pinned in the session state at its first submit; a
  session journalled before it keeps Grok's ``turnNumber`` (a command then
  consumes its number, as it did). A command is journalled as a line with no
  index, so the journal keeps the submit order. The journal numbers only
  itself: a record's ``request_id`` is Grok's own turn number and its
  ``turn_index`` comes from the record file (``grok_tui``). A
  subagent's own submit (it carries ``subagentType``) is left alone: the
  child is emitted through its parent. Registered for ``SubagentStart``
  too, it copies the parent's state in force at spawn onto the child
  (``sessionId`` = parent, ``subagentId`` = child) and notes the parent's
  turn in progress, the turn that spawned it.
- Hermes registers the installed commands natively (``plugins/hermes``) and
  calls ``answer`` from the handler; its turn start is ``pre_llm_call``.

The parser is ``commands.recognize`` for every harness. On an internal error
a hook writes one stderr line and exits 0: a broken tagger never blocks a
real prompt. The managed profile's protections are the core's; no
entry point here passes a flag, a profile or a session override. A ``phase:``
tag is an ordinary tag on every profile: no phase check, no single-value rule
and no ``effort:`` coupling.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from alr_emit import commands, hookio
from alr_emit import tagmodel as tm
from alr_emit import tags as rc01a
from alr_emit.display import clean, exception_detail

CLAUDE_HARNESS = "claude-code"
GROK_HARNESS = "grok-cli"
HERMES_HARNESS = "hermes"
COMMAND_NAME = "alr-tag"  # rc-0.1a's one command; commands.NAMES holds them all


def _note(message: str) -> None:
    print(f"alr-emit: {clean(message)}", file=sys.stderr)


def _first(event: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if event.get(key):
            return event[key]
    return None


def _cwd(cwd: Any) -> str | None:
    """rc-0.1a's stamping rule: None is the process cwd, "" is no project."""
    if cwd is None:
        try:
            return os.getcwd()
        except OSError:  # the working directory was deleted: no project layer
            return None
    return cwd if isinstance(cwd, str) and cwd else None


# The ``--agent-id`` this hook process was given (``_main``): session events
# carry the same ``agent_id`` as the records, so the two join (SPEC 3.4).
_RUN_AGENT_ID: str | None = None


def context(harness: str, session_id: Any, cwd: Any = None,
            agent_id: str | None = None) -> commands.Context:
    sid = session_id if isinstance(session_id, str) else ""
    return commands.Context(harness=harness, session_id=sid, cwd=_cwd(cwd),
                            agent_id=agent_id or _RUN_AGENT_ID)


def _tagging_context(harness: str, session_id: Any, cwd: Any = None) -> commands.Context:
    """``context`` for stamping a record: a session id that is not a safe file
    name (``tags.safe_session_id``) is no usable session id, so the record takes
    the lower layers only, as with no session id at all."""
    return context(harness, session_id if rc01a.safe_session_id(session_id) else "", cwd)


def answer(harness: str, session_id: Any, parsed: tuple[str, str], *,
           cwd: Any = None, current_turn: int | None = None,
           records: list[dict[str, Any]] | None = None,
           agent_id: str | None = None) -> str:
    """Run one recognized command; the answer text (always one block).
    ``records`` feeds /alr-turns (default: the record file the resolved
    config names, ``$ALR_EMIT_SINK`` > ``log_dir``, read by the core).
    ``agent_id`` is the records' (the emitter's ``--agent-id``); None
    resolves as the emitters do (``$ALR_EMIT_AGENT_ID``, else the user)."""
    ctx = context(harness, session_id, cwd, agent_id)
    if parsed[0] == "alr-turns":
        ctx.records = records
    result = commands.run(parsed, ctx, current_turn=current_turn)
    if result is None:  # not one of the names: never reached by a hook
        return "alr: refused (usage): not an alr command; nothing changed"
    return result.text


# ------------------------------------------------------------- turn stamping

@dataclass
class TurnStamp:
    """What one turn record takes: tags (None when empty), whether its index
    was assigned at turn start (``eager``: stamp the index-space marker),
    the basis, and whether the turn was metered."""

    tags: list[str] | None
    eager: bool
    basis: str
    emitting: bool = True
    unmetered: str | None = None


def _tags_or_none(tags: Any) -> list[str] | None:
    """The tags to stamp, or None. A journal line written before the reserved
    keys held one value may carry two: the later wins, the earlier is named."""
    return tm.one_value_per_reserved_key(tags) or None if isinstance(tags, list) else None


def tags_now(harness: str, session_id: Any, cwd: Any = None) -> list[str] | None:
    """The tags in force now (a record with no turn start: a session record,
    a fallback turn). No usable session id: the lower layers only."""
    try:
        ctx = _tagging_context(harness, session_id, cwd)
        if not ctx.session_id:
            from alr_emit.config import load_config

            cfg = load_config(ctx.cwd, ctx.env)
            return _tags_or_none(tm.effective(tm.SessionLayer(),
                                              commands.lower_layers(cfg, ctx)))
        return _tags_or_none(commands.turn_tags(ctx, None)[0])
    except Exception as exc:  # noqa: BLE001 - tagging must never fail an emission
        _note(f"tagging failed ({exception_detail(exc)}); record left untagged")
        return None


def _instant(value: Any) -> Any:
    from datetime import datetime, timezone

    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def tags_at(harness: str, session_id: Any, when: Any, cwd: Any = None) -> list[str] | None:
    """The tags in force at ``when`` (a turn's start) for a turn with no journal line.

    Read from the session's change log: the ``to`` tags of the last change made
    at or before ``when``, else the ``from`` tags of the first change after it;
    a session with no change has the tags it has now. Never the tags of a
    change made after the turn started.
    """
    try:
        at = _instant(when)
        ctx = _tagging_context(harness, session_id, cwd)
        if at is None or not ctx.session_id:
            return tags_now(harness, session_id, cwd)
        before = after = None
        for change in ctx.store().changes():
            moment = _instant(change.get("changed_at"))
            if moment is None:
                continue
            if moment <= at:
                before = change
            elif after is None:
                after = change
        if before is not None:
            return _tags_or_none((before.get("to") or {}).get("tags"))
        if after is not None:
            return _tags_or_none((after.get("from") or {}).get("tags"))
        return tags_now(harness, session_id, cwd)
    except Exception as exc:  # noqa: BLE001 - tagging must never fail an emission
        _note(f"tagging failed ({exception_detail(exc)}); record left untagged")
        return None


def turn_stamp(harness: str, session_id: Any, n: Any, *, native_key: Any = None,
               cwd: Any = None, parent: tuple[str, Any, Any] | None = None) -> TurnStamp:
    """Tags for turn ``n`` of a session, from its journal line.

    - Journal line ``n`` exists (and its native key agrees when both are
      known): its tags, ``eager``, basis ``turn_start``.
    - Else, with ``parent`` = (parent session id, parent turn n, parent
      native key) for a subagent: the child's own state when its spawn hook
      wrote one, else the parent turn's journal line, basis ``inherited``.
    - Else the state now, basis ``emit`` (never ``eager``).
    """
    try:
        ctx = _tagging_context(harness, session_id, cwd)
        if ctx.session_id:
            line = commands.journal_line(ctx, n)
            key = native_key if isinstance(native_key, str) and native_key else None
            if line is not None and key and line.get("prompt_id") not in (None, key):
                _note(f"turn {n} of {ctx.session_id}: journal key {line.get('prompt_id')!r} "
                      f"!= {key!r}; tagged at emission instead")
                line = None
            if line is not None:
                return TurnStamp(_tags_or_none(line.get("tags")), True, "turn_start",
                                 line.get("emitting", True) is not False,
                                 line.get("unmetered"))
        if parent is not None:
            psid, pn, pkey = parent
            if ctx.session_id and ctx.store().state_path.exists():
                return TurnStamp(_tags_or_none(commands.turn_tags(ctx, None)[0]),
                                 False, "inherited")
            pctx = _tagging_context(harness, psid, cwd)
            pline = None
            if pctx.session_id:
                if isinstance(pkey, str) and pkey:
                    pline = next((x for x in reversed(pctx.store().turns_of(commands.TURN_LINE))
                                  if x.get("prompt_id") == pkey), None)
                if pline is None:
                    pline = commands.journal_line(pctx, pn)
            if pline is not None:
                return TurnStamp(_tags_or_none(pline.get("tags")), False, "inherited",
                                 pline.get("emitting", True) is not False,
                                 pline.get("unmetered"))
            return TurnStamp(tags_now(harness, psid, cwd), False, "inherited")
        return TurnStamp(tags_now(harness, session_id, cwd), False, "emit")
    except Exception as exc:  # noqa: BLE001 - tagging must never fail an emission
        _note(f"tagging failed ({exception_detail(exc)}); record left untagged")
        return TurnStamp(None, False, "emit")


def apply_stamp(record: dict[str, Any], stamp: TurnStamp) -> dict[str, Any]:
    """Put the index-space marker on an eagerly indexed record, and only on
    one (``commands.stamp_eager`` refuses index 0); tags are set by the
    caller through ``build_record``."""
    if stamp.eager:
        commands.stamp_eager(record, record.get("turn_index"))
    else:
        record.pop(commands.SPACE_FIELD, None)
    return record


def mark_emitted(harness: str, session_id: Any, n: Any, cwd: Any = None) -> None:
    try:
        ctx = context(harness, session_id, cwd)
        if ctx.session_id and isinstance(n, int) and n >= 1:
            commands.mark_emitted(ctx, n)
    except Exception as exc:  # noqa: BLE001 - status bookkeeping never fails an emission
        _note(f"status update failed ({exception_detail(exc)})")


def _current_turn(harness: str, session_id: Any, cwd: Any = None) -> int | None:
    """The session's turn in progress (the last one journalled), or None."""
    try:
        ctx = context(harness, session_id, cwd)
        if not ctx.session_id:
            return None
        turn = commands.host_tag_context(ctx)["turn"]
        return turn if turn >= 1 else None
    except Exception:  # noqa: BLE001 - a spawn note never fails the spawn
        return None


def spawn_turn(harness: str, child_session_id: Any, cwd: Any = None) -> int | None:
    """The parent turn a subagent was spawned in (noted by its spawn hook), or None."""
    try:
        ctx = context(harness, child_session_id, cwd)
        if not ctx.session_id:
            return None
        state = json.loads(ctx.store().state_path.read_text(encoding="utf-8"))
        turn = (state.get("inherited_from") or {}).get("at_turn")
        return turn if isinstance(turn, int) and not isinstance(turn, bool) and turn >= 1 else None
    except Exception:  # noqa: BLE001 - no spawn note: the caller falls back
        return None


def journal_at_close(harness: str, session_id: Any, n: Any, native_key: Any, held_key: Any,
                     *, at: Any = None, tags: Any = None, cwd: Any = None) -> None:
    """Journal turn ``n`` for ``native_key`` as its record is written
    (``commands.journal_closed_turn``)."""
    try:
        ctx = context(harness, session_id, cwd)
        if ctx.session_id:
            commands.journal_closed_turn(ctx, n, native_key, held_key, at=at, tags=tags)
    except Exception as exc:  # noqa: BLE001 - status bookkeeping never fails an emission
        _note(f"turn not journalled ({exception_detail(exc)})")


def mark_cancelled(harness: str, session_id: Any, n: Any, reason: str,
                   cwd: Any = None) -> None:
    """Close turn ``n`` in the journal as cancelled (it will never be emitted)."""
    try:
        ctx = context(harness, session_id, cwd)
        if ctx.session_id and isinstance(n, int) and n >= 1:
            commands.cancel_turn(ctx, n, reason)
    except Exception as exc:  # noqa: BLE001 - status bookkeeping never fails an emission
        _note(f"status update failed ({exception_detail(exc)})")


def note_pairing(harness: str, session_id: Any, n: Any, problem: str,
                 cwd: Any = None) -> None:
    """Keep a pairing problem on turn ``n``'s journal line (``commands.note_turn_problem``)."""
    try:
        ctx = context(harness, session_id, cwd)
        if ctx.session_id and isinstance(n, int) and n >= 1:
            commands.note_turn_problem(ctx, n, problem)
    except Exception as exc:  # noqa: BLE001 - status bookkeeping never fails an emission
        _note(f"status update failed ({exception_detail(exc)})")


def inherit(harness: str, parent_session_id: Any, child_session_id: Any, *,
            cwd: Any = None, at_turn: int | None = None) -> bool:
    """A subagent's spawn hook: the child takes the parent's state now."""
    parent = context(harness, parent_session_id, cwd)
    child = context(harness, child_session_id, cwd)
    if not parent.session_id or not child.session_id or parent.session_id == child.session_id:
        return False
    return commands.inherit(parent, child, at_turn=at_turn)


# ------------------------------------------------------------- Claude Code

def _block(reason: str, event_name: str | None, *, hook_specific: bool) -> str:
    out: dict[str, Any] = {"decision": "block", "reason": reason}
    if hook_specific:
        out["hookSpecificOutput"] = {
            "hookEventName": event_name,
            "suppressOriginalPrompt": True,
        }
    return json.dumps(out)


def _transcript_lines(path: Any) -> list[dict[str, Any]] | None:
    """The transcript's lines now; [] when it is not written yet (a new
    session's first prompt), None when it cannot be read."""
    if not isinstance(path, str) or not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError:
        return None
    out = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def _claude_command(event: dict[str, Any]) -> tuple[str, str] | None:
    """The command an expansion or a submit carries, by the ONE parser."""
    name = event.get("hook_event_name")
    if name == "UserPromptExpansion":
        # A plugin-namespaced command arrives as "<namespace>:alr-tag".
        command = str(event.get("command_name") or "").rsplit(":", 1)[-1]
        if command not in commands.NAMES:
            return None
        parsed = commands.recognize(f"/{command} {event.get('command_args') or ''}")
        # Multi-line arguments are not a command; answer rather than let the
        # stub's text reach the model.
        return parsed or (command, "\n")
    if name == "UserPromptSubmit":
        return commands.recognize(event.get("prompt"))
    return None


def _claude_numbering(ctx: commands.Context) -> str:
    """The session's pinned turn numbering; a session with no state yet takes
    the current rule (its state pins it when first written)."""
    try:
        return commands.numbering_of(ctx) or commands.NUMBERING_CALL
    except (ValueError, OSError):
        return commands.NUMBERING_CALL


def _claude_reconcile(ctx: commands.Context, lines: list[dict[str, Any]], numbering: str,
                      own_key: str | None = None) -> tuple[int, set[str]]:
    """Correct the journal from the transcript; ``(turns opened, opening prompt ids)``.

    The transcript is the authority on which prompts opened a turn (it shows a
    command's caveat, name and output lines, and whether the model answered).
    A journal line past the opened turns whose prompt the transcript shows
    with no opening line (an unlisted built-in, ``/rewind``) is vacated, so it
    shifts neither the next index nor a tag change's ``effective_from_turn``.
    """
    from alr_emit.adapters.claude_code import opening_flags

    flags = opening_flags(lines, numbering)
    opening = {e.get("promptId") for e, f in zip(lines, flags) if f and e.get("promptId")}
    opened = sum(flags)
    if numbering != commands.NUMBERING_CALL or not ctx.session_id:
        return opened, opening
    seen = {e.get("promptId") for e in lines
            if e.get("type") == "user" and isinstance(e.get("promptId"), str)}
    try:
        commands.reconcile_turns(
            ctx, opened, lambda pid: pid != own_key and pid in seen and pid not in opening)
    except (ValueError, OSError) as exc:
        _note(f"journal not reconciled ({exception_detail(exc)})")
    return opened, opening


def claude_turn_start(event: dict[str, Any]) -> dict[str, Any] | None:
    """Journal a Claude Code turn start (an ordinary ``UserPromptSubmit``)."""
    from alr_emit.adapters.claude_code import (
        eager_turn_index_at_ups,
        prompt_makes_model_call,
    )

    sid = event.get("session_id")
    prompt_id = event.get("prompt_id")
    if not isinstance(sid, str) or not sid:
        _note("no session at UserPromptSubmit; turn not journalled")
        return None
    ctx = context(CLAUDE_HARNESS, sid, event.get("cwd"))
    numbering = _claude_numbering(ctx)
    if numbering == commands.NUMBERING_CALL and not prompt_makes_model_call(event.get("prompt")):
        return None  # known to make no model call: no turn, no index, no journal line
    lines = _transcript_lines(event.get("transcript_path"))
    if lines is None:
        _note("no readable transcript at UserPromptSubmit; turn not journalled")
        return None
    key = prompt_id if isinstance(prompt_id, str) and prompt_id else None
    _opened, opening = _claude_reconcile(ctx, lines, numbering, key)
    n = eager_turn_index_at_ups(lines, key, numbering)
    vacate = None
    if numbering == commands.NUMBERING_CALL:
        # The transcript gives ``n`` to this prompt: a different prompt holding
        # it opened no turn (its own line, if any, is no opening line).
        def vacate(pid: Any) -> bool:
            return pid != key and pid not in opening
    return commands.turn_start(ctx, n, key, vacate=vacate)


def claude_response(event: dict[str, Any]) -> str | None:
    """The hook's stdout for one Claude Code event, or None to let it through."""
    name = event.get("hook_event_name")
    parsed = _claude_command(event)
    if parsed is None:
        if name == "UserPromptSubmit":
            claude_turn_start(event)
        return None
    if parsed[1] == "\n":
        reason = "alr: refused (usage): a command is one line; nothing changed"
    else:
        # The command opens no turn: the next turn is the next one opened.
        lines = _transcript_lines(event.get("transcript_path")) or []
        opened = 0
        try:
            ctx = context(CLAUDE_HARNESS, event.get("session_id"), event.get("cwd"))
            opened, _ = _claude_reconcile(ctx, lines, _claude_numbering(ctx)) if ctx.session_id \
                else (0, set())
        except Exception as exc:  # noqa: BLE001 - the command still runs
            _note(f"journal not reconciled ({exception_detail(exc)})")
        reason = answer(CLAUDE_HARNESS, event.get("session_id"), parsed,
                        cwd=event.get("cwd"), current_turn=opened or None)
    return _block(reason + _label_note(event.get("session_id")), name, hook_specific=True)


# Claude Code prints its own label above a reply a hook gave as a block decision. The
# first alr reply of a session says, once, what that label means.
HOOK_LABEL_NOTE = ('(alr: "UserPromptSubmit operation blocked by hook" above this reply is '
                   "Claude Code's wording for a command alr answered itself; it is not an "
                   "error. Said once per session.)")


def _label_note(session_id: Any) -> str:
    """``HOOK_LABEL_NOTE`` on a line of its own for the session's first alr reply, else "".
    A session id that names no session, or a marker that cannot be written, gives ""."""
    if not rc01a.safe_session_id(session_id):
        return ""
    try:
        first = context(CLAUDE_HARNESS, session_id).store().first_time("hook-label")
    except (OSError, ValueError) as exc:
        _note(f"label note not kept ({exception_detail(exc)})")
        return ""
    return "\n" + HOOK_LABEL_NOTE if first else ""


# ------------------------------------------------------------- Grok

def _grok_kind(event: dict[str, Any]) -> str:
    name = str(event.get("hook_event_name") or event.get("hookEventName") or "")
    return name.replace("_", "").lower()


def grok_response(event: dict[str, Any]) -> str | None:
    """The hook's stdout for one Grok event, or None to let it through."""
    kind = _grok_kind(event)
    sid = _first(event, "session_id", "sessionId")
    cwd = _first(event, "cwd", "workspaceRoot")
    if kind == "subagentstart":
        inherit(GROK_HARNESS, sid, _first(event, "subagentId", "subagent_id"), cwd=cwd,
                at_turn=_current_turn(GROK_HARNESS, sid, cwd))
        return None
    if kind != "userpromptsubmit" or event.get("subagentType"):
        return None
    parsed = commands.recognize(_first(event, "prompt", "userPrompt"))
    ctx = context(GROK_HARNESS, sid, cwd)
    numbering = grok_numbering(ctx, pin=True) if ctx.session_id else None
    if parsed is None:
        if ctx.session_id:
            prompt_id = event.get("promptId")
            commands.turn_start(ctx, None, prompt_id if isinstance(prompt_id, str) else None)
        return None
    own = None
    if numbering == commands.NUMBERING_HARNESS:
        # A session numbered by Grok's turnNumber before the real-turn scheme keeps it to
        # the end: the command's own prompt consumes its number, as it always did.
        try:
            own = commands.host_tag_context(ctx)["turn"] + 1
        except (ValueError, OSError):
            own = None
    # Under real-turn numbering a command the hook answers opens no turn: it takes no index.
    reason = answer(GROK_HARNESS, sid, parsed, cwd=cwd, current_turn=own)
    if numbering == commands.NUMBERING_REAL_TURNS:
        try:
            commands.note_blocked(ctx, parsed[0])  # its place in the submit order
        except Exception as exc:  # noqa: BLE001 - bookkeeping never fails a command
            _note(f"journal note failed ({exception_detail(exc)})")
    return _block(reason, None, hook_specific=False)


def grok_submits(session_id: Any, cwd: Any = None) -> list[int | None]:
    """A Grok session's journalled submits in order (``commands.submit_order``); [] on failure."""
    try:
        ctx = context(GROK_HARNESS, session_id, cwd)
        return commands.submit_order(ctx) if ctx.session_id else []
    except Exception:  # noqa: BLE001 - no journal: the emitter infers
        return []


def grok_numbering(ctx: commands.Context, *, pin: bool = False) -> str:
    """How the tag hook numbers a Grok session's journal (``commands.turn_numbering``).
    Never raises: an unreadable state keeps Grok's own numbers for now."""
    try:
        return commands.turn_numbering(ctx, pin=pin)
    except Exception as exc:  # noqa: BLE001 - numbering bookkeeping never blocks a prompt
        _note(f"turn numbering unreadable ({exception_detail(exc)}); Grok's own turn numbers kept")
        return commands.NUMBERING_HARNESS


def grok_journal(session_id: Any, cwd: Any = None) -> tuple[str, list[int | None], dict[int, str]]:
    """A Grok session's journal as an emitter joins it: its numbering
    (``commands.turn_numbering``), its submits in order (``commands.submit_order``) and the
    request ids an emitter bound its turns to (``commands.journal_bindings``). No journal or
    a failed read: real turns, nothing journalled."""
    try:
        ctx = context(GROK_HARNESS, session_id, cwd)
        if ctx.session_id:
            return (commands.turn_numbering(ctx), commands.submit_order(ctx),
                    commands.journal_bindings(ctx))
    except Exception as exc:  # noqa: BLE001 - no journal: tags are taken at emission
        _note(f"turn journal unreadable ({exception_detail(exc)}); tags taken at emission")
    return commands.NUMBERING_REAL_TURNS, [], {}


def bind_turn(harness: str, session_id: Any, n: Any, request_id: str, cwd: Any = None) -> None:
    """Keep the record's request id on journalled turn ``n`` (``commands.bind_turn``)."""
    try:
        ctx = context(harness, session_id, cwd)
        if ctx.session_id and isinstance(n, int) and n >= 1:
            commands.bind_turn(ctx, n, request_id)
    except Exception as exc:  # noqa: BLE001 - status bookkeeping never fails an emission
        _note(f"status update failed ({exception_detail(exc)})")


# ------------------------------------------------------------- mains

def _agent_id_arg(argv: list[str] | None) -> str | None:
    """``--agent-id X`` / ``--agent-id=X`` from the hook's arguments; others are ignored."""
    args = list(sys.argv[1:] if argv is None else argv)
    for i, arg in enumerate(args):
        if arg == "--agent-id" and i + 1 < len(args):
            return args[i + 1] or None
        if arg.startswith("--agent-id="):
            return arg.split("=", 1)[1] or None
    return None


def _main(respond: Any, label: str, argv: list[str] | None = None) -> int:
    global _RUN_AGENT_ID
    _RUN_AGENT_ID = _agent_id_arg(argv)
    try:
        event = hookio.read_stdin_json()
        if isinstance(event, dict):
            out = respond(event)
            if out:
                print(out)
    except Exception as exc:  # never block a prompt over tagging
        print(f"{label}: tagging failed ({exception_detail(exc)}); prompt passed through", file=sys.stderr)
    finally:
        _RUN_AGENT_ID = None
    return 0


def claude_main(argv: list[str] | None = None) -> int:
    """``alr-emit-claude-tag [--agent-id ID]``: give it the emitter's ``--agent-id``."""
    return _main(claude_response, "alr-emit-claude-tag", argv)


def grok_main(argv: list[str] | None = None) -> int:
    """``alr-emit-grok-tag [--agent-id ID]``: give it the emitter's ``--agent-id``."""
    return _main(grok_response, "alr-emit-grok-tag", argv)


if __name__ == "__main__":
    raise SystemExit(claude_main())
