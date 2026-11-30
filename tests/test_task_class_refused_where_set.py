"""A task_class the record schema rejects is refused where it is set (the
config files, ALR_TASK_CLASS, ``/alr-ctl config task_class``): the value is
never taken, never quoted back raw, and the value in force does not change.
At load time only that key is refused: the record file, billing's provider
and credential and the viewer's required_tags keep their configured values,
and the attempt is listed in ``Config.refused``."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest

from alr_emit import billing, display, paths, sink
from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit.viewer import cli as viewer_cli

S = "5e551011-0000-4000-8000-0000000000c7"
NL = chr(0x0A)
RLO, LRI, PDI = chr(0x202E), chr(0x2066), chr(0x2069)
ZWSP, SHY = chr(0x200B), chr(0x00AD)
BEL, ESC, NEL = chr(0x07), chr(0x1B), chr(0x85)
LSEP = chr(0x2028)
ARABIC_ONE_TWO = chr(0x0661) + chr(0x0662)

# Every one of these fails the schema's task_class pattern.
HOSTILE = [
    "batch" + NL,               # a final newline (``$`` under ``match`` lets it through)
    "batch" + NL + NL,
    "ba" + RLO + "tch",         # a bidi override
    "ba" + LRI + "tch" + PDI,   # a bidi isolate pair
    "ba" + ZWSP + "tch",        # a zero-width space (Cf)
    "ba" + SHY + "tch",         # a soft hyphen (Cf)
    "ba" + BEL + "tch",         # BEL (Cc)
    "ba" + ESC + "[2Jtch",      # an escape sequence (Cc)
    "ba" + NEL + "tch",         # NEL (Cc)
    "batch" + LSEP,             # a line separator
    ARABIC_ONE_TWO,             # non-ASCII digits
    "Batch",
    "",
    "-batch",
    "b" * 65,
]
# What a command line can carry: the reply path strips the value's outer
# whitespace, so these keep their hostile character inside the value.
COMMAND_HOSTILE = [v for v in HOSTILE if v.strip() == v and v and " " not in v]
GOOD = ["batch", "interactive", "aux:x-1.2", "a", "b" * 64]


def _hidden(text: str) -> list[str]:
    return [ch for ch in text if unicodedata.category(ch) in display.HIDDEN]


def _no_trace_of(value: str, text: str) -> None:
    assert _hidden(text) == []
    if len(value.strip()) > 1:
        assert value not in text


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "ALR_EMIT_HOME": str(tmp_path / "emit")}


def _user_config(env, text: str) -> Path:
    path = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Every project file these tests write is meant to apply (alr trust is tested apart).
    trusted = "" if "repo_settings" in text else 'repo_settings = "trusted"\n'
    path.write_text(trusted + text, encoding="utf-8")
    return path


def _toml_string(value: str) -> str:
    """``value`` as a TOML basic string this interpreter's reader decodes back
    to it: ``tomllib`` takes ``\\uXXXX`` escapes (and refuses a raw control
    character), the stdlib-free reader takes ``\\n``, ``\\"`` and ``\\\\``."""
    out = []
    for ch in value:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == NL:
            out.append("\\n")
        elif cf._tomllib is not None and (unicodedata.category(ch) in display.HIDDEN
                                          or not ch.isprintable()):
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _carried_by_a_file(tmp_path: Path, value: str) -> bool:
    """Whether a config file can carry ``value`` at all on this reader (the
    stdlib-free reader splits lines on NEL and the line separators)."""
    probe = tmp_path / "probe.toml"
    probe.write_text(f"task_class = {_toml_string(value)}" + NL, encoding="utf-8")
    try:
        return cf.load_toml(probe) == {"task_class": value}
    except cf.ConfigError:
        return False


def test_the_schema_check_rejects_every_hostile_value_and_takes_every_good_one():
    for value in HOSTILE:
        assert not cf.is_task_class(value), repr(value)
    for value in GOOD:
        assert cf.is_task_class(value), value


@pytest.mark.parametrize("value", HOSTILE)
def test_a_session_value_is_refused(value):
    with pytest.raises(cf.ConfigError) as caught:
        cf.parse_session_value("task_class", value)
    assert str(caught.value).count(NL) == 0
    _no_trace_of(value, str(caught.value))


@pytest.mark.parametrize("value", GOOD)
def test_a_good_session_value_is_taken(value):
    assert cf.parse_session_value("task_class", value) == value


def test_a_good_config_file_value_is_still_taken(env, tmp_path):
    _user_config(env, 'task_class = "aux:x-1.2"' + NL)
    c = cf.load_config(tmp_path, env)
    assert (c.values["task_class"], c.sources["task_class"]) == ("aux:x-1.2", "user")
    assert c.refused == []


def _project(tmp_path: Path, text: str) -> Path:
    """A project directory (its own ``.git``) whose ``.alr/config.toml`` is ``text``."""
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True, exist_ok=True)
    (proj / ".alr").mkdir(exist_ok=True)
    (proj / ".alr" / "config.toml").write_text(text, encoding="utf-8")
    return proj


# Where the hostile value is set, and the task_class (and its source) that must
# stay in force: the lower layer's value, or the default.
WHERE = ["user", "project", "env"]
IN_FORCE = {"user": ("interactive", "default"), "project": ("batch", "user"),
            "env": ("batch", "user")}


def _hostile_load(env, tmp_path, where: str, value: str):
    """The user config sets log_dir, provider, a credential, required_tags
    and (unless it is the hostile layer) task_class "batch"; the hostile value
    is set in ``where``. Returns (env, cwd, configured record file)."""
    if where == "env" and value == "":
        pytest.skip("an empty ALR_TASK_CLASS is unset")
    if where != "env" and not _carried_by_a_file(tmp_path, value):
        pytest.skip("no config file can carry this value on this TOML reader")
    logs = tmp_path / "configured-logs"
    user_task = _toml_string(value) if where == "user" else '"batch"'
    _user_config(env, NL.join([
        f"log_dir = {_toml_string(str(logs))}",
        f"task_class = {user_task}",
        'provider = "acme"',
        'credential_label = "team-a"',
        'credential_kind = "workspace"',
        'required_tags = ["project"]',
    ]) + NL)
    proj = _project(tmp_path, (f"task_class = {_toml_string(value)}" + NL)
                    if where == "project" else "")
    run_env = dict(env, ALR_TASK_CLASS=value) if where == "env" else dict(env)
    return run_env, proj, logs / "records.jsonl"


@pytest.mark.parametrize("where", WHERE)
@pytest.mark.parametrize("value", HOSTILE)
def test_a_load_time_value_is_refused_that_key_only(env, tmp_path, where, value):
    run_env, proj, _records = _hostile_load(env, tmp_path, where, value)
    c = cf.load_config(proj, run_env)
    assert (c.values["task_class"], c.sources["task_class"]) == IN_FORCE[where]
    assert [(k, v, src) for k, v, src in c.refused if k == "task_class"] == [
        ("task_class", value, where)]
    assert (c.values["provider"], c.values["credential_label"],
            c.values["credential_kind"]) == ("acme", "team-a", "workspace")
    assert c.values["required_tags"] == ["project"]
    assert c.values["log_dir"] == str(tmp_path / "configured-logs")


@pytest.mark.parametrize("where", WHERE)
@pytest.mark.parametrize("value", HOSTILE)
def test_records_billing_and_the_viewer_keep_the_configured_values(
        env, tmp_path, monkeypatch, capsys, where, value):
    run_env, proj, records = _hostile_load(env, tmp_path, where, value)
    for name in ("ALR_EMIT_SINK", "ALR_TASK_CLASS"):
        monkeypatch.delenv(name, raising=False)
    for name, val in run_env.items():
        monkeypatch.setenv(name, val)
    monkeypatch.chdir(proj)
    # (a) the record file is the configured one, and a record lands there
    assert sink.resolve_sink_path(cwd=proj) == records
    s = sink.JsonlSink()
    assert s.path == records
    s({"probe": 1})
    assert records.read_text(encoding="utf-8") == '{"probe":1}' + NL
    assert not paths.default_records_path().exists()
    # (b) billing keeps its configured provider and credential
    out = billing.resolve(None, cwd=proj, env=run_env)
    assert out["provider"] == "acme"
    assert out["credential"]["label"] == "team-a"
    assert out["credential"]["kind"] == "workspace"
    # (c) the viewer still checks required_tags
    assert viewer_cli._required_tags() == ["project"]
    err = capsys.readouterr().err
    assert "config unreadable" not in err
    # the operator's note: one cleaned line, naming where, never the value
    notes = [line for line in err.splitlines() if "task_class from" in line]
    assert len(set(notes)) == 1
    assert f"task_class from {where} refused" in notes[0]
    _no_trace_of(value, notes[0])


@pytest.mark.parametrize("value", HOSTILE)
def test_the_config_listing_shows_the_refused_attempt_cleaned(env, tmp_path, value):
    run_env, proj, _records = _hostile_load(env, tmp_path, "project", value)
    c = cmd.Context(harness="grok-cli", session_id=S, env=run_env, cwd=str(proj),
                    who="tester")
    for text in (cmd.run("/alr-ctl config", c).text,
                 cmd.run("/alr-ctl config task_class", c).text):
        assert "task_class = 'batch'  (user)" in text
        lines = [line for line in text.splitlines()
                 if "refused" in line and "project config" not in line]
        assert len(lines) == 1
        assert lines[0].startswith("  task_class = ")
        assert lines[0].endswith("from project: refused (not the record schema's "
                                 "task_class pattern)")
        assert _hidden(text.replace(NL, "")) == []


@pytest.fixture
def ctx(env, tmp_path):
    return cmd.Context(harness="grok-cli", session_id=S, env=env, cwd=str(tmp_path),
                       who="tester")


def _overrides(ctx) -> dict:
    state = json.loads(ctx.store().state_path.read_text(encoding="utf-8"))
    return state.get("overrides", {})


@pytest.mark.parametrize("value", COMMAND_HOSTILE)
def test_the_command_refuses_and_the_value_in_force_stays(ctx, value):
    assert cmd.run("/alr-ctl config task_class batch", ctx).changed
    before = _overrides(ctx)
    assert before == {"task_class": "batch"}
    r = cmd.run(f"/alr-ctl config task_class {value}", ctx)
    assert r.refused == "bad_value" and r.records == [] and not r.changed
    assert r.text.count(NL) == 0 and "nothing changed" in r.text
    _no_trace_of(value, r.text)
    assert _overrides(ctx) == before
    shown = cmd.run("/alr-ctl config task_class", ctx).text
    assert "task_class = 'batch'  (session)" in shown


def test_a_good_command_value_is_still_taken(ctx):
    r = cmd.run("/alr-ctl config task_class aux:x-1.2", ctx)
    assert r.changed and r.records
    assert r.records[0]["to"]["task_class"] == "aux:x-1.2"
    assert _overrides(ctx) == {"task_class": "aux:x-1.2"}
