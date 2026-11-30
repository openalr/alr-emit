"""A project ``.alr-tags`` is read only as a small regular file, never through
a link, and a rejected line is named by its number, never by its text."""

from __future__ import annotations

import os

import pytest

from alr_emit import commands, tags
from alr_emit.config import load_config

ECHO_MARKER = "synthetic-line-do-not-echo"


@pytest.fixture(autouse=True)
def _fresh_notes():
    tags._NOTED.clear()
    yield
    tags._NOTED.clear()


@pytest.fixture
def env(tmp_path):
    return {"ALR_EMIT_HOME": str(tmp_path / "emit"), "HOME": str(tmp_path / "home")}


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "proj"
    p.mkdir()
    (p / ".git").mkdir()
    return p


def _both_paths(proj, env):
    """Tags through the emit-time resolver and through the command layers."""
    via_resolve = tags.resolve_tags("claude-code", None, str(proj), env)
    ctx = commands.Context("claude-code", "", env, str(proj))
    layers = commands.lower_layers(load_config(str(proj), env), ctx)
    return via_resolve, list(layers.project)


def _symlink_or_skip(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


def test_a_regular_project_file_still_tags(proj, env):
    (proj / ".alr-tags").write_text("alpha\nbeta # comment\n", encoding="utf-8")
    assert _both_paths(proj, env) == (["alpha", "beta"], ["alpha", "beta"])


def test_a_symlinked_project_file_is_refused(tmp_path, proj, env, capsys):
    target = tmp_path / "elsewhere.txt"
    target.write_text("project:linked\nlinked-tag\n", encoding="utf-8")
    _symlink_or_skip(proj / ".alr-tags", target)
    via_resolve, via_layers = _both_paths(proj, env)
    assert via_resolve == []
    assert via_layers == []
    err = capsys.readouterr().err
    assert "symbolic link" in err
    assert "linked-tag" not in err


def test_a_symlinked_project_file_in_an_ancestor_is_refused(tmp_path, proj, env, capsys):
    target = tmp_path / "elsewhere.txt"
    target.write_text("linked-tag\n", encoding="utf-8")
    _symlink_or_skip(proj / ".alr-tags", target)
    sub = proj / "pkg"
    sub.mkdir()
    assert tags.resolve_tags("claude-code", None, str(sub), env) == []
    assert "symbolic link" in capsys.readouterr().err


def test_a_directory_named_alr_tags_is_refused(proj, env, capsys):
    (proj / ".alr-tags").mkdir()
    assert _both_paths(proj, env) == ([], [])
    assert "not a regular file" in capsys.readouterr().err


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this OS")
def test_a_fifo_named_alr_tags_is_refused_without_blocking(proj, env, capsys):
    os.mkfifo(proj / ".alr-tags")
    assert _both_paths(proj, env) == ([], [])
    assert "not a regular file" in capsys.readouterr().err


def test_an_oversized_project_file_is_refused(proj, env, capsys):
    line = b"valid-tag\n"
    count = tags.PROJECT_FILE_MAX_BYTES // len(line) + 1
    (proj / ".alr-tags").write_bytes(line * count)
    assert _both_paths(proj, env) == ([], [])
    assert f"larger than {tags.PROJECT_FILE_MAX_BYTES} bytes" in capsys.readouterr().err


def test_the_cap_is_64_kib():
    assert tags.PROJECT_FILE_MAX_BYTES == 64 * 1024


def test_a_file_at_the_cap_is_read(proj, env):
    body = b"ok-tag\n"
    body += b"#" * (tags.PROJECT_FILE_MAX_BYTES - len(body))
    (proj / ".alr-tags").write_bytes(body)
    assert _both_paths(proj, env) == (["ok-tag"], ["ok-tag"])


def test_rejected_lines_are_named_by_number_never_by_text(proj, env, capsys):
    (proj / ".alr-tags").write_text(
        f"good\n{ECHO_MARKER} with spaces\n\n# a comment\nalso good\ntask:tag\n{ECHO_MARKER}!\n",
        encoding="utf-8")
    via_resolve, via_layers = _both_paths(proj, env)
    assert via_resolve == ["good", "task:tag"]
    assert via_layers == ["good", "task:tag"]
    err = capsys.readouterr().err
    assert ECHO_MARKER not in err
    assert "with spaces" not in err
    assert "also good" not in err
    assert "dropping 3 invalid tags from .alr-tags (lines 2, 5, 7)" in err
    # the record built from these layers carries none of the rejected text
    assert all(ECHO_MARKER not in t for t in via_resolve + via_layers)


def test_rejected_env_tags_are_counted_not_echoed(tmp_path, env, capsys):
    env = dict(env, ALR_TAGS=f"good {ECHO_MARKER}!")
    assert tags.resolve_tags("claude-code", None, str(tmp_path), env) == ["good"]
    err = capsys.readouterr().err
    assert ECHO_MARKER not in err
    assert "dropping 1 invalid tag from ALR_TAGS (entry 2)" in err


def test_valid_lower_names_entries_not_text(capsys):
    assert commands._valid_lower(["ok", f"{ECHO_MARKER} x", "fine"], "user config") == ["ok", "fine"]
    err = capsys.readouterr().err
    assert ECHO_MARKER not in err
    assert "dropping 1 invalid tag from user config (entry 2)" in err


def test_a_record_stamped_through_a_link_has_no_tags(tmp_path, proj, env, monkeypatch, capsys):
    target = tmp_path / "elsewhere.txt"
    target.write_text("linked-tag\n", encoding="utf-8")
    _symlink_or_skip(proj / ".alr-tags", target)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ALR_TAGS", raising=False)
    assert tags.stamp("claude-code", None, str(proj)) is None
    assert "linked-tag" not in capsys.readouterr().err
