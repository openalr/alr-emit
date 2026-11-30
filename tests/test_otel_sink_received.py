"""``alr otel-sink`` says once per session that it is receiving events: one
quiet line, the id's first 8 safe characters, no token, prompt or event
content; a refused request prints nothing."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request

from alr_emit import otel

TOKEN = "r" * 24      # synthetic stand-in for sink_token()
SESSION = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
PROMPT = "prompt-text-marker-0123"


def _kv(key, value):
    return {"key": key, "value": {"stringValue": str(value)}}


def _doc(session=SESSION, prompt=PROMPT, seq="1"):
    attrs = [_kv("event.name", "claude_code.api_request"), _kv("session.id", session),
             _kv("prompt.id", prompt), _kv("cost_usd", "0.01"), _kv("event.sequence", seq)]
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": attrs}]}]}]}


def _post(host, port, body, path=f"/{TOKEN}/v1/logs", kind="application/json"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(f"http://{host}:{port}{path}", data, {"Content-Type": kind})
    try:
        return urllib.request.urlopen(req, timeout=5).status
    except urllib.error.HTTPError as err:
        return err.code


class _Sink:
    def __init__(self, tmp_path):
        self.out = io.StringIO()
        self.spool = otel.Spool(tmp_path / "spool")
        self.server = otel.make_server("localhost", 0, self.spool, token=TOKEN,
                                       announce_to=self.out)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    @property
    def address(self):
        return self.server.server_address[:2]

    def lines(self):
        return self.out.getvalue().splitlines()


def test_one_line_per_session_the_first_time_its_events_are_stored(tmp_path):
    with _Sink(tmp_path) as sink:
        host, port = sink.address
        assert _post(host, port, _doc(seq="1")) == 200
        assert _post(host, port, _doc(seq="2")) == 200
        assert _post(host, port, _doc(seq="3")) == 200
        assert sink.lines() == ["alr otel-sink: receiving events for session 0a1b2c3d"]
        assert _post(host, port, _doc(session="ffee-other-session", seq="1")) == 200
        assert sink.lines()[1:] == ["alr otel-sink: receiving events for session ffee-oth"]
    text = sink.out.getvalue()
    assert TOKEN not in text and PROMPT not in text and "0.01" not in text
    assert SESSION not in text


def test_a_refused_request_prints_nothing(tmp_path):
    with _Sink(tmp_path) as sink:
        host, port = sink.address
        assert _post(host, port, _doc(), path="/wrong-token-0123456789/v1/logs") == 401
        assert _post(host, port, _doc(), path="/v1/logs") == 401
        assert _post(host, port, b"{not json", ) == 400
        assert _post(host, port, _doc(), kind="text/plain") == 415
        assert _post(host, port, {"resourceLogs": []}) == 200   # nothing to store
        assert _post(host, port, _doc(), path=f"/{TOKEN}/v1/metrics") == 200
        assert sink.lines() == []
        assert otel.turn_costs(SESSION, sink.spool) == {}


def test_a_hostile_session_id_is_shown_by_its_safe_characters_only(tmp_path):
    hostile = chr(0x1B) + "]0;x" + chr(7) + "\nab" + chr(0x202E) + "cdefghij"
    with _Sink(tmp_path) as sink:
        host, port = sink.address
        assert _post(host, port, _doc(session=hostile)) == 200
        lines = sink.lines()
    assert len(lines) == 1, lines
    shown = lines[0].rsplit(" ", 1)[1]
    assert len(shown) == otel.RECEIVED_ID_CHARS
    assert all(c.isascii() and (c.isalnum() or c in "-_.") for c in shown), shown
    assert shown == otel.safe_id(hostile)[:otel.RECEIVED_ID_CHARS]


def test_a_full_spool_stores_nothing_and_announces_nothing(tmp_path):
    out = io.StringIO()
    spool = otel.Spool(tmp_path / "spool", max_bytes=1)
    server = otel.make_server("localhost", 0, spool, token=TOKEN, announce_to=out)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        assert _post(host, port, _doc()) == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert out.getvalue() == ""


def test_alr_otel_sink_prints_the_line_on_its_own_output(monkeypatch, tmp_path):
    from alr_emit.viewer import cli

    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    real = otel._BoundedServer.serve_forever

    def _serve_one_post(self, *args, **kwargs):
        def post_then_stop():
            host, port = self.server_address[:2]
            token = otel.sink_token(create=False)
            req = urllib.request.Request(f"http://{host}:{port}/{token}/v1/logs",
                                         json.dumps(_doc()).encode(),
                                         {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).close()
            self.shutdown()

        poster = threading.Thread(target=post_then_stop, daemon=True)
        poster.start()
        real(self, poll_interval=0.05)
        poster.join(5)

    monkeypatch.setattr(otel._BoundedServer, "serve_forever", _serve_one_post)
    out = io.StringIO()
    assert cli.main(["otel-sink", "--port", "0"], out=out) == 0
    lines = out.getvalue().splitlines()
    assert lines[0].startswith("alr otel-sink: listening on ")
    assert lines[1:] == ["alr otel-sink: receiving events for session 0a1b2c3d"]
    assert otel.sink_token(create=False) not in out.getvalue()
