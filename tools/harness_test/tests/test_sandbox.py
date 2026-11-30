import builtins
import os
from pathlib import Path

import pytest
from alr_harness_test import sandbox as sb
from alr_harness_test.sandbox import (
    RunSandbox,
    SandboxError,
    UserConfigGuard,
    UserConfigRefused,
)

PACKAGE = Path(sb.__file__).parent
# Built by joining so this file does not itself spell a harness directory.
HARNESS_DIRS = tuple("." + n for n in ("claude", "grok", "hermes"))


def test_the_run_directory_layout(tmp_path):
    box = RunSandbox.create(tmp_path, run_id="r1")
    assert box.root == tmp_path / "r1"
    assert sorted(p.name for p in box.root.iterdir()) == ["config", "home", "out", "work"]
    assert box.sink == box.root / "records.jsonl" and not box.sink.exists()
    assert all(box.contains(p) for p in (box.home, box.sink, box.config, box.work, box.out, box.socket_path()))
    assert not box.contains(tmp_path)


def test_a_run_directory_is_never_reused_and_ids_are_checked(tmp_path):
    RunSandbox.create(tmp_path, run_id="r1")
    with pytest.raises(FileExistsError):
        RunSandbox.create(tmp_path, run_id="r1")
    for bad in ("", "..", "a/b"):
        with pytest.raises(SandboxError):
            RunSandbox.create(tmp_path, run_id=bad)
    with pytest.raises(SandboxError, match="full path"):
        RunSandbox.create("relative", run_id="x")
    assert RunSandbox.create(tmp_path).root.name.startswith("run-")


def test_env_points_alr_state_into_the_run_and_drops_inherited_alr_variables(tmp_path):
    box = RunSandbox.create(tmp_path, run_id="r1")
    base = {"PATH": "/bin", "HOME": "/the/user", "ALR_TAGS": "leak", "ALR_EMIT_HOME": "/elsewhere",
            "ALR_EMIT_SINK": "/elsewhere/r.jsonl", "ANTHROPIC_API_KEY": "kept-for-the-harness"}
    env = box.env(base)
    assert env["ALR_EMIT_HOME"] == str(box.home) and env["ALR_EMIT_SINK"] == str(box.sink)
    assert "ALR_TAGS" not in env
    assert env["XDG_CONFIG_HOME"].startswith(str(box.root)) and env["XDG_STATE_HOME"].startswith(str(box.root))
    assert env["LANG"] == env["LC_ALL"] == "C.UTF-8"
    # The user's login-bearing variables pass through untouched; HOME is not redirected.
    assert env["HOME"] == "/the/user" and env["ANTHROPIC_API_KEY"] == "kept-for-the-harness"
    assert base["ALR_TAGS"] == "leak"  # the input mapping is not modified


def test_env_defaults_to_the_invoking_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_TAGS", "x")
    monkeypatch.setenv("SOME_OTHER", "y")
    env = RunSandbox.create(tmp_path, run_id="r1").env()
    assert env["SOME_OTHER"] == "y" and "ALR_TAGS" not in env


@pytest.fixture
def fake_files(tmp_path):
    cfg = tmp_path / "fakehome" / "cfg"
    cfg.mkdir(parents=True)
    a, b, c = cfg / "settings.json", cfg / "hooks.json", cfg / "new.json"
    a.write_bytes(b'{"a": 1}\r\n\xff\x00binary')
    a.chmod(0o640)
    b.write_text("hooks\n", encoding="utf-8")
    return a, b, c


def test_the_guard_refuses_without_the_flag_and_changes_nothing(tmp_path, fake_files):
    a, b, _c = fake_files
    before = a.read_bytes()
    guard = UserConfigGuard([a, b], allowed=False, backup_dir=tmp_path / "bk")
    with pytest.raises(UserConfigRefused, match="--allow-user-config"), guard:
        pytest.fail("the body must not run")
    assert a.read_bytes() == before and not (tmp_path / "bk").exists()


def test_the_guard_saves_exact_bytes_and_restores_them_after_a_failure(tmp_path, fake_files):
    a, b, c = fake_files
    orig_a, orig_b = a.read_bytes(), b.read_bytes()
    guard = UserConfigGuard([a, b, c], allowed=True, backup_dir=tmp_path / "bk")
    with pytest.raises(RuntimeError, match="boom"), guard:
        assert (tmp_path / "bk" / "0.bak").read_bytes() == orig_a  # byte copy, taken first
        a.write_text("changed", encoding="utf-8")
        a.chmod(0o600)
        b.unlink()
        c.write_text("created by the step", encoding="utf-8")
        raise RuntimeError("boom")
    assert a.read_bytes() == orig_a and (a.stat().st_mode & 0o777) == 0o640
    assert b.read_bytes() == orig_b
    assert not c.exists()  # it did not exist before, so it does not exist after
    manifest = (tmp_path / "bk" / "manifest.json").read_text(encoding="utf-8")
    assert str(a) in manifest and str(c) in manifest


def test_the_guard_touches_only_the_files_it_was_given(tmp_path, fake_files):
    a, _b, _c = fake_files
    other = a.parent / "other.json"
    other.write_text("untouched", encoding="utf-8")
    with UserConfigGuard([a], allowed=True, backup_dir=tmp_path / "bk"):
        other.write_text("changed by someone else", encoding="utf-8")
    assert other.read_text(encoding="utf-8") == "changed by someone else"
    assert sorted(p.name for p in (tmp_path / "bk").iterdir()) == ["0.bak", "manifest.json"]


def test_the_guard_refuses_credentials_directories_and_relative_paths(tmp_path, fake_files):
    a, _b, _c = fake_files
    secret = a.parent / ".credentials.json"
    secret.write_text("do-not-copy", encoding="utf-8")
    for bad, why in ((secret, "credentials"), (a.parent, "directory"), (Path("rel.json"), "full path")):
        with pytest.raises(SandboxError, match=why), UserConfigGuard([bad], allowed=True, backup_dir=tmp_path / "bk"):
            pass
    assert not (tmp_path / "bk" / "0.bak").exists()  # nothing was copied before a refusal
    assert secret.read_text(encoding="utf-8") == "do-not-copy"


def test_a_guard_with_no_paths_is_a_no_op(tmp_path):
    with UserConfigGuard([], allowed=False, backup_dir=tmp_path / "bk"):
        pass
    assert not (tmp_path / "bk").exists()


def test_a_restore_that_cannot_complete_says_where_the_copies_are(tmp_path, fake_files):
    a, _b, _c = fake_files
    with pytest.raises(SandboxError, match="byte copies are in"), UserConfigGuard(
            [a], allowed=True, backup_dir=tmp_path / "bk"):
        a.unlink()
        a.mkdir()  # the file cannot be written back over a directory


def test_nothing_outside_the_run_is_created_and_no_harness_directory_is_opened(tmp_path, monkeypatch):
    fakehome = tmp_path / "fakehome"
    fakehome.mkdir()
    for var in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(fakehome))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fakehome))
    opened: list[str] = []
    real_open = builtins.open

    def spy(file, *a, **k):
        opened.append(os.fspath(file) if not isinstance(file, int) else "")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", spy)
    runs = tmp_path / "runs"
    runs.mkdir()
    box = RunSandbox.create(runs, run_id="r1")
    env = box.env()
    cfg = tmp_path / "somewhere" / "settings.json"
    cfg.parent.mkdir()
    cfg.write_text("x", encoding="utf-8")
    with UserConfigGuard([cfg], allowed=True, backup_dir=box.out / "cfg-backup"):
        cfg.write_text("y", encoding="utf-8")
    assert list(fakehome.iterdir()) == []  # nothing created under the (fake) real home
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fakehome", "runs", "somewhere"]
    assert all(box.contains(env[k]) for k in ("ALR_EMIT_HOME", "ALR_EMIT_SINK", "XDG_CONFIG_HOME", "XDG_STATE_HOME"))
    assert not [p for p in opened if any(d in Path(p).parts for d in HARNESS_DIRS)]


def test_no_source_file_names_a_harness_home_directory():
    for path in PACKAGE.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for d in HARNESS_DIRS:
            assert d not in text, f"{path.name} names {d}"
