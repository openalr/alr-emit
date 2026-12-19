"""``alr syslog send`` over TCP: delivery, cursor and resume, against a loopback receiver."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
from pathlib import Path

import pytest
import syslog_support as sup

from alr_emit import syslog_send as ss
from alr_emit import syslog_transport as st
from alr_emit.viewer import cli

LB = sup.LOOPBACK
REMOTE = sup.DOC_ADDRESS

pytestmark = pytest.mark.filterwarnings("ignore::ResourceWarning")


def rec(n: int, pad: int = 0) -> bytes:
    doc = {"alr_schema": "alr/0.1", "alr_id": f"a{n}", "request_id": f"r{n}",
           "finished_at": f"2026-03-04T05:06:{n % 60:02d}Z", "note": "p" * pad}
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


def write(path: Path, *lines: bytes, mode: str = "wb") -> Path:
    with open(path, mode) as fh:
        fh.write(b"".join(line + b"\n" for line in lines))
    return path


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch, tmp_path):
    """Refuse any connect that is not to loopback, and keep waits short."""
    home = tmp_path / "emit-home"
    home.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    real = socket.socket.connect

    def connect(self, address):
        host = address[0]
        assert host in (LB, "::1"), f"non-loopback connect to {host}"
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(st, "CONNECT_TIMEOUT_S", 3.0)
    monkeypatch.setattr(st, "SEND_TIMEOUT_S", 3.0)


def send(argv, connect=None):
    args = cli.build_parser().parse_args(["syslog", "send", *argv])
    out, err = io.StringIO(), io.StringIO()
    try:
        code = ss.run(args, out, err, connect=connect)
    except ss.Refused as exc:
        err.write(f"alr: {exc}\n")
        code = 1
    return code, out.getvalue(), err.getvalue()


def cursor_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "emit-home" / "syslog").glob("*.json"))


def offset_of(tmp_path: Path, data: Path) -> int:
    """The cursor's offset for ``data``; 0 when nothing has been confirmed for it."""
    paths = cursor_files(tmp_path)
    if not paths:
        return 0
    (path,) = paths
    entry = json.loads(path.read_text())["files"].get(os.path.abspath(data))
    return entry["offset"] if entry else 0


def line_end(data: Path, n: int) -> int:
    return len(b"".join(line + b"\n" for line in data.read_bytes().split(b"\n")[:n]))


# ------------------------------------------------------------------ delivery

def test_delivers_every_record_as_one_octet_counted_frame(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2), rec(3))
    server = sup.Receiver()
    code, out, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    assert code == 0, err
    assert server.problems == [] and server.partial == 0
    assert server.bodies() == [rec(1), rec(2), rec(3)]
    assert "sent 3 records" in out and "clear text" not in err


@pytest.mark.parametrize("prefix, ok", [("", True), ("0", False), ("00", False)])
def test_the_test_receiver_holds_msg_len_to_a_nonzero_first_digit(prefix, ok):
    from alr_emit import syslog_frame as sf

    message = sf.build_message(rec(1))
    server = sup.Receiver()
    with socket.create_connection((LB, server.port), timeout=sup.TIMEOUT_S) as client:
        client.sendall(f"{prefix}{len(message)} ".encode() + message)
    server.finish()
    if ok:
        assert server.problems == [] and server.messages == [message]
    else:
        assert server.problems == ["bad length prefix"] and server.messages == []


def test_header_options_reach_the_receiver(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    server = sup.Receiver()
    code, _, _ = send(["--to", f"tcp://{LB}:{server.port}", "--facility", "23",
                       "--hostname", "box.example", str(data)])
    server.finish()
    assert code == 0
    assert server.messages[0].startswith(b"<190>1 2026-03-04T05:06:01Z box.example alr - alr - {")


def test_a_record_over_64_kib_arrives_whole(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1, pad=200_000), rec(2))
    server = sup.Receiver()
    code, _, _ = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    assert code == 0 and server.problems == []
    assert server.bodies() == [rec(1, pad=200_000), rec(2)]


def test_non_ascii_records_arrive_byte_for_byte(tmp_path):
    line = '{"alr_schema":"alr/0.1","note":"café 日本"}'.encode()
    data = write(tmp_path / "r.jsonl", line)
    server = sup.Receiver()
    assert send(["--to", f"tcp://{LB}:{server.port}", str(data)])[0] == 0
    server.finish()
    assert server.bodies() == [line] and server.problems == []


def test_a_rerun_sends_nothing_and_does_not_connect(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    server = sup.Receiver()
    assert send(["--to", f"tcp://{LB}:{server.port}", str(data)])[0] == 0
    server.finish()
    code, out, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])  # listener closed
    assert code == 0 and "sent 0 records" in out and err == ""


def test_only_new_records_are_sent_after_an_append(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    first = sup.Receiver()
    send(["--to", f"tcp://{LB}:{first.port}", str(data)])
    first.finish()
    write(data, rec(3), rec(4), mode="ab")
    second = sup.Receiver(port=first.port)
    code, _, _ = send(["--to", f"tcp://{LB}:{second.port}", str(data)])
    second.finish()
    assert code == 0 and second.bodies() == [rec(3), rec(4)]


def test_each_target_has_its_own_cursor(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    a, b = sup.Receiver(), sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    a.finish(), b.finish()
    assert a.bodies() == b.bodies() == [rec(1)] and len(cursor_files(tmp_path)) == 2


def test_malformed_lines_are_not_sent_are_reported_and_fail_the_run(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), b'{"note":"PRIVATE-MARKER"', rec(2))
    server = sup.Receiver()
    code, out, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    assert code == 1 and server.bodies() == [rec(1), rec(2)]
    assert f"{data}:2: not JSON" in err and "PRIVATE-MARKER" not in err + out
    # the cursor moved past the reported line: the next run does not repeat the report
    code, _, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    assert code == 0 and err == ""


def test_a_record_with_a_non_ascii_timestamp_digit_is_sent_and_the_run_goes_on(tmp_path):
    odd = json.dumps({"alr_schema": "alr/0.1", "alr_id": "odd",
                      "finished_at": "2026-03-04T05:06:07.\u0663Z"}).encode()
    data = write(tmp_path / "r.jsonl", rec(1), odd, rec(3))
    server = sup.Receiver()
    code, out, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    assert code == 0, err
    assert server.bodies() == [rec(1), odd, rec(3)] and server.problems == []
    assert server.messages[1].startswith(b"<14>1 - - alr - alr - {")
    assert "sent 3 records" in out


def test_an_unterminated_tail_is_not_sent_until_it_is_complete(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    with open(data, "ab") as fh:
        fh.write(rec(2))
    first = sup.Receiver()
    send(["--to", f"tcp://{LB}:{first.port}", str(data)])
    first.finish()
    assert first.bodies() == [rec(1)]
    with open(data, "ab") as fh:
        fh.write(b"\n")
    second = sup.Receiver(port=first.port)
    send(["--to", f"tcp://{LB}:{second.port}", str(data)])
    second.finish()
    assert second.bodies() == [rec(2)]


# ------------------------------------------------------------------ resume

def test_a_killed_connection_resumes_from_the_last_confirmed_checkpoint_with_no_gap(tmp_path):
    data = write(tmp_path / "r.jsonl", *[rec(n) for n in range(1, 8)])
    first = sup.Receiver()

    def cut(target, ca_file):
        return sup.CutAfter(st.connect(target, ca_file), 3)

    code, out, err = send(["--to", f"tcp://{LB}:{first.port}", str(data)], connect=cut)
    first.finish()
    assert code == 1 and "connection" in err and out == ""
    assert "sent 0 records" in err and "written, unconfirmed: 3" in err
    assert first.bodies() == [rec(1), rec(2), rec(3)] and first.partial == 1
    assert offset_of(tmp_path, data) == 0                 # no checkpoint was confirmed

    second = sup.Receiver(port=first.port)
    code, out, _ = send(["--to", f"tcp://{LB}:{second.port}", str(data)])
    second.finish()
    assert code == 0 and "sent 7 records" in out
    seen = first.bodies() + second.bodies()
    assert set(seen) == {rec(n) for n in range(1, 8)}     # no gap
    assert len(seen) - len(set(seen)) == 3                # the unconfirmed three, again


def test_a_cursor_save_lost_at_the_checkpoint_resends_rather_than_skips(tmp_path, monkeypatch):
    data = write(tmp_path / "r.jsonl", *[rec(n) for n in range(1, 6)])
    first = sup.Receiver()
    real = ss.Cursor.save

    def failing(self, files, durable=False):
        raise OSError(5, "I/O error")            # the frames went out, the cursor did not move

    monkeypatch.setattr(ss.Cursor, "save", failing)
    code, _, err = send(["--to", f"tcp://{LB}:{first.port}", str(data)])
    first.finish()
    assert code == 1 and "cursor" in err
    monkeypatch.setattr(ss.Cursor, "save", real)
    second = sup.Receiver(port=first.port)
    assert send(["--to", f"tcp://{LB}:{second.port}", str(data)])[0] == 0
    second.finish()
    seen = first.bodies() + second.bodies()
    assert set(seen) == {rec(n) for n in range(1, 6)}     # no gap
    assert len(seen) == 10                                # every one repeated, none lost


def test_a_cursor_save_lost_at_the_end_says_what_a_re_run_sends_again(tmp_path, monkeypatch):
    data = write(tmp_path / "r.jsonl", *[rec(n) for n in range(1, 6)])
    first = sup.Receiver()

    def failing(self, files, durable=False):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(ss.Cursor, "save", failing)
    code, out, err = send(["--to", f"tcp://{LB}:{first.port}", str(data)])
    first.finish()
    assert code == 1 and out == "" and len(first.messages) == 5
    assert (f"alr: sent 5 records to tcp://{LB}:{first.port}; written, unconfirmed: 0 "
            "(the cursor was not saved past the last 5 sent, so a re-run sends 5 records "
            "again: every record since the last saved cursor)\n") in err
    assert "a re-run sends the unconfirmed records again" not in err


def test_refused_connection_stops_with_error_and_leaves_no_cursor(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    probe = socket.socket()
    probe.bind((f"{LB}", 0))
    port = probe.getsockname()[1]
    probe.close()
    code, out, err = send(["--to", f"tcp://{LB}:{port}", str(data)])
    assert code == 1 and "cannot connect" in err and "sent" not in out
    assert cursor_files(tmp_path) == []
    # and the data is still there to send
    server = sup.Receiver()
    assert send(["--to", f"tcp://{LB}:{server.port}", str(data)])[0] == 0
    server.finish()
    assert server.bodies() == [rec(1)]


def test_a_replaced_file_restarts_from_zero_with_a_warning(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    other = write(tmp_path / "new.jsonl", rec(7), rec(8), rec(9))
    os.replace(other, data)                                      # a new file under the same name
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0 and b.bodies() == [rec(7), rec(8), rec(9)]
    assert "replaced or shorter" in err and str(data) in err


def test_a_shrunk_file_restarts_from_zero_with_a_warning(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2), rec(3))
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    write(data, rec(4))                                          # same inode, truncated
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0 and b.bodies() == [rec(4)] and "replaced or shorter" in err


def test_a_file_rewritten_in_place_to_the_same_size_is_detected(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    write(data, rec(8), rec(9))                                  # same inode, same length
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0 and b.bodies() == [rec(8), rec(9)] and "replaced or shorter" in err


def test_a_rewrite_in_place_that_keeps_the_head_is_not_resumed_mid_line(tmp_path):
    first_line = rec(1, pad=400)                       # longer than the head that is hashed
    data = write(tmp_path / "r.jsonl", first_line, rec(2))
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    inode = data.stat().st_ino
    write(data, first_line, rec(22, pad=50), rec(23))    # same inode, same head, longer line 2
    assert data.stat().st_ino == inode
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0, err
    assert b.bodies() == [first_line, rec(22, pad=50), rec(23)]
    assert "rewritten" in err and "not JSON" not in err


def test_a_rewrite_in_place_to_the_same_size_that_keeps_the_head_is_detected(tmp_path):
    first_line = rec(1, pad=400)
    data = write(tmp_path / "r.jsonl", first_line, rec(2))
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    write(data, first_line, rec(3))                    # same length, other last record
    assert len(rec(3)) == len(rec(2))
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0 and b.bodies() == [first_line, rec(3)] and "rewritten" in err


def test_an_append_after_a_long_file_still_resumes_where_it_stopped(tmp_path):
    data = write(tmp_path / "r.jsonl", *[rec(n, pad=900) for n in range(1, 9)])
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    write(data, rec(9), mode="ab")
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0 and b.bodies() == [rec(9)] and err == ""
    (path,) = cursor_files(tmp_path)
    (entry,) = json.loads(path.read_text())["files"].values()
    assert entry["tail_len"] == ss.TAIL_BYTES


def test_a_cursor_entry_without_a_tail_is_sent_again_from_the_start(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    a = sup.Receiver()
    send(["--to", f"tcp://{LB}:{a.port}", str(data)])
    a.finish()
    (path,) = cursor_files(tmp_path)
    doc = json.loads(path.read_text())
    for entry in doc["files"].values():
        del entry["tail_len"], entry["tail_sha256"]
    path.write_text(json.dumps(doc))
    b = sup.Receiver(port=a.port)
    code, _, err = send(["--to", f"tcp://{LB}:{b.port}", str(data)])
    b.finish()
    assert code == 0 and b.bodies() == [rec(1), rec(2)] and "from the start" in err


def test_an_unreadable_cursor_is_refused_not_ignored(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    server = sup.Receiver()
    send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    (path,) = cursor_files(tmp_path)
    path.write_text("{ not json")
    code, _, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    assert code == 1 and "cursor" in err and str(path) in err


# ------------------------------------------------------------------ cursor file

def test_the_cursor_is_written_atomically_and_privately(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    server = sup.Receiver()
    send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    (path,) = cursor_files(tmp_path)
    assert sorted(p.name for p in path.parent.iterdir() if p.suffix == ".tmp") == []
    if os.name != "nt":    # Windows file modes hold only a read-only bit: 0o600 does not exist there
        assert (path.stat().st_mode & 0o777) == 0o600
    doc = json.loads(path.read_text())
    assert doc["schema"] == "alr-syslog-cursor/0.1" and doc["target"].startswith(f"tcp://{LB}:")
    (entry,) = doc["files"].values()
    assert set(entry) == {"dev", "ino", "offset", "head_len", "head_sha256", "tail_len",
                          "tail_sha256"}
    tail = data.read_bytes()[entry["offset"] - entry["tail_len"]:entry["offset"]]
    assert tail.endswith(b"\n") and entry["tail_len"] == len(data.read_bytes())
    assert entry["tail_sha256"] == hashlib.sha256(tail).hexdigest()


def test_the_cursor_goes_under_the_alr_state_directory(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    server = sup.Receiver()
    send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    assert (tmp_path / "emit-home" / "syslog").is_dir() and len(cursor_files(tmp_path)) == 1


def test_a_cursor_that_is_a_symlink_is_refused_and_never_followed(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    server = sup.Receiver()
    send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    server.finish()
    (path,) = cursor_files(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    path.unlink()
    path.symlink_to(victim)
    again = sup.Receiver(port=server.port)
    code, _, err = send(["--to", f"tcp://{LB}:{again.port}", str(data)])
    assert code == 1 and "symbolic link" in err
    assert victim.read_text() == "keep me" and path.is_symlink()
    assert again.finish().messages == []


def _link_or_skip(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:     # Windows without the symlink right
        pytest.skip(f"this runner cannot create a symbolic link ({type(exc).__name__})")


def _linked_cursor(tmp_path: Path, monkeypatch) -> tuple[ss.Cursor, Path, list]:
    """A cursor whose file is a symbolic link to a victim, with os.O_NOFOLLOW gone
    (as on Windows), and every path os.open is asked for recorded."""
    cursor = ss.Cursor(ss.parse_target(f"tcp://{LB}:1"))
    cursor.dir.mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim.json"
    victim.write_text(json.dumps({"schema": ss.CURSOR_SCHEMA, "target": cursor.target.url,
                                  "files": {}}), encoding="utf-8")
    _link_or_skip(victim, cursor.path)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    opened: list[str] = []
    real_open = os.open

    def recording_open(path, *args, **kwargs):
        opened.append(os.fspath(path))
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", recording_open)
    return cursor, victim, opened


def test_without_o_nofollow_a_symlinked_cursor_is_never_opened_to_sync(tmp_path, monkeypatch):
    """``Cursor.sync`` opens the cursor only to fsync it: where os has no O_NOFOLLOW it is
    refused by its lstat first, as the flag refuses it on POSIX (silently, as there)."""
    cursor, _victim, opened = _linked_cursor(tmp_path, monkeypatch)
    cursor.files = {"x": {}}
    cursor.sync()
    assert str(cursor.path) not in opened


def test_without_o_nofollow_a_symlinked_cursor_is_refused_at_load(tmp_path, monkeypatch):
    """``Cursor.load`` refuses a symlinked cursor with the POSIX refusal and never opens
    what it points at."""
    cursor, _victim, opened = _linked_cursor(tmp_path, monkeypatch)
    with pytest.raises(ss.Refused, match="is a symbolic link; refusing to follow it"):
        cursor.load()
    assert str(cursor.path) not in opened


def test_the_load_open_itself_refuses_a_link_where_os_has_no_o_nofollow(tmp_path, monkeypatch):
    """The guard at load's own open, pinned with ``_prepare``'s earlier is_symlink
    refusal bypassed (it does not see a junction or another reparse point): where os
    has no O_NOFOLLOW the open refuses the link (paths.no_follow), as the flag does on
    POSIX, and what it points at is never opened."""
    cursor, _victim, opened = _linked_cursor(tmp_path, monkeypatch)
    monkeypatch.setattr(ss.Cursor, "_prepare", lambda self, make=True: None)
    with pytest.raises(ss.Refused, match="cannot be opened"):
        cursor.load()
    assert str(cursor.path) not in opened


def test_a_state_directory_that_is_a_symlink_is_refused(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "emit-home" / "syslog").symlink_to(elsewhere)
    server = sup.Receiver()
    code, _, err = send(["--to", f"tcp://{LB}:{server.port}", str(data)])
    assert code == 1 and "symbolic link" in err and list(elsewhere.iterdir()) == []
    assert server.finish().messages == []


def test_two_sends_to_one_target_do_not_run_at_once(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    server = sup.Receiver()
    target = ss.parse_target(f"tcp://{LB}:{server.port}")
    cursor = ss.Cursor(target)
    # The other send holds the target's lock from another thread: the lock is reentrant
    # within one thread (sink.exclusive_lock), so the same thread would be let in.
    import threading

    held, done = threading.Event(), threading.Event()

    def other_send():
        with cursor.exclusive():
            held.set()
            done.wait(60)

    holder = threading.Thread(target=other_send)
    holder.start()
    try:
        assert held.wait(60)
        code, _, err = send(["--to", target.url, str(data)])
    finally:
        done.set()
        holder.join(60)
    assert code == 1 and "already running" in err
    assert server.finish().messages == []


# ------------------------------------------------------------------ clear text

def test_tcp_to_a_non_loopback_host_warns_once_about_clear_text(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1), rec(2))
    fake = sup.FakeConnection(peer=REMOTE)
    code, _, err = send(["--to", f"tcp://{REMOTE}:514", str(data)], connect=lambda t, c: fake)
    sent = fake.sent
    assert code == 0 and len(sent) == 2
    assert err.count("clear text") == 1 and f"{REMOTE}" in err


def test_tcp_to_loopback_and_tls_do_not_warn(tmp_path, monkeypatch):
    # the warning is judged on every Python; the TLS Python floor has its own tests
    monkeypatch.setattr(ss, "_python_version", lambda: ss.TLS_MIN_PYTHON)
    data = write(tmp_path / "r.jsonl", rec(1))
    for to, peer in ((f"tcp://{LB}:514", LB), ("tcp://localhost:514", LB),
                     ("tcp://[::1]:514", "::1"), (f"tls://{REMOTE}:6514", REMOTE)):
        for f in cursor_files(tmp_path):
            f.unlink()
        code, _, err = send(["--to", to, str(data)],
                            connect=lambda t, c, peer=peer: sup.FakeConnection(peer))
        assert code == 0 and "clear text" not in err, to


def test_the_name_localhost_is_judged_by_the_address_it_connected_to(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    fake = sup.FakeConnection(peer=REMOTE)          # the resolver mapped the name elsewhere
    code, _, err = send(["--to", "tcp://localhost:514", str(data)], connect=lambda t, c: fake)
    assert code == 0 and len(fake.sent) == 1
    assert err.count("clear text") == 1 and REMOTE in err


def test_a_typed_address_is_judged_by_the_address_it_connected_to(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = send(["--to", f"tcp://{REMOTE}:514", str(data)],
                        connect=lambda t, c: sup.FakeConnection(peer=LB))
    assert code == 0 and "clear text" not in err


def test_a_peer_that_cannot_be_read_counts_as_not_loopback(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))

    class NoPeer(sup.FakeConnection):
        @property
        def peer_address(self):
            raise OSError(107, "Transport endpoint is not connected")

        @peer_address.setter
        def peer_address(self, value):
            pass

    code, _, err = send(["--to", "tcp://localhost:514", str(data)], connect=lambda t, c: NoPeer())
    assert code == 0 and err.count("clear text") == 1


def test_a_real_connection_by_name_to_loopback_does_not_warn(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    server = sup.Receiver()
    code, _, err = send(["--to", f"tcp://localhost:{server.port}", str(data)])
    server.finish()
    assert code == 0 and server.bodies() == [rec(1)] and "clear text" not in err


@pytest.mark.parametrize("address, loopback", [
    (LB, True), (socket.inet_ntoa(b"\x7f\x00\x00\x02"), True), ("::1", True),
    ("::ffff:" + LB, True), (socket.inet_ntoa(bytes(4)), False), (REMOTE, False), ("::ffff:" + REMOTE, False),
    ("::", False), ("localhost", False), ("", False),
])
def test_is_loopback_address(address, loopback):
    assert ss.is_loopback_address(address) is loopback


def test_dry_run_to_a_remote_host_warns_of_nothing(tmp_path):
    data = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = send(["--to", f"tcp://{REMOTE}:514", "--dry-run", str(data)])
    assert code == 0 and "clear text" not in err
