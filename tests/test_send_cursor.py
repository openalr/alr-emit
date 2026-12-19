"""``alr send``'s cursor: one per destination, never the export state; a mismatch resends."""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from ingest_stub import args_for, ingest, rec, run, waits, write  # noqa: E402,F401

from alr_emit import send_plan  # noqa: E402
from alr_emit.sink import LOCK_AVAILABLE, exclusive_lock  # noqa: E402
from alr_emit.viewer import cli  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "alr-home"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(path))
    return path


def _cursor_path(home: Path, stub) -> Path:
    name = hashlib.sha256(f"{stub.url}/v1/records".encode("utf-8")).hexdigest()[:32]
    return home / "send" / f"{name}.json"


def test_the_cursor_is_one_file_per_destination_under_the_home(ingest, home, tmp_path, capsys):
    one, two = ingest(), ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(one, f), capsys)[0] == 0
    assert run(args_for(two, f), capsys)[0] == 0          # its own cursor: sent again
    assert one.sizes() == [1] and two.sizes() == [1]
    for stub in (one, two):
        doc = json.loads(_cursor_path(home, stub).read_text(encoding="utf-8"))
        assert doc["schema"] == send_plan.CURSOR_SCHEMA == "alr-send-cursor/0.1"
        assert doc["target"] == f"{stub.url}/v1/records"
        assert doc["files"][os.path.abspath(f)]["offset"] == f.stat().st_size


def test_the_cursor_moves_batch_by_batch(ingest, home, tmp_path, capsys, waits):
    """A failure on the third batch keeps the first two passed."""
    from ingest_stub import Answer, Limits

    stub = ingest(limits=Limits(batch_lines=2))
    stub.script = [lambda s, r: None, lambda s, r: None, Answer(400, {"error": "bad_request"})]
    lines = [rec(i) for i in range(1, 7)]
    f = write(tmp_path / "r.jsonl", *lines)
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 6 and stub.sizes() == [6, 2, 2]          # a 413 (limit 2), a 200, a 400
    doc = json.loads(_cursor_path(home, stub).read_text(encoding="utf-8"))
    assert doc["files"][os.path.abspath(f)]["offset"] == len(lines[0]) + len(lines[1]) + 2
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes()[3:] == [4, 2, 2]                    # a new run starts large again
    assert [r.lines for r in stub.requests[4:]] == [lines[2:4], lines[4:6]]


def test_a_failed_batch_holds_the_cursor_after_the_last_batch_taken(ingest, home, tmp_path,
                                                                    capsys, waits):
    from ingest_stub import Answer

    stub = ingest(advertise=False)
    f = write(tmp_path / "a.jsonl", rec(1), rec(2))
    g = write(tmp_path / "b.jsonl", rec(3))
    stub.script = [lambda s, r: None, Answer(400, {"error": "bad_request"})]
    code, out, err = run(args_for(stub, f, g), capsys)
    assert code == 6 and "batch 1:" in out and "sent 2 lines" in out
    doc = json.loads(_cursor_path(home, stub).read_text(encoding="utf-8"))
    assert list(doc["files"]) == [os.path.abspath(f)]
    code, _, _ = run(args_for(stub, f, g), capsys)
    assert code == 0 and stub.sizes() == [2, 1, 1]


def test_a_rotated_file_is_sent_again_from_the_start_and_the_service_counts_duplicates(
        ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    rotated = tmp_path / "new.jsonl"
    write(rotated, rec(1), rec(2), rec(3))
    os.replace(rotated, f)                                   # another inode at the path
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0
    assert "sending it again from the start" in err and "removes the duplicates" in err
    assert stub.sizes() == [2, 3]
    assert "accepted 1, duplicate 2" in out


def test_a_file_rewritten_in_place_is_sent_again(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    with open(f, "r+b") as fh:                               # same inode, other bytes
        fh.write(rec(7))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 0 and "sending it again from the start" in err and stub.sizes() == [2, 2]


def test_a_shorter_file_is_sent_again(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    with open(f, "r+b") as fh:
        fh.truncate(len(rec(1)) + 1)
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 0 and "sending it again" in err and stub.sizes() == [2, 1]


def test_new_lines_after_the_cursor_are_the_only_ones_sent(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    with open(f, "ab") as fh:
        fh.write(rec(3) + b"\n")
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and stub.requests[-1].lines == [rec(3)]
    assert f"batch 1: {f}:3 to 3" in out


@pytest.mark.skipif(not LOCK_AVAILABLE, reason="no file lock on this platform")
def test_a_second_send_to_the_same_destination_is_refused(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    lock = _cursor_path(home, stub).with_suffix(".lock")
    lock.parent.mkdir(parents=True)
    held, release = threading.Event(), threading.Event()

    def hold():
        with exclusive_lock(lock, timeout=0):
            held.set()
            release.wait(10)

    other = threading.Thread(target=hold)
    other.start()
    try:
        assert held.wait(10)
        code, _, err = run(args_for(stub, f), capsys)
    finally:
        release.set()
        other.join()
    assert code == 1 and "already running" in err and stub.requests == []


def test_an_unreadable_cursor_is_a_refusal(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    path = _cursor_path(home, stub)
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 1 and "unreadable" in err and stub.requests == []


def test_the_export_state_is_never_the_send_cursor(ingest, home, tmp_path, capsys):
    """An export run with --state moves its own offset only: the send still sends
    every line, and its cursor is another file of another schema."""
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    state = home / "export.state"
    assert cli.main(["export", "--state", str(state), str(f)], out=io.StringIO()) == 0
    capsys.readouterr()
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and stub.sizes() == [2]
    assert json.loads(state.read_text(encoding="utf-8"))["schema"] != send_plan.CURSOR_SCHEMA
    assert _cursor_path(home, stub) != state
    # and a send never moves the export state
    with open(f, "ab") as fh:
        fh.write(rec(3) + b"\n")
    assert run(args_for(stub, f), capsys)[0] == 0
    out = io.StringIO()
    assert cli.main(["export", "--state", str(state), str(f)], out=out) == 0
    assert out.getvalue() == rec(3).decode("utf-8") + "\n"


def test_send_has_no_state_option():
    send = cli.build_parser()._subparsers._group_actions[0].choices["send"]
    assert "--state" not in {flag for action in send._actions for flag in action.option_strings}


def test_dry_run_writes_no_cursor_and_no_directory(home, tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, out, err = run(["--destination", "https://ingest.example.test", "--dry-run", str(f)],
                         capsys)
    assert code == 0 and list(home.iterdir()) == []
    assert out == f"batch 1: {f}:1 to 2, 2 lines, {f.stat().st_size} bytes\n"
    assert "2 lines in 1 batches" in err and "nothing sent" in err


def _dry(stub, f, capsys):
    return run(["--destination", stub.url, "--dry-run", str(f)], capsys)


def test_a_dry_run_shows_only_the_lines_after_the_cursor(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    with open(f, "ab") as fh:
        fh.write(rec(3) + b"\n")
    cursor = _cursor_path(home, stub)
    before = (cursor.read_bytes(), cursor.stat().st_mtime_ns)
    listing = sorted(p.name for p in cursor.parent.iterdir())
    code, out, err = _dry(stub, f, capsys)
    assert code == 0
    assert out == f"batch 1: {f}:3 to 3, 1 lines, {len(rec(3)) + 1} bytes\n"
    assert "1 lines in 1 batches" in err and "nothing sent" in err
    assert (cursor.read_bytes(), cursor.stat().st_mtime_ns) == before      # never written
    assert sorted(p.name for p in cursor.parent.iterdir()) == listing      # nothing made
    assert len(stub.requests) == 1                                         # no request


def test_a_dry_run_after_everything_was_sent_shows_nothing(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    code, out, err = _dry(stub, f, capsys)
    assert code == 0 and out == "" and "0 lines in 0 batches" in err


def test_a_dry_run_shows_a_mismatch_as_the_send_would_act_on_it(ingest, home, tmp_path,
                                                                capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    rotated = tmp_path / "new.jsonl"
    write(rotated, rec(1), rec(2), rec(3))
    os.replace(rotated, f)
    code, out, err = _dry(stub, f, capsys)
    assert code == 0 and out.startswith(f"batch 1: {f}:1 to 3, 3 lines,")
    assert "would resend it from the start" in err and "removes the duplicates" in err


def test_a_dry_run_refuses_an_unreadable_cursor_as_the_send_does(ingest, home, tmp_path,
                                                                 capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    path = _cursor_path(home, stub)
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")
    code, _, err = _dry(stub, f, capsys)
    assert code == 1 and "unreadable" in err and path.read_text(encoding="utf-8") == "not json"
