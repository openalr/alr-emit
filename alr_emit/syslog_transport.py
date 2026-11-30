"""The sockets behind ``alr syslog send``: TCP and TLS, nothing else.

Imported only by ``syslog_send`` when a send is not a ``--dry-run``.

TLS always verifies: the system trust store or the CA file given, the
server's name against its certificate, TLS 1.2 or newer. There is no
option and no code path that turns verification off.

Syslog over TCP and TLS has no acknowledgement of its own, so a frame
counts as sent only at a confirmed checkpoint (``Connection.checkpoint``,
``Connection.finish``): the moment every byte written so far is known to
have left this machine for the receiver.
"""

from __future__ import annotations

import os
import socket
import ssl
import sys
import time

try:                                    # absent where there are no ioctls (Windows)
    import fcntl
    import termios
except ImportError:                     # pragma: no cover - platform dependent
    fcntl = termios = None              # type: ignore[assignment]

CONNECT_TIMEOUT_S = 10.0
SEND_TIMEOUT_S = 30.0
_POLL_S = (0.001, 0.05)                 # first and longest pause between send-queue checks
# OpenSSL's reason when its read of the TCP socket returned 0 bytes (an orderly end of
# stream); a reset fails that read instead, and leaves no reason.
_READ_ZERO = "UNEXPECTED_EOF_WHILE_READING"


def tls_context(ca_file: str | None = None) -> ssl.SSLContext:
    """A client context that verifies the chain and the host name."""
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def openssl_version() -> tuple[tuple[int, int], str]:
    """This Python's linked OpenSSL as ``((major, minor), its version text)``."""
    return (ssl.OPENSSL_VERSION_INFO[0], ssl.OPENSSL_VERSION_INFO[1]), ssl.OPENSSL_VERSION


def _siocoutq() -> int | None:
    """The ioctl that reads a TCP socket's unacknowledged send-queue bytes, if any.

    On Linux it is SIOCOUTQ, which has the value of the terminal TIOCOUTQ on
    every architecture. Elsewhere TIOCOUTQ, if it exists, means something
    else, so it is not used.
    """
    if fcntl is None or not sys.platform.startswith("linux"):
        return None
    return getattr(termios, "TIOCOUTQ", None)


def kernel_unacked(sock: socket.socket) -> int | None:
    """Bytes written on ``sock`` that the peer's TCP has not acknowledged yet.

    Read from the TCP socket itself, so for TLS it counts the encrypted
    bytes. None where the platform cannot say: decided on this socket at run
    time, never assumed from the platform alone.
    """
    request = _siocoutq()
    if request is None:
        return None
    try:
        raw = fcntl.ioctl(sock.fileno(), request, b"\0\0\0\0")
    except (OSError, ValueError):
        return None
    return int.from_bytes(raw[:4], sys.byteorder, signed=True)


def _raise_pending_error(sock: socket.socket) -> None:
    """Raise the error the connection has met (a reset, say), if any."""
    code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if code:
        raise OSError(code, os.strerror(code))


def _waiting(sock: socket.socket) -> bool:
    """True if bytes (or an EOF) from the receiver are waiting; ``sock`` must not block.

    Peeks at the TCP socket itself, under TLS too, so nothing is consumed.
    """
    if isinstance(sock, ssl.SSLSocket) and sock.pending():
        return True
    try:
        socket.socket.recv(sock, 1, socket.MSG_PEEK)
    except (BlockingIOError, InterruptedError):
        return False
    return True


# Linux TCP states in which the receiver's FIN is in: TIME_WAIT, CLOSE, CLOSE_WAIT,
# LAST_ACK, CLOSING (include/net/tcp_states.h).
_FIN_IN_STATES = frozenset({6, 7, 8, 9, 11})


def _fin_is_in(sock: socket.socket) -> bool | None:
    """True if the receiver's orderly end of stream is in, read without reading the stream.

    A pending error (a reset) raises, on every platform. The TCP state is
    read first and the error after it: a reset sets the error before it
    closes the state, so a closed state with no error is the receiver's FIN.
    None where the platform has no TCP state to read (no ``TCP_INFO``).
    """
    has_state = sys.platform.startswith("linux") and hasattr(socket, "TCP_INFO")
    state = None
    if has_state:
        try:
            state = socket.socket.getsockopt(sock, socket.IPPROTO_TCP, socket.TCP_INFO, 1)[0]
        except OSError:
            state = None                    # not shown, so not in
    _raise_pending_error(sock)
    if not has_state:
        return None
    return state in _FIN_IN_STATES


def _orderly_end(sock: socket.socket, exc: ssl.SSLEOFError, fin_in: bool | None = None) -> bool:
    """True if an end of stream the TLS layer met by itself is shown orderly, not a reset.

    Shown so if the TCP socket showed the receiver's FIN before the read
    (``fin_in``), or if OpenSSL records that its read of the TCP socket
    returned 0 bytes (``_READ_ZERO``: a reset makes that read fail instead,
    and OpenSSL records nothing) and the TCP socket then shows the FIN with
    no error pending (a pending error raises). Where the platform has no TCP
    state to read, that record of OpenSSL's alone shows the FIN.
    """
    return bool(fin_in) or (exc.reason == _READ_ZERO and _fin_is_in(sock) is not False)


def _unprovable_end() -> OSError:
    return ConnectionError(None, "the connection ended without the receiver's close_notify "
                                 "in a way that cannot be told from a reset, which confirms "
                                 "nothing")


def _as_sent_data(exc: ssl.SSLError, close_only: bool) -> OSError:
    """TLS refusing data that came after our close_notify is, where only the close
    can confirm, data from the receiver; any other TLS error is itself."""
    if close_only and exc.reason == "APPLICATION_DATA_AFTER_CLOSE_NOTIFY":
        return _sent_data()
    return exc


def _ended_first() -> OSError:
    return ConnectionError(None, "the receiver ended its side of the stream before ours, "
                                 "which confirms nothing")


def _sent_data() -> OSError:
    return ConnectionError(None, "the receiver sent data, which a syslog receiver never does, "
                                 "so its close confirms nothing")


class Connection:
    """One open stream to the receiver.

    ``unacked`` reads a socket's unacknowledged send-queue bytes, or gives
    None when it cannot; it is ``kernel_unacked`` unless a caller passes
    another (a receiver without that facility is simulated that way).

    A receiver's end of stream (TCP EOF, TLS close_notify) confirms the run
    only if it answers ours. One that is already there before ours is sent
    confirms nothing: it is looked for, without blocking, before each batch
    and just before the stream is ended. Where the send queue cannot be
    read, finding it fails the run; where it can, the drain decides.

    A syslog receiver sends no data. Where the send queue cannot be read,
    the first byte of data received, at any point (a look, the close_notify
    exchange, the wait for the receiver's close), fails the run: its close
    confirms nothing. Where it can be read, data is read and discarded and
    the drain decides.
    """

    def __init__(self, sock: socket.socket, unacked=kernel_unacked) -> None:
        self._sock = sock
        self._unacked = unacked
        self._batch_started = False
        self.timeout_s = SEND_TIMEOUT_S

    @property
    def peer_address(self) -> str:
        """The address actually connected to (not the name that was typed)."""
        return self._sock.getpeername()[0]

    def sendall(self, data: bytes) -> None:
        if not self._batch_started:
            self._batch_started = True
            self._refuse_an_early_end()
        self._sock.sendall(data)

    def _close_only(self) -> bool:
        return self._unacked(self._sock) is None

    def _refuse_an_early_end(self) -> None:
        """Fail now if only a close can confirm and the receiver has sent data or ended."""
        if self._close_only():
            self._look()

    def _look(self) -> None:
        """Read what is waiting, without waiting; fail if anything is there.

        Data fails the run at its first byte, and so does an end of stream
        (it came before ours). Nothing waiting passes. Under TLS a read
        takes in the protocol's own records (session tickets) without
        returning them. A reset raises, and so does a stream of such records
        that outlasts the send timeout.
        """
        sock = self._sock
        deadline = time.monotonic() + self.timeout_s
        timeout = sock.gettimeout()
        sock.settimeout(0.0)
        try:
            # One read suffices: OpenSSL retries inside it past every protocol record
            # that has arrived, so it returns the first data byte or the end of stream
            # behind them. A record still arriving is not visible to the peek either,
            # and is met later (the next look, or while the stream is ended). Reading
            # on while bytes are waiting is a backstop and decides nothing more.
            while True:
                try:
                    data = sock.recv(1)
                    break
                except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
                    data = b""                      # an end of stream, before ours
                    break
                except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                    if not _waiting(sock):
                        return
                if time.monotonic() >= deadline:
                    raise TimeoutError("the receiver kept sending TLS records")
        finally:
            sock.settimeout(timeout)
        raise _sent_data() if data else _ended_first()

    def checkpoint(self) -> bool:
        """Wait, bounded, until the receiver's TCP has acknowledged every byte written.

        True once the unacknowledged count is 0; False at once if this
        socket cannot report it (nothing is confirmed then). OSError if the
        connection failed or the wait ran past the send timeout.
        """
        self._batch_started = False
        if self._unacked(self._sock) is None:
            return False
        self._drain(time.monotonic() + self.timeout_s)
        return True

    def _drain(self, deadline: float) -> None:
        pause = _POLL_S[0]
        while True:
            _raise_pending_error(self._sock)
            left = self._unacked(self._sock)
            if left is None:
                raise OSError("the send queue can no longer be read")
            if left == 0:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{left} bytes not acknowledged by the receiver in time")
            time.sleep(pause)
            pause = min(pause * 2, _POLL_S[1])

    def finish(self) -> None:
        """End the stream and wait, bounded, for the receiver to close it cleanly.

        TLS sends close_notify first; then the TCP write side is shut, so
        the receiver reads EOF after the last frame. Returns once the
        receiver's own EOF arrives and, where the send queue can be read,
        once every byte and the end of stream are acknowledged. OSError (a
        reset, a timeout) otherwise. The socket is closed either way.

        Where the send queue cannot be read, the receiver's EOF confirms the
        run only if it was not there before ours: one found by the look just
        before the stream is ended fails the run. That look is the ordering
        evidence, under TLS as under TCP: an end that arrives after it (met
        while close_notify is sent, or later) is judged as an answer to ours.
        Any data from the receiver fails the run, wherever it is met. What follows
        our close_notify is then still read through TLS, so that the
        protocol's own records (a session ticket, the receiver's
        close_notify) are told apart from data.

        A reset, or any error, met while waiting for the receiver's close is
        never a clean close, on every Python. Under TLS the clean close is the
        receiver's close_notify, or an orderly TCP end of stream read on the
        TCP socket itself (see ``_read_tls_after_ours``).
        """
        deadline = time.monotonic() + self.timeout_s
        try:
            eof = False
            close_only = self._close_only()
            self._refuse_an_early_end()
            if isinstance(self._sock, ssl.SSLSocket):
                eof = self._close_notify(deadline, close_only)
            if close_only:          # SSLSocket.shutdown would drop the TLS layer; this keeps it
                socket.socket.shutdown(self._sock, socket.SHUT_WR)
            else:
                self._sock.shutdown(socket.SHUT_WR)
            while not eof:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("the receiver did not close the connection in time")
                self._sock.settimeout(left)
                if isinstance(self._sock, ssl.SSLSocket):
                    data = self._read_tls_after_ours(close_only)
                    if data is None:
                        continue
                else:
                    data = self._sock.recv(65536)   # a reset raises; b"" is the receiver's FIN
                if data and close_only:
                    raise _sent_data()
                eof = not data
            _raise_pending_error(self._sock)
            if self._unacked(self._sock) is not None:
                self._drain(deadline)
        finally:
            self.close()

    def _read_tls_after_ours(self, close_only: bool) -> bytes | None:
        """One step of the wait for the receiver's end after our close_notify (TLS).

        Returns data (from the TLS layer), b"" for a clean end, or None for
        "nothing decided yet". A clean end is the receiver's close_notify, or
        an orderly TCP end of stream. The TLS layer of some Python versions
        reports a reset as the same end of stream as an orderly one, so that
        end is judged on the TCP socket itself: a peek that consumes nothing
        (an error there is a reset; an empty read is the orderly end, with
        nothing left for TLS), and, before TLS is read, whether the orderly
        end is already in behind the bytes waiting (``_fin_is_in``). An end of
        stream the TLS layer meets by itself is orderly only if it was shown
        so before the read, or if OpenSSL records that its read of the TCP
        socket returned 0 bytes (``_READ_ZERO``: a reset makes that read
        fail instead, and OpenSSL records nothing) and the TCP socket then
        shows the receiver's FIN with no error pending. Where the platform
        has no TCP state to read, that record of OpenSSL's alone shows the
        FIN (an OpenSSL older than 3.0 never makes it). Anything else is
        not clean.
        """
        sock = self._sock
        if not sock.pending() and not socket.socket.recv(sock, 1, socket.MSG_PEEK):
            return b""                      # an orderly TCP end; a reset raised in the peek
        fin_in = _fin_is_in(sock)             # a reset raises here too
        sock.settimeout(0.0)
        try:
            return sock.recv(65536)
        except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
            return None                     # a record not yet whole, or only TLS's own
        except ssl.SSLZeroReturnError:
            return b""                      # its close_notify, after ours
        except ssl.SSLEOFError as exc:
            # A reset raises in the second check; None there: no TCP state, the reason decides.
            if _orderly_end(sock, exc, fin_in):
                return b""
            raise _unprovable_end() from None
        except ssl.SSLError as exc:
            raise _as_sent_data(exc, close_only) from None

    def _close_notify(self, deadline: float, close_only: bool) -> bool:
        """Send TLS close_notify without waiting for the receiver's own.

        True if the receiver's end of stream is met while ours is sent. The
        look just before (``finish``) found none, so that end is judged like
        one met after ours: its close_notify is clean; where only the close
        can confirm, an end of stream without one is clean only if it is
        shown orderly (``_orderly_end``), and fails the run otherwise; a
        reset raises. Where the send queue can be read, the drain decides.
        Data met while ours is sent fails it (TLS forbids data after a
        close_notify); where only the close can confirm, it is reported as
        data from the receiver.
        """
        sock = self._sock
        sock.settimeout(0.0)
        pause = _POLL_S[0]
        while True:
            try:
                sock.unwrap()                       # the receiver's close_notify is in
                return False
            except ssl.SSLWantReadError:            # ours is out; the receiver's EOF comes later
                return False
            except ssl.SSLZeroReturnError:
                return True                         # its close_notify
            except ssl.SSLEOFError as exc:
                if close_only and not _orderly_end(sock, exc):
                    raise _unprovable_end() from None
                return True
            except ssl.SSLWantWriteError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("TLS close_notify could not be sent in time") from None
                time.sleep(pause)
                pause = min(pause * 2, _POLL_S[1])
            except ssl.SSLError as exc:
                raise _as_sent_data(exc, close_only) from None

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def connect(target, ca_file: str | None = None, *, unacked=kernel_unacked) -> Connection:
    """Open the stream to ``target`` (a ``syslog_send.Target``); OSError on failure.

    ``unacked`` is how the connection reads the send queue (see
    ``Connection``); pass ``lambda sock: None`` for a connection whose only
    checkpoint is the clean close at the end.
    """
    sock = socket.create_connection((target.host, target.port), timeout=CONNECT_TIMEOUT_S)
    try:
        sock.settimeout(SEND_TIMEOUT_S)
        if target.scheme == "tls":
            # A TLS end of stream without close_notify raises rather than reading as b"":
            # only the receiver's close_notify is then a clean end at the TLS layer.
            sock = tls_context(ca_file).wrap_socket(sock, server_hostname=target.host,
                                                    suppress_ragged_eofs=False)
    except BaseException:
        sock.close()
        raise
    return Connection(sock, unacked)
