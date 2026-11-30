"""``alr install`` / ``alr uninstall``: wire the emitters into a harness.

Every install is shown before it is applied:

- ``alr install <harness>`` prints the plan (each file and a diff) and
  changes nothing; ``--yes`` applies it.
- Before a file is changed, a copy is kept beside it
  (``<file>.alr-backup-<UTC time>``).
- Install edits the file's text in its own style (indent, newlines,
  inline objects, non-ASCII), so the diff shows only what is added.
  Uninstall gives the file back byte for byte when it is unchanged since
  the install; otherwise it cuts out only the kit's entries.
- Every hook the kit adds runs ``alr hook <harness> ...``, which hands
  the event to that harness's emitter. That command prefix is the kit's
  mark: ``alr uninstall`` removes exactly the hooks that start with it
  and leaves every other hook alone.
- Records are never touched by ``uninstall``; ``--purge`` deletes only the
  named harness's records from the shared file (see ``alr_emit.purge``).

- A file the kit adds whole (Grok's hook file, Claude Code's ``/alr-tag``
  command, the Hermes plugin, each harness's ``/alr-plan`` and ``/alr-prices``
  files) is written
  only where no file is, and removed only while it is unchanged since the
  install.
- What the kit cannot do safely (add the SDK call to your code) it prints
  as steps instead.
- Hermes (rc-0.1c): ``alr install hermes --yes`` does the
  whole install through Hermes's own CLI and package manager: it checks
  that terminal Hermes is there, copies the plugin with ``alr-emit`` pinned
  in its ``python_dependencies``, keeps the wheel in a kit-owned directory,
  runs ``hermes plugins enable alr-emit`` with ``UV_FIND_LINKS`` naming that
  directory (with no wheel at hand, a PyPI install, it keeps none and lets
  Hermes's package manager fetch the pinned alr-emit from PyPI), restarts a running gateway, and proves the load (alr-emit imports
  and the installed plugin's ``register`` runs under Hermes). It never runs
  pip. ``alr check`` reports a Hermes plugin that is not enabled or cannot
  load.

``--home DIR`` runs everything against another home directory (a
scratch one for a trial). Nothing here opens a network connection; the
one process the kit starts is Hermes's own ``hermes`` launcher
(``_run_hermes``), whose package manager may fetch what Hermes itself needs.
"""

from __future__ import annotations

import difflib
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import urllib.parse
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, TextIO

from alr_emit import atomicfile, jsonedit, paths
from alr_emit.display import Lines, clean, exception_detail
from alr_emit.jsonl import check_depth, not_unicode
from alr_emit.sink import ENV_SINK, sink_lock_path

# Every hook command the kit adds starts with these words; a command that
# does is the kit's to remove, and anything else is the user's.
MARK = ("alr", "hook")


class KitError(Exception):
    """An install or uninstall that cannot go ahead."""


@dataclass
class Change:
    """One file the kit would write: its text before and after."""

    path: Path
    before: str | None          # None: the file does not exist yet
    after: str | None           # None: the file would be deleted
    summary: str
    # (home, key, "record" | "forget", file created, containers created):
    # what apply() notes for uninstall
    state: tuple[Path, str, str, bool, list[list[str]]] | None = None
    # directories (relative to home) this change creates, noted for uninstall
    created_dirs: list[str] = field(default_factory=list)
    # directories to remove after a delete, deepest first, while they are empty
    prune_dirs: list[Path] = field(default_factory=list)
    # False only to delete a file exactly as the kit wrote it: nothing to keep
    backup: bool = True
    # False: leave the file as it is and only update the kit's state
    write: bool = True

    def diff(self) -> str:
        a = [] if self.before is None else self.before.splitlines(keepends=True)
        b = [] if self.after is None else self.after.splitlines(keepends=True)
        name = clean(self.path)      # one line however the path is spelt
        # Each diff line shown ``clean`` and ended by one newline: the file's own
        # line ending (CRLF from a Windows editor, a lone CR) is never printed raw,
        # and a hidden character in a line is ``?``.
        return "".join(clean(line.rstrip("\r\n")) + "\n"
                       for line in difflib.unified_diff(a, b, f"{name} (now)", f"{name} (after)"))


@dataclass
class Step:
    """A command the kit runs around a plan's file changes (Hermes's own CLI)."""

    label: str                  # what the preview says it would do
    run: Callable[[TextIO], None]   # raises KitError when it fails


@dataclass
class Plan:
    harness: str
    action: str                 # "install" | "uninstall"
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    pre: list[Step] = field(default_factory=list)     # run before the file changes
    post: list[Step] = field(default_factory=list)    # run after them
    # Why ``--yes`` must refuse before anything is written (e.g. no Hermes)
    blocker: str | None = None

    @property
    def empty(self) -> bool:
        return not self.changes and not self.pre and not self.post


@dataclass
class Harness:
    """How to install into, and uninstall from, one harness."""

    name: str
    title: str
    install: Callable[[Path], Plan]
    uninstall: Callable[[Path], Plan]


# --------------------------------------------------------------------------
# JSON hook files (the shape Claude Code's settings.json uses)
# --------------------------------------------------------------------------

def read_exact(path: Path) -> str | None:
    """A file's text exactly as stored (CRLF, BOM and all); None if it is missing."""
    if not path.exists():
        return None
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise KitError(f"{path} is not UTF-8 text; fix it by hand first") from exc


def json_value(path: Path, text: str) -> dict[str, Any]:
    try:
        value = json.loads(text.lstrip("\ufeff")) if text.strip() else {}
    except ValueError as exc:
        raise KitError(f"{path} is not valid JSON; fix it by hand first ({exception_detail(exc)})") from exc
    if not isinstance(value, dict):
        raise KitError(f"{path} does not hold a JSON object; fix it by hand first")
    return value


def hook_command(harness: str, args: str = "") -> str:
    """The command a kit hook runs: ``alr hook <harness> [args]``."""
    return " ".join([*MARK, harness, args]).rstrip()


def is_marked(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("command"), str) and (
        tuple(entry["command"].split()[:2]) == MARK)


def kit_group(spec: str | tuple[str, str]) -> dict[str, Any]:
    """An event's kit hook group: from its command, or (command, matcher) for
    an event whose groups are matched (Claude Code's UserPromptExpansion)."""
    command, matcher = (spec, None) if isinstance(spec, str) else spec
    group: dict[str, Any] = {} if matcher is None else {"matcher": matcher}
    group["hooks"] = [{"type": "command", "command": command}]
    return group


def missing_dirs(home: Path, path: Path) -> list[str]:
    """The parents of ``path`` under ``home`` that do not exist yet, outermost first."""
    out = []
    for parent in reversed(path.relative_to(home).parents[:-1]):
        if not (home / parent).exists():
            out.append(parent.as_posix())
    return out


def _home_relative(d: Any) -> bool:
    """``d`` is a plain relative path inside home: not empty, not absolute
    (on any platform: no root, no drive) and with no ``..`` part."""
    if not isinstance(d, str) or not d or "\0" in d:
        return False
    win = PureWindowsPath(d)
    if PurePosixPath(d).is_absolute() or win.drive or win.root:
        return False
    parts = PurePosixPath(d.replace("\\", "/")).parts
    return bool(parts) and ".." not in parts and parts != (".",)


def prune_list(home: Path, entry: Any) -> list[Path]:
    """The directories an install created, deepest first, as recorded in
    state; an absolute or ``..`` entry (never one the kit records) is dropped."""
    dirs = entry.get("created_dirs") if isinstance(entry, dict) else None
    if not isinstance(dirs, list):
        return []
    return [home / d for d in sorted((d for d in dirs if _home_relative(d)),
                                     key=lambda d: d.count("/"), reverse=True)]


def backup_of(path: Path, recorded: Any) -> Path | None:
    """The settings backup recorded in state, only when it is a sibling of
    ``path`` named ``<name>.alr-backup-*`` (the only kind the kit makes) and is
    itself a regular file: a symbolic link there (to a file outside, or
    dangling) is refused by ``lstat``, so nothing is read or written through it."""
    if not isinstance(recorded, str) or not recorded or "\0" in recorded:
        return None
    backup = Path(os.path.abspath(recorded))
    if backup.parent != Path(os.path.abspath(path)).parent:
        return None
    prefix = f"{path.name}.alr-backup-"
    if not backup.name.startswith(prefix) or len(backup.name) == len(prefix):
        return None
    try:
        if not stat.S_ISREG(os.lstat(backup).st_mode):
            return None
    except OSError:
        return None
    return backup


def events_to_add(value: dict[str, Any], events: dict[str, Any]) -> list[str]:
    """The events not wired yet; refuses a ``hooks`` shape it cannot extend."""
    hooks = value.get("hooks", {})
    if not isinstance(hooks, dict):
        raise KitError("'hooks' is not an object; fix it by hand first")
    todo = []
    for event in events:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise KitError(f"hooks.{event} is not a list; fix it by hand first")
        if not any(is_marked(h) for g in groups if isinstance(g, dict)
                   for h in (g.get("hooks") if isinstance(g.get("hooks"), list) else [])):
            todo.append(event)
    return todo


def _kit_shape(spec: str | tuple[str, str]) -> list[tuple[Any, str]]:
    group = kit_group(spec)
    return [(group.get("matcher"), group["hooks"][0]["command"])]


def stale_events(value: dict[str, Any], events: dict[str, Any]) -> list[str]:
    """The events wired by an older kit: their kit hooks are not exactly the
    current one (another command or matcher, e.g. rc-0.1a's ``alr-tag``-only
    matcher), so an install refreshes them."""
    hooks = value.get("hooks", {})
    stale = []
    for event, spec in events.items():
        groups = hooks.get(event, []) if isinstance(hooks, dict) else []
        if not isinstance(groups, list):
            continue
        found = [(g.get("matcher"), h["command"]) for g in groups if isinstance(g, dict)
                 for h in (g.get("hooks") if isinstance(g.get("hooks"), list) else [])
                 if is_marked(h)]
        if found and found != _kit_shape(spec):
            stale.append(event)
    return stale


def refresh_hooks_text(text: str, events: dict[str, Any], stale: list[str]) -> str:
    """``text`` with each stale event's kit hooks cut out and the current kit
    group put in their place (first in the event's list, as an install does);
    the user's hooks in that event are left as they are."""
    style = jsonedit.detect_style(text)
    for event in stale:
        while True:
            groups = jsonedit.parse(text).get("hooks").get(event)
            cut = None
            for g_index, group in enumerate(groups.items):
                inner = group.get("hooks") if group.kind == "object" else None
                if inner is None or inner.kind != "array":
                    continue
                marked = [i for i, h in enumerate(inner.items)
                          if h.kind == "object" and is_marked(_plain(h))]
                if marked:
                    cut = ((groups, g_index) if len(marked) == len(inner.items)
                           else (inner, marked[0]))
                    break
            if cut is None:
                break
            text = jsonedit.remove_child(text, *cut)
        groups = jsonedit.parse(text).get("hooks").get(event)
        text = jsonedit.append_item(text, groups, kit_group(events[event]), style)
    return text


def add_hooks_text(text: str, events: dict[str, Any],
                   todo: list[str]) -> tuple[str, list[list[str]]]:
    """``text`` with one kit hook group added per event in ``todo``, in the file's style.

    Also returns the containers the kit created (``["hooks"]``,
    ``["hooks", event]``), so an uninstall removes those and only those.
    """
    style = jsonedit.detect_style(text)
    created: list[list[str]] = []
    for event in todo:
        root = jsonedit.parse(text)
        hooks = root.get("hooks")
        group = kit_group(events[event])
        if hooks is None:
            text = jsonedit.add_member(text, root, "hooks", {event: [group]}, style)
            created += [["hooks"], ["hooks", event]]
            continue
        groups = hooks.get(event)
        if groups is None:
            text = jsonedit.add_member(text, hooks, event, [group], style)
            created.append(["hooks", event])
        else:
            text = jsonedit.append_item(text, groups, group, style)
    return text, created


def _next_kit_cut(root: jsonedit.Node,
                  created: list[list[str]] | None) -> tuple[jsonedit.Node, int] | None:
    """The next container/index to cut: a kit hook, or a group/event/hooks left empty by one.

    An event list or the ``hooks`` object goes only if the install created it
    (``created``); with no record of the install (None), one left empty goes.
    """

    def kit_made(path: list[str]) -> bool:
        return created is None or path in created

    hooks = root.get("hooks")
    if hooks is None or hooks.kind != "object":
        return None
    for e_index, (_, groups) in enumerate(hooks.members):
        if groups.kind != "array":
            continue
        for g_index, group in enumerate(groups.items):
            inner = group.get("hooks") if group.kind == "object" else None
            if inner is None or inner.kind != "array" or not inner.items:
                continue
            marked = [i for i, h in enumerate(inner.items)
                      if h.kind == "object" and is_marked(_plain(h))]
            if not marked:
                continue
            event = hooks.members[e_index][0]
            if len(marked) == len(inner.items):       # only kit hooks: the whole group goes
                if len(groups.items) == 1 and kit_made(["hooks", event]):   # ... and the event
                    if len(hooks.members) == 1 and kit_made(["hooks"]):      # ... and "hooks"
                        return root, [k for k, _ in root.members].index("hooks")
                    return hooks, e_index
                return groups, g_index
            return inner, marked[0]
    return None


def _plain(node: jsonedit.Node) -> dict[str, Any]:
    return {k: v.value for k, v in node.members if v.kind == "scalar"}


def remove_hooks_text(text: str, created: list[list[str]] | None = None) -> tuple[str, int]:
    """``text`` without the kit's hooks (and the containers the install created for them)."""
    cuts = 0
    while True:
        cut = _next_kit_cut(jsonedit.parse(text), created)
        if cut is None:
            return text, cuts
        container, index = cut
        text = jsonedit.remove_child(text, container, index)
        cuts += 1


def count_kit_hooks(value: dict[str, Any]) -> int:
    hooks = value.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    return sum(1 for groups in hooks.values() if isinstance(groups, list)
               for g in groups if isinstance(g, dict) and isinstance(g.get("hooks"), list)
               for h in g["hooks"] if is_marked(h))


# What install did, so uninstall can give the file back exactly.


def hermes_wheels_dir(home: Path) -> Path:
    return paths.kit_dir(home) / "hermes-wheels"


def load_state(home: Path) -> dict[str, Any]:
    """The kit's state, ``{}`` when it has none. A state file that exists but
    cannot be read is an error naming it: read as empty, it would make the kit
    forget what it wrote (and an uninstall would leave those files behind)."""
    path = paths.kit_dir(home) / "state.json"
    try:
        text = check_depth(path.read_text(encoding="utf-8"))
        data = json.loads(text)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise KitError(f"{path}: cannot read the kit's state ({exc.strerror or exception_detail(exc)}); "
                       "fix or remove that file") from exc
    except (ValueError, RecursionError):      # not UTF-8, not JSON, or too deep
        data = None
    if not isinstance(data, dict):
        raise KitError(f"{path}: the kit's state is not a JSON object; "
                       "fix or remove that file")
    if not_unicode(text, data):     # no later save could write it back
        raise KitError(f"{path}: the kit's state holds text that is not valid Unicode; "
                       "fix or remove that file")
    return data


def prune(directories: list[Path]) -> None:
    """Remove each directory, deepest first as given, while it is empty."""
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass


def save_state(home: Path, state: dict[str, Any]) -> None:
    """Write the kit's state; with nothing left to note, remove the file and,
    while they are empty, its directories (``kit`` and, by default, ``.alr-emit``;
    under ``ALR_EMIT_HOME``, the home's subdirectory and ``kit``)."""
    path = paths.kit_dir(home) / "state.json"
    if not state:
        path.unlink(missing_ok=True)
        prune([path.parent, path.parent.parent])
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # atomic and 0600, an existing (older, umask-mode) file too: every
    # uninstall decision trusts what it holds
    written = atomicfile.write_atomic(path, json.dumps(state, indent=2, sort_keys=True) + "\n",
                                      mode=0o600)
    os.chmod(written, 0o600)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_hook_plans(name: str, relpath: str, events: dict[str, str | tuple[str, str]]):
    """Install/uninstall planners for a harness configured by a JSON hook file.

    Install splices the kit's hook groups into the file's text in its own
    style, so the diff shows only the added lines. Uninstall gives the file
    back byte for byte when it is unchanged since the install (the backup,
    or no file if the install created it); otherwise it cuts out only the
    kit's entries.
    """
    key = f"{name}:{relpath}"

    def install(home: Path) -> Plan:
        path = home / relpath
        before = read_exact(path)
        plan = Plan(name, "install")
        if before is None:
            todo = list(events)
            after = json.dumps({"hooks": {e: [kit_group(events[e])] for e in todo}},
                               indent=2, ensure_ascii=False) + "\n"
        else:
            value = json_value(path, before)
            todo = events_to_add(value, events)
            stale = stale_events(value, events)
            if not todo and not stale:
                plan.notes.append(f"{path}: already installed")
                return plan
            try:
                after = refresh_hooks_text(before, events, stale)
                after, made = add_hooks_text(after, events, todo)
            except jsonedit.JsonEditError as exc:
                raise KitError(f"{path}: cannot edit it ({exception_detail(exc)}); "
                               "fix it by hand first") from exc
        if before is None:
            made = [["hooks"], *(["hooks", e] for e in todo)]
            stale = []
        summary = "; ".join(part for part in (
            f"add hooks: {', '.join(todo)}" if todo else "",
            f"refresh hooks from an older install: {', '.join(stale)}" if stale else "") if part)
        # A file the kit created and nobody changed since: no copy to keep.
        entry = load_state(home).get(key)
        kit_own = (before is not None and isinstance(entry, dict) and bool(entry.get("created"))
                   and entry.get("written_sha256") == sha256_text(before))
        plan.changes.append(Change(path, before, after, summary,
                                   state=(home, key, "record", before is None, made),
                                   created_dirs=missing_dirs(home, path), backup=not kit_own))
        return plan

    def uninstall(home: Path) -> Plan:
        path = home / relpath
        before = read_exact(path)
        plan = Plan(name, "uninstall")
        if before is None:
            plan.notes.append(f"{path}: not there; nothing to remove")
            return plan
        entry = load_state(home).get(key)
        forget = (home, key, "forget", False, [])
        if isinstance(entry, dict) and entry.get("written_sha256") == sha256_text(before):
            if entry.get("created"):
                plan.changes.append(Change(path, before, None,
                                           "delete the file the install created", state=forget,
                                           prune_dirs=prune_list(home, entry), backup=False))
                return plan
            backup = backup_of(path, entry.get("backup"))
            original = read_exact(backup) if backup else None
            if original is not None:
                plan.changes.append(Change(path, before, original,
                                           f"restore it exactly as before the install ({backup})",
                                           state=forget))
                return plan
        removed = count_kit_hooks(json_value(path, before))
        if not removed:
            plan.notes.append(f"{path}: nothing of the kit's to remove")
            return plan
        try:
            made = entry.get("created_containers") if isinstance(entry, dict) else None
            after, _ = remove_hooks_text(before, made if isinstance(made, list) else None)
        except jsonedit.JsonEditError as exc:
            raise KitError(f"{path}: cannot edit it ({exception_detail(exc)}); fix it by hand first") from exc
        created = isinstance(entry, dict) and entry.get("created")
        if created and json_value(path, after) == {}:
            plan.changes.append(Change(path, before, None,
                                       "delete the file the install created (now empty)",
                                       state=forget, prune_dirs=prune_list(home, entry)))
        else:
            plan.changes.append(Change(path, before, after,
                                       f"remove {removed} hook(s) the kit added", state=forget))
        return plan

    return install, uninstall


# --------------------------------------------------------------------------
# The harnesses
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Files the kit owns outright (a hook file, a command stub, a plugin)
# --------------------------------------------------------------------------

def owned_file_plans(name: str, files: Callable[[], dict[str, str]], base: Path | None = None):
    """Install/uninstall planners for whole files the kit adds (relative path -> text).

    The paths are relative to the home directory, or to ``base`` when given
    (a harness directory named on the command line, which must exist); the
    kit's state stays under the home directory either way.

    Install writes a file only where none is; a file already there is the
    user's and is left alone, named in the plan. Uninstall deletes a file
    the kit wrote while it is unchanged, then the directories the install
    created, while they are empty; a file edited since is left in place.
    """

    def root_of(home: Path) -> Path:
        if base is None:
            return home
        if not base.is_dir():
            raise KitError(f"{base} is not a directory; name an existing one")
        return base

    def frame_of(path: Path, home: Path) -> Path:
        """The directory a file's state is noted against: the home directory
        when the file lies under it, however it was reached (so
        --hermes-home ~/.hermes and the default are one install), else the
        named directory."""
        if base is None:
            return home
        resolved = home.expanduser().resolve()
        return resolved if path.is_relative_to(resolved) else base

    def key_of(path: Path, frame: Path, home: Path) -> str:
        # Relative to the home directory, or the full path elsewhere, so two
        # named directories never share an entry.
        if frame == base:
            return f"{name}:{path}"
        return f"{name}:{path.relative_to(frame).as_posix()}"

    def install(home: Path) -> Plan:
        plan = Plan(name, "install")
        state = load_state(home)
        root = root_of(home)
        for relpath, text in files().items():
            path = root / relpath
            frame = frame_of(path, home)
            key = key_of(path, frame, home)
            before = read_exact(path)
            if before is None:
                plan.changes.append(Change(path, None, text, "add the kit's own file",
                                           state=(home, key, "record", True, []),
                                           created_dirs=missing_dirs(frame, path)))
            elif key in state and before == text:
                plan.notes.append(f"{path}: already installed")
            elif (key in state and isinstance(state[key], dict)
                  and state[key].get("written_sha256") == sha256_text(before)):
                # The kit's own file as an older version wrote it: refresh it.
                plan.changes.append(Change(path, before, text,
                                           "refresh the kit's file from an older install",
                                           state=(home, key, "record", True, []), backup=False))
            elif key in state:
                plan.notes.append(f"{path}: left alone; you changed it since the install, so it "
                                  "is yours now (delete it and install again for this version's)")
            else:
                plan.notes.append(f"{path}: left alone; a file of that name is already there "
                                  "and the kit did not write it")
        return plan

    def uninstall(home: Path) -> Plan:
        plan = Plan(name, "uninstall")
        state = load_state(home)
        root = root_of(home)
        for relpath in files():
            path = root / relpath
            frame = frame_of(path, home)
            key = key_of(path, frame, home)
            entry = state.get(key)
            forget = (home, key, "forget", False, [])
            if not isinstance(entry, dict):
                continue
            before = read_exact(path)
            if before is None:
                plan.changes.append(Change(path, None, None, "already gone; forget it",
                                           state=forget, prune_dirs=prune_list(frame, entry)))
            elif entry.get("written_sha256") == sha256_text(before):
                plan.changes.append(Change(path, before, None, "delete the file the install added",
                                           state=forget, prune_dirs=prune_list(frame, entry),
                                           backup=False))
            else:
                # Edited since: the file is the user's now, so the kit forgets it
                # (a reinstall then leaves it alone too).
                plan.changes.append(Change(path, before, before,
                                           "left in place: it changed since the install, so it is "
                                           "yours now (delete it yourself if you no longer want it)",
                                           state=forget, write=False))
        if not plan.changes and not plan.notes:
            plan.notes.append(f"{name}: nothing of the kit's to remove")
        return plan

    return install, uninstall


def notes_plans(name: str, install_notes: list[str], uninstall_notes: list[str]):
    """Planners that write nothing and only say what to do by hand."""

    def install(home: Path) -> Plan:
        return Plan(name, "install", notes=list(install_notes))

    def uninstall(home: Path) -> Plan:
        return Plan(name, "uninstall", notes=list(uninstall_notes))

    return install, uninstall


def combined(name: str, *parts: tuple[Callable[[Path], Plan], Callable[[Path], Plan]]):
    """One harness's planners from several: their changes and notes, in order."""

    def merge(action: str, which: int) -> Callable[[Path], Plan]:
        def plan(home: Path) -> Plan:
            out = Plan(name, action)
            for part in parts:
                sub = part[which](home)
                out.changes += sub.changes
                out.notes += sub.notes
                out.pre += sub.pre
                out.post += sub.post
                out.blocker = out.blocker or sub.blocker
            return out
        return plan

    return merge("install", 0), merge("uninstall", 1)


def plugin_dir() -> Path:
    """The package's ``plugins/`` files: in the wheel, else beside the package in a checkout."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "plugins", here.parent / "plugins"):
        if candidate.is_dir():
            return candidate
    raise KitError("the package's plugin files are missing; reinstall alr-emit")


def plugin_files(source: str, target: str, names: tuple[str, ...]) -> Callable[[], dict[str, str]]:
    def files() -> dict[str, str]:
        base = plugin_dir() / source
        out = {}
        for n in names:
            text = read_exact(base / n)
            if text is None:
                raise KitError(f"the package's plugin file {source}/{n} is missing; "
                               "reinstall alr-emit")
            out[f"{target}/{n}"] = text
        return out
    return files


def env_note(target: Path, variable: str, option: str,
             env: dict[str, str] | None = None) -> list[str]:
    """A note when the harness is pointed elsewhere than the directory the kit installs into."""
    value = (os.environ if env is None else env).get(variable)
    if not value or Path(value).expanduser().resolve() == target.resolve():
        return []
    return [(f"note: ${variable} is set ({value}); the kit installs into {target}. "
             f"Install there with {option}, or copy the files by hand.")]


# --------------------------------------------------------------------------
# The harnesses
# --------------------------------------------------------------------------

# The in-session commands the kit installs on every harness that takes them: ONE
# table. The command core recognizes exactly these names (``commands.NAMES``),
# Hermes's plugin registers them, Claude Code gets a stub for each, and the help
# screen lists them in this order. ``alr`` is an alias of ``alr-help``.
INSTALLED_COMMANDS = ("alr-tag", "alr-ctl", "alr-turns", "alr-grade", "alr-help", "alr")

# Claude Code: the turn-grain emit hooks, the command hooks and a stub for each
# installed command (without a stub the interactive CLI answers "Unknown
# command" and no hook runs). UserPromptSubmit also journals each turn's start
# (rc-0.1b).
CLAUDE_COMMANDS = INSTALLED_COMMANDS
CLAUDE_COMMAND_MATCHER = "|".join(CLAUDE_COMMANDS)
# ``/alr-plan`` (``plan_interview``): an agent interview, so a model turn. Its
# file is installed beside the stubs, but it is NOT a hook command: it is not in
# ``INSTALLED_COMMANDS``, so no hook answers it and it reaches the model.
PLAN_COMMAND = "alr-plan"
# ``/alr-prices`` (``prices_interview``): the same kind of agent interview, installed
# beside ``/alr-plan`` on every harness, by the same planners.
PRICES_COMMAND = "alr-prices"
INTERVIEW_COMMANDS = (PLAN_COMMAND, PRICES_COMMAND)
CLAUDE_COMMAND_FILES = (*CLAUDE_COMMANDS, *INTERVIEW_COMMANDS)
CLAUDE_EVENTS: dict[str, str | tuple[str, str]] = {
    "Stop": hook_command("claude-code", "--event Stop"),
    "SubagentStop": hook_command("claude-code", "--event SubagentStop"),
    "SessionEnd": hook_command("claude-code", "--event SessionEnd"),
    "UserPromptExpansion": (hook_command("claude-code-tag"), CLAUDE_COMMAND_MATCHER),
    "UserPromptSubmit": hook_command("claude-code-tag"),
}

# Grok Build: a hook file the kit owns, in the global hooks directory (always
# trusted); the user's config.toml is never edited. No matcher: Grok ignores
# one on Stop and UserPromptSubmit, with a warning. The ONE UserPromptSubmit
# dispatcher answers every /alr-* command; SubagentStart hands a child its
# parent's tag state (rc-0.1b); SubagentStop writes the child's records when
# it finishes.
GROK_HOOK_FILE = ".grok/hooks/alr-emit.json"
GROK_EVENTS = {"Stop": (hook_command("grok"), 30),
               "SessionEnd": (hook_command("grok"), 30),
               "UserPromptSubmit": (hook_command("grok-tag"), 5),
               "SubagentStart": (hook_command("grok-tag"), 5),
               "SubagentStop": (hook_command("grok"), 30)}


def grok_hook_file() -> dict[str, str]:
    value = {"hooks": {event: [{"hooks": [{"type": "command", "command": command,
                                           "timeout": timeout}]}]
                       for event, (command, timeout) in GROK_EVENTS.items()}}
    return {GROK_HOOK_FILE: json.dumps(value, indent=2) + "\n"}


# Grok Build's ``/alr-plan``: a user-invocable skill, in the same Grok directory as
# the hook file (``<home>/.grok``; $GROK_HOME is only noted, ``_env_notes``).
GROK_PLAN_SKILL = f".grok/skills/{PLAN_COMMAND}/SKILL.md"
GROK_PRICES_SKILL = f".grok/skills/{PRICES_COMMAND}/SKILL.md"


def grok_interview_skills() -> dict[str, str]:
    """``/alr-plan``'s and ``/alr-prices``'s Grok skills."""
    from alr_emit import plan_interview, prices_interview
    return {GROK_PLAN_SKILL: plan_interview.grok_skill(),
            GROK_PRICES_SKILL: prices_interview.grok_skill()}


HERMES_PLUGIN = ".hermes/plugins/alr-emit"   # the default off Windows; see hermes_dir
HERMES_FILES = ("plugin.yaml", "__init__.py", "README.md")

SDK_GUIDE = [
    "The Anthropic SDK has no hook or settings file; nothing was written.",
    "Add a record per request in your own code:",
    "",
    "    from alr_emit import JsonlSink",
    "    from alr_emit.adapters.sdk import record_from_sdk_usage",
    "",
    "    response = client.messages.create(...)",
    "    record_from_sdk_usage(response.usage, agent_id=\"my-agent\",",
    "                          model=response.model, sink=JsonlSink())",
    "",
    "Tags come from these layers, lowest first: the default_tags of a trusted project",
    "config and the .alr-tags file for the process's working directory, the user",
    "config's default_tags, $ALR_TAGS, and the session's tag file",
    "(sessions/anthropic-sdk/<session id>.tags in the OpenALR home).",
]


# --------------------------------------------------------------------------
# Hermes: the whole install through Hermes's own CLI (rc-0.1c)
# --------------------------------------------------------------------------

# What ``alr install hermes --yes`` does, printed by the preview and quoted
# word for word in kit/TRY.md.
HERMES_DOES = (
    "1. Checks that terminal Hermes is installed (`hermes --version`), and says how to install "
    "it if not.",
    "2. Copies the plugin into Hermes's plugins folder, with `alr-emit==<this version>` in its "
    "`python_dependencies`.",
    "3. Runs `hermes plugins enable alr-emit`, so Hermes's own package manager installs alr-emit "
    "into Hermes's Python. With a wheel at hand it keeps the wheel in "
    "`~/.alr-emit/kit/hermes-wheels/` and names that folder in `UV_FIND_LINKS`, with the package "
    "index off; with none it sets no `UV_FIND_LINKS`, and Hermes's "
    "package manager installs `alr-emit==<this version>` from PyPI. The kit never runs pip.",
    "4. Restarts a running gateway (`hermes gateway restart`), or says plainly that one must be "
    "restarted.",
    "5. Proves the load: `hermes --run-module alr_emit.kit` must import alr-emit under Hermes's "
    "own Python, load the installed plugin and run its `register`, and Hermes's "
    "`logs/errors.log` must name no failed load.",
)

# The widest a line of the Hermes install preview's list of steps may be.
HERMES_PREVIEW_COLUMNS = 80


def hermes_step_lines(step: str) -> Lines:
    """One of ``HERMES_DOES`` as the preview prints it: wrapped at
    ``HERMES_PREVIEW_COLUMNS`` columns, the first line indented two spaces and
    the rest five (under the step's text). The step itself, quoted word for word in
    kit/TRY.md, stays one string."""
    return Lines(*textwrap.wrap(step, width=HERMES_PREVIEW_COLUMNS, initial_indent="  ",
                                subsequent_indent="     ", break_long_words=False,
                                break_on_hyphens=False))


HERMES_RECOVERY = "alr install hermes --yes"
# Said when the install stops after `hermes plugins disable alr-emit` succeeded.
HERMES_DISABLED_NOTE = "alr-emit is now DISABLED in Hermes (the install stopped after it was disabled)"
HERMES_PLUGIN_NAME = "alr-emit"
# The uninstall's hand step when terminal Hermes is not found ({config}: its config.yaml).
HERMES_HAND_STEP = ("So do this by hand: hermes plugins disable alr-emit (or delete the alr-emit "
                    "line under plugins: enabled: in {config}), then restart a running gateway")
# The kit-owned directory Hermes's package manager finds the wheel in
# (UV_FIND_LINKS); one wheel, of the installed version.
HERMES_WHEEL_KEY = "hermes:wheel"
# The probe Hermes runs under its own bootstrap (``hermes --run-module``):
# this module's ``__main__`` (bottom of the file).
PROBE_MODULE = "alr_emit.kit"
PROBE_MARK = "alr-emit-probe"
# The probe's mark when the installed plugin fails to load or register.
PROBE_FAIL_MARK = "alr-emit-probe-failed"
# The installed plugin directory the probe loads (set by ``probe``).
PROBE_PLUGIN_ENV = "ALR_EMIT_PROBE_PLUGIN"
LOAD_FAILURE = "Failed to load plugin 'alr-emit'"
# The shipped plugin.yaml's dependency line, which the install pins.
DEPENDENCY = "python_dependencies:\n  - alr-emit\n"
HERMES_TIMEOUT_S = 120
ENABLE_TIMEOUT_S = 900          # enable prepares a new environment generation


def kit_version() -> str:
    from alr_emit import __version__
    return __version__


def wheel_name(version: str) -> str:
    return f"alr_emit-{version}-py3-none-any.whl"


def pin_plugin_yaml(text: str, version: str) -> str:
    """The shipped plugin.yaml with its ``alr-emit`` dependency pinned to ``version``."""
    if text.count(DEPENDENCY) != 1:
        raise KitError("the package's Hermes plugin.yaml does not declare alr-emit in "
                       "python_dependencies; reinstall alr-emit")
    return text.replace(DEPENDENCY, f"python_dependencies:\n  - alr-emit=={version}\n")


def pinned_version(text: str | None) -> str | None:
    """The ``alr-emit==X`` an installed plugin.yaml declares, if any."""
    m = re.search(r"^\s*-\s*['\"]?alr-emit==([^\s'\"]+)", text or "", re.M)
    return m.group(1) if m else None


def hermes_plugin_files(rel: str, version: str) -> Callable[[], dict[str, str]]:
    raw = plugin_files("hermes", rel, HERMES_FILES)

    def files() -> dict[str, str]:
        out = raw()
        out[f"{rel}/plugin.yaml"] = pin_plugin_yaml(out[f"{rel}/plugin.yaml"], version)
        return out

    return files


# Hermes's ``/alr-plan``: a skill in the Hermes home's skills directory (every
# installed skill is a slash command there), versioned as alr-emit.
HERMES_PLAN_SKILL = f"skills/{PLAN_COMMAND}/SKILL.md"
HERMES_PRICES_SKILL = f"skills/{PRICES_COMMAND}/SKILL.md"
HERMES_INTERVIEW_SKILLS = (HERMES_PLAN_SKILL, HERMES_PRICES_SKILL)


def hermes_interview_skills(prefix: str, version: str) -> Callable[[], dict[str, str]]:
    """``{path: the skill's text}`` for ``/alr-plan`` and ``/alr-prices``: each path is
    ``prefix`` (the Hermes home, spelt relative to the directory its owned-file plans
    use; "" for that directory itself) and its ``HERMES_INTERVIEW_SKILLS`` entry."""
    lead = f"{prefix}/" if prefix else ""

    def files() -> dict[str, str]:
        from alr_emit import plan_interview, prices_interview
        return {f"{lead}{HERMES_PLAN_SKILL}": plan_interview.hermes_skill(version),
                f"{lead}{HERMES_PRICES_SKILL}": prices_interview.hermes_skill(version)}
    return files


def _scalar(text: str) -> str:
    return text.split(" #", 1)[0].strip().strip("'\"")


def plugin_lists(text: str) -> tuple[set[str], set[str]]:
    """``plugins.enabled`` and ``plugins.disabled`` from a Hermes config.yaml.

    A reader for the shape Hermes writes (block lists, at the key's indent or
    deeper, or flow lists), not a YAML parser: anything else reads as empty.
    """
    enabled: set[str] = set()
    disabled: set[str] = set()
    in_plugins, child_indent, current = False, None, None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            in_plugins = re.match(r"plugins\s*:\s*(#.*)?$", line) is not None
            child_indent, current = None, None
            continue
        if not in_plugins:
            continue
        if child_indent is None:
            child_indent = indent
        if line == "-" or line.startswith("- "):
            if current is not None and indent >= child_indent:
                name = _scalar(line[1:])
                if name:
                    current.add(name)
            continue
        current = None
        m = re.match(r"(enabled|disabled)\s*:\s*(.*)$", line)
        if m is None or indent != child_indent:
            continue
        into = enabled if m.group(1) == "enabled" else disabled
        rest = m.group(2).split(" #", 1)[0].strip()
        if not rest:
            current = into
        elif rest.startswith("[") and rest.endswith("]"):
            into.update(n for n in (_scalar(p) for p in rest[1:-1].split(",")) if n)
    return enabled, disabled


def drop_disabled_text(text: str, name: str = "") -> str | None:
    """``text`` (a Hermes config.yaml) without ``name`` in ``plugins.disabled``, or None
    when it is not there. Read the way ``plugin_lists`` reads (block or flow list, the shape
    Hermes writes); every other line is kept byte for byte. A block list left with no item
    becomes ``disabled: []``."""
    name = name or HERMES_PLUGIN_NAME
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    changed = False
    in_plugins, child_indent, in_disabled = False, None, False
    header: int | None = None   # where the block list's ``disabled:`` line is in ``out``
    kept_items = 0
    for raw in lines:
        body = raw.rstrip("\r\n")
        if not body.strip() or body.lstrip().startswith("#"):
            out.append(raw)
            continue
        indent = len(body) - len(body.lstrip(" "))
        line = body.strip()
        if (in_disabled and (line == "-" or line.startswith("- "))
                and child_indent is not None and indent >= child_indent):
            if _scalar(line[1:]) == name:
                changed = True
                continue
            kept_items += 1
            out.append(raw)
            continue
        if in_disabled and header is not None and kept_items == 0 and changed:
            out[header] = out[header].replace("disabled:", "disabled: []", 1)
        in_disabled, header, kept_items = False, None, 0
        if indent == 0:
            in_plugins = re.match(r"plugins\s*:\s*(#.*)?$", line) is not None
            child_indent = None
            out.append(raw)
            continue
        if not in_plugins:
            out.append(raw)
            continue
        if child_indent is None:
            child_indent = indent
        m = re.match(r"disabled\s*:\s*(.*)$", line)
        if m is not None and indent == child_indent:
            rest = m.group(1).split(" #", 1)[0].strip()
            if not rest:
                in_disabled, header = True, len(out)
            elif rest.startswith("[") and rest.endswith("]"):
                items = [p.strip() for p in rest[1:-1].split(",") if p.strip()]
                left = [p for p in items if _scalar(p) != name]
                if len(left) != len(items):
                    changed = True
                    end = raw[len(body):]
                    raw = f"{' ' * indent}disabled: [{', '.join(left)}]{end}"
        out.append(raw)
    if in_disabled and header is not None and kept_items == 0 and changed:
        out[header] = out[header].replace("disabled:", "disabled: []", 1)
    return "".join(out) if changed else None


def _drop_from_disabled(target: Path, out: TextIO) -> None:
    """A recorded config edit (Hermes has no verb for it): take alr-emit out of
    ``plugins.disabled``, where ``hermes plugins disable`` leaves it, keeping a copy."""
    config = target / "config.yaml"
    text = read_exact(config)
    new = drop_disabled_text(text) if text is not None else None
    if new is None:
        return
    backup = backup_name(config)
    shutil.copy2(config, backup)
    # atomic, through a random same-directory temp; the config keeps its mode
    # (it can hold provider keys: a 0600 config stays 0600)
    atomicfile.write_atomic(config, new)
    out.write(f"hermes: removed alr-emit from plugins.disabled in {clean(config)} "
              f"(kept a copy: {clean(backup)})\n")


def _remove_plugin_leftovers(plugin: Path, out: TextIO, folder: bool = True) -> None:
    """Python's ``__pycache__`` in the plugin folder (only ``.pyc`` files), then, with
    ``folder``, the folder itself when nothing else is in it."""
    cache = plugin / "__pycache__"
    try:
        if cache.is_dir() and not cache.is_symlink():
            entries = list(cache.iterdir())
            if all(e.is_file() and e.suffix == ".pyc" for e in entries):
                for entry in entries:
                    entry.unlink()
                cache.rmdir()
        if folder and plugin.is_dir() and not any(plugin.iterdir()):
            plugin.rmdir()
            out.write(f"hermes: removed the empty plugin folder {clean(plugin)}\n")
    except OSError as exc:
        out.write(f"hermes: left {clean(plugin)} ({exception_detail(exc)})\n")


def _config_lists(target: Path) -> tuple[set[str], set[str]]:
    try:
        text = (target / "config.yaml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set(), set()
    return plugin_lists(text)


def _is_windows(platform: str | None) -> bool:
    return (sys.platform if platform is None else platform) == "win32"


def find_hermes(target: Path, home: Path, platform: str | None = None,
                env: dict[str, str] | None = None) -> Path | None:
    """Terminal Hermes's launcher: ``hermes`` on PATH, else where Hermes's own
    installers put it (``<Hermes home>\\bin\\hermes.exe`` on Windows, which a
    PowerShell window opened before the install does not have on PATH yet;
    ``~/.local/bin/hermes`` elsewhere)."""
    path = (os.environ if env is None else env).get("PATH", "")
    found = shutil.which("hermes", path=path) if path else None
    if found:
        return Path(found)
    if _is_windows(platform):
        candidates = [target / "bin" / "hermes.exe", target / "bin" / "hermes.cmd"]
    else:
        candidates = [home / ".local" / "bin" / "hermes"]
    return next((c for c in candidates if c.is_file()), None)


def hermes_missing(target: Path, platform: str | None) -> str:
    if _is_windows(platform):
        return Lines("terminal Hermes was not found (no hermes on PATH, and no hermes.exe in "
                     f"{target / 'bin'}); the Hermes desktop app alone is not enough. Install "
                     "terminal Hermes with its own installer, then open a NEW PowerShell window "
                     "(an older one does not see the PATH change) and run this again:",
                     "    iex (irm https://hermes-agent.nousresearch.com/install.ps1)")
    return ("terminal Hermes was not found (no hermes on PATH or in ~/.local/bin). Install it "
            "with Hermes's own installer (https://hermes-agent.nousresearch.com/docs), open a "
            "new shell, and run this again")


def _run_hermes(exe: Path, args: list[str], target: Path, env: dict[str, str] | None,
                extra: dict[str, str] | None = None,
                timeout: int = HERMES_TIMEOUT_S) -> tuple[int | None, str]:
    """Run Hermes's own CLI against ``target`` (``HERMES_HOME``): the ONE place
    the kit starts a process. Returns (exit status or None, its output)."""
    child = dict(os.environ if env is None else env)
    child["HERMES_HOME"] = str(target)
    child.update(extra or {})
    try:
        proc = subprocess.run([str(exe), *args], env=child, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, f"no answer after {timeout} s"
    except OSError as exc:
        return None, exception_detail(exc)
    return proc.returncode, "\n".join(t.strip() for t in (proc.stdout, proc.stderr) if t.strip())


def _echo(out: TextIO, text: str) -> None:
    for line in text.splitlines():
        out.write(f"  hermes| {clean(line)}\n")


def _failed(action: str, what: str, said: str = "") -> KitError:
    lines = [f"{action} incomplete: {what}"]
    if said:
        lines += ["  hermes said:", *(f"    {ln}" for ln in said.splitlines())]
    if action == "install":
        lines.append(f"fix that, then run again: {HERMES_RECOVERY}")
    return KitError(Lines(*lines))


def gateway_state(code: int | None, text: str) -> str:
    """``running`` / ``stopped`` / ``unknown`` from ``hermes gateway status``.

    UNVERIFIED wording: A manual gateway was seen reported with its
    PID (such as "PID 12345, not a service"); anything this does
    not recognize is ``unknown``, and the kit then says plainly what to do.
    """
    if code != 0:
        return "unknown"
    if re.search(r"\bnot running\b|\bno gateway\b|\bstopped\b|\binactive\b", text, re.I):
        return "stopped"
    if re.search(r"\bPID\W{0,3}\d+", text, re.I):
        return "running"
    return "unknown"


def _gateway(exe: Path, target: Path, env: dict[str, str] | None, out: TextIO,
             action: str) -> None:
    code, text = _run_hermes(exe, ["gateway", "status"], target, env)
    state = gateway_state(code, text)
    if state == "running":
        code, said = _run_hermes(exe, ["gateway", "restart"], target, env)
        if code != 0:
            raise _failed(action, "`hermes gateway restart` failed; a running gateway keeps its "
                          "old load until it restarts", said)
        if action == "uninstall":
            out.write("hermes: restarted the running gateway, so it no longer loads the plugin\n")
        else:
            out.write("hermes: restarted the running gateway, so it loads the new environment\n")
    elif state == "stopped":
        if action == "uninstall":
            out.write("hermes: no gateway is running; nothing has the plugin loaded\n")
        else:
            out.write("hermes: no gateway is running; the next `hermes chat` or gateway start "
                      "loads the plugin\n")
    else:
        first = text.splitlines()[0] if text else "no answer"
        out.write("hermes: could not tell whether a gateway is running (`hermes gateway status`: "
                  f"{clean(first)}). If one is (the desktop app starts one), it must be restarted "
                  "before the commands work: hermes gateway restart\n")


def probe(exe: Path, target: Path, env: dict[str, str] | None,
          version: str) -> tuple[str, str]:
    """Import alr-emit under Hermes's own bootstrap (``hermes --run-module``),
    then load the plugin installed in ``target`` and run its ``register``:
    (``ok``, where alr-emit loaded from), (``plugin``, why the installed plugin
    fails) or (``package``, why alr-emit itself does not load)."""
    plugin = target / "plugins" / HERMES_PLUGIN_NAME
    code, text = _run_hermes(exe, ["--run-module", PROBE_MODULE], target, env,
                             {PROBE_PLUGIN_ENV: str(plugin)})
    for line in text.splitlines():
        if line.startswith(PROBE_FAIL_MARK + " "):
            try:
                answer = json.loads(line.split(" ", 1)[1])
            except ValueError:
                answer = {}
            if not isinstance(answer, dict):
                answer = {}
            # The class and the file it names (``exception_detail``), never the
            # message: the plugin's exception may quote a configured value.
            why = answer.get("detail") or answer.get("error") or "?"
            return "plugin", (f"the installed plugin {plugin} fails to load or register: "
                              f"{clean(why)}")
    for line in text.splitlines():
        if line.startswith(PROBE_MARK + " "):
            try:
                answer = json.loads(line.split(" ", 1)[1])
            except ValueError:
                break
            got = answer.get("version") if isinstance(answer, dict) else None
            if got != version:
                return "package", f"Hermes's environment holds alr-emit {got}, not {version}"
            return "ok", str(answer.get("file"))
    lines = text.splitlines()
    named = [ln for ln in lines if "No module named" in ln]
    reason = (named or lines or [f"no answer (exit status {code})"])[-1].strip()
    return "package", reason


def _log_path(target: Path) -> Path:
    return target / "logs" / "errors.log"


def _log_size(target: Path) -> int:
    try:
        return _log_path(target).stat().st_size
    except OSError:
        return 0


def load_failures(target: Path, offset: int) -> list[str]:
    """The ``Failed to load plugin 'alr-emit'`` lines Hermes logged after ``offset``."""
    try:
        data = _log_path(target).read_bytes()
    except OSError:
        return []
    if len(data) < offset:          # rotated or truncated: all of it is new
        offset = 0
    text = data[offset:].decode("utf-8", errors="replace")
    return [ln.strip() for ln in text.splitlines() if LOAD_FAILURE in ln]


def _proof_key(target: Path) -> str:
    return f"hermes:proof:{target}"


def installed_wheel() -> Path | None:
    """The wheel this alr-emit was installed from (``uv tool install <wheel>``),
    from its PEP 610 ``direct_url.json``; None for a checkout or an index install."""
    try:
        raw = importlib.metadata.distribution("alr-emit").read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return None
    try:
        url = json.loads(raw or "{}").get("url")
    except (ValueError, AttributeError):
        return None
    parsed = urllib.parse.urlparse(url if isinstance(url, str) else "")
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return None
    path = urllib.parse.unquote(parsed.path)
    if re.match(r"^/[A-Za-z]:", path):        # file:///C:/... on Windows
        path = path[1:]
    wheel = Path(path)
    return wheel if wheel.suffix == ".whl" and wheel.is_file() else None


def check_wheel(path: Path, version: str) -> Path:
    """``path`` if it is the wheel of alr-emit ``version``; else KitError."""
    if not path.is_file():
        raise KitError(f"{path}: no such file")
    m = re.fullmatch(r"alr_emit-([^-]+)-py3-none-any\.whl", path.name)
    if m is None:
        raise KitError(f"{path} is not an alr-emit wheel ({wheel_name('<version>')})")
    if m.group(1) != version:
        raise KitError(f"{path} is alr-emit {m.group(1)}, but this alr is {version}: name the "
                       f"{wheel_name(version)} wheel, or first install that wheel as the alr "
                       "tool (uv tool install <wheel>)")
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except (zipfile.BadZipFile, OSError):
        names = set()
    if f"alr_emit-{version}.dist-info/METADATA" not in names:
        raise KitError(f"{path} is not an alr-emit wheel (no alr_emit-{version}.dist-info)")
    return path


def resolve_wheel(home: Path, named: Path | None, version: str) -> Path | None:
    """The wheel Hermes's package manager installs: ``--wheel``, else the copy a
    former install kept, else the wheel this alr was installed from."""
    if named is not None:
        return check_wheel(named, version)
    kept = hermes_wheels_dir(home) / wheel_name(version)
    if kept.is_file():
        return _check_kept(home, check_wheel(kept, version))
    source = installed_wheel()
    if source is not None and source.name == wheel_name(version):
        return check_wheel(source, version)
    return None


_KEPT_WHEEL = re.compile(r"alr_emit-[^-/\\]+-py3-none-any\.whl")


def _kit_wheel(home: Path, recorded: Any) -> Path | None:
    """The wheel path state records, only when it names an alr-emit wheel
    (``alr_emit-*-py3-none-any.whl``) directly inside the kit's wheel
    directory; any other path is never deleted."""
    if not isinstance(recorded, str) or not recorded or "\0" in recorded:
        return None
    wheel = Path(recorded)
    if not wheel.is_absolute() or _KEPT_WHEEL.fullmatch(wheel.name) is None:
        return None
    try:
        inside = wheel.parent.resolve() == hermes_wheels_dir(home).resolve()
    except (OSError, RuntimeError):
        return None
    return wheel if inside else None


def _check_kept(home: Path, kept: Path) -> Path:
    """``kept`` if its sha256 is the one state recorded when it was kept;
    a kept wheel with no record, or changed since, is refused."""
    entry = load_state(home).get(HERMES_WHEEL_KEY)
    recorded = entry.get("sha256") if isinstance(entry, dict) else None
    actual = hashlib.sha256(kept.read_bytes()).hexdigest()
    if not isinstance(recorded, str) or recorded != actual:
        why = "is not the one the kit kept" if isinstance(recorded, str) else \
            "has no recorded sha256 in the kit's state"
        raise KitError(f"{kept} {why}: remove it, or name the wheel to use with --wheel")
    return kept


def _keep_wheel(home: Path, source: Path, target: Path) -> Path:
    """Copy the wheel into the kit-owned directory (the only wheel there) and
    note which Hermes homes use it."""
    directory = hermes_wheels_dir(home)
    dest = directory / source.name
    directory.mkdir(parents=True, exist_ok=True)
    data = source.read_bytes()
    if source.resolve() != dest.resolve() and (not dest.exists() or dest.read_bytes() != data):
        partial = dest.with_name(dest.name + ".partial")
        partial.write_bytes(data)
        partial.replace(dest)
    state = load_state(home)
    entry = state.get(HERMES_WHEEL_KEY) if isinstance(state.get(HERMES_WHEEL_KEY), dict) else {}
    old = _kit_wheel(home, entry.get("path"))
    if old is not None and old != dest:
        old.unlink(missing_ok=True)
    users = sorted({*(u for u in entry.get("users", []) if isinstance(u, str)), str(target)})
    state[HERMES_WHEEL_KEY] = {"path": str(dest), "sha256": hashlib.sha256(data).hexdigest(),
                               "users": users}
    save_state(home, state)
    return dest


def _drop_wheel(home: Path, target: Path) -> Path | None:
    """Forget ``target`` as a user of the kept wheel; delete it after the last one."""
    state = load_state(home)
    state.pop(_proof_key(target), None)
    entry = state.get(HERMES_WHEEL_KEY)
    removed = None
    if isinstance(entry, dict):
        users = [u for u in entry.get("users", []) if u != str(target)]
        if users:
            state[HERMES_WHEEL_KEY] = {**entry, "users": users}
        else:
            state.pop(HERMES_WHEEL_KEY)
            removed = _kit_wheel(home, entry.get("path"))
            if removed is not None:
                removed.unlink(missing_ok=True)
                prune([removed.parent])
    save_state(home, state)
    return removed


def enable_env(links: Path) -> dict[str, str]:
    """The environment ``hermes plugins enable alr-emit`` runs with: the kit's
    wheel folder as the ONLY package source. ``UV_FIND_LINKS`` names it, and
    ``UV_NO_INDEX`` / ``PIP_NO_INDEX`` turn the package index off, so a
    same-named package on an index can never satisfy the pin (alr-emit has no
    runtime dependencies, so nothing else is needed from an index)."""
    return {"UV_FIND_LINKS": str(links), "UV_NO_INDEX": "1", "PIP_NO_INDEX": "1"}


def _hermes_install(home: Path, target: Path, platform: str | None, env: dict[str, str] | None,
                    wheel: Path | None, version: str) -> Plan:
    plan = Plan("hermes", "install")
    exe = find_hermes(target, home, platform, env)
    source = resolve_wheel(home, wheel, version)
    links = hermes_wheels_dir(home)
    config = target / "config.yaml"
    plan.notes.append("With --yes, the install then does all of this:")
    plan.notes += [hermes_step_lines(step) for step in HERMES_DOES]
    if source is None:
        # No wheel to hand over (a PyPI install): the pin alone names the package and
        # Hermes's package manager fetches it from its index; step 3 says so.
        plan.notes.append(f"  here: Hermes home {target} (HERMES_HOME for every hermes command); "
                          f"hermes {exe if exe else '(not found)'}; then hermes plugins enable "
                          "alr-emit with Hermes's own package sources; then the gateway; then "
                          "prove the load")
    else:
        plan.notes.append(f"  here: Hermes home {target} (HERMES_HOME for every hermes command); "
                          f"hermes {exe if exe else '(not found)'}; wheel {source} "
                          f"kept in {links}; then hermes plugins enable alr-emit with "
                          f"UV_FIND_LINKS={links}; then the gateway; then prove the load")
    if exe is None:
        plan.blocker = hermes_missing(target, platform)
    if plan.blocker:
        plan.notes.append(Lines.around("cannot apply yet: ", plan.blocker))
        return plan
    assert exe is not None
    seen: dict[str, Any] = {}

    def ready(out: TextIO) -> None:
        code, text = _run_hermes(exe, ["--version"], target, env)
        if code != 0:
            raise KitError(f"{exe} was found, but `hermes --version` failed ({text}); "
                           "nothing changed")
        out.write(f"hermes: {clean((text.splitlines() or ['?'])[0])} ({clean(exe)})\n")

    def keep(out: TextIO) -> None:
        seen["links"] = _keep_wheel(home, source, target).parent
        out.write("hermes: kept the wheel for Hermes's package manager in "
                  f"{clean(seen['links'])}\n")

    def enable(out: TextIO) -> None:
        seen["offset"] = _log_size(target)
        disabled = False

        def failed(what: str, said: str = "") -> KitError:
            # Once the disable has succeeded, whatever stops the install leaves the
            # plugin disabled: the error says so (the recovery line follows).
            if disabled:
                what += f"; {HERMES_DISABLED_NOTE}"
            return _failed("install", what, said)

        try:
            if HERMES_PLUGIN_NAME in _config_lists(target)[0]:
                # Already enabled: disable first, so Hermes admits it (and the
                # package) again and nudges a running gateway.
                code, said = _run_hermes(exe, ["plugins", "disable", HERMES_PLUGIN_NAME],
                                         target, env)
                disabled = code == 0
                _echo(out, said)
                if code != 0:
                    raise failed("`hermes plugins disable alr-emit` failed", said)
            code, said = _run_hermes(exe, ["plugins", "enable", HERMES_PLUGIN_NAME], target, env,
                                     enable_env(seen["links"]) if source is not None else None,
                                     ENABLE_TIMEOUT_S)
            _echo(out, said)
            if code != 0 or "DependencyConflict" in said:
                raise failed("`hermes plugins enable alr-emit` failed", said)
            out.write(f"hermes: enabled alr-emit (plugins.enabled in {clean(config)})\n")
        except KitError:
            raise
        except Exception as exc:
            if not disabled:
                raise
            raise failed(f"the install stopped: {exception_detail(exc)}") from exc

    def gateway(out: TextIO) -> None:
        _gateway(exe, target, env, out, "install")

    def prove(out: TextIO) -> None:
        status, detail = probe(exe, target, env, version)
        if status == "plugin":
            raise _failed("install", f"Hermes cannot load the alr-emit plugin: {detail}")
        if status != "ok":
            raise _failed("install", f"Hermes cannot load alr-emit: {detail}")
        # The probe loaded the plugin and ran its register under Hermes's own Python, now:
        # a failed-load line Hermes logged before that (the gateway restarting while the
        # package was still being installed) is superseded, not a failure of this install.
        # ``check`` reads the log from here on.
        superseded = load_failures(target, seen["offset"])
        state = load_state(home)
        state[_proof_key(target)] = {"version": version, "errors_log_offset": _log_size(target)}
        save_state(home, state)
        out.write(f"hermes: proved: alr-emit {version} loads under Hermes's own Python "
                  f"({clean(detail)})\n")
        if superseded:
            out.write(f"hermes: {len(superseded)} failed-load line(s) Hermes logged during the "
                      f"install ({clean(_log_path(target))}) are superseded by this proof; "
                      "alr check reads the log from here on\n")
        out.write("hermes: in a new `hermes chat`, /alr-ctl must answer (not `Unknown command`)\n")

    plan.pre.append(Step("check terminal Hermes", ready))
    if source is not None:
        plan.post.append(Step("keep the wheel", keep))
    plan.post += [Step("enable the plugin", enable),
                  Step("restart a running gateway", gateway), Step("prove the load", prove)]
    return plan


def _hermes_uninstall(home: Path, target: Path, platform: str | None,
                      env: dict[str, str] | None) -> Plan:
    plan = Plan("hermes", "uninstall")
    config = target / "config.yaml"
    enabled = HERMES_PLUGIN_NAME in _config_lists(target)[0]
    exe = find_hermes(target, home, platform, env) if enabled else None
    if enabled and exe is None:
        plan.notes.append(Lines(Lines.around("", hermes_missing(target, platform), "."),
                                HERMES_HAND_STEP.format(config=config)))
    elif enabled:
        assert exe is not None
        plan.notes.append(f"with --yes: hermes plugins disable alr-emit ({config}), then restart "
                          "a running gateway (disabling does not unload a plugin)")

        def disable(out: TextIO) -> None:
            code, said = _run_hermes(exe, ["plugins", "disable", HERMES_PLUGIN_NAME], target, env)
            _echo(out, said)
            if code != 0:
                raise KitError(Lines("`hermes plugins disable alr-emit` failed; nothing changed",
                                     f"  hermes said: {said}"))
            out.write(f"hermes: disabled alr-emit (plugins.enabled in {clean(config)})\n")

        def gateway(out: TextIO) -> None:
            _gateway(exe, target, env, out, "uninstall")

        plan.pre.append(Step("disable the plugin", disable))
        plan.post.append(Step("restart a running gateway", gateway))
    if (enabled and exe is not None) or HERMES_PLUGIN_NAME in _config_lists(target)[1]:
        plan.notes.append(f"with --yes: take alr-emit out of plugins.disabled in {config} "
                          "(a recorded edit: a copy is kept)")
        plan.post.append(Step("leave nothing in plugins.disabled",
                              lambda out: _drop_from_disabled(target, out)))
    plugin = target / "plugins" / HERMES_PLUGIN_NAME
    if plugin.is_dir():
        # Python's __pycache__ goes first, so removing the kit's files leaves the folder empty
        # and it is pruned with them; a folder still standing then empty goes after.
        plan.pre.append(Step("remove the plugin's __pycache__",
                             lambda out: _remove_plugin_leftovers(plugin, out, folder=False)))
        plan.post.append(Step("remove the plugin's empty folder",
                              lambda out: _remove_plugin_leftovers(plugin, out)))
    state = load_state(home)
    entry = state.get(HERMES_WHEEL_KEY)
    if _proof_key(target) in state or (isinstance(entry, dict)
                                       and str(target) in entry.get("users", [])):
        def drop(out: TextIO) -> None:
            removed = _drop_wheel(home, target)
            if removed:
                out.write(f"hermes: removed the kept wheel {clean(removed)}\n")

        plan.post.insert(0, Step("forget the kept wheel", drop))
    return plan


def hermes_dir(home: Path, hermes_home: Path | None = None, platform: str | None = None,
               env: dict[str, str] | None = None) -> Path:
    """The Hermes directory the kit installs into: ``hermes_home`` (``--hermes-home``)
    when named, else Hermes's own default home (hermes_constants.get_hermes_home):
    ``%LOCALAPPDATA%\\hermes`` on native Windows (``<home>/AppData/Local/hermes``
    when LOCALAPPDATA is unset), ``<home>/.hermes`` elsewhere. ``$HERMES_HOME``
    is never read to decide; the install only notes it (``env_note``)."""
    if hermes_home is not None:
        return hermes_home
    if _is_windows(platform):
        local = (os.environ if env is None else env).get("LOCALAPPDATA")
        return (Path(local) if local else home / "AppData" / "Local") / "hermes"
    return home / ".hermes"


def hermes_harness(hermes_home: Path | None = None, platform: str | None = None,
                   env: dict[str, str] | None = None, wheel: Path | None = None) -> Harness:
    """Hermes: the plugin copied into the Hermes directory ``hermes_dir`` resolves
    (``hermes_home`` from ``--hermes-home``, else Hermes's own default for the
    platform; never read from ``$HERMES_HOME``), then enabled and proved through
    Hermes's own CLI. ``platform``/``env`` default to ``sys.platform``/``os.environ``
    and are resolved at plan time; ``wheel`` is ``--wheel``."""

    def planners(home: Path):
        target = hermes_dir(home, hermes_home, platform, env)
        version = kit_version()
        if hermes_home is None and target.is_relative_to(home):
            # Under the home directory (~/.hermes, or %LOCALAPPDATA% beneath the
            # profile): paths and state keys relative to it, as before.
            rel = (target.relative_to(home) / "plugins" / "alr-emit").as_posix()
            files, base = hermes_plugin_files(rel, version), None
            prefix = target.relative_to(home).as_posix()
        else:
            if hermes_home is None and not target.is_dir():
                raise KitError(f"{target} (Hermes's home on Windows) is not a directory; "
                               "install Hermes first, or name its directory with --hermes-home")
            files, base = hermes_plugin_files("plugins/alr-emit", version), target
            prefix = ""

        file_plans = owned_file_plans("hermes", files, base=base)
        # /alr-plan's and /alr-prices's skills: the same owned-file planners, the same
        # Hermes directory.
        skill_plans = owned_file_plans("hermes", hermes_interview_skills(prefix, version),
                                       base=base)

        def install(h: Path) -> Plan:
            plan = _hermes_install(h, target, platform, env, wheel, version)
            notes = plan.notes + env_note(target, "HERMES_HOME", "--hermes-home", env)
            # A plugin.yaml the kit leaves alone (one it did not write, or one
            # changed since) never gives Hermes alr-emit==<version>: enabling it
            # would fail every time, so say so before anything runs.
            yaml = target / "plugins" / HERMES_PLUGIN_NAME / "plugin.yaml"
            current = read_exact(yaml)
            expected = next(t for r, t in files().items() if r.endswith("/plugin.yaml"))
            if (current is not None and current != expected
                    and not any(c.path == yaml for c in file_plans[0](h).changes)):
                plan.blocker = plan.blocker or (
                    f"{yaml} is not the kit's (the kit did not write it, or it changed since), "
                    f"so Hermes would never get alr-emit=={version} from it; move the "
                    f"{yaml.parent} folder aside, then run this again")
                notes.append(Lines.around("cannot apply yet: ", plan.blocker))
            return Plan("hermes", "install", notes=notes, pre=plan.pre, post=plan.post,
                        blocker=plan.blocker)

        def uninstall(h: Path) -> Plan:
            return _hermes_uninstall(h, target, platform, env)

        return combined("hermes", file_plans, skill_plans, (install, uninstall))

    return Harness("hermes", "Hermes",
                   lambda home: planners(home)[0](home),
                   lambda home: planners(home)[1](home))


def _noted(home: Path, name: str, path: Path) -> bool:
    """Whether the kit's state notes ``path`` as a file it wrote for ``name``, under any
    key ``owned_file_plans`` gives it (relative to the home directory, or the full path)."""
    state = load_state(home)
    keys = {f"{name}:{path}"}
    for frame in (home, home.expanduser().resolve()):
        if path.is_relative_to(frame):
            keys.add(f"{name}:{path.relative_to(frame).as_posix()}")
    return any(key in state for key in keys)


def hermes_check(home: Path, hermes_home: Path | None = None, platform: str | None = None,
                 env: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """``alr check`` for Hermes: (``ok`` | ``problem``, text) lines, none when no
    alr-emit plugin is installed or enabled in the Hermes directory.

    It reports a plugin that is installed but not enabled, disabled, from
    before rc-0.1c (no ``python_dependencies``), enabled but unloadable (its
    package lost, e.g. by a ``hermes update``), or named in Hermes's
    errors.log since the install, and an ``/alr-plan`` skill the install wrote
    that is missing now; each with the recovery.
    """
    target = hermes_dir(home, hermes_home, platform, env)
    plugin = target / "plugins" / HERMES_PLUGIN_NAME
    config = target / "config.yaml"
    enabled, disabled = _config_lists(target)
    is_enabled = HERMES_PLUGIN_NAME in enabled and HERMES_PLUGIN_NAME not in disabled
    proof = load_state(home).get(_proof_key(target))
    # The plugin is installed when its folder holds the plugin (a folder an uninstall left
    # with only Python's __pycache__ in it is not an install).
    installed = any((plugin / name).is_file() for name in ("plugin.yaml", "__init__.py"))
    if not installed and not isinstance(proof, dict):
        return []   # alr has not installed it here: nothing to say about Hermes
    lines: list[tuple[str, str]] = []

    def problem(text: str) -> None:
        lines.append(("problem", text))

    recover = f"recover with: {HERMES_RECOVERY}"
    if not installed:
        problem(f"alr-emit was installed into {target}, but its plugin folder {plugin} is "
                "missing; " + recover)
        return lines
    for command, rel in zip(INTERVIEW_COMMANDS, HERMES_INTERVIEW_SKILLS):
        skill = target / rel
        if _noted(home, "hermes", skill) and not skill.is_file():
            problem(f"the /{command} skill {skill} is missing, so Hermes does not offer "
                    f"/{command}; " + recover)
    pin = pinned_version(read_exact(plugin / "plugin.yaml") if (plugin / "plugin.yaml").is_file()
                         else None)
    if pin is None:
        problem(f"{plugin / 'plugin.yaml'} declares no alr-emit in python_dependencies (a copy "
                "from an earlier build), so Hermes never installs the package; " + recover)
    if HERMES_PLUGIN_NAME in disabled:
        problem(f"alr-emit is in plugins.disabled in {config}, and plugins.disabled wins; "
                + recover)
    elif HERMES_PLUGIN_NAME not in enabled:
        problem(f"alr-emit is installed but not enabled ({plugin}); until it is, every /alr-* "
                "command answers `Unknown command`; " + recover)
    exe = find_hermes(target, home, platform, env)
    if exe is None:
        problem(Lines.around("cannot prove the load: ", hermes_missing(target, platform)))
        return lines
    version = pin or kit_version()
    status, detail = probe(exe, target, env, version)
    if status == "ok":
        lines.append(("ok", f"alr-emit {version} loads under Hermes's own Python ({detail}); "
                            f"Hermes home {target}"))
    elif status == "plugin":
        lead = "alr-emit is enabled but Hermes cannot load its plugin" if is_enabled else \
            "Hermes cannot load the alr-emit plugin"
        problem(f"{lead}: {detail}; " + recover)
    else:
        lead = "alr-emit is enabled but Hermes cannot load it" if is_enabled else \
            "Hermes cannot load alr-emit"
        problem(f"{lead}: {detail}. Its package is not in Hermes's Python environment (a "
                f"`hermes update` or `hermes pm repair` can drop it); " + recover)
    # Hermes's log is read only from the last successful install's recorded offset: with no
    # recorded install, a line in it is no news about this one.
    offset = proof.get("errors_log_offset") if isinstance(proof, dict) else None
    if isinstance(offset, int) and not isinstance(offset, bool):
        for failure in load_failures(target, offset)[-3:]:
            problem(f"Hermes logged a failed load since the install: {failure} "
                    f"({_log_path(target)}); " + recover)
    return lines


def _env_notes(name: str, variable: str, default: str):
    def install(home: Path) -> Plan:
        return Plan(name, "install", notes=env_note(home / default, variable, "--home"))

    def uninstall(home: Path) -> Plan:
        return Plan(name, "uninstall")

    return install, uninstall


# In the order `alr install --help` names them (viewer/cli.py), which the
# unknown-harness error follows: one list.
HARNESSES: dict[str, Harness] = {
    "claude-code": Harness("claude-code", "Claude Code", *combined(
        "claude-code",
        json_hook_plans("claude-code", ".claude/settings.json", CLAUDE_EVENTS),
        owned_file_plans("claude-code", plugin_files(
            "claude-code/commands", ".claude/commands",
            tuple(f"{c}.md" for c in CLAUDE_COMMAND_FILES))))),
    "grok": Harness("grok", "Grok Build", *combined(
        "grok",
        owned_file_plans("grok", grok_hook_file),
        owned_file_plans("grok", grok_interview_skills),
        _env_notes("grok", "GROK_HOME", ".grok"))),
    "hermes": hermes_harness(),
    "claude-sdk": Harness("claude-sdk", "Anthropic SDK",
                          *notes_plans("claude-sdk", SDK_GUIDE, SDK_GUIDE[:1])),
}


# --------------------------------------------------------------------------
# Applying a plan
# --------------------------------------------------------------------------

def backup_name(path: Path, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    candidate = path.with_name(f"{path.name}.alr-backup-{stamp}")
    n = 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.name}.alr-backup-{stamp}-{n}")
    return candidate


def apply(plan: Plan) -> list[Path]:
    """Write a plan's changes, keeping a backup of every file it changes
    (but not of a file deleted exactly as the kit wrote it)."""
    backups = []
    to_prune: list[Path] = []
    for change in plan.changes:
        if change.write and change.after is not None:
            # A dangling link reads as absent; writing through it would create
            # whatever file it names. A live link is written at its target.
            try:
                atomicfile.resolve_target(change.path)
            except atomicfile.DanglingLink:
                raise KitError(f"{change.path} is a symbolic link to a missing file; "
                               "fix or remove the link first") from None
        if read_exact(change.path) != change.before:
            raise KitError(f"{change.path} changed since the preview was made; run the command again")
    for change in plan.changes:
        backup = None
        if change.write:
            if change.path.exists() and change.backup:
                backup = backup_name(change.path)
                shutil.copy2(change.path, backup)
                backups.append(backup)
            if change.after is None:
                change.path.unlink(missing_ok=True)
                to_prune += change.prune_dirs
            else:
                change.path.parent.mkdir(parents=True, exist_ok=True)
                # atomic, keeping the old file's mode; a live link stays a link
                atomicfile.write_atomic(change.path, change.after.encode("utf-8"))
        if change.state is not None:
            home, key, op, created, containers = change.state
            state = load_state(home)
            if op == "record":
                previous = state.get(key) if isinstance(state.get(key), dict) else {}
                state[key] = {"written_sha256": sha256_text(change.after or ""),
                              "backup": previous.get("backup") or (str(backup) if backup else None),
                              "created": previous.get("created", created),
                              "created_containers": [*previous.get("created_containers", []),
                                                     *containers],
                              "created_dirs": [*previous.get("created_dirs", []),
                                               *change.created_dirs]}
            else:
                state.pop(key, None)
            save_state(home, state)
    # After every delete, deepest first: a directory one file's install made
    # may still hold a file a later install added (rc-0.1b's extra stubs).
    prune(sorted(dict.fromkeys(to_prune), key=lambda d: len(d.parts), reverse=True))
    return backups


def carry_out(plan: Plan, out: TextIO) -> list[Path]:
    """Apply a plan whole: refuse its blocker before anything is written, then
    its ``pre`` steps, its file changes (``apply``) and its ``post`` steps."""
    if plan.blocker:
        raise KitError(Lines(plan.blocker, "nothing changed"))
    for step in plan.pre:
        step.run(out)
    backups = apply(plan)
    for backup in backups:
        out.write(f"kept a copy: {clean(backup)}\n")
    for step in plan.post:
        step.run(out)
    return backups


def purge_paths(home: Path, env: dict[str, str]) -> list[Path]:
    """The record file and its lock, as the emitters resolve them under ``home``."""
    configured = env.get(ENV_SINK)
    sinks = [Path(configured) if configured else paths.default_records_path(env, home)]
    if not configured:
        # rc-0.1b: a log_dir set in the user config or ALR_LOG_DIR moves the file.
        from alr_emit import config

        try:
            cfg = config.load_config(None, {**env, "HOME": str(home)})
            if cfg.sources["log_dir"] != "default":
                sinks.append(config.record_file(cfg, {**env, "HOME": str(home)}))
        except (config.ConfigError, OSError):
            pass
    # One entry per store: two configured paths that reach one file (a
    # symlinked default and its log_dir target) are listed once, by the
    # first, with the lock every writer of that file takes.
    out: list[Path] = []
    seen: set[str] = set()
    for sink in sinks:
        real = os.path.normcase(os.path.realpath(sink))
        if real in seen:
            continue
        seen.add(real)
        out += [p for p in (sink, sink_lock_path(sink)) if p.exists()]
    return out


def get(name: str, hermes_home: Path | None = None, wheel: Path | None = None) -> Harness:
    if hermes_home is not None or wheel is not None:
        if name != "hermes":
            option = "--hermes-home" if hermes_home is not None else "--wheel"
            raise KitError(f"{option} applies to the hermes harness only")
        return hermes_harness(hermes_home.expanduser().resolve() if hermes_home else None,
                              wheel=wheel.expanduser().resolve() if wheel else None)
    try:
        return HARNESSES[name]
    except KeyError:
        raise KitError(f"unknown harness {name!r}; one of {', '.join(HARNESSES)}") from None


# --------------------------------------------------------------------------
# ``alr hook``: what an installed hook runs
# --------------------------------------------------------------------------

def _claude_code(argv: list[str]) -> int:
    from alr_emit.adapters import claude_code
    return claude_code.main(argv)


def _claude_code_tag(argv: list[str]) -> int:
    from alr_emit import taghook
    return taghook.claude_main(argv)


def _grok(argv: list[str]) -> int:
    from alr_emit.adapters import grok_tui
    return grok_tui.main(argv)


def _grok_tag(argv: list[str]) -> int:
    from alr_emit import taghook
    return taghook.grok_main(argv)


# What each kit hook hands its event to. The headless Grok adapter runs per
# request, not from a hook, so it has no target here.
HOOK_TARGETS: dict[str, Callable[[list[str]], int]] = {
    "claude-code": _claude_code,
    "claude-code-tag": _claude_code_tag,
    "grok": _grok,
    "grok-tag": _grok_tag,
}


# --------------------------------------------------------------------------
# The load probe: ``hermes --run-module alr_emit.kit`` runs this under Hermes's
# own bootstrap, so it imports alr-emit from the environment Hermes's plugins see.
# --------------------------------------------------------------------------

class _ProbeContext:
    """A minimal stand-in for Hermes's plugin context: it records what the
    plugin's ``register`` asks for (``register_hook``, ``register_command`` or
    any other ``register_*``/method) and does nothing else."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Callable[..., None]:
        if name.startswith("__"):
            raise AttributeError(name)

        def record(*args: Any, **kwargs: Any) -> None:
            self.calls.append(name)

        return record


def _probe_plugin(directory: Path) -> dict[str, Any]:
    """Load the INSTALLED plugin's entry module from ``directory`` by file
    path, under a module name of its own, and run its ``register`` with a
    recording stand-in context. Raises whatever loading or ``register`` raised."""
    import importlib.util
    import uuid

    entry = directory / "__init__.py"
    if not entry.is_file():
        raise FileNotFoundError(f"no plugin entry module {entry}")
    name = f"_alr_emit_probe_plugin_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, entry,
                                                  submodule_search_locations=[str(directory)])
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # No __pycache__ in the plugin folder: the kit owns its files, and an
    # uninstall must find nothing there but them.
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
        register = getattr(module, "register", None)
        if not callable(register):
            raise AttributeError(f"{entry} defines no register(ctx)")
        ctx = _ProbeContext()
        register(ctx)
    finally:
        sys.modules.pop(name, None)
    return {"plugin": str(directory), "registered": len(ctx.calls)}


def _probe_main(environ: dict[str, str] | None = None) -> int:
    """Import alr-emit, then load the installed plugin and run its ``register``.

    The plugin directory comes from ``$ALR_EMIT_PROBE_PLUGIN`` (set by
    ``probe``), else ``$HERMES_HOME/plugins/alr-emit``. An environment
    variable, not an argument: UNVERIFIED whether ``hermes --run-module
    <module> <args>`` hands trailing arguments to the module's ``sys.argv``,
    while the environment reaches it as ``HERMES_HOME`` does. Prints
    ``PROBE_MARK`` + JSON on success, ``PROBE_FAIL_MARK`` + the exception's
    type, its ``exception_detail`` (what ``alr check`` shows) and its message
    (a machine field, never shown) on failure.
    """
    environ = os.environ if environ is None else environ
    import alr_emit
    from alr_emit.adapters import hermes  # noqa: F401  (what the plugin imports)

    named = environ.get(PROBE_PLUGIN_ENV)
    if named:
        directory = Path(named)
    elif environ.get("HERMES_HOME"):
        directory = Path(environ["HERMES_HOME"]) / "plugins" / HERMES_PLUGIN_NAME
    else:
        why = f"no plugin directory named (neither {PROBE_PLUGIN_ENV} nor HERMES_HOME is set)"
        print(PROBE_FAIL_MARK + " " + json.dumps(
            {"error": "LookupError", "detail": f"LookupError: {why}", "message": why}))
        return 1
    try:
        loaded = _probe_plugin(directory)
    except (Exception, SystemExit) as exc:
        # ``detail`` is what ``alr check`` shows; ``message`` is machine-read only.
        print(PROBE_FAIL_MARK + " " + json.dumps({"error": type(exc).__name__,
                                                  "detail": exception_detail(exc),
                                                  "message": str(exc)}))
        return 1
    print(PROBE_MARK + " " + json.dumps({"version": alr_emit.__version__,
                                         "file": str(Path(alr_emit.__file__).resolve()),
                                         **loaded}))
    return 0


if __name__ == "__main__":
    sys.exit(_probe_main())
