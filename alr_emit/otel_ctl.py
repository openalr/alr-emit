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


# The ownership record: {settings file path: {key: the value alr wrote}}, and
# under PRIOR {settings file path: {key: the user's own value alr replaced}}
# (no settings path is named PRIOR: each ends in SETTINGS_FILE), and under
# CREATED the settings files alr made (stop removes one its removal empties).
OWNED_FILE = "settings-owned.json"
PRIOR = "prior"
CREATED = "created"


def owned_path(env: Mapping[str, str]) -> Path:
    """``<state>/otel/settings-owned.json``, beside the sink's token."""
    return otel.token_path(env).parent / OWNED_FILE


def _keyed(value: Any, *, strings: bool) -> bool:
    """A JSON object of the four keys only (each a string when ``strings``)."""
    return isinstance(value, dict) and all(
        key in SETTINGS_KEYS and (isinstance(val, str) or not strings)
        for key, val in value.items())


def _record_entry(name: Any, value: Any) -> bool:
    """One top-level entry of the ownership record, in the shape alr writes."""
    if name == PRIOR:
        return isinstance(value, dict) and all(
            isinstance(k, str) and _keyed(v, strings=False) for k, v in value.items())
    if name == CREATED:
        return isinstance(value, list) and all(isinstance(p, str) for p in value)
    return isinstance(name, str) and _keyed(value, strings=True)


def load_owned(env: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """The ownership record; {} when there is none. A record alr cannot read (a
    link, not JSON, not the shape alr writes) raises ``SettingsRefused``: alr
    then claims no key, so it removes none."""
    path = owned_path(env)
    otel.refuse_linked_chain(env)
    if not _my_file(path):
        return {}
    try:
        value = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        value = None
    if not isinstance(value, dict) or not all(
            _record_entry(k, v) for k, v in value.items()):
        raise SettingsRefused(f"the record of what alr set, {path}, cannot be read; alr "
                              "removes no setting without it (delete it to start afresh)")
    return value


def save_owned(env: Mapping[str, str], record: Mapping[str, Mapping[str, str]]) -> None:
    """Write the ownership record atomically, 0600, never through a link."""
    path = owned_path(env)
    otel.refuse_linked_chain(env)
    otel.private_dir(path.parent)
    _my_file(path)
    atomicfile.write_atomic(path, json.dumps(record, indent=2, sort_keys=True) + "\n",
                            mode=0o600)


def claim_settings(env: Mapping[str, str], path: Path,
                   want: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Set ``want`` in the settings file and record which keys alr set: (the keys
    set, the keys whose own value was replaced). The record is written first, so
    a key in the file is never alr's without its record; nothing is written
    when nothing changes. A user's own value alr replaces is kept in the record
    (under PRIOR) for ``stop`` to put back."""
    value = read_settings(path)
    record = load_owned(env)
    name = str(path)
    new, mine, changed, replaced = merge(value or {}, want, record.get(name, {}))
    block = (value or {}).get("env") or {}
    prior = {k: v for k, v in record.get(PRIOR, {}).get(name, {}).items() if k in mine}
    prior.update({k: block[k] for k in replaced})
    made = bool(mine) and ((value is None and bool(changed)) or name in record.get(CREATED, []))
    updated = _with_created(
        _with_entry(_with_entry(record, None, name, mine), PRIOR, name, prior), name, made)
    if updated != record:
        save_owned(env, updated)
    if changed:
        write_settings(path, new)
    return changed, replaced


def _with_entry(record: Mapping[str, Any], table: str | None, name: str,
                entry: Mapping[str, Any]) -> dict[str, Any]:
    """``record`` with ``name``'s entry (at the top, or in ``table``) set to
    ``entry``, or dropped when ``entry`` is empty; an emptied table goes too."""
    new = dict(record)
    inner = new if table is None else dict(new.get(table, {}))
    if entry:
        inner[name] = dict(entry)
    else:
        inner.pop(name, None)
    if table is not None:
        if inner:
            new[table] = inner
        else:
            new.pop(table, None)
    return new


def _with_created(record: Mapping[str, Any], name: str, made: bool) -> dict[str, Any]:
    """``record`` with ``name`` listed under CREATED when ``made``, else not."""
    new = dict(record)
    paths = sorted({p for p in new.get(CREATED, []) if p != name} | ({name} if made else set()))
    if paths:
        new[CREATED] = paths
    else:
        new.pop(CREATED, None)
    return new


def release_settings(env: Mapping[str, str], path: Path) -> tuple[list[str], list[str]]:
    """``restore_settings`` without the keys put back: (removed, left because changed)."""
    removed, left, _ = restore_settings(env, path)
    return removed, left


def restore_settings(env: Mapping[str, str],
                     path: Path) -> tuple[list[str], list[str], list[str]]:
    """Take out the keys alr set whose values are unchanged: (removed, left because
    changed, given back the user's own earlier value). The file is written only
    when a key goes, and removed instead when alr created it and the removal
    leaves it an empty object; the record forgets the file either way (a changed
    key is no longer alr's)."""
    value = read_settings(path)
    record = load_owned(env)
    name = str(path)
    owned = record.get(name, {})
    removed: list[str] = []
    left: list[str] = []
    restored: list[str] = []
    if value is not None and owned:
        new, removed, left, restored = unmerge(value, owned, record.get(PRIOR, {}).get(name, {}))
        if (removed or restored) and not new and name in record.get(CREATED, []):
            if _my_file(path):
                os.unlink(path)
        elif removed or restored:
            write_settings(path, new)
    updated = _with_created(
        _with_entry(_with_entry(record, None, name, {}), PRIOR, name, {}), name, False)
    if updated != record:
        save_owned(env, updated)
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
    child.terminate()
    raise SettingsRefused(f"the sink did not answer within {WAIT_S:g} s, so it was stopped (see "
                          f"{otel.log_path(env)}); nothing was changed")


def stop_sink(env: Mapping[str, str]) -> str:
    """Stop the sink ``start`` ran, by its LOCKED pid file only (a file nobody holds
    is stale: removed, and no process is signalled); the line saying what happened."""
    import signal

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
    if not is_posix():
        return _stop_windows(path, pid)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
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
    the file meanwhile included), or ``pid`` itself when it is still held."""
    deadline = time.monotonic() + WAIT_S
    while True:
        state, info = otel.pid_file_state(path)
        if state == "stale":
            gone = otel.remove_stale(path)
            if gone == otel.STALE_LEFT:
                return None, (f"; the pid file it left, {clean(path)}, could not be removed "
                              "and was left as it is")
            if gone != otel.STALE_HELD:     # held: a sink took it; the next look names it
                return None, ""
        elif state != "alive":
            return None, ""
        elif info is not None and info["pid"] != pid:
            return info["pid"], ""
        if time.monotonic() >= deadline:
            return pid, ""
        time.sleep(POLL_S)


def _stop_windows(path: Path, pid: int) -> str:
    """Windows: one ``SIGTERM`` (TerminateProcess) to the pid the LOCKED pid file
    names, never CTRL_BREAK (the detached sink has no console, and a console break
    can reach the caller's own process group); then wait up to WAIT_S for the lock
    to drop and remove the pid file the terminated sink leaves behind."""
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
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
    out.write(f"alr otel start: {run_sink(env, port, token)}\n")
    changed, replaced = claim_settings(env, path, wanted(port, token))
    name = clean(path)
    out.write(f"alr otel start: set {_keys(changed)} in {name}\n" if changed
              else f"alr otel start: {name} already holds the four settings\n")
    if replaced:
        out.write(f"alr otel start: replaced your own value of {_keys(replaced)}\n")
    out.write(f"alr otel start: {RESTART}\n")
    return 0


def stop(*, env: Mapping[str, str], home: Path, out: TextIO) -> int:
    """``alr otel stop``."""
    path = settings_path(env, home)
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
    if not removed and not restored:
        out.write(f"alr otel stop: no setting alr set is left to remove in {name}\n")
    if left:
        out.write(f"alr otel stop: left {_keys(left)} in {name}: changed since alr set it\n")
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
        owned = load_owned(env).get(str(path), {})
    except SettingsRefused as exc:
        lines.append(f"settings: the record of what alr set, {clean(owned_path(env))}, cannot "
                     f"be read ({exception_detail(exc)}); no key is shown as set by alr")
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
