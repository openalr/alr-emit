"""``alr syslog send``: forward records already on disk to a syslog receiver.

A reader, like the rest of ``alr``: it reads record files and sends what it
read. No hook, adapter or emit path imports this module (the command in
``viewer/cli.py`` imports it only when it runs), so recording a turn never
touches the network.

Each line of each file becomes one RFC 5424 message (``syslog_frame``);
only TCP and TLS targets exist, framed by octet counting. The sockets live
in ``syslog_transport``, imported only when a send is not a ``--dry-run``.

Messages to the user name a ``file:line`` and a fixed reason, never the
content of a record.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

from alr_emit import syslog_frame as frame
from alr_emit.display import clean, exception_detail, refusal_text
from alr_emit.paths import no_follow
from alr_emit.sink import SinkLockTimeout, exclusive_lock
from alr_emit.tags import _emit_home

SCHEMES = ("tcp", "tls")
MAX_REPORTED_LINES = 20          # file:line notes printed per run; the count is exact
CURSOR_SCHEMA = "alr-syslog-cursor/0.1"
HEAD_BYTES = 256                 # how much of a file's start identifies it, with its inode
TAIL_BYTES = 4096                # how much just before the cursor must still be the same
BATCH_FRAMES = 256               # a checkpoint after at most this many frames ...
BATCH_BYTES = 1 << 20            # ... or this many bytes, whichever comes first


TLS_MIN_PYTHON = (3, 11)         # a send over tls:// needs this Python or later
OPENSSL_WARN_BELOW = (3, 0)      # alr check warns when the linked OpenSSL is older


class Refused(Exception):
    """A request the command will not carry out (printed, exit status 1)."""


def _python_version() -> tuple[int, int]:
    return (sys.version_info[0], sys.version_info[1])


def _openssl_version() -> tuple[tuple[int, int], str]:
    """The linked OpenSSL as ``((major, minor), its version text)``, read by the
    transport module (the one module that imports ``ssl``), imported only here."""
    from alr_emit import syslog_transport

    return syslog_transport.openssl_version()


def tls_python_refusal() -> str | None:
    """The one line a send over ``tls://`` refuses with on a Python older than
    ``TLS_MIN_PYTHON``; None where TLS is supported."""
    have = _python_version()
    if have >= TLS_MIN_PYTHON:
        return None
    need = ".".join(map(str, TLS_MIN_PYTHON))
    return (f"syslog over TLS needs Python {need} or later (this is Python "
            f"{have[0]}.{have[1]}); nothing was sent")


def openssl_check_lines() -> list[str]:
    """``alr check``: one warning line when this Python's OpenSSL is older than
    ``OPENSSL_WARN_BELOW``, else none."""
    have, text = _openssl_version()
    if have >= OPENSSL_WARN_BELOW:
        return []
    need = ".".join(map(str, OPENSSL_WARN_BELOW))
    return [f"warning: this Python is linked with {clean(text)[:64]}, older than OpenSSL "
            f"{need}; alr syslog send over tls:// is not supported with it"]


@dataclass(frozen=True)
class Target:
    scheme: str       # "tcp" or "tls"
    host: str
    port: int

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"



def is_loopback_address(address: str) -> bool:
    """Whether ``address`` (an IP address as a socket reports it) is loopback.

    Decided from the address actually connected to, never from a host name:
    a name such as ``localhost`` resolves through the system's resolver,
    which can map it anywhere. An IPv4-mapped IPv6 address is judged as the
    IPv4 address it carries.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def parse_target(text: str) -> Target:
    """``tcp://HOST:PORT`` or ``tls://HOST:PORT``, else Refused.

    Nothing of ``text`` is echoed beyond its scheme: a target is the one
    place a credential could be typed by mistake.
    """
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise Refused("--to must be tcp://HOST:PORT or tls://HOST:PORT") from None
    if scheme == "udp":
        raise Refused(
            "UDP is not offered: a record can exceed datagram size limits and RFC 5424 lets a "
            "receiver truncate an over-long message, so producers SHOULD use a stream "
            "transport; use tcp://HOST:PORT or tls://HOST:PORT")
    if scheme not in SCHEMES:
        raise Refused("--to must be tcp://HOST:PORT or tls://HOST:PORT")
    if parts.username is not None or parts.password is not None:
        raise Refused("--to takes no credentials; none are accepted")
    if parts.path or parts.query or parts.fragment:
        raise Refused("--to must be tcp://HOST:PORT or tls://HOST:PORT, with nothing after the port")
    if not host or port is None or not 1 <= port <= 65535:
        raise Refused("--to needs a host and a port from 1 to 65535")
    return Target(scheme, host, port)


@dataclass
class Item:
    """One line of a record file, judged."""

    kind: str                 # "frame" | "bad" | "blank" | "torn"
    where: str                # "<file>:<line>"
    end: int                  # byte offset just after this line
    tail: bytes = b""         # the last TAIL_BYTES (at most) of the file up to ``end``
    message: bytes = b""      # the SYSLOG-MSG, for a frame
    reason: str = ""          # why not, for a bad line


def scan(fh, path: str, start: int = 0, line_no: int = 1, *,
         facility: int, hostname: str | None) -> Iterator[Item]:
    """Judge every line of the open binary file from byte ``start``.

    ``line_no`` is the number of the line at ``start``. A last line with no
    terminator may still be being written: it is reported as ``torn`` and
    nothing after it is read.
    """
    fh.seek(max(0, start - TAIL_BYTES))
    tail = fh.read(start - fh.tell())
    fh.seek(start)
    offset = start
    for raw in fh:
        where = f"{path}:{line_no}"
        if not raw.endswith(b"\n"):
            yield Item("torn", where, offset)
            return
        end = offset + len(raw)
        tail = (tail + raw[-TAIL_BYTES:])[-TAIL_BYTES:]
        try:
            message = frame.build_message(raw, facility=facility, hostname=hostname)
        except frame.NotARecord as exc:
            kind = "blank" if exc.reason == "empty" else "bad"
            yield Item(kind, where, end, tail, reason=exc.reason)
        else:
            yield Item("frame", where, end, tail, message=message)
        offset = end
        line_no += 1


@dataclass
class Tally:
    sent: int = 0             # confirmed at a checkpoint
    unconfirmed: int = 0      # written to the socket, not confirmed yet
    unsaved: int = 0          # confirmed, but the cursor has not been saved past them
    bad: int = 0
    blank: int = 0
    torn: int = 0
    noted: int = 0

    def note_bad(self, item: Item, err: TextIO) -> None:
        self.bad += 1
        if self.noted < MAX_REPORTED_LINES:
            self.noted += 1
            print(f"alr: {clean(item.where)}: {item.reason}", file=err)

    def summary(self, err: TextIO) -> None:
        if self.bad > MAX_REPORTED_LINES:
            print(f"alr: ... and {self.bad - MAX_REPORTED_LINES} more", file=err)
        if self.bad:
            print(f"alr: {self.bad} lines were not sent (each named above, up to "
                  f"{MAX_REPORTED_LINES}, with its reason)", file=err)
        if self.blank:
            print(f"alr: {self.blank} blank lines skipped", file=err)


def _files(args: argparse.Namespace) -> list[Path]:
    from alr_emit.sink import resolve_sink_path
    from alr_emit.viewer.corpus import expand_paths

    named = list(getattr(args, "files", None) or [])
    if not named:
        default = resolve_sink_path()
        if not Path(default).exists():
            raise Refused(f"no records yet: {default} does not exist "
                          "(set $ALR_EMIT_SINK or name a file)")
        named = [str(default)]
    for raw in named:
        if not Path(raw).exists():
            raise Refused(f"cannot read {raw}: no such file or directory")
    return expand_paths(named)


def _validate(args: argparse.Namespace) -> tuple[Target, int, str | None, str | None]:
    target = parse_target(args.to)
    facility = args.facility
    try:
        frame.priority(facility)
    except ValueError as exc:
        raise Refused(str(exc)) from None
    hostname = args.hostname
    if hostname is not None:
        try:
            frame.header_field("HOSTNAME", hostname)
        except ValueError as exc:
            raise Refused(str(exc)) from None
    ca_file = args.ca_file
    if ca_file is not None:
        if target.scheme != "tls":
            raise Refused("--ca-file is for tls:// targets only")
        if not os.path.isfile(ca_file) or not os.access(ca_file, os.R_OK):
            raise Refused(f"cannot read --ca-file {ca_file}")
    return target, facility, hostname, ca_file


def _dry_run(paths: list[Path], facility: int, hostname: str | None,
             out: TextIO, err: TextIO) -> int:
    tally = Tally()
    for path in paths:
        try:
            with open(path, "rb") as fh:
                for item in scan(fh, str(path), facility=facility, hostname=hostname):
                    if item.kind == "frame":
                        out.write(frame.frame(item.message).decode("utf-8") + "\n")
                        tally.sent += 1
                    elif item.kind == "bad":
                        tally.note_bad(item, err)
                    elif item.kind == "blank":
                        tally.blank += 1
                    else:
                        tally.torn += 1
                        print(f"alr: {clean(item.where)}: unterminated last line left for a later run",
                              file=err)
        except OSError as exc:
            raise Refused(f"cannot read {path}: {exc.strerror or exception_detail(exc)}") from None
    tally.summary(err)
    print(f"alr: dry run: {tally.sent} frames shown, nothing sent", file=err)
    return 1 if tally.bad else 0


class Cursor:
    """Where a send to one target stopped, per file.

    One small JSON file under ``<alr state directory>/syslog/``, named by a
    hash of the target. Per file it keeps the identity (device, inode and a
    hash of the file's first bytes) and the byte offset just after the last
    line passed at a confirmed checkpoint. It is replaced atomically (temp
    file and rename), and no step follows a symbolic link.
    """

    def __init__(self, target: Target) -> None:
        self.target = target
        self.dir = _emit_home(os.environ) / "syslog"
        name = hashlib.sha256(target.url.encode("utf-8")).hexdigest()[:32]
        self.path = self.dir / f"{name}.json"
        self.lock_path = self.dir / f"{name}.lock"
        self.files: dict[str, dict[str, Any]] = {}

    def _prepare(self) -> None:
        if self.dir.is_symlink():
            raise Refused(f"{self.dir} is a symbolic link; refusing to keep a cursor there")
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in (self.path, self.lock_path):
            if path.is_symlink():
                raise Refused(f"{path} is a symbolic link; refusing to follow it")

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the target's lock: one send to a target at a time."""
        self._prepare()
        try:
            with exclusive_lock(self.lock_path, timeout=0):
                yield
        except SinkLockTimeout:
            raise Refused(f"another alr syslog send to {self.target.url} is already running") \
                from None

    def load(self) -> None:
        """Read the saved cursor (none yet is fine), else Refused."""
        self._prepare()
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
            if doc.get("schema") != CURSOR_SCHEMA or doc.get("target") != self.target.url:
                raise ValueError("not this target's cursor")
            files = doc["files"]
            for entry in files.values():
                if not all(isinstance(entry.get(k), v) for k, v in (
                        ("dev", int), ("ino", int), ("offset", int), ("head_len", int),
                        ("head_sha256", str))) or entry["offset"] < 0:
                    raise ValueError("bad entry")
                # an entry written before the tail check existed has no tail: it is
                # resent from the start (see _resume_point), never resumed unchecked
                if "tail_len" in entry and not (
                        isinstance(entry["tail_len"], int)
                        and isinstance(entry.get("tail_sha256"), str)
                        and 0 <= entry["tail_len"] <= min(entry["offset"], TAIL_BYTES)):
                    raise ValueError("bad entry")
        except (ValueError, AttributeError, TypeError, OSError):
            raise Refused(f"cursor {self.path} is unreadable; remove it to send from the "
                          "start again") from None
        self.files = files

    def save(self, files: dict[str, dict[str, Any]], durable: bool = False) -> None:
        """Write ``files`` as the cursor, atomically; OSError or Refused on failure."""
        self._prepare()
        doc = {"schema": CURSOR_SCHEMA, "target": self.target.url, "files": files}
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


def _entry(st: os.stat_result, head: bytes, item: Item) -> dict[str, Any]:
    """The cursor entry for a file read up to just after ``item``.

    Besides the file's identity it keeps a hash of the bytes just before the
    offset (up to TAIL_BYTES, ending in the line terminator), so a file
    rewritten in place, even one that keeps its start, is not resumed from
    the middle of a line.
    """
    kept = head[:min(len(head), item.end)]
    return {"dev": st.st_dev, "ino": st.st_ino, "offset": item.end, "head_len": len(kept),
            "head_sha256": hashlib.sha256(kept).hexdigest(), "tail_len": len(item.tail),
            "tail_sha256": hashlib.sha256(item.tail).hexdigest()}


def _line_number_at(fh, offset: int) -> int:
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


def _tail_matches(fh, entry: dict[str, Any]) -> bool:
    """Whether the bytes just before the cursor's offset are still the ones sent.

    They must end in a line terminator (the offset is a line's end) and hash
    to the saved value. An entry without a tail cannot be checked: no match.
    """
    offset, size = entry["offset"], entry.get("tail_len")
    if size is None:
        return False
    if offset == 0:
        return size == 0
    fh.seek(offset - size)
    tail = fh.read(size)
    return (len(tail) == size and tail.endswith(b"\n")
            and hashlib.sha256(tail).hexdigest() == entry["tail_sha256"])


def _resume_point(fh, st: os.stat_result, entry: dict[str, Any] | None,
                  path: Path, err: TextIO) -> tuple[int, int]:
    """(byte offset, line number) to read from: the cursor's, or 0 with a warning."""
    if entry is None:
        return 0, 1
    fh.seek(0)
    head = fh.read(entry["head_len"])
    same = (entry["dev"] == st.st_dev and entry["ino"] == st.st_ino
            and st.st_size >= entry["offset"] and len(head) == entry["head_len"]
            and hashlib.sha256(head).hexdigest() == entry["head_sha256"]
            and _tail_matches(fh, entry))
    if not same:
        print(f"alr: {clean(path)}: file replaced or shorter than when last sent, or rewritten "
              "before where the last send stopped; sending it again from the start",
              file=err)
        return 0, 1
    return entry["offset"], _line_number_at(fh, entry["offset"])


def _warn_if_clear_text_leaves_the_host(target: Target, conn: Any, err: TextIO) -> None:
    try:
        peer = conn.peer_address
    except OSError:
        peer = None
    if peer is not None and is_loopback_address(peer):
        return
    where = f" (connected to {peer})" if peer else ""
    print(f"alr: warning: {clean(target.url)} is tcp://{clean(where)}, not a loopback address: records "
          "travel in clear text; use tls:// to protect them", file=err)


class _Lost(Exception):
    """The stream to the receiver failed; ``why`` is a fixed phrase."""


def _why(exc: OSError) -> str:
    verify = getattr(exc, "verify_message", None)
    if verify:
        return f"TLS verification failed ({verify})"
    if exc.__class__.__name__.startswith("SSL"):
        return f"TLS failed ({exc.__class__.__name__})"
    if isinstance(exc, TimeoutError):
        return "timed out waiting for the receiver"
    return exc.strerror or exc.__class__.__name__


def _deliver(target: Target, ca_file: str | None, paths: list[Path], facility: int,
             hostname: str | None, cursor: Cursor, out: TextIO, err: TextIO,
             connect: Callable[..., Any]) -> int:
    """Send every new frame; the cursor moves only at a confirmed checkpoint.

    A frame written to the socket is only "written, unconfirmed": the local
    kernel took it, nothing more. It counts as sent, and the cursor may pass
    it, once a checkpoint confirms every byte up to it reached the
    receiver: the receiver's TCP acknowledged them (after each batch, where
    the socket can report that), or the receiver closed the connection
    cleanly after reading them (at the end of the run, everywhere).
    """
    tally = Tally()
    conn = None
    status = 0
    pending: dict[str, dict[str, Any]] = {}     # cursor entries not saved yet
    batch_frames = batch_bytes = 0

    def save_pending() -> None:
        if not pending:
            return
        try:
            cursor.save({**cursor.files, **pending})
        except OSError as exc:
            raise _Lost(f"cannot save the cursor {cursor.path}: {exc.strerror or exception_detail(exc)}; a "
                        "re-run sends again the records since the last saved checkpoint") \
                from None
        pending.clear()
        tally.unsaved = 0

    def confirmed() -> None:
        tally.sent += tally.unconfirmed
        tally.unsaved += tally.unconfirmed
        tally.unconfirmed = 0
        save_pending()

    try:
        for path in paths:
            key = os.path.abspath(path)
            try:
                with open(path, "rb") as fh:
                    st = os.fstat(fh.fileno())
                    head = fh.read(HEAD_BYTES)
                    offset, line_no = _resume_point(fh, st, cursor.files.get(key), path, err)
                    for item in scan(fh, str(path), offset, line_no,
                                     facility=facility, hostname=hostname):
                        if item.kind == "torn":
                            tally.torn += 1
                            print(f"alr: {clean(item.where)}: unterminated last line left for a "
                                  "later run", file=err)
                            break
                        if item.kind == "bad":
                            tally.note_bad(item, err)
                        elif item.kind == "blank":
                            tally.blank += 1
                        else:
                            if conn is None:
                                try:
                                    conn = connect(target, ca_file)
                                except OSError as exc:
                                    raise _Lost(f"cannot connect to {target.url}: "
                                                f"{_why(exc)}") from None
                                if target.scheme == "tcp":
                                    _warn_if_clear_text_leaves_the_host(target, conn, err)
                            data = frame.frame(item.message)
                            try:
                                conn.sendall(data)
                            except OSError as exc:
                                raise _Lost(f"connection to {target.url} lost: {_why(exc)}; "
                                            "the cursor stays at the last confirmed "
                                            "checkpoint") from None
                            tally.unconfirmed += 1
                            batch_frames += 1
                            batch_bytes += len(data)
                        pending[key] = _entry(st, head, item)
                        if batch_frames >= BATCH_FRAMES or batch_bytes >= BATCH_BYTES:
                            batch_frames = batch_bytes = 0
                            try:
                                if conn.checkpoint():
                                    confirmed()
                            except OSError as exc:
                                raise _Lost(f"connection to {target.url} lost: {_why(exc)}; "
                                            "the cursor stays at the last confirmed "
                                            "checkpoint") from None
                    if tally.unconfirmed == 0:
                        save_pending()      # nothing in flight: skipped lines can be passed
            except OSError as exc:
                raise _Lost(f"cannot read {path}: {exc.strerror or exception_detail(exc)}") from None
        if conn is not None:
            done, conn = conn, None
            try:
                done.finish()
            except OSError as exc:
                raise _Lost(f"the receiver at {target.url} did not close the connection "
                            f"cleanly: {_why(exc)}; the cursor stays at the last confirmed "
                            "checkpoint") from None
        confirmed()
    except _Lost as lost:
        print(f"alr: {refusal_text(lost)}", file=err)
        status = 1
    finally:
        if conn is not None:
            conn.close()
        cursor.sync()
    tally.summary(err)
    counts = (f"sent {tally.sent} records to {clean(target.url)}; "
              f"written, unconfirmed: {tally.unconfirmed}")
    if status == 0:
        out.write(counts + "\n")
    elif tally.unsaved:
        print(f"alr: {counts} (the cursor was not saved past the last {tally.unsaved} sent, "
              f"so a re-run sends {tally.unsaved + tally.unconfirmed} records again: every "
              "record since the last saved cursor)", file=err)
    elif tally.sent or tally.unconfirmed:
        print(f"alr: {counts} (a re-run sends the unconfirmed records again)", file=err)
    return 1 if (status or tally.bad) else 0


def run(args: argparse.Namespace, out: TextIO, err: TextIO | None = None, *,
        connect: Callable[..., Any] | None = None) -> int:
    err = err or sys.stderr
    target, facility, hostname, ca_file = _validate(args)
    paths = _files(args)
    if args.dry_run:
        return _dry_run(paths, facility, hostname, out, err)
    if target.scheme == "tls":
        refusal = tls_python_refusal()
        if refusal:
            raise Refused(refusal)
    if connect is None:
        from alr_emit import syslog_transport
        connect = syslog_transport.connect
    cursor = Cursor(target)
    with cursor.exclusive():
        cursor.load()
        return _deliver(target, ca_file, paths, facility, hostname, cursor, out, err, connect)
