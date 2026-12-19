"""A loopback HTTPS stand-in for the ingest service's ``POST /v1/records``, for the alr send tests.

It listens on the IPv4 loopback address only, with a certificate from the test
authority (``tls_support``), and keeps every request it was sent. Its default
answers follow the ingest contract as the sender was built to it (v1.0 with
the clarifications agreed since); a test can script other answers, one per request.

The response table (default service):

=====================================  ======  ==================================
request                                status  body
=====================================  ======  ==================================
not POST /v1/records                   404     {"error": "not_found"}
no or wrong ``Authorization: Bearer``  401     {"error": "unauthorized"}
token on ``forbidden``                 403     {"error": "forbidden"}
Content-Type not application/x-ndjson  415     {"error": "unsupported_media_type"}
Content-Encoding not gzip or absent    415     {"error": "unsupported_encoding"}
a gzip body that does not unzip        400     {"error": "bad_request"}
more than one non-empty line, and over 413     {"error": "batch_too_large", "detail",
max_batch_lines or max_batch_bytes             "limits": {max_batch_bytes,
                                               max_batch_lines, max_line_bytes}}
otherwise                              200     {status, batch_id, received, accepted,
                                               duplicate, quarantined, lines}
=====================================  ======  ==================================

Every limit counts the UNCOMPRESSED NDJSON: a batch's bytes are the
decompressed body's; a line's bytes are the line without its line feed. A
batch of ONE non-empty line never gets 413.

In a 200, each non-empty line, numbered from 1 among the non-empty lines only,
is judged in order:

- over ``max_line_bytes``: quarantined ``line_too_large`` (over
  ``max_batch_bytes`` too: quarantined, not kept);
- not UTF-8 or not JSON (a leading byte order mark included; a trailing
  carriage return is JSON whitespace): quarantined ``not_json``;
- not an object: quarantined ``not_object``;
- no ``alr_schema``: quarantined ``missing_schema``; a schema outside the 0.1
  family (``FAMILY``; ``alr/0.2`` included): quarantined ``unsupported_schema``;
- an ``alr_id`` the stub has taken before: ``duplicate``;
- else ``accepted`` (a document with no ``alr_id`` is accepted unkeyed: an
  assumption of this stub, not a contract fact).

``received`` = ``accepted + duplicate + quarantined``; ``lines`` lists the
quarantined lines only, each ``{line, outcome: "quarantined", reason, key,
detail}`` (``key`` the line's ``{"alr_id": ...}`` or null). ``status`` is
"ok", or "partial" when a line was quarantined. The ``ALR-Max-Batch-Bytes``,
``ALR-Max-Batch-Lines`` and ``ALR-Max-Line-Bytes`` headers are on every
answer unless ``advertise`` is off. The service never redirects.
"""

from __future__ import annotations

import gzip
import http.server
import json
import socket
import ssl
import struct
import threading
import time
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pytest

LOOPBACK = socket.inet_ntoa(b"\x7f\x00\x00\x01")
TOKEN = "stub" + "-token-" + "7q" * 12
FORBIDDEN_TOKEN = "stub" + "-forbidden-" + "7q" * 8
FAMILY = frozenset({"alr/0.1", "alr-tag/0.1", "alr-grade/0.1", "alr-cost/0.1", "alr-plan/0.1",
                    "alr-acceptance/0.1", "alr-session/0.1"})


@dataclass
class Limits:
    batch_bytes: int = 1 << 20
    batch_lines: int = 1000
    line_bytes: int = 256 * 1024

    def doc(self) -> dict[str, int]:
        return {"max_batch_bytes": self.batch_bytes, "max_batch_lines": self.batch_lines,
                "max_line_bytes": self.line_bytes}


@dataclass
class Request:
    method: str
    path: str
    headers: list[tuple[str, str]]
    raw: bytes                    # the body as it came
    body: bytes | None = None     # unzipped, when it could be
    lines: list[bytes] = field(default_factory=list)    # its non-empty lines

    def header(self, name: str) -> str | None:
        found = [v for k, v in self.headers if k.lower() == name.lower()]
        return found[0] if found else None


@dataclass
class Answer:
    status: int
    body: Any = None              # a dict (sent as JSON), bytes, or None
    headers: dict[str, str] = field(default_factory=dict)
    # "", "reset" (close with a reset), "trickle" (the body byte by byte),
    # "trickle_status" (the status line byte by byte) or "trickle_headers" (the
    # header lines byte by byte, after the status line)
    action: str = ""
    trickle_s: float = 0.05       # a trickle's pause between bytes
    reason: str = "OK"            # the status line's reason phrase (a long one trickles longer)


def _json(doc: Any) -> bytes:
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


class Stub:
    """The stand-in service. ``script`` holds answers for the next requests, one
    each (an ``Answer``, or a callable ``(stub, request) -> Answer | None`` where
    None means the default answer); when it is empty the default service answers."""

    def __init__(self, directory: Path, *, dns: list[str] | None = None,
                 ips: list[str] | None = None, expired: bool = False,
                 limits: Limits | None = None, advertise: bool = True,
                 limits_in_413: bool = True, always_413: bool = False) -> None:
        import tls_support as tls     # needs the dev extra's cryptography; imported here only

        self.authority = tls.make_authority(directory)
        self.context = tls.server_context(self.authority, directory,
                                          dns=["localhost"] if dns is None else dns,
                                          ips=[LOOPBACK] if ips is None else ips,
                                          expired=expired)
        self.limits = limits or Limits()
        self.advertise = advertise
        self.limits_in_413 = limits_in_413
        # breaks the one-line promise: a test of the sender's last defence
        self.always_413 = always_413
        self.max_requests = 100
        self.script: list[Answer | Callable[..., Answer | None]] = []
        self.requests: list[Request] = []
        self.connections = 0
        self.seen: set[str] = set()
        self.stop = threading.Event()
        self.server = _Server(self)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def ca_file(self) -> Path:
        return self.authority.ca_file

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    @property
    def url(self) -> str:
        return f"https://{LOOPBACK}:{self.port}"

    def sizes(self) -> list[int]:
        """The number of non-empty lines of each request, in order."""
        return [len(r.lines) for r in self.requests]

    def close(self) -> None:
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()

    # -------------------------------------------------------------- answers

    def headers(self) -> dict[str, str]:
        if not self.advertise:
            return {}
        return {"ALR-Max-Batch-Bytes": str(self.limits.batch_bytes),
                "ALR-Max-Batch-Lines": str(self.limits.batch_lines),
                "ALR-Max-Line-Bytes": str(self.limits.line_bytes)}

    def too_large(self, detail: str = "the batch is over a limit") -> Answer:
        doc: dict[str, Any] = {"error": "batch_too_large", "detail": detail}
        if self.limits_in_413:
            doc["limits"] = self.limits.doc()
        return Answer(413, doc)

    def answer(self, req: Request) -> Answer:
        if len(self.requests) > self.max_requests:
            # a sender that loops is stopped here, so its test fails instead of hanging
            return Answer(400, {"error": "stub_request_limit"})
        if self.script:
            step = self.script.pop(0)
            if callable(step):
                step = step(self, req)
            if step is not None:
                return step
        return self.service(req)

    def service(self, req: Request) -> Answer:
        if req.method != "POST" or req.path != "/v1/records":
            return Answer(404, {"error": "not_found"})
        auth = req.header("Authorization") or ""
        if auth == "Bearer " + FORBIDDEN_TOKEN:
            return Answer(403, {"error": "forbidden"})
        if auth != "Bearer " + TOKEN:
            return Answer(401, {"error": "unauthorized"})
        if req.header("Content-Type") != "application/x-ndjson":
            return Answer(415, {"error": "unsupported_media_type"})
        if req.header("Content-Encoding") not in (None, "gzip"):
            return Answer(415, {"error": "unsupported_encoding"})
        if req.body is None:
            return Answer(400, {"error": "bad_request"})
        lines = req.lines
        if self.always_413 or (len(lines) > 1 and (len(req.body) > self.limits.batch_bytes
                                                   or len(lines) > self.limits.batch_lines)):
            return self.too_large()
        counts = {"accepted": 0, "duplicate": 0, "quarantined": 0}
        listed = []
        for number, line in enumerate(lines, 1):
            outcome, reason, key = self.judge(line)
            counts[outcome] += 1
            if outcome == "quarantined":
                listed.append({"line": number, "outcome": "quarantined", "reason": reason,
                               "key": key, "detail": f"the line was quarantined: {reason}"})
        return Answer(200, {"status": "partial" if listed else "ok",
                            "batch_id": uuid.uuid4().hex, "received": len(lines), **counts,
                            "lines": listed})

    def judge(self, line: bytes) -> tuple[str, str, Any]:
        if len(line) > self.limits.line_bytes:
            return "quarantined", "line_too_large", None
        try:
            doc = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return "quarantined", "not_json", None
        if not isinstance(doc, dict):
            return "quarantined", "not_object", None
        alr_id = doc.get("alr_id")
        key = {"alr_id": alr_id} if isinstance(alr_id, str) else None
        if "alr_schema" not in doc:
            return "quarantined", "missing_schema", key
        if doc["alr_schema"] not in FAMILY:
            return "quarantined", "unsupported_schema", key
        if key is not None:
            if alr_id in self.seen:
                return "duplicate", "", key
            self.seen.add(alr_id)
        return "accepted", "", key


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "_Server"

    def log_message(self, *args) -> None:
        pass

    def _request(self) -> Request:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        req = Request(self.command, self.path, list(self.headers.items()), raw)
        body: bytes | None = raw
        if self.headers.get("Content-Encoding") == "gzip":
            try:
                body = gzip.decompress(raw)
            except (OSError, EOFError, zlib.error):
                body = None
        req.body = body
        if body is not None:
            req.lines = [line for line in body.split(b"\n") if line]
        return req

    def _handle(self) -> None:
        stub = self.server.stub
        req = self._request()
        stub.requests.append(req)
        answer = stub.answer(req)
        if answer.action == "reset":
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                       struct.pack("ii", 1, 0))
            self.connection.close()
            self.close_connection = True
            return
        body = answer.body if isinstance(answer.body, bytes) else (
            b"" if answer.body is None else _json(answer.body))
        if answer.action in ("trickle_status", "trickle_headers"):
            self._trickle_head(stub, answer, body)
            return
        self.send_response(answer.status)
        for name, value in {**stub.headers(), **answer.headers}.items():
            self.send_header(name, value)
        if answer.body is not None and not isinstance(answer.body, bytes):
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if answer.action == "trickle":
            self.wfile.flush()
            for byte in body:
                if stub.stop.is_set():
                    return
                try:
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(answer.trickle_s)
            return
        self.wfile.write(body)

    def _drip(self, stub: Stub, data: bytes, pause: float) -> bool:
        """Write ``data`` a byte at a time; False once the client or the stub is gone."""
        for byte in data:
            if stub.stop.is_set():
                return False
            try:
                self.wfile.write(bytes([byte]))
                self.wfile.flush()
            except OSError:
                return False
            time.sleep(pause)
        return True

    def _trickle_head(self, stub: Stub, answer: Answer, body: bytes) -> None:
        """The reply written by hand, its status line or its header lines trickled, so
        only a clock on the socket (not the body reader's) can cut it."""
        self.close_connection = True
        status = f"HTTP/1.1 {answer.status} {answer.reason}\r\n".encode("ascii")
        fields = {**stub.headers(), **answer.headers}
        if answer.body is not None and not isinstance(answer.body, bytes):
            fields["Content-Type"] = "application/json"
        fields["Content-Length"] = str(len(body))
        fields["Connection"] = "close"
        head = "".join(f"{name}: {value}\r\n" for name, value in fields.items()).encode(
            "ascii") + b"\r\n"
        try:
            if answer.action == "trickle_status":
                if not self._drip(stub, status, answer.trickle_s):
                    return
                self.wfile.write(head + body)
            else:
                self.wfile.write(status)
                self.wfile.flush()
                if not self._drip(stub, head, answer.trickle_s):
                    return
                self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            return

    do_POST = _handle
    do_GET = _handle
    do_PUT = _handle


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, stub: Stub) -> None:
        self.stub = stub
        super().__init__((LOOPBACK, 0), _Handler)

    def get_request(self):
        """Accept, count the connection, then the TLS handshake (a failed one is
        counted too: a client that refuses the certificate tried once)."""
        sock, address = self.socket.accept()
        self.stub.connections += 1
        sock.settimeout(10)
        try:
            return self.stub.context.wrap_socket(sock, server_side=True), address
        except (OSError, ssl.SSLError):
            sock.close()
            raise OSError("the TLS handshake failed") from None


def closed_port() -> int:
    """A loopback port nothing listens on (bound, then closed)."""
    with socket.socket() as sock:
        sock.bind((LOOPBACK, 0))
        return sock.getsockname()[1]


# ------------------------------------------------------------------ test helpers

PROXY_VARIABLES = ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy",
                   "ALL_PROXY")


def rec(n: int, **extra: Any) -> bytes:
    """One record line's bytes (no line feed)."""
    doc = {"alr_schema": "alr/0.1", "alr_id": f"id-{n}", "request_id": f"r{n}", **extra}
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


def write(path: Path, *lines: bytes, tail: bytes = b"") -> Path:
    path.write_bytes(b"".join(line + b"\n" for line in lines) + tail)
    return path


def run(argv: list[str], capsys) -> tuple[int, str, str]:
    """``alr send ARGV``: (exit status, standard output, standard error)."""
    import io

    from alr_emit.viewer import cli

    out = io.StringIO()
    try:
        code = cli.main(["send", *argv], out=out)
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    return code, out.getvalue() + captured.out, captured.err


@pytest.fixture
def ingest(tmp_path, monkeypatch):
    """``ingest(**options)`` starts a stub; the token is in ALR_SEND_TOKEN and no
    proxy is in the way. Every stub is closed after the test."""
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", LOOPBACK)
    monkeypatch.setenv("no_proxy", LOOPBACK)
    monkeypatch.setenv("ALR_SEND_TOKEN", TOKEN)
    stubs: list[Stub] = []

    def make(**options: Any) -> Stub:
        directory = tmp_path / f"stub-{len(stubs)}"
        directory.mkdir()
        stub = Stub(directory, **options)
        stubs.append(stub)
        return stub

    yield make
    for stub in stubs:
        stub.close()


@pytest.fixture
def waits(monkeypatch):
    """The sender's waits, recorded instead of slept; its jitter, the full ceiling."""
    from alr_emit import send

    slept: list[float] = []
    monkeypatch.setattr(send, "_sleep", slept.append)
    monkeypatch.setattr(send, "_jitter", lambda low, high: high)
    return slept


def args_for(stub: Stub, *files: Path, extra: tuple[str, ...] = ()) -> list[str]:
    return ["--destination", stub.url, "--ca-file", str(stub.ca_file), *extra,
            *(str(f) for f in files)]
