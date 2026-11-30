"""The kit's apply() writes every target atomically through the shared writer:
the old mode is kept, a live link stays a link, a dangling link is refused."""

from __future__ import annotations

import os
import stat

import pytest

from alr_emit import atomicfile, kit

BEFORE = '{"hooks": {}}\n'
AFTER = '{"hooks": {"Stop": []}}\n'


def _plan(path, before, after=AFTER):
    return kit.Plan("claude-code", "install", [kit.Change(path, before, after, "edit settings")])


def _symlink_or_skip(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


def test_a_dangling_link_is_refused_and_nothing_is_created(tmp_path):
    gone = tmp_path / "dotfiles" / "settings.json"
    link = tmp_path / "settings.json"
    _symlink_or_skip(link, gone)
    with pytest.raises(kit.KitError, match="symbolic link to a missing file"):
        kit.apply(_plan(link, None))
    assert not gone.exists() and not gone.parent.exists()
    assert link.is_symlink()


def test_a_live_link_is_written_at_its_target_and_stays_a_link(tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_bytes(BEFORE.encode("utf-8"))
    link = tmp_path / "settings.json"
    _symlink_or_skip(link, real)
    kit.apply(_plan(link, BEFORE))
    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == AFTER


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_an_existing_target_keeps_its_mode(tmp_path):
    path = tmp_path / "settings.json"
    path.write_bytes(BEFORE.encode("utf-8"))
    os.chmod(path, 0o600)
    kit.apply(_plan(path, BEFORE))
    assert path.read_text(encoding="utf-8") == AFTER
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_every_target_write_goes_through_the_shared_atomic_writer(tmp_path, monkeypatch):
    calls = []
    real = atomicfile.write_atomic
    monkeypatch.setattr(atomicfile, "write_atomic",
                        lambda path, data, **kw: (calls.append(path), real(path, data, **kw))[1])
    new = tmp_path / "new" / "settings.json"
    old = tmp_path / "settings.json"
    old.write_bytes(BEFORE.encode("utf-8"))
    plan = kit.Plan("claude-code", "install", [kit.Change(new, None, AFTER, "create"),
                                               kit.Change(old, BEFORE, AFTER, "edit")])
    kit.apply(plan)
    assert calls == [new, old]
    assert new.read_text(encoding="utf-8") == AFTER
