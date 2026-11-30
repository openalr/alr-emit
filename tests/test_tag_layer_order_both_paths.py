"""One tag layer order on both tag paths.

A record built at emit (the headless Grok Build and Anthropic SDK adapters,
``tags.resolve_tags``) and a turn's tags in force (``commands.lower_layers``,
what a turn-start hook journals and what a record with no journal line
takes, ``taghook.tags_now``) read the same layers and pick the same winner for
a reserved key: project config ``default_tags`` and ``.alr-tags`` < user
config ``default_tags`` < ``ALR_TAGS``, the order the README states.
"""

from __future__ import annotations

import itertools
import os

import pytest

from alr_emit import tags, taghook

# Lowest first: within the project layer the .alr-tags lines follow the
# project config's default_tags.
LAYERS = ("project_config", "alr_tags", "user_config", "env")


def _setup(tmp_path, values):
    """A repository and an environment where each layer in ``values`` sets
    its tags; the user config trusts every project file's project facts."""
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".alr").mkdir()
    user_dir = tmp_path / "xdg" / "openalr"
    user_dir.mkdir(parents=True)
    home.mkdir()

    def toml_list(items):
        return "[" + ", ".join(f'"{t}"' for t in items) + "]"

    user = ['repo_settings = "trusted"']
    if values.get("user_config"):
        user.append(f"default_tags = {toml_list(values['user_config'])}")
    (user_dir / "config.toml").write_text("\n".join(user) + "\n", encoding="utf-8")
    proj = []
    if values.get("project_config"):
        proj.append(f"default_tags = {toml_list(values['project_config'])}")
    (repo / ".alr" / "config.toml").write_text("\n".join(proj) + "\n", encoding="utf-8")
    if values.get("alr_tags"):
        (repo / ".alr-tags").write_text("\n".join(values["alr_tags"]) + "\n", encoding="utf-8")
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    if values.get("env"):
        env["ALR_TAGS"] = " ".join(values["env"])
    return repo, env


def _both(tmp_path, monkeypatch, values):
    repo, env = _setup(tmp_path, values)
    emit = tags.resolve_tags("anthropic-sdk", None, str(repo), env)
    for name in [n for n in list(os.environ) if n.startswith(("ALR_", "XDG_"))]:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    journaled = taghook.tags_now("claude-code", "", str(repo)) or []
    return emit, journaled


def _of(found, key):
    return [t for t in found if t.startswith(key + ":")]


@pytest.mark.parametrize("key", ["project", "task"])
@pytest.mark.parametrize("pair", list(itertools.combinations(LAYERS, 2)))
def test_the_higher_layer_wins_a_reserved_key_on_both_paths(tmp_path, monkeypatch, key, pair):
    low, high = pair
    values = {low: [f"{key}:from-{low.replace('_', '-')}", "keep"],
              high: [f"{key}:from-{high.replace('_', '-')}"]}
    emit, journaled = _both(tmp_path, monkeypatch, values)
    want = [f"{key}:from-{high.replace('_', '-')}"]
    assert _of(emit, key) == want
    assert _of(journaled, key) == want
    assert emit == journaled


def test_all_four_layers_give_one_tag_list_on_both_paths(tmp_path, monkeypatch):
    values = {"project_config": ["project:pc", "task:pc", "a"],
              "alr_tags": ["project:file", "b"],
              "user_config": ["task:user", "c"],
              "env": ["project:env", "d"]}
    emit, journaled = _both(tmp_path, monkeypatch, values)
    assert emit == journaled
    assert _of(emit, "project") == ["project:env"] and _of(emit, "task") == ["task:user"]
    assert {"a", "b", "c", "d"} <= set(emit)


def _with_session_effort(tmp_path, monkeypatch, layer, adds):
    """Both paths with ``effort:overhead:low`` in ``layer`` and the session's
    own ``adds`` (the emit path's session file, the journaled path's
    ``/alr-tag add``)."""
    repo, env = _setup(tmp_path, {layer: ["effort:overhead:low", "keep"]})
    before = tags.resolve_tags("anthropic-sdk", "s-1", str(repo), env)
    assert _of(before, "effort") == ["effort:overhead:low"]
    for tag in adds:
        tags.apply_command("anthropic-sdk", "s-1", tag, cwd=str(repo), env=env)
    emit = tags.resolve_tags("anthropic-sdk", "s-1", str(repo), env)
    for name in [n for n in list(os.environ) if n.startswith(("ALR_", "XDG_"))]:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    for tag in adds:
        taghook.answer("claude-code", "s-1", ("alr-tag", f"add {tag}"), cwd=str(repo))
    journaled = taghook.tags_now("claude-code", "s-1", str(repo)) or []
    return emit, journaled


# A repository's layers keep only project-scoped tags, so effort: comes from
# the user config or ALR_TAGS.
@pytest.mark.parametrize("layer", ["user_config", "env"])
def test_a_session_effort_replaces_a_lower_effort_on_both_paths(tmp_path, monkeypatch, layer):
    emit, journaled = _with_session_effort(tmp_path, monkeypatch, layer,
                                           ["effort:overhead:high"])
    assert _of(emit, "effort") == ["effort:overhead:high"]
    assert _of(journaled, "effort") == ["effort:overhead:high"]
    assert sorted(emit) == sorted(journaled)


def test_a_later_session_effort_replaces_an_earlier_one_on_both_paths(tmp_path, monkeypatch):
    emit, journaled = _with_session_effort(tmp_path, monkeypatch, "user_config",
                                           ["effort:overhead:mid", "effort:overhead:high"])
    assert _of(emit, "effort") == ["effort:overhead:high"]
    assert _of(journaled, "effort") == ["effort:overhead:high"]
    assert sorted(emit) == sorted(journaled)
