"""One home resolver: every place alr finds the user's home reads an injected env the
same way, HOME then USERPROFILE (then the OS's own home), so HOME and USERPROFILE
naming different directories (Windows under Git Bash) never splits alr's files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alr_emit import config, paths, tags


@pytest.fixture
def two_homes(tmp_path):
    """HOME and USERPROFILE naming two directories, nothing else set."""
    home, profile = tmp_path / "git-bash-home", tmp_path / "profile"
    home.mkdir()
    profile.mkdir()
    return home, profile, {"HOME": str(home), "USERPROFILE": str(profile)}


def test_the_resolver_reads_home_then_userprofile(two_homes):
    home, profile, env = two_homes
    assert paths.home_dir(env) == home
    assert paths.home_dir({"USERPROFILE": str(profile)}) == profile
    assert paths.home_dir({"HOME": "", "USERPROFILE": str(profile)}) == profile


def test_every_home_lookup_follows_the_injected_home(two_homes):
    home, profile, env = two_homes
    assert paths.emit_home(env) == home / ".alr-emit"
    assert paths.default_records_path(env) == home / ".alr-emit" / "records.jsonl"
    assert paths.state_root(env) == home / ".local" / "state" / "openalr"
    assert config._home(env) == home
    assert tags._home(env) == home
    assert tags.session_file("claude-code", "s1", env) == (
        home / ".alr-emit" / "sessions" / "claude-code" / "s1.tags")
    assert all(profile not in p.parents for p in (paths.emit_home(env), paths.state_root(env)))


def test_with_userprofile_only_every_lookup_follows_it(two_homes):
    _, profile, _ = two_homes
    env = {"USERPROFILE": str(profile)}
    assert paths.emit_home(env) == profile / ".alr-emit"
    assert paths.state_root(env) == profile / ".local" / "state" / "openalr"
    assert config._home(env) == profile == tags._home(env)
    assert tags.session_file("claude-code", "s1", env).parents[2] == profile / ".alr-emit"


def test_the_older_layout_looks_in_the_injected_home(two_homes, tmp_path):
    home, _, env = two_homes
    (home / ".alr-emit").mkdir()
    (home / ".alr-emit" / "records.jsonl").write_text("", encoding="utf-8")
    relocated = tmp_path / "relocated"
    relocated.mkdir()
    found = paths.older_layout({**env, "ALR_EMIT_HOME": str(relocated)})
    assert found == [home / ".alr-emit" / "records.jsonl"]


def test_a_named_home_still_wins(two_homes, tmp_path):
    _, _, env = two_homes
    named = tmp_path / "named"
    assert paths.emit_home(env, named) == named / ".alr-emit"
    assert paths.kit_dir(named, env) == named / ".alr-emit" / "kit"


def test_the_posix_edge_home_unset_and_userprofile_set_is_userprofile(tmp_path, monkeypatch):
    """The edge home_dir's docstring states: on POSIX too, HOME unset and USERPROFILE set
    give USERPROFILE, not the password database's home (Path.home())."""
    profile, passwd_home = tmp_path / "profile", tmp_path / "passwd-home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: cls(passwd_home)))
    env = {"USERPROFILE": str(profile)}
    assert paths.home_dir(env) == profile != Path.home()
    assert paths.emit_home(env) == profile / ".alr-emit"
    assert paths.home_dir({}) == passwd_home                 # neither set: the OS's home


def test_with_no_home_variable_it_is_the_os_home():
    assert paths.home_dir({}) == Path.home()


# --------------------------- install and purge: the harness's home and alr's own home


def _two_homes_env(monkeypatch, tmp_path, shape: str) -> tuple[Path, Path]:
    """HOME and the OS user home. nt-shaped: HOME names one directory and USERPROFILE
    another, and Path.home() reads USERPROFILE (as on Windows under Git Bash). POSIX:
    Path.home() is HOME, so the two are one directory."""
    home, profile = tmp_path / "home-var", tmp_path / "profile"
    home.mkdir()
    profile.mkdir()
    for name in ("ALR_EMIT_HOME", "ALR_EMIT_SINK", "ALR_LOG_DIR", "XDG_CONFIG_HOME",
                 "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    if shape == "nt":
        monkeypatch.setenv("USERPROFILE", str(profile))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: cls(profile)))
        return home, profile
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: cls(home)))
    return home, home


@pytest.mark.parametrize("shape", ["nt", "posix"])
def test_install_writes_the_harness_home_and_purge_the_emitters_home(monkeypatch, tmp_path,
                                                                     shape):
    """Two homes: install and uninstall write a harness's settings where the harness
    reads them, the OS user home (%USERPROFILE% on Windows, as Path.home() there); the
    record file and the purge are alr's own home, paths.home_dir (HOME first). On POSIX
    both are HOME."""
    import io

    from alr_emit import sink
    from alr_emit.viewer import cli

    home, user_home = _two_homes_env(monkeypatch, tmp_path, shape)
    monkeypatch.setattr(sink, "_default_sink", None)        # resolved anew in this home
    records = sink.resolve_sink_path(cwd=tmp_path)           # where an emitter writes
    assert records == home / ".alr-emit" / "records.jsonl"
    records.parent.mkdir(parents=True)
    records.write_text(json.dumps({"alr_schema": "alr/0.1", "alr_id": "a1", "request_id": "r1",
                                   "harness": "claude-code", "model": "m",
                                   "finished_at": "2026-10-01T12:00:00Z"}) + "\n",
                       encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["install", "claude-code", "--yes"], out=out) == 0, out.getvalue()
    assert (user_home / ".claude" / "settings.json").is_file()       # where Claude Code reads
    if shape == "nt":
        assert not (home / ".claude").exists()
    out = io.StringIO()
    assert cli.main(["uninstall", "claude-code", "--purge"], out=out) == 0, out.getvalue()
    assert f"{records}: delete 1 documents of claude-code (--purge)" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["uninstall", "claude-code", "--purge", "--yes"], out=out) == 0
    assert not records.exists()
