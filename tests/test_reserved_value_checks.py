"""``/alr-tag`` checks the values of two reserved keys, and WARNS (SPEC 2.3 leaves
values to the organization).

- a ``task:`` that is not a task of its project's issued plan (the latest version in
  each cost basis, as the record file holds it);
- a ``work_type:`` on neither the spec's starter list nor the configured
  ``work_types`` list.

Each prints one warning line and the change is made, on every profile, the managed one
included. Only a provisioned config that sets ``tag_checks = "refuse"`` makes either a
refusal.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from alr_emit import commands as cmd
from alr_emit.config import PROVISIONED_ONLY, ConfigError, load_config, refusal_reason
from alr_emit.reserved import WORK_TYPE_STARTER
from alr_emit.viewer import cli

S = "5e551011-0000-4000-8000-0000000000e1"


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "ALR_EMIT_HOME": str(tmp_path / "emit"),
            "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}


def _user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    # Every project file these tests write is meant to apply (alr trust is tested apart).
    trusted = "" if "repo_settings" in text else 'repo_settings = "trusted"\n'
    (path / "config.toml").write_text(trusted + text, encoding="utf-8")


@pytest.fixture
def ctx(env, tmp_path):
    return cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path), who="tester")


@pytest.fixture
def managed(env, tmp_path):
    _user_config(env, 'profile = "managed"\n')
    return cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))


def _issue_plan(env, tmp_path, project, *tasks):
    plan = tmp_path / f"plan-{project}.json"
    plan.write_text(json.dumps({"tasks": [{"task": t, "budget_usd": 5} for t in tasks]}),
                    encoding="utf-8")
    out = io.StringIO()
    rc = cli.main(["plan", "new", "--project", project, "--basis", "metered", "--from", str(plan),
                   "--by", "tester", "--file", env["ALR_EMIT_SINK"]], out=out)
    assert rc == 0, out.getvalue()


def _warnings(text):
    return [line for line in text.splitlines() if line.startswith("(warning:")]


def test_the_starter_list_is_the_specs():
    assert WORK_TYPE_STARTER == ("plan", "build", "test", "review", "docs", "support", "research")


@pytest.mark.parametrize("value", WORK_TYPE_STARTER)
def test_a_starter_work_type_is_accepted_without_a_warning(ctx, value):
    r = cmd.run(f"/alr-tag add work_type:{value}", ctx)
    assert r.changed and _warnings(r.text) == []


def test_an_unlisted_work_type_warns_once_and_is_accepted(ctx):
    r = cmd.run("/alr-tag add work_type:pairing", ctx)
    assert r.changed and r.refused is None
    assert r.records[0]["to"]["tags"] == ["work_type:pairing"]
    assert _warnings(r.text) == ["(warning: the work_type: value is on neither the starter list "
                                 "nor the configured work_types; accepted)"]


def test_a_configured_work_type_is_accepted_without_a_warning(ctx, env):
    _user_config(env, 'work_types = ["pairing", "triage"]\n')
    assert load_config(ctx.cwd, env).values["work_types"] == ["pairing", "triage"]
    r = cmd.run("/alr-tag add work_type:pairing", ctx)
    assert r.changed and _warnings(r.text) == []
    assert _warnings(cmd.run("/alr-tag add work_type:other", ctx).text) != []


def test_a_task_not_in_the_issued_plan_warns_once_and_is_accepted(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "P:design", "P:build")
    r = cmd.run("/alr-tag add project:P task:P:design", ctx)
    assert r.changed and _warnings(r.text) == []
    r = cmd.run("/alr-tag add task:P:extra", ctx)
    assert r.changed and r.refused is None and "task:P:extra" in r.records[0]["to"]["tags"]
    assert _warnings(r.text) == ["(warning: the task: value is not a task of its project's "
                                 "issued plan; accepted)"]


def test_a_task_is_not_judged_without_an_issued_plan_or_a_project(ctx, env, tmp_path):
    assert _warnings(cmd.run("/alr-tag add task:free", ctx).text) == []          # no project
    assert _warnings(cmd.run("/alr-tag add project:Q task:Q:any", ctx).text) == []   # no plan for Q
    _issue_plan(env, tmp_path, "P", "P:design")
    assert _warnings(cmd.run("/alr-tag set project:Q task:Q:other", ctx).text) == []


def test_both_warnings_in_one_change_are_one_line_each(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "P:design")
    r = cmd.run("/alr-tag add project:P task:P:nope work_type:pairing", ctx)
    assert r.changed and len(_warnings(r.text)) == 2


def test_tag_checks_is_warn_by_default_and_takes_warn_or_refuse(ctx, env):
    assert load_config(ctx.cwd, env).values["tag_checks"] == "warn"
    _user_config(env, 'tag_checks = "refuse"\n')
    assert load_config(ctx.cwd, env).values["tag_checks"] == "refuse"
    _user_config(env, 'tag_checks = "strict"\n')
    with pytest.raises(ConfigError, match="tag_checks"):
        load_config(ctx.cwd, env)


def test_the_managed_profile_warns_by_default(managed, env, tmp_path):
    r = cmd.run("/alr-tag add work_type:pairing", managed)
    assert r.changed and r.refused is None and len(_warnings(r.text)) == 1
    _issue_plan(env, tmp_path, "P", "P:design")
    r = cmd.run("/alr-tag add project:P task:P:extra", managed)
    assert r.changed and r.refused is None and len(_warnings(r.text)) == 1


@pytest.mark.parametrize("profile", ["personal", "managed"])
def test_tag_checks_refuse_refuses_an_unlisted_work_type(ctx, env, profile):
    _user_config(env, f'profile = "{profile}"\ntag_checks = "refuse"\n')
    r = cmd.run("/alr-tag add work_type:pairing", ctx)
    assert r.refused == "work_type_unlisted" and r.records == []
    assert ctx.store().changes() == []
    assert cmd.run("/alr-tag add work_type:build", ctx).changed


@pytest.mark.parametrize("profile", ["personal", "managed"])
def test_tag_checks_refuse_refuses_a_task_not_in_the_plan(ctx, env, tmp_path, profile):
    _user_config(env, f'profile = "{profile}"\ntag_checks = "refuse"\n')
    _issue_plan(env, tmp_path, "P", "P:design")
    assert cmd.run("/alr-tag add project:P task:P:design", ctx).changed
    r = cmd.run("/alr-tag add task:P:extra", ctx)
    assert r.refused == "task_not_in_plan" and r.records == []


def test_an_undo_is_never_refused_or_warned_by_the_value_checks(ctx, env):
    # an undo restores tags the session already held, even when the list has moved since
    _user_config(env, 'profile = "managed"\ntag_checks = "refuse"\nwork_types = ["pairing"]\n')
    assert cmd.run("/alr-tag add work_type:pairing", ctx).changed
    _user_config(env, 'profile = "managed"\ntag_checks = "refuse"\n')
    assert cmd.run("/alr-tag add work_type:build", ctx).changed
    r = cmd.run("/alr-tag undo", ctx)
    assert r.changed and r.refused is None and _warnings(r.text) == []
    assert r.records[0]["to"]["tags"] == ["work_type:pairing"]


def test_an_undo_restoring_an_unplanned_task_is_not_refused(ctx, env, tmp_path):
    _user_config(env, 'tag_checks = "refuse"\n')
    assert cmd.run("/alr-tag add project:P task:P:extra", ctx).changed   # no plan yet
    _issue_plan(env, tmp_path, "P", "P:design")
    assert cmd.run("/alr-tag add task:P:design", ctx).changed
    r = cmd.run("/alr-tag undo", ctx)
    assert r.changed and r.refused is None and _warnings(r.text) == []
    assert "task:P:extra" in r.records[0]["to"]["tags"]


@pytest.mark.parametrize("checks", ["warn", "refuse"])
def test_a_warning_or_refusal_names_the_key_and_never_the_value(ctx, env, tmp_path, checks):
    _user_config(env, f'tag_checks = "{checks}"\n')
    _issue_plan(env, tmp_path, "P", "P:design")
    assert cmd.run("/alr-tag add project:P", ctx).changed
    for typed, key in (("work_type:Zq9pairing", "work_type:"), ("task:P:Zq9extra", "task:")):
        r = cmd.run(f"/alr-tag add {typed}", ctx)
        said = r.text if checks == "refuse" else "\n".join(_warnings(r.text))
        assert f"the {key} value" in said
        assert "Zq9" not in said
        kept = r.journal if checks == "refuse" else "\n".join(_warnings(r.journal))
        assert f"the {key} value" in kept or f"refused ({r.refused})" in kept
        assert "Zq9" not in kept
        if checks == "refuse":
            assert r.refused in ("work_type_unlisted", "task_not_in_plan")
            assert f"refused ({r.refused})" in r.text


def _project_config(tmp_path, text):
    path = tmp_path / ".alr"
    path.mkdir(exist_ok=True)
    (path / "config.toml").write_text(text, encoding="utf-8")


def test_on_the_managed_profile_a_project_file_changes_no_tag_check(ctx, env, tmp_path):
    _user_config(env, 'profile = "managed"\ntag_checks = "refuse"\nwork_types = ["triage"]\n')
    _project_config(tmp_path, 'tag_checks = "warn"\nwork_types = ["pairing"]\n')
    cfg = load_config(ctx.cwd, env)
    assert cfg.values["tag_checks"] == "refuse" and cfg.sources["tag_checks"] == "user"
    assert cfg.values["work_types"] == ["triage"] and cfg.sources["work_types"] == "user"
    assert [(k, src) for k, _v, src in cfg.refused] == [("tag_checks", "project"),
                                                        ("work_types", "project")]
    assert refusal_reason("tag_checks", "project") == (
        "a repository may only tighten tag_checks (warn to refuse)")
    assert refusal_reason("work_types", "project", "managed") == (
        "the managed profile's provisioned config decides this")
    r = cmd.run("/alr-tag add work_type:unlisted-one", ctx)
    assert r.refused == "work_type_unlisted" and r.records == []
    assert cmd.run("/alr-tag add work_type:triage", ctx).changed
    assert cmd.run("/alr-tag add work_type:pairing", ctx).refused == "work_type_unlisted"


def test_on_the_personal_profile_a_project_file_only_adds_work_types(ctx, env, tmp_path):
    _user_config(env, 'tag_checks = "refuse"\nwork_types = ["triage"]\n')
    _project_config(tmp_path, 'tag_checks = "warn"\nwork_types = ["pairing"]\n')
    cfg = load_config(ctx.cwd, env)
    assert cfg.values["tag_checks"] == "refuse" and cfg.sources["tag_checks"] == "user"
    assert cfg.values["work_types"] == ["triage", "pairing"]
    assert cfg.sources["work_types"] == "user+project"
    assert [(k, src) for k, _v, src in cfg.refused] == [("tag_checks", "project")]


def test_an_alr_variable_cannot_set_tag_checks_or_work_types(ctx, env):
    _user_config(env, 'tag_checks = "refuse"\n')
    env = {**env, "ALR_TAG_CHECKS": "warn", "ALR_WORK_TYPES": "pairing"}
    cfg = load_config(ctx.cwd, env)
    assert cfg.values["tag_checks"] == "refuse" and cfg.values["work_types"] == []
    assert sorted((k, src) for k, _v, src in cfg.refused) == [
        ("tag_checks", "env"), ("work_types", "env")]
    assert "tag_checks" in PROVISIONED_ONLY and "work_types" in PROVISIONED_ONLY


# ------------------------------------------------ a project change re-checks the task

TASK_WARNING = ("(warning: the task: value is not a task of its project's issued plan; "
                "accepted)")


def test_a_project_change_rechecks_the_task_in_force_against_the_new_plan(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "P:design")
    _issue_plan(env, tmp_path, "Q", "Q:build")
    assert _warnings(cmd.run("/alr-tag add project:P task:P:design", ctx).text) == []
    r = cmd.run("/alr-tag add project:Q", ctx)
    assert r.changed and r.refused is None
    assert _warnings(r.text) == [TASK_WARNING]
    assert "task:P:design" in r.records[0]["to"]["tags"]          # warned, still accepted


def test_a_project_change_to_a_plan_that_holds_the_task_says_nothing(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "shared")
    _issue_plan(env, tmp_path, "Q", "shared")
    cmd.run("/alr-tag add project:P task:shared", ctx)
    assert _warnings(cmd.run("/alr-tag add project:Q", ctx).text) == []


def test_a_project_change_to_a_project_with_no_plan_judges_nothing(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "P:design")
    cmd.run("/alr-tag add project:P task:P:design", ctx)
    assert _warnings(cmd.run("/alr-tag add project:R", ctx).text) == []


def test_a_project_change_is_refused_where_the_checks_refuse(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "P:design")
    _issue_plan(env, tmp_path, "Q", "Q:build")
    cmd.run("/alr-tag add project:P task:P:design", ctx)
    _user_config(env, 'tag_checks = "refuse"\n')
    r = cmd.run("/alr-tag add project:Q", ctx)
    assert r.refused == "task_not_in_plan" and r.records == []


def test_a_change_that_keeps_the_project_does_not_rejudge_the_task(ctx, env, tmp_path):
    _issue_plan(env, tmp_path, "P", "P:design")
    cmd.run("/alr-tag add project:P", ctx)
    cmd.run("/alr-tag add task:P:extra", ctx)                    # warned once, here
    assert _warnings(cmd.run("/alr-tag add review", ctx).text) == []
