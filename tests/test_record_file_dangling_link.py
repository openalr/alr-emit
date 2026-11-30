"""A dangling link at the record path is refused, not followed, whatever
the state of the directory it names (missing or existing): no directories,
no record file and no lock file are made where it points. The refusal is
one check (``sink.refuse_dangling_link``) made before any lock or mkdir, by
``JsonlSink.locked()`` and ``append_line`` alike, so a writer that takes the
lock first (the backfills and the outbox flush) is refused just the same.
A configured link to a LIVE record file keeps working."""

from __future__ import annotations

import argparse
import os

import pytest

from alr_emit import atomicfile, commands, taghook
from alr_emit.adapters import claude_code, grok_tui
from alr_emit.otel_ctl import is_posix
from alr_emit.record import build_record
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli

DOC = {"alr_version": "0.1", "request_id": "r-1", "alr_id": "a-1"}

SHAPES = ("missing-directory", "existing-directory")
HARNESSES = (taghook.CLAUDE_HARNESS, taghook.GROK_HARNESS, taghook.HERMES_HARNESS)
MOVE = ("alr-tag", "move task:a task:b turn 1 wrong task")
MOVE_SID = "5e551011-0000-4000-8000-00000000d1e1"


def _symlink_or_skip(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


def _tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _dangling(tmp_path, shape):
    """A record path that is a dangling link: into a missing directory, or
    into an existing, empty one. Returns the link."""
    there = tmp_path / "there"
    if shape == "existing-directory":
        there.mkdir()
        target = there / "records.jsonl"
    else:
        target = there / "deep" / "records.jsonl"
    configured = tmp_path / "configured"
    configured.mkdir()
    link = configured / "records.jsonl"
    _symlink_or_skip(link, target)
    return link


def _nothing_made(tmp_path, before, link):
    assert _tree(tmp_path) == before
    assert os.path.islink(link) and not os.path.exists(link)
    there = tmp_path / "there"
    assert not there.exists() or list(there.iterdir()) == []


@pytest.mark.parametrize("shape", SHAPES)
def test_an_append_through_a_dangling_link_is_refused(tmp_path, shape):
    link = _dangling(tmp_path, shape)
    before = _tree(tmp_path)
    with pytest.raises(atomicfile.DanglingLink):
        JsonlSink(link)(DOC)
    with pytest.raises(atomicfile.DanglingLink):
        JsonlSink(link).append_line('{"a":1}')
    _nothing_made(tmp_path, before, link)


@pytest.mark.parametrize("shape", SHAPES)
def test_taking_the_lock_through_a_dangling_link_is_refused(tmp_path, shape):
    link = _dangling(tmp_path, shape)
    before = _tree(tmp_path)
    entered = []
    with pytest.raises(atomicfile.DanglingLink):
        with JsonlSink(link).locked():
            entered.append(True)
    with pytest.raises(atomicfile.DanglingLink):
        with JsonlSink(link).locked(timeout=0):
            entered.append(True)
    assert entered == []
    _nothing_made(tmp_path, before, link)


@pytest.mark.parametrize("shape", SHAPES)
def test_the_lock_first_pattern_through_a_dangling_link_is_refused(tmp_path, shape):
    """An emitter holds ``locked()`` across its read and appends."""
    link = _dangling(tmp_path, shape)
    before = _tree(tmp_path)
    sink = JsonlSink(link)
    with pytest.raises(atomicfile.DanglingLink):
        with sink.locked():
            sink(DOC)
    _nothing_made(tmp_path, before, link)


@pytest.mark.parametrize("grain", (claude_code.GRAIN_TURN, claude_code.GRAIN_SESSION))
@pytest.mark.parametrize("shape", SHAPES)
def test_the_claude_code_backfill_through_a_dangling_link_is_refused(tmp_path, shape, grain):
    """``_backfill_turns`` (turn grain) and ``_backfill_main`` (session grain)
    both take ``sink.locked()`` before they read or append."""
    link = _dangling(tmp_path, shape)
    root = tmp_path / "transcripts"
    root.mkdir()
    before = _tree(tmp_path)
    args = argparse.Namespace(root=str(root), grain=grain, agent_id="agent-x",
                              cost_basis=None, cwd=None)
    with pytest.raises(atomicfile.DanglingLink):
        claude_code._backfill_main(args, JsonlSink(link))
    _nothing_made(tmp_path, before, link)


@pytest.mark.parametrize("shape", SHAPES)
def test_the_grok_backfill_through_a_dangling_link_is_refused(tmp_path, shape):
    link = _dangling(tmp_path, shape)
    home = tmp_path / "grok-home"
    (home / "sessions").mkdir(parents=True)
    before = _tree(tmp_path)
    args = argparse.Namespace(grok_home=str(home), include_purged=False, session=None,
                              since=None, all=True, agent_id="agent-x",
                              harness_version=None, cost_basis=None)
    with pytest.raises(atomicfile.DanglingLink):
        grok_tui._backfill_main(args, JsonlSink(link))
    _nothing_made(tmp_path, before, link)


@pytest.mark.parametrize("shape", SHAPES)
def test_the_outbox_flush_through_a_dangling_link_is_refused(tmp_path, shape):
    ctx = commands.Context(harness="claude-code", session_id="s-1", cwd=str(tmp_path),
                           who="tester", agent_id="agent-x")
    result = commands.run("/alr-tag set team:web", ctx)
    assert result is not None and result.records
    assert len(commands.pending(ctx)) == 1
    link = _dangling(tmp_path, shape)
    before = _tree(tmp_path)
    with pytest.raises(atomicfile.DanglingLink):
        commands.flush(ctx, JsonlSink(link))
    _nothing_made(tmp_path, before, link)
    assert len(commands.pending(ctx)) == 1   # still pending: nothing was sent


def test_a_link_to_a_live_record_file_is_still_appended_to(tmp_path):
    real = tmp_path / "store" / "records.jsonl"
    real.parent.mkdir()
    real.write_bytes(b"")
    link = tmp_path / "records.jsonl"
    _symlink_or_skip(link, real)
    JsonlSink(link)(DOC)
    sink = JsonlSink(link)
    with sink.locked():
        sink(DOC)
    assert real.read_bytes().count(b"\n") == 2
    assert os.path.islink(link)
    assert sorted(p.name for p in real.parent.iterdir()) == ["records.jsonl", "records.jsonl.lock"]


def _hook_env(tmp_path, monkeypatch, record_path):
    """A sandboxed session home whose record file is ``record_path``; the state lives
    under ``state/``, apart from the record path's directories."""
    home = tmp_path / "state" / "home"
    home.mkdir(parents=True)
    for key, value in {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state" / "x"),
                       "XDG_CONFIG_HOME": str(tmp_path / "state" / "config"),
                       "ALR_EMIT_HOME": str(tmp_path / "state" / "emit"),
                       "ALR_EMIT_SINK": str(record_path), "ALR_TAGGER": "tester"}.items():
        monkeypatch.setenv(key, value)
    return str(home)


def _move_answer(harness, cwd):
    """What the harness shows for ``/alr-tag move``: the hook's answer, which must be
    a named refusal (an exception here is the hook passing the prompt to the model)."""
    return taghook.answer(harness, MOVE_SID, MOVE, cwd=cwd)


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("shape", SHAPES)
def test_a_move_through_a_dangling_link_is_a_named_refusal(tmp_path, monkeypatch, shape,
                                                           harness):
    """The move takes the record file's lock before the session lock; through a dangling
    link it takes none and refuses by name, making nothing where the link points."""
    link = _dangling(tmp_path, shape)
    cwd = _hook_env(tmp_path, monkeypatch, link)
    text = _move_answer(harness, cwd)
    assert text.startswith("alr tags: refused (move_not_written): the record file ")
    assert "is a symbolic link to a missing file (refused, never followed)" in text
    assert sorted(os.listdir(link.parent)) == ["records.jsonl"]
    there = tmp_path / "there"
    assert not there.exists() or list(there.iterdir()) == []
    assert os.path.islink(link) and not os.path.exists(link)


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_move_with_no_record_file_yet_refuses_and_makes_nothing(tmp_path, monkeypatch,
                                                                   harness):
    """No lock file and no directory is made for a move that refuses "no records yet"."""
    path = tmp_path / "fresh" / "sub" / "records.jsonl"
    cwd = _hook_env(tmp_path, monkeypatch, path)
    text = _move_answer(harness, cwd)
    assert text.startswith("alr tags: refused (move_not_written): no records yet: ")
    assert not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_record_file_removed_before_the_lock_leaves_no_lock_file(tmp_path, monkeypatch,
                                                                   harness):
    """The record file goes between the move's exists check and its lock: the move refuses
    "no records yet" and the lock file it made is removed again."""
    store = tmp_path / "store"
    store.mkdir()
    path = store / "records.jsonl"
    record = build_record(request_id=f"{MOVE_SID}:t0001", agent_id="agent", outcome="ok",
                          finished_at="2026-11-06T10:00:01Z", cost_usd=0.01,
                          pricing_source="harness_reported", harness=harness,
                          session_id=MOVE_SID, turn_index=1, tags=["task:a"])
    JsonlSink(path)(commands.stamp_eager(record, 1))
    (store / "records.jsonl.lock").unlink(missing_ok=True)
    cwd = _hook_env(tmp_path, monkeypatch, path)
    real = JsonlSink.locked
    raced = []

    def racing(self, timeout=None):
        if not raced:                      # only the first lock: the outer one
            raced.append(self.path)
            path.unlink()
        return real(self, timeout)

    monkeypatch.setattr(JsonlSink, "locked", racing)
    text = _move_answer(harness, cwd)
    assert raced, "the move took no record-file lock"
    assert text.startswith("alr tags: refused (move_not_written): no records yet: ")
    assert os.listdir(store) == []


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_move_whose_lock_file_cannot_be_made_is_a_named_refusal(tmp_path, monkeypatch,
                                                                  harness):
    """A record file in a directory the user cannot write, no lock file yet: taking the
    lock raises PermissionError, refused move_not_written by name, nothing written."""
    if not is_posix() or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("needs a POSIX directory mode that binds this user")
    store = tmp_path / "ro"
    store.mkdir()
    path = store / "records.jsonl"
    record = build_record(request_id=f"{MOVE_SID}:t0001", agent_id="agent", outcome="ok",
                          finished_at="2026-11-06T10:00:01Z", cost_usd=0.01,
                          pricing_source="harness_reported", harness=harness,
                          session_id=MOVE_SID, turn_index=1, tags=["task:a"])
    JsonlSink(path)(commands.stamp_eager(record, 1))
    (store / "records.jsonl.lock").unlink(missing_ok=True)
    before = path.read_bytes()
    cwd = _hook_env(tmp_path, monkeypatch, path)
    os.chmod(store, 0o555)
    try:
        text = _move_answer(harness, cwd)
    finally:
        os.chmod(store, 0o755)
    assert text.startswith("alr tags: refused (move_not_written): the record file's lock "
                           "could not be taken (PermissionError in ")
    # one suffix, the one every refusal carries
    assert text.endswith("; nothing changed") and "nothing was written" not in text
    assert path.read_bytes() == before
    assert sorted(os.listdir(store)) == ["records.jsonl"]


# ------------------------------------------------------------- the shell's alr tag

SHELL_FORMS = (
    ("tag", f"{MOVE_SID}:t0001", "review:done"),
    ("tag", MOVE_SID, "--session", "--turns", "1", "--move", "task:a", "task:b",
     "--reason", "wrong task"),
    ("tag", MOVE_SID, "--session", "--turns", "1", "--move", "task:a", "task:b",
     "--reason", "wrong task", "--from-now"),
)


def _shell(argv, capsys):
    """``alr`` as the shell runs it: the exit code and stderr (a traceback fails here)."""
    import io

    code = cli.main(list(argv), io.StringIO())
    return code, capsys.readouterr().err


@pytest.mark.parametrize("argv", SHELL_FORMS)
@pytest.mark.parametrize("shape", SHAPES)
def test_the_shells_alr_tag_through_a_dangling_link_names_the_link(tmp_path, monkeypatch,
                                                                   capsys, shape, argv):
    link = _dangling(tmp_path, shape)
    _hook_env(tmp_path, monkeypatch, link)
    code, err = _shell(argv, capsys)
    assert code == 1
    assert err.startswith("alr: the record file ")
    assert "is a symbolic link to a missing file (refused, never followed)" in err
    assert not (tmp_path / "there").exists() or list((tmp_path / "there").iterdir()) == []


@pytest.mark.parametrize("argv", SHELL_FORMS)
def test_the_shells_alr_tag_with_a_lock_file_it_cannot_make_is_a_named_refusal(
        tmp_path, monkeypatch, capsys, argv):
    """A record file in a directory the user cannot write, no lock file yet: one
    ``alr: ...`` line naming why, never a traceback; nothing written."""
    if not is_posix() or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("needs a POSIX directory mode that binds this user")
    store = tmp_path / "ro"
    store.mkdir()
    path = store / "records.jsonl"
    cwd = _hook_env(tmp_path, monkeypatch, path)
    harness = taghook.CLAUDE_HARNESS
    record = build_record(request_id=f"{MOVE_SID}:t0001", agent_id="agent", outcome="ok",
                          finished_at="2026-11-06T10:00:01Z", cost_usd=0.01,
                          pricing_source="harness_reported", harness=harness,
                          session_id=MOVE_SID, turn_index=1, tags=["task:a"])
    JsonlSink(path)(commands.stamp_eager(record, 1))
    (store / "records.jsonl.lock").unlink(missing_ok=True)
    if "--from-now" in argv:   # the session has state here, as a from-now move needs
        commands.run("/alr-tag add task:a", commands.Context(
            harness=harness, session_id=MOVE_SID, cwd=cwd, who="tester"))
    before = path.read_bytes()
    os.chmod(store, 0o555)
    try:
        code, err = _shell(argv, capsys)
    finally:
        os.chmod(store, 0o755)
    assert code == 1, err
    assert err.startswith("alr: the record file's lock could not be taken (PermissionError in ")
    assert "Traceback" not in err
    assert path.read_bytes() == before
    assert sorted(os.listdir(store)) == ["records.jsonl"]
