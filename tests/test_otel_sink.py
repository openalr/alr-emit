"""The ``alr otel-sink`` spool and server: call identity, time and size bounds, the token."""

from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
import urllib.error
import urllib.request

import pytest

from alr_emit import otel

TOKEN = "t" * 24  # a stand-in for sink_token()


def _kv(key, value):
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _doc(*logs):
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": list(logs)}]}]}


def _log(prompt="p1", cost=0.01, session="s1", time=None, seq=None):
    attrs = [_kv("event.name", "claude_code.api_request"), _kv("session.id", session),
             _kv("prompt.id", prompt), _kv("cost_usd", cost),
             _kv("query_source", "repl_main_thread")]
    if seq is not None:
        attrs.append(_kv("event.sequence", seq))
    log = {"attributes": attrs}
    if time is not None:
        log["timeUnixNano"] = time
    return log


def test_two_calls_with_equal_figures_and_no_time_are_two_calls(tmp_path):
    spool = otel.Spool(tmp_path)
    spool.append(otel.parse_otlp_logs(_doc(_log(), _log())))
    assert otel.turn_costs("s1", spool)["p1"]["cost_usd"] == pytest.approx(0.02)


def test_a_resent_batch_counts_once_by_sequence_or_time(tmp_path):
    spool = otel.Spool(tmp_path)
    batch = _doc(_log(seq=1), _log(seq=2), _log(prompt="p2", time="1790000000000000001"))
    spool.append(otel.parse_otlp_logs(batch))
    spool.append(otel.parse_otlp_logs(batch))  # the OTLP retry
    costs = otel.turn_costs("s1", spool)
    assert costs["p1"]["cost_usd"] == pytest.approx(0.02)
    assert costs["p2"]["cost_usd"] == pytest.approx(0.01)


def test_the_same_time_under_two_prompts_is_two_calls(tmp_path):
    spool = otel.Spool(tmp_path)
    spool.append(otel.parse_otlp_logs(_doc(_log(time="5"), _log(prompt="p2", time="5"))))
    costs = otel.turn_costs("s1", spool)
    assert set(costs) == {"p1", "p2"}


# ------------------------------------------------------------- time and size bounds


class _Running:
    def __init__(self, server):
        self.server = server
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server.server_address[:2]

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


def _post(host, port, doc, path=f"/{TOKEN}/v1/logs", headers=None):
    req = urllib.request.Request(f"http://{host}:{port}{path}", json.dumps(doc).encode(),
                                 {"Content-Type": "application/json", **(headers or {})})
    return urllib.request.urlopen(req, timeout=5).status


def _closed_within(sock, seconds):
    sock.settimeout(seconds)
    try:
        return sock.recv(1) == b""
    except (TimeoutError, OSError):
        return False


def test_a_client_that_stalls_is_dropped_after_the_read_timeout(tmp_path):
    server = otel.make_server("localhost", 0, otel.Spool(tmp_path), token=TOKEN,
                              read_timeout=0.3)
    with _Running(server) as (host, port):
        stalled = socket.create_connection((host, port), timeout=5)
        try:
            stalled.sendall(f"POST /{TOKEN}/v1/logs HTTP/1.1".encode() + b"\r\nHost: x\r\n"
                            b"Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
            started = time.monotonic()
            assert _closed_within(stalled, 3)
            assert time.monotonic() - started < 2.5
        finally:
            stalled.close()
        assert _post(host, port, _doc(_log(time="1"))) == 200  # still serving


def test_connections_past_the_cap_are_closed_unanswered(tmp_path):
    server = otel.make_server("localhost", 0, otel.Spool(tmp_path), token=TOKEN,
                              read_timeout=2, max_connections=1)
    with _Running(server) as (host, port):
        held = socket.create_connection((host, port), timeout=5)
        try:
            time.sleep(0.2)  # the server has accepted it and holds its one slot
            extra = socket.create_connection((host, port), timeout=5)
            try:
                assert _closed_within(extra, 2)
            finally:
                extra.close()
            assert server.refused >= 1
        finally:
            held.close()
        deadline = time.monotonic() + 3
        while True:  # the slot comes back once the held connection's thread ends
            try:
                assert _post(host, port, _doc(_log(time="2"))) == 200
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)


def test_the_spool_caps_each_session_and_records_the_problem(tmp_path):
    spool = otel.Spool(tmp_path, max_bytes=600)
    kept = spool.append(otel.parse_otlp_logs(_doc(*[_log(time=str(n)) for n in range(1, 20)])))
    assert 0 < kept < 19
    assert spool._path("s1").stat().st_size <= 600
    problem = spool.problem("s1")
    assert problem["problem"] == otel.PROBLEM_SPOOL_FULL and problem["dropped_rows"] == 19 - kept
    assert spool.problem("other") is None
    assert spool.append(otel.parse_otlp_logs(_doc(_log(time="99")))) == 0
    assert spool.problem("s1")["dropped_rows"] == 20 - kept


def test_the_spool_caps_its_whole_directory(tmp_path):
    spool = otel.Spool(tmp_path, max_total_bytes=400)
    spool.append(otel.parse_otlp_logs(_doc(*[_log(session="a", time=str(n)) for n in range(5)])))
    assert spool.append(otel.parse_otlp_logs(_doc(_log(session="b", time="7")))) == 0
    assert spool.problem("b")["problem"] == otel.PROBLEM_SPOOL_FULL


def test_turn_records_carry_the_spool_problem(monkeypatch, tmp_path):
    from cc_support import S, assistant, hook, records, user, write

    monkeypatch.setenv("ALR_EMIT_SETTLE_S", "0")
    spool = otel.Spool(max_bytes=1)
    spool.append(otel.parse_otlp_logs(_doc(_log(session=S, time="1"))))
    t = tmp_path / "p" / f"{S}.jsonl"
    write(t, user(1, "p1", "hi"), assistant(2, "m1", "hello", 5))
    hook(monkeypatch, tmp_path, t, "Stop", prompt_id="p1", last_assistant_message="hello")
    rec = records(tmp_path / "sink" / "r.jsonl")[0]
    assert rec["claude_code_cost"]["problems"][0]["problem"] == otel.PROBLEM_SPOOL_FULL


# ------------------------------------------------------------- the per-install token


def _status(host, port, doc, **kw):
    try:
        return _post(host, port, doc, **kw)
    except urllib.error.HTTPError as err:
        return err.code


def test_requests_without_the_token_are_refused_and_store_nothing(tmp_path):
    spool = otel.Spool(tmp_path)
    server = otel.make_server("localhost", 0, spool, token=TOKEN)
    with _Running(server) as (host, port):
        doc = _doc(_log(time="1"))
        assert _status(host, port, doc, path="/v1/logs") == 401
        assert _status(host, port, doc, path="/wrong-token-0123456789/v1/logs") == 401
        assert _status(host, port, doc, path="/v1/logs",
                       headers={"Authorization": "Bearer nope"}) == 401
        assert otel.turn_costs("s1", spool) == {}
        assert _status(host, port, doc) == 200
        assert _status(host, port, _doc(_log(time="2")), path="/v1/logs",
                       headers={"Authorization": f"Bearer {TOKEN}"}) == 200
    assert otel.turn_costs("s1", spool)["p1"]["cost_usd"] == pytest.approx(0.02)


def test_the_server_will_not_start_without_a_token(tmp_path):
    with pytest.raises(ValueError):
        otel.make_server("localhost", 0, otel.Spool(tmp_path), token="")


def test_the_token_is_random_private_and_kept(tmp_path):
    env = {"XDG_STATE_HOME": str(tmp_path / "state")}
    assert otel.sink_token(env, create=False) is None
    first = otel.sink_token(env)
    assert len(first) >= 24 and otel.sink_token(env) == first
    path = tmp_path / "state" / "openalr" / "otel" / otel.TOKEN_FILE
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    other = otel.sink_token({"XDG_STATE_HOME": str(tmp_path / "other")})
    assert other != first
    url = otel.endpoint("localhost", 4318, first)
    assert url.startswith("http://") and url.endswith(f":4318/{first}/v1/logs")


def test_the_sink_has_no_spool_option_the_hooks_would_not_read():
    from alr_emit.viewer import cli

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["otel-sink", "--spool", "elsewhere"])
    args = cli.build_parser().parse_args(["otel-sink"])
    assert not hasattr(args, "spool")


def test_the_spool_directory_is_0700_and_its_files_0600_whatever_the_umask(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX modes")
    old = os.umask(0)
    try:
        spool = otel.Spool(tmp_path / "state" / "otel", max_bytes=200)
        spool.append(otel.parse_otlp_logs(_doc(_log(), _log(prompt="p2", seq=2),
                                               _log(prompt="p3", seq=3))))
        otel.sink_token({"XDG_STATE_HOME": str(tmp_path / "tokenstate")})
    finally:
        os.umask(old)
    assert stat.S_IMODE(spool.dir.stat().st_mode) == 0o700
    names = {f.suffix for f in spool.dir.iterdir()}
    assert {".jsonl", ".lock"} <= names and ".json" in names   # a problem file too
    for f in spool.dir.iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, f.name
    token_dir = tmp_path / "tokenstate" / "openalr" / "otel"
    assert stat.S_IMODE(token_dir.stat().st_mode) == 0o700


def _start_and_stop_the_sink(monkeypatch, tmp_path, capsys):
    """Run ``alr otel-sink`` in process on a free port; it stops at once."""
    from alr_emit.viewer import cli

    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))

    def _interrupted(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(otel._BoundedServer, "serve_forever", _interrupted)
    assert cli.main(["otel-sink", "--port", "0"]) == 0
    return capsys.readouterr()


def test_the_sink_never_prints_its_token_only_where_it_is_kept(monkeypatch, tmp_path, capsys):
    from alr_emit import display

    seen = _start_and_stop_the_sink(monkeypatch, tmp_path, capsys)
    token = otel.sink_token(create=False)
    assert token and len(token) >= 24
    assert token not in seen.out and token not in seen.err
    line = seen.out.strip()
    assert "/<token>/v1/logs" in line, line
    assert f"<token> is the text of {display.clean(otel.token_path())}" in line, line
    assert otel.token_path() == tmp_path / "emit" / "state" / "otel" / otel.TOKEN_FILE


def test_the_token_file_is_created_0600_whatever_the_umask(monkeypatch, tmp_path, capsys):
    if os.name != "posix":
        pytest.skip("POSIX file modes; Windows has no mode bits to check")
    old = os.umask(0)
    try:
        _start_and_stop_the_sink(monkeypatch, tmp_path, capsys)
    finally:
        os.umask(old)
    path = otel.token_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
