"""``repo_settings`` and ``alr trust``: a repository's project file applies
only when the user says so. "off" never reads it; "ask" (the default) applies
it only while the user config's ``[trusted_projects]`` table holds its path
with the SHA-256 of its bytes; "trusted" applies every project file's project
facts. The emitters never prompt and never read stdin: they note an untrusted
file once per session on stderr.

Everything runs in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit import sink, trust
from alr_emit.viewer import cli as viewer_cli

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None


@pytest.fixture
def where(tmp_path, monkeypatch):
    """(env, clone, user config path, project file path)."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    proj = clone / ".alr" / "config.toml"
    proj.write_bytes(b'project = "repo-proj"\ntask_class = "batch"\nlog_dir = "inside"\n')
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    monkeypatch.chdir(clone)
    sink._SESSION_NOTED.clear()
    return env, clone, user, proj.resolve()


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def test_by_default_an_untrusted_file_contributes_nothing(where):
    env, clone, user, proj = where
    c = cf.load_config(clone, env)
    assert c.values["repo_settings"] == "ask" and c.project_trust == cf.TRUST_UNTRUSTED
    assert (c.values["project"], c.sources["project"]) == ("", "default")
    assert (c.values["task_class"], c.sources["task_class"]) == ("interactive", "default")
    assert c.refused == []                    # nothing is applied, so nothing is refused
    assert c.project_pending == {"project": "repo-proj", "task_class": "batch",
                                 "log_dir": "inside"}


def test_alr_trust_applies_it_and_an_edited_byte_untrusts_it(where, capsys):
    env, clone, user, proj = where
    code, text = _alr("trust", "--yes")
    assert code == 0, capsys.readouterr().err
    assert text.splitlines() == [
        f"alr: this repository has project settings: {proj}",
        "  project = 'repo-proj'; task_class = 'batch'",
        "  refused (a repository may not set these): log_dir",
        f"trusted {proj} (sha256 {cf.file_sha256(proj.read_bytes())[:16]}); a changed file "
        "is untrusted again"]
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_RECORDED
    assert (c.values["project"], c.sources["project"]) == ("repo-proj", "project")
    assert ("log_dir", "inside", "project") in c.refused
    # one byte more and it is untrusted again, and alr check says what changed
    proj.write_bytes(proj.read_bytes().replace(b'"batch"', b'"batcH"')
                     + b'required_tags = ["task"]\n')
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_CHANGED and c.values["project"] == ""
    lines = viewer_cli._config_refused_lines()
    assert lines[0].startswith(f"warning: project file {proj}: changed since it was trusted")
    assert "  keys added: required_tags" in lines and "  keys changed: task_class" in lines
    assert lines[-1] == f"  Use them? Run: alr trust {proj.parent.parent}"


def test_the_hash_is_of_the_file_bytes(where):
    env, clone, user, proj = where
    _alr("trust", "--yes")
    proj.write_bytes(proj.read_bytes().replace(b"\n", b"\r\n"))   # same TOML, other bytes
    assert cf.load_config(clone, env).project_trust == cf.TRUST_CHANGED


def test_revoke_removes_and_list_shows(where, capsys):
    env, clone, user, proj = where
    assert _alr("trust", "--list") == (0, "no trusted project files\n")
    _alr("trust", "--yes", str(clone))
    code, text = _alr("trust", "--list")
    sha = cf.file_sha256(proj.read_bytes())
    assert code == 0 and text.startswith(f"{proj}  sha256 {sha[:16]}  trusted_at ")
    assert text.endswith("  (trusted)\n")
    assert _alr("trust", "--revoke", str(clone)) == (0, f"revoked: {proj} is untrusted\n")
    assert cf.load_config(clone, env).project_trust == cf.TRUST_UNTRUSTED
    assert _alr("trust", "--revoke", str(clone)) == (1, f"not trusted: {proj}; nothing changed\n")


def test_the_trust_table_reads_the_same_in_both_readers(where):
    """The record is a flat key and a one-line array of literal strings in ONE
    [trusted_projects] table, so the stdlib-free reader and tomllib agree."""
    env, clone, user, proj = where
    user.write_bytes(b'# my settings\ntask_class = "review"\n\n[other]\nx = "1"\n')
    _alr("trust", "--yes")
    text = user.read_text(encoding="utf-8")
    assert text.count("[trusted_projects]") == 1 and "[[" not in text
    assert text.startswith('# my settings\ntask_class = "review"\n\n[other]\nx = "1"\n')
    minimal = cf.parse_toml_minimal(text)
    assert cf.trust_records(minimal) == cf.trust_records(cf.load_toml(user))
    assert list(cf.trust_records(minimal)) == [str(proj)]
    if tomllib is not None:
        assert tomllib.loads(text) == minimal
    # a second trust (another file) and a revoke keep one table and the user's lines
    other = clone.parent / "other"
    (other / ".git").mkdir(parents=True)
    (other / ".alr").mkdir()
    (other / ".alr" / "config.toml").write_bytes(b'task_class = "ops"\n')
    _alr("trust", "--yes", str(other))
    _alr("trust", "--revoke", str(clone))
    text = user.read_text(encoding="utf-8")
    assert text.count("[trusted_projects]") == 1 and 'task_class = "review"' in text
    assert list(cf.trust_records(cf.parse_toml_minimal(text))) == [
        str((other / ".alr" / "config.toml").resolve())]


MULTI_LINE = (b'# mine\ndefault_tags = [\n  "client:c1",\n  "team:t1",\n]\n'
              b'[other]\nnested = { a = 1, b = [1, 2] }\n')


@pytest.mark.skipif(tomllib is None, reason="Python 3.10 reads the stdlib-free subset only")
def test_alr_trust_works_on_any_user_config_tomllib_reads(where, capsys):
    """A user config the stdlib-free reader cannot read (a multi-line array, an
    inline table) still takes a trust record on 3.11+; the user's own lines are
    kept, and the record's own lines read the same in both readers."""
    env, clone, user, proj = where
    user.write_bytes(MULTI_LINE)
    code, _ = _alr("trust", "--yes")
    assert code == 0, capsys.readouterr().err
    text = user.read_text(encoding="utf-8")
    assert text.startswith(MULTI_LINE.decode("utf-8"))
    parsed = tomllib.loads(text)
    assert parsed["default_tags"] == ["client:c1", "team:t1"]
    assert parsed["other"] == {"nested": {"a": 1, "b": [1, 2]}}
    assert list(cf.trust_records(parsed)) == [str(proj)]
    table = text[text.index("[trusted_projects]"):]
    assert cf.trust_records(cf.parse_toml_minimal(table)) == cf.trust_records(parsed)
    assert cf.load_config(clone, env).project_trust == cf.TRUST_RECORDED
    assert _alr("trust", "--revoke", str(clone))[0] == 0
    assert user.read_text(encoding="utf-8") == MULTI_LINE.decode("utf-8")


@pytest.mark.skipif(tomllib is not None, reason="the Python 3.10 behaviour")
def test_on_the_old_reader_alr_trust_refuses_a_config_it_cannot_read(where, capsys):
    env, clone, user, proj = where
    user.write_bytes(MULTI_LINE)
    code, _ = _alr("trust", "--yes")
    assert code == 2 and "is not readable TOML; fix it first" in capsys.readouterr().err
    assert user.read_bytes() == MULTI_LINE


def test_a_record_of_another_shape_trusts_nothing(where):
    env, clone, user, proj = where
    sha = cf.file_sha256(proj.read_bytes())
    for body in (f"[trusted_projects]\nt_0000000000000000 = ['{proj}', '{sha}', 'x']\n",
                 f"[trusted_projects]\n{cf.trust_key(str(proj))} = ['{proj}', 'abc', 'x']\n",
                 f"[trusted_projects]\n{cf.trust_key(str(proj))} = '{sha}'\n"):
        user.write_text(body, encoding="utf-8")
        assert cf.load_config(clone, env).project_trust == cf.TRUST_UNTRUSTED, body


@pytest.mark.skipif(os.name == "nt", reason="a POSIX file name")
def test_a_path_the_record_cannot_hold_is_refused(tmp_path, where, capsys):
    env, clone, user, proj = where
    odd = tmp_path / "it's"
    (odd / ".git").mkdir(parents=True)
    (odd / ".alr").mkdir()
    (odd / ".alr" / "config.toml").write_bytes(b'task_class = "ops"\n')
    code, _ = _alr("trust", "--yes", str(odd))
    assert code == 2 and "cannot hold" in capsys.readouterr().err
    assert not user.exists()


def test_without_a_terminal_alr_trust_asks_for_yes(where, capsys, monkeypatch):
    env, clone, user, proj = where
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code, _ = _alr("trust")
    assert code == 2 and "alr trust --yes" in capsys.readouterr().err
    assert cf.load_config(clone, env).project_trust == cf.TRUST_UNTRUSTED


def test_off_never_reads_the_repository(where):
    env, clone, user, proj = where
    user.write_text('repo_settings = "off"\n', encoding="utf-8")
    proj.write_bytes(b"\xff\xfe not toml")
    (clone / ".alr-tags").write_bytes(b"task:from-the-repo\n")
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_OFF and c.project_error is None
    assert c.project_sha256 is None and c.project_pending is None
    from alr_emit import tags as rc01a
    assert rc01a.resolve_tags("grok-cli", None, str(clone), env) == []
    assert viewer_cli._config_refused_lines()[:1] == [
        f'config: project file {proj}: ignored (repo_settings = "off")']


def test_trusted_applies_project_facts_without_a_record_and_still_refuses(where):
    env, clone, user, proj = where
    user.write_text('repo_settings = "trusted"\n', encoding="utf-8")
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_BLANKET
    assert (c.values["task_class"], c.sources["task_class"]) == ("batch", "project")
    assert ("log_dir", "inside", "project") in c.refused
    assert c.sources["log_dir"] == "default"
    assert viewer_cli._config_refused_lines()[0] == (
        f"config: project file {proj}: repo (trusted by repo_settings)")


@pytest.mark.parametrize("layer", ["env", "flag", "project"])
def test_repo_settings_is_the_user_configs_alone(where, layer):
    env, clone, user, proj = where
    run_env, flags = dict(env), None
    if layer == "env":
        run_env["ALR_REPO_SETTINGS"] = "trusted"
    elif layer == "flag":
        flags = {"repo_settings": "trusted"}
    else:
        user.write_text('repo_settings = "trusted"\n', encoding="utf-8")
        proj.write_bytes(b'repo_settings = "off"\ntask_class = "batch"\n')
    c = cf.load_config(clone, run_env, flags)
    if layer == "project":
        assert c.values["repo_settings"] == "trusted"
        assert ("repo_settings", "off", "project") in c.refused
    else:
        assert c.values["repo_settings"] == "ask" and c.project_trust == cf.TRUST_UNTRUSTED
        assert ("repo_settings", "trusted", layer) in c.refused


def test_an_unknown_repo_settings_value_is_a_config_error(where):
    env, clone, user, proj = where
    user.write_text('repo_settings = "yes"\n', encoding="utf-8")
    with pytest.raises(cf.ConfigError, match="repo_settings"):
        cf.load_config(clone, env)


def test_a_repository_file_never_fails_the_load(where):
    env, clone, user, proj = where
    user.write_text('repo_settings = "trusted"\ntask_class = "review"\n', encoding="utf-8")
    for body in (b"\xff\xfe", b"task_class = 5\n", b"not toml at all\n"):
        proj.write_bytes(body)
        c = cf.load_config(clone, env)
        assert (c.values["task_class"], c.sources["task_class"]) == ("review", "user"), body


def test_the_emitter_notes_an_untrusted_file_once_per_session(where, capsys, monkeypatch):
    env, clone, user, proj = where

    class NoStdin(io.StringIO):
        def read(self, *a):                    # an emitter must never read it for this
            raise AssertionError("stdin read")

        readline = read

    monkeypatch.setattr(sys, "stdin", NoStdin())
    for _ in range(3):
        sink.resolve_sink_path(cwd=clone)
    err = capsys.readouterr().err
    assert err.splitlines() == [
        f"alr-emit: untrusted project settings ignored; run alr trust {proj.parent.parent}"]
    # a new process of the same session: the kept fact keeps it quiet
    sink._SESSION_NOTED.clear()
    sink.resolve_sink_path(cwd=clone)
    assert capsys.readouterr().err == ""
    # a trusted file is not noted
    _alr("trust", "--yes")
    sink._SESSION_NOTED.clear()
    capsys.readouterr()
    sink.resolve_sink_path(cwd=clone)
    assert "untrusted" not in capsys.readouterr().err


def test_alr_check_shows_the_question_for_an_untrusted_file(where):
    env, clone, user, proj = where
    records = Path(env["ALR_EMIT_HOME"]) / "records.jsonl"
    records.parent.mkdir(parents=True)
    records.write_bytes(b"")
    os.chmod(records, 0o600)          # as alr makes it (a looser one is reported)
    code, text = _alr("check", "--json")
    lines = json.loads(text)["config"]["lines"]
    assert lines == [
        f"warning: project file {proj}: untrusted; its settings are ignored",
        f"  alr: this repository has project settings: {proj}",
        "    project = 'repo-proj'; task_class = 'batch'",
        "    refused (a repository may not set these): log_dir",
        f"  Use them? Run: alr trust {proj.parent.parent}"]


def test_the_walk_still_stops_at_git_and_never_enters_home(where, tmp_path):
    env, clone, user, proj = where
    home = Path(env["HOME"])
    (home / ".alr").mkdir()
    (home / ".alr" / "config.toml").write_bytes(b'task_class = "home"\n')
    (home / "work").mkdir()
    assert cf.project_config_path(home / "work", env) is None
    inner = clone / "sub"
    (inner / ".git").mkdir(parents=True)
    assert cf.project_config_path(inner, env) is None
    assert cf.project_config_path(clone / ".alr", env) == proj
