"""``alr uninstall <harness> --purge``: delete one harness's records, no one else's.

All harnesses write to ONE shared record file, so a purge for one harness
rewrites that file without the harness's records and keeps every other
line byte for byte. The rewrite is atomic (a temp file in the same
directory, then ``os.replace``) and runs under the sink's lock, which
every append to the file takes too (``JsonlSink.__call__``), so a record
any harness appends meanwhile waits and lands in the new file.

Each line is read by the one strict reader, ``jsonl.parse_line``, the
reader ``alr check`` and the viewer use (with the viewer's number mode for
plans and acceptances). A line that reader refuses, for any reason (not
valid UTF-8, not JSON, too deep, a repeated key, a number that is not
finite, text that is not valid Unicode, not a JSON object), might be
another harness's record, and the purge does not guess: the line is NEVER
deleted. It stays byte for byte, and the purge names it
(``FilePurge.unreadable``); every other line is judged as below. A file
that cannot be read at all refuses the purge, changing nothing.

A record is the harness's when its ``harness`` field names it (the names
the emitters write: each adapter's ``HARNESS``, ``record_names``). A
grade, cost correction or tag event that names only requests of the purged records goes with them; one
that also names a request a kept record has stays. Every other line (a
blank line, a document of another schema) stays.

An amendment goes only when its owner is PROVEN to be purged records
alone. In a file that holds any line the strict reader refuses, that line
might be the record that owns it (its request_id is never guessed), so an
amendment no readable kept record owns stays there, and the purge names it
(``FilePurge.owner_unknown``).

Only a non-empty string ``request_id`` proves which request a line
belongs to. A record or amendment whose ``request_id`` is missing, empty
or not a string proves no owner, so such an amendment is never deleted
(and not named: no refused line kept it).
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alr_emit import jsonl, plans
from alr_emit.display import exception_detail
from alr_emit.sink import SinkLockTimeout, exclusive_lock, sink_lock_path

RECORD_SCHEMA = "alr/0.1"
AMENDMENT_SCHEMAS = ("alr-grade/0.1", "alr-cost/0.1", "alr-tag/0.1")
LIST_LIMIT = 10


class PurgeRefused(Exception):
    """A purge that cannot go ahead; nothing was changed."""


def emitters() -> dict[str, tuple[Any, ...]]:
    """The kit's harness name -> the adapter modules that emit its records.

    The ``harness`` value a record carries is read from each module's own
    ``HARNESS`` constant, never copied here, so a renamed emitter is
    purged by its new name.
    """
    from alr_emit.adapters import claude_code, grok, grok_tui, hermes, sdk

    return {"claude-code": (claude_code,), "grok": (grok, grok_tui),
            "claude-sdk": (sdk,), "hermes": (hermes,)}


def record_names(harness: str) -> tuple[str, ...]:
    """The ``harness`` values of the records that belong to the kit's harness ``harness``.

    Read from the emitting adapters' ``HARNESS`` constants (``emitters``).
    A name the kit does not know owns no records: ``()``, so nothing is
    deleted.
    """
    return tuple(dict.fromkeys(m.HARNESS for m in emitters().get(harness, ())))


@dataclass
class FilePurge:
    """What a purge would do to one record file.

    ``keep`` counts every non-blank line that stays, the unreadable ones
    too, so a file left with only an unreadable line is rewritten, never
    removed.
    """

    path: Path
    delete: list[str] = field(default_factory=list)   # one summary line per document
    keep: int = 0                                     # non-blank lines that stay
    lines: list[tuple[bytes, bool]] = field(default_factory=list)   # (raw line, delete?)
    # (line number, the reader's fixed reason) for each line the strict reader
    # refuses; such a line is never deleted and is counted in ``keep``.
    unreadable: list[tuple[int, str]] = field(default_factory=list)
    # line numbers of the grades, cost corrections and tag events kept only
    # because a line of the file could not be read (their owner is unknown)
    owner_unknown: list[int] = field(default_factory=list)

    @property
    def records(self) -> int:
        return len(self.delete)


def _exact(doc: dict[str, Any]) -> bool:
    # The viewer's number mode (``viewer.corpus.parse_line``): plans and acceptances exact.
    return plans.schema_of(doc) is not None


def _request_id(doc: dict[str, Any]) -> str | None:
    """The document's ``request_id`` when it is a non-empty string, else ``None``.

    Only such a value proves which request a record or amendment belongs
    to; a missing, empty or non-string one proves nothing.
    """
    rid = doc.get("request_id")
    return rid if isinstance(rid, str) and rid else None


def plan(path: Path, names: tuple[str, ...]) -> FilePurge:
    """Read ``path`` and decide each line; raises ``PurgeRefused`` when it cannot be read.

    A line the strict reader refuses is kept and named in ``unreadable``.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PurgeRefused(f"{path}: cannot read: {exc.strerror or exception_detail(exc)}") from exc
    docs: list[tuple[bytes, dict[str, Any] | None]] = []
    unreadable: list[tuple[int, str]] = []
    for number, raw in enumerate(io.BytesIO(data), start=1):
        text = raw[len(jsonl.BOM):] if number == 1 and raw.startswith(jsonl.BOM) else raw
        doc, reason = jsonl.parse_line(text.rstrip(b"\n"), exact=_exact)
        if reason is not None:
            unreadable.append((number, reason))
        docs.append((raw, doc))
    gone = {i for i, (_, d) in enumerate(docs)
            if d and d.get("alr_schema") == RECORD_SCHEMA and d.get("harness") in names}
    purged_rids = {r for i in gone if (r := _request_id(docs[i][1])) is not None}
    kept_rids = {r for i, (_, d) in enumerate(docs)
                 if d and d.get("alr_schema") == RECORD_SCHEMA and i not in gone
                 and (r := _request_id(d)) is not None}
    out = FilePurge(path, unreadable=unreadable, keep=len(unreadable))
    for i, (raw, doc) in enumerate(docs):
        rid = _request_id(doc) if doc else None
        orphaned = bool(
            doc and doc.get("alr_schema") in AMENDMENT_SCHEMAS
            and rid is not None and rid in purged_rids and rid not in kept_rids)
        # A refused line may be the record that owns it: its owner is not proven
        # to be purged records alone, so it stays and is named.
        if orphaned and unreadable:
            out.owner_unknown.append(i + 1)
        drop = i in gone or (orphaned and not unreadable)
        out.lines.append((raw, drop))
        if drop:
            out.delete.append(_summary(doc))
        elif doc is not None:
            out.keep += 1
    return out


def _summary(doc: dict[str, Any]) -> str:
    kind = "record" if doc.get("alr_schema") == RECORD_SCHEMA else str(doc.get("alr_schema"))
    bits = [kind, str(doc.get("alr_id") or doc.get("tag_id") or doc.get("grade_id")
                      or doc.get("correction_id") or "?")]
    for key in ("finished_at", "model", "request_id"):
        if doc.get(key):
            bits.append(str(doc[key]))
    return " ".join(b.replace("\n", "?").replace("\x1b", "?") for b in bits)


def carry_out(path: Path, names: tuple[str, ...], *,
              before_replace: Callable[[Path], None] | None = None) -> int:
    """Rewrite ``path`` without the harness's records; returns how many documents went.

    Under the sink's lock, the file is read again (it may have grown since
    the preview); a line the strict reader refuses stays, byte for byte.
    Nothing left but blank lines removes the file and its
    lock; nothing to delete leaves the file untouched. ``path`` may be a
    symlink: its target is the file rewritten or removed, and the link
    itself is left in place, dangling once the target is removed. A writer
    refuses to append through a dangling link (``sink.refuse_dangling_link``)
    and creates nothing where it points. A temp file an
    earlier purge left when it died before its rename is removed first
    (``_clear_stale_temps``). ``before_replace``
    (for tests) runs with the temp file's path after it is written and
    before it is renamed over ``path`` (with ``path`` itself before it is
    removed), the lock still held.
    """
    # The lock is the one every writer takes, named from the record file's
    # real path (``sink_lock_path``), so a writer configured with a symlink
    # and one configured with its target wait on the same lock file. A
    # symlinked record file is purged where it really lives, so the link
    # stays a link and its target is the file that changes.
    lock = sink_lock_path(path)
    path = Path(os.path.realpath(path))
    with exclusive_lock(lock):
        _clear_stale_temps(path)
        current = plan(path, names)
        if not current.records:
            return 0
        if current.keep:
            _rewrite(path, current, before_replace)
            return current.records
        if before_replace is not None:
            before_replace(path)
        path.unlink()
        if _UNLINK_WHILE_OPEN:
            # The lock file goes while it is still held: a writer waiting on it
            # finds it gone once it gets it and locks the new one instead
            # (``exclusive_lock``), so two writers never hold two lock files.
            with contextlib.suppress(OSError):
                lock.unlink()
    if not _UNLINK_WHILE_OPEN:
        _unlink_released_lock(lock)
    return current.records


# Windows cannot unlink a file any handle has open, the purge's own lock among them.
_UNLINK_WHILE_OPEN = os.name != "nt"


def left_lock(path: Path) -> Path | None:
    """The lock file of the record file ``path`` when the record file is gone and the
    lock is not (a writer took the lock after the last purge, then wrote nothing),
    else None."""
    lock = sink_lock_path(path)
    return lock if lock.exists() and not os.path.lexists(os.path.realpath(path)) else None


def remove_left_lock(path: Path) -> bool:
    """Remove ``left_lock(path)`` once the purge can take it: never while another holder
    has it (that holder keeps it), and not if the record file came back meanwhile (the
    lock is that file's again). Removed as ``carry_out`` removes a lock: while held
    where an open file can be unlinked, else once released. True when it went."""
    lock = left_lock(path)
    if lock is None:
        return False
    try:
        with exclusive_lock(lock, timeout=0):
            if os.path.lexists(os.path.realpath(path)):
                return False
            if _UNLINK_WHILE_OPEN:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(lock)
    except SinkLockTimeout:
        return False
    if not _UNLINK_WHILE_OPEN:
        _unlink_released_lock(lock)
    return not lock.exists()


def _unlink_released_lock(lock: Path) -> None:
    """Where an open file cannot be unlinked (Windows): remove the lock file once the
    purge has released and closed it. Left only when it is gone already or another
    writer has it open now (a sharing violation: it is in use, and that writer
    locks it); any other error is raised."""
    try:
        os.unlink(lock)
    except FileNotFoundError:
        pass
    except PermissionError as exc:
        # Only a sharing violation (winerror 32: another process has it open now) is
        # left: the lock is in use and stays with that writer. An access denied
        # (winerror 5) or any other refusal is raised.
        if getattr(exc, "winerror", None) != _ERROR_SHARING_VIOLATION:
            raise


_ERROR_SHARING_VIOLATION = 32   # Windows: the file is open in another process


def _clear_stale_temps(path: Path) -> None:
    """Remove the temp files a purge of ``path`` left when it died before its rename.

    Called under the lock, so no purge is writing one now. Only a regular
    file named as ``_rewrite`` names its temp file (``<name>.<8 chars>.tmp``)
    goes; the record file itself is never touched here.
    """
    pattern = re.compile(re.escape(path.name) + r"\.[a-z0-9_]{8}\.tmp")
    try:
        entries = list(os.scandir(path.parent))
    except OSError:
        return
    for entry in entries:
        if not pattern.fullmatch(entry.name):
            continue
        try:
            if stat.S_ISREG(entry.stat(follow_symlinks=False).st_mode):
                os.unlink(entry.path)
        except OSError:
            continue


def _rewrite(path: Path, current: FilePurge,
             before_replace: Callable[[Path], None] | None = None) -> None:
    """Write ``current``'s kept lines to a temp file beside ``path`` and rename it over."""
    body = b"".join(raw for raw, drop in current.lines if not drop)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        shutil.copymode(path, tmp)
        if before_replace is not None:
            before_replace(Path(tmp))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
