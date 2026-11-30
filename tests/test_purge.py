"""`alr uninstall <harness> --purge` deletes that harness's records only (three in one file)."""

import io
import json
import os
import signal
import stat

import pytest
from fake_hermes import profile_layout

from alr_emit.viewer import cli


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def line(harness, n, **extra):
    doc = {"alr_schema": "alr/0.1", "alr_id": f"{harness}-{n}", "request_id": f"{harness}-req{n}",
           "harness": harness, "model": "m", "finished_at": "2026-10-01T12:00:00Z", **extra}
    # a distinctive layout so a re-serialisation would be caught
    return json.dumps(doc, indent=None, separators=(", ", ":  ")).encode() + b"\n"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)  # the default location is under test
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("ALR_LOG_DIR", raising=False)
    h = tmp_path / "home"
    (h / ".alr-emit").mkdir(parents=True)
    profile_layout(monkeypatch, h)      # Hermes's Windows home is under it, as on a profile
    return h


def sink_of(home):
    return home / ".alr-emit" / "records.jsonl"


def test_purge_keeps_other_harnesses_records_byte_for_byte(home):
    cc = [line("claude-code", 1), line("claude-code", 2)]
    grok = [line("grok-cli", 1)]
    hermes = [line("hermes", 1), line("hermes", 2)]
    other = [b"\n", json.dumps({"alr_schema": "x/1"}).encode() + b"\n"]
    amend = [json.dumps({"alr_schema": "alr-tag/0.1", "tag_id": "t1", "request_id": "claude-code-req1"}).encode() + b"\n",
             json.dumps({"alr_schema": "alr-tag/0.1", "tag_id": "t2", "request_id": "hermes-req1"}).encode() + b"\n"]
    sink = sink_of(home)
    sink.write_bytes(cc[0] + grok[0] + hermes[0] + other[0] + cc[1] + hermes[1] + other[1] + amend[0] + amend[1])
    sink.chmod(0o640)

    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge")
    assert code == 0 and "delete 3 documents of claude-code" in out
    assert "claude-code-1" in out and "grok-cli" not in out
    assert "nothing changed" in out and sink.read_bytes().count(b"\n") == 9   # preview only

    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "3 records deleted" in out
    assert sink.read_bytes() == grok[0] + hermes[0] + other[0] + hermes[1] + other[1] + amend[1]
    if os.name != "nt":    # Windows file modes hold only a read-only bit: 0o640 does not exist there
        assert stat.S_IMODE(sink.stat().st_mode) == 0o640
    assert sorted(p.name for p in sink.parent.iterdir() if p.name != "records.jsonl.lock") == ["records.jsonl"]

    run("uninstall", "grok", "--home", str(home), "--purge", "--yes")
    assert b"grok-cli" not in sink.read_bytes() and b"hermes-1" in sink.read_bytes()
    run("uninstall", "hermes", "--home", str(home), "--purge", "--yes")
    # the other-schema line is a document that stays, so the file stays too
    assert sink.exists() and sink.read_bytes() == other[0] + other[1]


def test_an_unreadable_line_is_kept_and_named(home):
    sink = sink_of(home)
    body = line("claude-code", 1) + b"{half a line\n" + line("grok-cli", 1)
    sink.write_bytes(body)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "1 records deleted" in out
    assert f"{sink}:2: kept, not JSON (a partly written line?); alr check lists it\n" in out
    assert sink.read_bytes() == b"{half a line\n" + line("grok-cli", 1)


def _dup_harness(alr_id, first, last):
    # a repeated "harness" key: a lenient parse keeps the LAST value
    return (b'{"alr_schema": "alr/0.1", "alr_id": "' + alr_id.encode() + b'", "harness": "'
            + first.encode() + b'", "request_id": "' + alr_id.encode() + b'-req", "model": "m", '
            b'"harness": "' + last.encode() + b'"}\n')


def test_lines_the_strict_reader_refuses_are_never_deleted(home):
    # a repeated harness key (first value another harness's) and a NaN cost
    sink = sink_of(home)
    keep = line("other-harness", 1)
    mine = line("claude-code", 1)
    dup = _dup_harness("dup-1", "other-harness", "claude-code")
    nan = line("claude-code", 2).replace(b'"harness"', b'"cost_usd":  NaN, "harness"')
    sink.write_bytes(keep + mine + dup + nan)

    code, out = run("check", str(sink))
    assert code == 1 and f"{sink}:3:" in out and f"{sink}:4:" in out

    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "delete 1 documents of claude-code" in out and "1 records deleted" in out
    assert f"{sink}:3: kept, repeats a key within one object; alr check lists it\n" in out
    assert f"{sink}:4: kept, holds a number that is not finite; alr check lists it\n" in out
    assert sink.read_bytes() == keep + dup + nan


@pytest.mark.parametrize("bad, reason", [
    (b'{"alr_schema": "alr/0.1", "harness": "claude-code", "x": ' + b"[" * 300 + b"]" * 300
     + b"}\n", "nested too deeply"),
    (b'{"alr_schema": "alr/0.1", "harness": "claude-code", "note": "\xff"}\n', "not valid UTF-8"),
    (b'["alr/0.1", "claude-code"]\n', "not a JSON object"),
])
def test_a_too_deep_not_utf8_or_non_object_line_is_kept_while_the_records_go(home, bad, reason):
    sink = sink_of(home)
    sink.write_bytes(line("claude-code", 1) + line("grok-cli", 1) + bad + line("claude-code", 2))
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "2 records deleted" in out
    assert f"{sink}:3: kept, {reason}; alr check lists it\n" in out
    assert sink.read_bytes() == line("grok-cli", 1) + bad


def test_a_file_left_with_only_an_unreadable_line_is_rewritten_not_removed(home):
    sink = sink_of(home)
    sink.write_bytes(line("claude-code", 1) + b"{half\n")
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "0 other documents stay" in out and "1 records deleted" in out
    assert sink.read_bytes() == b"{half\n"


def test_the_preview_names_the_kept_lines_and_writes_nothing(home):
    sink = sink_of(home)
    body = line("claude-code", 1) + _dup_harness("dup-1", "grok-cli", "claude-code")
    sink.write_bytes(body)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge")
    assert code == 0 and "nothing changed" in out
    assert f"{sink}:2: kept, repeats a key within one object; alr check lists it\n" in out
    assert sink.read_bytes() == body


def _grade(grade_id, request_id):
    return json.dumps({"alr_schema": "alr-grade/0.1", "grade_id": grade_id,
                       "request_id": request_id, "grader": "g", "score": 4}).encode() + b"\n"


def _owner_unknown(sink, number):
    return f"{sink}:{number}: kept, owner unknown (a line here could not be read)\n"


def test_an_amendment_a_refused_line_may_own_is_kept_and_named(home):
    # a NaN other-harness record, a claude-code record and a grade, one request_id
    sink = sink_of(home)
    nan = line("other-harness", 1, request_id="shared-1").replace(
        b'"harness"', b'"cost_usd":  NaN, "harness"')
    mine = line("claude-code", 1, request_id="shared-1")
    grade = _grade("g1", "shared-1")
    sink.write_bytes(nan + mine + grade)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "delete 1 documents of claude-code" in out and "1 records deleted" in out
    assert "1 other documents stay" in out
    assert f"{sink}:1: kept, holds a number that is not finite; alr check lists it\n" in out
    assert out.count(_owner_unknown(sink, 3)) == 1
    assert sink.read_bytes() == nan + grade


def test_without_a_refused_line_the_purged_records_amendments_still_go(home):
    sink = sink_of(home)
    keep = line("other-harness", 1)
    mine = line("claude-code", 1)
    grade = _grade("g1", "claude-code-req1")
    sink.write_bytes(keep + mine + grade)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "delete 2 documents of claude-code" in out and "2 records deleted" in out
    assert "owner unknown" not in out
    assert sink.read_bytes() == keep


def test_an_amendment_a_kept_readable_record_owns_stays_without_the_note(home):
    sink = sink_of(home)
    keep = line("other-harness", 1, request_id="shared-1")
    mine = line("claude-code", 1, request_id="shared-1")
    grade = _grade("g1", "shared-1")
    sink.write_bytes(keep + mine + b"{half\n" + grade)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "1 records deleted" in out
    assert f"{sink}:3: kept, not JSON (a partly written line?); alr check lists it\n" in out
    assert "owner unknown" not in out
    assert sink.read_bytes() == keep + b"{half\n" + grade


def _no_rid(harness, n):
    doc = json.loads(line(harness, n))
    del doc["request_id"]
    return json.dumps(doc).encode() + b"\n"


def test_an_amendment_without_a_request_id_is_never_deleted(home):
    # a purged record with no request_id proves no owner for a tag with none either
    sink = sink_of(home)
    keep = line("other-harness", 1, request_id="k")
    mine = _no_rid("claude-code", 1)
    tag = json.dumps({"alr_schema": "alr-tag/0.1", "tag_id": "t-x2"}).encode() + b"\n"
    sink.write_bytes(keep + mine + tag)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "delete 1 documents of claude-code" in out and "1 records deleted" in out
    assert "t-x2" not in out and "owner unknown" not in out
    assert sink.read_bytes() == keep + tag


@pytest.mark.parametrize("empty", ["", None])
def test_an_empty_or_null_request_id_proves_no_owner(home, empty):
    sink = sink_of(home)
    mine = line("claude-code", 1, request_id=empty)
    tag = json.dumps({"alr_schema": "alr-tag/0.1", "tag_id": "t-e", "request_id": empty}).encode() + b"\n"
    sink.write_bytes(line("other-harness", 1) + mine + tag)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "1 records deleted" in out and "owner unknown" not in out
    assert sink.read_bytes() == line("other-harness", 1) + tag


@pytest.mark.parametrize("odd", [["a", "b"], {"id": "a"}])
def test_a_list_or_object_request_id_counts_as_none(home, odd):
    sink = sink_of(home)
    keep = line("other-harness", 1, request_id=odd)
    mine = line("claude-code", 1, request_id=odd)
    mine2 = line("claude-code", 2)
    tag = json.dumps({"alr_schema": "alr-tag/0.1", "tag_id": "t-odd", "request_id": odd}).encode() + b"\n"
    grade = _grade("g2", "claude-code-req2")
    sink.write_bytes(keep + mine + mine2 + tag + grade)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "delete 3 documents of claude-code" in out and "3 records deleted" in out
    assert "t-odd" not in out and "owner unknown" not in out
    assert sink.read_bytes() == keep + tag


def test_an_amendment_of_purged_records_alone_still_goes_beside_a_rid_less_one(home):
    sink = sink_of(home)
    keep = line("other-harness", 1)
    mine = line("claude-code", 1)
    bare = _no_rid("claude-code", 2)
    grade = _grade("g1", "claude-code-req1")
    loose = json.dumps({"alr_schema": "alr-tag/0.1", "tag_id": "t-loose"}).encode() + b"\n"
    sink.write_bytes(keep + mine + bare + grade + loose)
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "delete 3 documents of claude-code" in out and "3 records deleted" in out
    assert "delete alr-grade/0.1 g1 claude-code-req1" in out and "t-loose" not in out
    assert sink.read_bytes() == keep + loose


def test_purging_the_last_harness_removes_the_file_and_its_lock(home):
    sink = sink_of(home)
    sink.write_bytes(line("hermes", 1))
    code, _ = run("uninstall", "hermes", "--home", str(home), "--purge", "--yes")
    assert code == 0 and not sink.exists() and not os.path.exists(str(sink) + ".lock")


def _windows_shaped(monkeypatch, lock):
    """As on Windows: an open file cannot be unlinked, so the purge's own lock goes only
    after it is released, and unlinking it while held is a sharing violation."""
    from alr_emit import purge
    from alr_emit import sink as sink_mod

    real_unlink = os.unlink

    def windows_unlink(path, *args, **kwargs):
        if os.fspath(path) == str(lock) and sink_mod._held_key(lock) in sink_mod._HELD:
            err = PermissionError(13, "The process cannot access the file because it is "
                                  "being used by another process", str(path))
            err.winerror = 32
            raise err
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(purge, "_UNLINK_WHILE_OPEN", False)
    monkeypatch.setattr(os, "unlink", windows_unlink)


@pytest.mark.parametrize("winerror, kept", [(32, True), (5, False)])
def test_only_a_sharing_violation_on_the_released_lock_is_left_unraised(home, monkeypatch,
                                                                         winerror, kept):
    """After the release, a sharing violation (winerror 32: another writer has the lock
    open now) leaves the lock to that writer; any other PermissionError, an access
    denied (winerror 5) among them, is raised."""
    from alr_emit import purge
    from alr_emit import sink as sink_mod

    sink = sink_of(home)
    sink.write_bytes(line("hermes", 1))
    lock = sink_mod.sink_lock_path(sink)
    real_unlink = os.unlink

    def refusing_unlink(path, *args, **kwargs):
        if os.fspath(path) == str(lock):
            err = PermissionError(13, "refused", str(path))
            err.winerror = winerror
            raise err
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(purge, "_UNLINK_WHILE_OPEN", False)
    monkeypatch.setattr(os, "unlink", refusing_unlink)
    if kept:
        assert purge.carry_out(sink, purge.record_names("hermes")) == 1
        assert not sink.exists() and lock.exists()
    else:
        with pytest.raises(PermissionError) as raised:
            purge.carry_out(sink, purge.record_names("hermes"))
        assert raised.value.winerror == 5 and not sink.exists()


@pytest.mark.parametrize("shape", ["posix", "nt"])
def test_a_lock_left_by_a_writer_that_wrote_nothing_goes_with_the_next_purge(home, monkeypatch,
                                                                            shape):
    """A writer took the lock after the last purge and exited without writing: the record
    file is gone and its lock stays. The next purge takes that lock and removes it."""
    from alr_emit import sink as sink_mod

    sink = sink_of(home)
    lock = sink_mod.sink_lock_path(sink)
    with sink_mod.exclusive_lock(lock):       # the writer: took the lock, wrote nothing
        pass
    assert lock.exists() and not sink.exists()
    if shape == "nt":
        _windows_shaped(monkeypatch, lock)
    code, out = run("uninstall", "hermes", "--home", str(home), "--purge")
    assert code == 0 and "nothing changed" in out and lock.exists()          # a preview
    code, out = run("uninstall", "hermes", "--home", str(home), "--purge", "--yes")
    assert code == 0, out
    assert not lock.exists() and not sink.exists()


@pytest.mark.parametrize("shape", ["posix", "nt"])
def test_a_left_lock_another_holder_has_is_never_removed(home, monkeypatch, shape):
    import threading

    from alr_emit import sink as sink_mod

    sink = sink_of(home)
    lock = sink_mod.sink_lock_path(sink)
    with sink_mod.exclusive_lock(lock):
        pass
    if shape == "nt":
        _windows_shaped(monkeypatch, lock)
    held, release = threading.Event(), threading.Event()

    def hold():
        with sink_mod.exclusive_lock(lock):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert held.wait(10)
        code, out = run("uninstall", "hermes", "--home", str(home), "--purge", "--yes")
        assert code == 0, out
        assert lock.exists()                  # in use: the holder keeps its lock
    finally:
        release.set()
        holder.join(10)


def test_where_an_open_file_cannot_be_unlinked_the_lock_goes_once_released(home, monkeypatch):
    """Windows cannot unlink a file a handle has open, so the lock file cannot go while
    the purge holds it: there it goes once the lock is released and closed. The
    simulation refuses to unlink the lock while it is held, as Windows does."""
    from alr_emit import purge
    from alr_emit import sink as sink_mod

    sink = sink_of(home)
    sink.write_bytes(line("hermes", 1))
    lock = sink_mod.sink_lock_path(sink)
    real_unlink = os.unlink

    def windows_unlink(path, *args, **kwargs):
        if os.fspath(path) == str(lock) and sink_mod._held_key(lock) in sink_mod._HELD:
            raise PermissionError(13, "The process cannot access the file because it is "
                                  "being used by another process", str(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(purge, "_UNLINK_WHILE_OPEN", False, raising=False)
    monkeypatch.setattr(os, "unlink", windows_unlink)
    code, _ = run("uninstall", "hermes", "--home", str(home), "--purge", "--yes")
    assert code == 0 and not sink.exists() and not lock.exists()


# --- appends from other harnesses while a purge rewrites the file ----------

def _hermes_append(sink):
    from alr_emit.adapters.hermes import AlrEmitObserver

    obs = AlrEmitObserver(agent_id="test-agent", record_sink=sink)
    obs.capture_api_usage(turn_id="t1", session_id="hermes-s1", usage={"input_tokens": 3})
    obs.flush_turn(turn_id="t1", session_id="hermes-s1")


def _sdk_append(sink):
    from alr_emit.adapters.sdk import record_from_sdk_usage

    record_from_sdk_usage({"input_tokens": 3, "output_tokens": 1}, model="m",
                          request_id="sdk-req1", sink=sink)


def _grok_append(sink):
    from alr_emit.adapters.grok import record_from_grok_json

    record_from_grok_json({"sessionId": "grok-s1", "usage": {"input_tokens": 3}}, sink=sink)


APPENDERS = {"hermes": (_hermes_append, "hermes"), "sdk": (_sdk_append, "anthropic-sdk"),
             "grok": (_grok_append, "grok-cli")}


@pytest.mark.parametrize("which", sorted(APPENDERS))
def test_an_append_during_a_purge_rewrite_survives(home, monkeypatch, which):
    """The purge is held between its read and its rename while another harness
    appends; the append must land in the file the purge leaves, not be lost."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from alr_emit import purge
    from alr_emit import sink as sink_mod

    append, harness = APPENDERS[which]
    path = sink_of(home)
    path.write_bytes(line("claude-code", 1) + line("grok-cli", 7) + line("claude-code", 2))
    writer = sink_mod.JsonlSink(path)

    # ``ready`` is set once the appender has either reached the sink lock or
    # finished its append, whichever comes first: the purge then goes on.
    # The purge runs in this thread; the append in the pool's one thread.
    ready = threading.Event()
    purger = threading.current_thread()
    real_lock = sink_mod.exclusive_lock

    def watched_lock(lock_path, timeout=None):
        if threading.current_thread() is not purger:
            ready.set()
        return real_lock(lock_path, timeout)

    monkeypatch.setattr(sink_mod, "exclusive_lock", watched_lock)

    def run_append():
        try:
            append(writer)
        finally:
            ready.set()

    pool = ThreadPoolExecutor(max_workers=1)
    appended = []

    def hold(tmp):
        appended.append(pool.submit(run_append))
        assert ready.wait(10), "the appender neither appended nor reached the lock"

    try:
        deleted = purge.carry_out(path, purge.record_names("claude-code"), before_replace=hold)
        appended[0].result(timeout=10)       # re-raises an error of the append
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    assert deleted == 2
    docs = [json.loads(raw) for raw in path.read_bytes().splitlines() if raw.strip()]
    assert [d["harness"] for d in docs] == ["grok-cli", harness]
    assert docs[0]["alr_id"] == "grok-cli-7"


def test_a_record_without_a_harness_field_is_never_purged(home):
    sink = sink_of(home)
    bare = json.dumps({"alr_schema": "alr/0.1", "alr_id": "bare-1",
                       "request_id": "bare-req1"}).encode() + b"\n"
    sink.write_bytes(line("claude-code", 1) + bare + line("hermes", 1))
    for harness in ("claude-code", "hermes", "grok", "claude-sdk"):
        code, _ = run("uninstall", harness, "--home", str(home), "--purge", "--yes")
        assert code == 0
    assert sink.read_bytes() == bare


CRASH_CHILD = """
import os, signal, sys
from pathlib import Path
from alr_emit import purge

def die(tmp):
    os.kill(os.getpid(), signal.SIGKILL)

purge.carry_out(Path(sys.argv[1]), purge.record_names("claude-code"), before_replace=die)
"""


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX process groups")
def test_a_purge_killed_before_its_rename_leaves_the_file_intact(home, tmp_path):
    """The child is killed after writing its temp file and before the rename:
    the record file is unchanged, and the next purge clears the stale temp."""
    import subprocess
    import sys
    from pathlib import Path

    from alr_emit import purge

    sink = sink_of(home)
    body = line("claude-code", 1) + line("grok-cli", 1) + line("claude-code", 2)
    sink.write_bytes(body)
    # The child purges the file it is named; the test home guard starts no child
    # without ALR_EMIT_HOME and ALR_EMIT_SINK, so it gets scratch ones it never uses.
    env = {**os.environ,
           "ALR_EMIT_HOME": str(tmp_path / "child-emit-home"),
           "ALR_EMIT_SINK": str(tmp_path / "child-unused.jsonl"),
           "PYTHONPATH": os.pathsep.join([str(Path(purge.__file__).parents[1]),
                                          os.environ.get("PYTHONPATH", "")])}
    child = subprocess.Popen([sys.executable, "-c", CRASH_CHILD, str(sink)], env=env,
                             stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        code = child.wait(timeout=60)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=10)
    assert code == -signal.SIGKILL
    assert sink.read_bytes() == body
    stale = [p for p in sink.parent.iterdir() if p.name.endswith(".tmp")]
    assert len(stale) == 1 and stale[0].read_bytes() == line("grok-cli", 1)
    # a file that only looks like a temp file is not one of ours: it stays
    lookalike = sink.parent / "records.jsonl.keep.tmp"
    lookalike.write_bytes(b"x")
    # a longer name that merely begins like one of ours is not ours either
    longer = sink.parent / (stale[0].name + ".bak")
    longer.write_bytes(b"y")

    assert purge.carry_out(sink, purge.record_names("claude-code")) == 2
    assert sink.read_bytes() == line("grok-cli", 1)
    assert {p.name for p in sink.parent.iterdir()} == {
        "records.jsonl", "records.jsonl.keep.tmp", longer.name, "records.jsonl.lock"}


try:
    import fcntl
except ImportError:  # not POSIX
    fcntl = None


@pytest.mark.skipif(fcntl is None, reason="flock")
def test_purging_the_last_harness_leaves_no_two_lock_window(home, monkeypatch):
    """A writer blocked on the old lock file while the last harness is purged
    must hold the lock file that exists afterwards, so a later writer waits."""
    import threading
    import types

    from alr_emit import purge
    from alr_emit import sink as sink_mod

    path = sink_of(home)
    path.write_bytes(line("claude-code", 1))
    lock_path = path.with_name(path.name + ".lock")
    real = sink_mod.fcntl
    waiting, inside, proceed = threading.Event(), threading.Event(), threading.Event()

    def flock(fd, op):
        if threading.current_thread() is writer and op & real.LOCK_EX:
            waiting.set()          # its lock file is open: it is about to block on it
        return real.flock(fd, op)

    monkeypatch.setattr(sink_mod, "fcntl", types.SimpleNamespace(
        LOCK_EX=real.LOCK_EX, LOCK_NB=real.LOCK_NB, LOCK_UN=real.LOCK_UN, flock=flock))

    def hold():
        with sink_mod.JsonlSink(path).locked():
            inside.set()
            proceed.wait(30)

    writer = threading.Thread(target=hold, daemon=True)

    def start_writer(_):
        writer.start()
        assert waiting.wait(10)

    try:
        assert purge.carry_out(path, purge.record_names("claude-code"),
                               before_replace=start_writer) == 1
        assert inside.wait(10)
        assert not path.exists()
        with open(lock_path, "a") as fh, pytest.raises(BlockingIOError):   # a later writer
            real.flock(fh.fileno(), real.LOCK_EX | real.LOCK_NB)
    finally:
        proceed.set()
        writer.join(10)
    assert not writer.is_alive()


def test_record_names_follow_the_adapters_own_constants(monkeypatch):
    from alr_emit import kit, purge
    from alr_emit.adapters import claude_code, grok, grok_tui, hermes, sdk

    assert purge.record_names("claude-code") == (claude_code.HARNESS,)
    assert purge.record_names("grok") == (grok.HARNESS,) == (grok_tui.HARNESS,)
    assert purge.record_names("claude-sdk") == (sdk.HARNESS,)
    assert purge.record_names("hermes") == (hermes.HARNESS,)
    assert all(purge.record_names(name) for name in kit.HARNESSES)   # none is left out
    assert purge.record_names("no-such-harness") == ()
    monkeypatch.setattr(sdk, "HARNESS", "renamed-sdk")
    assert purge.record_names("claude-sdk") == ("renamed-sdk",)


def test_the_docs_say_what_purge_deletes():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    readme = " ".join((root / "README.md").read_text(encoding="utf-8").split())
    try_md = " ".join((root / "kit" / "TRY.md").read_text(encoding="utf-8").split())
    assert "deletes the record file and its lock" not in readme
    assert "`--purge` deletes only the named harness's records" in readme
    assert "Without `--yes` it previews" in readme
    assert "It refuses, changing nothing" not in readme
    assert "is never deleted, since that line might be another harness's record" in readme
    assert "`<file>:<line>: kept, <reason>; alr check lists it`" in readme
    assert "The file (and its lock) is removed only when nothing but blank lines" in readme
    assert "deletes only the named harness's records" in try_md
    assert "removes the file only when it would be empty" in try_md
    # the rule is the strict reader's, not alr check's, and it covers amendments
    reasons = ("a repeated key, a number that is not finite, nested too deeply, not valid UTF-8, "
               "text that is not valid Unicode, not JSON, not a JSON object")
    for doc in (readme, try_md):
        assert "A line `alr check` refuses" not in doc
        assert f"line the purge cannot read ({reasons}) is never deleted" in doc
        assert "but `alr check` judges schema-invalid" in doc and "is judged like any other line" in doc
        assert "no readable kept record owns stays" in doc
    assert "`<file>:<line>: kept, owner unknown (a line here could not be read)`" in readme
    assert "owner unknown (a line here could not be read); alr check lists it" not in readme


@pytest.mark.skipif(not hasattr(os, "fork") or os.name == "nt", reason="needs POSIX fork")
def test_a_forked_child_does_not_inherit_a_held_lock(tmp_path):
    """The re-entrancy table is per process: a child forked from the holding
    thread is refused a lock its parent holds, not let in."""
    import time

    from alr_emit import sink as sink_mod

    if not sink_mod.LOCK_AVAILABLE:
        pytest.skip("no file locking here")
    lock_path = tmp_path / "records.jsonl.lock"
    with sink_mod.exclusive_lock(lock_path):
        pid = os.fork()
        if pid == 0:   # child: the lock check only, then leave at once
            code = 2                               # any other error
            try:
                with sink_mod.exclusive_lock(lock_path, timeout=0):
                    code = 1                       # walked in: wrong
            except sink_mod.SinkLockTimeout:
                code = 0                           # refused: right
            finally:
                os._exit(code)
        status = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.02)
        else:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            pytest.fail("forked child did not finish")
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs POSIX symlinks")
def test_a_symlinked_record_file_is_purged_in_place_and_stays_a_link(home, tmp_path):
    real_dir = tmp_path / "elsewhere"
    real_dir.mkdir()
    target = real_dir / "store.jsonl"
    keep = line("grok-cli", 1)
    target.write_bytes(line("claude-code", 1) + keep + line("claude-code", 2))
    link = sink_of(home)
    link.symlink_to(target)

    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "2 records deleted" in out
    assert link.is_symlink() and os.readlink(link) == str(target)
    assert not target.is_symlink() and target.read_bytes() == keep
    assert link.read_bytes() == keep
    assert sorted(p.name for p in real_dir.iterdir()) == ["store.jsonl", "store.jsonl.lock"]
    assert sorted(p.name for p in link.parent.iterdir()) == ["records.jsonl"]   # no lock at the link


# --- one lock per store, whichever configured path reaches it -------------

needs_links = pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt",
                                 reason="needs POSIX symlinks")


def _linked_store(tmp_path):
    """A record file in one directory and a symlink to it in another."""
    real_dir, link_dir = tmp_path / "real", tmp_path / "configured"
    real_dir.mkdir()
    link_dir.mkdir()
    target = real_dir / "store.jsonl"
    target.write_bytes(line("claude-code", 1) + line("grok-cli", 7) + line("claude-code", 2))
    link = link_dir / "records.jsonl"
    link.symlink_to(target)
    return link, target


@needs_links
def test_a_symlink_and_its_target_name_one_lock_beside_the_target(tmp_path):
    from alr_emit import sink as sink_mod

    link, target = _linked_store(tmp_path)
    expected = target.with_name("store.jsonl.lock")
    assert sink_mod.JsonlSink(link).lock_path == expected
    assert sink_mod.JsonlSink(target).lock_path == expected
    assert sink_mod.sink_lock_path(link) == expected

    # a store that does not exist yet: its existing parents are resolved
    real_parent = tmp_path / "parent"
    real_parent.mkdir()
    (tmp_path / "via").symlink_to(real_parent, target_is_directory=True)
    missing = tmp_path / "via" / "new" / "records.jsonl"
    assert sink_mod.JsonlSink(missing).lock_path == real_parent / "new" / "records.jsonl.lock"

    # a dangling link: the lock is named beside the target it names, but a
    # writer refuses the link (into an existing directory too) and creates
    # nothing, neither the target, its lock, nor a file at the link
    from alr_emit import atomicfile
    gone = tmp_path / "real" / "later.jsonl"
    dangling = tmp_path / "configured" / "later.jsonl"
    dangling.symlink_to(gone)
    writer = sink_mod.JsonlSink(dangling)
    assert writer.lock_path == gone.with_name("later.jsonl.lock")
    with pytest.raises(atomicfile.DanglingLink):
        writer({"alr_schema": "x/1"})
    with pytest.raises(atomicfile.DanglingLink):
        with writer.locked():
            pass
    assert dangling.is_symlink() and not gone.exists()
    assert not gone.with_name("later.jsonl.lock").exists()
    assert not (tmp_path / "configured" / "later.jsonl.lock").exists()


@needs_links
def test_a_lock_held_through_a_link_excludes_a_writer_of_the_target(tmp_path):
    """Another thread is refused through either path; the holding thread
    re-enters through either path at once."""
    import threading

    from alr_emit import sink as sink_mod

    if not sink_mod.LOCK_AVAILABLE:
        pytest.skip("no file locking here")
    link, target = _linked_store(tmp_path)
    for held, other in ((link, target), (target, link)):
        outcome = []

        def try_other(other=other, outcome=outcome):
            try:
                with sink_mod.JsonlSink(other).locked(timeout=0):
                    outcome.append("walked in")
            except sink_mod.SinkLockTimeout:
                outcome.append("refused")

        with sink_mod.JsonlSink(held).locked():
            sink_mod.JsonlSink(other)({"alr_schema": "x/1"})   # nested: no self-deadlock
            t = threading.Thread(target=try_other, daemon=True)
            t.start()
            t.join(10)
        assert not t.is_alive() and outcome == ["refused"]
    assert target.read_bytes().count(b'{"alr_schema":"x/1"}\n') == 2


@needs_links
@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs POSIX fork")
def test_a_forked_child_is_refused_the_target_lock_its_parent_holds_via_a_link(tmp_path):
    import time

    from alr_emit import sink as sink_mod

    if not sink_mod.LOCK_AVAILABLE:
        pytest.skip("no file locking here")
    link, target = _linked_store(tmp_path)
    with sink_mod.JsonlSink(link).locked():
        pid = os.fork()
        if pid == 0:   # child: the lock check only, then leave at once
            code = 2
            try:
                with sink_mod.JsonlSink(target).locked(timeout=0):
                    code = 1                       # walked in: wrong
            except sink_mod.SinkLockTimeout:
                code = 0                           # refused: right
            finally:
                os._exit(code)
        status = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.02)
        else:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            pytest.fail("forked child did not finish")
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0


PURGE_CHILD = """
import sys
from pathlib import Path
from alr_emit import purge

def hold(tmp):
    print("held", flush=True)          # read done, rename not yet: hold here
    sys.stdin.readline()               # until the parent says go

n = purge.carry_out(Path(sys.argv[1]), purge.record_names("claude-code"), before_replace=hold)
print(f"deleted {n}", flush=True)
"""

APPEND_CHILD = """
import fcntl, sys, types
from alr_emit import sink

real = sink.fcntl

def flock(fd, op):
    # Say whether the append's lock is free or held, then take it as usual.
    if op == real.LOCK_EX:
        try:
            real.flock(fd, real.LOCK_EX | real.LOCK_NB)
            print("free", flush=True)
            return None
        except BlockingIOError:
            print("blocked", flush=True)
    return real.flock(fd, op)

sink.fcntl = types.SimpleNamespace(LOCK_EX=real.LOCK_EX, LOCK_NB=real.LOCK_NB,
                                   LOCK_UN=real.LOCK_UN, flock=flock)
sink.JsonlSink(sys.argv[1])({"alr_schema": "alr/0.1", "alr_id": "grok-tui-1",
                             "request_id": "grok-tui-req1", "harness": "grok-tui"})
print("appended", flush=True)
"""


def _read_line(proc, timeout=30):
    """One line of ``proc``'s stdout, waiting at most ``timeout`` seconds."""
    import selectors

    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        if not sel.select(timeout):
            raise AssertionError("child said nothing in time")
    return proc.stdout.readline().strip()


@needs_links
@pytest.mark.skipif(fcntl is None or not hasattr(os, "killpg"), reason="flock, process groups")
@pytest.mark.parametrize("purge_via,append_via", [("link", "target"), ("target", "link")])
def test_an_append_through_the_other_path_during_a_purge_in_another_process_survives(
        tmp_path, purge_via, append_via):
    """Two processes, two configured paths to one store: the purge is held
    between its read and its rename while the other process appends. The
    append must wait on the same lock and land in the file the purge leaves."""
    import subprocess
    import sys
    from pathlib import Path

    from alr_emit import purge

    link, target = _linked_store(tmp_path)
    paths = {"link": link, "target": target}
    env = {**os.environ, "HOME": str(tmp_path / "home"),
           "PYTHONPATH": os.pathsep.join([str(Path(purge.__file__).parents[1]),
                                          os.environ.get("PYTHONPATH", "")])}
    # Each child is named its path; the test home guard starts no child without
    # ALR_EMIT_SINK, so it gets a scratch one it never uses.
    env["ALR_EMIT_SINK"] = str(tmp_path / "child-unused.jsonl")
    children = []

    def start(script, path):
        child = subprocess.Popen([sys.executable, "-c", script, str(path)], env=env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace", start_new_session=True)
        children.append(child)
        return child

    try:
        purger = start(PURGE_CHILD, paths[purge_via])
        assert _read_line(purger) == "held"
        appender = start(APPEND_CHILD, paths[append_via])
        said = _read_line(appender)
        if said == "free":                    # not excluded: let it finish first
            assert _read_line(appender) == "appended"
        purger.stdin.write("go\n")
        purger.stdin.flush()
        assert _read_line(purger) == "deleted 2"
        if said == "blocked":
            assert _read_line(appender) == "appended"
        assert purger.wait(timeout=30) == 0 and appender.wait(timeout=30) == 0
    finally:
        for child in children:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=10)
            for stream in (child.stdin, child.stdout):
                if stream:
                    stream.close()
    assert said == "blocked", "the append took a different lock from the purge's"
    assert link.is_symlink() and os.readlink(link) == str(target)
    docs = [json.loads(raw) for raw in target.read_bytes().splitlines() if raw.strip()]
    assert [d["alr_id"] for d in docs] == ["grok-cli-7", "grok-tui-1"]


@needs_links
def test_a_symlinked_default_and_its_log_dir_target_are_previewed_once(home, tmp_path):
    from alr_emit import kit
    from alr_emit import sink as sink_mod

    store_dir = tmp_path / "records"
    store_dir.mkdir()
    target = store_dir / "records.jsonl"
    target.write_bytes(line("claude-code", 1) + line("grok-cli", 1) + line("claude-code", 2))
    sink_of(home).symlink_to(target)
    cfg = tmp_path / "xdg" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text(f'log_dir = "{store_dir.as_posix()}"\n', encoding="utf-8")
    with sink_mod.JsonlSink(target).locked():
        pass   # the lock file exists, so it is listed too

    listed = kit.purge_paths(home, {k: v for k, v in os.environ.items() if k != "ALR_EMIT_SINK"})
    assert listed == [sink_of(home), store_dir / "records.jsonl.lock"]

    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge")
    assert code == 0 and out.count("delete 2 documents of claude-code") == 1
    code, out = run("uninstall", "claude-code", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "2 records deleted" in out
    assert target.read_bytes() == line("grok-cli", 1)


@needs_links
def test_purging_the_last_harness_through_a_link_leaves_the_link_dangling(home, tmp_path):
    """The target and its lock go; the link stays, dangling, and no lock is
    left on either side. The next append through the dangling link is
    refused and creates nothing on either side."""
    from alr_emit import atomicfile
    from alr_emit import sink as sink_mod

    real_dir = tmp_path / "elsewhere"
    real_dir.mkdir()
    target = real_dir / "store.jsonl"
    target.write_bytes(line("hermes", 1))
    link = sink_of(home)
    link.symlink_to(target)
    with sink_mod.JsonlSink(target).locked():
        pass   # a writer of the target took the lock: its file exists

    code, out = run("uninstall", "hermes", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "1 records deleted" in out
    assert link.is_symlink() and os.readlink(link) == str(target) and not link.exists()
    assert list(real_dir.iterdir()) == []                         # target and its lock gone
    assert sorted(p.name for p in link.parent.iterdir()) == ["records.jsonl"]   # only the link

    with pytest.raises(atomicfile.DanglingLink):
        sink_mod.JsonlSink(link)({"alr_schema": "x/1"})
    assert link.is_symlink() and not target.exists()
    assert list(real_dir.iterdir()) == []
    assert sorted(p.name for p in link.parent.iterdir()) == ["records.jsonl"]
