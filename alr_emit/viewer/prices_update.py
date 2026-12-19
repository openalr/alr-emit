"""``alr prices update``: fetch a newer, signed price book. The ONE fetch from a URL in this package.

It runs only when the user types ``alr prices update``; nothing else in
the package fetches from a URL, and nothing here sends anything about
the user's records. (``alr syslog send`` and ``alr send`` are the other
commands that use the network: each sends records to a receiver the user
names.) The clock that bounds each fetch is ``alr_emit.https_clock``, which
``alr send`` uses too. The steps:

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

import http.client
import os
import tempfile
import time
import zlib
import urllib.parse
import urllib.request
from pathlib import Path

from alr_emit.display import exception_detail
from alr_emit.https_clock import (  # noqa: F401  (the clock, lifted; tests reach it here)
    _CLOCK,
    _ClockedHTTPSConnection,
    _ClockedHTTPSHandler,
    _ClockedReader,
    _ClockedResponse,
    _ClockedSocket,
    _FetchClock,
)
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
    # the clock reads this module's ``time``, so a test that stands in for it is honoured
    clock = _FetchClock(FETCH_DEADLINE_S, TIMEOUT_S, now=lambda: time.monotonic())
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
