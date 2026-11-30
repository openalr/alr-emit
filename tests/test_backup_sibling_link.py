"""The kit's recorded settings backup is used only when it is a regular file
beside the settings file: a correctly named sibling that is a symbolic link
(to a file outside, or dangling) is refused, so an uninstall never restores
bytes read through it.

Every file here is synthetic, under the test's own directory, and nothing is
spawned."""

from __future__ import annotations

import os

import pytest

from alr_emit import kit


def _settings(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    path = home / ".claude" / "settings.json"
    path.write_bytes(b'{"theme": "dark"}\n')
    return path


def test_a_regular_backup_sibling_is_used(tmp_path):
    path = _settings(tmp_path)
    backup = path.with_name(path.name + ".alr-backup-20261121")
    backup.write_bytes(b'{"theme": "light"}\n')
    assert kit.backup_of(path, str(backup)) == backup


def test_a_backup_sibling_that_links_outside_is_refused(tmp_path):
    path = _settings(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_bytes(b'{"SECRET": "OUTSIDE"}\n')
    backup = path.with_name(path.name + ".alr-backup-zz")
    try:
        os.symlink(outside, backup)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert kit.backup_of(path, str(backup)) is None
    assert outside.read_bytes() == b'{"SECRET": "OUTSIDE"}\n'
    assert os.path.islink(backup)                       # left as it is


def test_a_dangling_backup_sibling_link_is_refused(tmp_path):
    path = _settings(tmp_path)
    backup = path.with_name(path.name + ".alr-backup-zz")
    missing = tmp_path / "nowhere" / "made.json"
    try:
        os.symlink(missing, backup)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert kit.backup_of(path, str(backup)) is None
    assert not missing.exists() and not missing.parent.exists()


def test_a_backup_sibling_that_is_a_directory_or_missing_is_refused(tmp_path):
    path = _settings(tmp_path)
    folder = path.with_name(path.name + ".alr-backup-dir")
    folder.mkdir()
    assert kit.backup_of(path, str(folder)) is None
    assert kit.backup_of(path, str(path.with_name(path.name + ".alr-backup-gone"))) is None


def test_the_name_and_place_checks_still_hold(tmp_path):
    path = _settings(tmp_path)
    elsewhere = tmp_path / "settings.json.alr-backup-1"
    elsewhere.write_bytes(b"{}\n")
    assert kit.backup_of(path, str(elsewhere)) is None             # not a sibling
    other = path.with_name("other.json.alr-backup-1")
    other.write_bytes(b"{}\n")
    assert kit.backup_of(path, str(other)) is None                 # another file's name
    assert kit.backup_of(path, str(path.with_name(path.name + ".alr-backup-"))) is None
    assert kit.backup_of(path, None) is None and kit.backup_of(path, "") is None
