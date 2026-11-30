"""/alr-ctl config never shows a credential_* value that looks like key
material: the display and the reply journal both say
<refused: looks like key material> instead."""

from __future__ import annotations

from pathlib import Path

import pytest

from alr_emit import commands as cmd

# synthetic, built in two parts so no file line holds key-shaped text whole
SHAPED = "xai-" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2H1g0F9e8D7c6"
SHOWN = "<refused: looks like key material>"


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"), "ALR_EMIT_HOME": str(tmp_path / "emit")}


def user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    # Every project file these tests write is meant to apply (alr trust is tested apart).
    trusted = "" if "repo_settings" in text else 'repo_settings = "trusted"\n'
    (path / "config.toml").write_text(trusted + text, encoding="utf-8")


def ctx(env, cwd=None):
    return cmd.Context(harness="claude-code", session_id="s1", env=env,
                       cwd=str(cwd) if cwd else None)


@pytest.mark.parametrize("key", ["credential_id", "credential_label"])
def test_a_key_shaped_credential_value_is_never_shown(env, key):
    user_config(env, f'{key} = "{SHAPED}"\n')
    for line in ("/alr-ctl config", f"/alr-ctl config {key}"):
        r = cmd.run(line, ctx(env))
        assert f"{key} = {SHOWN}" in r.text and f"{key} = {SHOWN}" in r.journal
        assert SHAPED not in r.text and SHAPED not in r.journal
        assert SHAPED[4:20] not in r.journal


def test_an_ordinary_credential_value_is_still_shown(env):
    user_config(env, 'credential_label = "team-a-prod"\ncredential_id = "wrkspc_01ACMEEXAMPLE0001"\n')
    r = cmd.run("/alr-ctl config", ctx(env))
    assert "credential_label = 'team-a-prod'" in r.text
    assert "credential_id = 'wrkspc_01ACMEEXAMPLE0001'" in r.text
    assert SHOWN not in r.text


def test_a_refused_project_credential_value_is_not_shown(env, tmp_path):
    user_config(env, "")
    proj = tmp_path / "proj"
    (proj / ".alr").mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / ".alr" / "config.toml").write_text(f'credential_label = "{SHAPED}"\n',
                                               encoding="utf-8")
    r = cmd.run("/alr-ctl config credential_label", ctx(env, proj))
    assert "refused (" in r.text and SHOWN in r.text
    assert SHAPED not in r.text and SHAPED not in r.journal
