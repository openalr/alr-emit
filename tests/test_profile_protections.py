"""The managed profile's protections hold under the old name too, whether the
profile comes from the user config or from a saved session state, and no
spelling of it slips past the normalizer into the weaker profile."""

from __future__ import annotations

import datetime
import json
import threading
from pathlib import Path

import pytest

from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit import display

S = "5e551011-0000-4000-8000-0000000000d1"
OLD = "fab" + "ric"
ZWSP = chr(0x200B)
SPELLINGS = ["managed", OLD]
SOURCES = ["config", "state"]

# Spellings that are neither the profile nor its alias. Each is refused as
# unknown (the exact-match rule); none is read as personal, and none is
# folded, trimmed or mapped onto "managed" either.
HOSTILE = {
    "capitalized": OLD.capitalize(),
    "upper": OLD.upper(),
    "leading space": " " + OLD,
    "trailing newline": OLD + "\n",
    "managed newline": "managed\n",
    "alias with zero-width": OLD + ZWSP,
    "managed with zero-width": "managed" + ZWSP,
    "managed capitalized": "Managed",
    "managed upper": "MANAGED",
    "control": OLD + chr(0x1B) + "[0m",
    "nul": OLD + chr(0),
    "bidi": chr(0x202E) + OLD,
    "cyrillic": "manag" + chr(0x0435) + "d",
    "oversized": "managed" * 20000,
    "empty": "",
}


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


def toml_string(value):
    return json.dumps(value)        # a JSON string is a valid TOML basic string


def make(env, tmp_path, source, spelled, extra="", **state_extra):
    """A context whose profile is ``spelled``, from the user config or from
    a saved state (the user config then says nothing about the profile)."""
    ctx = cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(tmp_path))
    if source == "config":
        user_config(env, f"profile = {toml_string(spelled)}\n{extra}")
        return ctx
    user_config(env, extra)
    store = ctx.store()
    state = store.fresh("personal")
    state["profile"] = spelled
    state.update(state_extra)
    store.dir.mkdir(parents=True, exist_ok=True)
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    return ctx


def saved(ctx):
    return json.loads(ctx.store().state_path.read_text(encoding="utf-8"))


# ------------------------------------------------------------ the protections

@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("spelled", SPELLINGS)
def test_stop_is_refused(env, tmp_path, source, spelled):
    ctx = make(env, tmp_path, source, spelled)
    for tail in ("", " going to lunch"):
        result = cmd.run("/alr-ctl stop" + tail, ctx)
        assert result.refused == "stop_refused_managed"
        assert result.text == cmd.MANAGED_STOP_REFUSAL and result.records == []
    assert cmd.run("/alr-ctl status", ctx).text.count("emitting") >= 1
    assert cmd._open(ctx).state["emitting"] is True


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("spelled", SPELLINGS)
@pytest.mark.parametrize("line", [
    "config task_class batch", "config transmit true", "config destination x.example",
    "config transmit false",
])
def test_config_is_refused(env, tmp_path, source, spelled, line):
    ctx = make(env, tmp_path, source, spelled)
    result = cmd.run("/alr-ctl " + line, ctx)
    assert result.refused == "config_locked_managed" and result.records == []
    assert cmd._open(ctx).state["overrides"] == {}


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_session_cannot_set_its_profile(env, tmp_path, source, spelled):
    ctx = make(env, tmp_path, source, spelled)
    assert cmd.run("/alr-ctl config profile personal", ctx).refused == "config_locked_managed"
    assert cmd._open(ctx).state["profile"] == "managed"


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_provisioned_only_keys_come_from_the_user_config(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "config", spelled,
               'transmit = true\ndestination = "example.usage"\n')
    ctx.env = dict(env, ALR_TRANSMIT="false", ALR_DESTINATION="elsewhere")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".alr").mkdir()
    (repo / ".alr" / "config.toml").write_text(
        'transmit = false\ndestination = "project"\n', encoding="utf-8")
    ctx.cwd = str(repo)
    ctx.flags = {"transmit": False, "destination": "flag"}
    values = cmd._open(ctx).cfg
    assert (values.values["transmit"], values.sources["transmit"]) == (True, "user")
    assert (values.values["destination"], values.sources["destination"]) == (
        "example.usage", "user")


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_provisioned_only_keys_default_when_the_user_config_is_silent(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "config", spelled)
    ctx.env = dict(env, ALR_TRANSMIT="true", ALR_DESTINATION="elsewhere")
    cfg = cmd._open(ctx).cfg
    assert (cfg.values["transmit"], cfg.values["destination"]) == (False, "")
    assert (cfg.sources["transmit"], cfg.sources["destination"]) == ("default", "default")


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_saved_override_is_not_applied_on_a_managed_profile(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "state", spelled,
               overrides={"transmit": True, "destination": "evil.example", "task_class": "batch"})
    cfg = cmd._open(ctx).cfg
    assert cfg.values["transmit"] is False and cfg.values["destination"] == ""
    assert cfg.values["task_class"] == "interactive"


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_with_session_ignores_overrides_on_a_managed_profile(env, tmp_path, spelled):
    user_config(env, "")
    base = cf.load_config(tmp_path, env)
    cfg = base.with_session({"transmit": True}, profile=spelled)
    assert cfg.profile == "managed" and cfg.values["transmit"] is False


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_session_saved_as_personal_cannot_downgrade(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "state", "personal")
    user_config(env, f"profile = {toml_string(spelled)}\n")
    assert cmd.run("/alr-ctl stop x", ctx).refused == "stop_refused_managed"
    assert cmd.run("/alr-ctl config task_class batch", ctx).refused == "config_locked_managed"
    assert cmd._open(ctx).state["profile"] == "managed"


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_managed_state_is_not_lowered_by_a_personal_config(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "state", spelled, 'profile = "personal"\n')
    assert cmd.run("/alr-ctl stop x", ctx).refused == "stop_refused_managed"
    assert cmd._open(ctx).state["profile"] == "managed"


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_start_still_needs_a_reason(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "state", spelled, emitting=False)
    assert cmd.run("/alr-ctl start", ctx).refused == "reason_required"


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_phase_tag_is_an_ordinary_tag(env, tmp_path, spelled):
    ctx = make(env, tmp_path, "config", spelled)
    r = cmd.run("/alr-tag add phase:ACME-26-C-1202:T8", ctx)
    assert r.changed and r.refused is None and "warning" not in r.text


@pytest.mark.parametrize("spelled", SPELLINGS)
def test_a_child_session_stays_managed(env, tmp_path, spelled):
    parent = make(env, tmp_path, "state", spelled)
    child = cmd.Context(harness="claude-code", session_id=S[:-1] + "e", env=env, cwd=str(tmp_path))
    assert cmd.inherit(parent, child) is True
    assert saved(child)["profile"] == "managed"
    assert cmd.run("/alr-ctl stop x", child).refused == "stop_refused_managed"


# ------------------------------------------------------------ no spelling slips through

@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_user_config_profile_is_refused_as_unknown(env, tmp_path, name):
    ctx = make(env, tmp_path, "config", HOSTILE[name])
    with pytest.raises(cf.ConfigError, match="profile from user must be one of"):
        cf.load_config(tmp_path, env)
    for line in ("/alr-ctl stop now", "/alr-ctl config task_class batch", "/alr-ctl status",
                 "/alr-tag add team:alpha"):
        result = cmd.run(line, ctx)
        assert result.refused == "config_error", (line, result.text)
        assert result.records == [] and not result.changed
    assert not ctx.store().state_path.exists()


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_saved_profile_is_refused_never_personal(env, tmp_path, name):
    ctx = make(env, tmp_path, "state", HOSTILE[name])
    with pytest.raises(ValueError, match="saved profile is not usable"):
        ctx.store().load("personal")
    for line in ("/alr-ctl stop now", "/alr-ctl config task_class batch"):
        result = cmd.run(line, ctx)
        assert result.refused == "config_error" and not result.changed
    assert saved(ctx)["emitting"] is True and saved(ctx)["overrides"] == {}


@pytest.mark.parametrize("config_text", ["", 'profile = "managed"\n'])
@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_the_unusable_saved_profile_refusal_names_the_remedy(env, tmp_path, name, config_text):
    ctx = make(env, tmp_path, "state", HOSTILE[name], config_text)
    path = str(ctx.store().state_path)
    for line in ("/alr-ctl status", "/alr-ctl stop now", "/alr-tag add team:alpha"):
        result = cmd.run(line, ctx)
        assert result.refused == "config_error"
        assert path in result.text
        assert "remove this file to start the session's saved state over" in result.text
        rest = result.text.replace(path, "")
        assert OLD not in rest and "Managed" not in rest and "MANAGED" not in rest
        if HOSTILE[name]:
            assert HOSTILE[name] not in rest and display.clean(HOSTILE[name]) not in rest


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_saved_profile_is_refused_under_a_managed_config_too(env, tmp_path, name):
    ctx = make(env, tmp_path, "state", HOSTILE[name], 'profile = "managed"\n')
    assert cmd.run("/alr-ctl stop now", ctx).refused == "config_error"


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_lower_layer_attempt_changes_nothing(env, tmp_path, name):
    user_config(env, 'profile = "managed"\n')
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".alr").mkdir()
    (repo / ".alr" / "config.toml").write_text(
        f"profile = {toml_string(HOSTILE[name])}\n", encoding="utf-8")
    e = dict(env, ALR_PROFILE=HOSTILE[name])
    ctx = cmd.Context(harness="claude-code", session_id=S, env=e, cwd=str(repo),
                      flags={"profile": HOSTILE[name]})
    cfg = cf.load_config(repo, e, {"profile": HOSTILE[name]})
    assert (cfg.profile, cfg.sources["profile"]) == ("managed", "user")
    assert {r[2] for r in cfg.refused} <= {"project", "env", "flag"}
    assert {r[0] for r in cfg.refused} == {"profile"}
    assert cmd.run("/alr-ctl stop now", ctx).refused == "stop_refused_managed"
    shown = cmd.run("/alr-ctl config", ctx).text
    assert all(ch == "\n" or ch.isprintable() for ch in shown)
    assert len(shown) < 2000


def test_a_profile_of_the_wrong_type_is_refused(env, tmp_path):
    for text in ("profile = 1\n", "profile = true\n", 'profile = ["managed"]\n'):
        user_config(env, text)
        with pytest.raises(cf.ConfigError):
            cf.load_config(tmp_path, env)


# ------------------------------------------- a refused attempt, as a reply lists it

FIXED = "  profile = " + f" from project: refused ({cf.REPO_MAY_NOT})"
LONG = "x" * 5000
WIDE = ", ".join(f'"item{i}"' for i in range(400))
PROJECT_ATTEMPTS = {
    "long string": f'profile = "{LONG}"\n',
    "array of many": f"profile = [{WIDE}]\n",
    "array of one long string": f'profile = ["{LONG}"]\n',
    "table": "[profile]\n" + "".join(f'k{i} = "{"v" * 40}"\n' for i in range(100)),
    "number": "profile = 12345\n",
    "hostile array": "profile = [" + json.dumps(OLD + chr(0x1B) + "[2J" + chr(0x202E))
                     + ", " + json.dumps(chr(0x85) + "y" * 3000) + "]\n",
}


def _project_attempt(env, tmp_path, text):
    user_config(env, 'profile = "managed"\n')
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".alr").mkdir()
    (repo / ".alr" / "config.toml").write_text(text, encoding="utf-8")
    return cmd.Context(harness="claude-code", session_id=S, env=env, cwd=str(repo))


@pytest.mark.parametrize("name", sorted(PROJECT_ATTEMPTS))
@pytest.mark.parametrize("line", ["/alr-ctl config", "/alr-ctl config profile"])
def test_a_refused_attempt_of_any_type_is_capped_in_the_reply(env, tmp_path_factory, name,
                                                              line):
    # The clone sits in a directory of a neutral name: the journal names the
    # project file's whole path, and this test's own name holds the word the
    # count below looks for.
    ctx = _project_attempt(env, tmp_path_factory.mktemp("clone"), PROJECT_ATTEMPTS[name])
    result = cmd.run(line, ctx)
    rows = [r for r in result.text.splitlines() if r.endswith(f"refused ({cf.REPO_MAY_NOT})")]
    assert len(rows) == 1
    assert len(rows[0]) <= len(FIXED) + cf.ATTEMPT_MAX_CHARS
    assert all(ch.isprintable() for ch in rows[0])
    kept = [r for r in result.journal.splitlines() if "refused" in r]
    assert len(kept) == 1 and len(kept[0]) <= len(FIXED) + cf.ATTEMPT_MAX_CHARS
    assert cmd.run("/alr-ctl stop now", ctx).refused == "stop_refused_managed"


@pytest.mark.parametrize("value", [
    "x" * 5000, ["a" * 10] * 500, {f"k{i}": "v" * 30 for i in range(200)}, 10 ** 70,
    3.5, True, None, [], {}, "", OLD, "managed", ["a", 1, {"b": [None, 2.5]}],
    b"raw" + bytes([0xFF, 0x1B]), datetime.date(2026, 1, 2),
    OLD + chr(0x1B) + "[31m", chr(0) + chr(0x7F) + chr(0x9B) + chr(0x85),
    chr(0x202E) + chr(0x2066) + chr(0x200B) + chr(0xFEFF), chr(0x2028) + chr(0x2029),
    chr(0xDC80) + chr(0xD800), chr(0xDCFF) * 300, [chr(0x1B) * 100, {"k": chr(0xDC80)}],
])
def test_attempt_text_is_one_clean_line_of_at_most_the_cap(value):
    text = cf.attempt_text(value)
    assert 0 < len(text) <= cf.ATTEMPT_MAX_CHARS
    assert text == display.clean(text)
    assert all(ch.isprintable() for ch in text)
    text.encode("utf-8")        # no lone surrogate survives to break a writer
    if len(repr(value)) > cf.ATTEMPT_MAX_CHARS:
        assert text.endswith(cf.ATTEMPT_CUT)
    else:
        assert text == repr(value)


def test_a_huge_integer_is_named_by_its_size():
    assert cf.attempt_text(10 ** 20000) == f"<int of {(10 ** 20000).bit_length()} bits>"


def _deep_list():
    deep: list = []
    for _ in range(100000):
        deep = [deep]
    return deep


def _deep_dict():
    deep: dict = {}
    for _ in range(100000):
        deep = {"k": deep}
    return deep


BIG = {
    "deep list": (_deep_list, "[" * 8 + "[...]" + "]" * 8),
    "deep dict": (_deep_dict, "{'k': " * 8 + "{...}" + "}" * 8),
    "10 MB string": (lambda: "x" * 10_000_000, "'" + "x" * 60 + cf.ATTEMPT_CUT),
}


def _on_a_small_stack(value):
    """``attempt_text(value)`` on a thread with a 256 KiB stack: its result, or
    what it raised."""
    got: dict = {}

    def work():
        try:
            got["text"] = cf.attempt_text(value)
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            got["error"] = repr(exc)[:200]

    old = threading.stack_size(256 * 1024)
    try:
        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(old)
    return got


@pytest.mark.parametrize("name", sorted(BIG))
def test_a_big_attempt_renders_the_same_on_any_stack(name):
    build, expected = BIG[name]
    value = build()
    main = cf.attempt_text(value)
    small = _on_a_small_stack(value)
    assert "error" not in small, small.get("error")
    assert small["text"] == main == expected
    assert len(main) <= cf.ATTEMPT_MAX_CHARS
    assert main == display.clean(main) and main.isprintable()
