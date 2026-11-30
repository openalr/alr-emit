"""The Grok emitter's purges.json is replaced atomically through a random
temp, never the fixed purges.json.tmp."""

from __future__ import annotations

import os

import pytest

from alr_emit import atomicfile
from alr_emit.adapters import grok_tui


@pytest.fixture
def env(tmp_path):
    return {"ALR_EMIT_HOME": str(tmp_path / "emit"), "HOME": str(tmp_path / "home")}


def test_a_planted_link_at_the_fixed_temp_is_never_followed(tmp_path, env):
    target = grok_tui._purges_path(env)
    target.parent.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    try:
        os.symlink(victim, target.with_name(target.name + ".tmp"))
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    records = tmp_path / "records.jsonl"
    grok_tui.note_purged(records, env, when="2026-01-02T03:04:05.000000Z")
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert grok_tui.purged_at(records, env) is not None


def test_purges_go_through_the_shared_atomic_writer(tmp_path, env, monkeypatch):
    calls = []
    real = atomicfile.write_atomic
    monkeypatch.setattr(atomicfile, "write_atomic",
                        lambda path, data, **kw: (calls.append(path), real(path, data, **kw))[1])
    grok_tui.note_purged(tmp_path / "records.jsonl", env, when="2026-01-02T03:04:05.000000Z")
    assert calls == [grok_tui._purges_path(env)]
    assert not grok_tui._purges_path(env).with_name("purges.json.tmp").exists()
