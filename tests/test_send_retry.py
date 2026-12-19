"""``alr send``'s retries: what is retried, how long it waits, and the clock of each attempt."""

from __future__ import annotations

import email.utils
import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from ingest_stub import (  # noqa: E402,F401
    LOOPBACK,
    Answer,
    args_for,
    closed_port,
    ingest,
    rec,
    run,
    waits,
    write,
)

from alr_emit import send  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "alr-home"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(path))
    return path


def _sent(home: Path) -> bool:
    return bool(list((home / "send").glob("*.json"))) if (home / "send").is_dir() else False


def test_three_503s_then_a_200_sends(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(503, {"error": "unavailable"})] * 3
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and "accepted 1" in out and _sent(home)
    assert len(stub.requests) == 4
    assert waits == [1.0, 2.0, 4.0]          # doubling from 1 s (jitter at its ceiling)


def test_four_503s_give_up_with_exit_7(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(503, {"error": "unavailable"})] * 4
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 7 and "gave up after 4 attempts: HTTP 503 (error unavailable)" in err
    assert len(stub.requests) == 4 and len(waits) == 3 and not _sent(home)


@pytest.mark.parametrize("status", [408, 429, 500, 502, 504])
def test_these_statuses_are_retried(status, ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(status, None)]
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0 and len(stub.requests) == 2


def test_a_retry_after_in_seconds_is_waited(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(429, None, {"Retry-After": "5"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0 and waits == [5.0]


def test_a_long_retry_after_is_capped_at_300_seconds(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(503, None, {"Retry-After": "9999"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0 and waits == [300.0]


def test_a_retry_after_date_is_waited_until(ingest, home, tmp_path, capsys, waits, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(send, "_wall", lambda: now)
    stub = ingest()
    stub.script = [Answer(503, None, {"Retry-After": email.utils.formatdate(now + 42,
                                                                            usegmt=True)})]
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0 and waits == [42.0]


def test_a_retry_after_that_cannot_be_read_falls_back_to_the_back_off(
        ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(503, None, {"Retry-After": "soon"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0 and waits == [1.0]


def test_the_back_off_is_full_jitter_capped_at_30_seconds(monkeypatch):
    ceilings = []
    monkeypatch.setattr(send, "_jitter", lambda low, high: ceilings.append((low, high)) or 0.0)
    monkeypatch.setattr(send, "_sleep", lambda s: None)
    monkeypatch.setattr(send, "RETRIES", 7)
    monkeypatch.setattr(send, "post", lambda *a: send.Reply(failure="connection", cause="x"))
    with pytest.raises(send.Stop):
        send.exchange(None, "https://ingest.example.test/v1/records", b"", {}, send.Limits())
    assert ceilings == [(0.0, 1.0), (0.0, 2.0), (0.0, 4.0), (0.0, 8.0), (0.0, 16.0),
                        (0.0, 30.0), (0.0, 30.0)]


def test_a_404_is_sent_exactly_once(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(404, {"error": "not_found"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, _ = run(args_for(stub, f), capsys)
    assert code == 6 and len(stub.requests) == 1 and waits == []


def test_a_closed_port_gives_up_with_the_cause(home, tmp_path, capsys, waits, monkeypatch):
    monkeypatch.setenv("ALR_SEND_TOKEN", "t")
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--destination", f"https://{LOOPBACK}:{closed_port()}", str(f)],
                       capsys)
    assert code == 7 and "gave up after 4 attempts" in err
    assert "refused" in err.lower() and len(waits) == 3


def test_a_reset_connection_is_retried(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(0, action="reset")]
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and len(stub.requests) == 2 and len(waits) == 1


def test_a_connection_reset_every_time_gives_up(ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    stub.script = [Answer(0, action="reset")] * 4
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 7 and "gave up after 4 attempts" in err and not _sent(home)


def test_a_one_line_batch_that_cannot_commit_in_time_gets_a_503_and_is_retried(
        ingest, home, tmp_path, capsys, waits):
    """The service answers 503 for one line it could not commit in time."""
    stub = ingest()
    stub.script = [Answer(503, {"error": "unavailable", "detail": "not processed in time"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0 and stub.sizes() == [1, 1]


# ------------------------------------------------------------------ the clock

@pytest.fixture
def short_clock(monkeypatch):
    monkeypatch.setattr(send, "ATTEMPT_DEADLINE_S", 0.6)
    monkeypatch.setattr(send, "OPERATION_TIMEOUT_S", 0.4)


def test_a_reply_that_trickles_is_cut_at_the_deadline_and_counts_as_a_timeout(
        ingest, home, tmp_path, capsys, waits, short_clock):
    stub = ingest()
    stub.script = [Answer(200, b"x" * 400, action="trickle", trickle_s=0.05)]
    f = write(tmp_path / "r.jsonl", rec(1))
    started = time.monotonic()
    code, out, _ = run(args_for(stub, f), capsys)
    elapsed = time.monotonic() - started
    assert code == 0 and "accepted 1" in out           # the second attempt went through
    assert len(stub.requests) == 2 and len(waits) == 1
    assert elapsed < 0.6 + 0.4 + 2.0                   # cut at the deadline, not after 20 s


def test_every_attempt_trickling_gives_up_as_timeouts(ingest, home, tmp_path, capsys, waits,
                                                      short_clock):
    stub = ingest()
    stub.script = [Answer(200, b"x" * 400, action="trickle", trickle_s=0.05)] * 4
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 7 and "no complete reply within 0.6 seconds" in err
    assert len(stub.requests) == 4


# A trickled status line or header block is read by http.client, before the body
# reader's own deadline check: only the attempt's clock on the socket cuts it. Unclocked,
# each trickle below would run for several seconds (73 or more bytes, 0.1 s apart).
_HEAD_TRICKLES = [
    pytest.param("trickle_status", id="status-line"),
    pytest.param("trickle_headers", id="headers"),
]


def _head_trickle(action: str) -> Answer:
    return Answer(200, b"{}", action=action, trickle_s=0.1, reason="O" * 60,
                  headers={"X-Padding": "p" * 60})


@pytest.mark.parametrize("action", _HEAD_TRICKLES)
def test_a_reply_head_that_trickles_is_cut_at_the_deadline_and_counts_as_a_timeout(
        ingest, home, tmp_path, capsys, waits, short_clock, action):
    stub = ingest()
    stub.script = [_head_trickle(action)]
    f = write(tmp_path / "r.jsonl", rec(1))
    started = time.monotonic()
    code, out, _ = run(args_for(stub, f), capsys)
    elapsed = time.monotonic() - started
    assert code == 0 and "accepted 1" in out           # retried as a timeout, then taken
    assert len(stub.requests) == 2 and len(waits) == 1
    assert elapsed < 0.6 + 2.0                         # cut at the deadline, not after 7 s


@pytest.mark.parametrize("action", _HEAD_TRICKLES)
def test_every_attempt_trickling_its_head_gives_up_as_timeouts(
        ingest, home, tmp_path, capsys, waits, short_clock, action):
    stub = ingest()
    stub.script = [_head_trickle(action)] * 4
    f = write(tmp_path / "r.jsonl", rec(1))
    started = time.monotonic()
    code, _, err = run(args_for(stub, f), capsys)
    elapsed = time.monotonic() - started
    assert code == 7 and "no complete reply within 0.6 seconds" in err
    assert len(stub.requests) == 4
    assert elapsed < 4 * 0.6 + 3.0


def test_each_attempt_has_its_own_clock(monkeypatch):
    """One clock per attempt, set for the exchange and gone after it; waits are outside."""
    seen = []

    class Opener:
        def open(self, request, timeout=None):
            clock = send._CLOCK.get()
            seen.append(clock)
            raise OSError(111, "Connection refused")

    monkeypatch.setattr(send, "_sleep", lambda s: seen.append(("slept", send._CLOCK.get())))
    with pytest.raises(send.Stop):
        send.exchange(Opener(), "https://ingest.example.test/v1/records", b"", {},
                      send.Limits())
    clocks = [c for c in seen if not isinstance(c, tuple)]
    assert len(clocks) == 4 and all(c is not None for c in clocks)
    assert len({id(c) for c in clocks}) == 4
    assert [s for s in seen if isinstance(s, tuple)] == [("slept", None)] * 3
    assert send._CLOCK.get() is None
    assert clocks[0].per_operation == send.OPERATION_TIMEOUT_S
