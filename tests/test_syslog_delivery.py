"""``alr syslog send``: a record counts as sent only at a confirmed checkpoint.

Each test runs over TCP and over TLS, and on both checkpoint paths: where the
receiver's TCP acknowledgement can be read from the send queue, and where it
cannot (the connection is made to report nothing), so that the clean close
at the end of the run is the only checkpoint. The failing receivers read
some frames, stall, then reset the connection with data still unread; the
sender must exit nonzero, keep the cursor at the last confirmed checkpoint,
and the next run must deliver every record the receiver did not read.
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import re
import select
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import syslog_prompt_receiver as prompt_receiver
import syslog_support as sup

from alr_emit import syslog_send as ss
from alr_emit import syslog_transport as st
from alr_emit.viewer import cli

LB = sup.LOOPBACK
RECORDS = 300
PAD = 2000                  # about 2 KB a record: 256 frames make one batch, under 1 MiB
SMALL_RCVBUF = 4096         # the failing receiver's TCP can hold little it has not read

pytestmark = pytest.mark.filterwarnings("ignore::ResourceWarning")


def rec(n: int) -> bytes:
    doc = {"alr_schema": "alr/0.1", "alr_id": f"a{n}", "request_id": f"r{n}",
           "finished_at": "2026-03-04T05:06:07Z", "note": "p" * PAD}
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


ALL = [rec(n) for n in range(RECORDS)]


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch, tmp_path):
    # The delivery rules are tested over TLS on every Python CI runs; a send refuses TLS
    # below ss.TLS_MIN_PYTHON, which test_syslog_tls_python.py pins on its own.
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


def _kernel_acks_readable() -> bool:
    listener = socket.socket()
    listener.settimeout(sup.TIMEOUT_S)
    try:
        listener.bind((LB, 0))
        listener.listen(1)
        with socket.create_connection(listener.getsockname(), timeout=sup.TIMEOUT_S) as client:
            accepted, _ = listener.accept()
            accepted.close()
            return st.kernel_unacked(client) is not None
    finally:
        listener.close()


class Setup:
    """A scheme (tcp or tls) and a checkpoint path (kernel or close-only)."""

    def __init__(self, scheme: str, path: str, tmp_path: Path) -> None:
        self.scheme, self.path = scheme, path
        self.server_tls = self.ca_file = None
        if scheme == "tls":
            pytest.importorskip("cryptography",
                                reason="the TLS tests mint a test CA with the cryptography package")
            import tls_support as tls

            ca = tls.make_authority(tmp_path)
            self.ca_file = str(ca.ca_file)
            self.server_tls = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[LB])

    def receiver(self, **kwargs) -> sup.Receiver:
        return sup.Receiver(self.server_tls, **kwargs)

    def connect(self, target, ca_file):
        if self.path == "kernel":
            return st.connect(target, ca_file)
        return st.connect(target, ca_file, unacked=lambda sock: None)

    def send(self, port: int, data: Path, connect=None):
        argv = ["syslog", "send", "--to", f"{self.scheme}://{LB}:{port}", str(data)]
        if self.ca_file:
            argv[4:4] = ["--ca-file", self.ca_file]
        args = cli.build_parser().parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        code = ss.run(args, out, err, connect=connect or self.connect)
        return code, out.getvalue(), err.getvalue()


@pytest.fixture(params=["tcp", "tls"])
def scheme(request):
    return request.param


@pytest.fixture(params=["kernel", "close-only"])
def setup(request, scheme, tmp_path) -> Setup:
    if request.param == "kernel" and not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    return Setup(scheme, request.param, tmp_path)


def records_file(tmp_path: Path) -> Path:
    path = tmp_path / "r.jsonl"
    path.write_bytes(b"".join(line + b"\n" for line in ALL))
    return path


def offset_of(tmp_path: Path, data: Path) -> int:
    paths = sorted((tmp_path / "emit-home" / "syslog").glob("*.json"))
    if not paths:
        return 0
    (path,) = paths
    entry = json.loads(path.read_text())["files"].get(os.path.abspath(data))
    return entry["offset"] if entry else 0


def line_end(n: int) -> int:
    return sum(len(line) + 1 for line in ALL[:n])


def bodies(receiver: sup.Receiver) -> list[bytes]:
    return receiver.bodies()


def rerun_and_check(setup: Setup, tmp_path: Path, data: Path, first: sup.Receiver,
                    resend_from: int) -> int:
    """Run again against a healthy receiver on the same port; no gap. Returns duplicates.
    The receiver holds its close, so on every OpenSSL the re-run ends cleanly."""
    second = setup.receiver(port=first.port, hold_s=sup.CALM_S)
    code, out, err = setup.send(first.port, data)
    second.finish()
    assert code == 0, err
    assert bodies(second) == ALL[resend_from:]
    assert out == (f"sent {RECORDS - resend_from} records to {setup.scheme}://{LB}:{first.port}; "
                   "written, unconfirmed: 0\n")
    seen = bodies(first) + bodies(second)
    assert [r for r in ALL if r not in set(seen)] == []                  # no gap
    assert offset_of(tmp_path, data) == line_end(RECORDS)
    return len(seen) - len(set(seen))


# ------------------------------------------------------------------ the receiver fails

def stalled_then_reset(setup: Setup, tmp_path: Path):
    """The run against a receiver that reads three frames, stalls, then resets: a reset
    confirms nothing. Returns the data file and that receiver."""
    data = records_file(tmp_path)
    first = setup.receiver(stop_after=3, stall_s=0.5, rcvbuf=SMALL_RCVBUF)
    code, out, err = setup.send(first.port, data)
    first.finish()
    assert first.was_reset and len(first.messages) == 3
    assert code == 1 and out == ""
    assert "sent 0 records" in err and "written, unconfirmed: " in err
    assert offset_of(tmp_path, data) == 0                    # nothing was confirmed
    return data, first


def test_a_receiver_that_reads_three_frames_stalls_then_resets_confirms_nothing(setup, tmp_path):
    stalled_then_reset(setup, tmp_path)                       # runs unmarked on every Python


def test_a_receiver_that_reads_three_frames_stalls_then_resets_leaves_no_gap(setup, tmp_path):
    data, first = stalled_then_reset(setup, tmp_path)
    duplicates = rerun_and_check(setup, tmp_path, data, first, resend_from=0)
    assert duplicates == 3                                    # the three it read, again


def test_a_receiver_that_fails_after_a_checkpoint_keeps_what_was_confirmed(setup, tmp_path):
    data = records_file(tmp_path)
    first = setup.receiver(stop_after=260, stall_s=0.5, rcvbuf=SMALL_RCVBUF)
    code, out, err = setup.send(first.port, data)
    first.finish()
    assert first.was_reset and len(first.messages) == 260
    assert code == 1 and out == ""
    if setup.path == "kernel":
        confirmed = ss.BATCH_FRAMES                           # the first batch was acknowledged
    else:
        confirmed = 0                                         # only a clean close confirms
    assert f"sent {confirmed} records" in err
    assert f"written, unconfirmed: {RECORDS - confirmed}" in err
    assert offset_of(tmp_path, data) == line_end(confirmed)
    duplicates = rerun_and_check(setup, tmp_path, data, first, resend_from=confirmed)
    assert duplicates == 260 - confirmed


def test_a_receiver_that_does_not_close_in_time_confirms_nothing_at_the_end(
        setup, tmp_path, monkeypatch):
    monkeypatch.setattr(st, "SEND_TIMEOUT_S", 0.5)
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:5]))
    first = setup.receiver(hold_s=1.5)
    code, out, err = setup.send(first.port, data)
    first.finish()
    assert len(first.messages) == 5
    assert code == 1 and out == "" and "did not close the connection cleanly" in err
    assert "sent 0 records" in err and "written, unconfirmed: 5" in err
    assert offset_of(tmp_path, data) == 0


# ------------------------------------------------------------------ the receiver ends first

FEW = 8                     # fewer than a batch: on the close-only path only the close confirms


def arrived(conn, receiver: sup.Receiver) -> None:
    """Wait, bounded, until the receiver has ended and what it sent is waiting at the sender."""
    assert receiver.ended.wait(sup.TIMEOUT_S)
    assert select.select([conn._sock], [], [], sup.TIMEOUT_S)[0]


def connect_once_it_ended(setup: Setup, receiver: sup.Receiver, before: str):
    """Connect, then hold back until the receiver's EOF has been sent and has
    arrived: before the first write (``before="writing"``) or before the end of
    the stream."""
    def connect(target, ca_file):
        conn = setup.connect(target, ca_file)
        if before == "writing":
            arrived(conn, receiver)
            return conn
        finish = conn.finish

        def finish_once_it_ended():
            arrived(conn, receiver)
            finish()

        conn.finish = finish_once_it_ended
        return conn
    return connect


EOF_BEFORE_OURS = pytest.mark.parametrize("end_after, before", [(0, "writing"), (1, "finishing")])


def eof_before_ours(setup: Setup, tmp_path: Path, end_after: int, before: str):
    """The run against a receiver whose EOF came before ours: it confirms nothing.
    Returns the data file and that receiver."""
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = setup.receiver(stop_after=3, stall_s=1.0, rcvbuf=SMALL_RCVBUF, end_after=end_after)
    code, out, err = setup.send(first.port, data,
                                connect_once_it_ended(setup, first, before))
    first.finish()
    assert first.ended.is_set()
    assert code == 1 and out == "", err
    if setup.path == "close-only" and before == "writing":
        assert first.messages == [] and "written, unconfirmed" not in err   # nothing went out
    else:
        assert f"sent 0 records to {setup.scheme}://{LB}:{first.port}; " \
               f"written, unconfirmed: {FEW}" in err
    assert offset_of(tmp_path, data) == 0                       # the cursor did not move
    if setup.path == "close-only":
        assert "ended its side of the stream before ours" in err
    return data, first


@EOF_BEFORE_OURS
def test_a_receiver_eof_that_came_before_ours_confirms_nothing(setup, tmp_path, end_after,
                                                               before):
    eof_before_ours(setup, tmp_path, end_after, before)      # runs unmarked on every Python


@EOF_BEFORE_OURS
def test_a_receiver_eof_that_came_before_ours_leaves_a_re_run_that_sends_all_again(
        setup, tmp_path, end_after, before):
    data, first = eof_before_ours(setup, tmp_path, end_after, before)
    second = setup.receiver(port=first.port, hold_s=sup.CALM_S)   # healthy: holds its close
    code, out, err = setup.send(first.port, data)
    second.finish()
    assert code == 0, err
    assert bodies(second) == ALL[:FEW]                          # the re-run sends all again
    assert out.startswith(f"sent {FEW} records")
    assert offset_of(tmp_path, data) == line_end(FEW)


# ------------------------------------------------------------------ the receiver is healthy

def test_a_receiver_that_reads_everything_and_closes_cleanly_confirms_the_whole_run(
        request, setup, tmp_path):
    if setup.scheme == "tls" and setup.path == "close-only":
        # this receiver closes without a close_notify of its own (syslog_support.Receiver)
        request.applymarker(sup.OLD_OPENSSL_END)
    data = records_file(tmp_path)
    server = setup.receiver()
    code, out, err = setup.send(server.port, data)
    server.finish()
    assert code == 0, err
    assert bodies(server) == ALL and server.problems == [] and server.partial == 0
    assert out == (f"sent {RECORDS} records to {setup.scheme}://{LB}:{server.port}; "
                   "written, unconfirmed: 0\n")
    assert offset_of(tmp_path, data) == line_end(RECORDS)
    again = setup.receiver(port=server.port)
    code, out, _ = setup.send(server.port, data)
    again.finish()
    assert code == 0 and out.startswith("sent 0 records") and again.messages == []


def test_a_receiver_that_stalls_then_reads_on_confirms_the_whole_run(request, setup, tmp_path):
    if setup.scheme == "tls" and setup.path == "close-only":
        # this receiver closes without a close_notify of its own (syslog_support.Receiver)
        request.applymarker(sup.OLD_OPENSSL_END)
    data = records_file(tmp_path)
    server = setup.receiver(stop_after=3, stall_s=0.5, then="resume", rcvbuf=SMALL_RCVBUF)
    code, out, err = setup.send(server.port, data)
    server.finish()
    assert code == 0, err
    assert bodies(server) == ALL and not server.was_reset
    assert out.startswith(f"sent {RECORDS} records")
    assert offset_of(tmp_path, data) == line_end(RECORDS)


# ------------------------------------------------------------------ the checkpoint itself

def test_the_send_queue_is_read_from_the_tcp_socket_under_tls_too(scheme, tmp_path):
    if not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    setup = Setup(scheme, "kernel", tmp_path)
    server = setup.receiver()
    target = ss.parse_target(f"{scheme}://{LB}:{server.port}")
    conn = st.connect(target, setup.ca_file)
    try:
        conn.sendall(b"5 <14>1")
        assert conn.checkpoint() is True
    finally:
        conn.close()
    server.finish()


def test_after_the_receivers_eof_the_send_queue_must_still_drain(scheme, tmp_path):
    """The receiver's EOF arrives early and its TCP holds unread bytes: where the
    send queue can be read, ``finish`` waits for it to drain and fails when the
    receiver resets, rather than counting the early EOF as the clean close."""
    if not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    setup = Setup(scheme, "kernel", tmp_path)
    server = setup.receiver(stop_after=1, stall_s=1.0, rcvbuf=SMALL_RCVBUF, end_after=0)
    target = ss.parse_target(f"{scheme}://{LB}:{server.port}")
    conn = st.connect(target, setup.ca_file)
    try:
        for line in ALL[:FEW]:
            message = b"<14>1 - - alr - - - " + line
            conn.sendall(b"%d %s" % (len(message), message))
        assert server.ended.wait(sup.TIMEOUT_S)
        assert st.kernel_unacked(conn._sock) > 0                # bytes the receiver never took
        with pytest.raises(OSError):
            conn.finish()
    finally:
        conn.close()
    server.finish()
    assert server.was_reset


def test_a_connection_that_cannot_read_its_send_queue_confirms_nothing_mid_run(tmp_path):
    setup = Setup("tcp", "close-only", tmp_path)
    server = setup.receiver()
    target = ss.parse_target(f"tcp://{LB}:{server.port}")
    conn = setup.connect(target, None)
    try:
        assert conn.checkpoint() is False
    finally:
        conn.close()
    server.finish()


def test_batches_are_at_most_256_frames_or_one_mebibyte():
    assert ss.BATCH_FRAMES == 256 and ss.BATCH_BYTES == 1 << 20


# ------------------------------------------------------------------ the receiver sends data

SENT_DATA = "the receiver sent data"
NOT_CLEAN = "did not close the connection cleanly"
CALM_S = sup.CALM_S         # how long a healthy receiver holds its close (syslog_support)
BULK = (20, 65536)          # 1.25 MiB of data: more than sixteen reads of 64 KiB each
# Linux's TCP grows the receiver's send buffer until BULK, unread by the sender, is all
# taken; macOS's does not (the receiver's send timed out there). On macOS the receiver
# sets a send buffer this large, so its send finishes and its end comes first, as on Linux.
DARWIN_BULK_SNDBUF = 4 << 20


def sent_of(err: str) -> int:
    found = re.search(r"sent (\d+) records", err)
    if found is None:                                   # nothing was written at all
        assert "written, unconfirmed" not in err, err
        return 0
    return int(found.group(1))


def check_failed_run_then_rerun(setup: Setup, tmp_path: Path, data: Path, first: sup.Receiver,
                                count: int, code: int, out: str, err: str,
                                why: str = SENT_DATA) -> None:
    """A failed run: the records it reports as sent are the ones behind the cursor, and a
    re-run delivers the rest, so nothing is lost."""
    assert code == 1 and out == "", err
    sent = sent_of(err)
    assert offset_of(tmp_path, data) == line_end(sent)
    if setup.path == "close-only":
        assert sent == 0 and why in err
    second = setup.receiver(port=first.port, hold_s=CALM_S)
    code, out, err = setup.send(first.port, data)
    second.finish()
    assert code == 0, err
    assert bodies(second) == ALL[sent:count]
    assert [r for r in ALL[:count] if r not in set(bodies(first) + bodies(second))] == []
    assert offset_of(tmp_path, data) == line_end(count)


NOTIFY_FIN = "close_notify+fin"
SENDS_THEN_ENDS = {         # case: (scheme it applies to, or None for both; records; receiver)
    "32-tls-records-then-close-notify-and-fin": ("tls", FEW,
                                                 {"say": (32, 1), "end_how": NOTIFY_FIN}),
    "48-tls-records-then-close-notify-and-fin": ("tls", RECORDS,
                                                 {"say": (48, 1), "end_how": NOTIFY_FIN}),
    "over-a-mebibyte-then-fin": ("tcp", FEW, {"say": BULK, "end_how": "fin"}),
    "one-byte-then-fin": (None, FEW, {"say": (1, 1), "end_how": "fin"}),
}


@pytest.mark.parametrize("case", sorted(SENDS_THEN_ENDS))
def test_a_receiver_that_sends_data_then_ends_first_confirms_nothing(setup, tmp_path, case):
    """The receiver sends data and ends its side at once; the sender is held until it
    has, before its first write. Where only the close can confirm, the first byte
    fails the run; elsewhere the drain decides, as before."""
    scheme, count, how = SENDS_THEN_ENDS[case]
    if scheme not in (None, setup.scheme):
        pytest.skip(f"a {scheme} case")
    if how["say"] == BULK and os.name == "nt":
        pytest.skip("Windows TCP does not hold 1.25 MiB unread: the receiver's send cannot "
                    "finish, so its end cannot come first, while the sender waits for that end "
                    "before it reads (the case's mechanism)")
    if how["say"] == BULK and sys.platform == "darwin":
        how = {**how, "sndbuf": DARWIN_BULK_SNDBUF}
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:count]))
    first = setup.receiver(stop_after=3, stall_s=1.0, rcvbuf=SMALL_RCVBUF, end_after=0, **how)
    code, out, err = setup.send(first.port, data,
                                connect_once_it_ended(setup, first, "writing"))
    first.finish()
    assert first.ended.is_set()
    if setup.path == "close-only":
        assert first.messages == []                              # it failed before writing
    check_failed_run_then_rerun(setup, tmp_path, data, first, count, code, out, err)


@pytest.mark.parametrize("say", [(1, 1), (32, 1)])
def test_a_receiver_that_sends_data_and_keeps_its_side_open_confirms_nothing(
        setup, tmp_path, say):
    """No end of stream at all: the receiver sends data, reads every frame and closes
    after the sender's EOF. Where only the close can confirm, the data alone fails
    the run. Where the send queue can be read, nothing changes: over TCP the data is
    read and discarded and the run is confirmed; under TLS, data still unread when
    the sender's close_notify goes out fails the close."""
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = setup.receiver(end_after=0, say=say, end_how="none")
    code, out, err = setup.send(first.port, data,
                                connect_once_it_ended(setup, first, "writing"))
    first.finish()
    if setup.path == "kernel" and setup.scheme == "tcp":
        assert code == 0, err
        assert bodies(first) == ALL[:FEW] and offset_of(tmp_path, data) == line_end(FEW)
        return
    if setup.path == "close-only":
        assert first.messages == []                              # it failed before writing
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err)


def connect_ending_after_the_last_look(setup: Setup, receiver: sup.Receiver,
                                       go: threading.Event):
    """Let the receiver end only after the sender's last look before its own end, and
    hold the sender until what the receiver sent is waiting on its socket."""
    def connect(target, ca_file):
        conn = setup.connect(target, ca_file)
        look, finish = conn._refuse_an_early_end, conn.finish
        finishing = threading.Event()

        def look_then_let_it_end():
            look()
            if finishing.is_set():
                go.set()
                arrived(conn, receiver)

        def finish_and_mark():
            finishing.set()
            finish()

        conn._refuse_an_early_end = look_then_let_it_end
        conn.finish = finish_and_mark
        return conn
    return connect


SENDS_AFTER_THE_LOOK = {    # case: (scheme it applies to, or None for both; receiver)
    "one-byte-then-fin": (None, {"say": (1, 1), "end_how": "fin"}),
    "one-byte-only": (None, {"say": (1, 1), "end_how": "none"}),
    "one-byte-then-close-notify-and-fin": ("tls", {"say": (1, 1), "end_how": NOTIFY_FIN}),
}


@pytest.mark.parametrize("case", sorted(SENDS_AFTER_THE_LOOK))
def test_data_that_arrives_while_the_stream_is_ended_confirms_nothing(setup, tmp_path, case):
    """The receiver reads every frame, then sends data after the sender's last look:
    the sender meets it while it ends the stream (in the close_notify exchange under
    TLS, or while it waits for the receiver's close)."""
    scheme, how = SENDS_AFTER_THE_LOOK[case]
    if scheme not in (None, setup.scheme):
        pytest.skip(f"a {scheme} case")
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    go = threading.Event()
    first = setup.receiver(end_after=FEW, end_when=go, **how)
    code, out, err = setup.send(first.port, data,
                                connect_ending_after_the_last_look(setup, first, go))
    first.finish()
    assert first.ended.is_set() and bodies(first) == ALL[:FEW]
    if setup.path == "kernel" and setup.scheme == "tcp":
        assert code == 0, err                                     # read, discarded, drained
        assert offset_of(tmp_path, data) == line_end(FEW)
        return
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err)


UNPROVABLE = "cannot be told from a reset"
ENDS_AT_THE_CLOSE = {       # case: (paths it applies to, receiver's end, run confirmed, or why not)
    "fin-before-the-last-look": (("close-only",), "fin", "ended its side of the stream before ours"),
    "fin-in-the-exchange": (("kernel", "close-only"), "fin", None),
    "fin-in-the-exchange-no-tcp-state": (("close-only",), "fin", None),
    "fin-in-the-exchange-reason-unknown": (("close-only",), "fin", UNPROVABLE),
    "reset-in-the-exchange": (("close-only",), "reset", NOT_CLEAN),
}


@pytest.mark.parametrize("case", sorted(ENDS_AT_THE_CLOSE))
@pytest.mark.parametrize("path", ["kernel", "close-only"])
def test_an_end_met_while_close_notify_is_sent_is_judged_as_an_answer(
        monkeypatch, tmp_path, path, case):
    """The receiver reads every frame, then ends its TCP side with no close_notify.
    The sender's last look before its own end is the ordering evidence: an end
    already there fails the run. One that arrives after that look, and that the
    sender meets while its close_notify goes out, is judged like one met after
    ours: an orderly end (shown by the TCP state, or by OpenSSL's record that its
    read returned 0 bytes) confirms the run; one that cannot be told from a reset,
    or a reset, fails it. Where the send queue can be read, the drain decides."""
    paths, end_how, why = ENDS_AT_THE_CLOSE[case]
    if path not in paths:
        pytest.skip(f"a {' or '.join(paths)} case")
    if path == "kernel" and not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    if why is None and ssl.OPENSSL_VERSION_INFO < (3,):
        pytest.skip("only OpenSSL 3.0 or newer records that its read returned 0 bytes")
    setup = Setup("tls", path, tmp_path)
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    go = threading.Event()
    met = []

    def connect(target, ca_file):
        if case == "fin-before-the-last-look":
            conn = connect_once_it_ended(setup, first, "finishing")(target, ca_file)
        else:
            conn = connect_ending_after_the_last_look(setup, first, go)(target, ca_file)
        close_notify = conn._close_notify

        def close_notify_and_note(*args):
            met.append(close_notify(*args))
            return met[-1]

        conn._close_notify = close_notify_and_note
        return conn

    if case == "fin-before-the-last-look":
        first = setup.receiver(end_after=FEW, end_how=end_how)
    else:
        first = setup.receiver(end_after=FEW, end_when=go, end_how=end_how)
    with monkeypatch.context() as patch:
        if case.endswith("-no-tcp-state"):
            patch.delattr(socket, "TCP_INFO", raising=False)  # the branch where there is none
        if case.endswith("-reason-unknown"):
            patch.setattr(st, "_READ_ZERO", "a reason OpenSSL never gives")
        code, out, err = setup.send(first.port, data, connect)
    first.finish()
    assert first.ended.is_set() and bodies(first) == ALL[:FEW]
    if why is None:
        assert met == [True]                            # met while close_notify was sent
        assert code == 0, err
        assert out == f"sent {FEW} records to tls://{LB}:{first.port}; written, unconfirmed: 0\n"
        assert offset_of(tmp_path, data) == line_end(FEW)
        return
    if case == "fin-before-the-last-look":
        assert met == []                                # failed at the look, before close_notify
    if end_how == "reset":
        assert first.was_reset
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err, why=why)


def test_data_that_arrives_between_batches_is_found_before_the_next_one(setup, tmp_path):
    """The receiver reads the first batch, then sends one byte and keeps reading; the
    sender is held before the next batch's first write until that byte is waiting.
    Where only the close can confirm, the look before that batch finds it and the run
    stops there, before the batch is written."""
    data = records_file(tmp_path)
    first = setup.receiver(end_after=ss.BATCH_FRAMES, say=(1, 1), end_how="none")

    def connect(target, ca_file):
        conn = setup.connect(target, ca_file)
        sendall, written = conn.sendall, []

        def sendall_held_before_the_next_batch(frame_bytes):
            if len(written) == ss.BATCH_FRAMES:
                arrived(conn, first)
            written.append(len(frame_bytes))
            sendall(frame_bytes)

        conn.sendall = sendall_held_before_the_next_batch
        return conn

    code, out, err = setup.send(first.port, data, connect)
    first.finish()
    assert first.ended.is_set()
    if setup.path == "kernel" and setup.scheme == "tcp":
        assert code == 0, err                                     # read, discarded, drained
        assert bodies(first) == ALL and offset_of(tmp_path, data) == line_end(RECORDS)
        return
    if setup.path == "close-only":
        assert len(first.messages) == ss.BATCH_FRAMES             # the next batch was not written
        assert f"connection to {setup.scheme}://{LB}:{first.port} lost" in err
    check_failed_run_then_rerun(setup, tmp_path, data, first, RECORDS, code, out, err)


def test_data_sent_in_answer_to_our_end_confirms_nothing(setup, tmp_path):
    """The receiver reads every frame and the sender's EOF, then sends data and closes."""
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = setup.receiver(answer=b"x")
    code, out, err = setup.send(first.port, data)
    first.finish()
    assert bodies(first) == ALL[:FEW]
    if setup.path == "kernel":
        assert code == 0, err                                     # read, discarded, drained
        assert offset_of(tmp_path, data) == line_end(FEW)
        return
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err)


@pytest.mark.parametrize("notify_back", [False, True], ids=["close", "close-notify-then-close"])
@pytest.mark.parametrize("tickets", [2, 4, 8])
@pytest.mark.parametrize("path", ["kernel", "close-only"])
def test_tls_session_tickets_alone_are_not_data_and_a_clean_close_confirms(
        tmp_path, path, tickets, notify_back):
    """A TLS 1.3 receiver sends only its session tickets, reads every frame and closes
    after the sender's end, with or without its own close_notify first: confirmed."""
    if path == "kernel" and not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    setup = Setup("tls", path, tmp_path)
    setup.server_tls.num_tickets = tickets
    data = records_file(tmp_path)
    server = setup.receiver(hold_s=CALM_S, notify_back=notify_back)
    code, out, err = setup.send(server.port, data)
    server.finish()
    assert code == 0, err
    assert bodies(server) == ALL
    assert out == f"sent {RECORDS} records to tls://{LB}:{server.port}; written, unconfirmed: 0\n"
    assert offset_of(tmp_path, data) == line_end(RECORDS)


# ------------------------------------------------------------------ the receiver resets after our end


@pytest.mark.parametrize("tickets", [0, 8])
@pytest.mark.parametrize("hold_s", [0.0, CALM_S], ids=["at-once", "while-the-sender-waits"])
def test_a_reset_in_answer_to_our_end_confirms_nothing(setup, tmp_path, hold_s, tickets):
    """The receiver reads every frame and the sender's end, then resets the connection
    instead of closing it, at once or once the sender is waiting for its close. A reset
    is never a clean close, on every Python: the run fails and a re-run sends again."""
    if tickets and setup.scheme != "tls":
        pytest.skip("a tls case")
    if tickets:
        setup.server_tls.num_tickets = tickets
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = setup.receiver(hold_s=hold_s, reset_back=True)
    code, out, err = setup.send(first.port, data)
    first.finish()
    assert first.was_reset and bodies(first) == ALL[:FEW]
    assert NOT_CLEAN in err
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err,
                                why=NOT_CLEAN)


def reset_in_the_exchange(monkeypatch, tmp_path, unwrap, shutdown=None):
    """A close-only TLS run whose close_notify exchange meets what ``unwrap`` raises
    (and, with ``shutdown``, whose half-close of the TCP socket raises what it does),
    on this run's connection only. Returns the run's check, as the other tests do.

    The exchange meets that only once the receiver has recorded every frame: the
    sender's socket is then closed with the receiver's session tickets unread, so
    its TCP may reset the connection, and a reset can drop what the receiver had
    not read yet. The receiver's own record decides, not a pause."""
    setup = Setup("tls", "close-only", tmp_path)
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = setup.receiver(hold_s=CALM_S)
    ours = []
    real_unwrap, real_shutdown = ssl.SSLSocket.unwrap, socket.socket.shutdown

    def connect(target, ca_file):
        conn = setup.connect(target, ca_file)
        ours.append(conn._sock)
        return conn

    def unwrap_ours(sock):
        if not any(sock is s for s in ours):
            return real_unwrap(sock)
        first.has_read(FEW)         # bounded; the check below says if it fell short
        return unwrap()

    def shutdown_ours(sock, how):
        if shutdown is not None and any(sock is s for s in ours):
            return shutdown()
        return real_shutdown(sock, how)

    with monkeypatch.context() as patch:
        patch.setattr(ssl.SSLSocket, "unwrap", unwrap_ours)
        patch.setattr(socket.socket, "shutdown", shutdown_ours)
        code, out, err = setup.send(first.port, data, connect)
    first.finish()
    assert len(ours) == 1 and bodies(first) == ALL[:FEW]
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err,
                                why=NOT_CLEAN)


def _reset() -> None:
    raise ConnectionResetError(errno.ECONNRESET, os.strerror(errno.ECONNRESET))


def test_a_reset_raised_by_the_close_notify_exchange_fails_the_run(monkeypatch, tmp_path):
    """The reset arrives while our close_notify goes out: ``unwrap`` raises
    ConnectionResetError. That is never taken for the receiver's end, even though
    the half-close that would follow still succeeds here: the run fails."""
    reset_in_the_exchange(monkeypatch, tmp_path, _reset)


def test_a_reset_found_by_the_half_close_after_the_exchange_fails_the_run(
        monkeypatch, tmp_path):
    """The exchange meets the receiver's close_notify, so no read follows ours; the
    reset behind it is found only when the TCP write side is shut (ENOTCONN). That
    error fails the run: nothing later would find the reset."""
    def close_notify():
        raise ssl.SSLZeroReturnError(ssl.SSL_ERROR_ZERO_RETURN, "TLS/SSL connection has been closed")

    def not_connected():
        raise OSError(errno.ENOTCONN, os.strerror(errno.ENOTCONN))

    reset_in_the_exchange(monkeypatch, tmp_path, close_notify, not_connected)


def test_the_exchange_meets_its_reset_only_once_a_slow_receiver_has_every_frame(
        monkeypatch, tmp_path):
    """A receiver that starts reading only when the sender's close_notify exchange
    begins: the reset the exchange meets still comes after the receiver has recorded
    every frame, so the run's check never depends on which thread is scheduled first."""
    go = threading.Event()
    receivers: list[sup.Receiver] = []
    read, close_notify = sup.Receiver._read, st.Connection._close_notify

    def read_once_the_exchange_begins(self, conn):
        receivers.append(self)
        go.wait(sup.TIMEOUT_S)
        return read(self, conn)

    def begin_the_exchange(self, *args):
        go.set()
        return close_notify(self, *args)

    recorded = []

    def reset_noting_what_was_read():
        recorded.append(len(receivers[0].messages))
        _reset()

    monkeypatch.setattr(sup.Receiver, "_read", read_once_the_exchange_begins)
    monkeypatch.setattr(st.Connection, "_close_notify", begin_the_exchange)
    reset_in_the_exchange(monkeypatch, tmp_path, reset_noting_what_was_read)
    assert recorded == [FEW]


PROMPT_RUNS = 100


@contextlib.contextmanager
def receiver_process(tmp_path: Path, end: str, connections: int):
    """Run ``syslog_prompt_receiver.py`` as a process of its own (its own process
    group, stdin closed, bounded); yields its port and the path of its log. It is
    killed, if still running, and reaped on the way out; if this process dies
    first (a signal it cannot handle), the receiver exits by itself."""
    (cert,) = sorted(tmp_path.glob("server-*.crt.pem"))
    key = cert.with_name(cert.name.replace(".crt.pem", ".key.pem"))
    port_file, log_file = tmp_path / "receiver.port", tmp_path / "receiver.log"
    with open(tmp_path / "receiver.err", "wb") as errors:
        proc = subprocess.Popen(
            prompt_receiver.command(LB, str(port_file), str(log_file), end, connections,
                                    os.getpid(), str(cert), str(key)),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
            start_new_session=True)
    try:
        deadline = time.monotonic() + sup.TIMEOUT_S
        while not port_file.exists():
            assert proc.poll() is None, (tmp_path / "receiver.err").read_text()
            assert time.monotonic() < deadline, "the receiver process did not listen in time"
            time.sleep(0.01)
        yield int(port_file.read_text()), log_file
        assert proc.wait(sup.TIMEOUT_S) == 0, (tmp_path / "receiver.err").read_text()
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(sup.TIMEOUT_S)


@pytest.mark.skipif(not hasattr(os, "killpg"),
                    reason="the receiver process is stopped through its process group")
@pytest.mark.parametrize("tcp_state", [True, False], ids=["tcp-state", "no-tcp-state"])
@pytest.mark.parametrize("end", [pytest.param("fin", marks=sup.OLD_OPENSSL_END), "reset"])
def test_a_prompt_receiver_in_a_process_of_its_own_confirms_one_record_runs(
        monkeypatch, tmp_path, end, tcp_state, capsys):
    """A TLS receiver in another process reads to the end of the sender's stream, then
    at once closes with a FIN and no close_notify of its own: its end often reaches the
    sender while the sender's close_notify exchange is still under way. The sender's
    last look found no end, so this one answers ours, and the run is confirmed: at
    least 99 runs in 100 must be. A reset in its place never confirms: every run
    fails, and its cursor stays."""
    setup = Setup("tls", "close-only", tmp_path)
    files = []
    for n in range(PROMPT_RUNS):
        files.append(tmp_path / f"r{n}.jsonl")
        files[-1].write_bytes(ALL[n] + b"\n")
    with monkeypatch.context() as patch:
        if not tcp_state:
            patch.delattr(socket, "TCP_INFO", raising=False)  # the branch where there is none
        with receiver_process(tmp_path, end, PROMPT_RUNS) as (port, log_file):
            runs = [setup.send(port, data) for data in files]
    served = log_file.read_text().splitlines()
    assert len(served) == PROMPT_RUNS and all(line.startswith("read ") for line in served)
    confirmed = [n for n, (code, _, _) in enumerate(runs) if code == 0]
    with capsys.disabled():
        print(f"\na prompt receiver in its own process ({end}, "
              f"{'tcp-state' if tcp_state else 'no-tcp-state'}): "
              f"{len(confirmed)} of {PROMPT_RUNS} one-record runs confirmed")
    for n, (code, out, err) in enumerate(runs):
        if code == 0:
            assert out == f"sent 1 records to tls://{LB}:{port}; written, unconfirmed: 0\n"
            assert offset_of(tmp_path, files[n]) == len(ALL[n]) + 1
        else:
            assert code == 1 and out == "" and NOT_CLEAN in err, err
            assert offset_of(tmp_path, files[n]) == 0                # a re-run sends it again
    if end == "fin":
        failed = [runs[n][2] for n in range(PROMPT_RUNS) if n not in confirmed]
        assert len(confirmed) >= PROMPT_RUNS - 1, failed
    else:
        assert confirmed == []


def _running(marker: str) -> list[str]:
    """The pids of the processes whose command line holds ``marker`` (unique to one test)."""
    found = subprocess.run(["pgrep", "-f", marker], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", timeout=sup.TIMEOUT_S, check=False)
    assert found.returncode in (0, 1), found.stderr
    return found.stdout.split()


@pytest.mark.skipif(not hasattr(os, "killpg") or not shutil.which("pgrep"),
                    reason="needs process groups and pgrep")
def test_the_prompt_receiver_does_not_outlive_its_parent(tmp_path):
    """The receiver's parent dies by SIGKILL, so no ``finally`` of its own can stop the
    receiver: the receiver exits by itself, well inside its accept timeout, without
    waiting for it (its log never records an accept that timed out)."""
    run = tmp_path / f"parent-death-{os.getpid()}-{time.monotonic_ns()}"
    run.mkdir()
    marker = str(run)
    pid_file, port_file, log_file = run / "receiver.pid", run / "receiver.port", run / "log"
    helper = subprocess.Popen(
        [sys.executable, "-I", prompt_receiver.__file__, "--as-parent", str(pid_file), LB,
         str(port_file), str(log_file), "fin", "1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    receiver = None
    try:
        deadline = time.monotonic() + sup.TIMEOUT_S
        while not (pid_file.exists() and port_file.exists()):
            assert helper.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        receiver = pid_file.read_text()
        assert receiver in _running(marker)                 # listening, the helper alive
        os.kill(helper.pid, signal.SIGKILL)
        helper.wait(sup.TIMEOUT_S)
        killed = time.monotonic()
        while receiver in _running(marker) and time.monotonic() - killed < 2.0:
            time.sleep(0.02)
        gone_after = time.monotonic() - killed
        assert receiver not in _running(marker), f"alive {gone_after:.2f} s after its parent"
        assert gone_after < prompt_receiver.ACCEPT_TIMEOUT_S
        assert not log_file.exists() or "accept" not in log_file.read_text()
    finally:
        if helper.poll() is None:
            os.killpg(helper.pid, signal.SIGKILL)
            helper.wait(sup.TIMEOUT_S)
        if receiver is not None and receiver in _running(marker):
            os.killpg(int(receiver), signal.SIGKILL)        # its own group, from the helper


def test_the_prompt_receiver_accepts_for_at_most_three_seconds():
    assert prompt_receiver.ACCEPT_TIMEOUT_S <= 3.0


def _frames(raw: bytes) -> list[bytes]:
    found = []
    while raw:
        head, _, rest = raw.partition(b" ")
        size = int(head)
        found.append(rest[:size].split(b" ", 7)[7])
        raw = rest[size:]
    return found


@pytest.mark.skipif(not hasattr(socket, "TCP_CORK"),
                    reason="the receiver holds its tickets back with TCP_CORK")
@pytest.mark.parametrize("tickets", [2, 8])
def test_session_tickets_that_arrive_with_the_receivers_fin_after_our_end_confirm(
        tmp_path, tickets):
    """The receiver finishes its handshake only once the sender has sent close_notify,
    so its session tickets arrive after that, in one segment with its FIN (no
    close_notify of its own). The TLS layer meets that end of stream itself, behind
    the tickets; it is orderly, not a reset, so the clean close confirms the run."""
    setup = Setup("tls", "close-only", tmp_path)
    setup.server_tls.num_tickets = tickets
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    listener = socket.socket()
    listener.settimeout(sup.TIMEOUT_S)
    listener.bind((LB, 0))
    listener.listen(1)
    go, received = threading.Event(), []

    def serve():
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        conn.setblocking(False)
        tls = setup.server_tls.wrap_socket(conn, server_side=True,
                                           do_handshake_on_connect=False)
        with tls:
            assert select.select([tls], [], [], sup.TIMEOUT_S)[0]      # the client's hello
            # Corked while the first flight is written, so the handshake cannot finish in
            # this call (the client's Finished cannot be in yet) and no ticket leaves early.
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 1)
            with pytest.raises(ssl.SSLWantReadError):
                tls.do_handshake()                  # writes the first flight only
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 0)     # the flight goes out
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 1)
            go.wait(sup.TIMEOUT_S)
            tls.settimeout(sup.TIMEOUT_S)
            tls.do_handshake()                      # its tickets, held back by the cork
            raw = b""
            while True:
                chunk = tls.recv(65536)
                if not chunk:
                    break
                raw += chunk
            received.append(raw)
            socket.socket.shutdown(tls, socket.SHUT_WR)     # the FIN goes with the tickets

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def connect(target, ca_file):
        conn = setup.connect(target, ca_file)
        close_notify = conn._close_notify

        def close_notify_then_let_it_finish(*args):
            met = close_notify(*args)
            go.set()
            return met

        conn._close_notify = close_notify_then_let_it_finish
        return conn

    try:
        port = listener.getsockname()[1]
        code, out, err = setup.send(port, data, connect)
    finally:
        go.set()
        thread.join(sup.TIMEOUT_S * 2)
        listener.close()
    assert not thread.is_alive()
    assert code == 0, err
    assert received and _frames(received[0]) == ALL[:FEW]
    assert out == f"sent {FEW} records to tls://{LB}:{port}; written, unconfirmed: 0\n"
    assert offset_of(tmp_path, data) == line_end(FEW)


# ------------------------------------------------------------------ the receiver's end behind its tickets

_TCP_INFO = getattr(socket, "TCP_INFO", None)   # kept here: a test may hide it from the module
_NOT_ENDED = frozenset({1, 4, 5})               # Linux TCP states ESTABLISHED, FIN_WAIT1, FIN_WAIT2
LATE_END = pytest.mark.skipif(
    not sys.platform.startswith("linux") or _TCP_INFO is None or not hasattr(socket, "TCP_CORK"),
    reason="the receiver holds its tickets back with TCP_CORK, and the test reads the "
           "sender's TCP state to know when the receiver's end is in")


def _until_the_end_is_in(sock: socket.socket) -> None:
    """Wait, bounded, until the receiver's end (a reset or a FIN) has reached ``sock``.

    Reads the TCP state only, which consumes nothing: a reset's pending error is
    left for the sender to find.
    """
    deadline = time.monotonic() + sup.TIMEOUT_S
    while socket.socket.getsockopt(sock, socket.IPPROTO_TCP, _TCP_INFO, 1)[0] in _NOT_ENDED:
        assert time.monotonic() < deadline, "the receiver's end did not reach the sender"
        time.sleep(0.002)


class LateTickets:
    """A TLS receiver that finishes its handshake only once the sender has sent
    close_notify, reads every frame and the sender's end, then sends its session
    tickets and keeps its side open until ``end`` says how to end it: ``"fin"`` (a
    TCP half-close, no close_notify) or ``"reset"`` (a zero linger)."""

    def __init__(self, setup: Setup) -> None:
        self.setup = setup
        self.go, self.told, self.done = threading.Event(), threading.Event(), threading.Event()
        self.how = ""
        self.received: list[bytes] = []
        self.listener = socket.socket()
        self.listener.settimeout(sup.TIMEOUT_S)
        self.listener.bind((LB, 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            conn, _ = self.listener.accept()
        except OSError:
            self.done.set()
            return
        conn.setblocking(False)
        tls = self.setup.server_tls.wrap_socket(conn, server_side=True,
                                                do_handshake_on_connect=False)
        try:
            assert select.select([tls], [], [], sup.TIMEOUT_S)[0]      # the client's hello
            # Corked while the first flight is written, so the handshake cannot finish in
            # this call (the client's Finished cannot be in yet) and no ticket leaves early.
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 1)
            with pytest.raises(ssl.SSLWantReadError):
                tls.do_handshake()                  # writes the first flight only
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 0)     # the flight goes out
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 1)
            self.go.wait(sup.TIMEOUT_S)
            tls.settimeout(sup.TIMEOUT_S)
            tls.do_handshake()                      # its tickets, held back by the cork
            raw = b""
            while True:
                chunk = tls.recv(65536)
                if not chunk:
                    break
                raw += chunk
            self.received.append(raw)
            tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_CORK, 0)     # the tickets go out
            self.told.wait(sup.TIMEOUT_S)
            if self.how == "reset":
                tls.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            elif self.how == "fin":
                socket.socket.shutdown(tls, socket.SHUT_WR)
        finally:
            tls.close()
            self.done.set()

    def end(self, how: str, sender: socket.socket) -> None:
        """End the receiver's side now, and return once that end has reached ``sender``."""
        self.how = how
        self.told.set()
        assert self.done.wait(sup.TIMEOUT_S)
        _until_the_end_is_in(sender)

    def connect(self, target, ca_file):
        conn = self.setup.connect(target, ca_file)
        close_notify = conn._close_notify

        def close_notify_then_let_it_finish(*args):
            met = close_notify(*args)
            self.go.set()
            return met

        conn._close_notify = close_notify_then_let_it_finish
        return conn

    def bodies(self) -> list[bytes]:
        return _frames(self.received[0]) if self.received else []

    def finish(self) -> None:
        self.go.set()
        self.told.set()
        self.thread.join(sup.TIMEOUT_S * 2)
        self.listener.close()
        assert not self.thread.is_alive()


def end_at_the_fin_check(monkeypatch, receiver: LateTickets, how: str, when: str) -> list:
    """Make the receiver end its side at a chosen point of the sender's wait for its
    close: ``"before"`` the sender's first check of the TCP socket for the receiver's
    end (``_fin_is_in``), when the tickets are already waiting, or ``"after"`` that
    check, before TLS reads the tickets and meets the end behind them."""
    real = st._fin_is_in
    calls = []

    def fin_is_in(sock):
        calls.append(when)
        if len(calls) > 1:
            return real(sock)
        if when == "before":
            receiver.end(how, sock)
            return real(sock)
        found = real(sock)
        receiver.end(how, sock)
        return found

    monkeypatch.setattr(st, "_fin_is_in", fin_is_in)
    return calls


@LATE_END
@pytest.mark.parametrize("tcp_state", [True, False], ids=["tcp-state", "no-tcp-state"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("path", ["kernel", "close-only"])
def test_a_reset_behind_session_tickets_after_our_end_confirms_nothing(
        monkeypatch, tmp_path, path, when, tcp_state):
    """The receiver's tickets are waiting at the sender when it resets the connection:
    just before the sender reads the TCP socket for the receiver's end, or just after,
    before TLS reads the tickets and meets the reset behind them. Some Python versions
    report that reset at the TLS layer as an end of stream. It is never a clean close,
    with or without the platform's TCP state: the run fails and a re-run sends again."""
    if path == "kernel" and not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    setup = Setup("tls", path, tmp_path)
    setup.server_tls.num_tickets = 2
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = LateTickets(setup)
    with monkeypatch.context() as patch:
        if not tcp_state:
            patch.delattr(socket, "TCP_INFO", raising=False)  # the branch where there is none
        calls = end_at_the_fin_check(patch, first, "reset", when)
        try:
            code, out, err = setup.send(first.port, data, first.connect)
        finally:
            first.finish()
    assert calls and first.how == "reset"
    assert first.bodies() == ALL[:FEW]
    assert NOT_CLEAN in err
    check_failed_run_then_rerun(setup, tmp_path, data, first, FEW, code, out, err,
                                why=NOT_CLEAN)


@LATE_END
@pytest.mark.parametrize("tcp_state", [True, False], ids=["tcp-state", "no-tcp-state"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("path", ["kernel", "close-only"])
def test_a_fin_behind_session_tickets_after_our_end_confirms(
        request, monkeypatch, tmp_path, path, when, tcp_state):
    """The receiver's tickets are waiting at the sender when it ends its side with a
    FIN and no close_notify, just before or just after the sender reads the TCP socket
    for the receiver's end. That end is orderly, so the run is confirmed. Without the
    platform's TCP state, OpenSSL's record that its read of the TCP socket returned 0
    bytes decides; with it, the TCP state is read again once TLS has met the end."""
    if path == "kernel" and not _kernel_acks_readable():
        pytest.skip("this platform does not report unacknowledged send-queue bytes")
    if path == "close-only" and (when == "after" or not tcp_state):
        # only OpenSSL 3's record of a read of 0 bytes shows this fin as orderly
        request.applymarker(sup.OLD_OPENSSL_END)
    setup = Setup("tls", path, tmp_path)
    setup.server_tls.num_tickets = 2
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = LateTickets(setup)
    with monkeypatch.context() as patch:
        if not tcp_state:
            patch.delattr(socket, "TCP_INFO", raising=False)  # the branch where there is none
        calls = end_at_the_fin_check(patch, first, "fin", when)
        try:
            code, out, err = setup.send(first.port, data, first.connect)
        finally:
            first.finish()
    assert calls and first.how == "fin"
    assert code == 0, err
    assert first.bodies() == ALL[:FEW]
    assert out == f"sent {FEW} records to tls://{LB}:{first.port}; written, unconfirmed: 0\n"
    assert offset_of(tmp_path, data) == line_end(FEW)
    if path == "close-only" and when == "after":
        assert len(calls) == 2              # the TCP socket is read again after TLS met the end


@LATE_END
def test_on_linux_a_fin_behind_session_tickets_is_shown_by_the_tcp_state_alone(
        monkeypatch, tmp_path):
    """Where the platform reports the TCP state (Linux), a FIN that is already in
    behind the receiver's waiting session tickets is shown orderly by that state,
    read before TLS reads the tickets. OpenSSL's record that its read returned 0
    bytes is not needed there: where only the close can confirm, the run is
    confirmed even if that record never matches (an OpenSSL older than 3.0, say)."""
    setup = Setup("tls", "close-only", tmp_path)
    setup.server_tls.num_tickets = 2
    data = tmp_path / "r.jsonl"
    data.write_bytes(b"".join(line + b"\n" for line in ALL[:FEW]))
    first = LateTickets(setup)
    with monkeypatch.context() as patch:
        patch.setattr(st, "_READ_ZERO", "a reason OpenSSL never gives")
        calls = end_at_the_fin_check(patch, first, "fin", "before")
        try:
            code, out, err = setup.send(first.port, data, first.connect)
        finally:
            first.finish()
    assert calls and first.how == "fin"
    assert code == 0, err
    assert first.bodies() == ALL[:FEW]
    assert out == f"sent {FEW} records to tls://{LB}:{first.port}; written, unconfirmed: 0\n"
    assert offset_of(tmp_path, data) == line_end(FEW)
