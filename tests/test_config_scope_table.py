"""Every config key has exactly one scope (``config.SCOPES``): a project fact
(a repository's project file may set it), routing or personal (never from a
repository). For project facts the precedence is default < project < user <
env < flag < session, so the developer's own word is last. A project file may
only tighten ``tag_checks`` and only add to ``work_types``; its ``default_tags``
keep only project-scoped tags; ``plan_file`` never leaves the repository root.

Everything runs in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import tagmodel as tm

S = "5e551011-0000-4000-8000-0000000000e1"

# The scope of every key, as designed; a change to the table must change this too.
EXPECTED_SCOPES = {
    "profile": "personal", "log_dir": "routing", "transmit": "routing",
    "destination": "routing", "default_tags": "project fact",
    "required_tags": "project fact", "work_types": "project fact",
    "clients": "project fact", "cost_centers": "project fact",
    "tag_checks": "project fact", "task_class": "project fact", "provider": "personal",
    "credential_label": "personal", "credential_kind": "personal",
    "credential_id": "personal", "project": "project fact", "plan_file": "project fact",
    "repo_settings": "personal", "record_file_mode": "personal",
    "local_rates": "personal", "project_rates_paid": "personal",
    "rates_file": "project fact", "rates_sha256": "project fact",
    "price_book_keys": "personal",
}
# What a project file could not set before the table: still refused.
EARLIER_REFUSALS = ("profile", "log_dir", "transmit", "destination", "provider",
                    "credential_label", "credential_kind", "credential_id")


def test_every_key_has_exactly_one_scope():
    assert set(cf.SCOPES) == set(cf.DEFAULTS), "a key in DEFAULTS has no scope (or a stale one)"
    assert all(scope in cf.SCOPE_NAMES for scope in cf.SCOPES.values())
    assert cf.SCOPES == EXPECTED_SCOPES


def test_a_key_the_table_does_not_name_is_personal():
    assert cf.scope_of("some_key_added_later") == cf.SCOPE_PERSONAL


def test_nothing_refused_before_becomes_settable():
    assert set(EARLIER_REFUSALS) <= set(cf.NEVER_FROM_PROJECT)
    assert set(cf.NEVER_FROM_PROJECT) == {k for k, s in EXPECTED_SCOPES.items() if s != "project fact"}


def _toml(value) -> str:
    return json.dumps(value)


@pytest.fixture
def where(tmp_path, monkeypatch):
    """(env, clone, write_user, write_project): a synthetic home and a clone."""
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
    user_cfg = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user_cfg.parent.mkdir(parents=True)

    def write(path: Path, values: dict) -> None:
        lines = [f"{k} = {_toml(v)}" for k, v in values.items()]
        lines += USER_EXTRA if path == user_cfg else []
        path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    write(user_cfg, {})
    return (env, clone, lambda **v: write(user_cfg, v),
            lambda **v: write(clone / ".alr" / "config.toml", v))


# Lines every user config in these tests carries: every project file applies.
USER_EXTRA: list[str] = ['repo_settings = "trusted"']

# Two values per project fact: (the project file's, the higher layer's).
FACTS = {
    "project": ("repo-proj", "my-proj"),
    "plan_file": ("plans/repo.json", "plans/mine.json"),
    "task_class": ("batch", "review"),
    "required_tags": (["task"], ["client"]),
}


@pytest.mark.parametrize("key", sorted(FACTS))
def test_the_user_config_wins_over_the_project_file(where, key):
    env, clone, user, project = where
    theirs, mine = FACTS[key]
    project(**{key: theirs})
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (theirs, "project")
    user(**{key: mine})
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (mine, "user")


@pytest.mark.parametrize("key", sorted(k for k in FACTS if k in cf.ENV_KEYS))
def test_env_wins_over_user_and_flag_over_env(where, key):
    env, clone, user, project = where
    theirs, mine = FACTS[key]
    project(**{key: theirs})
    user(**{key: mine})
    run_env = dict(env, **{cf.ENV_KEYS[key]: theirs})
    c = cf.load_config(clone, run_env)
    assert (c.values[key], c.sources[key]) == (theirs, "env")
    c = cf.load_config(clone, run_env, flags={key: mine})
    assert (c.values[key], c.sources[key]) == (mine, "flag")
    # and the project file alone under env: env wins
    user()
    c = cf.load_config(clone, run_env)
    assert c.sources[key] == "env"


def test_the_session_wins_over_every_layer(where):
    env, clone, user, project = where
    project(task_class="batch")
    user(task_class="review")
    c = cf.load_config(clone, dict(env, ALR_TASK_CLASS="ops"), flags={"task_class": "flagged"})
    s = c.with_session({"task_class": "chat"})
    assert (s.values["task_class"], s.sources["task_class"]) == ("chat", "session")


def _tags(env, clone) -> list[str]:
    ctx = cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(clone), who="tester")
    c = cf.load_config(clone, env)
    return tm.effective(tm.SessionLayer(), cmd.lower_layers(c, ctx))


def test_default_tags_the_user_layer_wins_a_single_valued_key(where):
    env, clone, user, project = where
    project(default_tags=["project:repo-proj", "team:repo"])
    user(default_tags=["project:my-proj"])
    tags = _tags(env, clone)
    assert "project:my-proj" in tags and "project:repo-proj" not in tags
    assert "team:repo" not in tags          # team: is not a project-scoped key


def test_the_project_key_is_the_default_project_tag(where):
    env, clone, user, project = where
    project(project="repo-proj")
    assert "project:repo-proj" in _tags(env, clone)
    user(project="my-proj")
    tags = _tags(env, clone)
    assert "project:my-proj" in tags and "project:repo-proj" not in tags
    # a project: tag in the same layer's default_tags wins over the key
    user(project="my-proj", default_tags=["project:explicit"])
    assert "project:explicit" in _tags(env, clone)


@pytest.mark.parametrize("value", ["has space", "x" * 200, "semi;colon", ""])
def test_a_project_code_that_makes_no_tag_is_refused_where_set(where, value):
    env, clone, user, project = where
    user(project=value)
    c = cf.load_config(clone, env)
    if value == "":
        assert c.values["project"] == "" and c.refused == []
    else:
        assert c.values["project"] == "" and ("project", value, "user") in c.refused


def test_tag_checks_a_repository_only_tightens(where):
    env, clone, user, project = where
    project(tag_checks="refuse")
    c = cf.load_config(clone, env)
    assert (c.values["tag_checks"], c.sources["tag_checks"]) == ("refuse", "project")
    user(tag_checks="warn")
    c = cf.load_config(clone, env)
    assert (c.values["tag_checks"], c.sources["tag_checks"]) == ("refuse", "project")
    # the other way: the user's refuse is never lowered by the repository's warn
    user(tag_checks="refuse")
    project(tag_checks="warn")
    c = cf.load_config(clone, env)
    assert (c.values["tag_checks"], c.sources["tag_checks"]) == ("refuse", "user")
    assert ("tag_checks", "warn", "project") in c.refused
    assert cf.refusal_reason("tag_checks", "project") == (
        "a repository may only tighten tag_checks (warn to refuse)")
    # a repository's warn under the default warn changes nothing and is not a refusal
    user()
    c = cf.load_config(clone, env)
    assert c.values["tag_checks"] == "warn" and c.refused == []


def test_tag_checks_and_work_types_are_still_refused_from_env(where):
    env, clone, user, project = where
    c = cf.load_config(clone, dict(env, ALR_TAG_CHECKS="warn", ALR_WORK_TYPES="x"))
    assert {(k, s) for k, _v, s in c.refused} == {("tag_checks", "env"), ("work_types", "env")}


def test_clients_and_cost_centers_are_refused_from_env(where):
    env, clone, user, project = where
    c = cf.load_config(clone, dict(env, ALR_CLIENTS_LIST="x", ALR_CLIENTS="a.csv",
                                   ALR_COST_CENTERS="b.csv"))
    # ALR_CLIENTS and ALR_COST_CENTERS name the list FILES (tag_lists), never these keys
    assert c.values["clients"] == [] and c.values["cost_centers"] == []
    assert "clients" not in cf.ENV_KEYS and "cost_centers" not in cf.ENV_KEYS
    c = cf.load_config(clone, env, {"clients": ["x"], "cost_centers": ["y"]})
    assert {(k, s) for k, _v, s in c.refused} == {("clients", "flag"), ("cost_centers", "flag")}
    assert c.values["clients"] == [] and c.values["cost_centers"] == []


@pytest.mark.parametrize("key", ["clients", "cost_centers"])
def test_clients_and_cost_centers_a_repository_only_adds(where, key):
    env, clone, user, project = where
    user(**{key: ["mine", "shared"]})
    project(**{key: ["shared", "theirs"]})
    c = cf.load_config(clone, env)
    assert c.values[key] == ["mine", "shared", "theirs"]
    assert c.sources[key] == "user+project"
    project(**{key: ["shared"]})
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (["mine", "shared"], "user")
    user()
    project(**{key: ["theirs"]})
    c = cf.load_config(clone, env)
    assert (c.values[key], c.sources[key]) == (["theirs"], "project")


def test_work_types_a_repository_only_adds(where):
    env, clone, user, project = where
    user(work_types=["mine", "shared"])
    project(work_types=["shared", "theirs"])
    c = cf.load_config(clone, env)
    assert c.values["work_types"] == ["mine", "shared", "theirs"]
    assert c.sources["work_types"] == "user+project"
    # the other way: a shorter repository list never removes the user's types
    project(work_types=["shared"])
    c = cf.load_config(clone, env)
    assert (c.values["work_types"], c.sources["work_types"]) == (["mine", "shared"], "user")
    user()
    project(work_types=["theirs"])
    c = cf.load_config(clone, env)
    assert (c.values["work_types"], c.sources["work_types"]) == (["theirs"], "project")


FORBIDDEN_TAGS = ["credential:repo-key", "effort:other-work", "work_type:theirs",
                  "billed_by:someone", "Project:cased", "principal:someone", "grader:someone"]


def test_default_tags_from_a_repository_keep_project_scoped_tags_only(where):
    env, clone, user, project = where
    allowed = ["project:p1", "task:t1", "client:c1", "cost_center:cc1", "free-tag"]
    project(default_tags=allowed + FORBIDDEN_TAGS)
    c = cf.load_config(clone, env)
    assert c.project_tags == allowed
    assert [v for k, v, s in c.refused if k == "default_tags" and s == "project"] == FORBIDDEN_TAGS
    # the user's own config may still carry any tag
    user(default_tags=FORBIDDEN_TAGS)
    assert cf.load_config(clone, env).user_tags == FORBIDDEN_TAGS


def test_a_repository_tag_file_keeps_project_scoped_tags_only(where, capsys):
    env, clone, user, project = where
    (clone / ".alr-tags").write_bytes(b"task:t9\ncredential:repo-key\nfree-two\n")
    tags = _tags(env, clone)
    assert "task:t9" in tags and "free-two" in tags and "credential:repo-key" not in tags
    err = capsys.readouterr().err
    assert "refusing 1 tag from .alr-tags (lines 2)" in err and "repo-key" not in err
    # the emitters' own path reads the same file the same way
    from alr_emit import tags as rc01a

    assert rc01a.resolve_tags("grok-cli", None, str(clone), env) == ["task:t9", "free-two"]


@pytest.mark.parametrize("bad", ["/etc/plan.json", "\\\\host\\share\\p.json", "C:\\p.json",
                                 "~/p.json", "../outside.json", "plans/../../x.json",
                                 "plans\\..\\..\\x.json"])
def test_plan_file_outside_the_root_is_refused(where, bad):
    env, clone, user, project = where
    project(plan_file=bad)
    c = cf.load_config(clone, env)
    assert c.values["plan_file"] == "" and ("plan_file", bad, "project") in c.refused
    assert c.plan_file_path() is None


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_plan_file_through_a_link_out_of_the_root_is_refused(where, tmp_path):
    env, clone, user, project = where
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "p.json").write_bytes(b"{}")
    try:
        (clone / "plans").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this system cannot make a symlink")
    project(plan_file="plans/p.json")
    c = cf.load_config(clone, env)
    assert ("plan_file", "plans/p.json", "project") in c.refused
    assert c.plan_file_path() is None


def test_plan_file_inside_the_root_resolves_there(where):
    env, clone, user, project = where
    project(plan_file="plans/q4.json")
    c = cf.load_config(clone, env)
    assert c.plan_file_path() == clone.resolve() / "plans" / "q4.json"
    # from a subdirectory of the clone too
    (clone / "src").mkdir()
    c = cf.load_config(clone / "src", env)
    assert c.plan_file_path() == clone.resolve() / "plans" / "q4.json"


def test_names_that_are_no_key_are_listed(where):
    env, clone, user, project = where
    path = clone / ".alr" / "config.toml"
    path.write_bytes(b'Log_Dir = "x"\n[routing]\nlog_dir = "y"\n')
    c = cf.load_config(clone, env)
    names = {k for k, _v, s in c.refused if s == "project"}
    assert names == {"Log_Dir", "routing"}
    assert c.sources["log_dir"] == "default"


def _alr(*argv: str) -> tuple[int, str]:
    import io

    from alr_emit.viewer import cli as viewer_cli

    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def test_the_project_key_is_the_default_project_of_plan_ev_and_accept(where, monkeypatch,
                                                                       capsys):
    env, clone, user, project = where
    sink = clone.parent / "records.jsonl"
    sink.write_bytes(b"")
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    monkeypatch.chdir(clone)
    code, _ = _alr("plan", "show")
    assert code != 0 and "--project is required" in capsys.readouterr().err
    project(project="repo-proj")
    code, _ = _alr("plan", "show")
    assert code != 0 and "no plan for repo-proj" in capsys.readouterr().err
    code, text = _alr("ev", "--json")
    assert code == 0 and json.loads(text)["plans"] == []
    code, text = _alr("accept", "--task", "t1", "--by", "tester")
    err = capsys.readouterr().err
    assert code == 0 and "--project is required" not in err
    written = [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]
    assert [(d["project"], d["task"]) for d in written] == [("repo-proj", "t1")]


def test_the_plan_file_is_the_default_from_of_plan_new(where, monkeypatch, capsys):
    env, clone, user, project = where
    monkeypatch.setenv("ALR_EMIT_SINK", str(clone.parent / "records.jsonl"))
    monkeypatch.chdir(clone)
    code, _ = _alr("plan", "new", "--project", "p1", "--basis", "metered", "--by", "tester")
    assert code == 2 and "--from is required" in capsys.readouterr().err
    project(plan_file="plans/q4.json")
    code, _ = _alr("plan", "new", "--project", "p1", "--basis", "metered", "--by", "tester")
    err = capsys.readouterr().err
    assert "--from is required" not in err and "q4.json" in err


def test_the_minimal_reader_refuses_a_key_or_table_set_twice():
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal('a = "1"\na = "2"\n')
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal('[t]\na = "1"\n[t]\nb = "2"\n')
    assert cf.parse_toml_minimal('a = "1"\n[t]\na = "2"\n') == {"a": "1", "t": {"a": "2"}}
