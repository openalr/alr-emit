"""``alr prices update``: fetch a newer, signed price book. The ONE fetch from a URL in this package.

It runs only when the user types ``alr prices update``; nothing else in
the package fetches from a URL, and nothing here sends anything about
the user's records. (``alr syslog send`` is the other command that uses the
network: it sends records to a receiver the user names.) The steps:

1. GET ``<url>`` (default ``https://prices.openalr.org/prices/v2/latest.json.gz``,
   or ``--url`` / ``$ALR_EMIT_PRICES_URL``) and its detached signature
   ``<url>.sig``. The book is refused past 8 MiB downloaded
   (``PRICE_BOOK_MAX_DOWNLOAD_BYTES``), the signature file past 4 KiB. Each
   of the two fetches is refused when it is not done within 60 seconds
   (``FETCH_DEADLINE_S``), from the start of the connect to the last byte,
   except that the host-name lookup has no time limit, so it can run past
   the deadline (the fetch is then refused when the lookup returns); each
   network operation in it also has a 20-second timeout (``TIMEOUT_S``), or
   the time left when that is less (each connect attempt to a host with
   several addresses included).
2. Unzip the book when its bytes start with the gzip magic ``1f 8b`` (by the
   bytes, never by the URL or file name), as a stream, and refuse past 32 MiB
   unzipped (``PRICE_BOOK_MAX_BYTES``, the zip-bomb guard); a plain book is
   capped at the same 32 MiB. A corrupt or truncated gzip stream, and any
   bytes after the first gzip member, are refused.
3. Refuse unless the signature verifies the UNZIPPED book's exact bytes with
   the key built into this release (``viewer.pricesig``) or, failing that,
   the organization key in the user config (``viewer.orgkeys``).
4. Only then, refuse unless the body is a valid ``alr-prices`` book.
5. Refuse a book whose ``as_of`` is older than the book in use; one that is
   not newer (same ``as_of``, no later ``published_at``) changes nothing.
6. Store the unzipped book and its ``.sig`` in the price-book directory
   (``viewer.pricebook.prices_dir``), each by an atomic replace; the
   viewer picks the newest valid book from then on.

Only ``https`` URLs are fetched: the URL given, the variable and every
redirect alike. A redirect is followed only to the same scheme, host and
port; any other redirect is refused before it is followed. A book that
fails any check is not stored. ``alr prices import`` runs the same
checks on a local file.

``alr prices update --dry-run`` runs steps 1 to 5 exactly as above and
stops before step 6 (``preview``): it writes no file, creates no
directory and leaves the book in use as it was.

``alr prices reset`` (``reset``) removes what step 6 stored, so the
bundled book is used again. It removes only the files the store writes,
by the names ``stored_name`` gives them (``alr-prices-YYYY-MM-DD.json``
and its ``.sig``), and only regular files directly in the price-book
directory: never another file, never a symbolic link (nor what it
points to), and nothing when the directory itself is a link. It opens
no network connection.
"""

from __future__ import annotations

import contextvars
import http.client
import io
import os
import socket
import tempfile
import time
import zlib
import urllib.parse
import urllib.request
from pathlib import Path

from alr_emit.display import exception_detail
from alr_emit.viewer.orgkeys import verify_book
from alr_emit.viewer.pricebook import (
    STORED_NAME_RE,
    PriceBook,
    PriceBookError,
    _is_link,
    prices_dir,
    read_price_book,
    sort_key,
)
from alr_emit.viewer import pricesig
from alr_emit.viewer.pricesig import SignatureError

DEFAULT_URL = "https://prices.openalr.org/prices/v2/latest.json.gz"
# The URL alr prices update fetches the price book from, in place of the default.
ENV_PRICES_URL = "ALR_EMIT_PRICES_URL"
TIMEOUT_S = 20                   # bounds each socket operation (connect, one read)
# The wall-clock budget for ONE fetch (the book, and the .sig, each on its own
# clock: they are two requests, so each is bounded the same way). TIMEOUT_S alone
# lets a server that sends a byte every few seconds hold the command forever.
# It bounds the whole fetch: connect, TLS handshake, the request, status line,
# headers, body, chunk-size lines and trailers, and any redirect (``_FetchClock``).
FETCH_DEADLINE_S = 60
FETCH_CHUNK = 64 * 1024          # bytes asked of the socket at a time
GZIP_MAGIC = b"\x1f\x8b"
UNZIP_CHUNK = 64 * 1024          # compressed bytes fed to the decompressor at a time
# STORED_NAME_RE (from pricebook): the names the store gives a book and its signature
# (``stored_name``), and nothing else; the reader reads only these.


class UpdateRefused(Exception):
    """The update cannot go ahead; nothing was stored."""


def stored_name(as_of: str) -> str:
    """The file name a stored book is given; its signature is this name plus ``.sig``."""
    return f"alr-prices-{as_of}.json"


def resolve_url(url: str | None) -> str:
    return url or os.environ.get(ENV_PRICES_URL) or DEFAULT_URL


def shown_url(url: str) -> str:
    """``url`` as a message shows it: no userinfo (``user:password@``), no
    query and no fragment, which may carry a secret."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "(a URL that cannot be parsed)"
    netloc = parts.netloc.rpartition("@")[2]
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def sig_url(url: str) -> str:
    """The detached signature's URL: ``.sig`` appended to the path, any query kept."""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(parts._replace(path=parts.path + ".sig"))


def check_url(url: str) -> None:
    try:
        scheme = urllib.parse.urlsplit(url).scheme
    except ValueError:
        scheme = ""
    if scheme != "https":
        raise UpdateRefused(f"refusing {shown_url(url)!r}: only https is fetched "
                            "(a local file goes through 'alr prices import')")


# The most of a redirect response's body that is read before the redirect is followed.
REDIRECT_BODY_MAX = 4096


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it keeps the scheme (https), the host and the port."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (new.scheme != "https"
                or (new.scheme, new.hostname, new.port) != (old.scheme, old.hostname, old.port)):
            raise UpdateRefused(f"refusing a redirect from {shown_url(req.full_url)} to "
                                f"{shown_url(newurl)} (another scheme or host)")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            # urllib reads the redirect's body whole (``fp.read()``) before it
            # follows; a body is never used, so read at most a few KiB of it.
            real_read = fp.read
            fp.read = lambda amt=None: real_read(
                REDIRECT_BODY_MAX if amt is None else min(amt, REDIRECT_BODY_MAX))
        return new


class _FetchClock:
    """One fetch's deadline, applied to every socket operation of that fetch.

    Each operation (TCP connect, TLS handshake, the request's send, and every
    receive) is given the per-operation timeout or the time left before the
    deadline, whichever is less, and none starts once the deadline has passed.
    So the fetch ends by its deadline whatever the server sends, a byte at a
    time or a line at a time. No thread or timer is involved.

    An operation stopped by a timeout that was the time left marks the deadline
    passed (``expired``) where it is stopped, so the fetch is refused as late
    without reading the clock again: the operation's own timer (a select in the
    TLS handshake, say) can end a clock tick before ``time.monotonic`` reaches
    the deadline.
    """

    def __init__(self, seconds: float, per_operation: float):
        self.deadline = time.monotonic() + seconds
        self.per_operation = per_operation
        self.expired = False
        # whether the last timeout handed out was the time left
        self.to_deadline = False

    def past(self) -> bool:
        return self.expired or time.monotonic() >= self.deadline

    def timeout(self) -> float:
        """The timeout the next operation may take: the per-operation one or the
        time left, whichever is less. Once the deadline has passed, none: it is
        marked passed and TimeoutError is raised."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            self.expired = True
            raise TimeoutError("the fetch deadline has passed")
        timeout = min(self.per_operation, left)
        self.to_deadline = timeout == left
        return timeout

    def watched(self, call):
        """``call()``, an operation that runs under the last timeout handed out
        (the TLS handshake inside the stdlib's connect):
        a TimeoutError from it, when that timeout was the time left, marks the
        deadline passed."""
        try:
            return call()
        except TimeoutError:
            if self.to_deadline:
                self.expired = True
            raise

    def bounded(self, call):
        """``call(timeout)`` with the timeout this operation may take; a timeout
        that was the time left (not the per-operation one) marks the deadline passed."""
        timeout = self.timeout()
        return self.watched(lambda: call(timeout))


# The clock of the fetch in progress on this thread (None outside ``fetch``).
_CLOCK: contextvars.ContextVar[_FetchClock | None] = contextvars.ContextVar(
    "prices_fetch_clock", default=None)


class _ClockedReader(io.RawIOBase):
    """The raw reader under the response, in place of ``socket.makefile``'s:
    each receive is bounded by the clock. It holds the socket open as that
    reader does (``_io_refs``) until it is closed."""

    def __init__(self, sock, clock: _FetchClock):
        super().__init__()
        self._sock, self._clock = sock, clock
        sock._io_refs += 1

    def readable(self) -> bool:
        return True

    def readinto(self, b):
        def call(timeout):
            self._sock.settimeout(timeout)
            return self._sock.recv_into(b)

        return self._clock.bounded(call)

    def close(self):
        if not self.closed:
            super().close()
            self._sock._decref_socketios()


class _ClockedSocket:
    """What ``HTTPResponse`` is handed in place of the socket: it only calls
    ``makefile("rb")``, which here returns a reader over ``_ClockedReader``."""

    def __init__(self, sock, clock: _FetchClock):
        self._sock, self._clock = sock, clock

    def makefile(self, mode):
        return io.BufferedReader(_ClockedReader(self._sock, self._clock),
                                 io.DEFAULT_BUFFER_SIZE)


class _ClockedResponse(http.client.HTTPResponse):
    """Status line, headers, body, chunk-size lines and trailers are all read
    through ``self.fp``, so all of them are read under the fetch's clock."""

    def __init__(self, sock, *args, **kwargs):
        clock = _CLOCK.get()
        super().__init__(sock if clock is None else _ClockedSocket(sock, clock),
                         *args, **kwargs)


class _ClockedHTTPSConnection(http.client.HTTPSConnection):
    """``HTTPSConnection`` (same context, same verification) whose connect,
    handshake and send are bounded by the fetch's clock, and whose response
    reads under it."""

    response_class = _ClockedResponse

    def connect(self):
        clock = _CLOCK.get()
        if clock is None:
            return super().connect()
        create = self._create_connection

        def timed_create(address, timeout=None, source_address=None):
            # The stdlib connect's walk over the host's addresses, in its order,
            # but each attempt is given its own timeout from the clock (the
            # per-operation one or the time left as it starts), so an attempt
            # stopped by the time left marks the deadline passed and no later
            # address is tried: the error the fetch sees is then that timeout,
            # never a later address's refusal. The name lookup has no timeout
            # in Python; once it returns past the deadline, no attempt starts.
            host, port = address
            error = None
            for family, kind, proto, _, peer in socket.getaddrinfo(
                    host, port, 0, socket.SOCK_STREAM):
                sock = None
                try:
                    # a socket the host cannot make (its kernel lacks the
                    # family, no descriptors left) moves on to the next address
                    sock = socket.socket(family, kind, proto)

                    def attempt(t, sock=sock, peer=peer):
                        sock.settimeout(t)
                        if source_address:
                            sock.bind(source_address)
                        sock.connect(peer)

                    clock.bounded(attempt)
                    # the TLS handshake that follows runs under this timeout
                    sock.settimeout(clock.timeout())
                    error = None
                    return sock
                except OSError as exc:
                    if sock is not None:
                        sock.close()
                    if clock.expired:
                        raise
                    error = exc
            try:
                if error is None:
                    error = OSError("getaddrinfo returns an empty list")
                raise error
            finally:
                error = None

        self._create_connection = timed_create
        try:
            super().connect()
        finally:
            self._create_connection = create

    def send(self, data):
        clock = _CLOCK.get()
        # The request's own send finds no socket yet (urllib never connects
        # first): it connects here, under the clock, and the TLS handshake runs
        # under the timeout it was given, at most the time left then, out of
        # ``bounded``'s reach: so the connect is watched. The bytes are then sent
        # in the clocked branch below, under a timeout of their own (as is a send
        # on an open socket, the proxy's CONNECT request).
        if clock is None:
            return super().send(data)
        if self.sock is None:
            if not self.auto_open:
                return super().send(data)        # NotConnected, as the stdlib's
            clock.watched(self.connect)

        def call(timeout):
            self.sock.settimeout(timeout)
            return super(_ClockedHTTPSConnection, self).send(data)

        return clock.bounded(call)


class _ClockedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_ClockedHTTPSConnection, req, context=self._context)


def build_opener(context=None) -> urllib.request.OpenerDirector:
    """The opener ``fetch`` uses; ``context`` is an ``ssl.SSLContext`` (default: the system's)."""
    return urllib.request.build_opener(_SameOriginRedirects, _ClockedHTTPSHandler(context=context))


_OPENER = build_opener()


def fetch(url: str, limit: int | None = None) -> bytes:
    """GET ``url``: at most ``limit`` bytes (default: the 8 MiB download limit)."""
    if limit is None:
        limit = pricesig.PRICE_BOOK_MAX_DOWNLOAD_BYTES
        what = "the download limit, 8 MiB"
    else:
        what = "the signature-file limit"
    check_url(url)
    clock = _FetchClock(FETCH_DEADLINE_S, TIMEOUT_S)
    late = (f"{shown_url(url)} was not fully received within "
            f"{FETCH_DEADLINE_S} seconds (the fetch deadline)")
    chunks: list[bytes] = []
    total = 0
    token = _CLOCK.set(clock)
    try:
        with _OPENER.open(url, timeout=TIMEOUT_S) as response:
            # Every receive under the response is bounded by the clock (for a
            # chunked body one read1 may take several: a chunk-size line, the
            # trailers); the check here stops between reads as well.
            read = getattr(response, "read1", response.read)
            while total <= limit:
                if clock.past():
                    raise UpdateRefused(late)
                chunk = read(min(FETCH_CHUNK, limit + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # HTTPException: a reply http.client cannot parse or that ends short (a
        # truncated chunked body is IncompleteRead), refused like any failed fetch.
        if clock.past():
            raise UpdateRefused(late) from exc
        raise UpdateRefused(f"could not fetch {shown_url(url)} ({exception_detail(exc)})") from exc
    finally:
        _CLOCK.reset(token)
    if clock.expired:
        raise UpdateRefused(late)
    body = b"".join(chunks)
    if len(body) > limit:
        raise UpdateRefused(f"{shown_url(url)} is larger than {limit} bytes ({what})")
    return body


def unzip_book(data: bytes, origin: str) -> bytes:
    """The book's JSON bytes from what was downloaded or read.

    Decided by the gzip magic bytes ``1f 8b``, never by a name. A gzip
    stream is decompressed in bounded steps and refused the moment its
    output passes ``PRICE_BOOK_MAX_BYTES``; a corrupt or truncated stream,
    and bytes after the first gzip member, are refused. Anything else is a
    plain book, capped at the same limit.
    """
    limit = pricesig.PRICE_BOOK_MAX_BYTES
    if not data.startswith(GZIP_MAGIC):
        if len(data) > limit:
            raise UpdateRefused(f"{origin} is larger than {limit} bytes "
                                "(the unzipped price-book limit, for a plain book too)")
        return data
    stream = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    out = bytearray()
    pos = 0
    try:
        while pos < len(data) and not stream.eof:
            pending = data[pos:pos + UNZIP_CHUNK]
            pos += len(pending)
            while pending and not stream.eof:
                out += stream.decompress(pending, limit + 1 - len(out))
                if len(out) > limit:
                    raise UpdateRefused(f"{origin} unzips to more than {limit} bytes "
                                        "(the unzipped price-book limit)")
                pending = stream.unconsumed_tail
    except zlib.error as exc:
        raise UpdateRefused(f"{origin} is not a valid gzip file ({exception_detail(exc)})") from exc
    if not stream.eof:
        raise UpdateRefused(f"{origin} is a truncated gzip file")
    if stream.unused_data or pos < len(data):
        raise UpdateRefused(f"{origin} has bytes after its gzip data (one gzip member only)")
    return bytes(out)


def check(body: bytes, sig_file: bytes, origin: str,
          in_use: PriceBook) -> tuple[PriceBook, bool]:
    """Every check ``accept`` runs, storing nothing: ``(the book, whether it is newer)``.

    ``body`` is the book as fetched or read (gzip or plain). The order is
    fixed: sizes, the unzip, the signature over the unzipped bytes, the
    format, then the newer-than rule. A book older than the one in use is
    refused.
    """
    return _check_plain(unzip_book(body, origin), sig_file, origin, in_use)


def _check_plain(body: bytes, sig_file: bytes, origin: str,
                 in_use: PriceBook) -> tuple[PriceBook, bool]:
    try:
        verify_book(body, sig_file, origin)
    except SignatureError as exc:
        raise UpdateRefused(str(exc)) from exc
    try:
        book = read_price_book(body, origin)
    except PriceBookError as exc:
        raise UpdateRefused(str(exc)) from exc
    if book.as_of < in_use.as_of:
        raise UpdateRefused(f"the book is as of {book.as_of}, older than the one in use "
                            f"({in_use.as_of})")
    return book, sort_key(book) > sort_key(in_use)


def accept(body: bytes, sig_file: bytes, origin: str,
           in_use: PriceBook) -> tuple[Path | None, PriceBook, str]:
    """Check a signed book and store it if newer: ``(stored path or None, book, message)``.

    The checks are ``check``'s. Nothing is stored unless every check passes;
    what is stored is the UNZIPPED book and its ``.sig``.
    """
    return _accept_plain(unzip_book(body, origin), sig_file, origin, in_use)


def _accept_plain(body: bytes, sig_file: bytes, origin: str,
                  in_use: PriceBook) -> tuple[Path | None, PriceBook, str]:
    book, newer = _check_plain(body, sig_file, origin, in_use)
    if not newer:
        return None, in_use, f"already current: the book in use is as of {in_use.as_of}"
    directory = prices_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / stored_name(book.as_of)
    _replace(directory, Path(f"{target}.sig"), sig_file)
    _replace(directory, target, body)
    return target, book, f"stored the price book as of {book.as_of} in {target}"


def _replace(directory: Path, target: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile("wb", dir=directory, delete=False, suffix=".tmp") as fh:
        fh.write(data)
        temp = Path(fh.name)
    os.replace(temp, target)


def update(in_use: PriceBook, url: str | None = None) -> tuple[Path | None, PriceBook, str]:
    """Fetch, verify and store a newer book: ``(stored path or None, book, message)``."""
    url = resolve_url(url)
    check_url(url)
    body = fetch(url)
    sig_file = fetch(sig_url(url), limit=pricesig.PRICE_SIG_MAX_BYTES)
    return accept(body, sig_file, shown_url(url), in_use)


def preview(in_use: PriceBook, url: str | None = None) -> tuple[PriceBook, bool]:
    """``update --dry-run``: fetch and check as ``update`` does, store nothing.

    Returns ``(the book available, whether it is newer than the one in use)``;
    raises ``UpdateRefused`` where ``update`` would. No file is written and
    no directory is created.
    """
    url = resolve_url(url)
    check_url(url)
    body = fetch(url)
    sig_file = fetch(sig_url(url), limit=pricesig.PRICE_SIG_MAX_BYTES)   # as update does
    return check(body, sig_file, shown_url(url), in_use)   # named as update names it


class ResetRefused(UpdateRefused):
    """``alr prices reset`` cannot go ahead, or stopped part way."""


def reset(removed=None) -> tuple[Path, list[Path], list[Path]]:
    """``alr prices reset``: remove the stored books and their signatures.

    Returns ``(directory, removed, kept)``: ``kept`` lists entries that
    carry a stored book's name but are not regular files (a link, a
    directory), which are left alone. ``removed`` (a callable), when
    given, is called with each path just after it is removed, so a caller
    can report what went before a failure. A directory that is a link is
    refused before anything is removed. No network connection is opened.
    """
    directory = prices_dir()
    if _is_link(directory):
        raise ResetRefused(f"refusing {directory}: the price-book directory is a link; "
                           "nothing removed")
    done: list[Path] = []
    kept: list[Path] = []
    if not directory.is_dir():
        return directory, done, kept
    try:
        with os.scandir(directory) as entries:
            found = sorted((entry.name, entry.is_file(follow_symlinks=False)
                            and not entry.is_symlink())
                           for entry in entries if STORED_NAME_RE.fullmatch(entry.name))
    except OSError as exc:
        raise ResetRefused(f"cannot list {directory} ({exception_detail(exc)}); "
                           "nothing removed") from exc
    for name, regular in found:
        path = directory / name
        if not regular or _is_link(path):
            kept.append(path)
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ResetRefused(f"cannot remove {path} ({exception_detail(exc)})") from exc
        done.append(path)
        if removed is not None:
            removed(path)
    return directory, done, kept


UNSIGNED_HINT = "a book with no valid signature can be used for one run with --price-book FILE"


def _read_capped(path: str, limit: int, what: str) -> bytes:
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError as exc:
        raise UpdateRefused(f"cannot read {path} ({exception_detail(exc)})") from exc
    if len(data) > limit:
        raise UpdateRefused(f"{path} is larger than {limit} bytes ({what})")
    return data


def _read_book(path: str) -> bytes:
    """A local book file: a gzip file is capped at the download limit, a plain one at 32 MiB."""
    download = pricesig.PRICE_BOOK_MAX_DOWNLOAD_BYTES
    try:
        with open(path, "rb") as fh:
            data = fh.read(download + 1)
            if data.startswith(GZIP_MAGIC):
                if len(data) > download:
                    raise UpdateRefused(f"{path} is larger than {download} bytes "
                                        "(the download limit, 8 MiB)")
                return data
            data += fh.read(max(0, pricesig.PRICE_BOOK_MAX_BYTES + 1 - len(data)))
    except OSError as exc:
        raise UpdateRefused(f"cannot read {path} ({exception_detail(exc)})") from exc
    return data


def import_file(in_use: PriceBook, path: str,
                sig_path: str | None = None) -> tuple[Path | None, PriceBook, str]:
    """``alr prices import``: the same checks and store as ``update``, from a local file.

    The signature is ``sig_path``, by default ``<path>.sig``. The file is a gzip
    book or a plain one (told apart by its first bytes); the signature is over
    the unzipped bytes. A file whose
    signature is missing or does not verify is refused, naming
    ``--price-book`` for unsigned use.
    """
    sig_path = sig_path or f"{path}.sig"
    body = _read_book(path)
    try:
        sig_file = _read_capped(sig_path, pricesig.PRICE_SIG_MAX_BYTES,
                                "the signature-file limit")
    except UpdateRefused as exc:
        raise UpdateRefused(f"{exc}: {path} is not signed; {UNSIGNED_HINT}") from exc
    body = unzip_book(body, path)
    try:
        verify_book(body, sig_file, path)
    except SignatureError as exc:
        raise UpdateRefused(f"{exc}; {UNSIGNED_HINT}") from exc
    return _accept_plain(body, sig_file, path, in_use)
