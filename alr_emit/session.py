"""Per-session state. No service on the receiving side reads it.

Location: ``$XDG_STATE_HOME/openalr/sessions/<harness>/<session_id>/``
(default ``~/.local/state``), holding:

- ``state.json`` -- replaced atomically (temp file + rename), under one
  exclusive lock on ``state.lock`` per command;
- ``turns.jsonl`` -- the turn journal, append-only, one line per turn start:
  ``{n, at, prompt_id, tags, task_class, cause_seq, emitting[, unmetered]}``.
  ``n`` is the 1-based eager ``turn_index``; ``prompt_id`` is the harness's
  native turn key (Claude Code ``prompt_id``, Hermes ``turn_id``, Grok
  ``promptId``), kept as a cross-check;
- ``changes.jsonl`` -- the outbox of ``alr-session/0.1`` records,
  append-only. ``state.sent_seq`` is the highest ``seq`` the sink accepted,
  so a crash re-sends with the same ``seq``;
- ``replies.jsonl`` -- what alr itself answered to each of its slash commands,
  for the person to read back: ``{schema, seq, at, session_id, harness,
  command, applies_from_turn, reply}``. Only alr's own composed text goes in
  (``append_reply`` takes nothing else and writes a fixed set of keys). Kept
  under the same session lock as the other journals, appended and fsynced.
  Size rule: a reply is cut to ``REPLY_MAX_CHARS``; the file never exceeds
  ``REPLIES_MAX_BYTES``: an append that would pass it first rewrites the file
  (temp file + rename) with only the newest entries that fit in half the cap.
  ``seq`` keeps rising across a trim.
- ``picks.json`` -- the numbered choices the last ``/alr-tag`` listing showed,
  so ``/alr-tag <N>`` picks what that listing numbered N; replaced atomically
  at each listing.
- ``hook-label.once`` -- an empty marker: alr's first Claude Code reply of the
  session has carried the line explaining Claude Code's label.

Migration: rc-0.1a kept ``$ALR_EMIT_HOME/sessions/<harness>/<id>.tags``
(default ``~/.alr-emit``). When a session has no ``state.json`` yet, that
file is read (adds -> session tags, ``-tag`` lines -> tombstones) and the
result is written on the session's first save. The old file is left in
place.

Session and harness ids containing ``/``, ``\\`` or ``..`` are refused.
All files are UTF-8, written with ``ensure_ascii=False``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import tagmodel
from . import tags as rc01a
from .config import ConfigError, canonical_profile
from .display import exception_detail
from .jsonl import NOT_UNICODE, TOO_DEEP, not_unicode, read_lines, too_deep
from .kit import INSTALLED_COMMANDS
from .paths import make_private_dirs, no_follow, open_private_append, state_root
from .sink import exclusive_lock

STATE_SCHEMA = "openalr-session-state/0.1"
REPLIES_SCHEMA = "alr-replies/0.1"
EVENT_SCHEMA = "alr-session/0.1"
SEQ_NOT_INTEGER = f"an {EVENT_SCHEMA} event whose seq is not an integer"
REPLIES_MAX_BYTES = 256 * 1024
REPLY_MAX_CHARS = 4000
REPLY_MAX_LINES = 60
# The numbered choices the last ``/alr-tag`` listing showed (``picks.json``).
PICKS_SCHEMA = "openalr-picks/0.1"
PICKS_MAX_CHOICES = 40
PICKS_MAX_BYTES = 64 * 1024
# What a session notes once (``first_time``): ``hook-label``, the line that explains the
# label Claude Code puts above alr's first reply of the session.
ONCE_MARKS = ("hook-label",)
# A journalled command: an installed command (the installer's one table, longest
# name first) and at most one lowercase word after it (a verb, or ``help``).
_COMMAND = re.compile(
    "/(?:" + "|".join(re.escape(n) for n in sorted(INSTALLED_COMMANDS, key=len, reverse=True))
    + r")(?: [a-z]{1,16})?")
# Controls (but not the newlines alr itself writes) and the Unicode line breaks.
_REPLY_UNSAFE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]")


class UnsafeSession(ValueError):
    """A harness or session id that cannot name a directory."""


class StateFileError(ValueError):
    """A session's state file that cannot be read back. Its message names the
    file and why; ``path`` is the file, the part of it an operator note shows."""

    def __init__(self, path: Any, message: str) -> None:
        super().__init__(message)
        self.path = path


class _SessionJsonError(Exception):
    """A session file (state.json, picks.json) whose text is not one JSON
    document: ``why`` is ``too_deep`` or ``not_json``."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


def _parse_session_json(text: str) -> Any:
    """The one JSON parse of a session file this module writes itself (its state.json
    and picks.json): text nested too deep is refused before it is parsed, and a parse
    error or a recursion error is a ``_SessionJsonError``. The caller checks the shape,
    then ``not_unicode``."""
    if too_deep(text):
        raise _SessionJsonError("too_deep")
    try:
        return json.loads(text)
    except RecursionError:
        raise _SessionJsonError("too_deep") from None
    except json.JSONDecodeError:
        raise _SessionJsonError("not_json") from None


def now_iso() -> str:
    """UTC now, millisecond precision, ``Z`` suffix: the form of every session timestamp."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _dumps(doc: Any) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


def read_jsonl_checked(path: Path, check: Callable[[dict[str, Any]], str | None] | None = None,
                       ) -> tuple[list[dict[str, Any]], list[str]]:
    """``(documents, damaged)``: every object line of ``path`` and, for each
    line that was skipped, ``"<file>:<line>: <reason>"`` (never the line's
    text). A missing file is empty; one that cannot be read is empty with a
    ``cannot read`` entry. A torn last line from a crash is one such entry;
    the outbox re-sends it. ``check`` names, as a fixed reason, an object
    line whose fields the file's readers cannot use; it is skipped the same way."""
    out: list[dict[str, Any]] = []
    damaged: list[str] = []
    try:
        for number, doc, reason in read_lines(path):
            if doc is not None and check is not None:
                reason = check(doc)
                if reason is not None:
                    doc = None
            if doc is None:
                damaged.append(f"{path}:{number}: {reason}")
            else:
                out.append(doc)
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        return out, damaged + [f"{path}: cannot read: {exc.strerror or exception_detail(exc)}"]
    return out, damaged


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return read_jsonl_checked(path)[0]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# A turn journal line's fields: the types its readers rely on (``n`` is required).
_TURN_FIELDS: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "at": ("text", lambda v: isinstance(v, str)),
    "prompt_id": ("text or null", lambda v: v is None or isinstance(v, str)),
    "tags": ("a list of text", lambda v: isinstance(v, list) and all(isinstance(t, str) for t in v)),
    "task_class": ("text or null", lambda v: v is None or isinstance(v, str)),
    "cause_seq": ("an integer or null", lambda v: v is None or _is_int(v)),
    "emitting": ("true or false", lambda v: isinstance(v, bool)),
    "unmetered": ("text or null", lambda v: v is None or isinstance(v, str)),
    "vacated": ("true or false", lambda v: isinstance(v, bool)),
    "pairing": ("text", lambda v: isinstance(v, str)),
}


# Why one of the journal's two lines with no ``n`` cannot be used (fixed words, no value).
BOTH_BLOCKED_AND_BOUND = "a line with both blocked and bound"
BLOCKED_NOT_TEXT = "a command line whose blocked is not text"
BLOCKED_EMPTY = "a command line whose blocked is empty"
BOUND_NOT_POSITIVE = "a binding line whose bound is not a positive integer"
REQUEST_ID_NOT_TEXT = "a binding line whose request_id is not text"
# Why a line with an ``n`` cannot be used when it also holds a key of the other two lines.
TURN_WITH_COMMAND_OR_BINDING = "a turn line that also holds blocked, bound or request_id"

# What a usable turn journal line is (``classify_turn_line``); its readers go by this only.
TURN_LINE = "turn"
COMMAND_LINE = "command"
BINDING_LINE = "binding"
_NOT_TURN_KEYS = ("blocked", "bound", "request_id")


# Characters outside category Cf that still show nothing on their own: COMBINING GRAPHEME
# JOINER (Mn); HANGUL FILLER, HANGUL CHOSEONG FILLER, HANGUL JUNGSEONG FILLER and
# HALFWIDTH HANGUL FILLER (Lo); KHMER VOWEL INHERENT AQ and AA (Mn); and the variation
# selectors VS1-VS16 and VS17-VS256 (Mn). Written as code points.
_INVISIBLE_NOT_CF = frozenset(
    [chr(0x034F), chr(0x3164), chr(0x115F), chr(0x1160), chr(0xFFA0), chr(0x17B4), chr(0x17B5)]
    + [chr(c) for c in range(0xFE00, 0xFE0F + 1)]
    + [chr(c) for c in range(0xE0100, 0xE01EF + 1)]
)


def _visible(text: str) -> str:
    """``text`` without format characters (Unicode category Cf: a zero-width space, a byte
    order mark, a word joiner and the rest), without the invisible characters of other
    categories in ``_INVISIBLE_NOT_CF``, and without leading or trailing whitespace."""
    return "".join(c for c in text
                   if unicodedata.category(c) != "Cf" and c not in _INVISIBLE_NOT_CF).strip()


def classify_turn_line(doc: dict[str, Any]) -> tuple[str | None, str | None]:
    """``(kind, None)`` for a usable turn journal line, ``(None, reason)`` for a damaged one.

    The kind is ``TURN_LINE`` (a turn start or a later line for the turn: it has an ``n``),
    ``COMMAND_LINE`` (a command the hook answered: ``blocked``, no ``n``) or ``BINDING_LINE``
    (an emitter's binding of a turn to its record: ``bound`` and ``request_id``, no ``n``).
    No writer mixes them, so a line with an ``n`` that also holds ``blocked``, ``bound`` or
    ``request_id``, and a line with both ``blocked`` and ``bound``, is damaged and is none
    of the three. A turn line's ``n`` is a positive integer and a field the turn table shows
    has its type (the field is named; its value never is); a command line names a command
    (text that is not empty once whitespace, format and invisible characters are stripped,
    ``_visible``); a binding line binds a positive turn number to a text ``request_id``.
    Every reader of the journal takes a line's keys only from a line this classed as the
    kind it reads."""
    if "n" in doc:
        if any(key in doc for key in _NOT_TURN_KEYS):
            return None, TURN_WITH_COMMAND_OR_BINDING
        n = doc["n"]
        if not (_is_int(n) and n >= 1):
            return None, "a turn line whose n is not a positive integer"
        for name, (kind, ok) in _TURN_FIELDS.items():
            if name in doc and not ok(doc[name]):
                return None, f"a turn line whose {name} is not {kind}"
        return TURN_LINE, None
    if "blocked" in doc and "bound" in doc:
        return None, BOTH_BLOCKED_AND_BOUND
    if "blocked" in doc:
        if not isinstance(doc["blocked"], str):
            return None, BLOCKED_NOT_TEXT
        if not _visible(doc["blocked"]):
            return None, BLOCKED_EMPTY
        return COMMAND_LINE, None
    if "bound" in doc:
        bound = doc["bound"]
        if not (_is_int(bound) and bound >= 1):
            return None, BOUND_NOT_POSITIVE
        if not isinstance(doc.get("request_id"), str):
            return None, REQUEST_ID_NOT_TEXT
        return BINDING_LINE, None
    return None, "a turn line whose n is not a positive integer"


def turn_problem(doc: dict[str, Any]) -> str | None:
    """Why a turn journal line cannot be used, or None (``classify_turn_line``)."""
    return classify_turn_line(doc)[1]


def change_problem(doc: dict[str, Any]) -> str | None:
    """Why an outbox entry cannot be used, or None. An event must carry an
    integer ``seq`` (its idempotency key, and the outbox order); an entry of
    another shape is left to the outbox's readers, which keep it and send it never."""
    if doc.get("alr_schema") == EVENT_SCHEMA and not _is_int(doc.get("seq")):
        return SEQ_NOT_INTEGER
    return None


class SessionStore:
    """The state directory of one (harness, session)."""

    def __init__(self, harness: str, session_id: str,
                 env: Mapping[str, str] | None = None) -> None:
        if not rc01a.safe_session_id(harness) or not rc01a.safe_session_id(session_id):
            raise UnsafeSession(f"unsafe harness/session id {harness!r}/{session_id!r}")
        self.env = os.environ if env is None else env
        self.harness = harness
        self.session_id = session_id
        self.dir = state_root(self.env) / "sessions" / harness / session_id
        self.state_path = self.dir / "state.json"
        self.turns_path = self.dir / "turns.jsonl"
        self.changes_path = self.dir / "changes.jsonl"
        self.replies_path = self.dir / "replies.jsonl"
        self.picks_path = self.dir / "picks.json"

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        with exclusive_lock(self.dir / "state.lock"):
            yield

    # ------------------------------------------------------------ state

    def fresh(self, profile: str) -> dict[str, Any]:
        state: dict[str, Any] = {
            "schema": STATE_SCHEMA, "session_id": self.session_id,
            "harness": self.harness, "profile": canonical_profile(profile),
            "emitting": True,
            "seq": 0, "tags": [], "tombstones": [], "task_class": None,
            "next_turn": 1, "updated_at": now_iso(),
            "overrides": {}, "sent_seq": 0, "last_emitted_turn": 0,
            "tags_from_turn": None, "stop_reason": None,
        }
        old = rc01a.session_file(self.harness, self.session_id, self.env)
        if old is not None and old.is_file():
            adds, removals = rc01a._session_state(old)
            layer = tagmodel.SessionLayer()
            dropped = []
            for tag in adds:
                bad = tagmodel.check_tag(tag)
                if bad:
                    dropped.append(tag)
                    continue
                key = tagmodel.key_of(tag)
                if key in tagmodel.RESERVED_KEYS:
                    both = tagmodel.one_value_per_reserved_key([*layer.tags, tag])
                    layer = tagmodel.SessionLayer(both, layer.tombstones)
                    continue
                kept = [t for t in layer.tags
                        if key not in tagmodel.ONE_VALUE_KEYS or tagmodel.key_of(t) != key]
                layer = tagmodel.SessionLayer(kept + [tag], layer.tombstones)
            state["tags"] = list(layer.tags)
            state["tombstones"] = [t for t in removals if tagmodel.TAG_PATTERN.fullmatch(t)]
            state["migrated_from"] = str(old)
            if dropped:
                state["migration_dropped"] = dropped
        return state

    def _unreadable(self, why: str) -> str:
        return (f"the session state file {self.state_path} {why}; remove this file to "
                "start the session's saved state over")

    def load(self, profile: str) -> dict[str, Any]:
        """The saved state, else a fresh one (migrated from rc-0.1a)."""
        try:
            text = self.state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self.fresh(profile)
        except UnicodeDecodeError:
            # Named by the file and why, never the codec's byte and offset.
            raise StateFileError(self.state_path, self._unreadable("is not UTF-8 text")) from None
        try:
            state = _parse_session_json(text)
        except _SessionJsonError as exc:
            if exc.why == "too_deep":
                raise StateFileError(self.state_path, f"{self.state_path}: {TOO_DEEP}") from None
            raise StateFileError(self.state_path, self._unreadable("is not valid JSON")) from None
        if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA:
            raise StateFileError(self.state_path, f"{self.state_path}: not {STATE_SCHEMA}")
        if not_unicode(text, state):     # no later save could write it back
            raise StateFileError(self.state_path, f"{self.state_path}: {NOT_UNICODE}")
        try:
            # A state written by an older version names the profile by its old
            # spelling; one that names no usable profile is refused, never
            # read as the weaker one.
            state["profile"] = canonical_profile(state.get("profile"))
        except ConfigError:
            raise StateFileError(self.state_path,
                                 f"{self.state_path}: the saved profile is not usable; remove "
                                 "this file to start the session's saved state over") from None
        return state

    def save(self, state: dict[str, Any]) -> None:
        state["updated_at"] = now_iso()
        self._replace_json(self.state_path, state)

    def _replace_json(self, path: Path, doc: Any) -> None:
        """Write ``doc`` to ``path`` in this session's directory atomically (temp file +
        rename; a new file is 0600 in new 0700 directories)."""
        make_private_dirs(self.dir)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            rc01a._sharing_retry(lambda: os.replace(tmp, path))
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def first_time(self, name: str) -> bool:
        """True the first time this session asks with ``name`` (one of ``ONCE_MARKS``),
        False every later time: an empty marker file ``<name>.once`` in this session's
        directory, created exclusively (0600, a link refused). Raises OSError when the
        marker cannot be written."""
        if name not in ONCE_MARKS:
            raise ValueError("not a once-per-session mark")
        make_private_dirs(self.dir)
        path = self.dir / f"{name}.once"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow(path), 0o600)
        except FileExistsError:
            return False
        os.close(fd)
        return True

    # ------------------------------------------------------------ the /alr-tag picker

    def save_picks(self, choices: list[str]) -> None:
        """Keep the numbered choices ``/alr-tag`` just listed (choice N is
        ``choices[N - 1]``), replacing any earlier listing. The caller holds ``locked()``."""
        self._replace_json(self.picks_path, {"schema": PICKS_SCHEMA, "at": now_iso(),
                                             "choices": list(choices)})

    def load_picks(self) -> list[str] | None:
        """The choices the last ``/alr-tag`` listing showed, or None when there is no
        usable listing: none written yet, a link in its place, a file too large, not
        JSON (read as state.json is, ``_parse_session_json``: nested too deep is
        refused), not this shape, text that is not valid Unicode, or a choice that is
        not a tag. Never raises."""
        try:
            if self.picks_path.is_symlink():
                return None
            with self.picks_path.open("rb") as fh:
                data = fh.read(PICKS_MAX_BYTES + 1)
            if len(data) > PICKS_MAX_BYTES:
                return None
            text = data.decode("utf-8")
            doc = _parse_session_json(text)
        except (OSError, ValueError, _SessionJsonError):
            return None
        if not isinstance(doc, dict) or doc.get("schema") != PICKS_SCHEMA:
            return None
        if not_unicode(text, doc):
            return None
        choices = doc.get("choices")
        if (not isinstance(choices, list) or len(choices) > PICKS_MAX_CHOICES
                or not all(isinstance(c, str) and tagmodel.check_tag(c) is None
                           for c in choices)):
            return None
        return choices

    # ------------------------------------------------------------ journals

    def _append(self, path: Path, doc: dict[str, Any]) -> None:
        # as replies.jsonl: a new journal 0600 in new 0700 directories, a link refused
        make_private_dirs(self.dir)
        with open_private_append(path) as fh:
            fh.write(_dumps(doc) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def append_turn(self, line: dict[str, Any]) -> None:
        self._append(self.turns_path, line)

    def append_change(self, record: dict[str, Any]) -> None:
        self._append(self.changes_path, record)

    def append_reply(self, command: str, reply: str, applies_from_turn: int | None) -> dict[str, Any]:
        """Journal one reply alr composed. The caller holds ``locked()``.

        ``command`` must be an installed command (``kit.INSTALLED_COMMANDS``) with at most one lowercase
        verb word (anything else raises ``ValueError``); ``reply`` is cleaned
        (controls and line breaks other than ``\\n`` become ``?``) and cut to
        the size rule. The file name is fixed under this session's directory:
        no part of it comes from input, and a symlink there is refused."""
        if not isinstance(command, str) or _COMMAND.fullmatch(command) is None:
            raise ValueError("not an alr command")
        if not isinstance(reply, str):
            raise TypeError("a reply is text")
        text = _REPLY_UNSAFE.sub("?", reply)
        lines = text.split("\n")
        if len(lines) > REPLY_MAX_LINES:
            lines = lines[:REPLY_MAX_LINES] + ["…"]
        text = "\n".join(lines)
        if len(text) > REPLY_MAX_CHARS:
            text = text[:REPLY_MAX_CHARS] + "…"
        turn = applies_from_turn if (isinstance(applies_from_turn, int)
                                     and not isinstance(applies_from_turn, bool)) else None
        make_private_dirs(self.dir)
        size = self._size(self.replies_path)
        # A file grown past 4x the cap by something else is not read at all:
        # it is replaced below by an empty one.
        existing = self.replies() if size <= 4 * REPLIES_MAX_BYTES else []
        entry = {"schema": REPLIES_SCHEMA, "seq": 0, "at": now_iso(),
                 "session_id": self.session_id, "harness": self.harness,
                 "command": command, "applies_from_turn": turn, "reply": text}
        last = max((e["seq"] for e in existing if isinstance(e.get("seq"), int)), default=0)
        entry["seq"] = last + 1
        line = _dumps(entry) + "\n"
        if size + len(line.encode("utf-8")) > REPLIES_MAX_BYTES:
            self._trim_replies(existing)
        # O_NOFOLLOW, or on Windows a refusal of a link already there (paths.no_follow)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | no_follow(self.replies_path)
        fd = os.open(self.replies_path, flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        return entry

    @staticmethod
    def _size(path: Path) -> int:
        try:
            return path.lstat().st_size
        except FileNotFoundError:
            return 0

    def _trim_replies(self, existing: list[dict[str, Any]]) -> None:
        """Keep only the newest entries that fit in half the cap, atomically."""
        budget = REPLIES_MAX_BYTES // 2
        kept: list[str] = []
        used = 0
        for e in reversed(existing):
            row = _dumps(e) + "\n"
            used += len(row.encode("utf-8"))
            if used > budget:
                break
            kept.append(row)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix="replies.jsonl.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(reversed(kept)))
                fh.flush()
                os.fsync(fh.fileno())
            rc01a._sharing_retry(lambda: os.replace(tmp, self.replies_path))
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def replies(self) -> list[dict[str, Any]]:
        return self.replies_checked()[0]

    def replies_checked(self) -> tuple[list[dict[str, Any]], list[str]]:
        """The replies and the lines skipped (see ``read_jsonl_checked``)."""
        if self.replies_path.is_symlink():
            return [], []
        return read_jsonl_checked(self.replies_path)

    def turns_checked(self) -> tuple[list[dict[str, Any]], list[str]]:
        """The turn lines and the lines skipped, a line with a wrong-typed
        field among them (``turn_problem``)."""
        return read_jsonl_checked(self.turns_path, turn_problem)

    def changes_checked(self) -> tuple[list[dict[str, Any]], list[str]]:
        """The outbox entries and the lines skipped, an event without an
        integer ``seq`` among them (``change_problem``)."""
        return read_jsonl_checked(self.changes_path, change_problem)

    def turns(self) -> list[dict[str, Any]]:
        return self.turns_checked()[0]

    def classified_turns(self) -> list[tuple[str, dict[str, Any]]]:
        """Each usable turn journal line in order, with its kind (``classify_turn_line``)."""
        out: list[tuple[str, dict[str, Any]]] = []
        for line in self.turns():
            kind = classify_turn_line(line)[0]
            if kind is not None:
                out.append((kind, line))
        return out

    def turns_of(self, kind: str) -> list[dict[str, Any]]:
        """The usable turn journal lines of one kind (``TURN_LINE``, ``COMMAND_LINE`` or
        ``BINDING_LINE``), in order."""
        return [line for k, line in self.classified_turns() if k == kind]

    def changes(self) -> list[dict[str, Any]]:
        return self.changes_checked()[0]
