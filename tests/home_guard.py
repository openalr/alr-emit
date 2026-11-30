"""Keep every test, and every script run from ``tests/``, out of the real user's home.

The real home is the one the password database names for this user
(``pwd.getpwuid(os.getuid()).pw_dir``), never ``$HOME``: a test can move
``$HOME``, so ``$HOME`` cannot tell where the real home is. Within the
real home, what is refused is the home itself (as ``$HOME``, or a file or
directory written directly in it) and the locations alr-emit and its
installer read or write (``REAL_LOCATIONS``). A scratch directory
elsewhere in the real home is allowed: an operator's scratch space may
live there.

Windows has no password database: there (``os.name == "nt"``) the real home
is the profile directory the OS names for this process's user
(``windows_profile_dir``: ``GetUserProfileDirectoryW`` on the process
token), never an environment variable (``HOME``, ``USERPROFILE``,
``HOMEDRIVE``/``HOMEPATH``, ``LOCALAPPDATA``, ``APPDATA``); where that call
fails, every check refuses, as with no password database. Every rule below
is the same on both. Paths are compared as written and resolved, not
case-folded.

Three checks, one rule:

- ``require_scratch_environment()`` runs when a helper module is imported:
  ``HOME``, ``ALR_EMIT_HOME`` and ``ALR_EMIT_SINK`` must each be set, and
  nothing they or the other variables alr-emit reads point at may resolve
  to a refused location. It raises ``HomeGuardError`` before anything is
  written.
- ``environment_problems()`` is the same rule on a mapping; the test
  suite's ``conftest.py`` runs it at the start of the session and around
  every test.
- ``install()`` adds an audit hook (``sys.addaudithook``) that refuses, at
  the call and before any byte is written, setting one of those variables
  to a refused location, unsetting ``HOME``, starting a process
  (``subprocess.Popen``, ``os.posix_spawn``/``posix_spawnp``, ``os.exec*``,
  ``os.spawn*``, ``os.system``) whose explicit environment lacks ``HOME``,
  ``ALR_EMIT_HOME`` or ``ALR_EMIT_SINK`` (a missing one is refused, never
  defaulted) or whose environment, explicit or inherited, names a refused
  location, or whose
  working directory (Popen's ``cwd=``, else this process's) is the real
  home or at or under a refused location (the child writes its relative
  paths there), or that is a ``subprocess.Popen`` given a ``preexec_fn``
  (it runs in the child after that judgment, before the exec, so an
  ``os.chdir`` there would move the child unjudged; no test of this suite
  needs one), and opening, listing, creating, changing or deleting a path
  in a refused location. Every refusal is also kept in ``refusals``, so a
  test that catches the error still fails.

Every watched variable (``ABSOLUTE``: each one ``_PLACES`` lists, ``HOME``,
``ALR_EMIT_HOME``, ``ALR_EMIT_SINK``, ``USERPROFILE``, the ``XDG_*`` roots,
the harness homes and the rest) must be absolute wherever the guard sees
it: set in this process, present at the start of a session or a helper
import, or in a child's environment, explicit or inherited. A relative
value, or one blank once stripped, is refused, never resolved against a
working directory: a child resolves it against its own. A value carrying
a control character (NUL, a newline, any Unicode ``Cc``) is refused too,
as a ``HomeGuardError`` kept in ``refusals``, before any path is built
from it.

An inherited environment is judged as the child gets it: ``os.environ``,
and the C environment, which is ``os.environ`` with every ``os.putenv`` and
``os.unsetenv`` this process made since ``install()`` that ``os.environ``
does not show (the hook keeps a copy of each, ``_c_environ``).

Every path the hook sees is judged as an absolute path, written and
resolved, in the call that names it: a relative path joins the working
directory (no dir_fd, which CPython audits as -1, is that case), or the
directory a real dir_fd is open on, read from ``/proc/self/fd`` on Linux and
with ``fcntl``'s ``F_GETPATH`` on macOS; where that cannot be read the
operation is refused. ``os.open``'s audit event does not
carry its dir_fd, so ``install()`` routes ``os.open`` through a wrapper that
names it; a relative ``os.open`` that did not come through the wrapper is
refused. ``os.mkfifo`` and ``os.mknod`` raise no audit event at all, so
``install()`` wraps them too and they are judged as creates. A change made
through a file descriptor (``os.fchmod``, ``os.fchown``, ``os.ftruncate``,
``os.utime`` and ``os.chmod``/``os.chown`` given an fd) is judged as a write
to the file the fd is open on, resolved as a dir_fd is; where that cannot be
read the change is refused.

Accepted limits:

- A dir_fd, or the fd of a change made through one, is resolved only on
  Linux (``/proc/self/fd``) and macOS (``F_GETPATH``); on any other
  platform, or where neither can be read (a pipe or socket, for one), every
  operation given a real dir_fd and every such change is refused (fail
  closed), including ``shutil.rmtree``'s own removals. The CI matrix has a macOS
  leg, where the real-dir_fd tests of tests/test_home_guard.py run through the real
  ``F_GETPATH``; the tests that replace ``sys.platform`` and ``fcntl`` run on the
  Linux and macOS legs. The module is skipped on Windows, which has no ``pwd``.

- A child process's own file operations are not audited: the hook lives in
  this process only. The child's environment and working directory are
  judged instead (above), so no child is started into the real home by
  them; but a child's own arguments are not judged. A child handed the real
  home on purpose in its arguments (``alr install ... --home <real home>``)
  writes unjudged, and so does one whose arguments unset its own ``HOME``
  (``env -u HOME alr ...``, or a shell's ``unset HOME; alr ...``): it starts
  with a guarded environment, then drops ``HOME`` and falls back to the home
  the password database names, the real one. Its arguments may likewise
  set a watched variable anew (``env HOME=... alr ...``), unjudged.
- ``multiprocessing`` with the ``forkserver`` or ``spawn`` start method
  (``forkserver`` is the POSIX default from Python 3.14) starts its child
  through an unaudited path (``_posixsubprocess.fork_exec``, which raises
  no audit event): neither that child's working directory nor its
  environment is judged, and the child runs without the guard. The
  ``fork`` method runs under the inherited hook. No module of this
  package or its tests imports ``multiprocessing`` (or uses
  ``concurrent.futures.ProcessPoolExecutor``);
  ``test_the_suite_never_starts_a_multiprocessing_child`` fails, naming
  this limit, if one does.
- The executable a child starts is not judged. A real Hermes launcher (as
  ``~/.local/bin/hermes``) found on PATH is kept out by the suite's autouse
  ``_no_real_hermes`` fixture (``conftest.py``), which drops every PATH
  directory holding one.

Standard library only, so a script run with ``python -I`` can use it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unicodedata
from threading import local as thread_local

try:
    import pwd
except ImportError:                     # no password database (Windows)
    pwd = None

try:
    import fcntl
except ImportError:                     # Windows
    fcntl = None

GUARD_MESSAGE = "refused by the test home guard: a test may never use the real user's home"

# Variables that must name scratch locations when a helper module is imported.
REQUIRED = ("HOME", "ALR_EMIT_HOME", "ALR_EMIT_SINK")

# The locations in the real home that alr-emit and its installer read or
# write, relative to that home, each with where the code builds it.
# tests/test_home_guard.py checks this list against alr-emit's own resolvers.
REAL_LOCATIONS = (
    ".alr-emit",                # records and lock (sink.DEFAULT_SINK, config log_dir), session
                                # tags (tags._emit_home), prices (pricebook), syslog cursors
                                # (syslog_send), installer state and kept wheels
                                # (paths.kit_dir), purge (kit.purge_paths)
    ".config/openalr",          # user config (config.user_config_path, XDG_CONFIG_HOME default)
    ".local/state/openalr",     # session state and turn journal (paths.state_root,
                                # XDG_STATE_HOME default)
    ".claude",                  # installer: settings.json hooks, commands/ stubs; transcripts
                                # read by the Claude Code adapter (projects/)
    ".grok",                    # installer: hooks/alr-emit.json; sessions read (GROK_HOME default)
    ".hermes",                  # installer: plugins/alr-emit (kit.hermes_dir off Windows)
    "AppData/Local/hermes",     # installer: Hermes's home on Windows with LOCALAPPDATA unset
    ".local/bin/hermes",        # installer: the Hermes launcher it looks for (kit.find_hermes)
    ".alr-tags",                # a tags file read when the working directory is the home
    ".alr",                     # a project config (.alr/config.toml) read there likewise
)

# Variables naming a location alr-emit reads or writes, with the part it adds.
_PLACES = (
    ("HOME", ""),
    ("ALR_EMIT_HOME", ""),
    ("ALR_EMIT_SINK", ""),
    ("ALR_LOG_DIR", ""),
    ("ALR_EMIT_PRICES_DIR", ""),
    ("XDG_CONFIG_HOME", "openalr"),
    ("XDG_STATE_HOME", "openalr"),
    ("GROK_HOME", ""),
    ("HERMES_HOME", ""),
    ("LOCALAPPDATA", "hermes"),
    ("USERPROFILE", ""),         # a home: config._home reads it when HOME is unset
    ("ALR_EMIT_PROBE_PLUGIN", ""),   # the plugin directory the Hermes probe loads (kit)
)
WATCHED = frozenset(name for name, _ in _PLACES)
_HOMES = ("HOME", "USERPROFILE")     # judged as a home: itself and every location under it
# Every watched variable must be absolute wherever the guard sees it: a relative (or
# blank) value is refused, never resolved (a child resolves it against ITS working
# directory, not this process's).
ABSOLUTE = tuple(name for name, _ in _PLACES)

refusals: list[str] = []
_installed = False
_real_home_cache: dict = {}
_busy = thread_local()
# What this process set with os.putenv / os.unsetenv (None: unset), name by name, as
# the hook saw it: the C environment an inheriting child gets, which os.environ need
# not show (os.putenv alone never reaches os.environ).
_c_environ: dict[str, str | None] = {}


class HomeGuardError(RuntimeError):
    """A test or script reached for the real user's home.

    Not an OSError, so that code which tolerates a failed file operation
    does not take a refusal for one."""


def real_home() -> str:
    """The real user's home, from the password database (resolved)."""
    if _WINDOWS:                        # Windows: from the OS profile API instead
        return _windows_real_homes()[0]
    if pwd is None:
        raise HomeGuardError(f"{GUARD_MESSAGE}: no password database to find the real home")
    return _real_homes()[0]


def _real_homes() -> tuple[str, ...]:
    """The real home resolved, then as the password database writes it (if different)."""
    if _WINDOWS:                        # Windows: from the OS profile API instead
        return _windows_real_homes()
    if pwd is None:
        raise HomeGuardError(f"{GUARD_MESSAGE}: no password database to find the real home")
    key = (pwd.getpwuid, os.getuid())       # a replaced lookup (the tests' fake) is looked up anew
    if _real_home_cache.get("key") != key:
        named = key[0](key[1]).pw_dir
        _real_home_cache.update(key=key, homes=tuple(dict.fromkeys(
            (os.path.realpath(named), os.path.abspath(named)))))
    return _real_home_cache["homes"]


# ---------------------------------------------------- the real home on Windows
# Windows has no password database. There the real home is the profile directory
# the OS names for the user of this process's token (GetUserProfileDirectoryW,
# which reads the user's profile entry, not this process's environment): never
# HOME, USERPROFILE, HOMEDRIVE/HOMEPATH, LOCALAPPDATA or APPDATA, which the tests
# and conftest.py overwrite. Where the call fails the guard refuses (fail closed),
# as it does with no password database.

_WINDOWS = os.name == "nt"
_TOKEN_QUERY = 0x0008


def windows_profile_dir() -> str:
    """The profile directory of this process's user, from the OS (``OpenProcessToken``
    then ``GetUserProfileDirectoryW``). Raises OSError where the call fails."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = ()
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.HANDLE))
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    userenv.GetUserProfileDirectoryW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD))
    userenv.GetUserProfileDirectoryW.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY,
                                     ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD(0)
        userenv.GetUserProfileDirectoryW(token, None, ctypes.byref(size))  # sizes the buffer
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_unicode_buffer(size.value)
        if not userenv.GetUserProfileDirectoryW(token, buffer, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value
    finally:
        kernel32.CloseHandle(token)


def _windows_real_homes() -> tuple[str, ...]:
    """The real home on Windows, resolved, then as the profile API writes it (if
    different). Refused where the API fails or names no absolute directory."""
    source = windows_profile_dir                # a replaced source (the tests') is asked anew
    key = ("profile-api", source)
    if _real_home_cache.get("key") != key:
        try:
            named = source()
        except Exception as exc:                # noqa: BLE001  any failure refuses, never passes
            raise HomeGuardError(f"{GUARD_MESSAGE}: the Windows profile API did not name the "
                                 f"real home ({type(exc).__name__}: {exc})") from None
        if not isinstance(named, str) or not named.strip() or not os.path.isabs(named):
            raise HomeGuardError(f"{GUARD_MESSAGE}: the Windows profile API did not name the "
                                 f"real home ({named!r})")
        _real_home_cache.update(key=key, homes=tuple(dict.fromkeys(
            (os.path.realpath(named), os.path.abspath(named)))))
    return _real_home_cache["homes"]


def _forms(path: str) -> tuple[str, ...]:
    """``path`` as written (made absolute) and resolved (``os.path.realpath``)."""
    return tuple(dict.fromkeys((os.path.abspath(path), os.path.realpath(path))))


def refused_locations(home: str | None = None) -> list[str]:
    """The real home's refused locations, as absolute paths (built, never read)."""
    home = real_home() if home is None else home
    return [os.path.join(home, *rel.split("/")) for rel in REAL_LOCATIONS]


def _text(path) -> str | None:
    if isinstance(path, int) or path is None:
        return None
    try:
        return os.fsdecode(os.fspath(path))
    except TypeError:
        return None


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def where(path, *, writing: bool = False) -> str | None:
    """The refused location ``path`` is in, or None.

    ``path`` is judged as written (made absolute) and as resolved, so a
    symbolic link into a refused location is caught too; each refused
    location is taken as built and resolved as well (a real ``~/.claude``
    may itself be a link elsewhere), so either form of the path at or
    under either form of a location is refused. ``writing`` also refuses
    the real home itself and anything directly in it."""
    text = _text(path)
    if not text:
        return None
    homes = _real_homes()
    # Each location: its name (built on the resolved home) and every form to judge
    # against (built on each form of the home, each as built and resolved).
    places = [(built[0], {form for one in built for form in _forms(one)})
              for built in zip(*(refused_locations(home) for home in homes))]
    for candidate in _forms(text):
        for place, forms in places:
            if any(_within(candidate, form) for form in forms):
                return place
        if writing and any(candidate == home or os.path.dirname(candidate) == home
                           for home in homes):
            return homes[0]
    return None


def environment_problems(env, *, require: bool = False) -> list[str]:
    """What is wrong with ``env`` (a mapping of variables): empty when it is safe.

    ``HOME`` unset is always a problem (alr-emit would then fall back to the
    real home); ``require`` makes ``ALR_EMIT_HOME`` and ``ALR_EMIT_SINK``
    unset a problem too."""
    problems = []
    for name in REQUIRED if require else ("HOME",):
        if not env.get(name):
            problems.append(f"{name} is not set")
    if problems:
        return problems
    for name, _ in _PLACES:
        if env.get(name) is not None:
            problems += variable_problems(name, env[name], env["HOME"])
    return problems


def _has_control(value: str) -> bool:
    """A control character (NUL, a newline, any Unicode Cc) anywhere in ``value``."""
    return any(unicodedata.category(c) == "Cc" for c in value)


def relative_problems(env) -> list[str]:
    """The variables in ``ABSOLUTE`` (every watched one) that ``env`` sets to a value
    carrying a control character, blank once stripped, or relative. A control
    character is reported before any path is built from the value (``os.path``
    raises a bare ValueError on a NUL)."""
    problems = []
    for name in ABSOLUTE:
        value = env.get(name)
        if value is None:
            continue
        if _has_control(value):
            problems.append(f"{name} carries a control character ({value!r})")
        elif not value.strip():
            problems.append(f"{name} is empty ({value!r})")
        elif not os.path.isabs(value):
            problems.append(f"{name} is relative ({value!r})")
    return problems


def variable_problems(name: str, value: str, home_value: str | None) -> list[str]:
    """What is wrong with one watched variable set to ``value``."""
    relative = relative_problems({name: value})
    if relative:
        return relative
    part = dict(_PLACES)[name]
    if name in _HOMES:
        problems = []
        if os.path.realpath(value) == real_home():
            problems.append(f"{name} is the real home")
        for rel in ("", *REAL_LOCATIONS):   # HOME itself, and what alr-emit uses under it
            place = where(os.path.join(value, *rel.split("/")) if rel else value)
            if place is not None:
                label = f"{name}/{rel}" if rel else name
                problems.append(f"{label} resolves into {place}")
        return problems
    # The sink is a file written as named: directly in the real home is refused too.
    place = where(os.path.join(value, part) if part else value, writing=name == "ALR_EMIT_SINK")
    return [] if place is None else [f"{name} resolves into {place}"]


def refuse(detail: str) -> None:
    message = f"{GUARD_MESSAGE}: {detail}"
    refusals.append(message)
    raise HomeGuardError(message)


def require_scratch_environment(env=None) -> None:
    """Raise unless ``env`` (default ``os.environ``) names scratch locations only.

    The unset check reads nothing; then the paths are resolved (read, never
    written). Also installs the audit hook."""
    env = os.environ if env is None else env
    problems = environment_problems(env, require=True)
    if problems:
        refuse("; ".join(problems))
    install()


# --------------------------------------------------------------- the audit hook

_ANY_ACCESS = frozenset({"os.listdir", "os.scandir", "os.chdir"})
_WRITES_FIRST = frozenset({"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.chown",
                           "os.utime", "os.truncate", "shutil.rmtree", "os.setxattr",
                           "os.removexattr",
                           "os.mkfifo", "os.mknod"})    # raised by install()'s wrappers
_WRITES_BOTH = frozenset({"os.rename", "os.symlink", "os.link", "shutil.copyfile",
                          "shutil.copytree", "shutil.move", "shutil.copymode",
                          "shutil.copystat"})
_WRITE_FLAGS = (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
# Every way a child process starts, with where its explicit environment sits
# (None there: it inherits this process's environment). On POSIX os.spawn* is
# Python code that forks and then execs in the child, so its environment is read
# from os._spawnvef's frame at the "os.fork" event, before the fork.
_STARTS = {"subprocess.Popen": 3, "os.posix_spawn": 2, "os.exec": 2, "os.spawn": 3,
           "os.system": None, "os.fork": None}
EVENTS = frozenset({"open", "os.putenv", "os.unsetenv"} | set(_STARTS)
                   | _ANY_ACCESS | _WRITES_FIRST | _WRITES_BOTH)


def _opens_to_write(mode, flags) -> bool:
    if isinstance(mode, str) and any(c in mode for c in "wax+"):
        return True
    return isinstance(flags, int) and bool(flags & _WRITE_FLAGS)


# Where an event's dir_fd argument sits (each is last; -1 there means none given).
_DIR_FD_AT = {"os.mkdir": 2, "os.remove": 1, "os.rmdir": 1, "shutil.rmtree": 1,
              "os.chmod": 2, "os.chown": 3, "os.utime": 3, "os.mkfifo": 2, "os.mknod": 3}
_UNKNOWN_DIR_FD = object()          # an os.open the guarded wrapper did not make
# The changes that take a file descriptor as their path (os.fchmod and os.chmod given
# an fd audit as os.chmod, os.fchown as os.chown, os.ftruncate as os.truncate, ...).
_FD_CHANGES = frozenset({"os.chmod", "os.chown", "os.utime", "os.truncate", "os.setxattr",
                         "os.removexattr"})


def _fd_path(fd: int) -> str:
    """The directory or file ``fd`` is open on: /proc/self/fd on Linux, fcntl's
    F_GETPATH (NUL padding stripped) on macOS; "" where neither can be read."""
    try:
        if sys.platform.startswith("linux"):
            return os.readlink(f"/proc/self/fd/{fd}")
        if sys.platform == "darwin" and fcntl is not None:
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
            return os.fsdecode(raw.split(b"\0", 1)[0])
    except (OSError, AttributeError, TypeError, ValueError):
        pass
    return ""


def _base_dir(event: str, dir_fd) -> str:
    """The directory a relative path of ``event`` is relative to: the working
    directory when no dir_fd is given (None, or CPython's -1), else the directory
    ``dir_fd`` is open on (``_fd_path``). Refused where it cannot be known."""
    if dir_fd is None or (type(dir_fd) is int and dir_fd == -1):
        try:
            return os.getcwd()
        except OSError as exc:
            refuse(f"{event}: the working directory cannot be read ({exc})")
    base = _fd_path(dir_fd) if type(dir_fd) is int and dir_fd >= 0 else ""
    if not os.path.isabs(base):
        refuse(f"{event}: the directory of dir_fd {dir_fd!r} cannot be resolved")
    return base


def _absolute(event: str, path, dir_fd=None) -> str | None:
    """``path`` as an absolute path. A file descriptor given to a change
    (``_FD_CHANGES``: os.fchmod, os.fchown, os.ftruncate, os.utime on an fd, ...) is
    the file or directory it is open on (``_fd_path``), refused where that cannot be
    read; any other non-path (an fd given to a read) is None."""
    if type(path) is int and event in _FD_CHANGES:
        target = _fd_path(path)
        if not os.path.isabs(target):
            refuse(f"{event}: the file of fd {path} cannot be resolved")
        return target
    text = _text(path)
    if not text:
        return None
    if os.path.isabs(text):
        return text
    if dir_fd is _UNKNOWN_DIR_FD:
        refuse(f"{event} {text!r}: a relative os.open whose dir_fd cannot be known")
    return os.path.join(_base_dir(event, dir_fd), text)


def _check_path(event: str, path, writing: bool, dir_fd=None) -> None:
    full = _absolute(event, path, dir_fd)
    if full is None:
        return
    place = where(full, writing=writing)
    if place is not None:
        named = f"fd {path} ({full!r})" if type(path) is int else repr(_text(path))
        refuse(f"{event} {named} is in {place}")


def _dir_fd(event: str, args: tuple):
    at = _DIR_FD_AT.get(event)
    return args[at] if at is not None and len(args) > at else None


def _spawn_environment() -> tuple[bool, object]:
    """(True, its env) when this fork is os.spawn*'s (os._spawnvef), else (False, None)."""
    code = getattr(getattr(os, "_spawnvef", None), "__code__", None)
    frame = sys._getframe(1)
    while frame is not None and code is not None:
        if frame.f_code is code:
            return True, frame.f_locals.get("env")
        frame = frame.f_back
    return False, None


def _popen_preexec_fn() -> tuple[bool, object]:
    """(True, its preexec_fn) from the ``subprocess.Popen._execute_child`` frame raising
    this "subprocess.Popen" event, else (False, None)."""
    code = getattr(getattr(subprocess.Popen, "_execute_child", None), "__code__", None)
    frame = sys._getframe(1)
    while frame is not None and code is not None:
        if frame.f_code is code:
            return True, frame.f_locals.get("preexec_fn")
        frame = frame.f_back
    return False, None


def _judge_preexec_fn() -> None:
    """A preexec_fn runs in the forked child after its cwd= and environment are judged
    and before the exec (an os.chdir there moves the child unjudged): a Popen given one
    is refused, and so is a Popen whose preexec_fn cannot be read."""
    found, preexec_fn = _popen_preexec_fn()
    if not found:
        refuse("starting a process (subprocess.Popen): its preexec_fn cannot be read")
    if preexec_fn is not None:
        refuse(f"starting a process (subprocess.Popen) with a preexec_fn ({preexec_fn!r}): "
               "it runs in the child after the guard judged it")


def _judge_child_cwd(event: str, cwd) -> None:
    """A child writes its relative paths in its working directory: ``cwd`` (Popen's
    ``cwd=``), else this process's. It may not be the real home itself nor at or
    under a refused location."""
    full = _absolute(event, cwd) if _text(cwd) else _base_dir(event, None)
    place = where(full)
    homes = _real_homes()
    if place is None and any(form in homes for form in _forms(full)):
        place = homes[0]
    if place is not None:
        refuse(f"starting a process ({event}) in {full!r}: its working directory is in {place}")


def inherited_environments() -> list[dict]:
    """What a child that inherits this process's environment is judged by: ``os.environ``
    (a value can reach its store behind every setenv), and the C environment the child
    really gets, which is ``os.environ`` with every os.putenv / os.unsetenv this process
    made that ``os.environ`` does not show (``_c_environ``). Both are judged, so a value
    either one holds is."""
    seen = dict(os.environ)
    c_env = dict(seen)
    for name, value in _c_environ.items():
        if value is None:
            c_env.pop(name, None)
        else:
            c_env[name] = value
    return [seen] if c_env == seen else [seen, c_env]


# Recorded limits of the C-environment rule (tests/test_home_guard_putenv_children.py
# starts a child by nine forms against it):
# - A NUL in a watched variable of an explicit ``os.posix_spawn`` environment is
#   CPython's own ``ValueError: embedded null byte``, raised before any audit event:
#   no child starts and nothing is written, but no HomeGuardError is recorded (as
#   for ``os.putenv`` with a NUL). ``subprocess`` with a NUL IS a recorded refusal.
# - The conftest checks around each test and at the end of the session judge
#   ``os.environ`` only, not the C environment: a putenv-only value a test leaves
#   behind does not fail that test's teardown. It is still judged at the
#   ``os.putenv`` call and at every later child start, so no child starts unjudged.
# - The multiprocessing scan (test_home_guard.py, ``_multiprocessing_uses``) sees
#   constant forms only: ``__import__("multi" + "processing")`` or
#   ``getattr(cf, "ProcessPoolExecutor")`` passes it, and third-party code the
#   suite imports is not scanned.


def _judge_child(event: str, env, cwd=None) -> None:
    """A child's working directory is judged (``_judge_child_cwd``). A child given an
    EXPLICIT environment must carry HOME, ALR_EMIT_HOME and ALR_EMIT_SINK, none of
    them (nor any other watched variable) relative or in a refused place; a missing
    one is refused, never defaulted. An inherited environment (None) is judged again
    at the start, as ``os.environ`` and as the C environment the child gets
    (``inherited_environments``)."""
    _judge_child_cwd(event, cwd)
    if env is None:
        problems = []
        for one in inherited_environments():
            problems += [p for p in environment_problems(one) if p not in problems]
        if problems:
            refuse(f"starting a process ({event}) with this process's environment: "
                   + "; ".join(problems))
        return
    try:
        items = dict(env).items()
    except (TypeError, ValueError):
        refuse(f"starting a process ({event}): its environment cannot be read")
    text_env = {_text(k): _text(v) for k, v in items}
    problems = environment_problems(text_env, require=True)
    if problems:
        refuse(f"starting a process ({event}): " + "; ".join(problems))


def _judge(event: str, args: tuple) -> None:
    if event == "os.putenv":
        name, value = (_text(a) for a in args[:2])
        if name in WATCHED and value is not None:
            problems = variable_problems(name, value, os.environ.get("HOME"))
            if problems:
                refuse(f"setting {name}: " + "; ".join(problems))
        if name is not None:
            _c_environ[name] = value
    elif event == "os.unsetenv":
        name = _text(args[0])
        if name == "HOME":
            refuse("unsetting HOME (alr-emit would fall back to the real home)")
        if name is not None:
            _c_environ[name] = None
    elif event in _STARTS:
        if event == "os.fork":
            found, env = _spawn_environment()
            if not found:
                return                  # a plain fork starts no new program
        else:
            at = _STARTS[event]
            env = args[at] if at is not None and len(args) > at else None
        if event == "subprocess.Popen":
            _judge_preexec_fn()
        # Only Popen takes a working directory; every other start runs in this one's.
        _judge_child(event, env, args[2] if event == "subprocess.Popen" else None)
    elif event == "open":
        dir_fd = None
        if args[1] is None:             # os.open: the event does not carry its dir_fd
            made = getattr(_busy, "os_open", None)
            dir_fd = made[1] if made is not None and made[0] is args[0] else _UNKNOWN_DIR_FD
        _check_path(event, args[0], _opens_to_write(args[1], args[2]), dir_fd)
    elif event in _ANY_ACCESS:
        _check_path(event, args[0], False)
    elif event in _WRITES_FIRST:
        _check_path(event, args[0], True, _dir_fd(event, args))
    elif event in _WRITES_BOTH:
        fds = args[2:4] if event in ("os.rename", "os.link") else (None, None)
        if event == "os.symlink":
            fds = (None, args[2] if len(args) > 2 else None)
            link, text = _absolute(event, args[1], fds[1]), _text(args[0])
            if link and text:   # the link's text is relative to the link's own directory
                _check_path(event, os.path.join(os.path.dirname(link), text), True)
        _check_path(event, args[0], True, fds[0])
        _check_path(event, args[1], True, fds[1])


def _hook(event: str, args: tuple) -> None:
    if event not in EVENTS or getattr(_busy, "on", False):
        return
    _busy.on = True
    try:
        _judge(event, args)
    finally:
        _busy.on = False


_os_open = os.open


def _guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):
    """``os.open``, telling the audit hook the dir_fd its event leaves out."""
    _busy.os_open = (path, dir_fd)
    try:
        return _os_open(path, flags, mode, dir_fd=dir_fd)
    finally:
        _busy.os_open = None


# os.mkfifo and os.mknod raise no audit event: their wrappers hand the hook one.
_os_mkfifo = getattr(os, "mkfifo", None)
_os_mknod = getattr(os, "mknod", None)


def _guarded_mkfifo(path, mode=0o666, *, dir_fd=None):
    """``os.mkfifo``, judged by the audit hook as a create."""
    _hook("os.mkfifo", (path, mode, dir_fd))
    return _os_mkfifo(path, mode, dir_fd=dir_fd)


def _guarded_mknod(path, mode=0o600, device=0, *, dir_fd=None):
    """``os.mknod``, judged by the audit hook as a create."""
    _hook("os.mknod", (path, mode, device, dir_fd))
    return _os_mknod(path, mode, device, dir_fd=dir_fd)


def install() -> None:
    """Add the audit hook once per process (an audit hook cannot be removed), and
    send ``os.open`` through the wrapper that names its dir_fd to the hook, and
    ``os.mkfifo`` / ``os.mknod`` through wrappers that judge them as creates."""
    global _installed
    if not _installed:
        os.open = _guarded_os_open
        if _os_mkfifo is not None:
            os.mkfifo = _guarded_mkfifo
        if _os_mknod is not None:
            os.mknod = _guarded_mknod
        sys.addaudithook(_hook)
        _installed = True
