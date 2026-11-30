"""The kit's state.json is written atomically and created 0600."""

from __future__ import annotations

import os
import stat

import pytest

from alr_emit import atomicfile, kit, paths


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_a_new_state_file_is_0600(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    old = os.umask(0o022)
    try:
        kit.save_state(tmp_path, {"k": {"written_sha256": "0" * 64}})
    finally:
        os.umask(old)
    path = paths.kit_dir(tmp_path) / "state.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert kit.load_state(tmp_path) == {"k": {"written_sha256": "0" * 64}}


def test_the_state_goes_through_the_shared_atomic_writer(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    calls = []
    real = atomicfile.write_atomic
    monkeypatch.setattr(atomicfile, "write_atomic",
                        lambda path, data, **kw: (calls.append((path, kw)), real(path, data, **kw))[1])
    kit.save_state(tmp_path, {"k": 1})
    assert calls == [(paths.kit_dir(tmp_path) / "state.json", {"mode": 0o600})]


def test_a_dangling_link_at_the_state_file_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    path = paths.kit_dir(tmp_path) / "state.json"
    path.parent.mkdir(parents=True)
    gone = tmp_path / "elsewhere" / "state.json"
    try:
        os.symlink(gone, path)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    with pytest.raises(atomicfile.DanglingLink):
        kit.save_state(tmp_path, {"k": 1})
    assert not gone.exists()
