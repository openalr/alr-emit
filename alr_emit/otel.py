"""Measured per-turn cost for Claude Code, from its OpenTelemetry events.

Claude Code writes the cost of a turn nowhere in its transcript (the session
total appears only at exit). It does export one ``claude_code.api_request``
log event per model call, carrying ``prompt.id`` (the id the hooks call
``prompt_id`` and the transcript calls ``promptId``), ``cost_usd`` and
``query_source`` (the main thread, a session-title call, a prompt
suggestion, a subagent, ...). The join is ASSUMED, not proven: the
telemetry ``prompt.id`` is taken to equal the hooks' ``prompt_id``, and
the emitter detects (and records) a ``prompt.id`` that matches no prompt
of the session. A turn's cost is the sum of ``cost_usd`` over
the events that share its ``prompt.id``; background calls are part of the sum
and are labelled by ``query_source``.

Design: a loopback OTLP/HTTP-JSON sink, ``alr otel-sink``. A hook cannot read
the telemetry at hook time (Claude Code exports it to an endpoint, there is no
file exporter), so something has to listen. The sink stores the events it
receives in a per-session spool under the emitters' state directory; the
``Stop`` hook reads the spool. It binds the loopback interface only, serves
only requests that carry this install's random token (``sink_token``), accepts
only OTLP/HTTP with JSON bodies and keeps only the fields below, never a prompt
or a response. Point Claude Code at it with::

    CLAUDE_CODE_ENABLE_TELEMETRY=1
    OTEL_LOGS_EXPORTER=otlp
    OTEL_EXPORTER_OTLP_LOGS_PROTOCOL=http/json
    OTEL_EXPORTER_OTLP_LOGS_ENDPOINT=<the address alr otel-sink prints, with the
                                      text of its token file in place of <token>>

``alr otel-env`` writes exactly these lines, the token included, to a 0600
file to source (``telemetry_settings``, ``write_settings``), so nobody copies
the secret address by hand.

Without telemetry the emitter falls back to allocating the session cost over
the turns (``cost_allocation: "price-weighted"``, or ``"token-weighted"`` when a turn
has no price).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import math
import os
import secrets
import socketserver
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import atomicfile
from .display import clean
from .paths import state_root, state_root_named_from
from .sink import exclusive_lock

EVENT_NAMES = ("claude_code.api_request", "api_request")
DEFAULT_PORT = 4318
MAX_BODY = 4 * 1024 * 1024
UNLABELLED = "unknown"
# Bounds on the sink: a client gets READ_TIMEOUT_S to send its request (each
# read, and the whole body); at most MAX_CONNECTIONS are served at once, a
# connection past that is closed unanswered; a session's spool file holds at
# most MAX_SPOOL_BYTES and the spool directory MAX_SPOOL_TOTAL_BYTES. Rows past
# a cap are dropped and the session's problem file says so (``Spool.problem``).
READ_TIMEOUT_S = 10.0
MAX_CONNECTIONS = 8
MAX_SPOOL_BYTES = 16 * 1024 * 1024
MAX_SPOOL_TOTAL_BYTES = 256 * 1024 * 1024
PROBLEM_SPOOL_FULL = "spool_full"
TOKEN_FILE = "sink.token"
# A spool file's name is the session id made safe; a longer id is cut to this
# many characters and a short hash of the whole id is added (``spool_name``).
SPOOL_ID_MAX = 128


def private_dir(path: Path) -> None:
    """Create ``path`` (and parents) and make the directory itself 0700 on POSIX."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def private_file(path: Path, mode: str = "a"):
    """Open ``path`` for text writing, creating it 0600 (never widening an existing one)."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if mode == "a" else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, mode, encoding="utf-8", newline="\n")


def _read_token(path: Path) -> str:
    """The token file's text, stripped. A file that is not UTF-8 is refused by
    its name and that reason only: the decoder's own message names a byte of
    the secret file and where it sits."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError(f"the sink token file {path} is not UTF-8 text; delete it and "
                         "start the sink again (it makes a new token)") from None


def token_path(env: Mapping[str, str] | None = None) -> Path:
    """Where the sink keeps its token: ``<state>/otel/sink.token``."""
    env = os.environ if env is None else env
    return state_root(env) / "otel" / TOKEN_FILE


def sink_token(env: Mapping[str, str] | None = None, *, create: bool = True) -> str | None:
    """This install's random sink token, ``<state>/otel/sink.token`` (mode 0600).

    Created on first use and kept, so the endpoint a harness was given keeps
    working across sink restarts. The sink serves only requests that carry it
    (``make_server``): another local user cannot read it, so cannot post rows.
    The file is created 0600 from the start (``O_EXCL``), never chmod after,
    and alr never prints the token: ``alr otel-sink`` names this file instead.
    """
    path = token_path(env)
    try:
        token = _read_token(path)
        if token:
            return token
    except OSError:
        pass
    if not create:
        return None
    private_dir(path.parent)
    token = secrets.token_urlsafe(24)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process made it first: use that one
        return _read_token(path) or None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    return token


# A sink ``alr otel start`` runs keeps its pid file beside the token (it creates the
# file, holds an exclusive lock on it while it runs and removes it on a clean exit:
# the lock, never the pid, says whether it is alive) and writes to its log there.
PID_FILE = "sink.pid"
LOG_FILE = "sink.log"
MAX_PID_FILE = 4096
# The CHECK LOCK: every alr command that tries the pid file's lock (status, stop,
# start, a sink replacing a stale file) first takes an exclusive lock on this file
# beside it (``<pid file>.check``, made 0600, never removed) and holds it for the
# whole check or removal. So while a checker holds it, a pid-file lock it cannot
# take is held by a SINK, never by another checker. A running sink never holds it.
# A checker waits up to CHECK_WAIT_S for it, trying every CHECK_POLL_S (msvcrt has
# no blocking lock with a timeout), then refuses (``CheckBusy``).
CHECK_SUFFIX = ".check"
CHECK_WAIT_S = 5.0
CHECK_POLL_S = 0.01
# The pid file's key for the sink's own start stamp (``otel_ctl.process_start``
# of itself, when this OS gives one): ``alr otel stop`` compares it with the
# process it is about to end, so a pid reused by another process is never ended.
START_KEY = "start"


class SinkAlreadyRunning(ValueError):
    """Another sink holds the pid file's lock."""


def pid_path(env: Mapping[str, str] | None = None) -> Path:
    """``<state>/otel/sink.pid``."""
    return token_path(env).parent / PID_FILE


def log_path(env: Mapping[str, str] | None = None) -> Path:
    """``<state>/otel/sink.log``: the background sink's standard output and error."""
    return token_path(env).parent / LOG_FILE


def _same_file(path: Path, fd: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    here = os.fstat(fd)
    return (st.st_dev, st.st_ino) == (here.st_dev, here.st_ino)


def _open_pid_file(path: Path) -> int | None:
    """``path`` opened read-only, never through a link and never blocking on a FIFO;
    None when there is none. Anything but a regular file of this user's raises
    ``SettingsRefused``."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        if not nofollow:        # Windows: no O_NOFOLLOW, so a link is refused by lstat first
            before = os.lstat(path)
            if not stat.S_ISREG(before.st_mode):
                raise SettingsRefused(f"the sink's pid file {path} is not a regular file of "
                                      "yours; it was left as it is")
        fd = os.open(path, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SettingsRefused(f"cannot open the sink's pid file {path} ({type(exc).__name__}); "
                              "it was left as it is") from None
    st = os.fstat(fd)
    if (not stat.S_ISREG(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != _my_uid())
            or (not nofollow and not _same_file(path, fd))):
        os.close(fd)
        raise SettingsRefused(f"the sink's pid file {path} is not a regular file of yours; it "
                              "was left as it is")
    return fd


# On Windows the lock is ``msvcrt.locking`` of the one byte at this offset, past
# anything a pid file holds or ``pid_file_state`` reads: Windows byte-range locks
# are mandatory, so a locked FIRST byte could not be read through another handle
# (and ``stop`` and ``status`` read the pid). Locking past the end is allowed there.
WIN_LOCK_OFFSET = MAX_PID_FILE
# ``msvcrt.locking`` refuses a held byte with one of these (EACCES, EDEADLOCK).
_WIN_HELD = (13, 36)


def _locker() -> tuple[str, Any]:
    """("fcntl", fcntl) on POSIX, ("msvcrt", msvcrt) on Windows; neither raises
    ``SettingsRefused`` naming the platform."""
    try:
        import fcntl
    except ImportError:
        pass
    else:
        return "fcntl", fcntl
    try:
        import msvcrt
    except ImportError:
        raise SettingsRefused(f"the sink's pid file lock needs fcntl or msvcrt, and this "
                              f"platform ({clean(sys.platform)}) has neither") from None
    return "msvcrt", msvcrt


def _win_lock(fd: int, mode: int) -> None:
    """``msvcrt.locking`` of the byte at ``WIN_LOCK_OFFSET``, the file position kept."""
    kind, msvcrt = _locker()
    where = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, WIN_LOCK_OFFSET, os.SEEK_SET)
    try:
        msvcrt.locking(fd, mode, 1)
    finally:
        os.lseek(fd, where, os.SEEK_SET)


def _try_lock(fd: int) -> bool:
    """Take the exclusive lock without waiting: True when taken (nobody holds it).
    ``fcntl.flock`` on POSIX, ``msvcrt.locking`` (``LK_NBLCK``) on Windows; a lock
    that cannot be tried for another reason raises ``SettingsRefused`` (never
    taken as "nobody holds it")."""
    kind, mod = _locker()
    if kind == "fcntl":
        try:
            mod.flock(fd, mod.LOCK_EX | mod.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    try:
        _win_lock(fd, mod.LK_NBLCK)
    except OSError as exc:
        if exc.errno in _WIN_HELD:
            return False
        raise SettingsRefused(f"cannot lock the sink's pid file ({type(exc).__name__})") from None
    return True


def _unlock(fd: int) -> None:
    """Let go of a lock ``_try_lock`` took before ``fd`` is closed: ``LK_UNLCK`` on
    Windows (where a close may release it late); nothing on POSIX (the close does)."""
    kind, mod = _locker()
    if kind == "msvcrt":
        try:
            _win_lock(fd, mod.LK_UNLCK)
        except OSError:
            pass


def _windows_lock() -> bool:
    """True where the lock is ``msvcrt``'s: an open file's name cannot be removed
    there, so a held file is closed before it is unlinked."""
    return _locker()[0] == "msvcrt"


def check_path(path: Path) -> Path:
    """The check lock's file for the pid file ``path``: ``<state>/otel/sink.pid.check``."""
    return path.with_name(path.name + CHECK_SUFFIX)


def _open_check_file(path: Path) -> int:
    """The check-lock file ``path`` opened read-write, created 0600 when there is
    none, never through a link and never blocking on a FIFO. Anything but a regular
    file of this user's raises ``SettingsRefused``, as for the pid file."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    refused = (f"the sink's check-lock file {path} is not a regular file of yours; it was "
               "left as it is")
    try:
        if not nofollow:        # Windows: no O_NOFOLLOW, so a link is refused by lstat first
            try:
                before = os.lstat(path)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(before.st_mode):
                    raise SettingsRefused(refused)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | nofollow | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0), 0o600)
    except OSError as exc:
        raise SettingsRefused(f"cannot open the sink's check-lock file {path} "
                              f"({type(exc).__name__}); it was left as it is") from None
    st = os.fstat(fd)
    if (not stat.S_ISREG(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != _my_uid())
            or (not nofollow and not _same_file(path, fd))):
        os.close(fd)
        raise SettingsRefused(refused)
    return fd


@contextlib.contextmanager
def _check_lock(path: Path):
    """Hold the check lock of the pid file ``path`` (see CHECK_SUFFIX); wait up to
    CHECK_WAIT_S for it, then raise ``CheckBusy``."""
    fd = _open_check_file(check_path(path))
    try:
        deadline = time.monotonic() + CHECK_WAIT_S
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise CheckBusy("another alr otel command is checking the sink; try again")
            time.sleep(CHECK_POLL_S)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def pid_file_state(path: Path) -> tuple[str, dict[str, int] | None]:
    """("none", None) with no pid file; ("stale", None) when nobody holds its lock;
    ("alive", {"pid", "port"}) when a sink holds it (the content None when it is
    not the shape a sink writes). Only a locked file names a live sink, so a
    reused pid never makes a stranger look like the sink; and the check runs under
    the check lock, so a lock another checker holds for a moment is never taken
    for a sink's. With no pid file nothing is made (not even the check-lock file)."""
    if not os.path.lexists(path):
        return "none", None
    with _check_lock(path):
        return _pid_file_state(path)


def _pid_file_state(path: Path) -> tuple[str, dict[str, int] | None]:
    """``pid_file_state`` with the check lock held by the caller."""
    fd = _open_pid_file(path)
    if fd is None:
        return "none", None
    try:
        if _try_lock(fd):
            _unlock(fd)
            return "stale", None
        data = os.read(fd, MAX_PID_FILE)
    finally:
        os.close(fd)
    try:
        value = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return "alive", None
    if not isinstance(value, dict) or not all(
            isinstance(value.get(k), int) and not isinstance(value.get(k), bool)
            for k in ("pid", "port")) or value["pid"] <= 1 or not 0 < value["port"] < 65536:
        return "alive", None
    info = {"pid": value["pid"], "port": value["port"]}
    if START_KEY in value:          # the sink's own start stamp (absent before 0.2.0)
        start = value[START_KEY]
        if not isinstance(start, int) or isinstance(start, bool) or start < 0:
            return "alive", None
        info[START_KEY] = start
    return "alive", info


def remove_stale_pid_file(path: Path) -> bool:
    """Remove the pid file when nobody holds its lock (under the lock, and only
    the file that was checked); False when a sink holds it. True when there is none.
    On Windows (an open file's name cannot be removed there) the checked file is
    unlocked and closed first, then removed; False when that removal fails. All of
    it under the check lock (see ``pid_file_state``); ``remove_stale`` says which."""
    return remove_stale(path) not in (STALE_HELD, STALE_LEFT)


# What ``remove_stale`` did: removed the stale file; found none; found it held by a
# sink (left); could not remove it (left; Windows, where a file another process
# has open cannot be removed); found another file at the path than the one checked.
STALE_REMOVED, STALE_NONE, STALE_HELD, STALE_LEFT, STALE_CHANGED = (
    "removed", "none", "held", "left", "changed")


def remove_stale(path: Path) -> str:
    """``remove_stale_pid_file``, saying what happened (one of the STALE_* values)."""
    if not os.path.lexists(path):
        return STALE_NONE
    with _check_lock(path):
        return _remove_stale(path)


def _remove_stale(path: Path) -> str:
    """``remove_stale`` with the check lock held by the caller."""
    fd = _open_pid_file(path)
    if fd is None:
        return STALE_NONE
    if _windows_lock():
        try:
            if not _try_lock(fd):
                return STALE_HELD
            same = _same_file(path, fd)
            _unlock(fd)
        finally:
            os.close(fd)
        if not same:
            return STALE_CHANGED
        try:
            os.unlink(path)
        except FileNotFoundError:
            return STALE_NONE
        except OSError:
            return STALE_LEFT
        return STALE_REMOVED
    try:
        if not _try_lock(fd):
            return STALE_HELD
        if not _same_file(path, fd):
            return STALE_CHANGED
        os.unlink(path)
        return STALE_REMOVED
    finally:
        os.close(fd)


def hold_pid_file(path: Path, port: int, start: int | None = None) -> int:
    """Create ``path`` for this process, exclusively and already locked, and
    return its descriptor (keep it open while the sink runs); ``start``, this
    process's start stamp, is written beside the pid when given. A fresh 0600 temp
    file (``O_EXCL``) is locked and filled, then linked to ``path``, which fails
    if a file is there: so the pid file never exists unlocked. A stale one is
    replaced once (removed under the check lock, let go before the new file is
    linked: a running sink never holds it); one a sink holds raises
    ``SinkAlreadyRunning``.

    On Windows the same sequence runs (NTFS links), but the temp name of the
    held file cannot be removed while it is open: it stays, locked with the pid
    file (they are one file), until ``release_pid_file`` removes both; a temp
    name a sink that was terminated left behind is removed here (one still open
    cannot be)."""
    private_dir(path.parent)
    fields: dict[str, int] = {"pid": os.getpid(), "port": port}
    if start is not None:
        fields[START_KEY] = start
    body = json.dumps(fields).encode() + b"\n"
    windows = _windows_lock()
    if windows:
        _sweep_temp_names(path)
    for _ in range(2):
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            if not _try_lock(fd):           # never link an unlocked file into place
                raise SettingsRefused(f"cannot lock the new pid file for {path}, so it was "
                                      "not put in place")
            os.write(fd, body)
            os.fsync(fd)
            try:
                os.link(tmp, path)
            except FileExistsError:
                _unlock(fd)
                os.close(fd)
                fd = -1
                if not remove_stale_pid_file(path):
                    raise SinkAlreadyRunning(f"a sink is already running (its pid file {path} "
                                             "is held)") from None
                continue
            held, fd = fd, -1
            if windows:
                _HELD_TEMP[held] = tmp
            return held
        finally:
            if fd >= 0:
                _unlock(fd)
                os.close(fd)
            if not windows or tmp not in _HELD_TEMP.values():
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    raise SinkAlreadyRunning(f"the sink's pid file {path} keeps coming back; another sink may "
                             "be starting")


# Windows: the temp name of each held pid file, by its descriptor (see hold_pid_file).
_HELD_TEMP: dict[int, str] = {}


def _sweep_temp_names(path: Path) -> None:
    """Windows: remove the temp names ``hold_pid_file`` left beside ``path``; one a
    running sink holds open cannot be removed there, and is left."""
    prefix = f".{path.name}."
    try:
        names = [n for n in os.listdir(path.parent) if n.startswith(prefix) and n.endswith(".tmp")]
    except OSError:
        return
    for name in names:
        try:
            os.unlink(path.parent / name)
        except OSError:
            pass


def release_pid_file(path: Path, fd: int) -> None:
    """Remove this sink's pid file (only if it is still the one it holds) and let go.
    On Windows the file is unlocked and closed first (an open file's name cannot
    be removed there), then the pid file and its temp name are removed."""
    tmp = _HELD_TEMP.pop(fd, None)
    if _windows_lock():
        try:
            same = _same_file(path, fd)
            _unlock(fd)
        finally:
            os.close(fd)
        for name in ([path] if same else []) + ([tmp] if tmp else []):
            try:
                os.unlink(name)
            except OSError:
                pass
        return
    try:
        if _same_file(path, fd):
            os.unlink(path)
    except OSError:
        pass
    finally:
        os.close(fd)


# The file alr otel-env writes beside the token: Claude Code's telemetry settings.
ENV_FILE = "otel.env"
# A token alr made (``secrets.token_urlsafe``): only these characters, so the
# settings file never carries shell syntax from a token file someone edited.
_TOKEN_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


class SettingsRefused(ValueError):
    """``write_settings`` refused: the reason is alr's own sentence (never the token)."""


class CheckBusy(SettingsRefused):
    """Another alr otel command held the check lock past CHECK_WAIT_S."""


def env_path(env: Mapping[str, str] | None = None) -> Path:
    """Where ``alr otel-env`` writes by default: ``<state>/otel/otel.env``, beside the token."""
    return token_path(env).parent / ENV_FILE


def refuse_linked_dir(path: Path) -> None:
    """Raise ``SettingsRefused`` when the directory ``path`` is a symbolic link
    (dangling or not): the settings file is never written or read through a
    linked directory, as it is never written through a linked file."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SettingsRefused(f"cannot check {path} ({type(exc).__name__})") from None
    if stat.S_ISLNK(st.st_mode):
        raise SettingsRefused(f"{path} is a symbolic link, not a directory; alr does not use "
                              "the settings file through a link, and it was left as it is")


def settings_dir_chain(env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """The directories from the one the state root is named from down to the
    settings file's own: ``ALR_EMIT_HOME`` or ``XDG_STATE_HOME`` when one is set
    (``state_root_named_from``), then ``<state>``, then ``<state>/otel``.
    ``refuse_linked_chain`` and the probe check each."""
    otel_dir = env_path(env).parent
    named = state_root_named_from(os.environ if env is None else env)
    chain = (otel_dir.parent, otel_dir)
    return chain if named is None or named == otel_dir.parent else (named, *chain)


def refuse_linked_chain(env: Mapping[str, str] | None = None) -> None:
    """``refuse_linked_dir`` for every directory of ``settings_dir_chain``, the
    state root first: a link anywhere on that chain (dangling or not) is
    refused, so the settings file is never written or read inside a link's target."""
    for path in settings_dir_chain(env):
        refuse_linked_dir(path)


def telemetry_settings(token: str, host: str = "localhost", port: int = DEFAULT_PORT) -> str:
    """The Claude Code telemetry settings for this install's sink, as ``export`` lines a
    POSIX shell can source. The endpoint is the address ``alr otel-sink`` listens on
    (``localhost`` is bound as the IPv4 loopback address), with the token in its place."""
    if len(token) < 16 or not set(token) <= _TOKEN_CHARS:
        raise SettingsRefused(f"the sink token file {token_path()} does not hold a token alr "
                              "made; delete it and run this again (it makes a new token)")
    lines = ("# Claude Code telemetry settings for alr otel-sink. This file holds the "
             "sink's token: keep it private.",
             "export CLAUDE_CODE_ENABLE_TELEMETRY=1",
             "export OTEL_LOGS_EXPORTER=otlp",
             "export OTEL_EXPORTER_OTLP_LOGS_PROTOCOL=http/json",
             f"export OTEL_EXPORTER_OTLP_LOGS_ENDPOINT={endpoint(bind_address(host), port, token)}")
    return "\n".join(lines) + "\n"


def _my_uid() -> int:
    """This process's user id (POSIX only)."""
    return os.getuid()


def write_settings(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically, mode 0600, never through a link.

    An existing ``path`` must be a regular file (not a link, a directory or a
    device) and, on POSIX, owned by this user; anything else is refused and
    left as it is. The new file is a fresh same-directory temp (0600 from its
    creation) renamed over ``path``: a rename replaces the name itself, so a
    link planted between the check and the rename is replaced, never followed.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    except OSError as exc:
        raise SettingsRefused(f"cannot check {path} ({type(exc).__name__})") from None
    if st is not None:
        if not stat.S_ISREG(st.st_mode):
            raise SettingsRefused(f"{path} exists and is not a regular file (a link, a "
                                  "directory or a device); it was left as it is")
        if os.name == "posix" and st.st_uid != _my_uid():
            raise SettingsRefused(f"{path} belongs to another user; it was left as it is")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _attr_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return None
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in value:
            return value[key]
    return None


def _attrs(items: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                out[item["key"]] = _attr_value(item.get("value"))
    return out


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_otlp_logs(doc: Any) -> list[dict[str, Any]]:
    """The ``api_request`` rows of one OTLP/JSON ``ExportLogsServiceRequest``.

    A row keeps ``session_id``, ``prompt_id``, ``cost_usd``, ``query_source``,
    ``model``, ``time`` and ``call`` (``call_identity``) only; events of any
    other name and rows without a ``prompt.id`` or a numeric cost are dropped.
    """
    rows: list[dict[str, Any]] = []
    if not isinstance(doc, dict):
        return rows
    for resource in doc.get("resourceLogs") or []:
        for scope in (resource or {}).get("scopeLogs") or []:
            for log in (scope or {}).get("logRecords") or []:
                if not isinstance(log, dict):
                    continue
                attrs = _attrs(log.get("attributes"))
                name = attrs.get("event.name") or _attr_value(log.get("body"))
                if name not in EVENT_NAMES:
                    continue
                prompt_id = attrs.get("prompt.id")
                cost = _number(attrs.get("cost_usd"))
                if not isinstance(prompt_id, str) or not prompt_id or cost is None or cost < 0:
                    continue
                session = attrs.get("session.id")
                rows.append({
                    "session_id": session if isinstance(session, str) else None,
                    "prompt_id": prompt_id,
                    "cost_usd": cost,
                    "query_source": str(attrs.get("query_source") or UNLABELLED),
                    "model": attrs.get("model") if isinstance(attrs.get("model"), str) else None,
                    "time": str(log.get("timeUnixNano") or ""),
                    "call": call_identity(log, attrs),
                })
    return rows


def call_identity(log: Mapping[str, Any], attrs: Mapping[str, Any]) -> str | None:
    """A stable id for one model call, the same in an OTLP retry of its batch:
    ``event.sequence`` (Claude Code numbers a session's events), else the
    record's time (``timeUnixNano``, ``observedTimeUnixNano``), else its
    ``event.timestamp``. None when the event carries none of them: such a
    row is never merged with another (two calls with equal figures stay two)."""
    seq = attrs.get("event.sequence")
    if isinstance(seq, (int, str)) and not isinstance(seq, bool) and str(seq).strip():
        return f"seq:{seq}"
    for key in ("timeUnixNano", "observedTimeUnixNano"):
        value = log.get(key)
        if value not in (None, "", 0, "0"):
            return f"time:{value}"
    stamp = attrs.get("event.timestamp")
    if isinstance(stamp, str) and stamp:
        return f"stamp:{stamp}"
    return None


def _row_key(row: Mapping[str, Any]) -> str | None:
    """The dedup key: the call's identity within its session and prompt; None
    (never merged) for a call without one."""
    call = row.get("call")
    if call is None and "call" not in row and row.get("time"):
        call = f"time:{row['time']}"  # a row spooled before ``call`` was kept
    if not call:
        return None
    return hashlib.sha256(json.dumps(
        [row.get("session_id"), row.get("prompt_id"), call]).encode()).hexdigest()


def safe_id(session_id: str) -> str:
    """The session id made safe for a file name: each character that is not a
    letter, a digit, ``-``, ``_`` or ``.`` becomes ``_``."""
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in session_id)


SPOOL_HASH_CHARS = 16


def spool_name(session_id: str) -> str:
    """The session's spool file name, without its suffix: the ONE mapping the
    sink (writer) and the hooks (``turn_costs``, the Stop hook's ``problem``)
    share through ``Spool``.

    An id of at most ``SPOOL_ID_MAX`` characters is its safe form, exactly as
    before (so a running session's spool is still found after an upgrade).
    A longer id is its first ``SPOOL_ID_MAX`` safe characters, ``-`` and the
    first ``SPOOL_HASH_CHARS`` hex digits of the SHA-256 of the whole id, so
    two long ids that share their first ``SPOOL_ID_MAX`` characters get two
    files; such a name is longer than any short id's, so the two kinds never meet.
    """
    safe = safe_id(session_id)
    if len(safe) <= SPOOL_ID_MAX:
        return safe or UNLABELLED
    digest = hashlib.sha256(session_id.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{safe[:SPOOL_ID_MAX]}-{digest[:SPOOL_HASH_CHARS]}"


class Spool:
    """``<state>/otel/<session id>.jsonl``: one normalized row per line."""

    def __init__(self, directory: str | os.PathLike[str] | None = None,
                 env: Mapping[str, str] | None = None, *,
                 max_bytes: int = MAX_SPOOL_BYTES,
                 max_total_bytes: int = MAX_SPOOL_TOTAL_BYTES) -> None:
        env = os.environ if env is None else env
        self.dir = Path(directory) if directory else state_root(env) / "otel"
        self.max_bytes = max_bytes
        self.max_total_bytes = max_total_bytes

    def _path(self, session_id: str) -> Path:
        return self.dir / f"{spool_name(session_id)}.jsonl"

    def _problem_path(self, session_id: str) -> Path:
        return self._path(session_id).with_suffix(".problem.json")

    def _total_bytes(self) -> int:
        total = 0
        for path in self.dir.glob("*.jsonl"):
            try:
                total += path.stat().st_size
            except OSError:
                continue
        return total

    def append(self, rows: Iterable[Mapping[str, Any]],
               on_stored: Callable[[str], None] | None = None) -> int:
        """Append rows under each session's lock; returns how many were kept.
        Rows past a size cap are dropped and recorded (``problem``).
        ``on_stored`` is called with each session id that had a row stored."""
        by_session: dict[str, list[Mapping[str, Any]]] = {}
        for row in rows:
            by_session.setdefault(row.get("session_id") or UNLABELLED, []).append(row)
        private_dir(self.dir)
        kept = 0
        for session, items in by_session.items():
            path = self._path(session)
            lock = path.with_suffix(".lock")
            private_file(lock).close()
            with exclusive_lock(lock):
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                room = min(self.max_bytes - size, self.max_total_bytes - self._total_bytes())
                lines = []
                for row in items:
                    line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                    cost = len(line.encode("utf-8"))
                    if cost > room:
                        break
                    room -= cost
                    lines.append(line)
                if lines:
                    with private_file(path) as fh:
                        fh.writelines(lines)
                        fh.flush()
                        os.fsync(fh.fileno())
                dropped = len(items) - len(lines)
                if dropped:
                    self._record_full(session, dropped)
                kept += len(lines)
            if lines and on_stored is not None:
                on_stored(session)
        return kept

    def _record_full(self, session_id: str, dropped: int) -> None:
        path = self._problem_path(session_id)
        problem = self.problem(session_id) or {
            "problem": PROBLEM_SPOOL_FULL, "dropped_rows": 0,
            "max_bytes": self.max_bytes, "max_total_bytes": self.max_total_bytes,
            "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        problem["dropped_rows"] = int(problem.get("dropped_rows") or 0) + dropped
        # the shared atomic writer: a fresh random temp name, 0600 when new
        atomicfile.write_atomic(path, json.dumps(problem, sort_keys=True) + "\n", mode=0o600)
        print(f"alr otel-sink: spool for session {clean(session_id)} is full; "
              f"{dropped} event(s) dropped (see {clean(path)})", file=sys.stderr)

    def problem(self, session_id: str) -> dict[str, Any] | None:
        """The session's recorded spool problem (rows dropped at a cap), or None."""
        try:
            value = json.loads(self._problem_path(session_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def rows(self, session_id: str) -> list[dict[str, Any]]:
        """The session's rows; a resent call (an OTLP retry: the same
        ``call_identity``) is kept once."""
        try:
            text = self._path(session_id).read_text(encoding="utf-8")
        except OSError:
            return []
        seen: set[str] = set()
        out = []
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            key = _row_key(row)
            if key is None or key not in seen:
                if key is not None:
                    seen.add(key)
                out.append(row)
        return out


def turn_costs(session_id: str, spool: Spool | None = None) -> dict[str, dict[str, Any]]:
    """``{prompt_id: {"cost_usd": sum, "by_query_source": {source: sum}}}``."""
    out: dict[str, dict[str, Any]] = {}
    for row in (spool or Spool()).rows(session_id):
        entry = out.setdefault(row["prompt_id"], {"cost_usd": 0.0, "by_query_source": {}})
        entry["cost_usd"] += row["cost_usd"]
        src = row.get("query_source") or UNLABELLED
        entry["by_query_source"][src] = entry["by_query_source"].get(src, 0.0) + row["cost_usd"]
    return out


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _BoundedServer(ThreadingHTTPServer):
    """A threading server that serves at most ``max_connections`` at once."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler: Any, max_connections: int) -> None:
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(max(1, max_connections))
        self.refused = 0

    def server_bind(self) -> None:
        """Bind without ``HTTPServer``'s reverse lookup of the address
        (``socket.getfqdn``), which can take about 30 s on macOS; the sink never
        uses the name, so the address itself stands for it."""
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self.refused += 1
            self.shutdown_request(request)  # past the cap: closed unanswered
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def endpoint(host: str, port: int, token: str) -> str:
    """The logs endpoint to give the harness: the token is its first path segment."""
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}/{token}/v1/logs"


RECEIVED_ID_CHARS = 8


class _Received:
    """The sink's one quiet line per session: the first time it stores a
    session's events it says so, once; the id is shown by its first
    ``RECEIVED_ID_CHARS`` safe characters, cleaned, and nothing else."""

    def __init__(self, stream: Any | None) -> None:
        self.stream = stream
        self.seen: set[str] = set()
        self.lock = threading.Lock()

    def __call__(self, session_id: str) -> None:
        with self.lock:
            if session_id in self.seen:
                return
            self.seen.add(session_id)
        shown = clean(safe_id(session_id)[:RECEIVED_ID_CHARS] or UNLABELLED)
        stream = self.stream if self.stream is not None else sys.stderr
        try:
            stream.write(f"alr otel-sink: receiving events for session {shown}\n")
            stream.flush()
        except (OSError, ValueError):   # a closed or broken stream: the events are stored
            pass


def make_server(host: str, port: int, spool: Spool, *, token: str,
                read_timeout: float = READ_TIMEOUT_S,
                max_connections: int = MAX_CONNECTIONS,
                announce_to: Any | None = None) -> ThreadingHTTPServer:
    """The loopback sink. ``port`` 0 picks a free one. Refuses a non-loopback host.

    Every request must carry ``token``: as the first path segment
    (``endpoint``) or as ``Authorization: Bearer <token>``; any other gets 401
    and nothing is stored. Bounded in time and space: ``read_timeout`` seconds
    for each read and for the whole body, ``max_connections`` served at once,
    the spool's size caps. The first time it stores events of a session it
    writes one line saying so to ``announce_to`` (default: standard error).
    """
    if not _is_loopback(host):
        raise ValueError(f"the sink listens on the loopback interface only, not {host!r}")
    if not isinstance(token, str) or len(token) < 16:
        raise ValueError("the sink needs its token (otel.sink_token())")
    want = token.encode()
    received = _Received(announce_to)

    class Handler(BaseHTTPRequestHandler):
        timeout = read_timeout  # the socket timeout of every read (http.server API)

        def _read_body(self, length: int) -> bytes | None:
            """The body, or None when the client is slower than ``read_timeout``."""
            deadline = time.monotonic() + read_timeout
            chunks, left = [], length
            while left > 0:
                if time.monotonic() >= deadline:
                    return None
                try:
                    chunk = self.rfile.read1(min(left, 65536))
                except (TimeoutError, OSError):
                    return None
                if not chunk:
                    return None
                chunks.append(chunk)
                left -= len(chunk)
            return b"".join(chunks)

        def _reply(self, code: int, body: bytes = b"{}") -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _route(self) -> str | None:
            """The path after the token, or None when the request lacks the token."""
            path = self.path.split("?", 1)[0]
            head, _, rest = path.lstrip("/").partition("/")
            if hmac.compare_digest(head.encode(), want):
                return "/" + rest
            auth = self.headers.get("Authorization") or ""
            scheme, _, value = auth.partition(" ")
            if scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), want):
                return path
            return None

        def do_POST(self) -> None:  # http.server API
            route = self._route()
            if route is None:
                self.close_connection = True
                return self._reply(401)
            kind = (self.headers.get("Content-Type") or "").split(";")[0].strip()
            if kind != "application/json":
                return self._reply(415)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._reply(400)
            if length < 0 or length > MAX_BODY:
                return self._reply(413)
            body = self._read_body(length)
            if body is None:
                self.close_connection = True  # too slow or short: dropped unanswered
                return None
            try:
                doc = json.loads(body or b"{}")
            except (ValueError, RecursionError):   # not JSON, or nested too deep
                return self._reply(400)
            if route.rstrip("/") == "/v1/logs":
                rows = parse_otlp_logs(doc)
                if rows:
                    spool.append(rows, on_stored=received)
            return self._reply(200)  # metrics and traces are accepted and dropped

        def log_message(self, *_: Any) -> None:  # no access log
            return

    return _BoundedServer((bind_address(host), port), Handler, max_connections)


# The IPv4 loopback address (built from its number, so no address literal is spelled).
LOOPBACK_V4 = str(ipaddress.IPv4Address(0x7F000001))


def bind_address(host: str) -> str:
    """The address the sink binds: ``localhost`` is bound as the IPv4 loopback
    address (``LOOPBACK_V4``), never by what the name happens to resolve to."""
    return LOOPBACK_V4 if host == "localhost" else host
