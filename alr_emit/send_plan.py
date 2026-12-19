"""``alr send`` without the network: the destination, the token, the lines and the batches.

``alr send`` posts the record lines already on disk to an ingest endpoint
over HTTPS (``alr_emit.send``, the network half). Everything it decides
before a byte leaves the machine is here, so ``alr send --dry-run`` runs this
module alone and imports nothing that opens a connection:

- the destination: ``--destination URL``, else the ``destination`` key from
  ``ALR_DESTINATION`` or the user's own (provisioned) config, never from a
  project file (a cloned repository must not choose where your token goes).
  On the managed profile only the provisioned value counts, and a different
  ``--destination`` is refused. Only ``https`` is accepted; a URL with a user
  name or password, a query or a fragment is refused. There is no default host.
- the token: ``ALR_SEND_TOKEN``, else ``<ALR_EMIT_HOME>/send.token``, a regular
  file (never a link) that on POSIX is the user's own and grants nothing to
  group or other. It is never taken from the command line and never printed.
- the lines: each complete line of each file, byte for byte; blank lines are
  skipped and counted; an unterminated last line is held for a later run. A
  line over the size limit (``MAX_LINE_BYTES``, lower when the service says
  so, never higher; its line feed not counted, a carriage return before it
  counted) is never sent: it is skipped and reported here, as
  ``line_too_large`` with its size and sha256, never its content.
- the batches: in file order, one file at a time, at most ``MAX_BATCH_LINES``
  lines and ``MAX_BATCH_BYTES`` bytes (counted before compression), smaller
  when the service says so; never reordered.
- the cursor: one per destination, ``<ALR_EMIT_HOME>/send/<hash>.json``
  (``offsets.Cursor``), never the state file of ``alr export``.

Messages name a ``file:line`` and fixed reasons, never a line's content.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import os
import re
import stat
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit, urlunsplit

from alr_emit import offsets
from alr_emit.display import clean, exception_detail
from alr_emit.offsets import TAIL_BYTES, Refused
from alr_emit.paths import emit_home, no_follow

# Exit statuses of alr send.
EXIT_DONE = 0           # sent, or nothing new
EXIT_REFUSED = 1        # a local refusal: arguments, destination, token, lock busy, cursor
EXIT_USAGE = 2          # argparse
EXIT_AUTH = 4           # the service answered 401 or 403
EXIT_PROTOCOL = 5       # a reply that breaks the contract: a redirect, an unexpected 2xx, bad counts
EXIT_SERVICE = 6        # the service refused the batch (400, 415, another 4xx, 413 at one line)
EXIT_GAVE_UP = 7        # the destination could not be reached, after the retries

MAX_BATCH_BYTES = 1 << 20      # the most bytes of NDJSON one batch carries, before gzip
MAX_BATCH_LINES = 1000         # the most lines one batch carries
MAX_LINE_BYTES = 1 << 20       # the most bytes one line may hold; a longer line is never sent
LINE_TOO_LARGE = "line_too_large"   # the code a line over that size is reported under
ENDPOINT_PATH = "/v1/records"
CURSOR_SCHEMA = "alr-send-cursor/0.1"
TOKEN_FILE = "send.token"
TOKEN_MAX_BYTES = 4096
# The bearer token alr send presents to the ingest endpoint; it wins over the token file.
ENV_SEND_TOKEN = "ALR_SEND_TOKEN"

_TOKEN_RE = re.compile(r"[\x21-\x7e]+")      # visible ASCII, no whitespace
UNKNOWN_ARGUMENT = ("alr send: an argument was not understood; it is not repeated here, "
                    "as it may hold a secret (alr send takes no token on the command line; "
                    "see alr send --help)")


# ------------------------------------------------------------ the destination

@dataclass(frozen=True)
class Destination:
    url: str          # the endpoint posted to: the destination with /v1/records appended
    shown: str        # as messages show it (no user name, password, query or fragment)


def shown_url(url: str) -> str:
    """``url`` as a message shows it: no userinfo, no query and no fragment."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(a URL that cannot be parsed)"
    netloc = parts.netloc.rpartition("@")[2]
    return clean(urlunsplit((parts.scheme, netloc, parts.path, "", "")))


def parse_destination(text: str) -> Destination:
    """The endpoint for the destination ``text``, else Refused.

    An https URL only (a host, then an optional port and path). A URL that
    carries a user name or a password is refused without showing either. The
    endpoint is the path with ``/v1/records`` appended."""
    if not isinstance(text, str) or not text:
        raise Refused("no destination: give --destination with an https URL, or set "
                      "destination in your user config or ALR_DESTINATION")
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise Refused("the destination is not a URL alr send can use; give an https URL") \
            from None
    if "@" in parts.netloc:
        raise Refused("the destination carries a user name or password; alr send takes none "
                      "in the URL (they are not shown); the token goes in ALR_SEND_TOKEN or "
                      "the token file")
    if scheme != "https":
        raise Refused(f"the destination {shown_url(text)} is not https; alr send sends over "
                      "https only")
    if parts.query or parts.fragment or "?" in text or "#" in text:
        raise Refused(f"the destination {shown_url(text)} has a query or a fragment; give "
                      "the scheme, the host, and an optional port and path only")
    if not host or any(not 32 < ord(ch) < 127 for ch in text):
        raise Refused(f"the destination {shown_url(text)} needs a host, in visible ASCII")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    url = urlunsplit(("https", netloc, parts.path.rstrip("/") + ENDPOINT_PATH, "", ""))
    return Destination(url, shown_url(url))


def resolve_destination(flag: str | None, cfg: Any) -> Destination:
    """The destination of this send.

    ``flag`` (``--destination``) first, else the config's ``destination`` when
    it came from ``ALR_DESTINATION`` or the user's own config; a project file's
    value is never used, whatever its ``[routing]`` grant. On the managed
    profile only the provisioned (user) value counts: a ``--destination`` that
    differs from it is refused."""
    from alr_emit.config import PROFILE_MANAGED

    value = cfg.values.get("destination") or ""
    source = cfg.sources.get("destination", "default")
    if cfg.values.get("profile") == PROFILE_MANAGED:
        provisioned = value if source == "user" else ""
        if flag is not None and flag != provisioned:
            raise Refused("on the managed profile alr send goes only to the destination "
                          "your provisioned config sets; --destination may not change it")
        return parse_destination(provisioned)
    if flag is not None:
        return parse_destination(flag)
    if value and source == "project":
        raise Refused("no destination: a repository's project file never chooses where alr "
                      "send goes; give --destination, or set destination in your user config "
                      "or ALR_DESTINATION")
    if source not in ("env", "user"):
        value = ""
    return parse_destination(value)


# ------------------------------------------------------------ the token

def _uid() -> int:
    """This process's user id (POSIX only; a test stands in for it)."""
    return os.getuid()


def token_path(env: Mapping[str, str] | None = None) -> Path:
    return emit_home(env) / TOKEN_FILE


def _checked_token(text: str, where: str) -> str:
    if not _TOKEN_RE.fullmatch(text):
        raise Refused(f"{where} does not hold a token alr send can use: it must be visible "
                      "ASCII with no space, tab, carriage return or line feed (it is not "
                      "shown)")
    return text


def read_token(env: Mapping[str, str] | None = None) -> str:
    """The bearer token, else Refused. Never printed."""
    env = os.environ if env is None else env
    raw = env.get(ENV_SEND_TOKEN)
    if raw:
        return _checked_token(raw, ENV_SEND_TOKEN)
    path = token_path(env)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise Refused(f"no token: set {ENV_SEND_TOKEN} or write it to {clean(path)} "
                      "(mode 0600)") from None
    except OSError as exc:
        raise Refused(f"cannot read the token file {clean(path)}: "
                      f"{exc.strerror or exception_detail(exc)}") from None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise Refused(f"the token file {clean(path)} is a link; alr send reads only a "
                      "regular file there")
    if not stat.S_ISREG(st.st_mode):
        raise Refused(f"the token file {clean(path)} is not a regular file")
    from alr_emit import otel_ctl

    if otel_ctl.is_posix():
        if st.st_uid != _uid():
            raise Refused(f"the token file {clean(path)} is not yours; alr send reads only "
                          "a token file you own")
        if st.st_mode & 0o077:
            raise Refused(f"the token file {clean(path)} may be read by others (mode "
                          f"{stat.S_IMODE(st.st_mode):04o}); make it 0600")
    try:
        fd = os.open(path, os.O_RDONLY | no_follow(path))
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(TOKEN_MAX_BYTES + 1)
    except OSError as exc:
        raise Refused(f"cannot read the token file {clean(path)}: "
                      f"{exc.strerror or exception_detail(exc)}") from None
    if len(data) > TOKEN_MAX_BYTES:
        raise Refused(f"the token file {clean(path)} is larger than {TOKEN_MAX_BYTES} bytes")
    if data.endswith(b"\n") and not data.endswith(b"\r\n"):
        data = data[:-1]            # the one line feed an editor ends a file with
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        text = "\n"                 # refused below, as any other character outside the rule
    return _checked_token(text, f"the token file {clean(path)}")


# ------------------------------------------------------------ the lines

@dataclass
class Item:
    """One line of a record file."""

    kind: str            # "line" | "blank" | "torn"
    where: str           # "<file>:<line>"
    end: int             # the byte offset just after this line
    tail: bytes = b""    # the last TAIL_BYTES (at most) of the file up to ``end``
    raw: bytes = b""     # a line's bytes, its line feed included


def is_blank(raw: bytes) -> bool:
    """A line holding nothing but spaces, tabs and its line terminator."""
    return not raw.strip(b" \t\r\n")


def scan(fh, path: str, start: int = 0, line_no: int = 1) -> Iterator[Item]:
    """Every line of the open binary file from byte ``start`` (line ``line_no``).

    A last line with no line feed may still be being written: it is yielded as
    ``torn`` and nothing after it is read."""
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
        yield Item("blank" if is_blank(raw) else "line", where, end, tail, raw)
        offset = end
        line_no += 1


# ------------------------------------------------------------ the batches

@dataclass
class Limits:
    """The batch limits in force for this run: they only ever shrink."""

    lines: int = MAX_BATCH_LINES
    bytes: int = MAX_BATCH_BYTES
    line_bytes: int = MAX_LINE_BYTES   # the line cap: lowered by the service, never raised
    notes: list[str] = field(default_factory=list)

    def advertised(self, lines: Any = None, size: Any = None, line_bytes: Any = None) -> None:
        """Take the limits a reply advertised (``None`` when it named none): the
        smaller of each and the one in force. A value that is not a positive
        integer is ignored, with one note per run."""
        for name, value in (("lines", lines), ("bytes", size), ("line_bytes", line_bytes)):
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                if not self.notes:
                    self.notes.append("the service advertised a batch limit that is not a "
                                      "positive integer; it was ignored")
                continue
            setattr(self, name, min(getattr(self, name), value))

    def halve(self, sent: int) -> None:
        """After a 413 for a batch of ``sent`` lines: at most half as many from now on."""
        self.lines = min(self.lines, max(1, math.ceil(sent / 2)))


def line_body(raw: bytes) -> bytes:
    """A line's bytes as its size is measured: without the line feed that ends it
    (a carriage return before it stays), and whole when there is none."""
    return raw[:-1] if raw.endswith(b"\n") else raw


def over_cap(item: Item, limits: Limits) -> bool:
    """A line over the line cap: it is never sent. A line of exactly the cap is."""
    return item.kind == "line" and len(line_body(item.raw)) > limits.line_bytes


def skip_report(item: Item) -> str:
    """The one line a skipped (over-cap) line is reported by, as a quarantined line
    is: its ``file:line``, the code, its size and its sha256; never its content."""
    body = line_body(item.raw)
    return (f"  {clean(item.where)}: {LINE_TOO_LARGE} ({len(body)} bytes, sha256 "
            f"{hashlib.sha256(body).hexdigest()})")


def alone(raw: bytes, limits: Limits) -> bool:
    """A line (within the line cap) that goes in a batch of its own: over the
    batch's byte limit."""
    return len(raw) > limits.bytes


def take(queue: Sequence[Item], limits: Limits) -> int:
    """How many items from the front of ``queue`` the next batch passes: lines up
    to the limits (at least one line), with the blank lines among them. Items
    are taken in their order, never rearranged. A batch ends before a line over
    the line cap, which is never sent: with one at the front (after any blank
    lines) this is 0, and the caller skips it."""
    count = lines = size = 0
    for item in queue:
        if item.kind == "blank":
            count += 1
            continue
        if over_cap(item, limits):
            break
        if lines and (lines >= limits.lines or alone(item.raw, limits)
                      or size + len(item.raw) > limits.bytes):
            break
        count += 1
        lines += 1
        size += len(item.raw)
        if alone(item.raw, limits):
            break
    while count and queue[count - 1].kind == "blank":
        count -= 1                  # blank lines after the last line wait for the next batch
    return count


# ------------------------------------------------------------ files, cursor, plan

def files(named: Sequence[str]) -> list[Path]:
    """The files to send: ``named`` (a directory gives its ``*.jsonl`` files), else
    the emitters' record file."""
    from alr_emit.sink import resolve_sink_path
    from alr_emit.viewer.corpus import expand_paths

    named = list(named or [])
    if not named:
        default = resolve_sink_path()
        if not Path(default).exists():
            raise Refused(f"no records yet: {clean(default)} does not exist "
                          "(set $ALR_EMIT_SINK or name a file)")
        named = [str(default)]
    for raw in named:
        if not Path(raw).exists():
            raise Refused(f"cannot read {clean(raw)}: no such file or directory")
    return expand_paths(named)


class Cursor(offsets.Cursor):
    """Where a send to one destination stopped, per file: one small JSON file
    under ``<ALR_EMIT_HOME>/send/``, named by a hash of the endpoint. It is never
    the state file of ``alr export --state``: each keeps its own offset."""

    def __init__(self, dest: Destination, env: Mapping[str, str] | None = None) -> None:
        directory = emit_home(env) / "send"
        name = hashlib.sha256(dest.url.encode("utf-8")).hexdigest()[:32]
        super().__init__(directory / f"{name}.json", directory / f"{name}.lock",
                         CURSOR_SCHEMA, dest.url, own_dir=True,
                         busy_text=f"another alr send to {dest.shown} is already running",
                         reset_hint="remove it to send from the start again (the service "
                                    "removes the duplicates)")


@dataclass
class Plan:
    dest: Destination
    paths: list[Path]
    ca_file: str | None
    gzip: bool


def prepare(args: argparse.Namespace, env: Mapping[str, str] | None = None) -> Plan:
    """Everything ``alr send`` checks before it reads a line: the destination, the
    CA file and the files. Refused on any problem."""
    from alr_emit.config import ConfigError, load_config

    try:
        cwd: str | None = os.getcwd()
    except OSError:
        cwd = None
    try:
        cfg = load_config(cwd, env)
    except (ConfigError, OSError) as exc:
        raise Refused(f"the config cannot be read ({exception_detail(exc)}); alr send needs "
                      "it to know the destination and the profile") from None
    dest = resolve_destination(args.destination, cfg)
    ca_file = args.ca_file
    if ca_file is not None and not (os.path.isfile(ca_file) and os.access(ca_file, os.R_OK)):
        raise Refused(f"cannot read --ca-file {clean(ca_file)}")
    return Plan(dest, files(args.files), ca_file, not args.no_gzip)


def dry_run(plan: Plan, out: TextIO, err: TextIO | None = None,
            env: Mapping[str, str] | None = None) -> int:
    """The batches a send would make now, at the largest size: each file from where
    the destination's cursor stopped (read, never locked or written), or from the
    start where the send would start again, and each line over the line cap
    the send would skip. No network, no token, nothing written. No line's
    content is printed."""
    err = err or sys.stderr
    cursor = Cursor(plan.dest, env)
    cursor.load(read_only=True)
    limits = Limits()
    batches = lines = blank = 0
    for path in plan.paths:
        try:
            with open(path, "rb") as fh:
                verdict = offsets.resume_point(fh, os.fstat(fh.fileno()),
                                               cursor.files.get(os.path.abspath(path)))
                if verdict.kind == offsets.MISMATCH:
                    print(f"alr send: {clean(path)}: file replaced or shorter than when last "
                          "sent, or rewritten before where the last send stopped; a send "
                          "would resend it from the start (the service removes the "
                          "duplicates)", file=err)
                queue = []
                for item in scan(fh, str(path), verdict.offset, verdict.line_no):
                    if item.kind == "torn":
                        print(f"alr send: {clean(item.where)}: unterminated last line left "
                              "for a later run", file=err)
                        break
                    queue.append(item)
        except OSError as exc:
            raise Refused(f"cannot read {clean(path)}: "
                          f"{exc.strerror or exception_detail(exc)}") from None
        while queue:
            while queue and (queue[0].kind == "blank" or over_cap(queue[0], limits)):
                item = queue.pop(0)
                if item.kind == "blank":
                    blank += 1
                else:
                    out.write(skip_report(item) + "\n")     # never sent, as a send skips it
            if not queue:
                break
            count = take(queue, limits)
            batch, queue = queue[:count], queue[count:]
            sent = [item for item in batch if item.kind == "line"]
            blank += len(batch) - len(sent)
            batches += 1
            lines += len(sent)
            out.write(f"batch {batches}: {clean(sent[0].where)} to "
                      f"{clean(sent[-1].where.rpartition(':')[2])}, {len(sent)} lines, "
                      f"{sum(len(item.raw) for item in sent)} bytes\n")
    if blank:
        print(f"alr send: {blank} blank lines skipped", file=err)
    print(f"alr send: dry run: {lines} lines in {batches} batches for {plan.dest.shown}; "
          "nothing sent", file=err)
    return EXIT_DONE
