"""What the sender's TLS read reports when the receiver ends without close_notify.

A syslog receiver often ends its side with a bare TCP FIN. ``alr syslog send``
then has to tell that orderly end from a reset, which loses records the receiver
never read. These tests drive a real TLS session against the suite's receiver
and pin, per end and per OpenSSL line, the exception class and the OpenSSL reason
the sender's read meets. They decide nothing in the product; they record the
ground the product's judgement of an end stands on. Every assertion message
names ``ssl.OPENSSL_VERSION``, so a run on any Python shows what it saw.

OpenSSL 3.0 and newer: an orderly end is ``SSLEOFError`` with the reason
UNEXPECTED_EOF_WHILE_READING (its read of the TCP socket returned 0 bytes); a
reset is anything but that.

OpenSSL older than 3.0 never sets that reason: an orderly end is ``SSLEOFError``
with no reason, and so is a reset (the Python 3.10 builds that bundle OpenSSL
1.1.1 show both). Nothing in the read tells them apart there, so the orderly end
cannot be confirmed on such a Python and the known limit stands.
"""

from __future__ import annotations

import socket
import ssl

import pytest

pytest.importorskip("cryptography", reason="the TLS tests mint a test CA with the cryptography package")

import syslog_support as sup
import tls_end_probe as probe

LB = sup.LOOPBACK
READ_ZERO = "UNEXPECTED_EOF_WHILE_READING"
OLD = ssl.OPENSSL_VERSION_INFO < (3, 0)
BEHIND = [0, 100]           # bytes of data the receiver sends before it ends


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch, tmp_path):
    home = tmp_path / "emit-home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    real = socket.socket.connect

    def connect(self, address):
        assert address[0] in (LB, "::1"), f"non-loopback connect to {address[0]}"
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


def shown(seen: probe.Seen, capsys) -> probe.Seen:
    """Print what was seen, pass or fail, so every run's log records it."""
    with capsys.disabled():
        print(f"\nthe sender's TLS read met: {seen.describe()}")
    return seen


@pytest.mark.parametrize("say", BEHIND, ids=["nothing-waiting", "behind-data"])
def test_an_orderly_end_without_close_notify_is_an_eof_error(tmp_path, say, capsys):
    seen = shown(probe.observe(tmp_path, "fin", say), capsys)
    assert seen.data == say, seen.describe()
    assert seen.error is ssl.SSLEOFError, seen.describe()
    if OLD:
        assert seen.reason is None, seen.describe()
    else:
        assert seen.reason == READ_ZERO, seen.describe()


@pytest.mark.parametrize("say", BEHIND, ids=["nothing-waiting", "behind-data"])
def test_a_reset_is_told_from_the_orderly_end_only_by_openssl_3s_reason(tmp_path, say, capsys):
    """On OpenSSL older than 3.0 a reset reads exactly as the orderly end does:
    ``SSLEOFError`` with no reason, with nothing waiting and behind data alike. Neither
    the class nor the reason tells them apart there, which is why an orderly end
    without the receiver's close_notify cannot be confirmed on such a Python and the
    known limit stands."""
    seen = shown(probe.observe(tmp_path, "reset", say), capsys)
    assert seen.error is not None, seen.describe()
    assert seen.error is not TimeoutError, seen.describe()
    if OLD:
        assert seen.error is ssl.SSLEOFError and seen.reason is None, seen.describe()
    else:
        assert not (issubclass(seen.error, ssl.SSLEOFError) and seen.reason == READ_ZERO), \
            seen.describe()
