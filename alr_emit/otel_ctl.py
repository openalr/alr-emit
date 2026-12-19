"""``alr otel start|stop|status``: ``alr otel-sink`` in the background and
Claude Code's telemetry settings for it, in one command each.

The settings go into Claude Code's USER settings file only
(``settings_path``: ``$CLAUDE_CONFIG_DIR/settings.json``, else
``<home>/.claude/settings.json``), as its ``env`` object: the four keys
``alr otel-env`` writes (``otel_probe.SETTINGS_KEYS``) and no other. The file
is read as ``alr install claude-code`` reads it (``kit.read_exact``,
``kit.json_value``); a file alr cannot read as a JSON object, with an object
``env``, is refused and left as it is. It is written whole and atomically
(``atomicfile.write_atomic``), never through a link, with two-space
indentation; the other keys and their order are kept. Nothing is written
when nothing would change.

Kept apart from ``otel`` so the sink module stays receive-only: this module
starts the sink as a child process and probes it (``otel_probe``).
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import stat
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from . import atomicfile, kit, otel, otel_probe
from .display import clean, exception_detail
from .otel import DEFAULT_PORT, SettingsRefused
from .otel_probe import ENDPOINT_KEY, SETTINGS_KEYS
from .paths import make_private_dirs, no_follow

# The variable that moves Claude Code's user settings directory (its
# ``settings.json`` is then ``$CLAUDE_CONFIG_DIR/settings.json``).
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
SETTINGS_FILE = "settings.json"
# A settings file larger than this is refused unread.
MAX_SETTINGS_BYTES = 4 * 1024 * 1024
LEFT = "it was left as it is"


def settings_path(env: Mapping[str, str], home: Path) -> Path:
    """Claude Code's user settings file: ``$CLAUDE_CONFIG_DIR/settings.json``
    when that is set, else ``<home>/.claude/settings.json`` (the file
    ``alr install claude-code`` writes under ``--home``)."""
    raw = env.get(CONFIG_DIR_ENV)
    return (Path(raw).expanduser() if raw else home / ".claude") / SETTINGS_FILE


# The variable that turns Claude Code's telemetry on; with the ``OTEL_*`` family
# it is what a shell can set beside the settings file (``shell_telemetry``).
TELEMETRY_ENV = "CLAUDE_CODE_ENABLE_TELEMETRY"
OTEL_PREFIX = "OTEL_"


def shell_telemetry(env: Mapping[str, str]) -> dict[str, str]:
    """The telemetry variables set in ``env`` (alr's own environment): every
    ``OTEL_*`` one and ``CLAUDE_CODE_ENABLE_TELEMETRY``. ``alr otel status``
    names each that differs from the settings file, never its value."""
    found = {k: v for k, v in env.items() if k.startswith(OTEL_PREFIX)}
    flag = env.get(TELEMETRY_ENV)
    if flag is not None:
        found[TELEMETRY_ENV] = flag
    return found


def wanted(port: int, token: str) -> dict[str, str]:
    """The four settings for this install's sink on ``port``: the endpoint is the
    ABSOLUTE address (settings values are not shell-expanded), token included."""
    values = ("1", "otlp", "http/json", otel.endpoint(otel.LOOPBACK_V4, port, token))
    return dict(zip(SETTINGS_KEYS, values))


def _my_file(path: Path) -> bool:
    """True when ``path`` is a regular file of this user's (not a link), False
    when it does not exist; anything else raises ``SettingsRefused``."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise SettingsRefused(f"cannot check {path} ({type(exc).__name__})") from None
    if stat.S_ISLNK(st.st_mode):
        raise SettingsRefused(f"{path} is a symbolic link; alr does not use a settings file "
                              f"through a link, and {LEFT}")
    if not stat.S_ISREG(st.st_mode):
        raise SettingsRefused(f"{path} is not a regular file; {LEFT}")
    if is_posix() and st.st_uid != os.getuid():
        raise SettingsRefused(f"{path} belongs to another user; {LEFT}")
    if st.st_size > MAX_SETTINGS_BYTES:
        raise SettingsRefused(f"{path} is larger than {MAX_SETTINGS_BYTES} bytes; {LEFT}")
    return True


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("duplicate key")
        seen[key] = value
    return seen


def read_settings(path: Path) -> dict[str, Any] | None:
    """The settings file's JSON object, or None when there is no file. A file alr
    cannot read as one JSON object (not UTF-8, not JSON, a duplicate key, not an
    object, an ``env`` that is not an object) raises ``SettingsRefused``; the
    reason never quotes the file."""
    if not _my_file(path):
        return None
    try:
        text = kit.read_exact(path)
    except kit.KitError:
        raise SettingsRefused(f"{path} is not UTF-8 text; fix it by hand first ({LEFT})") from None
    if text is None:
        return None
    try:
        value = kit.json_value(path, text)
        if text.strip():
            json.loads(text.lstrip("\ufeff"), object_pairs_hook=_no_duplicates)
    except (kit.KitError, ValueError, RecursionError):
        raise SettingsRefused(f"{path} is not one JSON object alr can read (invalid JSON, a "
                              f"duplicate key, or not an object); fix it by hand first "
                              f"({LEFT})") from None
    if "env" in value and not isinstance(value["env"], dict):
        raise SettingsRefused(f"{path} has an env that is not a JSON object; fix it by hand "
                              f"first ({LEFT})")
    return value


def write_settings(path: Path, value: Mapping[str, Any]) -> None:
    """Write ``value`` to ``path`` as the kit writes a JSON file (two-space
    indentation, a final newline), atomically: mode kept, 0600 when new; a
    link, a non-regular file or another user's file is refused (``_my_file``)."""
    exists = _my_file(path)
    if not exists:
        make_private_dirs(path.parent)
    atomicfile.write_atomic(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                            mode=0o600)


def merge(value: Mapping[str, Any], want: Mapping[str, str],
          owned: Mapping[str, str]) -> tuple[dict[str, Any], dict[str, str], list[str], list[str]]:
    """``value`` with ``want`` set in its ``env``: (the new object, the keys alr now
    owns with their values, the keys set, the keys whose own value was replaced).
    A key that already holds alr's value is left; it stays alr's only if ``owned``
    says alr set it, so a value the user had before is never taken over."""
    block = dict(value.get("env") or {})      # the file's env object, not this process's
    mine: dict[str, str] = {}
    changed: list[str] = []
    replaced: list[str] = []
    for key, val in want.items():
        if block.get(key) == val:
            if owned.get(key) == val:
                mine[key] = val
            continue
        if key in block and owned.get(key) != block[key]:
            replaced.append(key)
        block[key] = val
        mine[key] = val
        changed.append(key)
    new = dict(value)
    if changed:
        new["env"] = block
    return new, mine, changed, replaced


def set_settings(path: Path, want: Mapping[str, str],
                 owned: Mapping[str, str]) -> tuple[dict[str, str], list[str], list[str]]:
    """Read, ``merge`` and (only when a key changes) write the settings file:
    (the keys alr owns, the keys set, the keys whose own value was replaced)."""
    value = read_settings(path)
    new, mine, changed, replaced = merge(value or {}, want, owned)
    if changed:
        write_settings(path, new)
    return mine, changed, replaced


def unmerge(value: Mapping[str, Any], owned: Mapping[str, str],
            prior: Mapping[str, Any] | None = None,
            ) -> tuple[dict[str, Any], list[str], list[str], list[str]]:
    """``value`` without the keys alr set (``owned``) whose values are unchanged:
    (the new object, the keys removed, the keys left because they changed, the
    keys given back the user's own earlier value from ``prior``). ``env``
    itself goes only when alr's removal leaves it empty."""
    new = dict(value)
    block = value.get("env")
    if not isinstance(block, dict):
        return new, [], [], []
    block = dict(block)
    removed, left, restored = [], [], []
    for key in SETTINGS_KEYS:
        if key not in owned or key not in block:
            continue
        if block[key] != owned[key]:
            left.append(key)
        elif prior is not None and key in prior:
            block[key] = prior[key]
            restored.append(key)
        else:
            del block[key]
            removed.append(key)
    if removed or restored:
        if block:
            new["env"] = block
        else:
            del new["env"]
    return new, removed, left, restored


# The ownership record, one entry per settings file (a "home") attached to this
# state directory's sink: {"version": 2, "homes": {settings file path: {OWNED:
# {key: the value alr wrote}, PRIOR: {key: the user's own value alr replaced},
# CREATED: whether alr made the file}}}. An entry exists from the settings
# file's ``start`` to its ``stop``, even when alr set no key there (the user
# already had all four values): the sink stops only when the last entry goes.
#
# Version 1 (0.1.x) was keyed by settings path too: {path: {key: value}, "prior":
# {path: {key: value}}, "created": [path, ...]}. It is read as one entry per path
# it names (in practice one), and written back as version 2 at the next change.
OWNED_FILE = "settings-owned.json"
RECORD_VERSION = 2
VERSION = "version"
HOMES = "homes"
OWNED = "owned"
PRIOR = "prior"
CREATED = "created"
# The lock every change of the record (and the sink start or stop it goes with)
# is made under: the record's read, change and atomic write are one step, so two
# alr otel commands never lose each other's entry. A command waits up to
# RECORD_WAIT_S for it.
RECORD_LOCK = "settings-owned.lock"
RECORD_WAIT_S = 30.0


def owned_path(env: Mapping[str, str]) -> Path:
    """``<state>/otel/settings-owned.json``, beside the sink's token."""
    return otel.token_path(env).parent / OWNED_FILE


@contextlib.contextmanager
def record_lock(env: Mapping[str, str]):
    """Hold the record's lock (``<state>/otel/settings-owned.lock``, the package's
    ``exclusive_lock``) for the block; a lock still held after RECORD_WAIT_S raises
    ``SettingsRefused`` without running it."""
    from .sink import SinkLockTimeout, exclusive_lock

    otel.refuse_linked_chain(env)
    lock = owned_path(env).with_name(RECORD_LOCK)
    otel.private_dir(lock.parent)
    held = exclusive_lock(lock, timeout=RECORD_WAIT_S)
    try:
        held.__enter__()
    except SinkLockTimeout:
        raise SettingsRefused(f"another alr otel command has held {lock} for "
                              f"{RECORD_WAIT_S:g} s; nothing was changed (try again)") from None
    try:
        yield
    finally:
        held.__exit__(None, None, None)


def _keyed(value: Any, *, strings: bool) -> bool:
    """A JSON object of the four keys only (each a string when ``strings``)."""
    return isinstance(value, dict) and all(
        key in SETTINGS_KEYS and (isinstance(val, str) or not strings)
        for key, val in value.items())


def _v1_entry(name: Any, value: Any) -> bool:
    """One top-level entry of a version 1 record, in the shape 0.1.x wrote."""
    if name == PRIOR:
        return isinstance(value, dict) and all(
            isinstance(k, str) and _keyed(v, strings=False) for k, v in value.items())
    if name == CREATED:
        return isinstance(value, list) and all(isinstance(p, str) for p in value)
    return isinstance(name, str) and _keyed(value, strings=True)


def _home_entry(value: Any) -> bool:
    """One home of a version 2 record, in the shape alr writes."""
    return (isinstance(value, dict) and set(value) == {OWNED, PRIOR, CREATED}
            and _keyed(value[OWNED], strings=True) and _keyed(value[PRIOR], strings=False)
            and isinstance(value[CREATED], bool))


def _from_v1(value: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """A version 1 record as version 2 homes: one entry per settings path it names
    at the top (its PRIOR and CREATED name only those)."""
    prior, created = value.get(PRIOR, {}), value.get(CREATED, [])
    return {name: {OWNED: dict(owned), PRIOR: dict(prior.get(name, {})),
                   CREATED: name in created}
            for name, owned in value.items() if name not in (PRIOR, CREATED)}


def _read_record(path: Path) -> Any:
    """The record file's JSON value as it is (None when absent or unreadable). The
    one reader of the record; the record is a JSON document, not a sink line."""
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def load_owned(env: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """The attached homes, {settings file path: its entry}; {} when there is no
    record. A version 1 record reads as its homes. A record alr cannot read (a
    link, not JSON, not a shape alr writes) raises ``SettingsRefused``: alr then
    claims no key, so it removes none, and stops no sink."""
    path = owned_path(env)
    otel.refuse_linked_chain(env)
    if not _my_file(path):
        return {}
    value = _read_record(path)
    if isinstance(value, dict) and VERSION in value:
        homes = value.get(HOMES)
        if (value[VERSION] == RECORD_VERSION and set(value) == {VERSION, HOMES}
                and isinstance(homes, dict)
                and all(isinstance(k, str) and _home_entry(v) for k, v in homes.items())):
            return {k: {OWNED: dict(v[OWNED]), PRIOR: dict(v[PRIOR]), CREATED: v[CREATED]}
                    for k, v in homes.items()}
    elif isinstance(value, dict) and all(_v1_entry(k, v) for k, v in value.items()):
        return _from_v1(value)
    raise SettingsRefused(f"the record of what alr set, {path}, cannot be read; alr "
                          "removes no setting without it (delete it to start afresh)")


def save_owned(env: Mapping[str, str], homes: Mapping[str, Mapping[str, Any]]) -> None:
    """Write the record (version 2) atomically, 0600, never through a link."""
    path = owned_path(env)
    otel.refuse_linked_chain(env)
    otel.private_dir(path.parent)
    _my_file(path)
    record = {VERSION: RECORD_VERSION, HOMES: {k: dict(v) for k, v in homes.items()}}
    atomicfile.write_atomic(path, json.dumps(record, indent=2, sort_keys=True) + "\n",
                            mode=0o600)


def _on_disk(env: Mapping[str, str]) -> Any:
    """The record file's JSON value as it is (None when absent or unreadable)."""
    return _read_record(owned_path(env))


def claim_settings(env: Mapping[str, str], path: Path,
                   want: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Set ``want`` in the settings file and attach it in the record: (the keys
    set, the keys whose own value was replaced). Under the record's lock, the
    record is written first, so a key in the file is never alr's without its
    record; nothing is written when nothing changes. A user's own value alr
    replaces is kept in the entry (PRIOR) for ``stop`` to put back."""
    with record_lock(env):
        value = read_settings(path)
        homes = load_owned(env)
        name = str(path)
        entry = homes.get(name, {})
        new, mine, changed, replaced = merge(value or {}, want, entry.get(OWNED, {}))
        block = (value or {}).get("env") or {}
        prior = {k: v for k, v in entry.get(PRIOR, {}).items() if k in mine}
        prior.update({k: block[k] for k in replaced})
        made = bool(mine) and ((value is None and bool(changed)) or entry.get(CREATED, False))
        updated = {**homes, name: {OWNED: mine, PRIOR: prior, CREATED: made}}
        if updated != homes or _on_disk(env) != {VERSION: RECORD_VERSION, HOMES: updated}:
            save_owned(env, updated)
        if changed:
            write_settings(path, new)
        return changed, replaced


def release_settings(env: Mapping[str, str], path: Path) -> tuple[list[str], list[str]]:
    """``restore_settings`` without the keys put back: (removed, left because changed)."""
    removed, left, _ = restore_settings(env, path)
    return removed, left


def restore_settings(env: Mapping[str, str],
                     path: Path) -> tuple[list[str], list[str], list[str]]:
    """Take out the keys alr set whose values are unchanged and detach the settings
    file: (removed, left because changed, given back the user's own earlier
    value). Only this file's entry is used and removed; every other home's stays.
    The file is written only when a key goes, and removed instead when alr
    created it and the removal leaves it an empty object; the record forgets the
    file either way (a changed key is no longer alr's)."""
    with record_lock(env):
        value = read_settings(path)
        homes = load_owned(env)
        name = str(path)
        entry = homes.get(name, {})
        owned = entry.get(OWNED, {})
        removed: list[str] = []
        left: list[str] = []
        restored: list[str] = []
        if value is not None and owned:
            new, removed, left, restored = unmerge(value, owned, entry.get(PRIOR, {}))
            if (removed or restored) and not new and entry.get(CREATED):
                if _my_file(path):
                    os.unlink(path)
            elif removed or restored:
                write_settings(path, new)
        if name in homes:
            save_owned(env, {k: v for k, v in homes.items() if k != name})
        return removed, left, restored


def _keys(keys: list[str]) -> str:
    return ", ".join(keys)


RESTART = "restart claude: a running claude keeps its old settings until it is restarted"


def is_posix() -> bool:
    """Linux or macOS; else Windows (``spawn_sink`` and ``stop_sink`` take their
    Windows branches)."""
    return os.name == "posix"

# The module that runs ``alr`` (``python -m`` of it is the ``alr`` command).
ALR_MODULE = "alr_emit.viewer.cli"
# How long ``start`` waits for the sink to hold its pid file and answer, and
# ``stop`` for it to exit, polling every POLL_S.
WAIT_S = 3.0
POLL_S = 0.1
ANSWERS = "otel-sink: /v1/logs answers"
NOT_RUNNING = "otel-sink: no sink is running"


def shown_address(port: int) -> str:
    """The sink's address with ``<token>`` in the token's place."""
    return clean(otel.endpoint(otel.LOOPBACK_V4, port, "<token>"))


def _answers(url: str) -> tuple[bool, bool]:
    """(this install's sink answers at ``url``, nothing listens there), by the probe."""
    lines = otel_probe.probe(url)
    return ANSWERS in lines, bool(lines) and lines[0].startswith(NOT_RUNNING)


# The Windows process-creation flags of a sink with no console, in its own
# process group (read from ``subprocess``, where they exist on Windows only).
DETACH_FLAGS = ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW")
PYTHONW = "pythonw.exe"


def detached_flags() -> int:
    """``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW``; 0 where
    ``subprocess`` has none of them (POSIX)."""
    flags = 0
    for name in DETACH_FLAGS:
        flags |= getattr(subprocess, name, 0)
    return flags


def windows_python() -> str:
    """``pythonw.exe`` beside this interpreter when it is a regular file there (a
    link is not used), else this interpreter itself."""
    beside = Path(sys.executable).with_name(PYTHONW)
    try:
        st = os.lstat(beside)
    except OSError:
        return sys.executable
    return str(beside) if stat.S_ISREG(st.st_mode) else sys.executable


def spawn_sink(env: Mapping[str, str], port: int) -> subprocess.Popen:
    """``alr otel-sink --port PORT --pid-file`` as a child of this Python, detached
    (never a shell, never an ``alr`` binary): on POSIX in its own session, on
    Windows with ``detached_flags`` under ``windows_python``; stdin from the null
    device, stdout and stderr to ``<state>/otel/sink.log`` (0600, never through a link)."""
    log = otel.log_path(env)
    if is_posix():
        python, detach = sys.executable, {"start_new_session": True}
    else:
        python, detach = windows_python(), {"creationflags": detached_flags()}
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | no_follow(log), 0o600)
    try:
        return subprocess.Popen(
            [python, "-m", ALR_MODULE, "otel-sink", "--port", str(port), "--pid-file"],
            stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
            env=dict(env), cwd=str(log.parent), close_fds=True, **detach)
    finally:
        os.close(fd)


def run_sink(env: Mapping[str, str], port: int, token: str) -> str:
    """Make sure this install's sink answers on ``port``, starting it when nothing
    listens there; the line saying which. A port something else holds, or a sink
    ``start`` ran on another port, raises ``SettingsRefused``."""
    url = otel.endpoint(otel.LOOPBACK_V4, port, token)
    where = shown_address(port)
    state, info = otel.pid_file_state(otel.pid_path(env))
    ours, free = _answers(url)
    if ours:
        if state == "alive" and info is not None and info["port"] == port:
            return f"the sink is already running at {where} (pid {info['pid']}); not started again"
        return f"a sink is already answering at {where}; not started again"
    if not free:
        raise SettingsRefused(f"port {port} on the loopback interface is in use by something that "
                              "is not this install's sink; nothing was started or changed")
    if state == "alive":
        pid = f" (pid {info['pid']})" if info else ""
        raise SettingsRefused(f"a sink alr otel start ran is still running{pid} on another port; "
                              "run alr otel stop first; nothing was changed")
    child = spawn_sink(env, port)
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        if child.poll() is not None:
            raise SettingsRefused(f"the sink did not start (see {otel.log_path(env)}); nothing "
                                  "was changed")
        state, info = otel.pid_file_state(otel.pid_path(env))
        if state == "alive" and _answers(url)[0]:
            # The pid the sink wrote, never child.pid: on Windows a venv's python.exe
            # and pythonw.exe are redirectors that run the sink as their own child.
            pid = info["pid"] if info else "unknown"
            return f"started the sink at {where} (pid {pid}; log {clean(otel.log_path(env))})"
    ended = _end_unanswered(env, child)
    raise SettingsRefused(f"the sink did not answer within {WAIT_S:g} s, {ended} (see "
                          f"{otel.log_path(env)}); nothing was changed")


def _end_unanswered(env: Mapping[str, str], child: subprocess.Popen) -> str:
    """End a sink ``start`` ran that did not answer in time, by the sink's OWN pid
    file (``stop_sink``), never by ``child``'s pid: on Windows the child may be a
    venv's python.exe or pythonw.exe, a redirector that runs the sink as its own
    child, so ending it would leave the sink running. With no pid file held, the
    POSIX child IS the sink (this Python, started directly; no redirector there)
    and is terminated; on Windows nothing is ended. The words saying which."""
    try:
        state, _ = otel.pid_file_state(otel.pid_path(env))
    except SettingsRefused as exc:
        return f"and its pid file could not be checked, so it was not stopped ({exc})"
    if state == "alive":
        try:
            return f"so it was stopped by its pid file ({stop_sink(env)})"
        except SettingsRefused as exc:
            return f"and it could not be stopped by its pid file ({exc})"
    if is_posix():
        child.terminate()
        return "so it was stopped"
    return ("and it holds no pid file yet, so it was not stopped (alr otel stop ends it once it "
            "does)")


# --------------------------------------------------------------------------
# The sink's process identity: its start stamp, and a handle to end it through
# --------------------------------------------------------------------------

# Windows: OpenProcess access rights, WaitForSingleObject's "signalled" answer.
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
# macOS: proc_pidinfo's PROC_PIDTBSDINFO flavor, the size of its struct
# proc_bsdinfo, and the offset of pbi_start_tvsec (pbi_start_tvusec follows).
PROC_PIDTBSDINFO = 3
BSDINFO_SIZE = 136
BSDINFO_START = 120
# Linux: /proc/<pid>/stat's starttime is field 22, the 20th after the ")" that
# ends field 2 (the command name, which may itself hold spaces and parentheses).
STAT_START_FIELD = 19


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


def _kernel32() -> Any:
    """kernel32 through ctypes with the five functions ``stop`` uses typed
    (Windows only: the tests replace this with a fake, no kernel call made)."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)     # type: ignore[attr-defined]
    handle, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
    times = ctypes.POINTER(_FileTime)
    k.OpenProcess.argtypes, k.OpenProcess.restype = [dword, boolean, dword], handle
    k.TerminateProcess.argtypes, k.TerminateProcess.restype = [handle, ctypes.c_uint], boolean
    k.CloseHandle.argtypes, k.CloseHandle.restype = [handle], boolean
    k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [handle, dword], dword
    k.GetProcessTimes.argtypes = [handle, times, times, times, times]
    k.GetProcessTimes.restype = boolean
    return k


def _creation_time(k: Any, handle: Any) -> int | None:
    """The creation FILETIME of the process ``handle`` opens, as one integer."""
    times = [_FileTime() for _ in range(4)]
    if not k.GetProcessTimes(handle, *(ctypes.pointer(t) for t in times)):
        return None
    return (times[0].high << 32) | times[0].low


def _windows_start(pid: int) -> int | None:
    k = _kernel32()
    handle = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        return _creation_time(k, handle)
    finally:
        k.CloseHandle(handle)


def _proc_stat_start(pid: int) -> int | None:
    """Linux: ``/proc/<pid>/stat``'s starttime (clock ticks since boot)."""
    try:
        data = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return None
    fields = data[data.rfind(b")") + 1:].split()
    try:
        return int(fields[STAT_START_FIELD])
    except (IndexError, ValueError):
        return None


def _libproc_start(pid: int) -> int | None:
    """macOS: ``proc_pidinfo(PROC_PIDTBSDINFO)``'s start time, in microseconds."""
    import ctypes.util
    import struct

    try:
        lib = ctypes.CDLL(ctypes.util.find_library("proc") or "libproc.dylib")
        fn = lib.proc_pidinfo
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    fn.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(BSDINFO_SIZE)
    if fn(pid, PROC_PIDTBSDINFO, 0, buf, BSDINFO_SIZE) != BSDINFO_SIZE:
        return None
    sec, usec = struct.unpack_from("=QQ", buf.raw, BSDINFO_START)
    return sec * 1_000_000 + usec


def process_start(pid: int) -> int | None:
    """An opaque stamp of when process ``pid`` started: the same for one process at
    every read, another for a later process that reuses the pid; None when the
    process is gone or this OS gives no stamp. Windows: the creation time
    (GetProcessTimes); Linux: /proc's starttime; macOS: libproc's start time."""
    if not is_posix():
        return _windows_start(pid)
    if sys.platform == "darwin":
        return _libproc_start(pid)
    return _proc_stat_start(pid)


class _NotSignalled(Exception):
    """The re-check before the signal found the pid file no longer names that
    sink: the line saying what it found (no process was signalled)."""


def _recheck(path: Path, pid: int, start: int | None, *, by_pid: bool = True) -> None:
    """Immediately before the signal: the pid file is still held, still names
    ``pid``, still with the start stamp ``start``; and (``by_pid``) when ``start``
    is known, process ``pid`` has that stamp now (Windows checks the stamp on its
    handle instead). Raises ``_NotSignalled`` (the sink exited or another one took
    the file) or ``SettingsRefused`` (``pid`` is now another process than the sink
    that wrote the file)."""
    state, info = otel.pid_file_state(path)
    if state != "alive" or info is None:
        raise _NotSignalled(f"the sink (pid {pid}) exited before alr signalled it; no process "
                            "was signalled")
    if info["pid"] != pid or info.get(otel.START_KEY) != start:
        raise _NotSignalled(f"the pid file now names another process (pid {info['pid']}) than "
                            f"the sink (pid {pid}) it named a moment ago; no process was "
                            "signalled and the file was left as it is")
    if start is not None and by_pid:
        now = process_start(pid)
        if now is None:
            raise _NotSignalled(f"the sink (pid {pid}) exited before alr signalled it; no "
                                "process was signalled")
        if now != start:
            raise SettingsRefused(f"the sink's pid file {path} names pid {pid}, but that process "
                                  "started at another time than the sink that wrote the file; "
                                  "no process was signalled and nothing was changed")


def _signal_posix(path: Path, pid: int, start: int | None) -> None:
    """SIGTERM to the sink ``pid``, through a pidfd where the platform has one
    (Linux 5.3 and later): the pidfd is opened first, then ``_recheck``, then the
    signal goes through the pidfd, so it can reach only the process that was the
    sink at the re-check (a pidfd names one process; a pid can be reused).

    Elsewhere (macOS, an older Linux) there is no process handle: ``_recheck``
    compares the process's start stamp with the one the sink wrote, immediately
    before ``os.kill``. A residual window stays: the sink could exit and its pid be
    reused in the instant between that re-check and the signal. A pid file an
    older sink wrote carries no stamp, and is re-checked by its lock alone."""
    import signal

    opener = getattr(os, "pidfd_open", None)
    sender = getattr(signal, "pidfd_send_signal", None)
    fd = -1
    if opener is not None and sender is not None:
        try:
            fd = opener(pid)
        except ProcessLookupError:
            raise _NotSignalled(f"the sink (pid {pid}) exited before alr signalled it; no "
                                "process was signalled") from None
        except OSError:             # no pidfd on this kernel: the start-stamp re-check below
            fd = -1
    try:
        _recheck(path, pid, start)
        try:
            if fd >= 0:
                sender(fd, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass                    # it exited meanwhile: the wait below sees the lock drop
    finally:
        if fd >= 0:
            os.close(fd)


def _terminate_windows(path: Path, pid: int, start: int | None) -> None:
    """Windows: OpenProcess (terminate, synchronize, query) on ``pid``; then, the
    handle held, ``_recheck`` and a check that the HANDLE's process has the start
    stamp (creation time) the sink wrote; then TerminateProcess on that handle,
    and a wait of up to WAIT_S on it for the process to end. While the handle is
    open the pid cannot be reused, so the process ended is the one checked."""
    k = _kernel32()
    handle = k.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
                           False, pid)
    if not handle:
        _recheck(path, pid, start, by_pid=False)    # it exited, or another sink took the file
        raise SettingsRefused(f"alr could not open the sink's process (pid {pid}) to stop it; "
                              "no process was signalled and nothing was changed")
    try:
        _recheck(path, pid, start, by_pid=False)
        made = _creation_time(k, handle) if start is not None else None
        if start is not None and made is None:
            raise SettingsRefused(f"the start time of the sink's process (pid {pid}) could not "
                                  "be read, so alr cannot tell it is the sink; no process was "
                                  "signalled and nothing was changed")
        if start is not None and made != start:
            raise SettingsRefused(f"the sink's pid file {path} names pid {pid}, but that process "
                                  "started at another time than the sink that wrote the file; "
                                  "no process was signalled and nothing was changed")
        k.TerminateProcess(handle, 1)
        k.WaitForSingleObject(handle, int(WAIT_S * 1000))
    finally:
        k.CloseHandle(handle)


def stop_sink(env: Mapping[str, str]) -> str:
    """Stop the sink ``start`` ran, by its LOCKED pid file only (a file nobody holds
    is stale: removed, and no process is signalled), through a handle on its
    process where the OS has one (``_signal_posix``, ``_terminate_windows``); the
    line saying what happened."""
    path = otel.pid_path(env)
    state, info = otel.pid_file_state(path)
    if state == "none":
        return "no sink alr otel start ran is running"
    if state == "stale":
        return _stale_line(path)
    if info is None or info["pid"] == os.getpid():
        raise SettingsRefused(f"the sink's pid file {path} is held but does not name a sink "
                              "alr can stop; no process was signalled and nothing was changed")
    pid = info["pid"]
    start = info.get(otel.START_KEY)
    try:
        if not is_posix():
            _terminate_windows(path, pid, start)
        else:
            _signal_posix(path, pid, start)
    except _NotSignalled as exc:
        return str(exc)
    # Signalled: from here a busy check lock (another alr otel command checking the
    # sink) never ends stop; it says the sink was asked and the stop goes on.
    try:
        if not is_posix():
            return _after_windows(path, pid)
        return _after_posix(path, pid)
    except otel.CheckBusy as exc:
        return (f"asked the sink (pid {pid}) to stop; whether it stopped was not checked "
                f"({exc}); alr otel status tells")


def _after_posix(path: Path, pid: int) -> str:
    """POSIX, after the SIGTERM: wait up to WAIT_S for the lock to drop (the sink
    removes its pid file on a clean exit)."""
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        state, info = otel.pid_file_state(path)
        if state != "alive":
            return f"stopped the sink (pid {pid})"
        if info is not None and info["pid"] != pid:
            return _swapped_line(pid, info["pid"])
        time.sleep(POLL_S)
    return f"asked the sink (pid {pid}) to stop; it was still running after {WAIT_S:g} s"


def _stale_line(path: Path) -> str:
    """Remove the stale pid file ``path`` (no process is signalled); the line saying
    what happened: "removed" only when this stop removed it."""
    gone = otel.remove_stale(path)
    if gone == otel.STALE_REMOVED:
        return f"removed a stale pid file, {clean(path)}; no sink was running"
    if gone == otel.STALE_NONE:
        return "no sink alr otel start ran is running"
    if gone == otel.STALE_HELD:
        state, info = otel.pid_file_state(path)
        pid = f" (pid {info['pid']})" if state == "alive" and info else ""
        return (f"a sink took the pid file {clean(path)} meanwhile{pid}; no process was "
                "signalled and the file was left as it is")
    if gone == otel.STALE_LEFT:
        return (f"the stale pid file {clean(path)} could not be removed and was left as it "
                "is; no sink was running and no process was signalled")
    return (f"the pid file {clean(path)} changed while it was checked and was left as it is; "
            "no process was signalled")


def _swapped_line(pid: int, now: int) -> str:
    """The pid file names a different process from the one stop signalled (a sink
    started in between): that one is not stopped, and the file is left as it is."""
    return (f"asked the sink (pid {pid}) to stop; the pid file now names another process "
            f"(pid {now}) and was left as it is")


def _lock_dropped(path: Path, pid: int) -> tuple[int | None, str]:
    """Wait up to WAIT_S for the pid file's lock to drop; a pid file it leaves
    behind (stale) is removed. (None, note) when the lock dropped (or never holds
    this pid again), the note saying so when the stale file could not be removed;
    else the pid the file now names, if another process holds it (a sink that took
    the file meanwhile included), or ``pid`` itself when it is still held. A file
    found changed at its removal (STALE_CHANGED) is named in the note, not removed."""
    deadline = time.monotonic() + WAIT_S
    while True:
        state, info = otel.pid_file_state(path)
        if state == "stale":
            gone = otel.remove_stale(path)
            if gone == otel.STALE_LEFT:
                return None, (f"; the pid file it left, {clean(path)}, could not be removed "
                              "and was left as it is")
            if gone == otel.STALE_CHANGED:
                return None, (f"; the pid file {clean(path)} changed while it was checked and "
                              "was left as it is")
            if gone != otel.STALE_HELD:     # held: a sink took it; the next look names it
                return None, ""
        elif state != "alive":
            return None, ""
        elif info is not None and info["pid"] != pid:
            return info["pid"], ""
        if time.monotonic() >= deadline:
            return pid, ""
        time.sleep(POLL_S)


def _after_windows(path: Path, pid: int) -> str:
    """Windows, after ``_terminate_windows`` (TerminateProcess on the sink's handle,
    never CTRL_BREAK: the detached sink has no console, and a console break can
    reach the caller's own process group): wait up to WAIT_S for the lock to drop
    and remove the pid file the terminated sink leaves behind."""
    held, note = _lock_dropped(path, pid)
    if held is None:
        return f"stopped the sink (pid {pid}){note}"
    if held != pid:
        return _swapped_line(pid, held)
    return f"asked the sink (pid {pid}) to stop; it was still running after {WAIT_S:g} s"


def start(*, env: Mapping[str, str], home: Path, out: TextIO, port: int = DEFAULT_PORT) -> int:
    """``alr otel start``."""
    path = settings_path(env, home)
    read_settings(path)                         # refused before anything is made
    otel.refuse_linked_chain(env)               # never through a linked <state> or <state>/otel
    token = otel.sink_token(env)
    if not token:
        raise SettingsRefused(f"the sink token file {otel.token_path(env)} is empty; delete it "
                              "and run this again (it makes a new token)")
    with record_lock(env):              # the sink and the record change as one step
        out.write(f"alr otel start: {run_sink(env, port, token)}\n")
        changed, replaced = claim_settings(env, path, wanted(port, token))
        others = sorted(n for n in load_owned(env) if n != str(path))
    name = clean(path)
    out.write(f"alr otel start: set {_keys(changed)} in {name}\n" if changed
              else f"alr otel start: {name} already holds the four settings\n")
    if replaced:
        out.write(f"alr otel start: replaced your own value of {_keys(replaced)}\n")
    if others:
        out.write(f"alr otel start: the sink also serves {_files(others)}\n")
    out.write(f"alr otel start: {RESTART}\n")
    return 0


def _files(names: list[str]) -> str:
    """"1 other settings file, P" or "N other settings files, P, Q"."""
    many = "s" if len(names) != 1 else ""
    return f"{len(names)} other settings file{many}, {', '.join(clean(n) for n in names)}"


def stop(*, env: Mapping[str, str], home: Path, out: TextIO) -> int:
    """``alr otel stop``: detach this settings file (the one ``--home`` or
    ``CLAUDE_CONFIG_DIR`` names) and stop the sink when no other settings file is
    attached to it; under the record's lock, so a ``start`` meanwhile waits."""
    path = settings_path(env, home)
    with record_lock(env):
        attached = load_owned(env)
        others = sorted(n for n in attached if n != str(path))
        unattached = bool(others) and str(path) not in attached
        if unattached:
            out.write(f"alr otel stop: {clean(path)} was not attached to the sink, so nothing "
                      f"was restored; the sink still serves {_files(others)}\n")
        elif others:
            out.write(f"alr otel stop: the sink keeps running: it still serves "
                      f"{_files(others)} (run alr otel stop with {CONFIG_DIR_ENV} set to "
                      "that file's directory to detach it, and keep the same --home, or none, "
                      "as the start used)\n")
        else:
            out.write(f"alr otel stop: {stop_sink(env)}\n")
        existed = os.path.lexists(path)
        removed, left, restored = restore_settings(env, path)
    name = clean(path)
    if removed:
        out.write(f"alr otel stop: removed {_keys(removed)} from {name}\n")
    if existed and not os.path.lexists(path):
        out.write(f"alr otel stop: removed {name}: alr otel start created it and it is now "
                  "empty\n")
    if restored:
        out.write(f"alr otel stop: put back your own earlier value of {_keys(restored)} "
                  f"in {name}\n")
    if not removed and not restored and not unattached:
        out.write(f"alr otel stop: no setting alr set is left to remove in {name}\n")
    if left:
        out.write(f"alr otel stop: left {_keys(left)} in {name}: changed since alr set it\n")
    if not unattached:
        out.write(f"alr otel stop: {RESTART}\n")
    return 0


# Claude Code's managed settings file (read-only here), by OS, each with its
# ``managed-settings.d/*.json`` drop-ins, merged after it in name order, ``env``
# key by key. None where alr does not look (Windows).
MANAGED_SETTINGS = {
    "linux": Path("/etc/claude-code/managed-settings.json"),
    "darwin": Path("/Library/Application Support/ClaudeCode/managed-settings.json"),
}
MANAGED_SETTINGS_PATH = MANAGED_SETTINGS.get("linux" if sys.platform.startswith("linux")
                                             else sys.platform)
DROP_IN_DIR = "managed-settings.d"
# The file Claude Code keeps server-managed settings in, beside the user settings
# (its format is not documented: alr only notes that it is there).
REMOTE_SETTINGS_FILE = "remote-settings.json"


class _Unreadable(Exception):
    """A managed settings file alr could not read as a JSON object."""


def _read_managed(path: Path) -> dict[str, Any] | None:
    """A managed settings file's object; None when it does not exist. Read-only and
    never blocking on a FIFO; anything not a readable JSON object with an object
    ``env`` raises ``_Unreadable``."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError:
        raise _Unreadable from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SETTINGS_BYTES:
            raise _Unreadable
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(MAX_SETTINGS_BYTES + 1)
        value = json.loads(data.decode("utf-8").lstrip("\ufeff"))
    except (OSError, ValueError, RecursionError):
        raise _Unreadable from None
    finally:
        if fd >= 0:
            os.close(fd)
    if not isinstance(value, dict) or not isinstance(value.get("env", {}), dict):
        raise _Unreadable
    return value


def _is_telemetry(key: str) -> bool:
    return key.startswith(OTEL_PREFIX) or key == TELEMETRY_ENV


def managed_telemetry(base: Path) -> tuple[dict[str, Path], list[Path]]:
    """The telemetry keys the managed settings set, each with the file whose value
    wins (the base file, then its drop-ins in name order, key by key), and the
    files that cannot be read (never taken as "not managed")."""
    files = [base]
    unreadable: list[Path] = []
    try:
        with os.scandir(base.parent / DROP_IN_DIR) as entries:
            files += sorted((Path(e.path) for e in entries if e.name.endswith(".json")),
                            key=lambda p: p.name)
    except FileNotFoundError:
        pass
    except OSError:
        unreadable.append(base.parent / DROP_IN_DIR)
    found: dict[str, Path] = {}
    for path in files:
        try:
            value = _read_managed(path)
        except _Unreadable:
            unreadable.append(path)
            continue
        for key in (value or {}).get("env", {}):
            if isinstance(key, str) and _is_telemetry(key):
                found[key] = path
    return found, unreadable


def _sink_line(env: Mapping[str, str]) -> str:
    path = otel.pid_path(env)
    try:
        state, info = otel.pid_file_state(path)
    except otel.CheckBusy:
        return "sink: not checked: another alr otel command is checking the sink; try again"
    except SettingsRefused as exc:
        return (f"sink: not checked: its pid file {clean(path)} is not a regular file of "
                f"yours, or cannot be opened ({exception_detail(exc)})")
    if state == "alive":
        return (f"sink: running (pid {info['pid']}) at {shown_address(info['port'])}" if info
                else "sink: running (its pid file is held but not in the shape the sink writes)")
    if state == "stale":
        return f"sink: not running (a stale pid file is left: {clean(path)}; alr otel start replaces it)"
    return "sink: not running"


def _key_line(key: str, block: Mapping[str, Any], owned: Mapping[str, str]) -> str:
    if key not in block:
        return f"{key}: missing"
    if key in owned:
        return f"{key}: set by alr" if block[key] == owned[key] else f"{key}: set by alr, then changed"
    return f"{key}: set by you (not by alr)"


def status(*, env: Mapping[str, str], home: Path, out: TextIO) -> int:
    """``alr otel status``: read-only, one line each; never the token, never a
    value. Exit 1 only when the settings file cannot be read."""
    path = settings_path(env, home)
    lines = [f"alr otel status: settings file {clean(path)}"]
    kit_dir = home / ".claude"
    if env.get(CONFIG_DIR_ENV) and path.parent != kit_dir:
        lines.append(f"{CONFIG_DIR_ENV} is set: alr install claude-code wrote its hooks under "
                     f"{clean(kit_dir)}, which Claude Code does not read while "
                     f"{CONFIG_DIR_ENV} points elsewhere")
    lines.append(_sink_line(env))
    code = 0
    block: dict[str, Any] = {}
    try:
        value = read_settings(path)
        block = dict((value or {}).get("env") or {})
    except SettingsRefused as exc:
        lines.append(f"settings: {clean(path)} cannot be read as one JSON object of yours "
                     f"({exception_detail(exc)}); it was left as it is (alr otel start names "
                     "the reason)")
        code = 1
    owned: Mapping[str, str] = {}
    try:
        homes = load_owned(env)
    except SettingsRefused as exc:
        lines.append(f"settings: the record of what alr set, {clean(owned_path(env))}, cannot "
                     f"be read ({exception_detail(exc)}); no key is shown as set by alr")
    else:
        owned = homes.get(str(path), {}).get(OWNED, {})
        # every settings file alr otel start attached to this sink, this one marked
        lines += [f"attached: {clean(n)}" + (" (this settings file)" if n == str(path) else "")
                  for n in sorted(homes)] or ["attached: no settings file (alr otel start "
                                              "attaches one)"]
    if code == 0:
        lines += [_key_line(key, block, owned) for key in SETTINGS_KEYS]
    base = MANAGED_SETTINGS_PATH
    if base is None:
        lines.append("managed settings: not checked on this OS")
    else:
        found, unreadable = managed_telemetry(base)
        lines += [f"managed settings: {clean(p)} cannot be read; it may set these variables"
                  for p in unreadable]
        lines += [f"managed settings: {clean(p)} sets {key}; managed settings win over alr's"
                  for key, p in sorted(found.items())]
        if not found and not unreadable:
            lines.append(f"managed settings: none set these variables ({clean(base)} and its "
                         f"{DROP_IN_DIR})")
    remote = path.parent / REMOTE_SETTINGS_FILE
    if os.path.lexists(remote):
        lines.append(f"remote settings: {clean(remote)} is present: your settings may be managed "
                     "by your organization (server-managed settings); check with /status")
    lines += [f"environment: {key} is set in this shell and differs from the settings file"
              for key, val in sorted(shell_telemetry(env).items()) if block.get(key) != val]
    url = block.get(ENDPOINT_KEY)
    if isinstance(url, str) and url:
        lines += otel_probe.probe(url)
    else:
        lines.append(f"otel-sink: not probed: the settings file names no {ENDPOINT_KEY}")
    out.writelines(clean(line) + "\n" for line in lines)
    return code
