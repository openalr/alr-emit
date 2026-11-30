"""The record file and the session journals are created private: a new file
0600 in new 0700 directories, never through a link; an existing file keeps
its mode."""

from __future__ import annotations

import os
import stat

import pytest

from alr_emit.session import SessionStore
from alr_emit.sink import JsonlSink

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
DOC = {"alr_version": "0.1", "request_id": "r-1", "alr_id": "a-1"}


@pytest.fixture
def umask_022():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def _mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def _store(tmp_path):
    return SessionStore("claude-code", "sess-1", {"ALR_EMIT_HOME": str(tmp_path / "emit"),
                                                  "HOME": str(tmp_path / "home")})


def _symlink_or_skip(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


@posix_only
def test_a_new_record_file_is_0600_in_new_0700_dirs(tmp_path, umask_022):
    path = tmp_path / "a" / "b" / "records.jsonl"
    JsonlSink(path)(DOC)
    assert _mode(path) == 0o600
    assert _mode(tmp_path / "a") == 0o700
    assert _mode(tmp_path / "a" / "b") == 0o700


@posix_only
@pytest.mark.parametrize("journal", ["turns_path", "changes_path"])
def test_a_new_journal_is_0600_in_new_0700_dirs(tmp_path, umask_022, journal):
    store = _store(tmp_path)
    if journal == "turns_path":
        store.append_turn({"turn": 1})
    else:
        store.append_change({"change": 1})
    path = getattr(store, journal)
    assert _mode(path) == 0o600
    d = store.dir
    while d != tmp_path / "emit":
        assert _mode(d) == 0o700, d
        d = d.parent
    assert _mode(tmp_path / "emit") == 0o700


@posix_only
def test_an_existing_record_file_keeps_its_mode(tmp_path, umask_022):
    path = tmp_path / "records.jsonl"
    path.write_text("", encoding="utf-8")
    os.chmod(path, 0o644)
    JsonlSink(path)(DOC)
    assert _mode(path) == 0o644
    assert path.read_text(encoding="utf-8").count("\n") == 1


@posix_only
def test_an_existing_journal_keeps_its_mode(tmp_path, umask_022):
    store = _store(tmp_path)
    store.dir.mkdir(parents=True)
    store.turns_path.write_text("", encoding="utf-8")
    os.chmod(store.turns_path, 0o644)
    store.append_turn({"turn": 1})
    assert _mode(store.turns_path) == 0o644


def test_a_link_at_a_new_journal_path_is_refused(tmp_path):
    store = _store(tmp_path)
    store.dir.mkdir(parents=True)
    target = tmp_path / "elsewhere.jsonl"
    _symlink_or_skip(store.turns_path, target)
    with pytest.raises(OSError):
        store.append_turn({"turn": 1})
    assert not target.exists()


def test_a_link_at_a_new_changes_journal_is_refused(tmp_path):
    store = _store(tmp_path)
    store.dir.mkdir(parents=True)
    target = tmp_path / "elsewhere.jsonl"
    _symlink_or_skip(store.changes_path, target)
    with pytest.raises(OSError):
        store.append_change({"change": 1})
    assert not target.exists()


@posix_only
def test_a_configured_link_to_a_new_record_file_is_refused(tmp_path, umask_022):
    """A configured link whose record file does not exist yet is dangling:
    it is refused, and no file (and no lock) is made at its target, even in
    the target's existing directory. A link to a LIVE file is appended to."""
    from alr_emit import atomicfile

    (tmp_path / "real").mkdir()
    target = tmp_path / "real" / "records.jsonl"
    path = tmp_path / "records.jsonl"
    _symlink_or_skip(path, target)
    with pytest.raises(atomicfile.DanglingLink):
        JsonlSink(path)(DOC)
    assert path.is_symlink()
    assert list((tmp_path / "real").iterdir()) == []
