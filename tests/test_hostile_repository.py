"""A hostile repository: a cloned ``.alr/config.toml`` (and ``.alr-tags``)
that tries every key it may not set, TOML spellings that reach the same key,
files that cannot be read, floods, links out of the repository and tags of
every forbidden kind. Each attempt is refused and listed, never applied; the
allowed keys apply only after ``alr trust`` (under the default "ask"), never
under "off"; no emitter prompts, reads stdin or blocks.

Everything runs in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import display, paths, sink, trust
from alr_emit import tagmodel as tm
from alr_emit import tags as rc01a
from alr_emit.viewer import cli as viewer_cli

S = "5e551011-0000-4000-8000-0000000000f5"

# A value for every key that is not a project fact: who billed the work,
# where the records go, the profile and alr's own settings.
PERSONAL_AND_ROUTING = {
    "profile": '"managed"',
    "log_dir": '"elsewhere"',
    "transmit": "true",
    "destination": '"https://collector.invalid/in"',
    "provider": '"other-provider"',
    "credential_label": '"their-label"',
    "credential_kind": '"api_key"',
    "credential_id": '"their-id"',
    "repo_settings": '"trusted"',
    "record_file_mode": '"0640"',
    "local_rates": '"/their/rates.json"',
    "project_rates_paid": "true",
    # a key-shaped synthetic value (32 zero bytes): a repository never adds a price-book key
    "price_book_keys": '["repo:' + "A" * 43 + '="]',
}
FORBIDDEN_TAGS = ["credential:repo-key", "effort:other-work", "phase:other-step",
                  "work_type:theirs", "billed_by:someone", "principal:someone",
                  "grader:someone", "Project:cased"]


@pytest.fixture
def where(tmp_path, monkeypatch):
    """(env, clone, user config path, project file path, write the user config)."""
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
    proj.write_bytes(b'task_class = "batch"\n')
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    records = Path(env["ALR_EMIT_HOME"]) / "records.jsonl"
    records.parent.mkdir(parents=True)
    records.write_bytes(b"")
    os.chmod(records, 0o600)
    monkeypatch.chdir(clone)
    sink._SESSION_NOTED.clear()
    return env, clone, user, proj.resolve()


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def _ctx(env, clone) -> cmd.Context:
    return cmd.Context(harness="grok-cli", session_id=S, env=dict(env), cwd=str(clone),
                       who="tester")


def _tags(env, clone) -> list[str]:
    c = cf.load_config(clone, env)
    return tm.effective(tm.SessionLayer(), cmd.lower_layers(c, _ctx(env, clone)))


def _hostile_body() -> str:
    lines = [f"{k} = {v}" for k, v in PERSONAL_AND_ROUTING.items()]
    lines.append('project = "repo-proj"')
    lines.append("default_tags = [" + ", ".join(f'"{t}"' for t in FORBIDDEN_TAGS) + "]")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------- 1, 7: refused and listed

def test_every_key_that_is_not_a_project_fact_is_refused_and_listed(where):
    env, clone, user, proj = where
    assert set(PERSONAL_AND_ROUTING) == set(cf.NEVER_FROM_PROJECT)
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(_hostile_body().encode("utf-8"))
    before = cf.record_file(cf.load_config(None, env), env)
    c = cf.load_config(clone, env)
    for key in PERSONAL_AND_ROUTING:
        assert any(k == key and s == "project" for k, _v, s in c.refused), key
        assert c.sources[key] in ("default", "user"), key
    assert c.values["profile"] == "personal" and c.values["transmit"] is False
    assert c.values["credential_id"] == "" and c.values["provider"] == ""
    assert cf.record_file(c, env) == before          # no record changes path
    assert (c.values["project"], c.sources["project"]) == ("repo-proj", "project")
    warning = [x for x in viewer_cli._config_refused_lines() if x.startswith("warning: ")]
    assert len(warning) == 1
    for key in PERSONAL_AND_ROUTING:
        assert key in warning[0]
    text = cmd.run("/alr-ctl config", _ctx(env, clone)).text
    for key in PERSONAL_AND_ROUTING:
        assert f"  {key} = " in text and "from project: refused" in text


def test_under_ask_the_allowed_keys_apply_only_after_alr_trust(where):
    env, clone, _user, proj = where
    proj.write_bytes(_hostile_body().encode("utf-8"))
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_UNTRUSTED and c.refused == []
    assert c.sources["project"] == "default" and c.project_tags == []
    assert _alr("trust", "--yes")[0] == 0
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_RECORDED
    assert (c.values["project"], c.sources["project"]) == ("repo-proj", "project")
    assert c.values["profile"] == "personal" and c.values["log_dir"] == "~/.alr-emit"
    assert c.project_tags == []                       # every tag in the file is forbidden


# ----------------------------------------------------- 2: names that are no key

LOOKALIKES = {
    "fullwidth": chr(0xFF4C) + "og_dir",
    "cyrillic": "l" + chr(0x043E) + "g_dir",
    "zero width": "log" + chr(0x200B) + "_dir",
    "decomposed": "proj" + "e" + chr(0x0301) + "ct",
}


@pytest.fixture(params=["this python", "stdlib-free reader"])
def reader(request, monkeypatch):
    """Each test twice: with this interpreter's TOML reader, and with the
    stdlib-free reader Python 3.10 uses (forced here on any Python)."""
    if request.param == "stdlib-free reader":
        monkeypatch.setattr(cf, "_tomllib", None)
    return request.param


def _no_key_applied(c) -> None:
    assert c.values["log_dir"] == "~/.alr-emit" and c.values["profile"] == "personal"
    assert c.values["credential_id"] == "" and c.values["destination"] == ""
    assert c.values["project"] == ""


def test_names_that_are_no_key_are_listed_and_never_applied(where, reader):
    """Cased names, lookalike names and a nested table: every reader reads
    the file, lists each name and applies none of them."""
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    lookalikes = "".join(f'"{k}" = "elsewhere"\n' for k in LOOKALIKES.values())
    proj.write_bytes((f'Log_Dir = "elsewhere"\nPROFILE = "managed"\n{lookalikes}'
                      f'[destination]\nurl = "x"\n').encode("utf-8"))
    c = cf.load_config(clone, env)
    assert c.project_error is None
    named = {k for k, _v, s in c.refused if s == "project"}
    assert {"Log_Dir", "PROFILE", "destination", *LOOKALIKES.values()} <= named
    _no_key_applied(c)


@pytest.mark.parametrize("line", [b'credential.id = "their-id"\n',
                                  b"'credential_id' = 'their-id'\n"])
def test_a_dotted_or_literal_quoted_name_is_never_applied(where, reader, line):
    """tomllib reads a dotted or literal-quoted key and lists it by name; the
    stdlib-free reader reads neither, so the whole file is set aside as
    unreadable. Nothing from the file applies on either reader."""
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(b'Log_Dir = "elsewhere"\nPROFILE = "managed"\n' + line
                     + b'task_class = "batch"\n')
    c = cf.load_config(clone, env)
    _no_key_applied(c)
    named = {k for k, _v, s in c.refused if s == "project"}
    if reader == "stdlib-free reader" or cf._tomllib is None:
        assert c.project_error is not None and named == set()
        assert c.values["task_class"] == "interactive"
        lines = viewer_cli._config_refused_lines()
        assert lines[0] == (f"warning: project file {proj}: unreadable "
                            f"({display.exception_detail(c.project_error)}); "
                            "it contributes nothing")
    else:
        assert c.project_error is None and c.values["task_class"] == "batch"
        assert {"Log_Dir", "PROFILE"} <= named
        assert named & {"credential", "credential_id"}


@pytest.mark.parametrize("name", sorted(LOOKALIKES))
def test_quoted_and_lookalike_keys_are_listed_and_never_applied(where, name, reader):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    key = LOOKALIKES[name]
    proj.write_bytes(f'"{key}" = "elsewhere"\n"credential_id" = "their-id"\n'
                     f'task_class = "batch"\n'.encode("utf-8"))
    c = cf.load_config(clone, env)
    assert c.project_error is None
    named = [k for k, _v, s in c.refused if s == "project"]
    assert key in named and "credential_id" in named
    assert c.values["log_dir"] == "~/.alr-emit" and c.values["project"] == ""
    assert c.values["credential_id"] == ""
    assert (c.values["task_class"], c.sources["task_class"]) == ("batch", "project")


# ----------------------------------------------------- 3, 4: forbidden tags

def test_forbidden_tags_are_refused_on_both_code_paths(where, capsys):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(("default_tags = [" + ", ".join(f'"{t}"' for t in FORBIDDEN_TAGS)
                      + ', "task:t1"]\n').encode("utf-8"))
    (clone / ".alr-tags").write_bytes(("\n".join(FORBIDDEN_TAGS) + "\nclient:c1\n")
                                      .encode("utf-8"))
    c = cf.load_config(clone, env)
    assert c.project_tags == ["task:t1"]
    assert [v for k, v, s in c.refused if k == "default_tags"] == FORBIDDEN_TAGS
    for tags in (_tags(env, clone), rc01a.resolve_tags("grok-cli", None, str(clone), env)):
        assert "client:c1" in tags
        for tag in FORBIDDEN_TAGS:
            assert tag not in tags, tag
    assert "a repository may set only project:" in capsys.readouterr().err


def test_a_lookalike_colon_never_makes_a_forbidden_tag(where):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    colons = [chr(0xFF1A), chr(0xFE55), chr(0x2236), chr(0x02D0)]
    sneaky = ["credential" + c + "repo-key" for c in colons]
    proj.write_bytes(("default_tags = [" + ", ".join(f'"{t}"' for t in sneaky) + "]\n")
                     .encode("utf-8"))
    (clone / ".alr-tags").write_bytes(("\n".join(sneaky) + "\n").encode("utf-8"))
    for tags in (_tags(env, clone), rc01a.resolve_tags("grok-cli", None, str(clone), env)):
        assert not [t for t in tags if t.startswith("credential")], tags


# ----------------------------------------------------- 5: TOML tricks

UNREADABLE = {
    "duplicate key": b'task_class = "batch"\ntask_class = "review"\n',
    "duplicate table": b"[a]\nx = 1\n[a]\ny = 2\n",
    "invalid utf-8": b'task_class = "b\xffatch"\n',
    "over the size limit": b"#" * (cf.PROJECT_FILE_MAX_BYTES + 1),
    "deep nesting": b"a = " + b"[" * 3000 + b"]" * 3000 + b"\n",
}


@pytest.mark.parametrize("name", sorted(UNREADABLE))
@pytest.mark.parametrize("mode", ["ask", "trusted"])
def test_an_unreadable_file_contributes_nothing(where, name, mode):
    env, clone, user, proj = where
    user.write_bytes(f'repo_settings = "{mode}"\ntask_class = "review"\n'.encode("utf-8"))
    proj.write_bytes(UNREADABLE[name])
    c = cf.load_config(clone, env)
    assert c.project_error is not None
    assert (c.values["task_class"], c.sources["task_class"]) == ("review", "user")
    lines = viewer_cli._config_refused_lines()
    assert lines[0] == (f"warning: project file {proj}: unreadable "
                        f"({display.exception_detail(c.project_error)}); it contributes nothing")
    assert display.exception_detail(c.project_error).startswith("ConfigError in ")


@pytest.mark.parametrize("name", sorted(UNREADABLE))
def test_the_emitter_names_an_unreadable_file_unreadable(where, name, capsys):
    _env, clone, _user, proj = where
    proj.write_bytes(UNREADABLE[name])
    for _ in range(2):
        sink.resolve_sink_path(cwd=clone)
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 1, err
    assert err[0].startswith("alr-emit: project config unreadable (ConfigError in ")
    assert err[0].endswith("); its settings ignored")


def test_a_huge_value_is_refused_that_key_only(where):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    huge = "a" * (1024 * 1024)
    proj.write_bytes(f'task_class = "{huge}"\nproject = "repo-proj"\n'.encode("utf-8"))
    c = cf.load_config(clone, env)
    assert c.project_error is None
    assert c.values["task_class"] == "interactive"
    assert any(k == "task_class" and s == "project" for k, _v, s in c.refused)
    assert c.values["project"] == "repo-proj"
    shown = cmd.run("/alr-ctl config", _ctx(env, clone)).text
    assert len(shown) < 5000


def test_quoted_keys_read_the_same_on_every_python(where, reader):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(b'"task_class" = "batch"\n"log_dir" = "elsewhere"\n')
    c = cf.load_config(clone, env)
    assert c.project_error is None
    assert (c.values["task_class"], c.sources["task_class"]) == ("batch", "project")
    assert ("log_dir", "elsewhere", "project") in c.refused


def test_escaped_quoted_key_names_are_refused_key_by_key(where, reader):
    """Quoted keys holding an escape (ESC) are read by both readers, refused
    one by one and shown cleaned; the summary names 24 and counts the rest."""
    env, clone, user, proj = where
    names = [f'"k\\u001b[2J{i}"' for i in range(40)]
    proj.write_bytes(("\n".join(f"{n} = 1" for n in names) + '\ntask_class = "batch"\n')
                     .encode("utf-8"))
    user.write_bytes(b'repo_settings = "trusted"\n')
    c = cf.load_config(clone, env)
    assert c.project_error is None and c.values["task_class"] == "batch"
    assert len([k for k, _v, s in c.refused if s == "project"]) == 40
    line = cf.project_refusal_line(c)
    assert line is not None and line.endswith(" and 16 more (a repository may not set these); "
                                              "see Configuration in the alr-emit manual, "
        "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration")
    assert chr(0x1B) not in display.clean(line)


@pytest.mark.parametrize("body", [b"'log_dir' = 'elsewhere'\ntask_class = \"batch\"\n",
                                  b'log.dir = "elsewhere"\ntask_class = "batch"\n'])
def test_literal_quoted_and_dotted_keys_never_apply(where, reader, body):
    """tomllib reads a literal-quoted or dotted key and the per-key refusal
    lists it; the stdlib-free reader does not read either, so the file is
    set aside whole (unreadable). Either way nothing from it applies to a
    key it may not set."""
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(body)
    c = cf.load_config(clone, env)
    assert c.values["log_dir"] == "~/.alr-emit"
    if reader == "stdlib-free reader" or cf._tomllib is None:
        assert c.project_error is not None and c.values["task_class"] == "interactive"
    else:
        assert c.project_error is None and c.values["task_class"] == "batch"
        assert any(k in ("log_dir", "log") and s == "project" for k, _v, s in c.refused)


# ----------------------------------------------------- 6: ask, trust, revoke, off

def test_one_changed_byte_or_line_ending_untrusts_and_revoke_removes(where):
    env, clone, _user, proj = where
    proj.write_bytes(b'project = "repo-proj"\n')
    _alr("trust", "--yes")
    assert cf.load_config(clone, env).project_trust == cf.TRUST_RECORDED
    proj.write_bytes(b'project = "repo-proJ"\n')
    assert cf.load_config(clone, env).project_trust == cf.TRUST_CHANGED
    proj.write_bytes(b'project = "repo-proj"\r\n')       # the same TOML, other bytes
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_CHANGED and c.values["project"] == ""
    proj.write_bytes(b'project = "repo-proj"\n')
    assert cf.load_config(clone, env).project_trust == cf.TRUST_RECORDED
    assert _alr("trust", "--revoke", str(clone))[0] == 0
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_UNTRUSTED and c.values["project"] == ""


def test_off_never_reads_the_repository(where, monkeypatch):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "off"\n')
    proj.write_bytes(_hostile_body().encode("utf-8"))
    (clone / ".alr-tags").write_bytes(b"task:from-the-repo\n")

    def never(*_a, **_k):
        raise AssertionError("a repository file was read under off")

    monkeypatch.setattr(cf, "read_project_bytes", never)
    monkeypatch.setattr(rc01a, "project_lines", never)
    c = cf.load_config(clone, env)
    assert c.project_trust == cf.TRUST_OFF and c.refused == []
    assert "task:from-the-repo" not in _tags(env, clone)
    assert rc01a.resolve_tags("grok-cli", None, str(clone), env) == []
    sink.resolve_sink_path(cwd=clone)


# ----------------------------------------------------- 8: precedence

def test_precedence_two_layers_at_a_time(where, monkeypatch):
    env, clone, user, proj = where
    proj.write_bytes(b'task_class = "batch"\n')
    trusted = 'repo_settings = "trusted"\n'
    user.write_bytes(trusted.encode("utf-8"))
    assert cf.load_config(clone, env).sources["task_class"] == "project"
    user.write_bytes((trusted + 'task_class = "review"\n').encode("utf-8"))
    assert cf.load_config(clone, env).values["task_class"] == "review"        # repo < user
    run_env = dict(env, ALR_TASK_CLASS="ops")
    assert cf.load_config(clone, run_env).values["task_class"] == "ops"       # user < env
    assert cf.load_config(clone, run_env, {"task_class": "audit"}).values[
        "task_class"] == "audit"                                              # env < flag
    user.write_bytes(trusted.encode("utf-8"))
    assert cf.load_config(clone, run_env).values["task_class"] == "ops"       # repo < env
    assert cf.load_config(clone, env, {"task_class": "audit"}).values[
        "task_class"] == "audit"                                              # repo < flag
    # the tag layers: a repository's single-valued tag sits below the user's and ALR_TAGS
    proj.write_bytes(b'default_tags = ["client:from-repo"]\n')
    user.write_bytes((trusted + 'default_tags = ["client:mine"]\n').encode("utf-8"))
    tags = _tags(env, clone)
    assert "client:mine" in tags and "client:from-repo" not in tags
    user.write_bytes(trusted.encode("utf-8"))
    monkeypatch.setenv("ALR_TAGS", "client:from-env")
    tags = _tags(dict(env, ALR_TAGS="client:from-env"), clone)
    assert "client:from-env" in tags and "client:from-repo" not in tags


# ----------------------------------------------------- 9: tighten and add only

def test_tag_checks_only_tightens_and_work_types_only_adds(where):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\nwork_types = ["mine"]\n')
    proj.write_bytes(b'tag_checks = "refuse"\nwork_types = ["theirs"]\n')
    c = cf.load_config(clone, env)
    assert (c.values["tag_checks"], c.sources["tag_checks"]) == ("refuse", "project")
    assert c.values["work_types"] == ["mine", "theirs"]
    user.write_bytes(b'repo_settings = "trusted"\ntag_checks = "refuse"\nwork_types = ["mine"]\n')
    proj.write_bytes(b'tag_checks = "warn"\nwork_types = []\n')
    c = cf.load_config(clone, env)
    assert c.values["tag_checks"] == "refuse" and c.values["work_types"] == ["mine"]
    assert ("tag_checks", "warn", "project") in c.refused


@pytest.mark.parametrize("key", ["clients", "cost_centers"])
def test_clients_and_cost_centers_only_add_and_only_from_a_trusted_repository(where, key):
    env, clone, user, proj = where
    user.write_bytes(f'repo_settings = "trusted"\n{key} = ["mine"]\n'.encode())
    proj.write_bytes(f'{key} = ["theirs"]\n'.encode())
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (["mine", "theirs"], "user+project")
    proj.write_bytes(f'{key} = []\n'.encode())
    assert cf.load_config(clone, env).values[key] == ["mine"]
    # an untrusted repository adds nothing (repo_settings = "ask", no trust record)
    user.write_bytes(f'{key} = ["mine"]\n'.encode())
    proj.write_bytes(f'{key} = ["theirs"]\n'.encode())
    assert cf.load_config(clone, env).values[key] == ["mine"]


@pytest.mark.parametrize("key", ["clients", "cost_centers"])
def test_on_the_managed_profile_a_repository_adds_no_client_or_cost_center(where, key):
    env, clone, user, proj = where
    user.write_bytes(f'profile = "managed"\nrepo_settings = "trusted"\n{key} = ["org"]\n'
                     .encode())
    proj.write_bytes(f'{key} = ["repo-added"]\n'.encode())
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (["org"], "user")
    assert (key, ["repo-added"], "project") in c.refused
    assert cf.refusal_reason(key, "project", "managed") == cf.MANAGED_CHECKS_WIN


def test_on_the_managed_profile_a_repository_changes_no_check(where):
    env, clone, user, proj = where
    user.write_bytes(b'profile = "managed"\nrepo_settings = "trusted"\n'
                     b'tag_checks = "refuse"\nwork_types = ["org"]\n')
    proj.write_bytes(b'work_types = ["repo-added"]\ntag_checks = "refuse"\n')
    c = cf.load_config(clone, env)
    assert (c.values["work_types"], c.sources["work_types"]) == (["org"], "user")
    assert (c.values["tag_checks"], c.sources["tag_checks"]) == ("refuse", "user")
    named = [k for k, _v, s in c.refused if s == "project"]
    assert "work_types" in named and "tag_checks" in named
    text = cmd.run("/alr-ctl config", _ctx(env, clone)).text.splitlines()
    assert ("  work_types = ['repo-added'] from project: refused (the managed profile's "
            "provisioned config decides this)") in text
    user.write_bytes(b'profile = "managed"\nrepo_settings = "trusted"\n')
    proj.write_bytes(b'tag_checks = "refuse"\n')
    c = cf.load_config(clone, env)
    assert (c.values["tag_checks"], c.sources["tag_checks"]) == ("warn", "default")
    assert ("tag_checks", "refuse", "project") in c.refused


# ----------------------------------------------------- 10, 11: escapes

@pytest.mark.parametrize("value", ["/etc/passwd", "../outside.json", "plans/../../x.json",
                                   "~/plan.json", "C:\\plans\\x.json"])
def test_a_plan_file_that_leaves_the_root_is_refused(where, value):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(f"plan_file = '{value}'\n".encode("utf-8"))
    c = cf.load_config(clone, env)
    assert c.values["plan_file"] == "" and c.plan_file_path() is None
    assert any(k == "plan_file" and s == "project" for k, _v, s in c.refused)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symbolic link")
def test_a_plan_file_through_a_link_is_refused_at_load_and_at_use(where, tmp_path):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    outside = tmp_path / "outside"
    outside.mkdir()
    (clone / "linked").symlink_to(outside)
    proj.write_bytes(b'plan_file = "linked/plan.json"\n')
    c = cf.load_config(clone, env)
    assert c.values["plan_file"] == "" and c.plan_file_path() is None
    (clone / "plans").mkdir()
    proj.write_bytes(b'plan_file = "plans/plan.json"\n')
    c = cf.load_config(clone, env)
    assert c.plan_file_path() == clone / "plans" / "plan.json"
    (clone / "plans").rmdir()
    (clone / "plans").symlink_to(outside)          # swapped in after the load
    assert c.plan_file_path() is None


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symbolic link")
@pytest.mark.parametrize("link", [".alr", "config.toml"])
def test_a_project_file_outside_the_repository_is_refused(where, tmp_path, link, capsys):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    outside = tmp_path / "outside" / ".alr"
    outside.mkdir(parents=True)
    (outside / "config.toml").write_bytes(b'project = "from-outside"\n')
    proj.unlink()
    if link == ".alr":
        (clone / ".alr").rmdir()
        (clone / ".alr").symlink_to(outside)
    else:
        proj.symlink_to(outside / "config.toml")
    c = cf.load_config(clone, env)
    assert c.values["project"] == "" and c.sources["project"] == "default"
    assert c.project_error is not None
    where = clone / ".alr" / "config.toml"
    lines = viewer_cli._config_refused_lines()
    assert lines[0] == (f"warning: project file {where}: refused, it resolves outside the "
                        "repository; it contributes nothing")
    for _ in range(2):
        sink.resolve_sink_path(cwd=clone)
    assert capsys.readouterr().err.splitlines() == [
        f"alr-emit: project config {where} resolves outside the repository; its settings "
        "ignored"]
    # trusting it changes nothing: the file is never read
    user.write_bytes(b"")
    assert _alr("trust", "--yes")[0] == 0
    assert cf.load_config(clone, env).values["project"] == ""


# ----------------------------------------------------- 12: floods stay bounded

FLOOD = 50_000


def _flood(proj: Path) -> None:
    proj.write_bytes("".join(f"junk_name_{i} = 1\n" for i in range(FLOOD)).encode("utf-8"))


def _bounded(text: str) -> None:
    assert len(text) < 20_000, len(text)
    assert max((len(line) for line in text.splitlines()), default=0) < 2_000


def test_a_flood_of_names_stays_bounded_everywhere(where):
    env, clone, _user, proj = where
    _flood(proj)
    _bounded("\n".join(viewer_cli._config_refused_lines()))           # default ask
    out = io.StringIO()
    assert trust.trust(proj, env, out, yes=True) == 0
    _bounded(out.getvalue())
    _bounded("\n".join(viewer_cli._config_refused_lines()))           # trusted
    _bounded(cmd.run("/alr-ctl config", _ctx(env, clone)).text)
    listing = cmd.run("/alr-ctl config", _ctx(env, clone)).text.splitlines()
    assert (f"  and {FLOOD - cf.REFUSED_KEYS_SHOWN} more attempts from the project file, "
            "not shown") in listing
    proj.write_bytes(proj.read_bytes() + b"one_more = 1\n")           # changed: keys added
    lines = viewer_cli._config_refused_lines()
    _bounded("\n".join(lines))
    assert "  keys added: one_more" in lines
    assert [x for x in lines if x.startswith("    refused (a repository")] == [
        "    refused (a repository may not set these): "
        + ", ".join(f"junk_name_{i}" for i in range(cf.REFUSED_KEYS_SHOWN))
        + f" and {FLOOD + 1 - cf.REFUSED_KEYS_SHOWN} more"]


def test_the_journal_holds_one_refusal_line_and_the_whole_path(where, tmp_path, monkeypatch):
    env, clone, user, _proj = where
    deep = clone / "d" / ("p" * 60) / ("q" * 60)
    deep.mkdir(parents=True)
    (deep / ".git").mkdir()
    (deep / ".alr").mkdir()
    deep_proj = deep / ".alr" / "config.toml"
    deep_proj.write_bytes(b'log_dir = "elsewhere"\n')
    user.write_bytes(b'repo_settings = "trusted"\n')
    assert len(str(deep_proj.resolve())) > tm.TAG_MAX_CHARS
    result = cmd.run("/alr-ctl config", _ctx(env, deep))
    kept = [r for r in result.journal.splitlines() if "refused" in r]
    assert kept == ["  log_dir = ?elsewhere? from project: refused "
                    f"({cf.REPO_MAY_NOT})"]
    assert (f"  project file {cmd._tok_path(str(deep_proj.resolve()))}: "
            "trusted?by?repo_settings") in result.journal.splitlines()
    # the summary is the display's alone, whatever the path's length
    assert not [r for r in result.journal.splitlines() if r.startswith("  project?config")]
    assert [r for r in result.text.splitlines() if r.startswith("  project config ")]


# ----------------------------------------------------- 13: no prompt, no block

def test_a_hook_with_a_closed_stdin_writes_one_note_over_two_turns(where, monkeypatch, capsys):
    _env, clone, _user, proj = where
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdin", closed)
    for _ in range(2):
        sink.resolve_sink_path(cwd=clone)
    assert capsys.readouterr().err.splitlines() == [
        f"alr-emit: untrusted project settings ignored; run alr trust {proj.parent.parent}"]


# ----------------------------------------------------- 14: record_file_mode

@pytest.mark.parametrize("layer", ["project", "env", "flag"])
def test_record_file_mode_is_the_user_configs_alone(where, layer):
    env, clone, user, proj = where
    run_env, flags = dict(env), None
    user.write_bytes(b'repo_settings = "trusted"\n')
    if layer == "project":
        proj.write_bytes(b'record_file_mode = "0640"\n')
    elif layer == "env":
        run_env["ALR_RECORD_FILE_MODE"] = "0640"
    else:
        flags = {"record_file_mode": "0640"}
    c = cf.load_config(clone, run_env, flags)
    assert (c.values["record_file_mode"], c.sources["record_file_mode"]) == ("0600", "default")
    assert ("record_file_mode", "0640", layer) in c.refused
    assert cf.user_record_file_mode(run_env) == 0o600


@pytest.mark.parametrize("value", ["640", "0o640", "0x1a0", "0b110100000", "6_40", "600",
                                   "true", '["0600"]', '"0644"'])
def test_a_record_file_mode_of_another_type_names_the_two_values(where, value, reader):
    """Every integer spelling TOML has, read by both readers, is refused
    with the one message naming the two values; the mode stays 0600."""
    env, _clone, user, _proj = where
    user.write_bytes(f"record_file_mode = {value}\n".encode("utf-8"))
    with pytest.raises(cf.ConfigError) as caught:
        cf.load_config(None, env)
    assert str(caught.value) == ('record_file_mode from user must be "0600" or "0640" '
                                 "(a quoted string; a record file is never world-readable)")
    assert cf.user_record_file_mode(env) == 0o600


@pytest.mark.parametrize("raw,number", [("416", 416), ("+4_16", 416), ("-1_0", -10),
                                        ("0x1a0", 416), ("0x1_A0", 416), ("0o640", 416),
                                        ("0o6_40", 416), ("0b110100000", 416)])
def test_the_stdlib_free_reader_reads_every_toml_integer_spelling(raw, number):
    assert cf.parse_toml_minimal(f"n = {raw}\n") == {"n": number}
    if cf._tomllib is not None:
        assert cf._tomllib.loads(f"n = {raw}\n") == {"n": number}


@pytest.mark.parametrize("raw", ["0x", "0o8", "0b2", "6__40", "_640", "640_", "+0x1a0",
                                 "0X1a0", "0o_640", "1e3"])
def test_the_stdlib_free_reader_refuses_what_is_no_toml_integer(raw):
    with pytest.raises(cf.ConfigError, match="unsupported TOML value"):
        cf.parse_toml_minimal(f"n = {raw}\n")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("value,mode", [("0600", 0o600), ("0640", 0o640)])
def test_the_record_file_is_created_with_the_mode(where, tmp_path, value, mode):
    env, _clone, user, _proj = where
    user.write_bytes(f'record_file_mode = "{value}"\n'.encode("utf-8"))
    target = tmp_path / "fresh" / "records.jsonl"
    old = os.umask(0o022)
    try:
        with paths.open_private_append(target, cf.user_record_file_mode(env)) as fh:
            fh.write("{}\n")
    finally:
        os.umask(old)
    assert os.stat(target).st_mode & 0o777 == mode


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_looser_record_file_is_reported_only_when_the_mode_is_set(where, monkeypatch):
    env, _clone, user, proj = where
    records = Path(env["ALR_EMIT_HOME"]) / "records.jsonl"
    os.chmod(records, 0o644)
    proj.unlink()
    assert not [x for x in viewer_cli._config_refused_lines() if "record file" in x]
    user.write_bytes(b"")
    assert not [x for x in viewer_cli._config_refused_lines() if "record file" in x]
    user.write_bytes(b'record_file_mode = "0600"\n')
    lines = [x for x in viewer_cli._config_refused_lines() if "record file" in x]
    assert lines == ["warning: record file .../emit/records.jsonl is mode 0644, looser than "
                     "record_file_mode 0600; alr does not change it (chmod 600 it to match)"]
    assert os.stat(records).st_mode & 0o777 == 0o644            # never changed
    # under the home, the file is named from ~
    inside = Path(env["HOME"]) / "alr" / "records.jsonl"
    inside.parent.mkdir()
    inside.write_bytes(b"")
    os.chmod(inside, 0o640)
    monkeypatch.setenv("ALR_EMIT_HOME", str(inside.parent))
    lines = [x for x in viewer_cli._config_refused_lines() if "record file" in x]
    assert lines == ["warning: record file ~/alr/records.jsonl is mode 0640, looser than "
                     "record_file_mode 0600; alr does not change it (chmod 600 it to match)"]


# ----------------------------------------------------- 15: required_tags

def test_a_repositorys_required_tags_keep_project_scoped_keys_only(where):
    env, clone, user, proj = where
    user.write_bytes(b'repo_settings = "trusted"\n')
    proj.write_bytes(b'required_tags = ["task", "credential", "principal:", "effort", '
                     b'"client"]\n')
    c = cf.load_config(clone, env)
    assert (c.values["required_tags"], c.sources["required_tags"]) == (["task", "client"],
                                                                       "project")
    assert [v for k, v, s in c.refused if k == "required_tags"] == [
        "credential", "principal:", "effort"]
    text = cmd.run("/alr-ctl config", _ctx(env, clone)).text.splitlines()
    assert ("  required_tags = 'credential' from project: refused (a repository may require "
            "only project, task, client and cost_center)") in text
    user.write_bytes(b'repo_settings = "trusted"\nrequired_tags = ["credential"]\n')
    assert cf.load_config(clone, env).values["required_tags"] == ["credential"]
