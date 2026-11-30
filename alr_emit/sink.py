"""Append-only JSONL sink for OpenALR records and amendment events.

A sink is anything callable with a dict — ``JsonlSink`` is the built-in
file transport; later transports (HTTP, queue, …) slot in by satisfying
the same one-method protocol, so adapters never need to change.

Path resolution order for the built-in sink:

1. explicit ``path`` argument
2. ``ALR_EMIT_SINK`` environment variable
3. ``<log_dir>/records.jsonl`` when the rc-0.1b config (``alr_emit.config``:
   the user TOML or ``ALR_LOG_DIR``) sets ``log_dir``; a project file never
   does (its ``log_dir`` is refused, and ``alr check`` lists it)
4. ``~/.alr-emit/records.jsonl`` (``log_dir``'s default)

The emitters, the viewer and ``/alr-turns`` all resolve through
``resolve_sink_path``, so they agree on one file.

Concurrency: writes are whole-line appends in append mode, each one
under the sink's lock (below), so every writer of the file, whichever
harness, takes turns with ``alr uninstall --purge``'s rewrite. An emitter
that reads the sink back to chain its re-emits (``lineage``) must hold
``JsonlSink.locked()`` across that read and its appends: an exclusive
lock on a sidecar file ``<sink>.lock``, named from the sink's real path so a
symlink and its target share it (``flock`` on POSIX, a
``msvcrt.locking`` byte-range lock on Windows), so concurrent emits
into one sink take turns and each one sees the records written before
it. ``locked(timeout=...)`` bounds the wait and raises
``SinkLockTimeout`` instead of entering the block.

Where the platform has neither (``LOCK_AVAILABLE`` is False),
``locked()`` is a no-op, and so is any writer that skips it or that
writes to a different sink. Two such emits for one request that read
the sink at the same time both write the same ``attempt``:

- if a previous record exists, both supersede it — a fork, which
  consumers resolve to the later-emitted record (SPEC §4.1), so the
  work is counted once;
- if NONE exists (a first emit), neither names the other, so under the
  spec they are distinct work and the request is counted TWICE.

Without the lock, point concurrent writers at separate files and merge
downstream (records are append-only, so merging is a concatenation).
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

from . import atomicfile, paths
from .display import clean, exception_detail
from .jsonl import read_lines

try:  # POSIX advisory locks; absent on Windows
    import fcntl
except ImportError:  # pragma: no cover - exercised only off POSIX
    fcntl = None  # type: ignore[assignment]

try:  # Windows byte-range locks; absent on POSIX
    import msvcrt
except ImportError:  # pragma: no cover - exercised only on POSIX
    msvcrt = None  # type: ignore[assignment]

# The record file the emitters append to (a path), above log_dir and the default.
ENV_SINK = "ALR_EMIT_SINK"
LOCK_SUFFIX = ".lock"
LOCK_AVAILABLE = fcntl is not None or msvcrt is not None
LOCK_POLL_S = 0.05

_default_sink: Path | None = None


def default_sink() -> Path:
    """The record file when nothing names one: ``~/.alr-emit/records.jsonl``.
    Resolved the first time it is needed and kept, never at import, so the
    package imports where no home can be found (Windows with USERPROFILE unset).
    ``DEFAULT_SINK`` is this path."""
    global _default_sink
    if _default_sink is None:
        _default_sink = paths.home_dir() / paths.DEFAULT_DIRNAME / "records.jsonl"
    return _default_sink


def __getattr__(name: str):
    """``DEFAULT_SINK``, resolved lazily (``default_sink``)."""
    if name == "DEFAULT_SINK":
        return default_sink()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class SinkLockTimeout(TimeoutError):
    """``JsonlSink.locked(timeout=...)`` could not take the lock in time.
    ``path`` is the lock file, the part of it an operator note shows."""

    def __init__(self, message: str, path: Any = None) -> None:
        super().__init__(message)
        self.path = path


# msvcrt.locking refuses a held region with EACCES or EDEADLOCK (36).
_WIN_BUSY = {errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


def _try_lock(fh: Any) -> bool:
    """One non-blocking attempt at the exclusive lock; True if taken."""
    if fcntl is not None:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    # Lock byte 0 of the sidecar from THIS handle: Windows byte-range locks
    # belong to the handle, so a second handle (another process, or another
    # thread of this one) is refused until it is unlocked.
    os.lseek(fh.fileno(), 0, os.SEEK_SET)
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno in _WIN_BUSY:
            return False
        raise
    return True


def _unlock(fh: Any) -> None:
    if fcntl is not None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return
    os.lseek(fh.fileno(), 0, os.SEEK_SET)
    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


# The locks this process holds, by the lock file's real path: the holding
# thread and how deep it has nested. A thread that already holds a lock
# enters it again at once (an emitter holding ``locked()`` around its
# appends, each append taking the lock too); a second handle would wait
# on itself forever. Another thread still waits on the OS lock.
_HELD: dict[str, list[int]] = {}
_HELD_GUARD = threading.Lock()


def _forget_held_in_child() -> None:
    """A forked child holds no lock its parent held: forget them all.

    The OS lock stays with the parent's open file; the inherited table
    would let the child's copy of the holding thread walk in unlocked.
    The guard is replaced too, since another parent thread may have held
    it at the moment of the fork.
    """
    global _HELD_GUARD
    _HELD.clear()
    _HELD_GUARD = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_held_in_child)


def refuse_dangling_link(record_file: str | os.PathLike[str]) -> None:
    """Refuse a DANGLING link at the record path, whatever the state of the
    directory it names: following it would create the record file and its
    lock (and any missing directories) wherever the link points. A link to
    a LIVE record file is followed as before.

    The one check every write path makes before it takes the sink's lock or
    makes a directory: ``JsonlSink.locked()`` and ``JsonlSink.append_line``
    both call it, so a writer that locks first is refused just the same."""
    if os.path.islink(record_file) and not os.path.exists(record_file):
        raise atomicfile.DanglingLink(
            errno.ENOENT, "refused: a symbolic link to a missing record file", str(record_file))


def sink_lock_path(record_file: str | os.PathLike[str]) -> Path:
    """The sink lock for the record file ``record_file``: ``<real path>.lock``.

    Named from the record file's REAL path, so every configured path that
    reaches one store (a symlink and its target, ``ALR_EMIT_SINK``, a hook's
    ``--sink``, a user ``log_dir``) takes ONE lock file, beside the file
    that really holds the records. A store that does not exist yet resolves
    through its existing parent directories, the rest of the path as given;
    a dangling symlink resolves to the target it names, though a writer
    never takes that lock: ``JsonlSink`` refuses a dangling link before it
    locks or appends (``refuse_dangling_link``), and creates nothing there.
    """
    real = Path(os.path.realpath(record_file))
    return real.with_name(real.name + LOCK_SUFFIX)


def _held_key(lock_path: Path) -> str:
    return os.path.normcase(os.path.realpath(lock_path))


def _is_current(fh: Any, lock_path: Path) -> bool:
    """True when the locked handle is still the file at ``lock_path``.

    A purge that leaves no records removes the lock file while it holds
    it; a writer that was waiting on that file then holds a lock nobody
    else will take, so it must open the new file and lock that instead.
    """
    try:
        now = os.stat(lock_path)
    except FileNotFoundError:
        return False
    held = os.fstat(fh.fileno())
    return (now.st_dev, now.st_ino) == (held.st_dev, held.st_ino)


@contextlib.contextmanager
def exclusive_lock(lock_path: Path, timeout: float | None = None) -> Iterator[None]:
    """Hold an exclusive lock on the file ``lock_path`` for the block.

    With ``timeout`` None it waits until the lock is free; otherwise it
    retries a non-blocking attempt until ``timeout`` seconds have passed
    (``0`` is exactly one attempt), then raises ``SinkLockTimeout``
    WITHOUT running the block. A no-op where ``LOCK_AVAILABLE`` is False.
    Reentrant within one thread (``_HELD``); a lock file removed while
    this call waited for it is opened and locked again.
    """
    if not LOCK_AVAILABLE:
        yield
        return
    key = _held_key(lock_path)
    me = threading.get_ident()
    with _HELD_GUARD:
        held = _HELD.get(key)
        if held is not None and held[0] == me:
            held[1] += 1
            nested = True
        else:
            nested = False
    if nested:
        try:
            yield
        finally:
            with _HELD_GUARD:
                _HELD[key][1] -= 1
        return
    paths.make_private_dirs(lock_path.parent)  # new directories 0700
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        fh = lock_path.open("a", encoding="utf-8")
        try:
            _acquire(fh, lock_path, timeout, deadline)
        except BaseException:
            fh.close()
            raise
        if _is_current(fh, lock_path):
            break
        _unlock(fh)
        fh.close()
    with fh:
        with _HELD_GUARD:
            _HELD[key] = [me, 1]
        try:
            yield
        finally:
            with _HELD_GUARD:
                _HELD.pop(key, None)
            _unlock(fh)


def _acquire(fh: Any, lock_path: Path, timeout: float | None, deadline: float | None) -> None:
    """Take the lock on ``fh``: wait, or retry until ``deadline`` then raise."""
    if timeout is None and fcntl is not None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return
    while not _try_lock(fh):
        if deadline is None:
            time.sleep(LOCK_POLL_S)
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SinkLockTimeout(f"sink lock busy ({clean(lock_path)}) after {timeout:g}s",
                                  lock_path)
        time.sleep(min(LOCK_POLL_S, remaining))


class Sink(Protocol):
    """Anything that accepts one OpenALR document dict per call.

    A plain function is a valid sink. Reading back what a sink holds (the
    ``lineage`` index ``JsonlSink`` offers) is NOT part of the protocol;
    an adapter that needs it takes a ``JsonlSink``.
    """

    def __call__(self, document: dict[str, Any]) -> None: ...


_older_layout_noted = False


def _note_older_layout() -> None:
    """One stderr line per process when ``ALR_EMIT_HOME`` is set and an older
    layout sits outside it (see ``paths.older_layout``)."""
    global _older_layout_noted
    if _older_layout_noted:
        return
    found = paths.older_layout()
    if found:
        _older_layout_noted = True
        print("alr-emit: ALR_EMIT_HOME is set, and files from an older layout are outside it "
              f"({', '.join(clean(p) for p in found)}); alr now reads and writes records, session "
              "state, kit state and price books under ALR_EMIT_HOME and does not read those. "
              "Move them there, or unset ALR_EMIT_HOME.", file=sys.stderr)


_SESSION_NOTED: set[str] = set()


def note_once_per_session(message: str, key: str) -> None:
    """Write ``message`` on stderr once per harness session, never per turn.

    A hook is a child of its harness's process, so the session is named by
    the parent process; an in-process emitter (Hermes) is that process, so
    once per process holds too. The fact that the line was written is kept
    as an empty file under the state directory (``notes/``); when it cannot
    be kept the line is written (said again, never lost)."""
    ident = hashlib.sha256(f"{os.getppid()}\0{key}".encode("utf-8", "surrogatepass")
                           ).hexdigest()[:32]
    if ident in _SESSION_NOTED:
        return
    _SESSION_NOTED.add(ident)
    try:
        directory = paths.state_root() / "notes"
        paths.make_private_dirs(directory)
        marker = directory / ident
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | paths.no_follow(marker),
                     paths.PRIVATE_FILE_MODE)
        os.close(fd)
    except FileExistsError:
        return
    except OSError:
        pass
    print(clean(message), file=sys.stderr)


def _note_project_file(cfg: Any) -> None:
    """The emitters' one line per session about a project file that was not
    applied (untrusted, changed since trusted, or unreadable). Never a
    prompt, never a read of stdin, never a block of the turn."""
    from alr_emit import config

    path = cfg.project_path
    if path is None:
        return
    root = clean(str(path.parent.parent))
    # A file that cannot be read is named so whatever its trust state (as alr
    # check names it): trusting it would not make it apply.
    if isinstance(cfg.project_error, config.ProjectOutsideError):
        note_once_per_session(f"alr-emit: project config {clean(str(path))} resolves outside "
                              "the repository; its settings ignored", f"outside:{path}")
    elif cfg.project_error is not None:
        note_once_per_session(f"alr-emit: project config unreadable "
                              f"({exception_detail(cfg.project_error)}); its settings ignored",
                              f"unreadable:{path}")
    elif cfg.project_trust in (config.TRUST_UNTRUSTED, config.TRUST_CHANGED):
        note_once_per_session("alr-emit: untrusted project settings ignored; run alr trust "
                              f"{root}", f"untrusted:{path}:{cfg.project_sha256}")
    else:
        summary = config.project_refusal_line(cfg)
        if summary is not None:
            note_once_per_session("alr-emit: " + clean(summary),
                                  f"refused:{path}:{cfg.project_sha256}")
        # A project file that routes the records says so on the first turn of
        # each session (every harness resolves its record file here), once.
        notice = config.routing_notice(cfg)
        if notice is not None:
            note_once_per_session(notice, f"route:{path}:{cfg.project_sha256}:{notice}")


def resolve_sink_path(path: str | os.PathLike[str] | None = None, *,
                      cwd: str | os.PathLike[str] | None = None) -> Path:
    """Resolve the sink file path: arg > $ALR_EMIT_SINK > configured
    ``log_dir`` > default. ``cwd`` (default: the process's) starts the
    project-config walk. A config that cannot be read falls back to the
    default with one stderr line: resolving a sink never fails an emit."""
    if path is not None:
        return Path(path)
    env = os.environ.get(ENV_SINK)
    if env:
        return Path(env)
    from alr_emit import config  # deferred: config never imports the sink

    try:
        if cwd is None:
            try:
                cwd = os.getcwd()
            except OSError:  # the working directory was deleted: no project layer
                cwd = None
        cfg = config.load_config(cwd)
    except (config.ConfigError, OSError) as exc:
        fallback = paths.default_records_path() if paths.emit_home_override() else default_sink()
        _note_older_layout()
        print(f"alr-emit: config unreadable ({exception_detail(exc)}); using "
              f"{clean(str(fallback))}", file=sys.stderr)
        return fallback
    _note_project_file(cfg)
    refused = [src for key, _value, src in cfg.refused if key == "task_class"]
    if refused:
        # One cleaned line naming where the attempt came from, never the value;
        # the record file is the configured one all the same.
        print(f"alr-emit: task_class from {clean(', '.join(refused))} refused "
              f"({clean(config.refusal_reason('task_class'))}); using "
              f"{clean(repr(cfg.values['task_class']))} ({clean(cfg.sources['task_class'])})",
              file=sys.stderr)
    if cfg.sources["log_dir"] == "default":
        _note_older_layout()
        return paths.default_records_path() if paths.emit_home_override() else default_sink()
    return config.record_file(cfg)


class JsonlSink:
    """Append one JSON document per line to a JSONL file."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = resolve_sink_path(path)
        from alr_emit import config   # deferred: config never imports the sink

        # The mode a NEW record file is made with (record_file_mode, user config only).
        self.file_mode = config.user_record_file_mode()

    @property
    def lock_path(self) -> Path:
        """The sidecar file ``locked()`` locks: ``<sink>.lock``, named from
        the record file's real path (``sink_lock_path``)."""
        return sink_lock_path(self.path)

    @contextlib.contextmanager
    def locked(self, timeout: float | None = None) -> Iterator[None]:
        """Hold an exclusive lock on ``<sink>.lock`` for the block.

        Wrap a ``lineage`` read and the appends that depend on it, so
        concurrent emitters take turns. With ``timeout`` None it waits
        until the lock is free; otherwise it retries a non-blocking
        attempt until ``timeout`` seconds have passed, then raises
        ``SinkLockTimeout`` WITHOUT running the block. A no-op where no
        lock is available (``LOCK_AVAILABLE``). A record path that is a
        dangling link is refused first (``refuse_dangling_link``), so the
        lock file and its directories are never made where it points.
        """
        refuse_dangling_link(self.path)
        with exclusive_lock(self.lock_path, timeout):
            yield

    def lineage(self, harness: str | None = None) -> dict[str, tuple[int, str]]:
        """Index the ``alr/0.1`` records already in this sink.

        Returns ``{request_id: (next_attempt, last_alr_id)}`` over the
        records (optionally only those with this ``harness``), in file
        order. ``next_attempt`` is one past the highest ordinal seen
        (the record count, or a larger ``attempt`` value). A missing
        file is an empty index; unreadable lines are skipped.
        """
        index: dict[str, tuple[int, str]] = {}
        for doc in self._records(harness):
            request_id, alr_id = doc["request_id"], doc["alr_id"]
            seen, _ = index.get(request_id, (1, ""))
            attempt = doc.get("attempt")
            if not isinstance(attempt, int) or isinstance(attempt, bool):
                attempt = seen
            index[request_id] = (max(seen, attempt) + 1, alr_id)
        return index

    def last_records(self, harness: str | None = None, *,
                     strict: bool = False) -> dict[str, dict[str, Any]]:
        """The last ``alr/0.1`` record per ``request_id`` in this sink, in file order.

        Same filtering as ``lineage``. An adapter uses it to skip a
        re-emit that would restate its last record unchanged. A missing file
        is an empty sink; with ``strict`` any other failure to open it raises
        (a caller deciding from the records must not take "unreadable" for "empty").
        """
        return {doc["request_id"]: doc for doc in self._records(harness, strict=strict)}

    def _records(self, harness: str | None, *, strict: bool = False) -> list[dict[str, Any]]:
        """The sink's ``alr/0.1`` records with a string ``request_id`` and ``alr_id``."""
        records: list[dict[str, Any]] = []
        try:
            for _, doc, _ in read_lines(self.path):
                if doc is None or doc.get("alr_schema") != "alr/0.1":
                    continue
                if harness is not None and doc.get("harness") != harness:
                    continue
                if not isinstance(doc.get("request_id"), str) or not isinstance(
                    doc.get("alr_id"), str
                ):
                    continue
                records.append(doc)
        except FileNotFoundError:
            return records
        except OSError:
            if strict:
                raise
            return records
        return records

    def __call__(self, document: dict[str, Any]) -> None:
        """Append ``document`` as one line, under the sink's lock.

        Every append takes the lock (at once when this thread already
        holds ``locked()``), so a purge rewriting the file under it never
        loses a line appended meanwhile: the append waits, then opens the
        file the purge left.
        """
        self.append_line(json.dumps(document, ensure_ascii=False, separators=(",", ":")))

    def append_line(self, line: str) -> None:
        """Append one already-serialized JSON document as one line, under the lock.

        The same whole-line append as ``__call__``, for a writer that
        serializes its document itself (the plan writer keeps its figures
        as exact decimals). ``line`` must hold no line break.
        """
        self.append_lines([line])

    def append_lines(self, lines: list[str]) -> None:
        """Append several already-serialized JSON documents, one per line, in ONE
        write under the lock (``alr tag --move`` writes a turn's pair of lines and every
        turn's pairs together, so a reader never sees half a move). No line may hold
        a line break; an empty list writes nothing."""
        if not lines:
            return
        if any("\n" in line or "\r" in line for line in lines):
            raise ValueError("a sink line holds no line break")
        # Checked before the lock, whose file would be made beside the target.
        refuse_dangling_link(self.path)
        mode = getattr(self, "file_mode", paths.PRIVATE_FILE_MODE)
        if mode & 0o040:
            # A group-readable record file: its NEW directories are 0750, made
            # here before the lock file would make them 0700.
            paths.make_private_dirs(Path(os.path.realpath(self.path)).parent,
                                    paths.GROUP_READ_DIR_MODE)
        with self.locked():
            # A configured link reaches its real file (the store the lock is
            # named from, ``sink_lock_path``); that file is opened without
            # following a link swapped in since, and a NEW one has record_file_mode
            # (0600 by default). An existing file keeps its mode. Checked again
            # under the lock: a purge may have removed the target meanwhile.
            refuse_dangling_link(self.path)
            real = Path(os.path.realpath(self.path))
            with paths.open_private_append(real, mode) as fh:
                fh.write("".join(line + "\n" for line in lines))
