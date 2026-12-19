"""The command core: ``/alr-tag``, ``/alr-ctl``, ``/alr-turns`` (rc-0.1b),
``/alr-grade``, and the help screen (``/alr-help``, its alias ``/alr``, and
``help`` after any command). Harness-neutral: ``taghook`` wires it into Claude Code,
Grok and Hermes; nothing here knows a harness's hook format.

``run(prompt, ctx)`` returns a ``Result``: the text to print and the
``alr-session/0.1`` events the command produced (already appended to the
session's ``changes.jsonl`` outbox; ``flush`` sends them). A command that
changes nothing writes nothing, emits no record and answers ``unchanged``,
so every command is resend-safe (Grok's blocked-prompt modal offers resend).

Session events are ``alr-session/0.1`` (SPEC 3.4): the whole state before and
after, ``effective_from_turn`` in the eager space, ``(session_id, seq)`` as the
idempotency key.

Turn side (the eager turn index): ``turn_start`` journals turn ``n`` (1-based)
with the tags in force; ``turn_tags`` answers the tags a turn record takes
and their basis; ``stamp_eager`` puts ``turn_index`` and
``turn_index_space: "eager"`` on an ``alr/0.1`` record, or neither.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import billing
from . import tagmodel as tm
from . import tags as rc01a
from .about import DISTRIBUTION, installed_version
from .amendments import MOVE_FIELD
from .config import (
    ATTEMPT_MAX_CHARS,
    KEYS,
    PRICE_BOOK_KEYS,
    PROFILE_MANAGED,
    REFUSED_KEYS_SHOWN,
    ROUTE_DISABLE,
    ROUTE_DISABLED_WHY,
    SESSION_SETTABLE,
    TAG_CHECKS_REFUSE,
    Config,
    ConfigError,
    attempt_text,
    deprecation_line,
    load_config,
    parse_session_value,
    project_refusal_line,
    record_file,
    refusal_reason,
    route_text,
    routing_source,
    source_label,
)
from .display import clean, exception_detail
from .reserved import WORK_TYPE_STARTER
from .kit import INSTALLED_COMMANDS
from .session import BINDING_LINE, COMMAND_LINE, TURN_LINE, SessionStore, now_iso

CHANGE_SCHEMA = "alr-session/0.1"
# What the first release wrote to the outbox (under ``schema``, not ``alr_schema``).
OLDER_CHANGE_SCHEMA = "alr-tag-change/0.1"
INDEX_SPACE = "eager"
SPACE_FIELD = "turn_index_space"
LEGACY_SPACE_FIELD = "x_turn_index_space"  # rc-0.1b records already on disk
# A Claude Code session's turn numbering, pinned in its state when the state is
# first written: ``model-call`` (a prompt that makes no model call takes no
# index) or ``every-prompt`` (the earlier rule). A state written before the
# field existed is ``every-prompt``, so a session keeps the indexes its
# records already carry.
NUMBERING_FIELD = "turn_numbering"
NUMBERING_CALL = "model-call"
NUMBERING_LEGACY = "every-prompt"
NUMBERING_HARNESSES = ("claude-code",)
NUMBERING_KEY = "turn_numbering"  # state: how a session's turns are numbered
NUMBERING_REAL_TURNS = "real_turns"
NUMBERING_HARNESS = "harness_turns"
NUMBERINGS = (NUMBERING_REAL_TURNS, NUMBERING_HARNESS)
DEFAULT_TURNS = 5  # /alr-turns with no count shows the last 5
# The installed commands: the installer's table, the one list of names.
NAMES = INSTALLED_COMMANDS
HELP = "alr-help"
ALIAS = "alr"            # prints the help screen and dispatches nothing
HELP_WORD = "help"       # ``/<command> help`` prints the help screen
# A command whose name is a common word is a command only in its slash form:
# ``alr: ...`` or ``alr ...`` typed as a prompt is an ordinary prompt.
SLASH_ONLY = (ALIAS,)
MANAGED = "under the managed profile"
MANAGED_STOP_REFUSAL = f"alr: metering cannot be turned off {MANAGED}"

# Each command's verbs or forms, as the help screen lists them, one line each:
# (verb, its arguments, what it does, and under the managed profile its arguments
# and what it does there, or None when that profile changes nothing; a verb the
# profile locks says "locked" there). The verb tables below are read from
# these rows (and ``TAG_FOLDED_VERBS``), so a verb is listed exactly where it is
# dispatched.
TAG_VERB_TABLE = (
    ("list", "", "the tags in force (/alr-tag: numbered picks)", None),
    ("set", "<tag>...", "replace the whole session tag set", None),
    ("add", "<tag>...", "add tags; a one-value key takes the new one", None),
    ("rm", "<tag|key:>...", "remove a tag or key's tags (also: clear, undo)", None),
    ("move", "<old> <new> turn <N>[-<M>] [from-now] <reason>", "retag past turns", None),
)
# The move's form, for the reference pages and its usage refusal (its own row).
TAG_MOVE_FORM = TAG_VERB_TABLE[-1]
# Verbs dispatched without a row of their own: the screen has 24 rows, so each
# one's help is in the text of the row named here.
TAG_FOLDED_VERBS = (("clear", "rm"), ("undo", "rm"))
# The forms of the folded verbs, for the reference pages (the screen names them in
# their row's text): rows shaped like ``TAG_VERB_TABLE``'s.
FOLDED_FORMS = {"alr-tag": (
    ("clear", "", "empty own tags (the config and environment tags still apply)", None),
    ("undo", "", "undo the last tag change of this session (never a move: move it back)",
     None),
)}
# A session event written by a ``from-now`` move carries the move's id (the same
# ``x_move`` its tag lines carry, ``MOVE_FIELD``); ``/alr-tag undo`` never reverts one.
# A session event written by ``/alr-tag undo`` names the event it undid (an
# extension field: SPEC 5 reserves only the ``alr_`` prefix).
UNDOES_FIELD = "x_undoes"
CTL_VERB_TABLE = (
    ("status", "", "one status line (also: /alr-ctl)", None),
    ("start", "[<reason>]", "meter again from the next turn",
     ("<reason>", "meter again; a reason is required")),
    ("stop", "[<reason>]", "stop metering (a recorded gap)",
     ("[<reason>]", "locked: metering cannot stop")),
    ("config", "[<key> [<value>]]", "the settings; set one for this session",
     ("[<key> [<value>]]", "the settings; setting one is locked")),
)
TURNS_FORMS = (("", "[<n>]", "this session's last n turns (default 5)", None),)
GRADE_FORMS = (
    ("", "[<1-5> [<comment>]]", "grade the last turn; alone: list ungraded", None),
    ("", "<1-5> turn|t|-t <N>", "grade turn N of this session", None),
)
HELP_FORMS = (("", "", "this screen (also: help after any command)", None),)
ALIAS_FORMS = (("", "", "this screen, as /alr-help", None),)   # screen: /alr-help's row
COMMAND_FORMS = {
    "alr-tag": TAG_VERB_TABLE, "alr-ctl": CTL_VERB_TABLE, "alr-turns": TURNS_FORMS,
    "alr-grade": GRADE_FORMS, HELP: HELP_FORMS, ALIAS: ALIAS_FORMS,
}
TAG_VERBS = tuple(row[0] for row in TAG_VERB_TABLE) + tuple(v for v, _row in TAG_FOLDED_VERBS)
CTL_VERBS = tuple(row[0] for row in CTL_VERB_TABLE)
# The ``alr`` shell verbs the help screen lists, each with its own ``--help`` line.
SHELL_VERBS = ("summary", "turns", "tag", "grade", "check", "report", "dashboard", "install")
SCREEN_ROWS, SCREEN_COLS = 24, 80
SLASH_COLUMN, SHELL_COLUMN = 34, 16
MORE_LINE = "more: https://openalr.org/, and alr <verb> --help"


def _alternation(names: Iterable[str]) -> str:
    # Longest first, so one name never stops at a shorter name it starts with.
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


_ANY_NAME = _alternation(NAMES)
_WORD_NAME = _alternation(n for n in NAMES if n not in SLASH_ONLY)
_RECOGNIZE = re.compile(
    rf"(?:/(?P<slash>{_ANY_NAME})(?=[ \t]|$)"
    rf"|(?P<colon>{_WORD_NAME}):"
    rf"|(?P<bare>{_WORD_NAME})(?=[ \t]|$))(?P<rest>.*)",
    re.DOTALL,
)

def recognize(prompt: object) -> tuple[str, str] | None:
    """``(command name, argument text)`` if ``prompt`` is a command, else None.

    One line only; after leading spaces/tabs it starts with ``/`` and one of
    ``NAMES`` (then end of line or a space), the colon form ``alr-tag:``, or
    the bare word (Grok delivered ``alr-turns 2``). ``alr`` is a command only
    as ``/alr``.
    """
    if not isinstance(prompt, str):
        return None
    text = prompt.rstrip().lstrip(" \t")
    if not text or "\n" in text or "\r" in text:
        return None
    m = _RECOGNIZE.fullmatch(text)
    if m is None:
        return None
    name = m.group("slash") or m.group("colon") or m.group("bare")
    return name, m.group("rest").strip()


@dataclass
class Context:
    """Everything a command needs about where it runs."""

    harness: str
    session_id: str
    env: Mapping[str, str] | None = None
    cwd: str | os.PathLike[str] | None = None
    flags: Mapping[str, Any] | None = None
    who: str | None = None  # personal profile: OS user if None
    agent_id: str | None = None  # the records' agent_id; None: resolved as the adapters do
    # alr/0.1 records for /alr-turns; None: read the configured record file.
    records: Iterable[dict[str, Any]] | None = None

    def store(self) -> SessionStore:
        return SessionStore(self.harness, self.session_id, self.env)


@dataclass
class Result:
    # The reply the harness shows: every value that came from outside (a
    # record, the turn journal, the state or a config file) passed through
    # ``display.clean``, so none can start a line or hide a character.
    text: str
    records: list[dict[str, Any]] = field(default_factory=list)
    changed: bool = False
    refused: str | None = None
    # The reply as the reply journal may keep it: alr's own words, every
    # value that came from outside (a prompt, a config file, a record) passed
    # through ``_tok``. None: the reply echoes input and is not kept.
    journal: str | None = None
    # False: the command did nothing at all (an undo with nothing to undo), so the
    # reply journal gets no line either.
    journaled: bool = True


# ------------------------------------------------------------- helpers

_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._:/@+=\-]")


def _tok(value: object, limit: int = tm.TAG_MAX_CHARS) -> str:
    """A value from outside alr as one inert token for the reply journal:
    anything but letters, digits and ``. _ : / @ + = -`` becomes ``?`` (so no
    space, quote, newline or control character survives to spell a sentence
    or a command), cut to ``limit`` characters (by default the longest a tag may be, so a
    valid tag is never shortened)."""
    return _UNSAFE_CHARS.sub("?", str(value))[:limit] or "?"


# A path token also keeps ``\``, the Windows separator (``C:\alr\records.jsonl``); it still
# spells no sentence or command (no space, quote, newline or control character).
_UNSAFE_PATH_CHARS = re.compile(r"[^A-Za-z0-9._:/@+=\-\\]")


def _tok_path(value: object) -> str:
    """A path from outside alr as one inert journal token: as ``_tok``, but ``\\``
    (a Windows separator) is kept, and up to 256 characters."""
    return _UNSAFE_PATH_CHARS.sub("?", str(value))[:256] or "?"


def _note(message: str) -> None:
    print(f"alr-emit: {clean(message)}", file=sys.stderr)


def _valid_lower(tags: Iterable[str], source: str,
                 numbers: Iterable[int] | None = None) -> list[str]:
    """The valid ``tags``. The rest are reported by count and number (their
    line in ``numbers``, else their 1-based entry), never by their text."""
    tags = list(tags)
    nums = list(numbers) if numbers is not None else None
    out = []
    bad: list[int] = []
    for i, tag in enumerate(tags):
        if tm.check_tag(tag) is None:
            out.append(tag)
        else:
            bad.append(nums[i] if nums is not None else i + 1)
    if bad:     # once per process: a long-running emitter resolves tags per record
        message = rc01a.rejected_note(bad, source, "line" if nums is not None else "entry")
        rc01a._note_once(message, message)
    return out


def lower_layers(cfg: Config, ctx: Context) -> tm.Layers:
    """defaults < project config (+ rc-0.1a ``.alr-tags``) < user config < ``ALR_TAGS``.

    The configured ``project`` key adds ``project:<code>`` at the bottom of the
    layer it came from (a flag's to the ``ALR_TAGS`` layer), so a layer's own
    ``project:`` tag wins within that layer and a higher layer wins over it.
    A repository's tags keep only project-scoped ones (``project_scoped_tag``),
    from ``.alr-tags`` as from its config file."""
    env = os.environ if ctx.env is None else ctx.env
    # The project config's default_tags that fail the tag pattern were dropped at load:
    # named by their place in the file's list, as the refused ones below are.
    project = list(cfg.project_tags)
    if cfg.project_tags_invalid:
        message = rc01a.rejected_note(cfg.project_tags_invalid, "project config", "entry")
        rc01a._note_once(message, message)
    # The project config's default_tags a repository may not set were dropped at load (an
    # effort: tag, say): named by entry number in one note, as .alr-tags lines are.
    refused = cfg.project_tags_refused
    rc01a.note_out_of_scope(refused, "project config default_tags",
                            "entry" if len(refused) == 1 else "entries")
    proj = rc01a.project_file(ctx.cwd, env)
    if proj is not None and cfg.values.get("repo_settings") != "off":
        kept = rc01a.project_scoped_lines(rc01a.project_lines(proj), proj.name)
        project += _valid_lower([t for _, t in kept], proj.name, [n for n, _ in kept])
    raw = env.get(rc01a.ENV_TAGS, "")
    user = _valid_lower(cfg.user_tags, "user config")
    env_tags = _valid_lower(tm.split_tokens(raw), rc01a.ENV_TAGS) if raw.strip() else []
    code, source = cfg.values.get("project") or "", cfg.sources.get("project")
    if code:
        tag = f"project:{code}"
        if source == "project":
            project = [tag, *project]
        elif source == "user":
            user = [tag, *user]
        elif source == "env":
            env_tags = [tag, *env_tags]
        elif source == "flag":
            env_tags = [*env_tags, tag]
    return tm.Layers(defaults=(), user=user, project=project, env=env_tags)


@dataclass
class _Live:
    store: SessionStore
    state: dict[str, Any]
    cfg: Config
    lower: tm.Layers

    @property
    def layer(self) -> tm.SessionLayer:
        return tm.SessionLayer(self.state["tags"], self.state["tombstones"])

    @property
    def managed(self) -> bool:
        return self.state["profile"] == PROFILE_MANAGED

    def tags(self, layer: tm.SessionLayer | None = None) -> list[str]:
        return tm.effective(self.layer if layer is None else layer, self.lower)

    def task_class(self) -> str:
        return self.cfg.values["task_class"]


def _open(ctx: Context) -> _Live:
    store = ctx.store()
    base = load_config(ctx.cwd, ctx.env, ctx.flags)
    fresh = not store.state_path.exists()
    state = store.load(base.profile)
    if fresh and store.harness in NUMBERING_HARNESSES:
        state[NUMBERING_FIELD] = NUMBERING_CALL
    if base.profile == PROFILE_MANAGED and state["profile"] != PROFILE_MANAGED:
        # The provisioned profile wins over a session pinned before it:
        # no session state downgrades the managed configuration.
        state["profile"] = PROFILE_MANAGED
    cfg = base.with_session(state.get("overrides", {}), profile=state["profile"])
    return _Live(store, state, cfg, lower_layers(cfg, ctx))


def _who(live: _Live, ctx: Context) -> str | None:
    if live.managed:
        return None  # the receiver records the authenticated sender; nobody types a name
    if ctx.who:
        return ctx.who
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - no user database (a container): leave it to the sink
        return None


def _agent_id(ctx: Context) -> str:
    from .adapters.claude_code import resolve_agent_id

    return resolve_agent_id(ctx.agent_id)


def _advance(live: _Live, current_turn: int | None) -> bool:
    """A harness that numbers the command's own prompt (Grok counts blocked
    prompts) passes it; the next turn is then at least ``current + 1``.
    Returns True when ``next_turn`` moved (the caller persists it)."""
    if (isinstance(current_turn, int) and not isinstance(current_turn, bool)
            and current_turn >= 1 and current_turn + 1 > live.state["next_turn"]):
        live.state["next_turn"] = current_turn + 1
        return True
    return False


def _commit(live: _Live, ctx: Context, *, command: str, cause: str = "command",
            reason: str | None = None, new_layer: tm.SessionLayer | None = None,
            emitting: bool | None = None,
            overrides: Mapping[str, Any] | None = None,
            extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Write the change: the record into the outbox, then the new state.

    ``extra`` holds extension fields for the event (``x_`` names)."""
    st = live.state
    before = {"tags": live.tags(), "task_class": live.task_class(),
              "emitting": st["emitting"]}
    if new_layer is not None:
        st["tags"], st["tombstones"] = list(new_layer.tags), list(new_layer.tombstones)
    if overrides is not None:
        st["overrides"] = dict(overrides)
        live.cfg = live.cfg.with_session(st["overrides"], profile=st["profile"])
        st["task_class"] = st["overrides"].get("task_class")
    after = {"tags": live.tags(), "task_class": live.task_class(),
             "emitting": st["emitting"]}
    if emitting is not None:
        st["emitting"] = emitting
        after["emitting"] = emitting
        st["stop_reason"] = None if emitting else reason
    # (session_id, seq) is the event's idempotency key (SPEC 3.4.1): a crash between
    # the outbox append and the state save must not let a different event reuse
    # a seq already in the outbox.
    prev = max([st["seq"]] + [r["seq"] for r in live.store.changes()
                              if isinstance(r.get("seq"), int)])
    seq = prev + 1
    record = {
        "alr_schema": CHANGE_SCHEMA, "session_id": live.store.session_id,
        "agent_id": _agent_id(ctx), "harness": live.store.harness,
        "seq": seq, "prev_seq": prev if prev else None,
        "effective_from_turn": st["next_turn"],
        "from": before, "to": after,
        "cause": cause, "changed_by": _who(live, ctx), "changed_at": now_iso(),
        "reason": reason, "x_command": command, **(extra or {}),
    }
    live.store.append_change(record)
    st["seq"] = seq
    st["tags_from_turn"] = st["next_turn"]
    live.store.save(st)
    return record


def _utc_clock(stamp: object) -> str:
    """``HH:MM:SS`` of an RFC 3339 time in UTC (``?`` when there is none or it is unreadable)."""
    from alr_emit.viewer.resolve import instant

    try:
        return instant(stamp).strftime("%H:%M:%S")
    except ValueError:
        return "?"


def _same(a: Iterable[str], b: Iterable[str]) -> bool:
    return sorted(set(a)) == sorted(set(b))


def _shown(tags: Iterable[str], esc: Callable[[object], str] = clean) -> str:
    tags = [esc(t) for t in tags]
    return " ".join(tags) if tags else "(none)"


# ------------------------------------------------------------- /alr-tag

def _tag_list(live: _Live, esc: Callable[[object], str] = clean) -> str:
    st = live.state
    since = f" (from turn {int(st['tags_from_turn'])})" if st.get("tags_from_turn") else ""
    session = [t for t in live.tags() if t in st["tags"]]
    lower = [t for t in live.tags() if t not in st["tags"]]
    extra = []
    if lower:
        extra.append(f"config: {' '.join(esc(t) for t in lower)}")
    if st["tombstones"]:
        extra.append("removed: " + " ".join(f"-{esc(t)}" for t in st["tombstones"]))
    tail = f"   [{'; '.join(extra)}]" if extra else ""
    return f"alr tags{since}: {_shown(session, esc)}{tail}"


def _invalid_positions(typed: list[str], verb: str) -> list[int]:
    """The 1-based positions of the typed tags that are not tags at all
    (``rm`` also takes a ``key:``; the deprecated bare form, ``-tag``)."""
    out = []
    for i, item in enumerate(typed, 1):
        if verb == "rm" and item.endswith(":") and tm.TAG_PATTERN.fullmatch(item):
            continue
        if verb not in ("set", "add", "rm") and item.startswith("-") and len(item) > 1:
            item = item[1:]
        if tm.TAG_PATTERN.fullmatch(item) is None:
            out.append(i)
    return out or [1]


def _undo_target(live: _Live) -> dict[str, Any] | None:
    """The session event ``/alr-tag undo`` reverts: the last one that changed the
    tags in force and that no later undo has reverted, or None.

    The outbox holds every session event of the session (append-only). An undo
    event names the event it reverted (``UNDOES_FIELD``), so a second undo walks
    back the change before it, never redoes the first.
    """
    events = [r for r in live.store.changes() if isinstance(r.get("seq"), int)
              and not isinstance(r.get("seq"), bool)]
    stack: list[dict[str, Any]] = []
    for event in sorted(events, key=lambda r: r["seq"]):
        undone = event.get(UNDOES_FIELD)
        if isinstance(undone, int) and not isinstance(undone, bool):
            stack = [e for e in stack if e["seq"] != undone]
            continue
        before, after = event.get("from"), event.get("to")
        if not (isinstance(before, dict) and isinstance(after, dict)):
            continue
        old, new = before.get("tags"), after.get("tags")
        if (isinstance(old, list) and isinstance(new, list)
                and all(isinstance(t, str) for t in [*old, *new]) and not _same(old, new)):
            stack.append(event)
    return stack[-1] if stack else None


def _layer_for(live: _Live, target: Sequence[str]) -> tm.SessionLayer:
    """A session layer whose tags in force are exactly ``target`` over today's
    lower layers: the target's own tags in the session layer, and a tombstone
    for every lower tag the target does not hold."""
    bad = next((t for t in target if tm.check_tag(t) is not None), None)
    if bad is not None:
        raise tm.TagRefused("undo_unavailable", "the last change's earlier tags cannot be read")
    want = list(dict.fromkeys(target))
    lower = tm.lower_resolved(live.lower)
    stones = [t for t in lower if t not in want]
    for own in ([t for t in want if t not in lower], want):
        layer = tm.SessionLayer(own, stones)
        if _same(live.tags(layer), want):
            return layer
    raise tm.TagRefused("undo_unavailable", "the earlier tags cannot be restored over the "
                                            "configured tags")


def _held_plans(live: _Live, ctx: Context) -> Any:
    """The plans the record file holds (``viewer.plan_cli.Held``), or None when it
    cannot be read."""
    from alr_emit.viewer.plan_cli import Held, read_plan_documents

    try:
        return Held(read_plan_documents([sink_path(live, ctx)], refuse_unreadable=False))
    except Exception:  # noqa: BLE001 - an unreadable record file: no plan is used, never a failure
        return None


def _plan_tasks(held: Any, project: str) -> list[str] | None:
    """The tasks of ``project``'s issued plan (the latest version in each cost basis),
    in the plan's order, or None when ``held`` holds no plan for the project."""
    from alr_emit import plans as plan_docs

    if held is None:
        return None
    found = [plan_docs.latest(held.plans, project, basis) for basis in plan_docs.COST_BASES]
    docs = [h.doc for h in found if h is not None and h.doc is not None]
    if not docs:
        return None
    return list(dict.fromkeys(t["task"] for doc in docs for t in doc["tasks"]))


def _issued_tasks(live: _Live, ctx: Context, project: str) -> set[str] | None:
    """The tasks of ``project``'s issued plan (the latest version in each cost
    basis) as the record file holds it, or None when it holds no plan for the
    project or cannot be read (then no task is judged)."""
    tasks = _plan_tasks(_held_plans(live, ctx), project)
    return None if tasks is None else set(tasks)


# ------------------------------------------------------------- the /alr-tag picker

PICK_MAX_SHOWN = 60          # a choice longer than this is shown cut, marked "..."
PICK_CUT = "..."


def _planned_projects(held: Any) -> list[str]:
    """The projects with an issued plan the record file holds, sorted."""
    from alr_emit import plans as plan_docs

    if held is None:
        return []
    return sorted({key[0] for key in held.plans
                   if any(plan_docs.latest(held.plans, key[0], basis) is not None
                          for basis in plan_docs.COST_BASES)})


def _pick_sections(live: _Live, ctx: Context) -> list[tuple[str, list[str]]]:
    """What ``/alr-tag`` offers, by section, each choice a tag ``add`` takes: the
    projects of the issued plans, the current project's planned tasks, and the work
    types (the starter list, then the configured ``work_types``). A value that cannot
    be a tag is never offered; nothing past ``PICKS_MAX_CHOICES`` is numbered."""
    from .session import PICKS_MAX_CHOICES

    held = _held_plans(live, ctx)
    project = next((t.split(":", 1)[1] for t in live.tags() if tm.key_of(t) == "project"), None)
    sections = [("projects (issued plans)", [f"project:{p}" for p in _planned_projects(held)])]
    if project is not None:
        sections.append((project,                    # titled "tasks of project:<code>"
                         [f"task:{t}" for t in (_plan_tasks(held, project) or [])]))
    kinds = list(dict.fromkeys([*WORK_TYPE_STARTER, *(live.cfg.values.get("work_types") or [])]))
    sections.append(("work types", [f"work_type:{w}" for w in kinds if isinstance(w, str)]))
    out, room = [], PICKS_MAX_CHOICES
    for title, choices in sections:
        kept = [c for c in dict.fromkeys(choices) if tm.check_tag(c) is None][:max(room, 0)]
        room -= len(kept)
        out.append((title, kept))
    return out


def _pick_shown(choice: str, esc: Callable[[object], str]) -> str:
    text = choice if len(choice) <= PICK_MAX_SHOWN else \
        choice[:PICK_MAX_SHOWN - len(PICK_CUT)] + PICK_CUT
    return esc(text)


def _picker(live: _Live, ctx: Context) -> Result:
    """``/alr-tag`` alone: the tags in force, then the numbered choices. The listing is
    kept in the session (``picks.json``), so ``/alr-tag <N>`` picks what it numbered N."""
    from . import project_names

    sections = _pick_sections(live, ctx)
    choices = [c for _title, kept in sections for c in kept]
    live.store.save_picks(choices)
    names = project_names.load(os.environ if ctx.env is None else ctx.env)

    def named(code: str, esc: Callable[[object], str]) -> str:
        """`` (<name>)`` after a project code that has a name (display only)."""
        return f" ({esc(names[code])})" if code in names else ""

    def render(esc: Callable[[object], str]) -> str:
        lines = [_tag_list(live, esc), "pick one with /alr-tag <N> (it adds that tag):"]
        n = 0
        for i, (title, kept) in enumerate(sections):
            # alr's own words; the tasks' title names the project's code, a value
            if 0 < i < len(sections) - 1:
                title = f"tasks of project:{_pick_shown(title, esc)}{named(title, esc)}"
            lines.append(f"{title}:" if kept else f"{title}: none")
            for choice in kept:
                n += 1
                code = choice.split(":", 1)[1] if tm.key_of(choice) == "project" else None
                lines.append(f"  {n:>2}  {_pick_shown(choice, esc)}"
                             + (named(code, esc) if code is not None else ""))
        return "\n".join(lines)

    return Result(render(clean), journal=render(_tok))


def _pick(live: _Live, ctx: Context, word: str) -> Result:
    """``/alr-tag <N>``: choice N of this session's last listing, applied as
    ``/alr-tag add <that tag>`` is (the same checks, the same event). A choice the
    listing does not hold, or one that is no longer offered (the listing is stale), is
    refused: never a guess."""
    n = int(word)
    choices = live.store.load_picks()
    if choices is None:
        return _refuse("alr tags", "no_listing", "no numbered listing in this session; "
                       "type /alr-tag to see the choices", constant=True)
    if not 1 <= n <= len(choices):
        span = f"1 to {len(choices)}" if choices else "none"
        return _refuse("alr tags", "not_a_choice", f"choice {n} is not on the last listing "
                       f"(choices: {span}); type /alr-tag to see them", constant=True)
    tag = choices[n - 1]
    offered = {c for _title, kept in _pick_sections(live, ctx) for c in kept}
    if tag not in offered:
        return _refuse("alr tags", "stale_listing", f"choice {n} is no longer offered; "
                       "type /alr-tag for a new listing", constant=True)
    return _tag(live, ctx, f"add {tag}")


_PICK_WORD = re.compile(r"[+-]?[0-9]+")
# A word that starts like a number (any digit, after an optional sign): in the bare
# '/alr-tag <words>' form it is refused, never added as a tag (only a single pick
# number is a choice).
_NUMBER_SHAPED = re.compile(r"[+-]?\d")
_TAG_VERBS = ("list", "clear", "undo", "set", "add", "rm", "move")


def _reserved_value_checks(live: _Live, ctx: Context, before: Sequence[str],
                           after: Sequence[str]) -> list[tuple[str, str]]:
    """``(refusal code, what is wrong)`` for each ``task:``, ``client:``,
    ``cost_center:`` or ``work_type:`` value the change adds that the
    organization's lists do not hold: a task not in its project's issued plan, a
    work_type on neither the starter list nor the configured ``work_types``, a
    client or cost center on neither its list file nor its config list
    (``tag_lists``; checked only where one of them holds a value). A change of ``project:`` judges the ``task:``
    in force too, against the new project's plan. The words are alr's own: they name the key
    (and a refusal its code), never the tag's value, so a warning or a refusal
    quotes nothing typed."""
    env = os.environ if ctx.env is None else ctx.env
    return value_checks(before, after, values=live.cfg.values, env=env,
                        tasks_of=lambda project: _issued_tasks(live, ctx, project))


def value_checks(before: Sequence[str], after: Sequence[str], *, values: Mapping[str, Any],
                 env: Mapping[str, str],
                 tasks_of: Callable[[str], set[str] | None]) -> list[tuple[str, str]]:
    """``_reserved_value_checks`` over a config's ``values``, an environment and a lookup of
    a project's issued tasks (None: no plan, nothing judged): the one check ``/alr-tag``
    and a tag move (the shell's too) share."""
    out = []
    added = [t for t in after if t not in before]
    project = next((t.split(":", 1)[1] for t in after if tm.key_of(t) == "project"), None)
    was = next((t.split(":", 1)[1] for t in before if tm.key_of(t) == "project"), None)
    if project != was:
        # A new project: the task kept in force is judged against the NEW project's plan,
        # as a task added now would be.
        added += [t for t in after if tm.key_of(t) == "task" and t not in added]
    from . import tag_lists

    for tag in added:
        key = tm.key_of(tag)
        value = tag.split(":", 1)[1] if key else ""
        if key in tag_lists.CHECKED_KEYS:
            # The key's valid values: its list file's codes (alr-clients.csv,
            # alr-cost-centers.csv) and its config list, or the starter work types and
            # work_types; a client or cost center with no list at all is not checked. A
            # list file that exists but holds a problem fails closed: its file is named.
            lists = {}
            if key in tag_lists.LIST_FILES:
                lists[key] = tag_lists.quiet_list(key, env)
                trouble = tag_lists.list_trouble(key, lists[key])
                if trouble is not None:
                    out.append((f"{key}_list_problem", tag_lists.trouble_words(key, trouble)))
                    continue
            valid = tag_lists.valid_values(key, values, lists, env)
            if tag_lists.unlisted(key, value, valid):
                out.append((f"{key}_unlisted", tag_lists.unlisted_words(key, lists.get(key))))
        elif key == "task" and project is not None:
            tasks = tasks_of(project)
            if tasks is not None and value not in tasks:
                out.append(("task_not_in_plan",
                            "the task: value is not a task of its project's issued plan"))
    return out


def _tag(live: _Live, ctx: Context, rest: str) -> Result:
    tokens = tm.split_tokens(rest)
    note = ""
    alias_command = None
    extra: dict[str, Any] | None = None
    if not tokens:
        return _picker(live, ctx)
    if tokens[0] == "move":
        # Its reason is free text: read from the raw words, never split at commas.
        return _move(live, ctx, rest.strip())
    if tokens == ["list"]:
        return Result(_tag_list(live, clean), journal=_tag_list(live, _tok))
    if len(tokens) == 1 and _PICK_WORD.fullmatch(tokens[0]):
        word = tokens[0].lstrip("+")
        if word.startswith("-") or len(word) > 6:
            return _refuse("alr tags", "not_a_choice", "a choice is a number on the last "
                           "listing, 1 or more; type /alr-tag to see them", constant=True)
        return _pick(live, ctx, word)
    if tokens[0] not in _TAG_VERBS and any(_NUMBER_SHAPED.match(t) for t in tokens):
        # '3 4', '1.5', '1_0', '0x1': not one pick number, and never a guessed bare add.
        return _refuse("alr tags", "not_a_choice", "a choice is one number on the last "
                       "listing; type /alr-tag to see them, or /alr-tag add <tag> to add a tag",
                       constant=True)
    verb, args = tokens[0], tokens[1:]
    layer = live.layer
    try:
        if verb == "list":
            return _refuse("alr tags", "usage", "'/alr-tag list' takes no arguments", constant=True)
        if verb == "clear":
            if args:
                return _refuse("alr tags", "usage", "'/alr-tag clear' takes no arguments", constant=True)
            new = tm.clear(layer)
        elif verb == "undo":
            # No confirm prompt: a hook answers before any model turn, so it cannot ask.
            if args:
                return _refuse("alr tags", "usage", "'/alr-tag undo' takes no arguments", constant=True)
            target = _undo_target(live)
            if target is not None and isinstance(target.get(MOVE_FIELD), str):
                # By design, undo walks the session's own tag changes; a move is undone
                # by moving back, never by undo.
                return _refuse("alr tags", "move_not_undone",
                               "the last tag change is a move, and undo does not undo a "
                               "move: move it back with '/alr-tag move <new> <old> turn "
                               "<N>[-<M>] from-now <reason>'", constant=True)
            if target is None:
                shown = _shown(live.tags(), clean)
                # Nothing to undo writes nothing: no session event and no reply-journal line.
                return Result(f"alr tags: nothing to undo; unchanged ({shown})",
                              journal=f"alr tags: nothing to undo; unchanged ({_shown(live.tags(), _tok)})",
                              journaled=False)
            new = _layer_for(live, target["from"]["tags"])
            extra = {UNDOES_FIELD: target["seq"]}
            note = f"\n(undo: the tags in force before change {int(target['seq'])} are back)"
        elif verb in ("set", "add", "rm"):
            if not args and verb != "set":
                return _refuse("alr tags", "usage", f"'/alr-tag {verb}' needs at least one tag", constant=True)
            new = {"set": tm.set_, "add": tm.add, "rm": tm.rm}[verb](layer, live.lower, args)
        else:
            # rc-0.1a alias, one release: 'a b' = add, '-a' = rm.
            new = mixed_layer(layer, live.lower, tokens)
            alias_command = "; ".join(f"rm {t[1:]}" if t.startswith("-") and len(t) > 1
                                      else f"add {t}" for t in tokens)
            note = ("\n(note: '/alr-tag <tags>' is deprecated; use "
                    "'/alr-tag add <tags>' or '/alr-tag rm <tag>')")
    except tm.TagRefused as exc:
        return _tag_refused(exc, args if verb in ("set", "add", "rm") else tokens, verb)
    return _apply_change(live, ctx, new, command=alias_command or " ".join(tokens),
                         checked=verb != "undo", extra=extra, note=note)


def mixed_layer(layer: tm.SessionLayer, lower: tm.Layers,
                tokens: Sequence[str]) -> tm.SessionLayer:
    """The session layer after ``tokens`` in the order typed: ``-<tag>`` (or ``-<key>:``)
    is ``/alr-tag rm`` of it, any other token ``/alr-tag add``. The one reading of a mixed
    list: the deprecated bare ``/alr-tag a -b`` and the shell's ``alr tag --session <id>
    --from-now a -b``. Raises ``tm.TagRefused`` as ``add`` and ``rm`` do."""
    new = layer
    for tok in tokens:
        if tok.startswith("-") and len(tok) > 1:
            new = tm.rm(new, lower, [tok[1:]])
        else:
            new = tm.add(new, lower, [tok])
    return new


def _tag_refused(exc: tm.TagRefused, typed: list[str], verb: str) -> Result:
    """A tag operation's refusal; an invalid tag by count and position, never its text."""
    if exc.code == "invalid_tag":
        return _refuse("alr tags", exc.code,
                       f"{rc01a.refused_tokens(_invalid_positions(typed, verb))} "
                       "(allowed: A-Z a-z 0-9 : _ . -, 1 to 128 characters)", constant=True)
    return _refuse("alr tags", exc.code, exc.detail)


def _apply_change(live: _Live, ctx: Context, new: tm.SessionLayer, *, command: str,
                  checked: bool = True, extra: dict[str, Any] | None = None, note: str = "",
                  cause: str = "command", reason: str | None = None) -> Result:
    """Commit the session layer ``new`` (computed by ``/alr-tag`` or the shell's
    ``--from-now`` form): unchanged when the tags in force stay the same, the
    reserved-key value checks (``checked``) as ``tag_checks`` says, then ONE session
    event with ``cause`` and ``reason``. The caller holds the session lock."""
    before, after = live.tags(), live.tags(new)
    if _same(before, after):
        return Result(f"alr tags: unchanged ({_shown(before, clean)}){note}",
                      journal=f"alr tags: unchanged ({_shown(before, _tok)}){note}")
    warn = jwarn = ""
    # A phase: tag is an ordinary tag on every profile (no special rule anywhere).
    # The reserved-key value checks (SPEC 2.3 leaves values to the organization):
    # WARN on every profile, the managed one included; they refuse only where the
    # provisioned config sets tag_checks = "refuse". An undo is not checked: it
    # restores tags the session already held, so it is never refused for them.
    refuse = live.cfg.values.get("tag_checks") == TAG_CHECKS_REFUSE
    checks = _reserved_value_checks(live, ctx, before, after) if checked else []
    for code, what in checks:
        if refuse:
            return _refuse("alr tags", code, what, constant=True)
        warn += f"\n(warning: {what}; accepted)"
        jwarn += f"\n(warning: {what}; accepted)"
    record = _commit(live, ctx, command=command, cause=cause, reason=reason, new_layer=new,
                     extra=extra)
    # The tags in force before the change and the tags in force after it
    # (not the difference: a diff said "(none)" while another tag was set).
    return Result(f"alr tags: {_shown(before, clean)} → {_shown(after, clean)} "
                  f"(from turn {record['effective_from_turn']}){warn}{note}",
                  [record], changed=True,
                  journal=f"alr tags: {_shown(before, _tok)} → {_shown(after, _tok)} "
                          f"(from turn {record['effective_from_turn']}){jwarn}{note}")


def _refuse(prefix: str, code: str, detail: str, *, constant: bool = False) -> Result:
    """A refusal. Its detail often quotes what was typed, so the journal keeps
    it only where the call says the detail is alr's own fixed sentence."""
    text = f"{prefix}: refused ({code}): {clean(detail)}; nothing changed"
    kept = text if constant else f"{prefix}: refused ({_tok(code)}); nothing changed"
    return Result(text, refused=code, journal=kept)


# ------------------------------------------------------------- /alr-ctl

def sink_path(live: _Live, ctx: Context) -> Path:
    """The record file this session's records go to (``$ALR_EMIT_SINK`` >
    ``log_dir``), the one ``alr_emit.sink.resolve_sink_path`` resolves."""
    return record_file(live.cfg, os.environ if ctx.env is None else ctx.env)


def _sink_name(live: _Live, ctx: Context, esc: Callable[[object], str] = clean) -> str:
    cfg = live.cfg
    if cfg.values["transmit"] and cfg.values["destination"]:
        return esc(cfg.values["destination"])
    return f"file {esc(sink_path(live, ctx))}"


def _sink_records(live: _Live, ctx: Context) -> list[dict[str, Any]]:
    """The record file's last record per request, this harness only (empty
    on any failure: a listing never fails the command)."""
    try:
        from .sink import JsonlSink

        return list(JsonlSink(sink_path(live, ctx)).last_records(live.store.harness).values())
    except Exception as exc:  # noqa: BLE001
        _note(f"record file unreadable ({type(exc).__name__}); /alr-turns shows the journal only")
        return []


def _status(live: _Live, ctx: Context, esc: Callable[[object], str] = clean) -> str:
    st = live.state
    done = st.get("last_emitted_turn", 0)
    closed = {line["n"] for line in live.store.turns_of(TURN_LINE) if line.get("cancelled")}
    last_open = max((n for n in range(done + 1, st["next_turn"]) if n not in closed),
                    default=done)
    if done:
        turns = f"last turn {done} emitted"
    else:
        turns = "no turn emitted yet"
    if last_open > done:
        turns += f", {last_open} open"
    mode = "emitting" if st["emitting"] else (
        "stopped" + (f" ({esc(st['stop_reason'])})" if st.get("stop_reason") else ""))
    return (f"{DISTRIBUTION} {esc(installed_version())} · {mode} · "
            f"session {esc(live.store.session_id)} · harness {esc(live.store.harness)}"
            f" · profile {esc(st['profile'])} · {turns} · "
            f"sink {_sink_name(live, ctx, _tok_path if esc is _tok else esc)}")


KEY_MATERIAL_SHOWN = "<refused: looks like key material>"


def _looks_like_key_material(key: str, value: object) -> bool:
    """A ``credential_*`` value that ``billing.looks_like_key`` matches: never
    shown, in the display or the reply journal (both reach a transcript)."""
    if not key.startswith("credential_"):
        return False
    text = value if isinstance(value, str) else attempt_text(value)
    return billing.looks_like_key(text) is not None


def _value_shown(key: str, value: object, esc: Callable[[object], str],
                 text: Callable[[object], str] = repr) -> str:
    """``value`` as ``/alr-ctl config`` shows it: ``esc(text(value))``, or the
    fixed ``KEY_MATERIAL_SHOWN`` for a credential value that looks like a key. An
    organization price-book key is shown by its name and key id, never in full."""
    if key == PRICE_BOOK_KEYS:
        from .viewer.orgkeys import shown_value

        return esc(shown_value(value))
    return KEY_MATERIAL_SHOWN if _looks_like_key_material(key, value) else esc(text(value))


def _refused_lines(cfg: Config, key: str | None = None,
                   esc: Callable[[object], str] = clean) -> list[str]:
    """Each refused load-time attempt (a lower-layer override of a
    provisioned-only key, a project file's value for a key it never sets, or a
    task_class the record schema rejects), shown
    cleaned, never silent."""
    lines: list[str] = []
    more = from_project = 0
    for k, v, src in cfg.refused:
        if key is not None and k != key:
            continue
        if src == "project":
            # A repository's attempts are bounded (a flood of names must not
            # fill the reply); the rest are counted in one line.
            from_project += 1
            if from_project > REFUSED_KEYS_SHOWN:
                more += 1
                continue
        lines.append(f"  {esc(str(k)[:ATTEMPT_MAX_CHARS])} = "
                     f"{_value_shown(k, v, esc, attempt_text)} from {esc(src)}: "
                     f"refused ({refusal_reason(k, src, cfg.profile)})")
    if more:
        lines.append(f"  and {more} more attempts from the project file, not shown")
    # Every routing attempt the user's [routing] table refused, with its reason.
    for k, v, src, why in cfg.routing_refused:
        if key is not None and k != key:
            continue
        lines.append(f"  routing: {esc(str(k)[:ATTEMPT_MAX_CHARS])} = "
                     f"{esc(route_text(v))} from {esc(src)}: "
                     f"refused ({why})")
    return lines


def _source_shown(cfg: Config, key: str, esc: Callable[[object], str]) -> str:
    """Where ``key``'s value came from, as ``/alr-ctl config`` shows it: a
    routed value names the project file, its hash and the user rule (in the
    reply journal, whose tokens hold no sentence, the source label only)."""
    routed = None if esc is _tok else routing_source(cfg, key)
    return esc(routed) if routed is not None else source_label(cfg, cfg.sources[key])


def _project_lines(cfg: Config, esc: Callable[[object], str] = clean) -> list[str]:
    """The project file's path and trust state, and the one line naming every
    key it tried and was refused (under the source column).

    In the reply journal (``esc`` is ``_tok``) the path is a ``_tok_path``
    token, never cut at a tag's length, and the summary is left out: the
    per-key lines above it already hold each refusal once."""
    if cfg.project_path is None:
        return []
    journal = esc is _tok
    where = _tok_path(cfg.project_path) if journal else esc(str(cfg.project_path))
    lines = [f"  project file {where}: {esc(cfg.project_trust)}"]
    summary = None if journal else project_refusal_line(cfg)
    if summary is not None:
        lines.append("  " + esc(summary))
    return lines


def _config(live: _Live, ctx: Context, args: list[str], raw: str) -> Result:
    cfg = live.cfg
    if not args:
        def listing(esc: Callable[[object], str]) -> str:
            lines = [f"{k} = {_value_shown(k, cfg.values[k], esc)}  "
                     f"({_source_shown(cfg, k, esc)})"
                     for k in KEYS]
            return (header(live.state["profile"], live.state["emitting"], esc) + "\nalr config:\n"
                    + "\n".join(lines + _refused_lines(cfg, esc=esc) + _project_lines(cfg, esc)
                                + [f"  {esc(note)}" for _src, note in cfg.notes]))

        return Result(listing(clean), journal=listing(_tok))
    key = args[0]
    if key not in KEYS:
        return _refuse("alr config", "unknown_key", f"{key!r} (keys: {', '.join(KEYS)})")
    if len(args) == 1:
        def single(esc: Callable[[object], str]) -> str:
            return "\n".join([
                f"alr config: {key} = {_value_shown(key, cfg.values[key], esc)}  "
                f"({_source_shown(cfg, key, esc)})",
                *_refused_lines(cfg, key, esc)])

        return Result(single(clean), journal=single(_tok))
    if live.managed:
        return _refuse("alr config", "config_locked_managed",
                       f"config is read-only {MANAGED}", constant=True)
    if key not in SESSION_SETTABLE:
        return _refuse("alr config", "not_session_settable",
                       f"{key} never changes mid-session (settable: {', '.join(SESSION_SETTABLE)})")
    if cfg.routing_modes.get(key) == ROUTE_DISABLE:
        return _refuse("alr config", "routing_disabled", f"{key}: {ROUTE_DISABLED_WHY}",
                       constant=True)
    value_text = raw.split(None, 1)[1].strip() if len(raw.split(None, 1)) > 1 else ""
    try:
        value = parse_session_value(key, value_text)
    except ConfigError as exc:
        return _refuse("alr config", "bad_value", str(exc))
    if cfg.values[key] == value:
        return Result(f"alr config: unchanged ({key} = {value!r})",
                      journal=f"alr config: unchanged ({key} = {_tok(repr(value))})")
    overrides = dict(live.state.get("overrides", {}))
    overrides[key] = value
    command = f"config {key} {value_text}"
    if key == "task_class":
        # A task_class change moves attribution, so it is a record (cause: config).
        record = _commit(live, ctx, command=command, cause="config", overrides=overrides)
        return Result(f"alr config: task_class {clean(record['from']['task_class'])} → {clean(value)} "
                      f"(from turn {record['effective_from_turn']})", [record], changed=True,
                      journal=f"alr config: task_class {_tok(record['from']['task_class'])} → "
                              f"{_tok(value)} (from turn {record['effective_from_turn']})")
    live.state["overrides"] = overrides
    live.store.save(live.state)
    return Result(f"alr config: {key} = {value!r} (session)", changed=True,
                  journal=f"alr config: {key} = {_tok(repr(value))} (session)")


def _ctl(live: _Live, ctx: Context, rest: str) -> Result:
    """``/alr-ctl``: the verb's reply, and while the profile is named by its
    deprecated spelling, the one fixed deprecation line under what ``status``
    and ``config`` show (never on a hook, a start or a stop)."""
    result = _ctl_verb(live, ctx, rest)
    words = rest.split(None, 1)
    alias = live.cfg.profile_alias
    if alias is not None and (words[0] if words else "status") in ("status", "config"):
        line = deprecation_line(alias)
        result.text += "\n" + line
        if result.journal is not None:
            result.journal += "\n" + line
    return result


def _ctl_verb(live: _Live, ctx: Context, rest: str) -> Result:
    parts = rest.split(None, 1)
    verb = parts[0] if parts else "status"
    tail = parts[1].strip() if len(parts) > 1 else ""
    if verb == "status":
        if tail:
            return _refuse("alr", "usage", "'/alr-ctl status' takes no arguments", constant=True)
        return Result(_status(live, ctx, clean), journal=_status(live, ctx, _tok))
    if verb == "config":
        return _config(live, ctx, tail.split(), tail)
    if verb in ("stop", "start"):
        want = verb == "start"
        reason = tail or None
        if verb == "stop" and live.managed:
            return Result(MANAGED_STOP_REFUSAL, refused="stop_refused_managed",
                          journal=MANAGED_STOP_REFUSAL)
        if live.state["emitting"] == want:
            kept = f"alr: unchanged (already {'emitting' if want else 'stopped'})"
            return Result(kept, journal=kept)
        if live.managed and reason is None:
            return _refuse("alr", "reason_required", f"'/alr-ctl {verb} <reason>' needs a reason {MANAGED}",
                           constant=True)
        record = _commit(live, ctx, command=verb, reason=reason, emitting=want)
        word = "emitting" if want else "stopped (turns are recorded as an unmetered gap)"
        return Result(f"alr: {word} from turn {record['effective_from_turn']}",
                      [record], changed=True,
                      journal=f"alr: {word} from turn {record['effective_from_turn']}")
    return _refuse("alr", "usage", f"unknown verb {verb!r} (status|start|stop|config)")


# ------------------------------------------------------------- /alr-turns

def _turns(live: _Live, ctx: Context, rest: str) -> Result:
    """The last ``n`` turns (default 5): index, start time, model, tokens, cost
    and the tags in force at the turn's start; a turn whose record has not
    reached the record file yet is flagged ``not yet emitted``. A pairing
    problem noted on the turn's journal line or on its record is shown. Only the
    session's own turns are listed: an auxiliary call and a subagent's turn (a
    ``parent_request_id`` other than the session, or a ``<harness>_subagent`` object) are
    not (``is_side_record``); ``alr turns`` lists the subagent's rows.

    A journalled turn an emitter bound to its record (``bind_turn``: the record's
    ``request_id``) is joined to that record by it. A record that carries the
    harness's own turn identity (``x_<harness>_turn_number``) is joined only that way: its
    ``turn_index`` may be in another numbering than the journal's ``n``, and a join by
    number would pair one turn's record with another turn's line."""
    args = rest.split()
    # ASCII digits only: str.isdigit takes another script's digits (and int()
    # reads some as numbers while others raise).
    if len(args) > 1 or (args and not (args[0].isascii() and args[0].isdigit()
                                       and int(args[0]) >= 1)):
        return _refuse("alr turns", "usage", "'/alr-turns [<n>]' with n >= 1", constant=True)
    count = int(args[0]) if args else DEFAULT_TURNS
    from .viewer.render import share_cell

    journal = live_journal(live.store)
    order = list(journal)  # turns in the order first journalled
    binding = journal_bindings(ctx)
    # Named by file name and line, with a fixed reason: never the line's text.
    damaged = [d.replace(str(live.store.dir) + os.sep, "", 1)
               for d in live.store.turns_checked()[1]]
    source = _sink_records(live, ctx) if ctx.records is None else ctx.records
    # A subagent's record carries the root session's id and its own turn number in the
    # same index space (Hermes counts a child's turns from 1): it is no turn of this
    # session, so it never takes a turn's row (``is_side_record``, the rule the grade
    # readers keep to).
    session = [rec for rec in source
               if (rec.get("session_id") == live.store.session_id
                   and (index_space_of(rec) == INDEX_SPACE
                        or isinstance(rec.get(SPACE_FIELD), str))
                   and isinstance(rec.get("turn_index"), int)
                   and not is_side_record(rec, live.store.session_id))]
    bound = set(binding.values())
    # The one numbering (``number_turns``): a bare number is the record /alr-grade,
    # ``alr turns`` and ``/alr-tag move`` name by it; a record another request outranks
    # for its number shows it in brackets, ``(3)``, as ``alr turns`` does.
    numbered = number_turns(session, live.store.session_id)
    rows: list[tuple[object, dict[str, Any], dict[str, Any] | None]] = []
    if bound or any(_harness_turn(rec) is not None for rec in session):
        by_id = {rec.get("request_id"): rec for rec in session}
        for rec in sorted((r for r in session if r.get("request_id") not in bound),
                          key=lambda r: (r["turn_index"], _finished_key(r))):
            rows.append((turn_mark(numbered, rec), {}, rec))  # recorded before this journal
        for n in order:
            j = journal[n]
            rec = by_id.get(binding.get(n))  # an unbound turn never takes a record by number
            rows.append((turn_mark(numbered, rec) if rec is not None else n, j, rec))
    else:
        latest = {_request_key(rec, i): rec for i, rec in enumerate(session)}   # later lines restate
        outranked: dict[int, list[dict[str, Any]]] = {}
        for rec in sorted(latest.values(), key=_finished_key):
            if turn_mark(numbered, rec) != str(rec["turn_index"]):
                outranked.setdefault(rec["turn_index"], []).append(rec)
        for n in sorted(set(journal) | set(numbered) | set(outranked)):
            rows.append((n, journal.get(n, {}), numbered.get(n)))
            rows += [(turn_mark(numbered, rec), {}, rec) for rec in outranked.get(n, [])]
    rows = rows[-count:]
    if not rows:
        none = "alr turns: no turns yet in this session"
        return Result(none, journal=none)

    def render(esc: Callable[[object], str]) -> str:
        lines = ["#  started (UTC)  model  in/out tok  cost  tags"]
        open_turns = []
        for n, j, rec in rows:
            started = _utc_clock(j.get("at") or (rec or {}).get("started_at"))
            tag_s = " ".join(esc(t) for t in (j.get("tags") or (rec or {}).get("tags") or [])) or "(none)"
            pairing = j.get("pairing") or _record_pairing(rec)
            if pairing:
                tag_s += f"  (pairing: {esc(pairing)})"
            if rec is None:
                if j.get("emitting") is False:
                    lines.append(f"{n}  {started}  unmetered: "
                                 f"{esc(j.get('unmetered') or 'metering stopped')}  {tag_s}")
                elif j.get("cancelled"):
                    lines.append(f"{n}  {started}  cancelled  {tag_s}")
                else:
                    lines.append(f"{n}  {started}  (not yet emitted)  {tag_s}")
                    open_turns.append(n)
                continue
            tok = rec.get("tokens") or {}
            cost = rec.get("cost_usd")
            # A turn's share of its session's cost, as ``alr turns`` shows it (same
            # figure, same label); otherwise its own cost, or an em dash for none.
            cost_s = share_cell(rec) or (f"${cost:.4f}" if isinstance(cost, (int, float))
                                         and not isinstance(cost, bool) else "—")
            lines.append(f"{n}  {started}  {esc(rec.get('model') or '?')}  "
                         f"{esc(tok.get('input', 0))}/{esc(tok.get('output', 0))}  {cost_s}  {tag_s}")
        if open_turns:
            word = "turn" if len(open_turns) == 1 else "turns"
            lines.append(f"{word} {', '.join(map(str, open_turns))} not yet emitted")
        if damaged:
            shown = "; ".join(damaged[:3]) + ("; ..." if len(damaged) > 3 else "")
            lines.append(f"{len(damaged)} turn journal lines could not be used: {shown}")
        return "\n".join(lines)

    return Result(render(clean), journal=render(_tok))


# ------------------------------------------------------------- the help screen

def header(profile: object, emitting: object, esc: Callable[[object], str] = clean) -> str:
    """``alr-emit <version> · profile <p> · metering on|off``: the help screen's
    first line, and the first line of ``/alr-ctl config``."""
    return (f"{DISTRIBUTION} {esc(installed_version())} · profile {esc(profile)} · "
            f"metering {'on' if emitting is not False else 'off'}")


def _shell_help() -> dict[str, str]:
    """Each ``alr`` shell verb's one-line help, from the ``alr`` parser itself."""
    import argparse

    from .viewer.cli import build_parser

    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            return {a.dest: a.help or "" for a in action._choices_actions}
    return {}


def _fit(text: str, width: int) -> str:
    """``text`` cut to ``width`` at the last clause that fits (before ``, ``,
    ``; `` or `` (``), else at the last word, marked ``...``."""
    if len(text) <= width:
        return text
    cuts = [m.start() for m in re.finditer(r", |; | \(", text) if m.start() <= width]
    if cuts:
        return text[:cuts[-1]]
    return text[:width - 3].rsplit(" ", 1)[0] + "..."


def plan_rows() -> list[str]:
    """``/alr-plan`` and ``/alr-prices`` on the help screen: one row after the
    hook commands. Neither is one of ``NAMES``: no hook answers them, so each
    is a model turn (an agent interview)."""
    from . import plan_interview, prices_interview

    usage = f"/{plan_interview.NAME}, /{prices_interview.NAME}"
    return [f"{usage:<{SLASH_COLUMN - 1}} agent interviews: a plan, a local rate"]


# ``/alr`` prints the same screen as ``/alr-help``: the screen names both on one row.
HELP_USAGE = f"/{ALIAS}, /{HELP}"


def help_screen(profile: object, emitting: object, esc: Callable[[object], str] = clean) -> str:
    """The help screen, generated: the header line; each installed command
    (``NAMES``, the installer's table) with each of its verbs or forms
    (``COMMAND_FORMS``), one line each, as the profile shows it (under the
    managed profile its locked verbs marked and a reason it requires shown),
    ``/alr`` and ``/alr-help`` on one row (``HELP_USAGE``); ``/alr-plan``, the
    agent interview (``plan_rows``); the ``alr`` shell verbs (``SHELL_VERBS``,
    with their parser's help); and where to read more. At most ``SCREEN_ROWS``
    lines of at most ``SCREEN_COLS`` characters: when the rows run short,
    shell verbs go first (the slash commands are never cut)."""
    managed = profile == PROFILE_MANAGED
    folded = HELP in NAMES and ALIAS in NAMES
    slash = []
    for name in NAMES:
        if folded and name == ALIAS:
            continue                    # on /alr-help's row
        shown = HELP_USAGE if folded and name == HELP else f"/{name}"
        for verb, args, what, under_managed in COMMAND_FORMS[name]:
            if managed and under_managed:
                args, what = under_managed
            usage = " ".join(part for part in (shown, verb, args) if part)
            slash.append(f"{usage:<{SLASH_COLUMN - 1}} {what}".rstrip())
    slash += plan_rows()
    room = max(SCREEN_ROWS - 2 - len(slash), 0)
    helps = _shell_help()
    shell = [f"{'alr ' + verb:<{SHELL_COLUMN - 1}} "
             f"{_fit(helps.get(verb, ''), SCREEN_COLS - SHELL_COLUMN)}".rstrip()
             for verb in SHELL_VERBS[:room]]
    return "\n".join([header(profile, emitting, esc), *slash, *shell, MORE_LINE])


def is_help(name: str, rest: str) -> bool:
    """``/alr-help``, ``/alr`` (with any argument), or ``help`` alone after any command."""
    return name in (HELP, ALIAS) or rest.split() == [HELP_WORD]


def _help(profile: object, emitting: object, name: str, rest: str) -> Result:
    """The help screen; ``/alr-help`` or ``/alr`` with an argument other than
    ``help`` first says ``unknown: <arg>``."""
    arg = rest.strip()
    unknown = name in (HELP, ALIAS) and bool(arg) and arg.split() != [HELP_WORD]
    text = (f"unknown: {clean(arg)}\n" if unknown else "") + help_screen(profile, emitting, clean)
    kept = (f"unknown: {_tok(arg)}\n" if unknown else "") + help_screen(profile, emitting, _tok)
    return Result(text, journal=kept)


# ------------------------------------------------------------- /alr-grade

def _ascii_int(text: str) -> int | None:
    # ASCII digits only, as /alr-turns reads its count.
    return int(text) if text.isascii() and text.isdigit() else None


def is_aux(rec: Mapping[str, Any]) -> bool:
    """An auxiliary call's record (``task_class`` ``aux`` or ``aux:<task>``, such as
    Hermes's title call): not one of a session's turns."""
    return str(rec.get("task_class") or "").split(":", 1)[0] == "aux"


def is_side_record(rec: Mapping[str, Any], sid: Any) -> bool:
    """A record that is never one of session ``sid``'s own turns: an auxiliary call
    (``is_aux``) or a subagent's turn (a ``parent_request_id`` other than the session, or a
    ``<harness>_subagent`` object)."""
    return (is_aux(rec)
            or rec.get("parent_request_id") not in (None, sid)
            or any(k.endswith("_subagent") and isinstance(v, dict) for k, v in rec.items()))


def is_finished_turn(rec: Mapping[str, Any], sid: Any) -> bool:
    """The ONE rule for "a finished turn of session ``sid``" (``/alr-grade``, ``/alr-turns``'s
    grades, ``alr grade last`` and ``alr tag last``): the session's record with a turn index
    in its space, less a side record (``is_side_record``: an auxiliary call or a subagent's
    turn)."""
    n = rec.get("turn_index")
    return not (rec.get("session_id") != sid or not isinstance(n, int) or isinstance(n, bool)
                or n < 1
                or not (index_space_of(rec) == INDEX_SPACE or isinstance(rec.get(SPACE_FIELD), str))
                or is_side_record(rec, sid))


def _finished_key(rec: Mapping[str, Any]) -> tuple:
    """When ``rec`` finished, as ``number_turns`` compares it: the instant of its
    ``finished_at`` (an unreadable one sorts first), then its ``alr_id``."""
    from datetime import datetime, timezone

    from alr_emit.viewer.resolve import instant

    try:
        at = (1, instant(rec.get("finished_at")))
    except (ValueError, OverflowError):
        at = (0, datetime.min.replace(tzinfo=timezone.utc))
    return (*at, str(rec.get("alr_id") or ""))


def number_turns(records: Iterable[Mapping[str, Any]], sid: Any) -> dict[int, dict[str, Any]]:
    """The ONE turn numbering (``/alr-turns``, ``/alr-grade``, ``alr turns``' ``#`` and
    ``alr tag --turns``): turn index -> the record that number names, of ``records``
    the finished turns of session ``sid`` (``is_finished_turn``); of two with one index,
    the later finished (``_finished_key``: the instant, never the text, then the
    ``alr_id``). A request's later line restates its earlier ones (the raw record file:
    the last line of a request is the one that counts), whatever the file order of two
    different requests."""
    latest: dict[Any, Mapping[str, Any]] = {}
    for i, rec in enumerate(records):
        if is_finished_turn(rec, sid):
            key = _request_key(rec, i)
            latest.pop(key, None)
            latest[key] = rec
    out: dict[int, dict[str, Any]] = {}
    for rec in latest.values():
        n = rec["turn_index"]
        held = out.get(n)
        if held is None or _finished_key(rec) >= _finished_key(held):
            out[n] = rec  # type: ignore[assignment]
    return out


def _request_key(rec: Mapping[str, Any], position: int) -> Any:
    """What makes two record lines one request's: its ``request_id``; a line with none
    is a request of its own (by its position)."""
    rid = rec.get("request_id")
    return rid if isinstance(rid, str) and rid else ("line", position)


def turn_mark(numbered: Mapping[int, Mapping[str, Any]], rec: Mapping[str, Any]) -> str:
    """A turn record's number as the listings show it: ``3`` when the one numbering
    (``number_turns``) names this record by 3, else ``(3)`` (another request holds 3)."""
    n = rec["turn_index"]
    held = numbered.get(n)
    return str(n) if held is None or held is rec or (
        isinstance(rec.get("request_id"), str) and held.get("request_id") == rec.get("request_id")
    ) else f"({n})"


def _finished_turns(live: _Live, ctx: Context) -> dict[int, dict[str, Any]]:
    """This session's finished turns: turn index -> its record (the latest one).

    The records ``/alr-turns`` lists by index (this session, this harness, a turn
    index in its space, no record that is not one of the session's own turns: an
    auxiliary call (``task_class`` ``aux`` or ``aux:<task>``, such as Hermes's title
    call) and a subagent's turn, a ``parent_request_id`` other than the session or a
    ``<harness>_subagent`` object)."""
    sid = live.store.session_id
    source = _sink_records(live, ctx) if ctx.records is None else ctx.records
    return number_turns(source, sid)


GRADE_TURN_SHORT = ("t", "-t")   # short forms of 'turn' in '/alr-grade <1-5> turn <N>'
GRADE_LIST_MAX = 20      # /alr-grade alone lists at most this many ungraded turns
GRADE_LIST_FOOTER = "Grade one with /alr-grade 1-5 turn N"   # the listing's last line
# A listed turn is keyed by what its record holds (no store this session keeps holds a
# turn's prompt or reply text, so no first words are shown): its task tag, or this.
NO_TASK_TAG = "no task tag"
# A listed turn whose record states no cost (cost_usd null) and no share: its cost is
# unknown, never zero (an interrupted turn, or a cost_in_parent child with no share).
COST_UNKNOWN = "cost unknown"


def _graded_requests(live: _Live, ctx: Context) -> set[str]:
    """The request ids an ``alr-grade/0.1`` event names: in ``ctx.records`` when the
    caller passed records, else in the record file. Raises ``OSError`` when the record
    file exists but cannot be read (the listing then fails closed)."""
    from .amendments import GRADE_SCHEMA

    if ctx.records is not None:
        docs: Iterable[Any] = ctx.records
    else:
        from .jsonl import read_lines

        try:
            docs = [doc for _n, doc, _why in read_lines(sink_path(live, ctx))]
        except FileNotFoundError:
            docs = []
    return {doc["request_id"] for doc in docs
            if isinstance(doc, Mapping) and doc.get("alr_schema") == GRADE_SCHEMA
            and isinstance(doc.get("request_id"), str)}


def _local_minute(stamp: object) -> str:
    """``YYYY-MM-DD HH:MM`` of an RFC 3339 time in local time (``?`` when there is none
    or it cannot be read or shown)."""
    from alr_emit.viewer.resolve import instant

    try:
        return instant(stamp).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return "?"


def _task_tag(rec: Mapping[str, Any]) -> str | None:
    """The record's first ``task:`` tag, or None."""
    tags = rec.get("tags")
    for tag in tags if isinstance(tags, list) else ():
        if isinstance(tag, str) and tag.startswith("task:"):
            return tag
    return None


def _turn_cost(rec: Mapping[str, Any]) -> str:
    """A listed turn's cost: its share of the session's cost as ``/alr-turns`` shows it
    (``share $0.0300 m``), else its own cost with the ``+`` and `` alloc.`` markers,
    else ``COST_UNKNOWN``. alr's own text."""
    from .viewer.render import share_cell

    share = share_cell(dict(rec))
    if share:
        return share
    cost = rec.get("cost_usd")
    if not isinstance(cost, (int, float)) or isinstance(cost, bool):
        return COST_UNKNOWN
    # The turn's own cost keeps the markers the share carries: '+' for a lower bound
    # (cost_is_partial), ' alloc.' for an allocated cost.
    partial = "+" if rec.get("cost_is_partial") else ""
    allocated = " alloc." if rec.get("cost_allocation") else ""
    return f"${cost:.4f}{partial}{allocated}"


def _ungraded_list(live: _Live, ctx: Context) -> Result:
    """``/alr-grade`` alone: this session's finished turns no grade names yet, newest
    first, at most ``GRADE_LIST_MAX``, one numbered line each, keyed by what its record
    holds (its turn index, its finished time, its task tag, its cost share or, when
    there is no share, its own cost), then the
    ready command, then how to grade one. Answered by the hook: nothing is written but
    the reply journal's line."""
    try:
        graded = _graded_requests(live, ctx)
    except OSError as exc:
        return _refuse("alr grade", "grades_unreadable",
                       f"the record file's grades cannot be read ({exception_detail(exc)})")
    turns = _finished_turns(live, ctx)
    open_ = sorted((n for n, rec in turns.items() if rec.get("request_id") not in graded),
                   reverse=True)
    if not open_:
        none = "alr grade: no ungraded finished turn in this session"
        return Result(none, journal=none)
    shown, more = open_[:GRADE_LIST_MAX], len(open_) - GRADE_LIST_MAX

    def render(esc: Callable[[object], str]) -> str:
        lines = ["alr grade: ungraded finished turns, newest first:"]
        for n in shown:
            rec = turns[n]
            # alr's own 'YYYY-MM-DD HH:MM' (or '?'): each part is one token, so the
            # journal keeps the time as written.
            when = " ".join(esc(part) for part in _local_minute(rec.get("finished_at")).split(" "))
            task = _task_tag(rec)
            task_s = esc(task) if task is not None else NO_TASK_TAG
            if len(task_s) > tm.TAG_MAX_CHARS:
                # the screen's copy is cut as the journal's is (the longest a tag may
                # be), with an ASCII marker; the journal's copy is already that long
                task_s = task_s[:tm.TAG_MAX_CHARS] + "..."
            # The ready command: the two grade forms keep their meanings (no new form).
            lines.append(f"  {n:>3}  {when}  {task_s}  {_turn_cost(rec)}  "
                         f"/alr-grade <G> turn {n}")
        if more > 0:
            lines.append(f"  ({more} more not shown)")
        lines.append(GRADE_LIST_FOOTER)
        return "\n".join(lines)

    return Result(render(clean), journal=render(_tok))


def _grade(live: _Live, ctx: Context, rest: str) -> Result:
    """``/alr-grade <1-5> [<comment>]`` grades this session's last finished turn;
    ``/alr-grade <1-5> turn <N>`` grades turn N (``t`` or ``-t`` for ``turn`` when one
    whole number follows and nothing else); ``/alr-grade`` alone lists the
    ungraded finished turns (``_ungraded_list``). The grade is an ``alr-grade/0.1``
    event written by the shell ``alr grade``'s own writer (``viewer.cli.write_grade``)
    into the record file this session's records go to; nothing else is written."""
    tokens = rest.split()
    if not tokens:
        return _ungraded_list(live, ctx)
    grade = _ascii_int(tokens[0])
    if grade is None or not 1 <= grade <= 5:
        return _refuse("alr grade", "bad_grade", "a grade is a whole number from 1 to 5",
                       constant=True)
    turn = None
    comment = None
    if (len(tokens) == 3 and tokens[1] in GRADE_TURN_SHORT
            and _ascii_int(tokens[2]) is not None):
        # 't' and '-t' are 'turn' only before exactly one whole number; any other
        # words after them are a comment, as they always were.
        tokens[1] = "turn"
    if len(tokens) > 1 and tokens[1] == "turn":
        turn = _ascii_int(tokens[2]) if len(tokens) == 3 else None
        if turn is None or turn < 1:
            return _refuse("alr grade", "usage", "'/alr-grade <1-5> turn <N>' takes one "
                           "turn number N >= 1", constant=True)
    elif len(tokens) > 1:
        comment = rest.strip().split(None, 1)[1].strip()
    turns = _finished_turns(live, ctx)
    if not turns:
        return _refuse("alr grade", "no_finished_turn", "this session has no finished turn yet",
                       constant=True)
    if turn is None:
        turn = max(turns)
    elif turn not in turns:
        return _refuse("alr grade", "unknown_turn",
                       f"this session has no finished turn {turn}", constant=True)
    from .viewer.cli import Refusal, default_grader, write_grade

    env = os.environ if ctx.env is None else ctx.env
    try:
        grader = default_grader(ctx.who, env)
        write_grade(sink_path(live, ctx), turns[turn]["request_id"], grade, grader, comment)
    except Refusal as exc:
        return _refuse("alr grade", "grade_not_written", str(exc))
    except (KeyError, OSError) as exc:     # no user name to grade as (a container)
        return _refuse("alr grade", "grade_not_written", exception_detail(exc))
    said = f"alr grade: turn {turn} graded {grade}/5" + (" with a comment" if comment else "")
    return Result(said, journal=said)


# ------------------------------------------------------------- /alr-tag move

MOVE_TURN_WORDS = ("turn", *GRADE_TURN_SHORT)   # the turn word '/alr-grade' takes
FROM_NOW_WORD = "from-now"
MOVE_USAGE = "'/alr-tag move <old> <new> turn <N>[-<M>] [from-now] <reason>'"


class MoveRefused(ValueError):
    """A move's session-side refusal (``code``: the stable refusal name)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def move_layer(live: _Live, old: str, new: str) -> tm.SessionLayer:
    """The session layer after a ``from-now`` move: ``/alr-tag rm <old>``, then
    ``/alr-tag add <new>``, as those two commands would leave it."""
    return tm.add(tm.rm(live.layer, live.lower, [old]), live.lower, [new])


def move_session(ctx: Context, old: str, new: str, *, reason: str, by: str,
                 file: str | os.PathLike[str] | None, turns: tuple[int, int] | None,
                 harness_only: bool, from_now: bool = True, live: _Live | None = None,
                 command: str | None = None) -> tuple[Any, dict[str, Any] | None,
                                                      list[str], list[str], list[str]]:
    """Move ``old`` to ``new`` on the session's past turns (``viewer.cli.write_move``,
    the one move writer) and, with ``from_now``, in its tags in force from the next
    turn: ONE session event carrying the move's ``x_move`` id, written after the tag
    lines. The session-side change is computed and checked first, so a refused one
    writes nothing. Returns ``(the move, the session event or None, the tags in force
    before, after, the warnings)``: the reserved-value warnings ``/alr-tag add`` gives
    for the tags in force (``_reserved_value_checks``), each ``(warning: ...; accepted)``,
    or a refusal where ``tag_checks`` is ``refuse``. Without ``live`` it opens the session's own state, under its lock,
    and refuses when the session has none here; the record file's lock is taken first
    (the order ``flush`` and the emitters take them), and the move's own writer then
    re-enters it."""
    if live is None:
        store = ctx.store()
        if not store.state_path.exists():
            raise MoveRefused("no_session_state",
                              f"{ctx.harness} session {ctx.session_id} has no state here, so "
                              "its tags in force cannot change (run it without --from-now)")
        from .sink import JsonlSink
        from .viewer.cli import _record_file_lock

        # a lock that cannot be taken (a read-only directory) is refused by name
        with _record_file_lock(JsonlSink(file)), store.locked():
            return move_session(ctx, old, new, reason=reason, by=by, file=file, turns=turns,
                                harness_only=harness_only, from_now=from_now,
                                live=_open(ctx), command=command)
    from .viewer.cli import write_move

    before = live.tags()
    layer = None
    warnings: list[str] = []
    if from_now:
        try:
            layer = move_layer(live, old, new)
        except tm.TagRefused as exc:
            raise MoveRefused(exc.code, exc.detail) from exc
        if _same(before, live.tags(layer)):
            layer = None
    # The NEW tag is checked as ``/alr-tag add`` checks it, past turns and from-now alike:
    # refused under "refuse" (nothing is written), warned of under "warn" (the two modes
    # ``tag_checks`` has). The tags in force stand in for the moved turns' (the project a
    # task is judged against).
    refuse = live.cfg.values.get("tag_checks") == TAG_CHECKS_REFUSE
    kept = [t for t in before if t != new]
    for code, what in _reserved_value_checks(
            live, ctx, kept, [*(t for t in kept if t != old), new]):
        if refuse:
            raise MoveRefused(code, what)
        warnings.append(f"(warning: {what}; accepted)")
    move = write_move(file, ctx.session_id, old, new, reason=reason, by=by, session=True,
                      turns=turns, harness=ctx.harness if harness_only else None,
                      tags_in_force_change=layer is not None)
    record = None
    if layer is not None:
        record = _commit(live, ctx, command=command or f"move {old} {new}", reason=reason,
                         new_layer=layer, extra={MOVE_FIELD: move.move_id})
    return move, record, before, live.tags(), warnings


SHELL_CAUSE = "shell"   # a session event a shell wrote (``alr tag --session --from-now``)


def _unsafe_session_reason(session_id: str) -> str:
    """Why ``rc01a.safe_session_id`` refuses ``session_id``, as a plain clause. The id
    itself is never echoed (it may hold control characters)."""
    if session_id == "":
        return "it is empty"
    if any(c < " " or c == "\x7f" or "\x80" <= c <= "\x9f" for c in session_id):
        return "it holds a control character"
    if any(c.isspace() for c in session_id):
        return "it holds whitespace"
    if len(session_id) > 128:
        return "it is longer than 128 characters"
    if "/" in session_id or "\\" in session_id or ".." in session_id:
        return "it holds a path separator or '..'"
    if rc01a.SESSION_ID_PATTERN.fullmatch(session_id) is None:
        return "it holds a character other than letters, digits, '.', '_' and '-'"
    if session_id.endswith("."):
        return "it ends in a dot"
    if session_id.split(".", 1)[0].upper() in rc01a.WINDOWS_DEVICE_NAMES:
        return "it is a reserved device name, such as CON or NUL"
    return "it is not a usable file name"


def _has_entry(parent: Path, name: str) -> bool:
    """``parent`` holds an entry named exactly ``name``: the names as listed, compared as
    strings, so a case-insensitive file system never matches an id typed in another case."""
    try:
        return name in os.listdir(parent)
    except OSError:
        return False


def session_harnesses(session_id: str, env: Mapping[str, str] | None = None) -> list[str]:
    """The harnesses whose session state here holds ``session_id`` (its ``state.json``),
    sorted: read from the session store, never the record file, so a session that has
    written no record yet is found. The session directory must be named exactly
    ``session_id`` (an id differing only in case is not that session). An id that cannot
    name a directory raises ``MoveRefused`` (``unsafe_session``), naming why."""
    from .paths import state_root

    if not rc01a.safe_session_id(session_id):
        raise MoveRefused("unsafe_session", "the session id cannot name a session ("
                          f"{_unsafe_session_reason(session_id)})")
    root = state_root(os.environ if env is None else env) / "sessions"
    try:
        names = sorted(p.name for p in root.iterdir() if p.is_dir())
    except OSError:              # no session store at all: no session is known
        return []
    return [h for h in names if rc01a.safe_session_id(h)
            and _has_entry(root / h, session_id)
            and (root / h / session_id / "state.json").is_file()]


def shell_tag(ctx: Context, tokens: Sequence[str], *, reason: str,
              file: str | os.PathLike[str] | None) -> Result:
    """``alr tag --session <id> --from-now <tag>... [-<tag>...]``: change a live session's
    tags in force from its next turn, from a shell. ``tokens`` read as ``mixed_layer``
    reads them; the checks are ``/alr-tag``'s (``_apply_change``), and the change is ONE
    session event with ``cause`` ``shell``, ``reason`` and ``changed_by`` (``ctx.who``).
    No past record is written. The locks are a ``--move --from-now``'s, in its order: the
    record file's (when the file exists), then the session's, so a turn that starts at
    the same moment carries the change only when it takes the session lock after it.
    Raises ``MoveRefused`` (``no_session_state``) when the session has no state here."""
    store = ctx.store()
    if not store.state_path.exists():
        raise MoveRefused("no_session_state",
                          f"{ctx.harness} session {ctx.session_id} has no state here, so "
                          "its tags in force cannot change")
    from .sink import JsonlSink
    from .viewer.cli import _record_file_lock

    sink = JsonlSink(file)
    # No record file yet (a session that has written none): no lock file is made for it.
    outer = _record_file_lock(sink) if sink.path.exists() else contextlib.nullcontext()
    with outer, store.locked():
        live = _open(ctx)
        try:
            new = mixed_layer(live.layer, live.lower, tokens)
        except tm.TagRefused as exc:
            return _tag_refused(exc, list(tokens), "")
        return _apply_change(live, ctx, new, command=" ".join(tokens), cause=SHELL_CAUSE,
                             reason=reason)


def _move(live: _Live, ctx: Context, rest: str) -> Result:
    """``/alr-tag move <old> <new> turn <N>[-<M>] [from-now] <reason>``: the same lines
    ``alr tag --move`` writes, through its writer, on this session's turns N to M (the
    numbers ``/alr-turns`` shows, this harness's own), into the record file this
    session's records go to. Past turns only, unless ``from-now``: then the tags in
    force change too, as ``/alr-tag rm <old>`` then ``add <new>`` would."""
    words = rest.split(None, 6)
    usage = _refuse("alr tags", "usage", f"{MOVE_USAGE}: a reason is required", constant=True)
    if len(words) < 6 or words[0] != "move" or words[3] not in MOVE_TURN_WORDS:
        return usage
    old, new, spec = words[1], words[2], words[4]
    tail = rest.split(None, 5)[5].strip()
    from_now = tail.split(None, 1)[0] == FROM_NOW_WORD
    reason = tail.split(None, 1)[1].strip() if from_now and len(tail.split(None, 1)) > 1 \
        else ("" if from_now else tail)
    if not reason:
        return usage
    from .viewer.cli import Refusal, move_lines, parse_turns

    env = os.environ if ctx.env is None else ctx.env
    try:
        turns = parse_turns(spec)
        from .viewer.cli import _tagger

        by = _tagger(ctx.who, env)
        move, record, before, after, warnings = move_session(
            ctx, old, new, reason=reason, by=by, file=sink_path(live, ctx), turns=turns,
            harness_only=True, from_now=from_now, live=live,
            command=" ".join(["move", old, new, "turn", spec] + ([FROM_NOW_WORD] if from_now else [])))
    except MoveRefused as exc:
        return _refuse("alr tags", exc.code, exc.detail)
    except Refusal as exc:
        return _refuse("alr tags", "move_not_written", str(exc))
    except (KeyError, OSError) as exc:     # no user name to tag as (a container)
        return _refuse("alr tags", "move_not_written", exception_detail(exc))
    said = "; ".join(move_lines(move, old, new))
    kept = (f"alr tags: moved {_tok(old)} -> {_tok(new)} on {len(move.changed)} turn(s) "
            f"and {len(move.started)} subagent record(s) x_move {_tok(move.move_id)}")
    warn = "".join(f"\n{w}" for w in warnings)
    if record is None:
        now = (f"tags in force unchanged ({_shown(before, clean)})" if from_now
               else "tags in force unchanged (add from-now to change them too)")
        jnow = (f"tags in force unchanged ({_shown(before, _tok)})" if from_now
                else "tags in force unchanged (add from-now to change them too)")
        return Result(f"alr tags: {said}\n{now}{warn}", journal=f"{kept}\n{jnow}{warn}")
    tail_text = (f"(from turn {record['effective_from_turn']})")
    # The words are alr's own (they name the key, never the value), as /alr-tag add's.
    return Result(f"alr tags: {said}\ntags in force: {_shown(before, clean)} -> "
                  f"{_shown(after, clean)} {tail_text}{warn}", [record], changed=True,
                  journal=f"{kept}\ntags in force: {_shown(before, _tok)} -> "
                          f"{_shown(after, _tok)} {tail_text}{warn}")


# ------------------------------------------------------------- reply journal

WITHHELD = "(reply echoes input; not kept)"
_VERBS = {"alr-tag": TAG_VERBS, "alr-ctl": CTL_VERBS}


def _journal_command(name: str, rest: str) -> str:
    """The command as the journal names it: its name and, when the first word
    is one of the command's own verbs (or ``help``), that verb. Typed arguments
    are not kept."""
    words = rest.split(None, 1)
    verb = (words[0] if words and (words[0] in _VERBS.get(name, ()) or words[0] == HELP_WORD)
            else None)
    return f"/{name}" + (f" {verb}" if verb else "")


def _journal_reply(live: _Live | None, name: str, rest: str, result: Result,
                   store: SessionStore | None = None) -> None:
    """Keep alr's reply in the session's ``replies.jsonl``. Only text alr
    composed goes in: ``Result.journal`` (inert tokens for every outside
    value), else the fixed withheld line. Never the prompt, a model's words or
    a tool result. A journal that cannot be written never fails the command."""
    store = live.store if live is not None else store
    if store is None or not result.journaled:
        return
    text = result.journal if isinstance(result.journal, str) else WITHHELD
    applies = None
    if live is not None:
        record = result.records[0] if result.records else None
        applies = record["effective_from_turn"] if record else live.state.get("next_turn")
    try:
        store.append_reply(_journal_command(name, rest), text, applies)
    except (OSError, TypeError, ValueError) as exc:
        _note(f"reply journal not written ({type(exc).__name__})")


def _harness_turn(rec: dict[str, Any] | None) -> Any:
    """The harness's own turn identity an emitter kept on a record (an
    ``x_<harness>_turn_number`` extension), or None."""
    for key, value in (rec or {}).items():
        if key.startswith("x_") and key.endswith("_turn_number"):
            return value
    return None


def _record_pairing(rec: dict[str, Any] | None) -> str | None:
    """A pairing problem an emitter kept on the record itself (an ``x_<harness>_pairing``
    extension): what ``/alr-turns`` shows beside the journal's own ``pairing``."""
    for key, value in (rec or {}).items():
        if key.startswith("x_") and key.endswith("_pairing") and isinstance(value, str):
            return value
    return None


# ------------------------------------------------------------- entry points

def run(prompt: str | tuple[str, str], ctx: Context, *,
        current_turn: int | None = None) -> Result | None:
    """Run one command; None if ``prompt`` is not a command (let it through).

    ``prompt`` is the raw prompt text or a ``(name, argument text)`` pair (a
    harness that registers commands natively, e.g. Hermes). ``current_turn``
    is the eager index of the command's own prompt, for a harness that
    numbers blocked prompts (Grok); leave it None otherwise.
    """
    parsed = recognize(prompt) if isinstance(prompt, str) else prompt
    if parsed is None:
        return None
    name, rest = parsed
    if name not in NAMES:
        return None
    if not ctx.session_id and is_help(name, rest):
        # Help needs no session (Hermes names none before its first turn): the
        # profile from the configuration, and metering on, as a new session starts.
        try:
            cfg = load_config(ctx.cwd, ctx.env, ctx.flags)
        except (ConfigError, ValueError) as exc:
            return _refuse("alr", "config_error", str(exc))
        return _help(cfg.profile, True, name, rest)
    try:
        store = ctx.store()
    except ValueError as exc:
        return _refuse("alr", "unsafe_session", str(exc))
    from .sink import SinkLockTimeout

    try:
        with contextlib.ExitStack() as outer:
            try:
                outer.enter_context(_move_sink_lock(ctx, name, rest))
            except SinkLockTimeout:
                raise
            except OSError as exc:
                # Only a move takes the record file's lock out here (a lock file that
                # cannot be made, say): refused by name, never passed to the model.
                result = _refuse("alr tags", "move_not_written",
                                 f"the record file's lock could not be taken "
                                 f"({exception_detail(exc)})")   # _refuse adds "nothing changed"
                with store.locked():
                    _journal_reply(None, name, rest, result, store)
                return result
            with store.locked():
                return _run_locked(ctx, store, name, rest, current_turn)
    except SinkLockTimeout as exc:
        # Only a move takes the record file's lock out here; nothing was written.
        result = _refuse("alr tags", "move_not_written", f"{exc}; another writer holds "
                         "the record file; try again")
        with store.locked():
            _journal_reply(None, name, rest, result, store)
        return result


def _move_sink_lock(ctx: Context, name: str, rest: str) -> Any:
    """For ``/alr-tag move`` only: the record file's lock, taken BEFORE the session lock
    (the order ``flush`` and the emitters take them; the move's writer then re-enters it).
    The file is the one the configuration names before the session's own overrides;
    should an override name another, the writer takes that file's lock itself, inside.
    Every other command (``/alr-grade`` included) keeps its order: nothing here.
    No record file yet, or a dangling link at its path: no lock either (taking it would
    make the lock file, or refuse outside every handler); the move refuses by name.
    A record file removed between that check and the lock: the lock file this call made
    is removed again once released (``purge.remove_left_lock``, never while another
    writer holds it), so a refused move leaves nothing behind."""
    if name != "alr-tag" or tm.split_tokens(rest)[:1] != ["move"]:
        return contextlib.nullcontext()
    try:
        path = record_file(load_config(ctx.cwd, ctx.env, ctx.flags),
                           os.environ if ctx.env is None else ctx.env)
        if not os.path.exists(path):
            return contextlib.nullcontext()  # missing or a dangling link: refused inside
    except (ConfigError, ValueError, OSError):
        return contextlib.nullcontext()      # the command itself refuses, as before
    return _locked_then_tidy(path)


@contextlib.contextmanager
def _locked_then_tidy(path: Any) -> Iterator[None]:
    """The record file's lock (10 s); a lock file this call made is removed after the
    block if the record file is gone by then (no-op when the move wrote it)."""
    from .purge import remove_left_lock
    from .sink import JsonlSink, sink_lock_path

    made = not os.path.lexists(sink_lock_path(path))
    try:
        with JsonlSink(path).locked(timeout=10):
            yield
    finally:
        if made:
            with contextlib.suppress(OSError):
                remove_left_lock(Path(path))


def _run_locked(ctx: Context, store: Any, name: str, rest: str,
                current_turn: int | None) -> Result:
    """``run`` under the session lock."""
    try:
        live = _open(ctx)
    except (ConfigError, ValueError) as exc:
        result = _refuse("alr", "config_error", str(exc))
        _journal_reply(None, name, rest, result, store)
        return result
    advanced = _advance(live, current_turn)
    if is_help(name, rest):
        # Before the bare '/alr-tag help' could add a tag named help.
        result = _help(live.state["profile"], live.state["emitting"], name, rest)
    elif name == "alr-tag":
        result = _tag(live, ctx, rest)
    elif name == "alr-ctl":
        result = _ctl(live, ctx, rest)
    elif name == "alr-grade":
        result = _grade(live, ctx, rest)
    else:
        result = _turns(live, ctx, rest)
    _journal_reply(live, name, rest, result)
    if advanced and not result.changed:
        # The command's own prompt took a turn number (Grok): persist it
        # even when nothing else changed, or the next turn reuses it.
        live.store.save(live.state)
    return result


def turn_start(ctx: Context, n: int | None = None, native_key: str | None = None,
               vacate: Callable[[Any], bool] | None = None) -> dict[str, Any] | None:
    """Journal a turn start. ``n`` is the harness's eager 1-based
    index (None: the state's ``next_turn``). Returns the journal line, or
    None when ``n`` is not a positive int (refused: never index 0) or the
    session's state file cannot be read (named on stderr).
    Resend-safe: a turn already journalled returns its existing line, unless
    it holds another prompt for which ``vacate(prompt_id)`` is True (the
    harness's transcript shows that prompt opened no turn): then this prompt's
    line replaces it."""
    store = ctx.store()
    with store.locked():
        try:
            live = _open(ctx)
        except ValueError as exc:    # an unreadable state file names itself
            _note(f"turn not journalled ({exception_detail(exc)})")
            return None
        st = live.state
        n = st["next_turn"] if n is None else n
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            _note(f"refusing turn index {n!r}: the eager index is 1-based")
            return None
        held = live_journal(store).get(n)
        if held is not None:
            if not (native_key and held.get("prompt_id") not in (None, native_key)
                    and vacate is not None and vacate(held.get("prompt_id"))):
                return held
            # The prompt that took ``n`` opened no turn in the transcript: this one has it.
            _note(f"turn {n} of {store.session_id}: prompt {held.get('prompt_id')!r} opened "
                  f"no turn; turn {n} is now {native_key!r}")
        line: dict[str, Any] = {
            "n": n, "at": now_iso(), "prompt_id": native_key,
            "tags": live.tags(), "task_class": live.task_class(),
            "cause_seq": st["seq"], "emitting": st["emitting"],
        }
        if not st["emitting"]:
            line["unmetered"] = st.get("stop_reason") or "metering stopped"
        store.append_turn(line)
        st["next_turn"] = max(st["next_turn"], n + 1)
        store.save(st)
        return line


def journal_closed_turn(ctx: Context, n: object, native_key: object, held_key: object, *,
                        at: object = None, tags: object = None) -> dict[str, Any] | None:
    """Journal turn ``n`` for prompt ``native_key`` when its record is written, for a turn
    whose own submit journalled nothing (a background task's notice). Returns the line
    written, or None.

    ``held_key`` None: no line holds ``n``, and the turn's line is written with ``at``
    (its start) and ``tags`` (the tags in force then), as its submit would have written
    it. Nothing is written when a line holds ``n`` by now, or when metering is stopped
    now (the record is then stamped as before, from the state).

    ``held_key`` a prompt id: line ``n`` holds a reservation for it that no turn can use
    (the emitter decides that from the transcript): the turn takes it over, with ``at``
    and ``tags`` as above; ``replaces_prompt_id`` keeps the prompt it was reserved for.
    Nothing is written when line ``n`` no longer holds ``held_key`` or was written while
    metering was stopped.

    Either way nothing is written when ``native_key`` already holds a line."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        return None
    if not isinstance(native_key, str) or not native_key:
        return None
    store = ctx.store()
    with store.locked():
        try:
            live = _open(ctx)
        except ValueError as exc:
            _note(f"turn not journalled ({exception_detail(exc)})")
            return None
        journal = live_journal(store)
        if any(line.get("prompt_id") == native_key for line in journal.values()):
            return None
        held = journal.get(n)
        kept = [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else []
        if held_key is None:
            st = live.state
            if held is not None or not st["emitting"]:
                return None
            line = {"n": n, "at": at if isinstance(at, str) and at else now_iso(),
                    "prompt_id": native_key, "tags": kept, "task_class": live.task_class(),
                    "cause_seq": st["seq"], "emitting": True, "journalled_at": now_iso()}
            store.append_turn(line)
            st["next_turn"] = max(st["next_turn"], n + 1)
            store.save(st)
            return line
        if (held is None or not isinstance(held_key, str) or held.get("prompt_id") != held_key
                or held.get("emitting") is False):
            return None
        line = {
            "n": n, "at": at if isinstance(at, str) and at else held.get("at", now_iso()),
            "prompt_id": native_key, "tags": kept,
            "task_class": held.get("task_class"), "cause_seq": held.get("cause_seq"),
            "emitting": True, "replaces_prompt_id": held_key, "journalled_at": now_iso(),
        }
        store.append_turn(line)
        return line


def turn_tags(ctx: Context, n: int | None) -> tuple[list[str], str, str]:
    """``(tags, task_class, basis)`` for turn ``n``'s record: from journal
    line ``n`` (basis ``turn_start``), else the state now (basis ``emit``)."""
    store = ctx.store()
    if isinstance(n, int):
        line = live_journal(store).get(n)
        if line is not None:
            # A line journalled before the reserved keys held one value may carry two.
            return (tm.one_value_per_reserved_key(line.get("tags") or []), line.get("task_class"),
                    "turn_start")
    live = _open(ctx)
    return live.tags(), live.task_class(), "emit"


def mark_emitted(ctx: Context, n: int) -> None:
    """Record that turn ``n``'s ``alr/0.1`` record was emitted (for status)."""
    store = ctx.store()
    with store.locked():
        live = _open(ctx)
        if n > live.state.get("last_emitted_turn", 0):
            live.state["last_emitted_turn"] = n
            store.save(live.state)


def index_space_of(record: Mapping[str, Any]) -> Any:
    """The record's turn numbering space: the standard ``turn_index_space``,
    else the rc-0.1b extension ``x_turn_index_space`` of a record already on disk."""
    space = record.get(SPACE_FIELD)
    return space if space is not None else record.get(LEGACY_SPACE_FIELD)


def cancel_turn(ctx: Context, n: int, reason: str = "cancelled") -> bool:
    """Close journalled turn ``n`` as cancelled: it ended with no usage and
    will never be emitted. Appends the turn's own line again with the
    ``cancelled`` reason (the journal's last line for a turn wins); a turn
    not journalled, or already closed, is left alone. True when it closed."""
    store = ctx.store()
    with store.locked():
        line = journal_line(ctx, n)
        if line is None or line.get("cancelled"):
            return False
        store.append_turn({**line, "cancelled": reason, "cancelled_at": now_iso()})
        return True


def note_turn_problem(ctx: Context, n: int, problem: str) -> bool:
    """Keep a problem with journalled turn ``n`` (an emitter could not pair it cleanly) where a
    reader of the journal sees it: the turn's own line again with ``pairing`` set (the last
    line for a turn wins). Written once per problem; True when written."""
    store = ctx.store()
    with store.locked():
        line = journal_line(ctx, n)
        if line is None or line.get("pairing") == problem:
            return False
        store.append_turn({**line, "pairing": problem, "pairing_at": now_iso()})
        return True


def note_blocked(ctx: Context, command: str) -> None:
    """Journal a submit the hook answered as a command: a line with no turn index, so the
    journal keeps every submit in order (an emitter pairs the harness's per-submit entries
    with it, blocked ones included)."""
    store = ctx.store()
    with store.locked():
        store.append_turn({"blocked": command, "at": now_iso()})


def submit_order(ctx: Context) -> list[int | None]:
    """The journal's submits in order: a turn's index, or None for a command the hook
    answered. A turn's later lines (a close) do not count again."""
    out: list[int | None] = []
    seen: set[int] = set()
    for kind, line in ctx.store().classified_turns():
        if kind == TURN_LINE:
            if line["n"] not in seen:
                seen.add(line["n"])
                out.append(line["n"])
        elif kind == COMMAND_LINE:
            out.append(None)
    return out


def turn_numbering(ctx: Context, *, pin: bool = False) -> str:
    """How the tag hook numbers a session's journal lines, fixed for the life of the session.

    ``NUMBERING_REAL_TURNS``: real turns 1..n, a command takes no number (it is journalled
    as a line with no index, so the journal keeps every submit in order).
    ``NUMBERING_HARNESS``: the harness's own count (Grok's ``turnNumber``), the
    numbering of a session journalled before the real-turn scheme.

    The state's ``turn_numbering`` marker decides. Without one, a session that already has
    a journal or a moved ``next_turn`` keeps the harness numbering; any other session takes
    real turns. ``pin`` writes the decision into the state (the tag hook pins it at a
    session's first submit); without ``pin`` nothing is written. This numbers the journal
    only: an emitter joins a journal line to its turn by identity, and takes a record's
    ``request_id`` and ``turn_index`` from the harness's files and its own record file.
    """
    store = ctx.store()
    try:
        state = json.loads(store.state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
    value = state.get(NUMBERING_KEY) if isinstance(state, dict) else None
    if value in NUMBERINGS:
        return value
    if store.turns() or (isinstance(state, dict) and state.get("next_turn", 1) != 1):
        value = NUMBERING_HARNESS
    else:
        value = NUMBERING_REAL_TURNS
    if pin:
        with store.locked():
            live = _open(ctx)
            if live.state.get(NUMBERING_KEY) in NUMBERINGS:
                return live.state[NUMBERING_KEY]
            live.state[NUMBERING_KEY] = value
            store.save(live.state)
    return value


def bind_turn(ctx: Context, n: int, request_id: str) -> bool:
    """Keep the ``request_id`` of the record an emitter wrote for journalled turn ``n``, the
    turn's identity: a journal line ``{"bound": n, "request_id": ...}`` (not a turn line: it
    takes no place in the submit order; the last one for a turn wins). ``/alr-turns`` joins
    the turn to its record by it, and an emitter anchors the journal's submit order on it.
    Written once per id; True when written."""
    store = ctx.store()
    with store.locked():
        if journal_line(ctx, n) is None or journal_bindings(ctx).get(n) == request_id:
            return False
        store.append_turn({"bound": n, "request_id": request_id, "at": now_iso()})
        return True


def journal_bindings(ctx: Context) -> dict[int, str]:
    """Journalled turn ``n`` -> the ``request_id`` an emitter bound it to (``bind_turn``),
    read from binding lines only (``session.classify_turn_line``)."""
    out: dict[int, str] = {}
    for line in ctx.store().turns_of(BINDING_LINE):
        out[line["bound"]] = line["request_id"]
    return out


def sink_records(ctx: Context, *, strict: bool = False) -> list[dict[str, Any]]:
    """The record file's last record per request for this session's harness ([] on failure).

    With ``strict`` a file that exists but cannot be read raises instead (a missing file is
    still empty): a caller deciding from the records must not take "unreadable" for "none"."""
    if strict:
        from .sink import JsonlSink

        live = _open(ctx)
        return list(JsonlSink(sink_path(live, ctx)).last_records(
            live.store.harness, strict=True).values())
    try:
        return _sink_records(_open(ctx), ctx)
    except Exception:  # noqa: BLE001 - a read for a hint never fails the caller
        return []


def stamp_eager(record: dict[str, Any], n: object) -> dict[str, Any]:
    """Put ``turn_index`` = n and ``turn_index_space: "eager"`` on an
    ``alr/0.1`` record. A non-positive or missing ``n`` (a fallback turn)
    gets NEITHER field: the emitter never writes ``turn_index`` 0."""
    if isinstance(n, int) and not isinstance(n, bool) and n >= 1:
        record["turn_index"] = n
        record[SPACE_FIELD] = INDEX_SPACE
        record.pop(LEGACY_SPACE_FIELD, None)
    else:
        if n is not None:
            _note(f"refusing turn index {n!r}: omitting turn_index and its index space")
        record.pop("turn_index", None)
        record.pop(SPACE_FIELD, None)
        record.pop(LEGACY_SPACE_FIELD, None)
    return record


def _is_event(record: dict[str, Any]) -> bool:
    """An outbox entry this release can send: an ``alr-session/0.1`` event."""
    return record.get("alr_schema") == CHANGE_SCHEMA


def pending(ctx: Context) -> list[dict[str, Any]]:
    """Outbox events the sink has not accepted yet, oldest first. An entry an
    older release wrote in another shape is never one of them (see ``flush``),
    nor is a damaged line (``SessionStore.changes_checked`` names each)."""
    store = ctx.store()
    live = _open(ctx)
    sent = live.state.get("sent_seq", 0)
    return [r for r in store.changes()
            if isinstance(r.get("seq"), int) and r["seq"] > sent and _is_event(r)]


def flush(ctx: Context, sink: Callable[[dict[str, Any]], None]) -> int:
    """Send pending outbox events in ``seq`` order; mark each sent once the
    sink returns. A sink error stops the flush; the rest re-send (same
    ``seq``) next time. Returns how many were sent.

    An entry in another shape (it has no ``alr_schema: alr-session/0.1``;
    an older release wrote ``alr-tag-change/0.1``) cannot be sent as it is, and
    this release does not rewrite it: it is named once on stderr (file and
    ``seq``), left in the file, and passed over. A damaged line, an event
    without an integer ``seq`` among them, is named on stderr by file and line
    on every flush, and never sent."""
    store = ctx.store()
    sent = 0
    # A file sink's lock comes first, as an emitter holding ``locked()`` takes
    # it before the session lock; each append then re-enters it.
    from .sink import JsonlSink

    outer = sink.locked() if isinstance(sink, JsonlSink) else contextlib.nullcontext()
    with outer, store.locked():
        live = _open(ctx)
        done = live.state.get("sent_seq", 0)
        changes, damaged = store.changes_checked()
        for line in damaged:
            _note(f"{line}; it is kept in the file and not sent")
        for record in sorted((r for r in changes
                              if isinstance(r.get("seq"), int) and r["seq"] > done),
                             key=lambda r: r["seq"]):
            if _is_event(record):
                sink(record)
                sent += 1
            else:
                origin = ("was written by an older release"
                          if record.get("schema") == OLDER_CHANGE_SCHEMA else "has another shape")
                _note(f"{store.changes_path}: entry seq {record['seq']} {origin} and is not "
                      f"an {CHANGE_SCHEMA} event; it is kept in the file and not sent")
            live.state["sent_seq"] = record["seq"]
            store.save(live.state)
    return sent


def host_tag_context(ctx: Context) -> dict[str, int]:
    """The session's current turn and change ``seq``, which a host that changes this
    session's tags on its behalf needs."""
    live = _open(ctx)
    return {"turn": live.state["next_turn"] - 1, "seq": live.state["seq"]}


def apply_host_answer(ctx: Context, tags: Iterable[str], seq: int) -> None:
    """Adopt a tag change a host made for this session: the new tags and ``seq``.
    The host wrote the change event itself (its ``cause`` is ``door_verb``, a value
    the alr-session/0.1 schema defines); this client emits NONE."""
    store = ctx.store()
    with store.locked():
        live = _open(ctx)
        want = list(dict.fromkeys(tags))
        lower = tm.lower_resolved(live.lower)
        layer = tm.SessionLayer([t for t in want if t not in lower],
                                [t for t in lower if t not in want])
        live.state["tags"], live.state["tombstones"] = list(layer.tags), list(layer.tombstones)
        live.state["seq"] = max(live.state["seq"], int(seq))
        live.state["sent_seq"] = max(live.state.get("sent_seq", 0), live.state["seq"])
        live.state["tags_from_turn"] = live.state["next_turn"]
        store.save(live.state)


def journal_line(ctx: Context, n: object) -> dict[str, Any] | None:
    """Turn ``n``'s journal line (the last one written for it), or None."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        return None
    return live_journal(ctx.store()).get(n)


def live_journal(store: SessionStore) -> dict[int, dict[str, Any]]:
    """Turn ``n`` -> its journal line: the last one written for ``n``; none when
    that last one is a ``vacated`` marker (``reconcile_turns``)."""
    out: dict[int, dict[str, Any]] = {}
    for line in store.turns_of(TURN_LINE):
        out[line["n"]] = line
    return {n: line for n, line in out.items() if not line.get("vacated")}


def numbering_of(ctx: Context) -> str | None:
    """The turn numbering the session's state pins; None with no state yet."""
    store = ctx.store()
    if not store.state_path.exists():
        return None
    try:
        state = store.load("personal")
    except (OSError, ValueError):
        return None
    value = state.get(NUMBERING_FIELD)
    return value if value in (NUMBERING_CALL, NUMBERING_LEGACY) else NUMBERING_LEGACY


def pin_numbering(ctx: Context, value: str) -> None:
    """Pin the session's turn numbering (the emitter found its records under
    ``value``). Only an existing state is changed."""
    store = ctx.store()
    with store.locked():
        if not store.state_path.exists():
            return
        live = _open(ctx)
        if live.state.get(NUMBERING_FIELD) != value:
            live.state[NUMBERING_FIELD] = value
            store.save(live.state)


def reconcile_turns(ctx: Context, opened: int, no_turn: Callable[[Any], bool]) -> list[int]:
    """Vacate journal lines the transcript shows took no turn.

    ``opened`` is how many turns the transcript has opened; a line past it
    whose prompt ``no_turn(prompt_id)`` says opened no turn (it made no model
    call) is vacated, and ``next_turn`` drops back to one past the last line
    still held (never below ``opened + 1``), so a tag change made now applies
    from the right turn. Returns the vacated indexes."""
    store = ctx.store()
    with store.locked():
        if not store.state_path.exists():
            return []
        live = _open(ctx)
        held = live_journal(store)
        gone = sorted(n for n, line in held.items()
                      if n > opened and line.get("prompt_id") and no_turn(line["prompt_id"]))
        for n in gone:
            store.append_turn({"n": n, "at": now_iso(), "vacated": True,
                               "prompt_id": held[n]["prompt_id"]})
        if gone:
            last = max((n for n in held if n not in gone), default=0)
            st = live.state
            st["next_turn"] = max(opened + 1, last + 1)
            store.save(st)
        return gone


def inherit(parent: Context, child: Context, *, at_turn: int | None = None) -> bool:
    """A subagent takes its parent's state in force at spawn.

    The child's session layer, tombstones, overrides and emitting flag are
    copied from the parent's state now, unless the child already has a state
    (one a host set up before the spawn, or a resent spawn hook: the child's own state
    wins). Returns True when the child's state was written.
    """
    child_store = child.store()
    with child_store.locked():
        if child_store.state_path.exists():
            return False
        source = _open(parent).state
        state = child_store.fresh(source["profile"])
        for key in ("tags", "tombstones", "overrides", "task_class", "emitting",
                    "stop_reason"):
            if key in source:
                state[key] = source[key]
        state["inherited_from"] = {"harness": parent.harness,
                                   "session_id": parent.session_id,
                                   "at_turn": at_turn, "seq": source["seq"]}
        child_store.save(state)
        return True
