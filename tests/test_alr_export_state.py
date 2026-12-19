"""``alr export --state FILE``: the incremental form."""

from __future__ import annotations

import io
import json
import os
import threading

import alr_export_support as sup
import pytest
from alr_export_support import line, record, run, write

from alr_emit.otel_ctl import is_posix
from alr_emit.viewer import cli


def padded(n: int, **extra) -> bytes:
    """A record line of several hundred bytes, so a change sits past the file's first 256."""
    return line(record(n, note="x" * 300, **extra))


def lines_of(text: str) -> list[bytes]:
    return [ln.encode("utf-8") for ln in text.splitlines()]


@pytest.fixture
def state(tmp_path):
    return tmp_path / "state.json"


def test_the_first_run_prints_every_complete_line_unchanged_and_saves_the_offset(
        tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1), spaced=True), line(record(2)))
    code, out, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and lines_of(out) == [line(record(1), spaced=True), line(record(2))]
    doc = json.loads(state.read_text())
    (entry,) = doc["files"].values()
    assert entry["offset"] == f.stat().st_size and doc["schema"] == "alr-export-state/0.1"


def test_nothing_new_prints_nothing_and_exits_0(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    run(["--state", str(state), str(f)], capsys)
    saved = state.read_bytes()
    code, out, err = run(["--state", str(state), str(f)], capsys)
    assert (code, out) == (0, "") and state.read_bytes() == saved and "Traceback" not in err


def test_only_what_was_appended_is_printed(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    run(["--state", str(state), str(f)], capsys)
    with open(f, "ab") as fh:
        fh.write(line(record(2)) + b"\n" + line(record(3)) + b"\n")
    code, out, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-2", "alr-3"]


def test_a_torn_last_line_is_held_for_a_later_run_not_emitted(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)), tail=line(record(2)))      # no final newline
    code, out, err = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-1"]
    assert "unterminated last line" in err and f"{f}:2" in err
    with open(f, "ab") as fh:
        fh.write(b"\n")
    code, out, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-2"]


def raw_run(args, capsys):
    """The standard output of ``alr export`` as the bytes written (no newline translation)."""
    buffer = io.BytesIO()
    out = io.TextIOWrapper(buffer, encoding="utf-8", newline="")
    try:
        code = cli.main(["export", *args], out=out)
    except SystemExit as exc:
        code = exc.code
    out.flush()
    return code, buffer.getvalue(), capsys.readouterr().err


def test_every_complete_line_is_printed_byte_for_byte_usable_or_not(tmp_path, state, capsys):
    """No judging and no collapsing: a line that is not JSON, a blank line, a document of
    another schema, an invalid record, a repeated line and a CRLF ending all come out as
    they are; only a torn last line waits."""
    body = (b"not json\n" + line(record(1)) + b"\n\n"
            + line({"alr_schema": "other/1", "x": "a-marker"}) + b"\n"
            + line(record(1)) + b"\n"
            + line({"alr_schema": "alr/0.1", "alr_id": "broken"}) + b"\n"
            + b"{\"spaced\": 1}\r\n")
    f = tmp_path / "r.jsonl"
    f.write_bytes(body + b"torn")
    code, out, err = raw_run(["--state", str(state), str(f)], capsys)
    assert code == 0 and out == body
    assert "left out" not in err and "unterminated last line" in err
    code, out, _ = raw_run(["--state", str(state), str(f)], capsys)
    assert (code, out) == (0, b"")


def test_a_leading_byte_order_mark_is_printed_too(tmp_path, state, capsys):
    f = tmp_path / "r.jsonl"
    body = b"\xef\xbb\xbf" + line(record(1)) + b"\n" + line(record(2)) + b"\n"
    f.write_bytes(body)
    code, out, _ = raw_run(["--state", str(state), str(f)], capsys)
    assert code == 0 and out == body


def test_a_state_lock_file_is_private_like_the_state(tmp_path, state, capsys):
    if not is_posix():
        pytest.skip("file modes are a POSIX matter")
    f = write(tmp_path / "r.jsonl", line(record(1)))
    run(["--state", str(state), str(f)], capsys)
    lock = state.with_name(state.name + ".lock")
    assert lock.exists() and (lock.stat().st_mode & 0o777) == 0o600
    assert (state.stat().st_mode & 0o777) == 0o600


def test_each_input_file_has_its_own_offset(tmp_path, state, capsys):
    a = write(tmp_path / "a.jsonl", line(record(1)))
    b = write(tmp_path / "b.jsonl", line(record(2)))
    run(["--state", str(state), str(a)], capsys)
    code, out, _ = run(["--state", str(state), str(a), str(b)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-2"]


def test_a_state_file_that_does_not_exist_starts_from_0(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    assert not state.exists()
    code, out, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and len(lines_of(out)) == 1 and state.exists()


# ------------------------------------------------------------------ mismatch, exit 3

def first_run(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", padded(1), padded(2), padded(3))
    code, _, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0
    return f


def refused_with_3(f, state, capsys, *words):
    saved = state.read_bytes()
    code, out, err = run(["--state", str(state), str(f)], capsys)
    assert (code, out) == (3, "")
    assert str(f) in err and all(w in err for w in words), err
    assert state.read_bytes() == saved                 # nothing moved
    assert "Traceback" not in err


def test_a_file_shorter_than_the_offset_is_exit_3(tmp_path, state, capsys):
    f = first_run(tmp_path, state, capsys)
    f.write_bytes(padded(1) + b"\n")
    refused_with_3(f, state, capsys, "shorter than the saved offset")


def test_a_file_replaced_by_another_is_exit_3(tmp_path, state, capsys):
    f = first_run(tmp_path, state, capsys)
    other = write(tmp_path / "other.jsonl", padded(1), padded(2), padded(3), padded(4))
    os.replace(other, f)
    refused_with_3(f, state, capsys, "replaced")


def test_a_file_rewritten_in_place_with_the_same_inode_is_exit_3(tmp_path, state, capsys):
    """Same inode, same size, same first bytes: only the bytes before the offset differ."""
    f = first_run(tmp_path, state, capsys)
    before = os.stat(f)
    data = bytearray(f.read_bytes())
    at = data.index(b"x" * 20, len(padded(1)) + 1) + 5       # inside line 2, past the first 256 bytes
    assert data[at:at + 1] == b"x"
    data[at:at + 1] = b"y"
    with open(f, "r+b") as fh:                       # rewritten in place: the inode stays
        fh.write(bytes(data))
    after = os.stat(f)
    assert (after.st_ino, after.st_size) == (before.st_ino, before.st_size)
    refused_with_3(f, state, capsys, "rewritten before the saved offset")


def test_a_mismatch_prints_nothing_even_from_files_before_it(tmp_path, state, capsys):
    a = write(tmp_path / "a.jsonl", padded(1))
    b = write(tmp_path / "b.jsonl", padded(2))
    run(["--state", str(state), str(a), str(b)], capsys)
    with open(a, "ab") as fh:
        fh.write(padded(5) + b"\n")
    b.write_bytes(b"")
    saved = state.read_bytes()
    code, out, err = run(["--state", str(state), str(a), str(b)], capsys)
    assert (code, out) == (3, "") and state.read_bytes() == saved and "b.jsonl" in err


def test_removing_the_state_file_starts_over(tmp_path, state, capsys):
    f = first_run(tmp_path, state, capsys)
    f.write_bytes(padded(1) + b"\n")
    state.unlink()
    code, out, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and len(lines_of(out)) == 1


# ------------------------------------------------------------------ order of effects

class _Closed(io.StringIO):
    """A standard output whose reader has gone away."""

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")


def test_a_closed_pipe_loses_no_lines_because_the_offset_is_saved_after_the_flush(
        tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)), line(record(2)))
    code = cli.main(["export", "--state", str(state), str(f)], out=_Closed())
    err = capsys.readouterr().err
    assert code == 1 and "was not changed" in err
    assert not state.exists()                           # the offset did not move
    code, out, _ = run(["--state", str(state), str(f)], capsys)
    assert code == 0 and len(lines_of(out)) == 2        # every line comes again


def test_a_failed_flush_does_not_move_an_existing_offset(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    run(["--state", str(state), str(f)], capsys)
    saved = state.read_bytes()
    with open(f, "ab") as fh:
        fh.write(line(record(2)) + b"\n")

    class _FailsOnFlush(io.StringIO):
        def flush(self):
            raise OSError(5, "Input/output error")

    code = cli.main(["export", "--state", str(state), str(f)], out=_FailsOnFlush())
    capsys.readouterr()
    assert code == 1 and state.read_bytes() == saved


# ------------------------------------------------------------------ refusals

@pytest.mark.parametrize("extra", [
    ["--redact"], ["--since", "2026-03-01T00:00:00Z"], ["--until", "2026-03-01T00:00:00Z"],
    ["--project", "pa"], ["--out", "x.jsonl"], ["--redact", "--redact-key-file", "k"],
])
def test_state_refuses_redact_filters_and_out_with_exit_1(extra, tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    code, out, err = run(["--state", str(state), *extra, str(f)], capsys)
    assert code == 1 and out == "" and not state.exists()
    assert "--state takes no" in err and "nothing was written" in err


def test_a_missing_input_is_exit_1_and_writes_no_state(tmp_path, state, capsys):
    code, _, err = run(["--state", str(state), str(tmp_path / "gone.jsonl")], capsys)
    assert code == 1 and not state.exists() and "gone.jsonl" in err


def test_a_state_in_a_missing_directory_is_exit_1(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    code, out, err = run(["--state", str(tmp_path / "no" / "s.json"), str(f)], capsys)
    assert code == 1 and out == "" and "not a directory" in err


def test_an_unreadable_state_file_is_refused_not_ignored(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    state.write_text("{ not json")
    code, out, err = run(["--state", str(state), str(f)], capsys)
    assert code == 1 and out == "" and "unreadable" in err and state.read_text() == "{ not json"


def test_a_state_file_of_another_kind_is_refused(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    state.write_text(json.dumps({"schema": "alr-syslog-cursor/0.1", "target": "tcp://x:1",
                                 "files": {}}))
    code, out, err = run(["--state", str(state), str(f)], capsys)
    assert code == 1 and out == "" and "unreadable" in err


@pytest.mark.skipif(not is_posix(), reason="modes and links need POSIX")
def test_the_state_file_is_private_and_a_link_is_refused(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)))
    run(["--state", str(state), str(f)], capsys)
    assert state.stat().st_mode & 0o777 == 0o600
    victim = tmp_path / "victim.json"
    victim.write_text("keep")
    link = tmp_path / "link.json"
    link.symlink_to(victim)
    code, out, err = run(["--state", str(link), str(f)], capsys)
    assert code == 1 and out == "" and "symbolic link" in err and victim.read_text() == "keep"


def test_two_exports_with_one_state_file_do_not_run_at_once(tmp_path, state, capsys):
    from alr_emit.viewer import export

    f = write(tmp_path / "r.jsonl", line(record(1)))
    cursor = export._state_cursor(str(state))
    held, done = threading.Event(), threading.Event()

    def other():
        with cursor.exclusive():
            held.set()
            done.wait(60)

    holder = threading.Thread(target=other)
    holder.start()
    try:
        assert held.wait(60)
        code, out, err = run(["--state", str(state), str(f)], capsys)
    finally:
        done.set()
        holder.join(60)
    assert code == 1 and out == "" and "already running" in err and not state.exists()


def test_the_lines_printed_are_valid_against_the_schemas(tmp_path, state, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)), line(sup.grade(1, 1)))
    _, out, _ = run(["--state", str(state), str(f)], capsys)
    assert sup.assert_schema_valid(lines_of(out)) == 2
