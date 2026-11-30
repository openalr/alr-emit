"""The managed profile: one name, one normalizer, and the old name as a
deprecated alias that is never a way to a weaker profile."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit.session import SessionStore

S = "5e551011-0000-4000-8000-0000000000c1"
OLD = "fab" + "ric"          # the deprecated spelling, built so a scan of the package stays honest
ZWSP = chr(0x200B)
PKG = Path(cf.__file__).resolve().parent


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "ALR_EMIT_HOME": str(tmp_path / "emit")}


def user_config(env, text):
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    # Every project file these tests write is meant to apply (alr trust is tested apart).
    trusted = "" if "repo_settings" in text else 'repo_settings = "trusted"\n'
    (path / "config.toml").write_text(trusted + text, encoding="utf-8")


def context(env, tmp_path, harness="claude-code", session=S):
    return cmd.Context(harness=harness, session_id=session, env=env, cwd=str(tmp_path))


def write_state(ctx, profile, **extra):
    """A state.json as a version that named the profile ``profile`` wrote it."""
    store = ctx.store()
    state = store.fresh("personal")
    state["profile"] = profile
    state.update(extra)
    store.dir.mkdir(parents=True, exist_ok=True)
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    return store


# ------------------------------------------------------------ the names

def test_the_profiles_are_personal_and_managed():
    assert cf.PROFILES == ("personal", "managed")
    assert cf.PROFILE_ALIASES == {OLD: "managed"}


@pytest.mark.parametrize("value,expected", [
    ("personal", "personal"), ("managed", "managed"), (OLD, "managed"),
])
def test_canonical_profile(value, expected):
    assert cf.canonical_profile(value) == expected


@pytest.mark.parametrize("value", [
    "", " ", "Managed", "MANAGED", "managed\n", " managed",
    OLD.capitalize(), OLD.upper(), " " + OLD, OLD + "\n", OLD + ZWSP, "managed" + ZWSP,
    "pers" + chr(0x043E) + "nal", "manag" + chr(0x0435) + "d",
    "\ud800", "x" * 100000, "personal\x00", None, 0, 1, True, False, [], ["managed"],
    {"profile": "managed"}, b"managed",
])
def test_canonical_profile_refuses_every_other_value(value):
    with pytest.raises(cf.ConfigError):
        cf.canonical_profile(value)


def test_the_only_line_naming_the_old_profile_is_the_alias_table():
    quoted = f'"{OLD}"'
    hits = [(path.name, n, line.strip())
            for path in sorted(PKG.rglob("*.py"))
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if quoted in line]
    assert hits == [("config.py", hits[0][1], 'PROFILE_ALIASES = {"' + OLD + '": "managed"}')]


# ------------------------------------------------------------ every entry point

@pytest.mark.parametrize("spelled", ["managed", OLD])
def test_the_user_config_loads_canonical(env, tmp_path, spelled):
    user_config(env, f'profile = "{spelled}"\n')
    c = cf.load_config(tmp_path, env)
    assert (c.profile, c.sources["profile"]) == ("managed", "user")
    assert c.values["profile"] == "managed"
    assert c.profile_alias == (OLD if spelled == OLD else None)


@pytest.mark.parametrize("spelled", ["Managed", OLD.capitalize(), OLD + "\\n", OLD + ZWSP, "weird"])
def test_an_unknown_user_profile_is_refused_as_before(env, tmp_path, spelled):
    user_config(env, f'profile = "{spelled}"\n')
    with pytest.raises(cf.ConfigError, match="profile from user must be one of"):
        cf.load_config(tmp_path, env)


@pytest.mark.parametrize("layer", ["env", "flag", "project"])
@pytest.mark.parametrize("attempt", ["personal", OLD, "managed", "bogus"])
def test_a_lower_layer_attempt_is_listed_and_never_taken(env, tmp_path, layer, attempt):
    user_config(env, "")         # trusts every project file: a refusal is then listed
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    e, flags = dict(env), None
    if layer == "env":
        e["ALR_PROFILE"] = attempt
    elif layer == "flag":
        flags = {"profile": attempt}
    else:
        (repo / ".alr").mkdir()
        (repo / ".alr" / "config.toml").write_text(f'profile = "{attempt}"\n', encoding="utf-8")
    c = cf.load_config(repo, e, flags)
    assert (c.profile, c.sources["profile"], c.profile_alias) == ("personal", "default", None)
    assert c.refused == [("profile", attempt, layer)]     # as typed, never renamed


def test_a_lower_layer_cannot_downgrade_an_aliased_managed_install(env, tmp_path):
    user_config(env, f'profile = "{OLD}"\n')
    c = cf.load_config(tmp_path, dict(env, ALR_PROFILE="personal"))
    assert (c.profile, c.sources["profile"]) == ("managed", "user")
    assert c.refused == [("profile", "personal", "env")]


def test_a_session_state_with_the_old_name_loads_as_managed(env, tmp_path):
    ctx = context(env, tmp_path)
    write_state(ctx, OLD)
    assert ctx.store().load("personal")["profile"] == "managed"
    live = cmd._open(ctx)
    assert live.state["profile"] == "managed" and live.cfg.profile == "managed"
    assert live.managed is True


def test_the_next_save_writes_the_new_name(env, tmp_path):
    ctx = context(env, tmp_path)
    write_state(ctx, OLD)
    assert cmd.run("/alr-tag add team:alpha", ctx).changed
    saved = json.loads(ctx.store().state_path.read_text(encoding="utf-8"))
    assert saved["profile"] == "managed"


@pytest.mark.parametrize("bad", [
    "Fabric", OLD.upper(), " " + OLD, OLD + "\n", OLD + ZWSP, "managed\n", "", None, 7, [OLD],
])
def test_a_state_with_an_unusable_profile_is_refused_never_personal(env, tmp_path, bad):
    ctx = context(env, tmp_path)
    store = write_state(ctx, bad)
    with pytest.raises(ValueError, match="saved profile is not usable"):
        store.load("personal")
    result = cmd.run("/alr-ctl stop x", ctx)
    assert result.refused == "config_error"
    assert json.loads(store.state_path.read_text(encoding="utf-8"))["emitting"] is True


def test_a_state_with_no_profile_is_refused(env, tmp_path):
    ctx = context(env, tmp_path)
    store = write_state(ctx, "personal")
    state = json.loads(store.state_path.read_text(encoding="utf-8"))
    del state["profile"]
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    assert cmd.run("/alr-ctl stop x", ctx).refused == "config_error"


def test_a_state_naming_managed_stays_managed_under_a_personal_config(env, tmp_path):
    ctx = context(env, tmp_path)
    write_state(ctx, OLD)
    assert cmd.run("/alr-ctl stop x", ctx).refused == "stop_refused_managed"


def test_the_provisioned_profile_pins_a_session_saved_as_personal(env, tmp_path):
    ctx = context(env, tmp_path)
    write_state(ctx, "personal")
    user_config(env, f'profile = "{OLD}"\n')
    live = cmd._open(ctx)
    assert live.state["profile"] == "managed" and live.cfg.profile == "managed"


@pytest.mark.parametrize("parent_profile", ["managed", OLD])
def test_a_child_copied_from_a_parent_carries_the_canonical_profile(env, tmp_path, parent_profile):
    parent = context(env, tmp_path)
    write_state(parent, parent_profile)
    child = context(env, tmp_path, session="5e551011-0000-4000-8000-0000000000c2")
    assert cmd.inherit(parent, child) is True
    raw = json.loads(child.store().state_path.read_text(encoding="utf-8"))
    assert raw["profile"] == "managed"
    assert cmd.run("/alr-ctl stop x", child).refused == "stop_refused_managed"


def test_a_child_cannot_be_made_personal_from_a_managed_parent(env, tmp_path):
    parent = context(env, tmp_path)
    write_state(parent, "managed")
    user_config(env, 'profile = "personal"\n')
    child = context(env, tmp_path, session="5e551011-0000-4000-8000-0000000000c3")
    cmd.inherit(parent, child)
    assert json.loads(child.store().state_path.read_text(encoding="utf-8"))["profile"] == "managed"


def test_fresh_and_with_session_canonicalize_and_refuse(env, tmp_path):
    store = SessionStore("claude-code", S, env)
    assert store.fresh(OLD)["profile"] == "managed"
    with pytest.raises(cf.ConfigError):
        store.fresh("Managed")
    base = cf.load_config(tmp_path, env)
    assert base.with_session({}, profile=OLD).profile == "managed"
    with pytest.raises(cf.ConfigError):
        base.with_session({}, profile=OLD + ZWSP)


def test_a_session_cannot_set_its_own_profile(env, tmp_path):
    ctx = context(env, tmp_path)
    for value in ("managed", OLD, "personal"):
        assert cmd.run(f"/alr-ctl config profile {value}", ctx).refused == "not_session_settable"
    assert "profile personal" in cmd.run("/alr-ctl status", ctx).text


# ------------------------------------------------------------ names and codes

def test_the_refusal_codes_and_constants_say_managed(env, tmp_path):
    user_config(env, 'profile = "managed"\n')
    ctx = context(env, tmp_path)
    stop = cmd.run("/alr-ctl stop now", ctx)
    assert stop.refused == "stop_refused_managed"
    assert stop.text == cmd.MANAGED_STOP_REFUSAL == "alr: metering cannot be turned off under the managed profile"
    config = cmd.run("/alr-ctl config task_class batch", ctx)
    assert config.refused == "config_locked_managed"
    assert "config is read-only under the managed profile" in config.text
    assert cf.MANAGED_PROVISIONED_ONLY == ("transmit", "destination")


def test_no_old_name_is_left_among_the_public_names():
    assert not hasattr(cmd, OLD.upper() + "_STOP_REFUSAL")
    assert not hasattr(cf, OLD.upper() + "_PROVISIONED_ONLY")
    assert not hasattr(cmd._Live, OLD)
    assert isinstance(cmd._Live.managed, property)


def test_a_reply_journal_with_the_old_codes_still_reads(env, tmp_path):
    ctx = context(env, tmp_path)
    store = ctx.store()
    store.dir.mkdir(parents=True)
    rows = [
        {"schema": "alr-replies/0.1", "seq": 1, "at": "2026-10-20T10:00:00.000Z", "session_id": S,
         "harness": "claude-code", "command": "/alr-ctl stop", "applies_from_turn": 1,
         "reply": "alr: metering cannot be turned off under the managed (profile = \"" + OLD
                  + "\") configuration"},
        {"schema": "alr-replies/0.1", "seq": 2, "at": "2026-10-20T10:00:01.000Z", "session_id": S,
         "harness": "claude-code", "command": "/alr-ctl config", "applies_from_turn": 1,
         "reply": "alr config: refused (config_locked_" + OLD + "); nothing changed"},
    ]
    store.replies_path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    read, skipped = store.replies_checked()
    assert skipped == [] and [r["seq"] for r in read] == [1, 2]
    assert read[1]["reply"].endswith("nothing changed") and OLD in read[0]["reply"]
    user_config(env, 'profile = "managed"\n')
    assert cmd.run("/alr-ctl stop now", ctx).refused == "stop_refused_managed"
    after = store.replies()
    assert [r["seq"] for r in after] == [1, 2, 3]
    assert after[2]["reply"] == "alr: metering cannot be turned off under the managed profile"
