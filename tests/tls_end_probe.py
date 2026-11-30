"""Test support: what a real TLS read on the sender's socket reports for each receiver end.

``observe`` drives one TLS session against ``syslog_support.Receiver``, which
ends its side as soon as the handshake is done, the way the suite's other
receivers end it: ``"fin"`` (a TCP half-close, no close_notify) or
``"reset"`` (a zero linger). With ``say`` it sends that much data first, so
the end is met behind bytes waiting at the sender. The sender's socket is
made by ``syslog_transport.connect``, so it is wrapped exactly as a run's
socket is (``suppress_ragged_eofs`` off). It is read, blocking and bounded,
until the read raises or returns the end of stream; nothing else decides.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from pathlib import Path

import syslog_support as sup
import tls_support as tls

from alr_emit import syslog_transport as st


@dataclass(frozen=True)
class Seen:
    """What the sender's TLS read met at the receiver's end."""

    end: str                 # how the receiver ended: "fin" or "reset"
    data: int                # application bytes read before the end
    error: type | None       # the class the read raised, None if it returned the end
    reason: str | None       # the error's OpenSSL reason, None if it has none

    def describe(self) -> str:
        name = self.error.__name__ if self.error is not None else "no error"
        return (f"{self.end} end after {self.data} bytes: {name}, reason {self.reason!r}, "
                f"on {ssl.OPENSSL_VERSION}")


@dataclass(frozen=True)
class _Target:
    scheme: str
    host: str
    port: int


def observe(tmp_path: Path, end: str, say: int = 0) -> Seen:
    """One TLS session whose receiver ends with ``end`` after sending ``say`` bytes."""
    ca = tls.make_authority(tmp_path)
    context = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[sup.LOOPBACK])
    receiver = sup.Receiver(context, end_after=0, end_how=end, say=(1, say) if say else (0, 0))
    conn = None
    data, error, reason = 0, None, None
    try:
        conn = st.connect(_Target("tls", sup.LOOPBACK, receiver.port), str(ca.ca_file))
        sock = conn._sock
        sock.settimeout(sup.TIMEOUT_S)
        while True:
            try:
                chunk = sock.recv(65536)
            except (OSError, ssl.SSLError) as exc:
                error, reason = type(exc), getattr(exc, "reason", None)
                break
            if not chunk:
                break
            data += len(chunk)
    finally:
        if conn is not None:
            conn.close()
        receiver.finish()
    assert receiver.handshake_errors == [], receiver.handshake_errors
    assert receiver.ended.is_set(), "the receiver did not end its side"
    return Seen(end, data, error, reason)
