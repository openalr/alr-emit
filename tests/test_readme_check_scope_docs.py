"""The README says who may set ``tag_checks`` and ``work_types``, and the code agrees.

A trusted project file may only tighten ``tag_checks`` and only add to ``work_types`` on
the personal profile; on the managed profile the provisioned config decides; ``ALR_*``
variables and flags never set either.
"""

from __future__ import annotations

from pathlib import Path

from alr_emit import config as cf

ROOT = Path(__file__).resolve().parents[1]
README = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())

SAYS = (
    "`tag_checks`, `work_types`, `clients`, and `cost_centers` are set by the provisioned (user) "
    "config; an `ALR_*` variable or a flag never sets any of them (it is ignored and listed by "
    "`/alr-ctl config`). "
    "On the personal profile a trusted project `.alr/config.toml` may only tighten "
    "`tag_checks` (`warn` to `refuse`, never back) and only add values to `work_types`, "
    "`clients`, and `cost_centers`, "
    "never remove one; a `work_types` list that adds nothing new changes nothing and is not "
    "listed; any other value it sets for them is ignored and listed. On the "
    "managed profile the provisioned config decides all four, and a project file's value for "
    "any of them is ignored and listed."
)


def test_the_readme_states_the_scope_of_tag_checks_and_work_types():
    assert SAYS in README
    assert "come only from the provisioned (user) config, like `profile`" not in README
    assert "a project `.alr/config.toml` or an `ALR_*` variable that sets either is ignored" \
        not in README


def test_the_sample_config_comments_do_not_say_user_config_only():
    assert "beside the starter list (user config only)" not in README
    assert "value checks (user config only)" not in README
    assert "beside the starter list (user config; a trusted project file only adds)" in README
    assert "for the value checks of every form that adds a tag (user config; a trusted " \
        "project file only tightens)" in README
    assert "for /alr-tag's value checks" not in README


def test_the_broken_list_file_paragraph_names_every_form_that_adds_a_tag():
    assert "file, never the value (every form that adds a tag, and `alr plan new|revise` for a " \
        "plan that gives the key)" in README
    assert "never the value (`/alr-tag`, and `alr plan new|revise`" not in README


def test_the_code_does_what_the_readme_says():
    assert cf.MANAGED_CHECKS == ("tag_checks", "work_types", "clients", "cost_centers")
    assert cf.PROVISIONED_ONLY[1:5] == ("tag_checks", "work_types", "clients", "cost_centers")
    assert cf.SCOPES["tag_checks"] == cf.SCOPE_PROJECT_FACT
    assert cf.SCOPES["work_types"] == cf.SCOPE_PROJECT_FACT
    assert cf.refusal_reason("tag_checks", "project") == (
        "a repository may only tighten tag_checks (warn to refuse)")
    assert cf.refusal_reason("tag_checks", "env") != ""


def test_a_project_work_types_list_that_adds_nothing_is_not_listed(tmp_path, monkeypatch):
    """The code behind the README's sentence: a trusted project file's work_types that every
    configured type already holds changes nothing and is not in ``refused``; one that adds a
    type is merged (and is not listed either)."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_text('repo_settings = "trusted"\nwork_types = ["pairing"]\n', encoding="utf-8")
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    project = clone / ".alr" / "config.toml"

    project.write_text('work_types = ["pairing"]\n', encoding="utf-8")
    same = cf.load_config(clone, env)
    assert same.values["work_types"] == ["pairing"]
    assert same.sources["work_types"] == "user"
    assert [r for r in same.refused if r[0] == "work_types"] == []

    project.write_text('work_types = ["pairing", "mob"]\n', encoding="utf-8")
    more = cf.load_config(clone, env)
    assert more.values["work_types"] == ["pairing", "mob"]
    assert more.sources["work_types"] == "user+project"
    assert [r for r in more.refused if r[0] == "work_types"] == []
