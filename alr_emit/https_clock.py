"""The whole-exchange clock of an HTTPS request: one deadline for every socket operation.

Lifted from ``viewer.prices_update`` (which imports it back) with one
addition, a time source a caller may hand in (``_FetchClock``'s ``now``), so
``alr prices update`` and ``alr send`` bound an exchange the same way: a
``_FetchClock`` is set in ``_CLOCK`` for one request, and the connection
classes here give each operation (connect, TLS handshake, send, every
receive) the per-operation timeout or the time left, whichever is less. A
server that sends a byte at a time cannot hold a request past its deadline.

Only ``alr prices update`` and ``alr send`` import this module, and only
when they run: no hook, adapter or emit path reaches it.
"""

from __future__ import annotations

import contextvars
import http.client
import io
import socket
import time
import urllib.request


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

    def __init__(self, seconds: float, per_operation: float, now=None):
        # what reads the time: ``time.monotonic`` unless a caller gives its own
        self._now = now if now is not None else (lambda: time.monotonic())
        self.deadline = self._now() + seconds
        self.per_operation = per_operation
        self.expired = False
        # whether the last timeout handed out was the time left
        self.to_deadline = False

    def past(self) -> bool:
        return self.expired or self._now() >= self.deadline

    def timeout(self) -> float:
        """The timeout the next operation may take: the per-operation one or the
        time left, whichever is less. Once the deadline has passed, none: it is
        marked passed and TimeoutError is raised."""
        left = self.deadline - self._now()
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
    "https_exchange_clock", default=None)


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
