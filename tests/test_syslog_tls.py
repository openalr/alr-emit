"""``alr syslog send`` over TLS against a loopback TLS receiver with a test CA."""

from __future__ import annotations

import io
import json
import socket
import ssl
from pathlib import Path

import pytest
import syslog_support as sup

pytest.importorskip("cryptography", reason="the TLS tests mint a test CA with the cryptography package")

import tls_support as tls

from alr_emit import syslog_send as ss
from alr_emit import syslog_transport as st
from alr_emit.viewer import cli

LB = sup.LOOPBACK


def rec(n: int) -> bytes:
    doc = {"alr_schema": "alr/0.1", "alr_id": f"a{n}", "request_id": f"r{n}",
           "finished_at": f"2026-03-04T05:06:{n:02d}Z"}
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch, tmp_path):
    # The transport is tested on every Python CI runs; a send refuses TLS below
    # ss.TLS_MIN_PYTHON, which test_syslog_tls_python.py pins on its own.
    monkeypatch.setattr(ss, "_python_version", lambda: ss.TLS_MIN_PYTHON)
    home = tmp_path / "emit-home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    real = socket.socket.connect

    def connect(self, address):
        assert address[0] in (LB, "::1"), f"non-loopback connect to {address[0]}"
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(st, "CONNECT_TIMEOUT_S", 3.0)
    monkeypatch.setattr(st, "SEND_TIMEOUT_S", 3.0)


@pytest.fixture
def data(tmp_path) -> Path:
    path = tmp_path / "r.jsonl"
    path.write_bytes(rec(1) + b"\n" + rec(2) + b"\n")
    return path


def send(argv):
    args = cli.build_parser().parse_args(["syslog", "send", *argv])
    out, err = io.StringIO(), io.StringIO()
    try:
        code = ss.run(args, out, err)
    except ss.Refused as exc:
        err.write(f"alr: {exc}\n")
        code = 1
    return code, out.getvalue(), err.getvalue()


def cursor_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "emit-home" / "syslog").glob("*.json"))


# A receiver that accepts the certificate is healthy: it holds its close (CALM_S), so the
# run ends cleanly on every OpenSSL; what these tests judge is the certificate.
def test_good_certificate_delivers(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    server = sup.Receiver(tls.server_context(ca, tmp_path, dns=["localhost"], ips=[f"{LB}"]),
                          hold_s=sup.CALM_S)
    code, out, err = send(["--to", f"tls://{LB}:{server.port}", "--ca-file",
                           str(ca.ca_file), str(data)])
    server.finish()
    assert code == 0, err
    assert server.problems == [] and server.bodies() == [rec(1), rec(2)]
    assert "sent 2 records" in out and "clear text" not in err
    assert len(cursor_files(tmp_path)) == 1


def test_good_certificate_by_name_delivers(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    server = sup.Receiver(tls.server_context(ca, tmp_path, dns=["localhost"], ips=[]),
                          hold_s=sup.CALM_S)
    code, _, err = send(["--to", f"tls://localhost:{server.port}", "--ca-file",
                         str(ca.ca_file), str(data)])
    server.finish()
    assert code == 0, err
    assert server.bodies() == [rec(1), rec(2)]


def test_a_certificate_from_an_unknown_ca_is_refused(tmp_path, data):
    trusted = tls.make_authority(tmp_path, "trusted")
    rogue = tls.make_authority(tmp_path, "rogue")
    server = sup.Receiver(tls.server_context(rogue, tmp_path, dns=["localhost"], ips=[f"{LB}"]))
    code, out, err = send(["--to", f"tls://{LB}:{server.port}", "--ca-file",
                           str(trusted.ca_file), str(data)])
    server.finish()
    assert code == 1 and "TLS verification failed" in err and "sent" not in out
    assert "issuer" in err.lower() or "self-signed" in err.lower()
    assert server.messages == [] and cursor_files(tmp_path) == []
    assert rec(1).decode() not in err


def test_the_system_trust_store_is_the_default_and_does_not_know_the_test_ca(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    server = sup.Receiver(tls.server_context(ca, tmp_path, dns=["localhost"], ips=[f"{LB}"]))
    code, _, err = send(["--to", f"tls://{LB}:{server.port}", str(data)])
    server.finish()
    assert code == 1 and "TLS verification failed" in err and "issuer" in err.lower()
    assert server.messages == [] and cursor_files(tmp_path) == []


def test_a_host_name_mismatch_is_refused(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    server = sup.Receiver(tls.server_context(ca, tmp_path, dns=["other.example"], ips=[]))
    code, _, err = send(["--to", f"tls://{LB}:{server.port}", "--ca-file",
                         str(ca.ca_file), str(data)])
    server.finish()
    assert code == 1 and "TLS verification failed" in err and "mismatch" in err.lower()
    assert server.messages == [] and cursor_files(tmp_path) == []


def test_a_dns_name_mismatch_is_refused(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    server = sup.Receiver(tls.server_context(ca, tmp_path, dns=["other.example"], ips=[]))
    code, _, err = send(["--to", f"tls://localhost:{server.port}", "--ca-file",
                         str(ca.ca_file), str(data)])
    server.finish()
    assert code == 1 and "TLS verification failed" in err and "mismatch" in err.lower()
    assert server.messages == []


def test_an_expired_certificate_is_refused(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    server = sup.Receiver(tls.server_context(ca, tmp_path, dns=["localhost"],
                                             ips=[f"{LB}"], expired=True))
    code, _, err = send(["--to", f"tls://{LB}:{server.port}", "--ca-file",
                         str(ca.ca_file), str(data)])
    server.finish()
    assert code == 1 and "TLS verification failed" in err and "expired" in err.lower()
    assert server.messages == []


def test_a_plain_tcp_receiver_is_not_mistaken_for_tls(tmp_path, data):
    server = sup.Receiver()
    code, out, _ = send(["--to", f"tls://{LB}:{server.port}", str(data)])
    server.finish()
    assert code == 1 and "sent" not in out and server.messages == []


def test_the_client_context_verifies_and_needs_tls_1_2():
    context = st.tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_a_tls_1_2_only_receiver_still_works(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    context = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[f"{LB}"])
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    server = sup.Receiver(context, hold_s=sup.CALM_S)
    code, _, err = send(["--to", f"tls://{LB}:{server.port}", "--ca-file",
                         str(ca.ca_file), str(data)])
    server.finish()
    assert code == 0, err
    assert server.bodies() == [rec(1), rec(2)]


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_receiver_that_only_speaks_older_tls_is_refused(tmp_path, data):
    ca = tls.make_authority(tmp_path)
    context = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[f"{LB}"])
    try:
        context.minimum_version = ssl.TLSVersion.TLSv1
        context.maximum_version = ssl.TLSVersion.TLSv1_1
    except (ValueError, ssl.SSLError):
        pytest.skip("this OpenSSL cannot serve TLS 1.1")
    server = sup.Receiver(context)
    code, _, _ = send(["--to", f"tls://{LB}:{server.port}", "--ca-file",
                       str(ca.ca_file), str(data)])
    server.finish()
    assert code == 1 and server.messages == []
