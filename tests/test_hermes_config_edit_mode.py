"""Uninstall's Hermes config.yaml edit is atomic, keeps the file's mode and
uses no fixed temp name."""

from __future__ import annotations

import io
import os
import stat

import pytest

from alr_emit import kit

CONFIG = "model: x\nplugins:\n  enabled: []\n  disabled:\n  - alr-emit\n  - other\n"
EDITED = "model: x\nplugins:\n  enabled: []\n  disabled:\n  - other\n"


def _target(tmp_path, mode=None):
    target = tmp_path / "hermes"
    target.mkdir()
    config = target / "config.yaml"
    config.write_bytes(CONFIG.encode("utf-8"))
    if mode is not None:
        os.chmod(config, mode)
    return target, config


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_a_0600_config_stays_0600(tmp_path):
    old = os.umask(0o022)
    try:
        target, config = _target(tmp_path, 0o600)
        kit._drop_from_disabled(target, io.StringIO())
    finally:
        os.umask(old)
    assert config.read_text(encoding="utf-8") == EDITED
    assert stat.S_IMODE(os.stat(config).st_mode) == 0o600


def test_no_fixed_temp_name_is_used(tmp_path):
    target, config = _target(tmp_path)
    planted = target / "config.yaml.alr-tmp"
    planted.write_text("planted", encoding="utf-8")
    out = io.StringIO()
    kit._drop_from_disabled(target, out)
    assert "removed alr-emit from plugins.disabled" in out.getvalue()
    assert config.read_text(encoding="utf-8") == EDITED
    assert planted.read_text(encoding="utf-8") == "planted"
    leftovers = sorted(p.name for p in target.iterdir()
                       if p.name != "config.yaml" and ".alr-backup-" not in p.name)
    assert leftovers == ["config.yaml.alr-tmp"]


def test_the_edit_goes_through_the_shared_atomic_writer(tmp_path, monkeypatch):
    from alr_emit import atomicfile

    calls = []
    real = atomicfile.write_atomic
    monkeypatch.setattr(atomicfile, "write_atomic",
                        lambda path, data, **kw: (calls.append(path), real(path, data, **kw))[1])
    target, config = _target(tmp_path)
    kit._drop_from_disabled(target, io.StringIO())
    assert calls == [config]
