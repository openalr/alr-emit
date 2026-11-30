"""Where alr keeps its own files: the one place that reads ``ALR_EMIT_HOME``.

``ALR_EMIT_HOME`` (a directory) relocates all of alr's own state at once, for
tests and isolated installs:

====================  ==================================  ============================
what                  ``ALR_EMIT_HOME`` unset              ``ALR_EMIT_HOME`` set
====================  ==================================  ============================
session state, otel   ``$XDG_STATE_HOME/openalr``          ``$ALR_EMIT_HOME/state``
                      (default ``~/.local/state/openalr``)
record file default   ``~/.alr-emit/records.jsonl``        ``$ALR_EMIT_HOME/records.jsonl``
kit state, wheels     ``<home>/.alr-emit/kit``             ``$ALR_EMIT_HOME/kit/<home digest>``
rc-0.1a tag files     ``~/.alr-emit/sessions``             ``$ALR_EMIT_HOME/sessions``
====================  ==================================  ============================

With the variable unset every function here returns what the code resolved
before it existed. Explicit settings still win over the relocated default:
``ALR_EMIT_SINK``, a configured ``log_dir`` and ``ALR_EMIT_PRICES_DIR``.
This module imports nothing from the package, so any module may use it.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import IO

# One directory that holds all of alr's own files: state, the record file, kit state.
ENV_HOME = "ALR_EMIT_HOME"
DEFAULT_DIRNAME = ".alr-emit"


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


# Windows marks a symbolic link, a junction and every other reparse point so.
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def refuse_a_link(path: Path) -> None:
    """Refuse ``path`` before it is opened when it is a symbolic link or another
    reparse point: the ``OSError`` (ELOOP) ``O_NOFOLLOW`` gives on POSIX. A missing
    path is not refused. For where os has no ``O_NOFOLLOW`` (Windows); accepted
    limit: a link put there between this check and the open is followed."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))


def no_follow(path: Path) -> int:
    """The flag that keeps ``os.open`` from following a link at ``path``: ``O_NOFOLLOW``
    where os has it; elsewhere 0, after ``refuse_a_link`` refused a link already there."""
    flag = getattr(os, "O_NOFOLLOW", 0)
    if not flag:
        refuse_a_link(path)
    return flag


PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def make_private_dirs(path: Path, mode: int = PRIVATE_DIR_MODE) -> None:
    """``mkdir -p`` where every directory this call creates is ``mode`` (0700
    by default; the umask may only narrow it). A directory already there keeps
    its mode."""
    path = Path(path)
    if path.is_dir():
        return
    parent = path.parent
    if parent != path and not parent.is_dir():
        make_private_dirs(parent, mode)
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        if not path.is_dir():
            raise


# A group-readable file needs its directories group-searchable, never writable.
GROUP_READ_DIR_MODE = 0o750


def open_private_append(path: Path, mode: int = PRIVATE_FILE_MODE) -> IO[str]:
    """``path`` opened to append UTF-8 text with ``\\n`` line ends. A NEW file
    is created ``mode`` (0600 by default; 0640 lets the file's group read it;
    an existing file keeps its mode), and a link at ``path`` is refused, never
    followed (``no_follow``); missing parent directories are made 0700, or 0750
    for a group-readable file (never group- or world-writable)."""
    path = Path(path)
    mode &= 0o640                     # never world-anything, never group-write
    make_private_dirs(path.parent,
                      GROUP_READ_DIR_MODE if mode & 0o040 else PRIVATE_DIR_MODE)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | no_follow(path)
    fd = os.open(path, flags, mode)
    return os.fdopen(fd, "a", encoding="utf-8", newline="\n")


def home_dir(env: Mapping[str, str] | None = None) -> Path:
    """The user's home, the one rule every lookup of it uses: ``HOME``, else
    ``USERPROFILE`` (Windows names the profile so), else the OS's own home
    (``Path.home()``), read from ``env`` (default ``os.environ``). Where HOME and
    USERPROFILE name two directories (Windows under Git Bash) alr's files follow
    HOME everywhere.

    The order holds on every OS: on POSIX too, with HOME unset and USERPROFILE set,
    the home is USERPROFILE, not the password database's home ``Path.home()`` would
    give; only with neither set is it ``Path.home()``."""
    env = _env(env)
    raw = env.get("HOME") or env.get("USERPROFILE")
    return Path(raw) if raw else Path.home()


def emit_home_override(env: Mapping[str, str] | None = None) -> Path | None:
    """The directory ``ALR_EMIT_HOME`` names, else None (unset or empty)."""
    raw = _env(env).get(ENV_HOME)
    return Path(raw).expanduser() if raw else None


def emit_home(env: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    """alr's own directory: ``ALR_EMIT_HOME``, else ``<home>/.alr-emit``
    (``home`` defaults to the user's home directory, ``home_dir``)."""
    override = emit_home_override(env)
    if override is not None:
        return override
    return (home if home is not None else home_dir(env)) / DEFAULT_DIRNAME


def state_root(env: Mapping[str, str] | None = None) -> Path:
    """The per-session state root (``sessions/``, ``otel/`` live under it)."""
    env = _env(env)
    override = emit_home_override(env)
    if override is not None:
        return override / "state"
    return _xdg_state_root(env, home_dir(env))


def state_root_named_from(env: Mapping[str, str] | None = None) -> Path | None:
    """The directory a variable names that the state root is made from:
    ``ALR_EMIT_HOME`` (the root is ``<it>/state``), else ``XDG_STATE_HOME`` (the
    root is ``<it>/openalr``); None when neither is set (the root is under home)."""
    env = _env(env)
    override = emit_home_override(env)
    if override is not None:
        return override
    base = env.get("XDG_STATE_HOME")
    return Path(base) if base else None


def _xdg_state_root(env: Mapping[str, str], home: Path) -> Path:
    base = env.get("XDG_STATE_HOME")
    if base:
        return Path(base) / "openalr"
    return home / ".local" / "state" / "openalr"


def default_records_path(env: Mapping[str, str] | None = None,
                        home: Path | None = None) -> Path:
    """The record file when nothing else names one."""
    return emit_home(env, home) / "records.jsonl"


def kit_dir(home: Path, env: Mapping[str, str] | None = None) -> Path:
    """The kit's own directory (``state.json``, ``hermes-wheels/``).

    Unset, it lies under the named ``home`` itself, so each home has its own.
    Set, every home would share one directory, and the state's keys are
    relative to the home: so each home gets its own subdirectory, named by a
    digest of the resolved home path (two named directories never share an
    entry)."""
    override = emit_home_override(env)
    if override is None:
        return emit_home(env, home) / "kit"
    resolved = Path(home).expanduser().resolve()
    digest = hashlib.sha256(os.fsencode(resolved)).hexdigest()[:16]
    return override / "kit" / digest


def older_layout(env: Mapping[str, str] | None = None) -> list[Path]:
    """What an older alr left where it used to look, when ``ALR_EMIT_HOME`` is
    set and nothing of that kind is under it yet: the default record file, the
    kit state, the stored price books and the session state under the XDG
    state root. Empty when the variable is unset, or nothing older is there.
    It reads the file system and keeps no state: once the files are moved (or
    new ones are written under the variable) it is empty again."""
    env = _env(env)
    override = emit_home_override(env)
    if override is None:
        return []
    home = home_dir(env)
    older = home / DEFAULT_DIRNAME
    pairs = [(older / "records.jsonl", override / "records.jsonl"),
             (older / "kit" / "state.json", kit_dir(home, env) / "state.json"),
             (older / "prices", override / "prices"),
             (_xdg_state_root(env, home) / "sessions", override / "state" / "sessions")]
    return [old for old, new in pairs if old != new and old.exists() and not new.exists()]
