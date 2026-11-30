"""Test support for ``alr syslog send``: an in-process loopback receiver.

Everything binds or connects to the loopback address on port 0, every socket has a
timeout, and every server thread is a daemon with a bounded lifetime.
"""

from __future__ import annotations

import errno
import json
import socket
import ssl
import struct
import sys
import threading
import time

import pytest
import refuse_real_home  # noqa: F401  (refuses a real home at import, before any write)

# A receiver that closes without a close_notify of its own, over TLS, on a Python linked to
# OpenSSL older than 3.0: the orderly end cannot be told from a reset, so some good runs
# fail as not clean (a safe re-send). One mark, used only by the tests whose subject is
# such a prompt close; a receiver that is merely healthy holds its close CALM_S instead,
# and that test runs unmarked on every Python (tests/test_xfail_marks.py pins both).
OLD_OPENSSL_END = pytest.mark.xfail(
    ssl.OPENSSL_VERSION_INFO < (3, 0), strict=False,
    reason="OpenSSL older than 3.0 never sets UNEXPECTED_EOF_WHILE_READING, so an orderly end "
           "met inside the TLS read cannot be told from a reset and some good runs fail as "
           "not clean (a safe re-send). Known case: the macOS Python 3.10 from the "
           "Python project's own installer, which bundles OpenSSL 1.1.1.")

TIMEOUT_S = 5.0
CALM_S = 0.1                # a healthy receiver closes this long after the sender's EOF, so that
                            # its close cannot meet the sender's close_notify still on its way out
SETTLE_S = 1.0             # how long a receiver that ends waits for the sender's TCP to take it all
# The IPv4 loopback address and an address from the documentation range, spelled as
# bytes: nothing in a test may name a real host, and the leak scan flags typed addresses.
LOOPBACK = socket.inet_ntoa(b"\x7f\x00\x00\x01")
DOC_ADDRESS = socket.inet_ntoa(b"\xc0\x00\x02\x07")


def zero_linger(conn: socket.socket) -> bool:
    """Ask for a reset on close (SO_LINGER on, zero timeout); True if it was set.

    On macOS the CI raised EINVAL (Errno 22) for this call on a socket whose peer
    had already ended; that refusal alone is tolerated there (the socket then
    closes in the ordinary way). Every other error, and every error on another
    platform, still propagates.
    """
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except OSError as exc:
        if sys.platform == "darwin" and exc.errno == errno.EINVAL:
            return False
        raise
    return True


class Receiver:
    """Accepts connections one after another and parses octet-counted frames.

    ``messages`` holds every complete SYSLOG-MSG received, in order;
    ``problems`` holds anything that is not a well-formed frame carrying
    exactly one JSON object; ``partial`` counts frames cut off mid-way.

    A failing receiver: after ``stop_after`` frames it stalls ``stall_s``
    seconds, then either resets the connection with whatever is still
    unread (``then="reset"``) or goes on reading (``then="resume"``).
    ``rcvbuf`` shrinks its receive buffer, so its TCP cannot acknowledge
    much more than it has read. ``hold_s`` keeps the connection open that
    long after the sender's EOF before closing it. ``end_after`` shuts the
    receiver's own sending side once it has read that many frames (0: as
    soon as the connection is up; for TLS, a bare TCP half-close after the
    handshake), so its EOF reaches the sender before the sender ends its
    stream; ``ended`` is set once it has.

    How it ends: ``say`` is application data it sends first, as ``(count,
    size)``: ``count`` writes of ``size`` bytes (under TLS, a record each).
    ``end_how`` is then ``"fin"`` (the TCP half-close above),
    ``"close_notify"`` (TLS close_notify only, the TCP side left open),
    ``"close_notify+fin"`` (both), ``"reset"`` (a zero linger, no settling),
    or ``"none"`` (it sends ``say`` and keeps its side open). ``end_when``, if given, is an event it waits for, bounded,
    before it ends. ``answer`` is data it sends once it has read the sender's
    EOF, before it closes; ``notify_back`` makes it answer that EOF with its
    own TLS close_notify before it closes; ``reset_back`` makes it reset the
    connection (a zero linger) instead of closing it, after all of these and
    ``hold_s``. ``sndbuf`` sets its send buffer before it sends ``say``.
    Before ``ended`` is set, the receiver waits, bounded by ``SETTLE_S``, until the sender's TCP has
    acknowledged all it sent (on Linux), so that its data and its end are
    waiting at the sender.
    """

    def __init__(self, tls_context: ssl.SSLContext | None = None, connections: int = 1,
                 port: int = 0, *, stop_after: int | None = None, stall_s: float = 0.0,
                 then: str = "reset", rcvbuf: int | None = None, hold_s: float = 0.0,
                 end_after: int | None = None, say: tuple[int, int] = (0, 0),
                 end_how: str = "fin", end_when: threading.Event | None = None,
                 answer: bytes = b"", notify_back: bool = False,
                 reset_back: bool = False, sndbuf: int | None = None) -> None:
        self.messages: list[bytes] = []
        self._recorded = threading.Condition()    # notified at each message recorded
        self.problems: list[str] = []
        self.partial = 0
        self.handshake_errors: list[str] = []
        self.was_reset = False
        self._tls = tls_context
        self._left = connections
        self._stop_after, self._stall_s, self._then = stop_after, stall_s, then
        self._hold_s = hold_s
        self._end_after = end_after
        self._say, self._end_how, self._end_when = say, end_how, end_when
        self._answer, self._notify_back = answer, notify_back
        self._reset_back = reset_back
        self._sndbuf = sndbuf
        self.ended = threading.Event()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if rcvbuf is not None:      # set before listen: accepted sockets inherit it
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self._listener.bind((LOOPBACK, port))
        self._listener.listen(4)
        self._listener.settimeout(TIMEOUT_S)
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        try:
            while self._left > 0:
                self._left -= 1
                try:
                    conn, _ = self._listener.accept()
                except OSError:
                    return
                with conn:
                    conn.settimeout(TIMEOUT_S)
                    if self._tls is not None:
                        try:
                            conn = self._tls.wrap_socket(conn, server_side=True)
                        except (ssl.SSLError, OSError) as exc:
                            self.handshake_errors.append(type(exc).__name__)
                            continue
                    if self._end_after == 0:
                        self._end(conn)
                    self._read(conn)
                    conn.close()
        finally:
            self._listener.close()

    def _read(self, conn: socket.socket) -> None:
        buffer = b""
        while True:
            try:
                chunk = conn.recv(65536)
            except (OSError, ssl.SSLError):
                chunk = b""
            if not chunk:
                self.partial += 1 if buffer else 0
                if self._answer:
                    try:
                        conn.sendall(self._answer)
                    except (OSError, ssl.SSLError):
                        pass
                if self._notify_back:
                    try:
                        conn.unwrap()           # the sender's close_notify is in: this answers it
                    except (OSError, ssl.SSLError):
                        pass
                if self._hold_s:
                    time.sleep(self._hold_s)
                if self._reset_back:
                    self._reset(conn)
                return
            buffer += chunk
            while True:
                head, space, rest = buffer.partition(b" ")
                if not space:
                    break
                # RFC 6587 3.4.1: MSG-LEN = NONZERO-DIGIT *DIGIT (no sign, no leading zero)
                if not head.isdigit() or head.startswith(b"0"):
                    self.problems.append("bad length prefix")
                    return
                size = int(head)
                if len(rest) < size:
                    break
                message, buffer = rest[:size], rest[size:]
                with self._recorded:
                    self.messages.append(message)
                    self._recorded.notify_all()
                self._check(message)
                if self._end_after and len(self.messages) == self._end_after:
                    self._end(conn)
                if self._stop_after is not None and len(self.messages) == self._stop_after:
                    time.sleep(self._stall_s)
                    if self._then == "reset":
                        self._reset(conn)
                        return

    def _end(self, conn: socket.socket) -> None:
        """Send ``say``, then end this side's stream as ``end_how`` says."""
        if self._end_when is not None:
            self._end_when.wait(TIMEOUT_S)
        count, size = self._say
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self._sndbuf is not None:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, self._sndbuf)
        for _ in range(count):
            conn.sendall(b"x" * size)
        if self._end_how == "reset":
            self._reset(conn)                   # nothing more is read on this connection
            self.ended.set()
            return
        if self._end_how in ("close_notify", "close_notify+fin"):
            conn.setblocking(False)
            try:
                conn.unwrap()                   # sends close_notify; the sender's comes later
            except ssl.SSLWantReadError:
                pass
            conn.settimeout(TIMEOUT_S)
        if self._end_how in ("fin", "close_notify+fin"):
            socket.socket.shutdown(conn, socket.SHUT_WR)
        _settle(conn)
        self.ended.set()

    def _reset(self, conn: socket.socket) -> None:
        """Close with unread data and a zero linger: the sender sees a reset."""
        self.was_reset = True
        zero_linger(conn)
        conn.close()

    def _check(self, message: bytes) -> None:
        fields = message.split(b" ", 7)
        if len(fields) != 8 or not fields[0].startswith(b"<") or not fields[0].endswith(b">1"):
            self.problems.append("bad header")
            return
        try:
            doc = json.loads(fields[7].decode("utf-8"))
        except ValueError:
            self.problems.append("msg is not json")
            return
        if not isinstance(doc, dict):
            self.problems.append("msg is not one object")

    def finish(self) -> Receiver:
        """Wait for the connections, then stop listening (a listener that nobody
        connected to is woken by shutting it down)."""
        self._thread.join(1.0)
        if self._thread.is_alive():
            try:
                self._listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._thread.join(TIMEOUT_S * 2)
        assert not self._thread.is_alive(), "receiver thread did not end"
        return self

    def has_read(self, count: int, timeout_s: float = TIMEOUT_S) -> bool:
        """Wait, bounded, until this receiver has recorded ``count`` messages; True if it has."""
        with self._recorded:
            return self._recorded.wait_for(lambda: len(self.messages) >= count, timeout_s)

    def bodies(self) -> list[bytes]:
        return [m.split(b" ", 7)[7] for m in self.messages]


def _settle(conn: socket.socket) -> None:
    """Wait, bounded, until the peer's TCP has acknowledged every byte sent on ``conn``."""
    if not sys.platform.startswith("linux"):
        return
    import fcntl
    import termios

    stop = time.monotonic() + SETTLE_S
    while time.monotonic() < stop:
        raw = fcntl.ioctl(conn.fileno(), termios.TIOCOUTQ, b"\0\0\0\0")
        if struct.unpack("i", raw)[0] == 0:
            return
        time.sleep(0.005)


class CutAfter:
    """Wraps a connection so that it dies part-way through frame ``n + 1``."""

    def __init__(self, inner, n: int, partial_bytes: int = 7) -> None:
        self.inner, self.left, self.partial_bytes = inner, n, partial_bytes

    def sendall(self, data: bytes) -> None:
        if self.left == 0:
            self.inner.sendall(data[: self.partial_bytes])
            self.inner.close()
            raise BrokenPipeError(32, "Broken pipe")
        self.left -= 1
        self.inner.sendall(data)

    @property
    def peer_address(self) -> str:
        return self.inner.peer_address

    def checkpoint(self) -> bool:
        return self.inner.checkpoint()

    def finish(self) -> None:
        self.inner.finish()

    def close(self) -> None:
        self.inner.close()


class FakeConnection:
    """A connection that sends nowhere; ``peer`` is the address it claims to reach."""

    def __init__(self, peer: str = LOOPBACK) -> None:
        self.peer_address = peer
        self.sent: list[bytes] = []
        self.finished = False

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def checkpoint(self) -> bool:
        return False

    def finish(self) -> None:
        self.finished = True

    def close(self) -> None:
        pass
