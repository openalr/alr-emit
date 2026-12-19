"""``alr send``: post the record lines already on disk to an ingest endpoint over HTTPS.

The network half of ``alr send`` (``send_plan`` decides the destination, the
token, the lines and the batches, with no network). The command imports this
module only when it sends, never for ``--dry-run``; no hook, adapter or emit
path imports it, so recording a turn never touches the network.

One request per batch, ``POST <destination>/v1/records``, one at a time, in
file order. Each complete line goes byte for byte as the file holds it. The
headers are ``Authorization: Bearer <token>``, ``Content-Type:
application/x-ndjson``, ``User-Agent: alr-emit/<version>`` and, unless
``--no-gzip``, ``Content-Encoding: gzip``; a Content-Length is always sent.

TLS always verifies (the system store, or ``--ca-file``; the host name is
checked; TLS 1.2 or newer). A redirect is never followed. Each attempt runs
under one clock (``https_clock``): ``ATTEMPT_DEADLINE_S`` for the whole
exchange and ``OPERATION_TIMEOUT_S`` for each socket operation.

What each reply does:

- 200: the batch is taken ONLY when ``received`` equals the lines sent and
  ``received == accepted + duplicate + quarantined``; then the cursor moves
  past it. Any other 200 is a protocol error (exit 5), the cursor held.
- 413: the batch is halved by lines (rounded up) and sent again; the smaller
  size holds for the rest of the run. A 413 for one line stops (exit 6).
- 401, 403: stop (exit 4). 408, 429, 5xx, a connection error or a timeout:
  up to ``RETRIES`` retries, waiting ``Retry-After`` (capped at
  ``RETRY_AFTER_MAX_S``) or a back-off that doubles from 1 s with full
  jitter, capped at ``BACKOFF_MAX_S``; then exit 7. A TLS verification
  failure is never retried (exit 7). A 3xx, a 1xx or a 2xx other than 200:
  exit 5. Any other 4xx: exit 6.

Limits come from a 413 body's ``limits`` and from the ``ALR-Max-*`` headers
of any reply: the smaller of those and the size in force, never more than
1 MiB and 1,000 lines a batch and 1 MiB a line. Unknown members of a reply
are ignored. Messages print the HTTP status and the service's ``error``
code, never a line's content and never the token.

A line over the line size limit (its line feed not counted, a carriage
return before it counted; a line of exactly the limit is sent) is never
sent. It is skipped and reported here, one line in the form a quarantined
line takes, ``<file>:<line>: line_too_large (<n> bytes, sha256 <hex>)``,
never its content; it counts as quarantined, the cursor passes it as it
passes a batch, and a run whose only problem was such lines exits 0.
"""

from __future__ import annotations

import email.utils
import gzip
import http.client
import os
import random
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from alr_emit import about, jcs, offsets
from alr_emit.display import clean, exception_detail, refusal_text
from alr_emit.https_clock import _CLOCK, _ClockedHTTPSHandler, _FetchClock
from alr_emit.offsets import HEAD_BYTES, Refused
from alr_emit.send_plan import (
    EXIT_AUTH,
    EXIT_DONE,
    EXIT_GAVE_UP,
    EXIT_PROTOCOL,
    EXIT_REFUSED,
    EXIT_SERVICE,
    LINE_TOO_LARGE,
    Cursor,
    Item,
    Limits,
    Plan,
    over_cap,
    read_token,
    scan,
    skip_report,
    take,
)

RETRIES = 3                      # retries per request after the first attempt (4 attempts)
BACKOFF_FIRST_S = 1.0            # the first back-off's ceiling; it doubles each retry
BACKOFF_MAX_S = 30.0             # the most one back-off waits
RETRY_AFTER_MAX_S = 300.0        # the most a Retry-After is honoured for
ATTEMPT_DEADLINE_S = 60          # one attempt's whole exchange: connect to the last byte
OPERATION_TIMEOUT_S = 20         # each socket operation in it
REPLY_MAX_BYTES = 1 << 20        # the most of a reply's body that is read
RETRY_STATUSES = frozenset({408, 429})
HEADER_LIMITS = (("ALR-Max-Batch-Lines", "lines"), ("ALR-Max-Batch-Bytes", "size"),
                 ("ALR-Max-Line-Bytes", "line_bytes"))
_CODE_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_DIGITS = re.compile(r"[0-9]{1,18}")

# Seams: a test stands in for these, so it never waits and never draws at random.
_sleep = time.sleep
_jitter = random.uniform
_wall = time.time


# ------------------------------------------------------------ the HTTP stack

class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the 3xx reaches the sender as an HTTPError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def tls_context(ca_file: str | None) -> ssl.SSLContext:
    """The context every attempt uses: verification on, host name checked, TLS 1.2
    or newer; the system store, or ``ca_file``. Nothing turns verification off."""
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def build_opener(context: ssl.SSLContext) -> urllib.request.OpenerDirector:
    """The opener of one run: built as ``alr prices update`` builds its own (the
    proxy variables honoured the same way), but no redirect is ever followed."""
    return urllib.request.build_opener(_NoRedirects, _ClockedHTTPSHandler(context=context))


@dataclass
class Reply:
    status: int = 0
    headers: Any = None
    body: bytes | None = None     # None: it could not be read whole
    failure: str = ""             # "", "connection", "timeout" or "tls"
    cause: str = ""               # why, for a failure (a fixed phrase or a class name)


def _read_body(response, clock: _FetchClock) -> bytes | None:
    read = getattr(response, "read1", response.read)
    chunks: list[bytes] = []
    total = 0
    while total <= REPLY_MAX_BYTES:
        if clock.past():
            raise TimeoutError("the attempt deadline has passed")
        chunk = read(min(64 * 1024, REPLY_MAX_BYTES + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return None if total > REPLY_MAX_BYTES else b"".join(chunks)


def _cause(error: BaseException) -> str:
    """Why a connection failed: the system's phrase for an OSError, else the class."""
    if isinstance(error, OSError):
        return error.strerror or exception_detail(error)
    return exception_detail(error)


def _failure(failed: BaseException, clock: _FetchClock) -> Reply:
    """An attempt that got no reply: a TLS verification failure (never retried), a
    timeout (the clock's deadline or an operation's), or a connection failure."""
    reason = failed.reason if isinstance(failed, urllib.error.URLError) else failed
    if isinstance(reason, ssl.SSLCertVerificationError):
        verify = getattr(reason, "verify_message", "") or "the certificate"
        return Reply(failure="tls", cause=f"TLS verification failed ({clean(verify)[:80]})")
    if clock.expired or clock.past() or isinstance(reason, TimeoutError):
        return Reply(failure="timeout",
                     cause=f"no complete reply within {ATTEMPT_DEADLINE_S} seconds")
    return Reply(failure="connection", cause=clean(_cause(reason))[:80])


def post(opener: urllib.request.OpenerDirector, url: str, data: bytes,
         headers: dict[str, str]) -> Reply:
    """One attempt, under its own clock: connect, send, and read the whole reply."""
    clock = _FetchClock(ATTEMPT_DEADLINE_S, OPERATION_TIMEOUT_S)
    token = _CLOCK.set(clock)
    try:
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with opener.open(request, timeout=OPERATION_TIMEOUT_S) as response:
                status, reply_headers = response.status, response.headers
                body = _read_body(response, clock)
        except urllib.error.HTTPError as answered:
            status, reply_headers = answered.code, answered.headers
            try:
                body = _read_body(answered, clock) if answered.fp is not None else b""
            finally:
                answered.close()
        return Reply(status, reply_headers, body)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # OSError covers URLError, TimeoutError, ConnectionError and ssl.SSLError
        return _failure(exc, clock)
    finally:
        _CLOCK.reset(token)


# ------------------------------------------------------------ reading a reply

def _json(body: bytes | None) -> dict[str, Any] | None:
    if body is None:
        return None
    try:
        doc = jcs.parse_strict(body.decode("utf-8"))
    except (UnicodeDecodeError, jcs.ParseError):
        return None
    return doc if isinstance(doc, dict) else None


def error_code(body: bytes | None) -> str | None:
    """The reply's ``error`` code when it is a short code, else None (never free text)."""
    doc = _json(body)
    code = doc.get("error") if doc else None
    return code if isinstance(code, str) and _CODE_RE.fullmatch(code) else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


@dataclass
class Counts:
    received: int
    accepted: int
    duplicate: int
    quarantined: int
    positions: list[tuple[int, str]]     # (1-based line in the batch, reason code)


def read_counts(body: bytes | None) -> Counts | None:
    """A 200 body's counts (unknown members ignored), else None."""
    doc = _json(body)
    if doc is None:
        return None
    numbers = [_count(doc.get(name)) for name in ("received", "accepted", "duplicate",
                                                  "quarantined")]
    if any(n is None for n in numbers):
        return None
    positions = []
    lines = doc.get("lines")
    for entry in lines if isinstance(lines, list) else []:
        if not isinstance(entry, dict):
            continue
        line, reason = _count(entry.get("line")), entry.get("reason")
        if line is None:
            continue
        positions.append((line, reason if isinstance(reason, str) and _CODE_RE.fullmatch(reason)
                          else "(an unreadable reason)"))
    return Counts(*numbers, positions)


def note_limits(reply: Reply, limits: Limits) -> None:
    """The limits a reply advertises: its ``ALR-Max-*`` headers, and a 413 body's ``limits``."""
    headers = reply.headers
    found: dict[str, Any] = {}
    for header, name in HEADER_LIMITS:
        value = headers.get(header) if headers is not None else None
        if value is not None:
            value = value.strip()
            found[name] = int(value) if _DIGITS.fullmatch(value) else value
    limits.advertised(**found)
    if reply.status == 413:
        doc = _json(reply.body)
        body = doc.get("limits") if doc else None
        if isinstance(body, dict):
            limits.advertised(lines=body.get("max_batch_lines"), size=body.get("max_batch_bytes"),
                              line_bytes=body.get("max_line_bytes"))


def retry_after(headers: Any) -> float | None:
    """A ``Retry-After`` (delta-seconds or an HTTP-date) in seconds, capped; else None."""
    value = headers.get("Retry-After") if headers is not None else None
    if value is None:
        return None
    value = value.strip()
    if _DIGITS.fullmatch(value):
        seconds = float(int(value))
    else:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None or when.tzinfo is None:
            return None
        seconds = when.timestamp() - _wall()
    return min(max(seconds, 0.0), RETRY_AFTER_MAX_S)


# ------------------------------------------------------------ one batch

class Stop(Exception):
    """The send stops: ``status`` is the exit status, ``text`` alr's own sentence."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


def _what(status: int, body: bytes | None) -> str:
    code = error_code(body)
    return f"HTTP {status}" + (f" (error {code})" if code else "")


def exchange(opener, url: str, data: bytes, headers: dict[str, str],
             limits: Limits) -> Reply:
    """One batch: up to ``RETRIES`` retries of what may be retried. Returns a 200 or
    a 413 reply; raises Stop for everything else."""
    cause = ""
    for attempt in range(RETRIES + 1):
        reply = post(opener, url, data, headers)
        if reply.failure:
            if reply.failure == "tls":
                raise Stop(EXIT_GAVE_UP, f"cannot reach the destination: {reply.cause}; "
                                         "not retried")
            cause, wait = reply.cause, None
        else:
            note_limits(reply, limits)
            status = reply.status
            if status in (200, 413):
                return reply
            if status in (401, 403):
                raise Stop(EXIT_AUTH, f"the service refused the token: "
                                      f"{_what(status, reply.body)}")
            if 300 <= status < 400:
                raise Stop(EXIT_PROTOCOL, f"the service answered {_what(status, reply.body)}, "
                                          "a redirect; alr send never follows one")
            if status < 300:
                raise Stop(EXIT_PROTOCOL, f"the service answered {_what(status, reply.body)}, "
                                          "not 200")
            if not (status in RETRY_STATUSES or 500 <= status < 600):
                raise Stop(EXIT_SERVICE, f"the service refused the batch: "
                                         f"{_what(status, reply.body)}")
            cause, wait = _what(status, reply.body), retry_after(reply.headers)
        if attempt == RETRIES:
            break
        if wait is None:
            wait = _jitter(0.0, min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** attempt))
        _sleep(wait)
    raise Stop(EXIT_GAVE_UP, f"gave up after {RETRIES + 1} attempts: {cause}")


# ------------------------------------------------------------ the run

@dataclass
class Tally:
    lines: int = 0
    batches: int = 0
    received: int = 0
    accepted: int = 0
    duplicate: int = 0
    quarantined: int = 0
    blank: int = 0
    skipped: int = 0              # lines over the line cap, never sent (counted as quarantined)
    codes: Counter = field(default_factory=Counter)


def _headers(token: str, gzipped: bool) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/x-ndjson",
               "User-Agent": f"alr-emit/{about.installed_version()}"}
    if gzipped:
        headers["Content-Encoding"] = "gzip"
    return headers


def _counts_text(counts: Counts) -> str:
    return (f"received {counts.received}, accepted {counts.accepted}, duplicate "
            f"{counts.duplicate}, quarantined {counts.quarantined}")


def _send_batch(plan: Plan, opener, headers: dict[str, str], limits: Limits,
                queue: list[Item], tally: Tally, out: TextIO) -> int:
    """Send the next batch of ``queue`` until the service takes it; the number of
    items it passed: 0 when a newly lowered line cap now puts the line at the front
    over it (nothing sent; the caller skips that line). Raises Stop."""
    while True:
        count = take(queue, limits)
        if count == 0:
            return 0
        lines = [item for item in queue[:count] if item.kind == "line"]
        body = b"".join(item.raw for item in lines)
        data = gzip.compress(body, mtime=0) if plan.gzip else body
        reply = exchange(opener, plan.dest.url, data, headers, limits)
        if reply.status == 413:
            if len(lines) == 1:
                raise Stop(EXIT_SERVICE, f"a 413 still refused at one line ({clean(lines[0].where)}; "
                                         f"{_what(413, reply.body)})")
            limits.halve(len(lines))
            continue
        counts = read_counts(reply.body)
        if counts is None:
            raise Stop(EXIT_PROTOCOL, f"the reply to a batch of {len(lines)} lines "
                                      f"({clean(lines[0].where)} on) was a 200 whose counts "
                                      "could not be read")
        if counts.received != len(lines) or (
                counts.accepted + counts.duplicate + counts.quarantined != counts.received):
            raise Stop(EXIT_PROTOCOL, f"the service received {counts.received} of "
                                      f"{len(lines)} lines sent ({_counts_text(counts)}; "
                                      f"{clean(lines[0].where)} on)")
        tally.batches += 1
        tally.lines += len(lines)
        tally.received += counts.received
        tally.accepted += counts.accepted
        tally.duplicate += counts.duplicate
        tally.quarantined += counts.quarantined
        codes = Counter(reason for _line, reason in counts.positions)
        tally.codes.update(codes)
        by_code = ", ".join(f"{code} {n}" for code, n in sorted(codes.items()))
        out.write(f"batch {tally.batches}: {clean(lines[0].where)} to "
                  f"{clean(lines[-1].where.rpartition(':')[2])}: sent {len(lines)}, "
                  f"{_counts_text(counts)}" + (f" ({by_code})" if by_code else "") + "\n")
        for line, reason in counts.positions:
            where = (clean(lines[line - 1].where) if 1 <= line <= len(lines)
                     else f"line {line} of the batch, outside it")
            out.write(f"  {where}: {reason}\n")
        return count


def _deliver(plan: Plan, token: str, cursor: Cursor, out: TextIO, err: TextIO) -> int:
    opener = build_opener(tls_context(plan.ca_file))
    headers = _headers(token, plan.gzip)
    limits = Limits()
    tally = Tally()
    status = EXIT_DONE
    try:
        for path in plan.paths:
            key = os.path.abspath(path)
            try:
                fh = open(path, "rb")
            except OSError as exc:
                raise Stop(EXIT_REFUSED, f"cannot read {clean(path)}: "
                                         f"{exc.strerror or exception_detail(exc)}") from None
            with fh:
                status = _deliver_file(plan, opener, headers, limits, tally, cursor, fh, key,
                                       Path(path), out, err)
            if status:
                break
    except Stop as stop:
        # alr's own sentence (fixed text, file:line, the HTTP status, an error code that
        # passed _CODE_RE), shown cleaned; never a line's content or the token
        print(f"alr send: {refusal_text(stop)}; the cursor holds after the last batch the "
              "service took", file=err)
        status = stop.status
    finally:
        cursor.sync()
    for note in limits.notes:
        print(f"alr send: note: {note}", file=err)
    if tally.blank:
        print(f"alr send: {tally.blank} blank lines skipped", file=err)
    if tally.batches == 0 and tally.skipped == 0 and status == EXIT_DONE:
        out.write(f"nothing new for {plan.dest.shown}\n")
        return status
    by_code = ", ".join(f"{code} {n}" for code, n in sorted(tally.codes.items()))
    out.write(f"sent {tally.lines} lines to {plan.dest.shown} in {tally.batches} "
              f"{'batch' if tally.batches == 1 else 'batches'}: received {tally.received}, "
              f"accepted {tally.accepted}, duplicate {tally.duplicate}, quarantined "
              f"{tally.quarantined}" + (f" ({by_code})" if by_code else "") + "\n")
    return status


def _deliver_file(plan: Plan, opener, headers: dict[str, str], limits: Limits, tally: Tally,
                  cursor: Cursor, fh, key: str, path: Path, out: TextIO, err: TextIO) -> int:
    st = os.fstat(fh.fileno())
    head = fh.read(HEAD_BYTES)
    verdict = offsets.resume_point(fh, st, cursor.files.get(key))
    if verdict.kind == offsets.MISMATCH:
        print(f"alr send: {clean(path)}: file replaced or shorter than when last sent, or "
              "rewritten before where the last send stopped; sending it again from the start "
              "(the service removes the duplicates)", file=err)
    items = scan(fh, str(path), verdict.offset, verdict.line_no)
    queue: list[Item] = []
    done = False

    def fill() -> None:
        """Read ahead just past what the next batch can hold (bounded memory)."""
        nonlocal done
        lines = sum(1 for i in queue if i.kind == "line")
        size = sum(len(i.raw) for i in queue)
        while not done and lines <= limits.lines and size <= limits.bytes:
            item = next(items, None)
            if item is not None and item.kind != "torn":
                lines += item.kind == "line"
                size += len(item.raw)
            if item is None:
                done = True
            elif item.kind == "torn":
                print(f"alr send: {clean(item.where)}: unterminated last line left for a "
                      "later run", file=err)
                done = True
            else:
                queue.append(item)

    def save(item: Item) -> None:
        try:
            cursor.save({**cursor.files, key: offsets.entry(st, head, item)})
        except OSError as exc:
            raise Stop(EXIT_REFUSED, f"cannot save the cursor {clean(cursor.path)}: "
                                     f"{exc.strerror or exception_detail(exc)}; a re-run "
                                     "sends again the lines since the last saved batch "
                                     "(the service removes the duplicates)") from None

    while True:
        fill()
        passed = None
        skipped = False
        while queue and (queue[0].kind == "blank" or over_cap(queue[0], limits)):
            passed = queue.pop(0)
            if passed.kind == "blank":
                tally.blank += 1
                continue
            # over the line cap: never sent; reported and counted as a quarantined line
            skipped = True
            tally.skipped += 1
            tally.quarantined += 1
            tally.codes[LINE_TOO_LARGE] += 1
            out.write(skip_report(passed) + "\n")
        if passed is not None and (skipped or not queue):
            save(passed)            # the cursor passes a skipped line as it passes a batch
        if not queue:
            if done:
                return EXIT_DONE
            continue
        count = _send_batch(plan, opener, headers, limits, queue, tally, out)
        if count == 0:
            continue                # the front line is over a cap lowered just now
        tally.blank += sum(1 for item in queue[:count] if item.kind == "blank")
        last = queue[count - 1]
        del queue[:count]
        save(last)


def run(plan: Plan, out: TextIO, err: TextIO | None = None) -> int:
    """``alr send`` (not ``--dry-run``): read the token, hold the destination's
    cursor, and send every new line. Refused for a local problem (exit 1)."""
    err = err or sys.stderr
    token = read_token()
    cursor = Cursor(plan.dest)
    with cursor.exclusive():
        cursor.load()
        return _deliver(plan, token, cursor, out, err)


__all__ = ["Refused", "Stop", "run", "post", "exchange", "tls_context", "build_opener"]
