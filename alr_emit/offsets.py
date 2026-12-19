"""Where a reader of a record file stopped: the saved offset of one reader.

``alr syslog send`` keeps one per target and ``alr export --state`` keeps one
per state file; both are this module's ``Cursor``. Per input file it holds the
identity of the file (device, inode and a hash of its first bytes), the byte
offset just after the last line passed, and a hash of the bytes just before
that offset. The file is replaced atomically (temp file and rename), is kept
private (mode 0600), and no step follows a symbolic link.

``resume_point`` judges a saved entry against the file as it is now and
returns a ``Verdict``: resume at the offset, start (no entry yet), or
mismatch with its cause. What to do with a mismatch is the caller's: the
syslog sender warns and sends the file again from the start; an export
refuses.

Nothing here opens a network connection.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

from alr_emit.display import exception_detail
from alr_emit.paths import no_follow
from alr_emit.sink import SinkLockTimeout, exclusive_lock

HEAD_BYTES = 256                 # how much of a file's start identifies it, with its inode
TAIL_BYTES = 4096                # how much just before the cursor must still be the same


class Refused(Exception):
    """A request the command will not carry out (printed, exit status 1)."""


class Cursor:
    """Where a reader stopped, per file.

    One small JSON file. ``schema`` and ``ident`` are written into it and
    must match when it is read again, so a cursor of one kind (or of one
    target) is never read as another's.
    """

    def __init__(self, path: Path, lock_path: Path, schema: str, ident: str, *,
                 own_dir: bool, busy_text: str, reset_hint: str) -> None:
        self.dir = path.parent
        self.path = path
        self.lock_path = lock_path
        self.schema = schema
        self.ident = ident
        self.own_dir = own_dir          # a directory this cursor owns: made, and never a link
        self.busy_text = busy_text
        self.reset_hint = reset_hint
        self.files: dict[str, dict[str, Any]] = {}

    def _prepare(self, make: bool = True) -> None:
        if self.own_dir:
            if self.dir.is_symlink():
                raise Refused(f"{self.dir} is a symbolic link; refusing to keep a cursor there")
            if make:
                self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        elif not self.dir.is_dir():
            raise Refused(f"{self.dir} is not a directory; cannot keep a state file there")
        for path in (self.path, self.lock_path):
            if path.is_symlink():
                raise Refused(f"{path} is a symbolic link; refusing to follow it")

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the cursor's lock: one reader per cursor at a time."""
        self._prepare()
        try:
            with exclusive_lock(self.lock_path, timeout=0):
                yield
        except SinkLockTimeout:
            raise Refused(self.busy_text) from None

    def load(self, read_only: bool = False) -> None:
        """Read the saved cursor (none yet is fine), else Refused. ``read_only``
        makes nothing, not even the cursor's directory (a preview: no lock is
        taken, and the cursor may move under it)."""
        self._prepare(make=not read_only)
        try:
            fd = os.open(self.path, os.O_RDONLY | no_follow(self.path))
        except FileNotFoundError:
            self.files = {}
            return
        except OSError as exc:
            raise Refused(f"cursor {self.path} cannot be opened: {exc.strerror or exception_detail(exc)}") from None
        try:
            with os.fdopen(fd, "rb") as fh:
                doc = json.loads(fh.read().decode("utf-8"))
            if doc.get("schema") != self.schema or doc.get("target") != self.ident:
                raise ValueError("not this cursor")
            files = doc["files"]
            for entry in files.values():
                if not all(isinstance(entry.get(k), v) for k, v in (
                        ("dev", int), ("ino", int), ("offset", int), ("head_len", int),
                        ("head_sha256", str))) or entry["offset"] < 0:
                    raise ValueError("bad entry")
                # an entry written before the tail check existed has no tail: it is
                # never resumed unchecked (see resume_point)
                if "tail_len" in entry and not (
                        isinstance(entry["tail_len"], int)
                        and isinstance(entry.get("tail_sha256"), str)
                        and 0 <= entry["tail_len"] <= min(entry["offset"], TAIL_BYTES)):
                    raise ValueError("bad entry")
        except (ValueError, AttributeError, TypeError, OSError):
            raise Refused(f"cursor {self.path} is unreadable; {self.reset_hint}") from None
        self.files = files

    def save(self, files: dict[str, dict[str, Any]], durable: bool = False) -> None:
        """Write ``files`` as the cursor, atomically; OSError or Refused on failure."""
        self._prepare()
        doc = {"schema": self.schema, "target": self.ident, "files": files}
        data = (json.dumps(doc, sort_keys=True, indent=1) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd, tmp = -1, ""
        for attempt in range(100):
            tmp = f"{self.path}.{os.getpid()}.{attempt}.tmp"
            try:
                fd = os.open(tmp, flags, 0o600)
                break
            except FileExistsError:
                continue
        if fd < 0:
            raise OSError("cannot create a temporary cursor file")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                if durable:
                    os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        self.files = files

    def sync(self) -> None:
        """Make what was saved durable (called once, when the run ends)."""
        if not self.files:
            return
        with contextlib.suppress(OSError):
            fd = os.open(self.path, os.O_RDONLY | no_follow(self.path))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


def entry(st: os.stat_result, head: bytes, item: Any) -> dict[str, Any]:
    """The cursor entry for a file read up to just after ``item``.

    ``item`` has ``end`` (the byte offset just after its line) and ``tail``
    (the last TAIL_BYTES, at most, of the file up to ``end``). Besides the
    file's identity the entry keeps a hash of the bytes just before the
    offset (up to TAIL_BYTES, ending in the line terminator), so a file
    rewritten in place, even one that keeps its start, is not resumed from
    the middle of a line.
    """
    kept = head[:min(len(head), item.end)]
    return {"dev": st.st_dev, "ino": st.st_ino, "offset": item.end, "head_len": len(kept),
            "head_sha256": hashlib.sha256(kept).hexdigest(), "tail_len": len(item.tail),
            "tail_sha256": hashlib.sha256(item.tail).hexdigest()}


def line_number_at(fh, offset: int) -> int:
    """The number of the line that starts at byte ``offset``."""
    fh.seek(0)
    count, left = 1, offset
    while left > 0:
        chunk = fh.read(min(1 << 20, left))
        if not chunk:
            break
        count += chunk.count(b"\n")
        left -= len(chunk)
    return count


def tail_matches(fh, saved: dict[str, Any]) -> bool:
    """Whether the bytes just before the cursor's offset are still the ones passed.

    They must end in a line terminator (the offset is a line's end) and hash
    to the saved value. An entry without a tail cannot be checked: no match.
    """
    offset, size = saved["offset"], saved.get("tail_len")
    if size is None:
        return False
    if offset == 0:
        return size == 0
    fh.seek(offset - size)
    tail = fh.read(size)
    return (len(tail) == size and tail.endswith(b"\n")
            and hashlib.sha256(tail).hexdigest() == saved["tail_sha256"])


RESUME = "resume"
NEW = "new"
MISMATCH = "mismatch"
SHORTER = "shorter"        # the file is shorter than the saved offset
REPLACED = "replaced"      # another file is at the path (device or inode differs)
REWRITTEN = "rewritten"    # the same file, but its start or the bytes before the offset changed


class Verdict(NamedTuple):
    kind: str          # RESUME, NEW or MISMATCH
    offset: int        # where to read from (0 unless RESUME)
    line_no: int       # the number of the line at ``offset``
    cause: str = ""    # for MISMATCH: SHORTER, REPLACED or REWRITTEN


def resume_point(fh, st: os.stat_result, saved: dict[str, Any] | None) -> Verdict:
    """Judge the saved entry of one file against the open file ``fh`` (``st``)."""
    if saved is None:
        return Verdict(NEW, 0, 1)
    fh.seek(0)
    head = fh.read(saved["head_len"])
    if saved["dev"] != st.st_dev or saved["ino"] != st.st_ino:
        return Verdict(MISMATCH, 0, 1, REPLACED)
    if st.st_size < saved["offset"]:
        return Verdict(MISMATCH, 0, 1, SHORTER)
    if not (len(head) == saved["head_len"]
            and hashlib.sha256(head).hexdigest() == saved["head_sha256"]
            and tail_matches(fh, saved)):
        return Verdict(MISMATCH, 0, 1, REWRITTEN)
    return Verdict(RESUME, saved["offset"], line_number_at(fh, saved["offset"]))
