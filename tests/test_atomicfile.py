"""The shared atomic writer: same-directory random temp, fsync, replace; keep
the old mode or take the caller's; a live link is written at its target, a
dangling link is refused."""

from __future__ import annotations

import os
import stat
import tempfile

import pytest

from alr_emit import atomicfile

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes")


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _symlink_or_skip(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


@pytest.fixture
def umask_022():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def test_writes_new_and_replaces_existing(tmp_path):
    target = tmp_path / "f.txt"
    assert atomicfile.write_atomic(target, "one\n") == target
    assert target.read_bytes() == b"one\n"
    atomicfile.write_atomic(target, b"two\r\n")
    assert target.read_bytes() == b"two\r\n"   # no newline translation
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f.txt"]   # no temp left


@posix_only
def test_an_existing_file_keeps_its_mode(tmp_path, umask_022):
    target = tmp_path / "config.yaml"
    target.write_text("a: 1\n", encoding="utf-8")
    os.chmod(target, 0o600)
    atomicfile.write_atomic(target, "a: 2\n", mode=0o644)
    assert _mode(target) == 0o600
    os.chmod(target, 0o640)
    atomicfile.write_atomic(target, "a: 3\n")
    assert _mode(target) == 0o640


@posix_only
def test_a_new_file_takes_the_callers_mode(tmp_path, umask_022):
    target = tmp_path / "state.json"
    atomicfile.write_atomic(target, "{}\n", mode=0o600)
    assert _mode(target) == 0o600


@posix_only
def test_a_new_file_without_a_mode_takes_the_umask_default(tmp_path, umask_022):
    target = tmp_path / "export.csv"
    atomicfile.write_atomic(target, "x\n")
    assert _mode(target) == 0o644


def test_a_live_link_is_written_at_its_target_and_stays_a_link(tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "settings.json"
    _symlink_or_skip(link, real)
    written = atomicfile.write_atomic(link, '{"a": 1}')
    assert link.is_symlink()
    assert written == real.resolve()
    assert real.read_text(encoding="utf-8") == '{"a": 1}'


def test_a_dangling_link_is_refused(tmp_path):
    gone = tmp_path / "elsewhere" / "settings.json"
    link = tmp_path / "settings.json"
    _symlink_or_skip(link, gone)
    with pytest.raises(atomicfile.DanglingLink):
        atomicfile.write_atomic(link, "{}")
    assert not gone.exists()
    assert link.is_symlink()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]


def test_the_temp_name_is_random_and_in_the_same_directory(tmp_path, monkeypatch):
    seen = []
    real_mkstemp = tempfile.mkstemp

    def spy(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        seen.append((kwargs.get("dir"), name))
        return fd, name

    monkeypatch.setattr(atomicfile.tempfile, "mkstemp", spy)
    target = tmp_path / "f.txt"
    atomicfile.write_atomic(target, "a")
    atomicfile.write_atomic(target, "b")
    assert [os.path.dirname(name) for _, name in seen] == [str(tmp_path)] * 2
    assert all(d == target.parent for d, _ in seen)
    assert seen[0][1] != seen[1][1]
    assert not any(name.endswith(("f.txt.tmp", "f.txt.alr-tmp")) for _, name in seen)


def test_a_planted_file_at_a_fixed_temp_name_is_untouched(tmp_path):
    target = tmp_path / "f.txt"
    for fixed in ("f.txt.tmp", "f.txt.alr-tmp"):
        (tmp_path / fixed).write_text("planted", encoding="utf-8")
    atomicfile.write_atomic(target, "new")
    for fixed in ("f.txt.tmp", "f.txt.alr-tmp"):
        assert (tmp_path / fixed).read_text(encoding="utf-8") == "planted"


def test_a_failed_write_leaves_the_old_file_and_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "f.txt"
    target.write_text("old", encoding="utf-8")

    def boom(*_a, **_k):
        raise OSError("disk full (synthetic)")

    monkeypatch.setattr(atomicfile.os, "fsync", boom)
    with pytest.raises(OSError):
        atomicfile.write_atomic(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f.txt"]


def test_the_data_is_fsynced_before_the_replace(tmp_path, monkeypatch):
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(atomicfile.os, "fsync",
                        lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(atomicfile.os, "replace",
                        lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    atomicfile.write_atomic(tmp_path / "f.txt", "x")
    assert order == ["fsync", "replace"]
