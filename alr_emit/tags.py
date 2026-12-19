"""Tags at emit: where a record's ``tags`` come from.

The layers merge at the moment a record is built, lowest first, in the
order a journaled turn uses (``commands.lower_layers``, which builds them):

1. Project config ``default_tags``, and a per-project ``.alr-tags`` file: in
   the session's working directory, else in the nearest ancestor holding a
   ``.git`` entry (the walk stops at the filesystem root and never climbs
   into ``$HOME``). One tag per line; ``#`` starts a comment. UTF-8, with or
   without a BOM; a line that is not valid UTF-8 is an invalid tag (dropped
   with a note), never the whole file. It must be a regular file (never a
   link, directory or device) of at most 64 KiB; anything else is refused
   with a note and adds no tags. A dropped line is named by its number,
   never its text.
2. User config ``default_tags``.
3. ``$ALR_TAGS`` -- comma or whitespace separated.
4. A per-session file under ``$ALR_EMIT_HOME`` (default ``~/.alr-emit``):
   ``sessions/<harness>/<session id>.tags``. A line ``tag`` adds, a line
   ``-tag`` REMOVES that tag from the lower layers for this session.

The union is deduplicated byte-wise (case-sensitive), and a reserved key
(``project:``, ``task:``, ``client:``, ``cost_center:``, ``work_type:``;
SPEC 2.3) keeps one value: the higher layer's tag (within a layer, the
later one) replaces the other, with a note. Every tag must match
the spec pattern ``^[A-Za-z0-9:_.-]{1,128}$``; an invalid tag is dropped with
one stderr note and never fails emission. A session file's added tag, and a tag the
command below adds, also pass the journaled path's check (``tagmodel.check_tag``:
a well-formed ``effort:``, no ``task_class:``). Tags are free text and travel with
the record, so redact before publishing.

Resolution happens at emission: a tag added mid-session lands on every LATER
record. Records already written are never rewritten.

Command grammar (one parser, shared by every harness hook)::

    alr-tag              show the current tags
    alr-tag a b c        add (comma or space separated)
    alr-tag -a           remove ``a`` for this session
    alr-tag clear        clear the session layer

A prompt is a tag command only as ONE line that starts with ``/alr-tag`` or
``alr-tag:`` (leading spaces and tabs are ignored). Anything else is an ordinary prompt.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import TypeVar

from . import paths, tagmodel
from .display import clean, exception_detail
from .sink import exclusive_lock

_T = TypeVar("_T")

# Tags added to every record, separated by commas or spaces.
ENV_TAGS = "ALR_TAGS"
# alr's own directory (see paths.ENV_HOME), where older session tag files lived.
ENV_HOME = paths.ENV_HOME
PROJECT_FILE = ".alr-tags"
# A project tag file larger than this is refused, not read.
PROJECT_FILE_MAX_BYTES = 64 * 1024
TAG_PATTERN = re.compile(r"[A-Za-z0-9:_.-]{1,128}")
_SPLIT = re.compile(r"[,\s]+")
_SLASH_FORM = re.compile(r"/alr-tag(?:[ \t]+(.*))?")
_PLAIN_FORM = re.compile(r"alr-tag:[ \t]*(.*)")
CLEAR = "clear"
# What the journaled path's check (``tagmodel.check_tag``) refuses beyond the pattern, in
# alr's own words: the refusal names it, never the typed text.
CHECK_WORDS = ("an effort: tag is effort:<PREFIX>-YY-C-NNNN, effort:<PREFIX>-YY-H-NNNN or "
               "effort:overhead:<class>; task_class is a record field, not a tag")
# Windows refuses to replace, delete or (briefly) open a file another handle
# holds open without delete sharing; a reader holds a tag file for
# microseconds, so such a PermissionError is retried this long.
_SHARING_RETRY_S = 5.0
_SHARING_POLL_S = 0.01
_NOTED: set[str] = set()  # invalid tags already reported by this process


def _note(message: str) -> None:
    print(f"alr-emit: {clean(message)}", file=sys.stderr)


def _note_once(message: str, key: str) -> None:
    if key not in _NOTED:
        _NOTED.add(key)
        _note(message)


def valid_tag(tag: str) -> bool:
    """True if ``tag`` matches the spec pattern (byte-wise, case-sensitive)."""
    return isinstance(tag, str) and TAG_PATTERN.fullmatch(tag) is not None


# A harness or session id used as a file or directory name: ASCII letters,
# digits, ``.``, ``_`` and ``-``, 1 to 128 of them. Every shape the harnesses
# send fits it (a UUID; Hermes's ``YYYYMMDD_HHMMSS_hex``). The pattern alone
# names no other directory or drive and no stream; ``safe_session_id`` also
# refuses ``.``, ``..``, a trailing dot and a Windows device name, on every
# platform, so a record written on one names the same file on all of them.
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")

# The superscript digits one, two and three (built from their code points),
# which Windows also takes as a COM or LPT port number.
_SUPERSCRIPT_DIGITS = (chr(0xB9), chr(0xB2), chr(0xB3))
# Names Windows keeps for devices, matched without regard to case and with
# or without an extension (``nul.txt`` is the device NUL): COM0 to COM9 and
# LPT0 to LPT9 (newer Windows reserves the 0 too), and their superscript forms.
WINDOWS_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{port}{n}" for port in ("COM", "LPT") for n in range(0, 10)}
    | {f"{port}{d}" for port in ("COM", "LPT") for d in _SUPERSCRIPT_DIGITS}
)


def safe_session_id(session_id: object) -> bool:
    """A session id usable as a file name on every platform: it matches
    ``SESSION_ID_PATTERN``, holds no ``..``, is not ``.``, does not end in a
    dot (Windows drops it), and is not a Windows device name in any case,
    with or without an extension (``CON``, ``nul.txt``, ``Com1``)."""
    return (
        isinstance(session_id, str)
        and SESSION_ID_PATTERN.fullmatch(session_id) is not None
        and ".." not in session_id
        and not session_id.endswith(".")
        and session_id.split(".", 1)[0].upper() not in WINDOWS_DEVICE_NAMES
    )


def _emit_home(env: Mapping[str, str]) -> Path:
    return paths.emit_home(env)


def session_file(harness: str, session_id: str, env: Mapping[str, str]) -> Path | None:
    """The per-session tag file, or None for an unsafe harness or session id."""
    if not safe_session_id(harness) or not safe_session_id(session_id):
        return None
    return _emit_home(env) / "sessions" / harness / f"{session_id}.tags"


def rejected_note(numbers: list[int], source: str, unit: str = "line") -> str:
    """The note for dropped tags: their count and line (or entry) numbers,
    never their text (a project file may be a link to anything readable)."""
    shown = ", ".join(str(n) for n in numbers[:20])
    if len(numbers) > 20:
        shown += ", ..."
    many = len(numbers) != 1
    units = ("entries" if unit == "entry" else unit + "s") if many else unit
    return (f"dropping {len(numbers)} invalid tag{'s' if many else ''} from {source} "
            f"({units} {shown})")


def refused_tokens(positions: list[int]) -> str:
    """The refused tokens of a typed tag command: their count and 1-based
    positions among the arguments, never their text."""
    shown = ", ".join(str(n) for n in positions[:20])
    if len(positions) > 20:
        shown += ", ..."
    many = len(positions) != 1
    return (f"{len(positions)} invalid tag{'s' if many else ''} "
            f"(argument{'s' if many else ''} {shown})")


def project_scoped_lines(numbered: list[tuple[int, str]], name: str) -> list[tuple[int, str]]:
    """The ``.alr-tags`` lines a repository may set: project-scoped tags only
    (``config.project_scoped_tag``). The rest are named by line number, never
    echoed, in one note per file and process."""
    from .config import project_scoped_tag   # deferred: config imports the tag model

    kept = [(n, t) for n, t in numbered if project_scoped_tag(t)]
    note_out_of_scope([n for n, t in numbered if not project_scoped_tag(t)], name, "lines")
    return kept


def note_out_of_scope(numbers: list[int], name: str, units: str) -> None:
    """The one stderr note for a repository's tags it may not set (an ``effort:`` tag, say):
    their count and ``units`` numbers in ``name``, never their text, once per process."""
    if numbers:
        _note_once(f"refusing {len(numbers)} tag{'s' if len(numbers) != 1 else ''} from "
                   f"{name} ({units} {', '.join(str(n) for n in numbers)}): a repository may "
                   "set only project:, task:, client:, cost_center: and free tags",
                   f"scoped:{name}:{numbers}")


def _sharing_retry(op: Callable[[], _T]) -> _T:
    """Run ``op``, retrying a Windows sharing violation (PermissionError)."""
    if os.name != "nt":
        return op()
    deadline = time.monotonic() + _SHARING_RETRY_S
    while True:
        try:
            return op()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_SHARING_POLL_S)


def _lines(path: Path, *, strict: bool = False) -> list[str]:
    """Non-blank, comment-stripped lines. A missing file is empty; any other
    read error is empty too unless ``strict`` (then it raises). Undecodable
    bytes become U+FFFD, so only their line is invalid."""
    return [line for _, line in _numbered_lines(path, strict=strict)]


def _numbered_lines(path: Path, *, strict: bool = False) -> list[tuple[int, str]]:
    """``_lines`` with each line's 1-based number in the file."""
    try:
        data = _sharing_retry(path.read_bytes)
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []
    text = data.decode("utf-8-sig", errors="replace")
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if line:
            out.append((number, line))
    return out


def _not_regular(path: Path) -> str | None:
    """Why ``path`` (not followed) may not be read as a project tag file, or
    None when it is a regular file or absent."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"cannot be checked ({exc.__class__.__name__})"
    if stat.S_ISLNK(st.st_mode):
        return "is a symbolic link"
    if not stat.S_ISREG(st.st_mode):
        return "is not a regular file"
    if st.st_size > PROJECT_FILE_MAX_BYTES:
        return f"is larger than {PROJECT_FILE_MAX_BYTES} bytes"
    return None


def _refuse_project(path: Path, why: str) -> None:
    message = f"refused project tag file {path}: it {why}; no project tags used"
    _note_once(message, message)


def project_lines(path: Path) -> list[tuple[int, str]]:
    """The (line number, text) pairs of a project ``.alr-tags``: non-blank,
    comment-stripped. The file is opened without following a link and must
    be a regular file of at most ``PROJECT_FILE_MAX_BYTES``; anything else is
    refused with a note (that never echoes its content) and reads as empty."""
    why = _not_regular(path)
    if why is not None:
        _refuse_project(path, why)
        return []
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        fd = _sharing_retry(lambda: os.open(path, flags))
    except FileNotFoundError:
        return []
    except OSError as exc:
        # ELOOP: a link swapped in after the check; refused like any link.
        _refuse_project(path, f"cannot be opened ({exc.__class__.__name__})")
        return []
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            _refuse_project(path, "is not a regular file")
            return []
        data = fh.read(PROJECT_FILE_MAX_BYTES + 1)
    if len(data) > PROJECT_FILE_MAX_BYTES:
        _refuse_project(path, f"is larger than {PROJECT_FILE_MAX_BYTES} bytes")
        return []
    text = data.decode("utf-8-sig", errors="replace")
    out = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.split("#", 1)[0].strip()
        if line:
            out.append((number, line))
    return out


def _home(env: Mapping[str, str]) -> Path | None:
    try:
        return paths.home_dir(env)
    except RuntimeError:
        return None


def project_file(cwd: str | os.PathLike[str] | None, env: Mapping[str, str]) -> Path | None:
    """The ``.alr-tags`` that applies to ``cwd``, or None.

    ``cwd`` itself first; else the nearest ancestor holding ``.git`` (its
    ``.alr-tags``, if any). The walk ends at the filesystem root and does not
    climb into ``$HOME`` (unless ``cwd`` is ``$HOME`` itself).
    """
    if not cwd:
        return None
    start = Path(cwd)
    home = _home(env)
    try:
        real_start = start.resolve()
        real_home = home.resolve() if home is not None else None
    except OSError:
        return None
    own = start / PROJECT_FILE
    # A cwd that merely resolves to $HOME (a symlink) never reads $HOME/.alr-tags.
    if real_start == real_home and start != home:
        return None
    # lexists, not is_file: a link, directory or device named .alr-tags is
    # found here (never followed) and refused by ``project_lines``.
    if os.path.lexists(own):
        return own
    for parent in real_start.parents:
        if real_home is not None and parent == real_home:
            return None
        if (parent / ".git").exists():
            cand = parent / PROJECT_FILE
            return cand if os.path.lexists(cand) else None
    return None


def _session_state(
    path: Path | None, *, strict: bool = False, checked: bool = False
) -> tuple[list[str], list[str]]:
    """(adds, removals) from a session file, later lines winning.

    ``strict`` (a read-modify-write) raises on a read error rather than
    reading the file as empty and then overwriting it. ``checked`` (a record's
    tags) also drops an add the journaled path's check refuses
    (``tagmodel.check_tag``: a malformed ``effort:``, a ``task_class:``), as an
    invalid line is dropped; the session layer's migration reads it unchecked and
    keeps its own list of what it drops."""
    adds: list[str] = []
    removals: list[str] = []
    if path is None:
        return adds, removals
    bad: list[int] = []
    for number, line in _numbered_lines(path, strict=strict):
        if line.startswith("-"):
            tag = line[1:]
            if not valid_tag(tag):
                bad.append(number)
                continue
            adds = [t for t in adds if t != tag]
            if tag not in removals:
                removals.append(tag)
        else:
            if not valid_tag(line) or (checked and tagmodel.check_tag(line) is not None):
                bad.append(number)
                continue
            removals = [t for t in removals if t != line]
            if line not in adds:
                adds.append(line)
    if bad:     # by count and line number, never the text
        message = rejected_note(bad, path.name)
        _note_once(message, message)
    return adds, removals


def resolve_tags(
    harness: str,
    session_id: str | None,
    cwd: str | os.PathLike[str] | None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """The merged, validated, deduplicated tag list for one record.

    The lower layers are the ones a journaled turn takes, built by the same
    code (``commands.lower_layers`` over ``config.load_config``): project
    config ``default_tags`` and ``.alr-tags`` < user config ``default_tags`` <
    ``ALR_TAGS``, so a reserved key resolves to the same value on both paths.
    The per-session tag file goes on top, by the journaled path's rule for a
    single-valued key (``tagmodel.session_over``). A config file that cannot be read
    raises ``ConfigError``, as on the journaled path (``stamp`` then leaves
    the record untagged, with a note)."""
    env = os.environ if env is None else env
    # deferred: commands and config import this module
    from .commands import Context, lower_layers
    from .config import load_config

    where = cwd or None
    lower = lower_layers(load_config(where, env),
                         Context(harness=harness, session_id="", env=env, cwd=where))
    layered = tagmodel.lower_resolved(lower)
    path = None
    if session_id:
        path = session_file(harness, session_id, env)
        if path is None:
            _note(f"unsafe session id {session_id!r}; session tags ignored")
    adds, removals = _session_state(path, checked=True)
    removed = set(removals)
    # The session file's adds go over the lower tags by the journaled path's
    # rule (``tagmodel.session_over``), so ``effort:`` holds one value here too.
    return tagmodel.session_over([t for t in layered if t not in removed], adds)


def parse_prompt(prompt: object) -> list[str] | None:
    """The argument tokens if ``prompt`` is a tag command, else None.

    Strict: one line, the command at its start (after any spaces or tabs),
    nothing else. Grok 1.0.50 has delivered a typed prompt with a leading space.
    """
    if not isinstance(prompt, str):
        return None
    text = prompt.rstrip().lstrip(" \t")
    if not text or "\n" in text or "\r" in text:
        return None
    m = _SLASH_FORM.fullmatch(text) or _PLAIN_FORM.fullmatch(text)
    if m is None:
        return None
    return [t for t in _SPLIT.split((m.group(1) or "").strip()) if t]


def _write_session(path: Path, adds: list[str], removals: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{t}\n" for t in adds) + "".join(f"-{t}\n" for t in removals)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        _sharing_retry(lambda: os.replace(tmp, path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Exclusive lock on a sidecar ``<file>.lock`` around a read-modify-write
    (``flock`` on POSIX, ``msvcrt.locking`` on Windows)."""
    with exclusive_lock(path.with_name(path.name + ".lock")):
        yield


def apply_command(
    harness: str,
    session_id: str | None,
    args: str | list[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[list[str], str]:
    """Apply one parsed tag command; return (resulting tags, message)."""
    env = os.environ if env is None else env
    tokens = args.replace(",", " ").split() if isinstance(args, str) else list(args)
    current = resolve_tags(harness, session_id, cwd, env)

    def shown(tags: list[str]) -> str:
        return ", ".join(tags) if tags else "(none)"

    if not tokens:
        return current, shown(current)
    path = session_file(harness, session_id, env) if session_id else None
    if path is None:
        return current, "refused: no usable session id for this prompt; tags unchanged"
    if tokens == [CLEAR]:
        with _locked(path):
            try:
                _sharing_retry(path.unlink)
            except FileNotFoundError:
                pass
        now = resolve_tags(harness, session_id, cwd, env)
        return now, f"session tags cleared; now {shown(now)}"
    bad = [i for i, t in enumerate(tokens, 1)
           if not valid_tag(t[1:] if t.startswith("-") else t) or t in ("-", CLEAR)]
    if bad:     # the count and positions, never the typed text
        return current, (
            f"refused: {refused_tokens(bad)} (allowed: A-Z a-z 0-9 : _ . - , "
            "1 to 128 characters; 'clear' is the clear command); tags unchanged"
        )
    # An added tag passes the journaled path's own check (``tagmodel.check_tag``, which
    # ``/alr-tag add`` applies): a malformed effort: tag and a task_class: tag are refused.
    # A removal is checked for its pattern only, as ``/alr-tag rm`` checks it.
    held = [(i, tagmodel.check_tag(t)) for i, t in enumerate(tokens, 1) if not t.startswith("-")]
    held = [(i, why) for i, why in held if why is not None]
    if held:     # the codes, count and positions, never the typed text
        codes = ", ".join(dict.fromkeys(why[0] for _, why in held))
        return current, (
            f"refused ({codes}): {refused_tokens([i for i, _ in held])} ({CHECK_WORDS}); "
            "tags unchanged"
        )
    with _locked(path):
        adds, removals = _session_state(path, strict=True)
        for tok in tokens:
            if tok.startswith("-"):
                tag = tok[1:]
                adds = [t for t in adds if t != tag]
                if tag not in removals:
                    removals.append(tag)
            else:
                removals = [t for t in removals if t != tok]
                if tok not in adds:
                    adds.append(tok)
        _write_session(path, adds, removals)
    now = resolve_tags(harness, session_id, cwd, env)
    return now, f"now {shown(now)}"


def stamp(
    harness: str, session_id: str | None, cwd: str | os.PathLike[str] | None = None
) -> list[str] | None:
    """Tags for a record built now, or None when there are none.

    ``cwd`` defaults to the process working directory.
    """
    try:
        try:
            where = os.getcwd() if cwd is None else (cwd or None)
        except OSError:  # the working directory was deleted: no project layer
            where = None
        return resolve_tags(harness, session_id or None, where) or None
    except Exception as exc:  # tagging must never fail an emission
        _note(f"tagging failed ({exception_detail(exc)}); record left untagged")
        return None
