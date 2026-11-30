"""The OTLP sink binds localhost as the IPv4 loopback address, answers a too-deeply nested
body with 400, caps a spool file's id at 128 characters, and writes a spool
problem file through the shared atomic writer (no fixed temp name)."""

from __future__ import annotations

import json
import os
import socket
import threading
import urllib.error
import urllib.request

import pytest

from alr_emit import atomicfile, otel

ROUTE_SEGMENT = "r0123456789abcdefghij"     # synthetic: the sink's path segment
LB = socket.inet_ntoa(b"\x7f\x00\x00\x01")


def _kv(key, value):
    return {"key": key, "value": {"stringValue": value}}


def _rows(session="s1", n=20):
    logs = [{"timeUnixNano": str(i), "attributes": [
        _kv("event.name", "api_request"), _kv("session.id", session),
        _kv("prompt.id", "p1"), _kv("cost_usd", "0.01")]} for i in range(1, n + 1)]
    doc = {"resourceLogs": [{"scopeLogs": [{"logRecords": logs}]}]}
    return otel.parse_otlp_logs(doc)


def test_localhost_binds_as_the_ipv4_loopback_address(tmp_path, monkeypatch):
    seen = {}

    class Capture:
        def __init__(self, address, handler, max_connections):
            seen["address"] = address

    monkeypatch.setattr(otel, "_BoundedServer", Capture)
    otel.make_server("localhost", 0, otel.Spool(tmp_path), token=ROUTE_SEGMENT)
    assert seen["address"] == (LB, 0)
    assert otel.bind_address("localhost") == LB
    assert otel.bind_address("::1") == "::1"


def test_the_sink_binds_without_a_reverse_lookup_of_its_address(tmp_path, monkeypatch):
    """HTTPServer looks its address up with socket.getfqdn when it binds, which took
    about 35 s on macOS (alr otel start gave up after 3 s); the sink never does."""
    def lookup(*_args):
        raise AssertionError("the sink looked its address up")

    monkeypatch.setattr(socket, "getfqdn", lookup)
    server = otel.make_server(LB, 0, otel.Spool(tmp_path), token=ROUTE_SEGMENT)
    try:
        assert server.server_name == LB
        assert server.server_port == server.server_address[1] > 0
    finally:
        server.server_close()


def test_a_too_deeply_nested_body_is_answered_400(tmp_path):
    server = otel.make_server(LB, 0, otel.Spool(tmp_path), token=ROUTE_SEGMENT)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        body = b"[" * 200_000 + b"]" * 200_000
        req = urllib.request.Request(f"http://{host}:{port}/{ROUTE_SEGMENT}/v1/logs", body,
                                     {"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(req, timeout=10)
        assert raised.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_a_spool_file_id_is_capped_at_128_characters(tmp_path):
    spool = otel.Spool(tmp_path)
    long_name = spool._path("a" * 300).name
    assert long_name.startswith("a" * 128 + "-") and long_name.endswith(".jsonl")
    assert len(long_name) == 128 + 1 + otel.SPOOL_HASH_CHARS + len(".jsonl")
    assert spool._path("b" * 128).name == "b" * 128 + ".jsonl"
    assert spool._path("x/y").name == "x_y.jsonl"


def test_the_problem_file_goes_through_the_atomic_writer(tmp_path, monkeypatch):
    calls = []
    real = atomicfile.write_atomic
    monkeypatch.setattr(atomicfile, "write_atomic",
                        lambda path, data, **kw: (calls.append((path, kw)), real(path, data, **kw))[1])
    spool = otel.Spool(tmp_path, max_bytes=300)
    spool.append(_rows())
    assert calls and calls[0][0] == spool._problem_path("s1") and calls[0][1] == {"mode": 0o600}
    assert json.loads(spool._problem_path("s1").read_text(encoding="utf-8"))["dropped_rows"] > 0


def test_a_link_planted_at_the_old_fixed_temp_name_is_never_written(tmp_path):
    spool = otel.Spool(tmp_path / "otel", max_bytes=300)
    spool.dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n", encoding="utf-8")
    planted = spool._problem_path("s1").with_suffix(".tmp")
    try:
        os.symlink(outside, planted)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    spool.append(_rows())
    assert outside.read_text(encoding="utf-8") == "untouched\n"
    assert not os.path.islink(spool._problem_path("s1"))
    assert spool.problem("s1")["problem"] == otel.PROBLEM_SPOOL_FULL
