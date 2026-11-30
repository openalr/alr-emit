"""The kit trusts its state.json only as far as the kit itself could have
written it: a tampered path never makes uninstall delete, restore from or
reuse a file outside what the kit made."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import zipfile

import pytest

from alr_emit import kit, paths

VERSION = "9.8.7"
EVENTS = {"Stop": kit.hook_command("demo", "--event Stop")}
KEY = "demo:.demo/settings.json"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    path = tmp_path / "scratch-home"
    path.mkdir()
    return path


def make_wheel(path, version=VERSION, extra=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"alr_emit-{version}.dist-info/METADATA", b"Name: alr-emit\n" + extra)
    return path


def set_state(home, key, value):
    state = kit.load_state(home)
    state[key] = value
    kit.save_state(home, state)


# -- prune_list --------------------------------------------------------------

def test_prune_list_keeps_plain_relative_dirs(home):
    entry = {"created_dirs": [".demo", ".demo/sub"]}
    assert kit.prune_list(home, entry) == [home / ".demo/sub", home / ".demo"]


@pytest.mark.parametrize("bad", ["/etc", "../outside", "a/../../b", "..", "", ".",
                                 "C:/x", "C:x", "\\\\host\\share", "\\rooted", "a\\..\\..\\b"])
def test_prune_list_drops_absolute_and_parent_entries(home, bad):
    assert kit.prune_list(home, {"created_dirs": [bad, ".demo"]}) == [home / ".demo"]


# -- the settings backup -----------------------------------------------------

def installed(home):
    install, uninstall = kit.json_hook_plans("demo", ".demo/settings.json", EVENTS)
    path = home / ".demo" / "settings.json"
    path.parent.mkdir()
    path.write_bytes(json.dumps({"theme": "dark"}).encode("utf-8"))
    kit.apply(install(home))
    entry = kit.load_state(home)[KEY]
    assert entry["backup"] and os.path.dirname(entry["backup"]) == str(path.parent)
    return uninstall, path, entry


def test_the_recorded_sibling_backup_is_restored(home):
    uninstall, path, entry = installed(home)
    plan = uninstall(home)
    assert [c.after for c in plan.changes] == [json.dumps({"theme": "dark"})]


@pytest.mark.parametrize("where", ["outside", "sibling-other-name", "subdir", "dotdot"])
def test_a_backup_outside_the_sibling_pattern_is_never_restored(home, where):
    uninstall, path, entry = installed(home)
    planted = {
        "outside": home.parent / "elsewhere" / "settings.json.alr-backup-x",
        "sibling-other-name": path.parent / "notes.txt",
        "subdir": path.parent / "sub" / "settings.json.alr-backup-x",
        "dotdot": path.parent / "sub" / ".." / ".." / "settings.json.alr-backup-x",
    }[where]
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text("PLANTED-FILE-BYTES", encoding="utf-8")
    set_state(home, KEY, {**entry, "backup": str(planted)})
    plan = uninstall(home)
    assert all(c.after is None or "PLANTED-FILE-BYTES" not in c.after for c in plan.changes)
    # it falls back to cutting out the kit's own hooks
    assert [json.loads(c.after) for c in plan.changes] == [{"theme": "dark"}]


@pytest.mark.parametrize("value", [None, 7, "", "settings.json.alr-backup-"])
def test_backup_of_refuses_odd_values(home, value):
    target = home / ".demo" / "settings.json"
    if isinstance(value, str) and value:
        value = str(target.parent / value)
    assert kit.backup_of(target, value) is None


# -- the kept wheel ----------------------------------------------------------

def test_drop_wheel_never_deletes_a_file_outside_the_wheel_directory(home):
    outside = make_wheel(home.parent / "elsewhere" / kit.wheel_name(VERSION))
    target = home / "hermes-target"
    set_state(home, kit.HERMES_WHEEL_KEY, {"path": str(outside), "users": [str(target)]})
    assert kit._drop_wheel(home, target) is None
    assert outside.exists()
    assert kit.HERMES_WHEEL_KEY not in kit.load_state(home)


def test_drop_wheel_never_deletes_a_non_wheel_name_in_the_wheel_directory(home):
    other = kit.hermes_wheels_dir(home) / "notes.txt"
    other.parent.mkdir(parents=True)
    other.write_text("keep me", encoding="utf-8")
    target = home / "hermes-target"
    set_state(home, kit.HERMES_WHEEL_KEY, {"path": str(other), "users": [str(target)]})
    assert kit._drop_wheel(home, target) is None
    assert other.read_text(encoding="utf-8") == "keep me"


def test_drop_wheel_still_deletes_the_kept_wheel(home):
    kept = make_wheel(kit.hermes_wheels_dir(home) / kit.wheel_name(VERSION))
    target = home / "hermes-target"
    set_state(home, kit.HERMES_WHEEL_KEY, {"path": str(kept), "users": [str(target)]})
    assert kit._drop_wheel(home, target) == kept
    assert not kept.exists()


def test_keep_wheel_never_deletes_a_recorded_file_outside_the_wheel_directory(home):
    outside = make_wheel(home.parent / "elsewhere" / kit.wheel_name("0.0.1"))
    set_state(home, kit.HERMES_WHEEL_KEY, {"path": str(outside), "users": []})
    source = make_wheel(home.parent / "dist" / kit.wheel_name(VERSION))
    dest = kit._keep_wheel(home, source, home / "hermes-target")
    assert dest.parent == kit.hermes_wheels_dir(home)
    assert outside.exists()


def test_keep_wheel_replaces_an_older_kept_wheel(home):
    old = make_wheel(kit.hermes_wheels_dir(home) / kit.wheel_name("0.0.1"))
    set_state(home, kit.HERMES_WHEEL_KEY, {"path": str(old), "users": []})
    source = make_wheel(home.parent / "dist" / kit.wheel_name(VERSION))
    kit._keep_wheel(home, source, home / "hermes-target")
    assert not old.exists()


def test_a_kept_wheel_is_reused_when_its_sha256_matches(home):
    source = make_wheel(home.parent / "dist" / kit.wheel_name(VERSION))
    dest = kit._keep_wheel(home, source, home / "hermes-target")
    assert kit.resolve_wheel(home, None, VERSION) == dest


def test_a_kept_wheel_changed_since_it_was_kept_is_refused(home):
    source = make_wheel(home.parent / "dist" / kit.wheel_name(VERSION))
    dest = kit._keep_wheel(home, source, home / "hermes-target")
    make_wheel(dest, extra=b"Swapped: yes\n")
    with pytest.raises(kit.KitError, match="not the one the kit kept"):
        kit.resolve_wheel(home, None, VERSION)


def test_a_kept_wheel_with_no_recorded_sha256_is_refused(home):
    kept = make_wheel(kit.hermes_wheels_dir(home) / kit.wheel_name(VERSION))
    set_state(home, kit.HERMES_WHEEL_KEY,
              {"path": str(kept), "users": [], "sha256": None})
    with pytest.raises(kit.KitError, match="no recorded sha256"):
        kit.resolve_wheel(home, None, VERSION)
    assert hashlib.sha256(kept.read_bytes()).hexdigest()   # the file is left alone


# -- an existing state file is tightened -------------------------------------

@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_an_existing_0644_state_file_is_tightened_to_0600(home):
    path = paths.kit_dir(home) / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}\n", encoding="utf-8")
    os.chmod(path, 0o644)
    kit.save_state(home, {"k": 1})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert kit.load_state(home) == {"k": 1}
