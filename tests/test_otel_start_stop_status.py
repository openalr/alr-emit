"""``alr otel start|stop|status``: the sink in the background and Claude Code's
telemetry settings for it in the user settings file. Every path a test uses is
under its own tmp dir: no real home, state directory or managed-settings file."""

from __future__ import annotations

import argparse
import json
import os
import socket
import stat
import sys
from pathlib import Path

import pytest

from alr_emit import otel
from alr_emit.viewer import cli

LB = socket.inet_ntoa(b"\x7f\x00\x00\x01")
POSIX = os.name == "posix"
KEYS = ("CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER",
        "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT")
TOKEN = "T" * 32           # a synthetic token, the shape alr makes


def _ctl():
    from alr_emit import otel_ctl
    return otel_ctl


def _under(path: Path, root: Path) -> Path:
    """Every path a test touches is under its own tmp dir."""
    assert Path(os.path.abspath(path)).is_relative_to(root), path
    return path


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A tmp home: HOME, the state directory and Claude Code's settings all under tmp_path."""
    for name in ("ALR_EMIT_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR", *KEYS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


def _env(home: Path) -> dict[str, str]:
    """The environment alr otel is given: the state directory and the record file
    under the tmp home (so a sink it starts is under the test home guard too)."""
    return {"HOME": str(home), "USERPROFILE": str(home), "PATH": os.environ.get("PATH", ""),
            "ALR_EMIT_HOME": str(home / "emit"), "ALR_EMIT_SINK": str(home / "records.jsonl")}


def _dump(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------
# the command
# --------------------------------------------------------------------------

@pytest.mark.parametrize("verb", ["start", "stop", "status"])
def test_the_parser_has_otel_start_stop_and_status(verb, tmp_path):
    args = cli.build_parser().parse_args(["otel", verb, "--home", str(tmp_path)])
    assert args.command == "otel" and args.otel_command == verb
    assert args.func is cli.cmd_otel and args.home == str(tmp_path)
    assert (getattr(args, "port", None) == 4318) == (verb == "start")


def test_start_takes_the_sinks_port_and_the_old_commands_stay():
    assert cli.build_parser().parse_args(["otel", "start", "--port", "4999"]).port == 4999
    sink = cli.build_parser().parse_args(["otel-sink", "--port", "4999"])
    assert sink.func is cli.cmd_otel_sink and sink.port == 4999 and sink.host == "localhost"
    assert cli.build_parser().parse_args(["otel-env"]).func is cli.cmd_otel_env
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["otel"])         # a subcommand is required


# --------------------------------------------------------------------------
# the user settings file
# --------------------------------------------------------------------------

def test_the_settings_file_is_the_home_one_unless_claude_config_dir_moves_it(home, tmp_path):
    ctl = _ctl()
    assert ctl.settings_path(_env(home), home) == home / ".claude" / "settings.json"
    moved = {**_env(home), "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    assert _under(ctl.settings_path(moved, home), tmp_path) == tmp_path / "cfg" / "settings.json"


def test_the_endpoint_is_the_absolute_loopback_address_with_the_token():
    want = _ctl().wanted(4999, TOKEN)
    assert tuple(want) == KEYS
    assert want == {KEYS[0]: "1", KEYS[1]: "otlp", KEYS[2]: "http/json",
                    KEYS[3]: f"http://{LB}:4999/{TOKEN}/v1/logs"}


def test_an_absent_file_is_made_0600_with_the_four_keys_only(home):
    ctl = _ctl()
    path = _under(home / ".claude" / "settings.json", home)
    mine, changed, replaced = ctl.set_settings(path, ctl.wanted(4318, TOKEN), {})
    assert changed == list(KEYS) and replaced == [] and mine == ctl.wanted(4318, TOKEN)
    assert path.read_text(encoding="utf-8") == _dump({"env": ctl.wanted(4318, TOKEN)})
    if POSIX:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("before", [
    {},
    {"model": "opus", "env": {"FOO": "bar"}, "hooks": {"Stop": [{"hooks": []}]}, "z": [1, 2]},
    {"env": {"FOO": "bar", "OTEL_LOGS_EXPORTER": "none"}, "permissions": {"allow": ["x"]}},
])
def test_the_four_keys_are_merged_and_everything_else_is_kept_byte_for_byte(home, before):
    ctl = _ctl()
    path = home / "settings.json"
    path.write_text(_dump(before), encoding="utf-8")
    if POSIX:
        os.chmod(path, 0o640)
    want = ctl.wanted(4318, TOKEN)
    _, changed, replaced = ctl.set_settings(path, want, {})
    expected = dict(before)
    expected["env"] = {**before.get("env", {}), **want}
    assert path.read_text(encoding="utf-8") == _dump(expected)
    assert list(json.loads(path.read_text(encoding="utf-8"))) == list(expected)   # order kept
    assert changed == list(KEYS)
    assert replaced == (["OTEL_LOGS_EXPORTER"] if "OTEL_LOGS_EXPORTER" in before.get("env", {})
                        else [])
    if POSIX:
        assert stat.S_IMODE(path.stat().st_mode) == 0o640              # the mode is kept


@pytest.mark.parametrize("text", [
    "{not json", "[]", '"a string"', '{"env": []}', '{"env": "x"}',
    '{"a": 1, "a": 2}', '{"env": {"K": "1", "K": "2"}}', "[" * 100000,
])
def test_a_file_alr_cannot_read_as_one_object_is_refused_and_left_as_it_is(home, text):
    ctl = _ctl()
    path = home / "settings.json"
    path.write_text(text, encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(otel.SettingsRefused) as refused:
        ctl.set_settings(path, ctl.wanted(4318, TOKEN), {})
    assert path.read_bytes() == before
    assert str(path) in str(refused.value) and "left as it is" in str(refused.value)
    assert "\n" not in str(refused.value) and TOKEN not in str(refused.value)


def test_a_file_that_is_not_utf8_is_refused_and_left_as_it_is(home):
    ctl = _ctl()
    path = home / "settings.json"
    path.write_bytes(b'{"env": {"K": "\xff"}}')
    with pytest.raises(otel.SettingsRefused, match="not UTF-8"):
        ctl.set_settings(path, ctl.wanted(4318, TOKEN), {})
    assert path.read_bytes() == b'{"env": {"K": "\xff"}}'


def test_a_bom_and_crlf_file_is_read(home):
    ctl = _ctl()
    path = home / "settings.json"
    path.write_bytes(b"\xef\xbb\xbf{\r\n  \"model\": \"opus\"\r\n}\r\n")
    ctl.set_settings(path, ctl.wanted(4318, TOKEN), {})
    assert path.read_text(encoding="utf-8") == _dump({"model": "opus",
                                                      "env": ctl.wanted(4318, TOKEN)})


@pytest.mark.skipif(not POSIX, reason="symbolic links and owners: POSIX")
@pytest.mark.parametrize("dangling", [False, True])
def test_a_link_at_the_settings_path_is_refused_and_nothing_is_written(home, dangling):
    ctl = _ctl()
    real = home / "real.json"
    if not dangling:
        real.write_text("{}\n", encoding="utf-8")
    path = home / "settings.json"
    path.symlink_to(real)
    with pytest.raises(otel.SettingsRefused, match="symbolic link"):
        ctl.set_settings(path, ctl.wanted(4318, TOKEN), {})
    assert path.is_symlink()
    assert real.exists() is not dangling and (dangling or real.read_text() == "{}\n")


@pytest.mark.skipif(not POSIX, reason="non-regular files: POSIX")
def test_a_directory_or_fifo_at_the_settings_path_is_refused(home):
    ctl = _ctl()
    (home / "dir.json").mkdir()
    os.mkfifo(home / "fifo.json")
    for name in ("dir.json", "fifo.json"):
        with pytest.raises(otel.SettingsRefused, match="not a regular file"):
            ctl.set_settings(home / name, ctl.wanted(4318, TOKEN), {})


def test_nothing_is_written_when_the_four_keys_already_hold_alrs_values(home):
    ctl = _ctl()
    path = home / "settings.json"
    want = ctl.wanted(4318, TOKEN)
    path.write_text('{"env": ' + json.dumps(want) + "}", encoding="utf-8")   # not the kit's form
    os.utime(path, (1_000_000_000, 1_000_000_000))
    before = path.read_bytes()
    mine, changed, _ = ctl.set_settings(path, want, {})
    assert changed == [] and mine == {}             # the user's own equal values stay the user's
    assert path.read_bytes() == before and path.stat().st_mtime == 1_000_000_000


# --------------------------------------------------------------------------
# the ownership record
# --------------------------------------------------------------------------

def _record(env) -> dict:
    return json.loads(_ctl().owned_path(env).read_text(encoding="utf-8"))


EMPTY = {"version": 2, "homes": {}}         # the record once every home is detached


def _entry(owned, prior=None, created=False) -> dict:
    return {"owned": dict(owned), "prior": dict(prior or {}), "created": created}


def test_claim_records_what_alr_wrote_0600_and_release_removes_it(home):
    ctl, env = _ctl(), _env(home)
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(_dump({"model": "opus", "env": {"FOO": "bar"}}), encoding="utf-8")
    want = ctl.wanted(4318, TOKEN)
    assert ctl.claim_settings(env, path, want) == (list(KEYS), [])
    assert _under(ctl.owned_path(env), home) == (
        home / "emit" / "state" / "otel" / "settings-owned.json")
    assert _record(env) == {"version": 2, "homes": {str(path): _entry(want)}}
    if POSIX:
        assert stat.S_IMODE(ctl.owned_path(env).stat().st_mode) == 0o600
    assert ctl.claim_settings(env, path, want) == ([], [])          # again: nothing changes
    assert ctl.release_settings(env, path) == (list(KEYS), [])
    assert path.read_text(encoding="utf-8") == _dump({"model": "opus", "env": {"FOO": "bar"}})
    assert _record(env) == EMPTY


def test_a_key_the_user_changed_is_left_and_named(home):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    value = json.loads(path.read_text(encoding="utf-8"))
    value["env"]["OTEL_LOGS_EXPORTER"] = "console"
    path.write_text(_dump(value), encoding="utf-8")
    assert ctl.release_settings(env, path) == ([k for k in KEYS if k != "OTEL_LOGS_EXPORTER"],
                                               ["OTEL_LOGS_EXPORTER"])
    assert json.loads(path.read_text(encoding="utf-8")) == {"env": {"OTEL_LOGS_EXPORTER": "console"}}


def test_a_key_the_user_already_had_with_alrs_value_is_not_alrs_and_stays(home):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    want = ctl.wanted(4318, TOKEN)
    path.write_text(_dump({"env": {"OTEL_LOGS_EXPORTER": "otlp", "FOO": "1"}}), encoding="utf-8")
    changed, _ = ctl.claim_settings(env, path, want)
    assert "OTEL_LOGS_EXPORTER" not in changed
    assert "OTEL_LOGS_EXPORTER" not in _record(env)["homes"][str(path)]["owned"]
    assert ctl.release_settings(env, path) == ([k for k in KEYS if k != "OTEL_LOGS_EXPORTER"], [])
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "env": {"OTEL_LOGS_EXPORTER": "otlp", "FOO": "1"}}


def test_a_users_prior_value_is_recorded_and_put_back_byte_for_byte(home):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    want = ctl.wanted(4318, TOKEN)
    before = _dump({"model": "opus", "env": {"OTEL_LOGS_EXPORTER": "console", "FOO": "1",
                                             "CLAUDE_CODE_ENABLE_TELEMETRY": 0}})
    path.write_text(before, encoding="utf-8")
    assert ctl.claim_settings(env, path, want) == (list(KEYS), [KEYS[0], KEYS[1]])
    prior = {"OTEL_LOGS_EXPORTER": "console", "CLAUDE_CODE_ENABLE_TELEMETRY": 0}
    assert _record(env) == {"version": 2, "homes": {str(path): _entry(want, prior)}}
    assert ctl.claim_settings(env, path, want) == ([], [])          # again: the prior value stays
    assert _record(env)["homes"][str(path)]["prior"] == prior
    assert ctl.restore_settings(env, path) == ([KEYS[2], KEYS[3]], [], [KEYS[0], KEYS[1]])
    assert path.read_text(encoding="utf-8") == before
    assert _record(env) == EMPTY


def test_env_is_dropped_only_when_alrs_removal_empties_it(home):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    path.write_text(_dump({"a": 1}), encoding="utf-8")
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    ctl.release_settings(env, path)
    assert path.read_text(encoding="utf-8") == _dump({"a": 1})
    path.write_text(_dump({"a": 1, "env": {}}), encoding="utf-8")   # the user's own empty env
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    ctl.release_settings(env, path)
    assert "env" not in json.loads(path.read_text(encoding="utf-8"))   # alr emptied it


def test_release_with_nothing_to_remove_does_not_rewrite_the_file(home):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    path.write_text('{"env": {"FOO": "1"}}', encoding="utf-8")
    os.utime(path, (1_000_000_000, 1_000_000_000))
    assert ctl.release_settings(env, path) == ([], [])
    assert path.read_text(encoding="utf-8") == '{"env": {"FOO": "1"}}'
    assert path.stat().st_mtime == 1_000_000_000


@pytest.mark.parametrize("text", ["{not json", "[]", '{"p": {"OTHER_KEY": "x"}}', '{"p": {"K": 1}}',
                                  '{"prior": {"p": {"OTHER_KEY": "x"}}}', '{"prior": []}',
                                  '{"created": {"p": 1}}', '{"created": [1]}',
                                  # version 2 shapes alr does not write
                                  '{"version": 3, "homes": {}}', '{"version": 2}',
                                  '{"version": 2, "homes": []}',
                                  '{"version": 2, "homes": {}, "extra": 1}',
                                  '{"version": 2, "homes": {"p": {"owned": {}}}}',
                                  '{"version": 2, "homes": {"p": {"owned": {"K": "x"}, '
                                  '"prior": {}, "created": false}}}',
                                  '{"version": 2, "homes": {"p": {"owned": {}, "prior": {}, '
                                  '"created": 1}}}'])
def test_an_unreadable_record_claims_nothing_and_removes_nothing(home, text):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    before = path.read_bytes()
    ctl.owned_path(env).write_text(text, encoding="utf-8")
    with pytest.raises(otel.SettingsRefused, match="cannot be read"):
        ctl.release_settings(env, path)
    assert path.read_bytes() == before


# --------------------------------------------------------------------------
# the sink process (a REAL detached sink on a free loopback port)
# --------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind((LB, 0))
        return s.getsockname()[1]


def _kill_started(env) -> None:
    """Stop whatever sink a test started (by its locked pid file) and remove the file."""
    import signal
    import time

    path = otel.pid_path(env)
    state, info = otel.pid_file_state(path)
    if state == "alive" and info:
        os.kill(info["pid"], signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and otel.pid_file_state(path)[0] == "alive":
            time.sleep(0.05)
        if otel.pid_file_state(path)[0] == "alive":
            os.kill(info["pid"], signal.SIGKILL)
    if path.exists():
        path.unlink()


@pytest.fixture
def sink(home):
    """A tmp home whose state directory and settings are under tmp, and a free port;
    every sink the test starts is stopped afterwards."""
    env = _env(home)
    _under(otel.pid_path(env), home)
    try:
        yield env, _free_port()
    finally:
        _kill_started(env)


posix_only = pytest.mark.skipif(not POSIX, reason="alr otel start and stop: Linux and macOS")


def _start(env, home, port):
    import io

    out = io.StringIO()
    assert _ctl().start(env=env, home=home, out=out, port=port) == 0
    return out.getvalue()


@posix_only
def test_start_runs_a_detached_sink_that_holds_its_pid_file_and_answers(sink, home):
    env, port = sink
    said = _start(env, home, port)
    state, info = otel.pid_file_state(otel.pid_path(env))
    assert state == "alive" and info["port"] == port and info["pid"] != os.getpid()
    assert f"started the sink at http://{LB}:{port}/<token>/v1/logs (pid {info['pid']}" in said
    assert os.getsid(info["pid"]) == info["pid"]                # its own session
    token = otel.sink_token(env, create=False)
    from alr_emit import otel_probe
    assert "otel-sink: /v1/logs answers" in otel_probe.probe(otel.endpoint(LB, port, token))
    assert stat.S_IMODE(otel.log_path(env).stat().st_mode) == 0o600
    assert stat.S_IMODE(otel.pid_path(env).stat().st_mode) == 0o600
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["env"]["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] == otel.endpoint(LB, port, token)
    assert "restart claude" in said and token not in said
    assert token not in otel.log_path(env).read_text(encoding="utf-8")


@posix_only
def test_a_second_start_does_not_start_a_second_sink(sink, home):
    env, port = sink
    _start(env, home, port)
    first = otel.pid_file_state(otel.pid_path(env))[1]["pid"]
    said = _start(env, home, port)
    assert f"already running at http://{LB}:{port}/<token>/v1/logs (pid {first})" in said
    assert otel.pid_file_state(otel.pid_path(env))[1]["pid"] == first
    assert "already holds the four settings" in said


@posix_only
def test_a_stale_pid_file_is_replaced(sink, home):
    env, port = sink
    otel.sink_token(env)
    path = otel.pid_path(env)
    path.write_text(json.dumps({"pid": 999999, "port": port}), encoding="utf-8")
    assert otel.pid_file_state(path) == ("stale", None)
    _start(env, home, port)
    state, info = otel.pid_file_state(path)
    assert state == "alive" and info["pid"] != 999999


@posix_only
def test_a_port_something_else_holds_is_refused_and_nothing_changes(sink, home):
    env, port = sink
    with socket.socket() as stranger:
        stranger.bind((LB, port))
        stranger.listen(1)
        with pytest.raises(otel.SettingsRefused, match=f"port {port} .* in use"):
            _start(env, home, port)
    assert not (home / ".claude" / "settings.json").exists()
    assert otel.pid_file_state(otel.pid_path(env)) == ("none", None)


@posix_only
def test_a_pid_file_another_sink_holds_refuses_a_second_holder(home):
    path = home / "sink.pid"
    held = otel.hold_pid_file(path, 4318)
    try:
        assert otel.pid_file_state(path) == ("alive", {"pid": os.getpid(), "port": 4318})
        with pytest.raises(otel.SinkAlreadyRunning):
            otel.hold_pid_file(path, 4318)
        assert otel.remove_stale_pid_file(path) is False and path.exists()
    finally:
        otel.release_pid_file(path, held)
    assert not path.exists()


@posix_only
def test_a_link_or_fifo_at_the_pid_file_is_refused(home):
    link = home / "link.pid"
    link.symlink_to(home / "elsewhere")
    fifo = home / "fifo.pid"
    os.mkfifo(fifo)
    for path in (link, fifo):
        with pytest.raises(otel.SettingsRefused):
            otel.pid_file_state(path)


def test_plain_otel_sink_makes_no_pid_file_and_its_help_hides_the_flag(home, monkeypatch, capsys):
    class Server:
        server_address = (LB, 4318)

        def serve_forever(self):
            return None

        def server_close(self):
            return None

    monkeypatch.setattr(otel, "make_server", lambda *a, **k: Server())
    assert cli.main(["otel-sink"]) == 0
    assert not otel.pid_path().exists()
    with pytest.raises(SystemExit):
        cli.main(["otel-sink", "--help"])
    assert "pid" not in capsys.readouterr().out


# --------------------------------------------------------------------------
# stop
# --------------------------------------------------------------------------

def _stop(env, home):
    import io

    out = io.StringIO()
    assert _ctl().stop(env=env, home=home, out=out) == 0
    return out.getvalue()


@posix_only
def test_stop_ends_a_live_sink_and_removes_alrs_keys(sink, home):
    env, port = sink
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(_dump({"model": "opus"}), encoding="utf-8")
    _start(env, home, port)
    pid = otel.pid_file_state(otel.pid_path(env))[1]["pid"]
    said = _stop(env, home)
    assert f"stopped the sink (pid {pid})" in said
    assert f"removed {', '.join(KEYS)} from {settings}" in said
    assert "restart claude" in said
    assert otel.pid_file_state(otel.pid_path(env)) == ("none", None)    # removed on a clean exit
    assert settings.read_text(encoding="utf-8") == _dump({"model": "opus"})
    from alr_emit import otel_probe
    token = otel.sink_token(env, create=False)
    assert otel_probe.probe(otel.endpoint(LB, port, token))[0].startswith(
        "otel-sink: no sink is running")


@posix_only
def test_stop_of_a_stale_pid_file_removes_it_and_signals_nothing(sink, home, monkeypatch):
    env, _ = sink
    otel.sink_token(env)
    path = otel.pid_path(env)
    path.write_text(json.dumps({"pid": os.getpid(), "port": 4318}), encoding="utf-8")
    killed = []
    monkeypatch.setattr(os, "kill", lambda *a: killed.append(a))
    said = _stop(env, home)
    assert "removed a stale pid file" in said and not path.exists() and killed == []
    assert "restart claude" in said


@posix_only
def test_stop_with_no_sink_is_a_line_not_an_error(sink, home):
    env, _ = sink
    said = _stop(env, home)
    assert "no sink alr otel start ran is running" in said
    assert "no setting alr set is left to remove" in said and "restart claude" in said
    assert not (home / ".claude" / "settings.json").exists()


@posix_only
def test_stop_removes_a_settings_file_start_created_once_it_is_empty(sink, home):
    env, _ = sink
    ctl = _ctl()
    path = home / ".claude" / "settings.json"
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    assert _record(env)["homes"][str(path)]["created"] is True
    said = _stop(env, home)
    assert f"removed {path}: alr otel start created it and it is now empty" in said
    assert not os.path.lexists(path) and _record(env) == EMPTY


@posix_only
@pytest.mark.parametrize("before", ["{}\n", ""])
def test_stop_never_removes_a_settings_file_that_was_there_before_start(sink, home, before):
    env, _ = sink
    ctl = _ctl()
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(before, encoding="utf-8")
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    assert _record(env)["homes"][str(path)]["created"] is False
    said = _stop(env, home)
    assert "created it" not in said
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def test_a_created_file_the_user_added_to_since_is_kept(home):
    ctl, env = _ctl(), _env(home)
    path = home / "settings.json"
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    value = json.loads(path.read_text(encoding="utf-8"))
    value["model"] = "opus"
    path.write_text(_dump(value), encoding="utf-8")
    assert ctl.release_settings(env, path) == (list(KEYS), [])
    assert path.read_text(encoding="utf-8") == _dump({"model": "opus"})
    assert _record(env) == EMPTY


@posix_only
def test_stop_puts_back_a_prior_value_and_leaves_and_names_a_key_changed_since(sink, home):
    env, _ = sink
    ctl = _ctl()
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(_dump({"env": {"OTEL_LOGS_EXPORTER": "console",
                                   "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "grpc"}}), encoding="utf-8")
    ctl.claim_settings(env, path, ctl.wanted(4318, TOKEN))
    value = json.loads(path.read_text(encoding="utf-8"))
    value["env"]["OTEL_EXPORTER_OTLP_LOGS_PROTOCOL"] = "http/protobuf"       # changed after start
    path.write_text(_dump(value), encoding="utf-8")
    said = _stop(env, home)
    assert f"removed {KEYS[0]}, {KEYS[3]} from {path}" in said
    assert f"put back your own earlier value of OTEL_LOGS_EXPORTER in {path}" in said
    assert f"left OTEL_EXPORTER_OTLP_LOGS_PROTOCOL in {path}: changed since alr set it" in said
    assert path.read_text(encoding="utf-8") == _dump({"env": {
        "OTEL_LOGS_EXPORTER": "console", "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "http/protobuf"}})
    assert _record(env) == EMPTY


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------

@pytest.fixture
def managed(home, monkeypatch):
    """The managed settings file, pointed at a tmp path (never the real one)."""
    base = home / "managed" / "managed-settings.json"
    base.parent.mkdir()
    monkeypatch.setattr(_ctl(), "MANAGED_SETTINGS_PATH", base)
    return base


def _status(env, home):
    import io

    out = io.StringIO()
    code = _ctl().status(env=env, home=home, out=out)
    return code, out.getvalue().splitlines()


def test_status_names_the_file_each_key_and_the_sink_and_never_the_token(home, managed):
    ctl, env = _ctl(), _env(home)
    path = home / ".claude" / "settings.json"
    ctl.claim_settings(env, path, ctl.wanted(_free_port(), TOKEN))
    value = json.loads(path.read_text(encoding="utf-8"))
    value["env"]["OTEL_LOGS_EXPORTER"] = "console"
    del value["env"]["OTEL_EXPORTER_OTLP_LOGS_PROTOCOL"]
    value["env"]["CLAUDE_CODE_ENABLE_TELEMETRY"] = "1"
    path.write_text(_dump(value), encoding="utf-8")
    homes = ctl.load_owned(env)
    del homes[str(path)]["owned"]["CLAUDE_CODE_ENABLE_TELEMETRY"]   # as if the user had set it
    ctl.save_owned(env, homes)
    code, lines = _status(env, home)
    assert code == 0
    assert lines[0] == f"alr otel status: settings file {path}"
    assert "sink: not running" in lines
    assert not any("not checked on this OS" in line for line in lines)
    assert "CLAUDE_CODE_ENABLE_TELEMETRY: set by you (not by alr)" in lines
    assert "OTEL_LOGS_EXPORTER: set by alr, then changed" in lines
    assert "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL: missing" in lines
    assert "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT: set by alr" in lines
    assert f"managed settings: none set these variables ({managed} and its managed-settings.d)" in lines
    assert any(line.startswith("otel-sink: no sink is running at") for line in lines)
    assert not any(TOKEN in line or "console" in line for line in lines)
    assert not otel.token_path(env).exists()                        # read-only: no token made


def test_a_managed_file_and_its_drop_ins_are_merged_key_by_key(home, managed):
    env = _env(home)
    drop = managed.parent / "managed-settings.d"
    drop.mkdir()
    managed.write_text(_dump({"env": {"OTEL_LOGS_EXPORTER": "none", "OTHER": "x"}}), encoding="utf-8")
    (drop / "20-b.json").write_text(_dump({"env": {"OTEL_LOGS_EXPORTER": "otlp"}}), encoding="utf-8")
    (drop / "10-a.json").write_text(_dump({"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "0",
                                                   "OTEL_LOGS_EXPORTER": "x"}}), encoding="utf-8")
    (drop / "notes.txt").write_text("{not json", encoding="utf-8")   # not a drop-in
    _, lines = _status(env, home)
    assert (f"managed settings: {drop / '10-a.json'} sets CLAUDE_CODE_ENABLE_TELEMETRY; "
            "managed settings win over alr's") in lines
    assert (f"managed settings: {drop / '20-b.json'} sets OTEL_LOGS_EXPORTER; "
            "managed settings win over alr's") in lines           # the later file wins
    assert not any("OTHER" in line for line in lines)
    assert not any("none set these variables" in line for line in lines)


@pytest.mark.parametrize("text", ["{not json", "[]", '{"env": []}'])
def test_an_unreadable_managed_file_is_never_reported_as_not_managed(home, managed, text):
    env = _env(home)
    drop = managed.parent / "managed-settings.d"
    drop.mkdir()
    (drop / "50-x.json").write_text(text, encoding="utf-8")
    _, lines = _status(env, home)
    assert (f"managed settings: {drop / '50-x.json'} cannot be read; it may set these "
            "variables") in lines
    assert not any("none set these variables" in line for line in lines)


def test_a_remote_settings_file_is_a_hint_not_a_proof(home, managed):
    env = _env(home)
    (home / ".claude").mkdir()
    (home / ".claude" / "remote-settings.json").write_text("opaque", encoding="utf-8")
    _, lines = _status(env, home)
    assert (f"remote settings: {home / '.claude' / 'remote-settings.json'} is present: your "
            "settings may be managed by your organization (server-managed settings); check "
            "with /status") in lines


def test_claude_config_dir_moves_the_settings_path_and_status_says_the_hooks_stay(
        home, managed, tmp_path):
    env = {**_env(home), "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    _, lines = _status(env, home)
    assert lines[0] == f"alr otel status: settings file {tmp_path / 'cfg' / 'settings.json'}"
    assert (f"CLAUDE_CONFIG_DIR is set: alr install claude-code wrote its hooks under "
            f"{home / '.claude'}, which Claude Code does not read while CLAUDE_CONFIG_DIR points "
            "elsewhere") in lines
    same = {**_env(home), "CLAUDE_CONFIG_DIR": str(home / ".claude")}
    assert not any(line.startswith("CLAUDE_CONFIG_DIR") for line in _status(same, home)[1])


def test_a_shell_variable_that_differs_from_the_settings_is_named_not_shown(home, managed):
    ctl = _ctl()
    env = {**_env(home), "OTEL_LOGS_EXPORTER": "otlp", "OTEL_EXPORTER_OTLP_HEADERS": "secret-x",
           "CLAUDE_CODE_ENABLE_TELEMETRY": "0"}
    ctl.claim_settings(env, home / ".claude" / "settings.json", ctl.wanted(_free_port(), TOKEN))
    _, lines = _status(env, home)
    assert ("environment: CLAUDE_CODE_ENABLE_TELEMETRY is set in this shell and differs from the "
            "settings file") in lines
    assert ("environment: OTEL_EXPORTER_OTLP_HEADERS is set in this shell and differs from the "
            "settings file") in lines
    assert not any(line.startswith("environment: OTEL_LOGS_EXPORTER") for line in lines)
    assert not any("secret-x" in line or TOKEN in line for line in lines)


def test_an_unreadable_settings_file_is_exit_1_and_named(home, managed):
    env = _env(home)
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    code, lines = _status(env, home)
    assert code == 1 and any(line.startswith("settings: ") and "left as it is" in line
                             for line in lines)


@posix_only
def test_status_of_a_running_sink_names_its_pid_and_address(sink, home, managed):
    env, port = sink
    _start(env, home, port)
    pid = otel.pid_file_state(otel.pid_path(env))[1]["pid"]
    code, lines = _status(env, home)
    assert code == 0
    assert f"sink: running (pid {pid}) at http://{LB}:{port}/<token>/v1/logs" in lines
    assert "otel-sink: /v1/logs answers" in lines
    token = otel.sink_token(env, create=False)
    assert not any(token in line for line in lines)
    _stop(env, home)
    path = otel.pid_path(env)
    path.write_text("{}", encoding="utf-8")
    assert f"sink: not running (a stale pid file is left: {path}; alr otel start replaces it)" in (
        _status(env, home)[1])


# --------------------------------------------------------------------------
# Windows: start and stop refuse; status works read-only
# --------------------------------------------------------------------------

# The Windows values of the three creation flags (subprocess has them there only).
WIN_FLAGS = {"DETACHED_PROCESS": 0x00000008, "CREATE_NEW_PROCESS_GROUP": 0x00000200,
             "CREATE_NO_WINDOW": 0x08000000}


@pytest.fixture
def popen(home, monkeypatch, tmp_path):
    """subprocess.Popen in otel_ctl's namespace replaced by a recorder, the Windows
    flags present, and sys.executable a tmp python.exe: (calls, env, bin dir)."""
    ctl = _ctl()
    calls = []

    def record(argv, **kwargs):
        calls.append((argv, kwargs))
        return object()

    monkeypatch.setattr(ctl.subprocess, "Popen", record)
    for name, value in WIN_FLAGS.items():
        monkeypatch.setattr(ctl.subprocess, name, value, raising=False)
    bindir = _under(tmp_path / "bin", tmp_path)
    bindir.mkdir()
    (bindir / "python.exe").write_bytes(b"")
    monkeypatch.setattr(ctl.sys, "executable", str(bindir / "python.exe"))
    env = _env(home)
    otel.private_dir(_under(otel.log_path(env), home).parent)
    return calls, env, bindir


def test_windows_spawn_is_detached_with_no_console_under_pythonw(popen, monkeypatch):
    calls, env, bindir = popen
    monkeypatch.setattr(_ctl(), "is_posix", lambda: False)
    (bindir / "pythonw.exe").write_bytes(b"")
    _ctl().spawn_sink(env, 4318)
    (argv, kwargs), = calls
    assert argv == [str(bindir / "pythonw.exe"), "-m", "alr_emit.viewer.cli", "otel-sink",
                    "--port", "4318", "--pid-file"]
    assert kwargs["creationflags"] == 0x08000208 and "start_new_session" not in kwargs
    import subprocess
    assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stdout"] == kwargs["stderr"]
    assert kwargs["close_fds"] is True and kwargs["cwd"] == str(otel.log_path(env).parent)
    assert stat.S_IMODE(otel.log_path(env).stat().st_mode) == 0o600 or not POSIX


@pytest.mark.parametrize("pythonw", ["absent", "link"])
def test_windows_spawn_falls_back_to_this_python_without_a_plain_pythonw(popen, monkeypatch,
                                                                          pythonw):
    calls, env, bindir = popen
    monkeypatch.setattr(_ctl(), "is_posix", lambda: False)
    if pythonw == "link":
        if not POSIX:
            pytest.skip("a symbolic link needs a privilege on Windows")
        (bindir / "pythonw.exe").symlink_to(bindir / "python.exe")
    _ctl().spawn_sink(env, 4318)
    (argv, kwargs), = calls
    assert argv[0] == str(bindir / "python.exe") and kwargs["creationflags"] == 0x08000208


class FakeMsvcrt:
    """msvcrt's byte-range lock, stubbed: a byte one descriptor holds is refused to
    every other descriptor of the same file (Windows locks are per handle)."""

    LK_UNLCK, LK_NBLCK = 0, 2

    def __init__(self, errno: int = 13):
        self.held: dict[tuple, int] = {}
        self.calls: list[tuple[int, int, int]] = []
        self.errno = errno

    def locking(self, fd, mode, nbytes):
        st = os.fstat(fd)
        where = os.lseek(fd, 0, os.SEEK_CUR)
        key = (st.st_dev, st.st_ino, where)
        self.calls.append((mode, where, nbytes))
        if mode == self.LK_UNLCK:
            if self.held.get(key) == fd:
                del self.held[key]
            return
        if self.held.get(key, fd) != fd:
            raise OSError(self.errno, "locked")
        self.held[key] = fd


@pytest.fixture
def msvcrt(monkeypatch):
    """No fcntl, a stubbed msvcrt: otel's lock takes its Windows branch."""
    fake = FakeMsvcrt()
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    return fake


def test_windows_lock_is_msvcrt_past_the_body_and_released_with_lk_unlck(home, msvcrt):
    path = _under(home / "otel" / "sink.pid", home)
    held = otel.hold_pid_file(path, 4318)
    try:
        assert otel.pid_file_state(path) == ("alive", {"pid": os.getpid(), "port": 4318})
        with pytest.raises(otel.SinkAlreadyRunning):
            otel.hold_pid_file(path, 4318)
        assert otel.remove_stale_pid_file(path) is False and path.exists()
        assert os.lseek(held, 0, os.SEEK_CUR) == path.stat().st_size    # position kept
    finally:
        otel.release_pid_file(path, held)
    assert not path.exists() and sorted(os.listdir(path.parent)) == ["sink.pid.check"]
    assert msvcrt.held == {}
    assert {(where, n) for _, where, n in msvcrt.calls} == {(otel.WIN_LOCK_OFFSET, 1)}
    assert otel.WIN_LOCK_OFFSET >= otel.MAX_PID_FILE        # never a byte the pid is read from
    assert msvcrt.calls[-1][0] == FakeMsvcrt.LK_UNLCK


def test_windows_lock_an_unheld_pid_file_is_stale_and_replaced(home, msvcrt):
    path = _under(home / "otel" / "sink.pid", home)
    path.parent.mkdir()
    path.write_text(json.dumps({"pid": 999999, "port": 4318}), encoding="utf-8")
    assert otel.pid_file_state(path) == ("stale", None)
    held = otel.hold_pid_file(path, 4318)
    try:
        assert otel.pid_file_state(path) == ("alive", {"pid": os.getpid(), "port": 4318})
    finally:
        otel.release_pid_file(path, held)
    assert not path.exists()


def test_windows_lock_a_left_temp_name_is_swept_on_the_next_hold(home, msvcrt):
    path = _under(home / "otel" / "sink.pid", home)
    path.parent.mkdir()
    left = path.parent / ".sink.pid.left.tmp"
    left.write_text("{}", encoding="utf-8")
    held = otel.hold_pid_file(path, 4318)
    otel.release_pid_file(path, held)
    assert sorted(os.listdir(path.parent)) == []


def test_windows_lock_another_error_fails_closed_never_stale(home, monkeypatch):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    fake = FakeMsvcrt(errno=9)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    path = _under(home / "sink.pid", home)
    path.write_text("{}", encoding="utf-8")
    fd = os.open(path, os.O_RDONLY)
    try:
        fake.held[(os.fstat(fd).st_dev, os.fstat(fd).st_ino, otel.WIN_LOCK_OFFSET)] = -1
        with pytest.raises(otel.SettingsRefused, match="cannot lock the sink's pid file"):
            otel.pid_file_state(path)
    finally:
        os.close(fd)
    assert path.exists()


def test_no_lock_module_at_all_refuses_naming_the_platform(home, monkeypatch):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", None)
    path = _under(home / "sink.pid", home)
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(otel.SettingsRefused, match="needs fcntl or msvcrt") as refused:
        otel.pid_file_state(path)
    assert f"this platform ({sys.platform}) has neither" in str(refused.value)
    assert path.exists()


def test_a_new_pid_file_whose_lock_is_not_taken_is_never_put_in_place(home, monkeypatch):
    path = _under(home / "sink.pid", home)
    monkeypatch.setattr(otel, "_try_lock", lambda fd: False)
    with pytest.raises(otel.SettingsRefused, match="so it was not put in place"):
        otel.hold_pid_file(path, 4318)
    assert not path.exists()
    assert [p.name for p in path.parent.iterdir() if p.name.startswith(".sink.pid.")] == []


CTRL_BREAK = 1             # signal.CTRL_BREAK_EVENT's Windows value (Windows only)


class FakeKernel32:
    """kernel32's five process calls, stubbed (no kernel call is made): OpenProcess
    hands out a handle per call, GetProcessTimes answers each pid's creation time
    from ``creation``, TerminateProcess records (pid, SIGTERM) in ``kills``."""

    def __init__(self, kills: list, creation: dict | None = None):
        import signal

        self.kills = kills
        self.creation = creation if creation is not None else {}
        self.handles: dict[int, int] = {}
        self.calls: list[tuple] = []
        self.closed: list[int] = []
        self.open_ok = True
        self.sigterm = signal.SIGTERM

    def OpenProcess(self, access, inherit, pid):
        self.calls.append(("OpenProcess", access, inherit, pid))
        if not self.open_ok:
            return None
        handle = 0x100 + len(self.handles)
        self.handles[handle] = pid
        return handle

    def GetProcessTimes(self, handle, created, exited, kernel, user):
        self.calls.append(("GetProcessTimes", self.handles[handle]))
        value = self.creation.get(self.handles[handle])
        if value is None:
            return 0
        created.contents.low, created.contents.high = value & 0xFFFFFFFF, value >> 32
        return 1

    def TerminateProcess(self, handle, code):
        self.calls.append(("TerminateProcess", self.handles[handle], code))
        self.kills.append((self.handles[handle], self.sigterm))
        return 1

    def WaitForSingleObject(self, handle, ms):
        self.calls.append(("WaitForSingleObject", self.handles[handle], ms))
        return 0

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1


@pytest.fixture
def winstop(home, monkeypatch):
    """stop_sink's Windows branch through the is_posix seam: kernel32 a fake
    (TerminateProcess recorded), os.kill recorded too (it must stay unused), the
    pid file LOCKED by pid 4242 until that pid is terminated (``dies``), when the
    lock drops and the file is left behind (stale)."""
    import signal

    ctl = _ctl()
    monkeypatch.setattr(ctl, "is_posix", lambda: False)
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", CTRL_BREAK, raising=False)
    monkeypatch.setattr(ctl, "WAIT_S", 0.2)
    monkeypatch.setattr(ctl, "POLL_S", 0.01)
    kills: list[tuple[int, int]] = []
    removed: list[Path] = []
    sink = {"dies": True}
    kernel = FakeKernel32(kills)
    monkeypatch.setattr(ctl, "_kernel32", lambda: kernel)

    def kill(pid, sig):
        kills.append(("os.kill", pid, sig))

    def state(path):
        if sink["dies"] and (4242, signal.SIGTERM) in kills:
            return "stale", None
        return "alive", {"pid": 4242, "port": 4318}

    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(otel, "pid_file_state", state)
    monkeypatch.setattr(otel, "remove_stale", lambda p: removed.append(p) or otel.STALE_REMOVED)
    sink["kernel"] = kernel
    return _env(home), sink, kills, removed


def test_windows_stop_terminates_the_locked_pid_once_and_never_sends_ctrl_break(winstop):
    import signal

    env, sink, kills, removed = winstop
    assert _ctl().stop_sink(env) == "stopped the sink (pid 4242)"
    assert kills == [(4242, signal.SIGTERM)]                # exactly one, to the locked pid
    assert all(sig != CTRL_BREAK for _, sig in kills)
    assert removed == [otel.pid_path(env)]                  # stop removes the file it left


def test_windows_stop_of_a_sink_that_never_exits_says_so(winstop):
    import signal

    env, sink, kills, removed = winstop
    sink["dies"] = False
    said = _ctl().stop_sink(env)
    assert kills == [(4242, signal.SIGTERM)]
    assert said == "asked the sink (pid 4242) to stop; it was still running after 0.2 s"
    assert removed == []


@pytest.mark.parametrize("posix", [True, False])
def test_stop_of_a_pid_file_swapped_to_another_sink_says_so_and_leaves_it(winstop, monkeypatch,
                                                                         posix):
    import signal

    env, sink, kills, removed = winstop
    monkeypatch.setattr(_ctl(), "is_posix", lambda: posix)
    if posix:                           # the no-pidfd branch: os.kill after the re-check
        monkeypatch.delattr(os, "pidfd_open", raising=False)
        monkeypatch.setattr(os, "kill", lambda pid, sig: kills.append((pid, sig)))

    def state(path):                    # 4242 until signalled, then another sink holds it
        if (4242, signal.SIGTERM) in kills:
            return "alive", {"pid": 5151, "port": 4319}
        return "alive", {"pid": 4242, "port": 4318}

    monkeypatch.setattr(otel, "pid_file_state", state)
    said = _ctl().stop_sink(env)
    assert said == ("asked the sink (pid 4242) to stop; the pid file now names another "
                    "process (pid 5151) and was left as it is")
    assert "still running" not in said
    assert kills == [(4242, signal.SIGTERM)] and removed == []


def test_windows_stop_of_a_stale_pid_file_signals_nothing(home, monkeypatch):
    monkeypatch.setattr(_ctl(), "is_posix", lambda: False)
    env = _env(home)
    otel.sink_token(env)
    path = otel.pid_path(env)
    path.write_text(json.dumps({"pid": os.getpid() + 1, "port": 4318}), encoding="utf-8")
    killed = []
    monkeypatch.setattr(os, "kill", lambda *a: killed.append(a))
    said = _ctl().stop_sink(env)
    assert "removed a stale pid file" in said and not path.exists() and killed == []


# --------------------------------------------------------------------------
# the check lock: a checker's momentary lock is never a sink's
# --------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
# A checker in ANOTHER process, caught mid-check: it holds the check lock and the
# pid file's lock (as status, a second stop or start's poll does for an instant)
# until its stdin closes.
_CHECKER = r'''
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from alr_emit import otel
path = Path(sys.argv[2])
check = otel._open_check_file(otel.check_path(path))
assert otel._try_lock(check)
held = otel._open_pid_file(path)
assert otel._try_lock(held)
print("held", flush=True)
sys.stdin.read()
'''
BUSY = "another alr otel command is checking the sink; try again"


def _stand_in(env):
    """A live process that is not the sink: the pid a stale file names after reuse."""
    import subprocess

    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            env=_win_env(env), cwd=env["HOME"])


def _stale_naming(env, pid) -> Path:
    otel.sink_token(env)                    # makes <state>/otel
    path = otel.pid_path(env)
    path.write_text(json.dumps({"pid": pid, "port": 4318}), encoding="utf-8")
    return path


def _end(*procs) -> None:
    for proc in procs:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_stop_refuses_while_another_checker_holds_the_check_lock_and_signals_nothing(home,
                                                                                    monkeypatch):
    import subprocess
    import time

    ctl = _ctl()
    monkeypatch.setattr(otel, "CHECK_WAIT_S", 0.2)
    env = _env(home)
    stand_in = checker = None
    try:
        stand_in = _stand_in(env)
        path = _stale_naming(env, stand_in.pid)
        checker = subprocess.Popen([sys.executable, "-c", _CHECKER, str(ROOT), str(path)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                   env=_win_env(env), cwd=str(home))
        assert checker.stdout.readline().strip() == "held"
        # (a) the pid file's lock is held, but by a CHECKER: stop waits, then refuses
        with pytest.raises(otel.CheckBusy) as refused:
            ctl.stop_sink(env)
        assert str(refused.value) == BUSY
        assert ctl._sink_line(env) == f"sink: not checked: {BUSY}"
        assert path.exists()
        # (b) once the checker lets go, the file is stale: removed, nothing signalled
        checker.stdin.close()
        checker.wait(timeout=10)
        assert ctl.stop_sink(env) == f"removed a stale pid file, {path}; no sink was running"
        assert not path.exists()
        time.sleep(0.3)
        assert stand_in.poll() is None, "stop signalled the process a stale pid file named"
        assert otel.check_path(path).exists()                   # made once, never removed
        if POSIX:
            assert stat.S_IMODE(otel.check_path(path).stat().st_mode) == 0o600
    finally:
        _end(checker, stand_in)


def test_windows_lock_a_checker_holding_the_check_lock_is_never_taken_for_the_sink(home, msvcrt,
                                                                                  monkeypatch):
    # the msvcrt branch through the _locker seam (a fake msvcrt; no real Windows here)
    import time

    ctl = _ctl()
    monkeypatch.setattr(ctl, "is_posix", lambda: False)
    monkeypatch.setattr(otel, "CHECK_WAIT_S", 0.2)
    env = _env(home)
    stand_in = None
    check = held = -1
    try:
        stand_in = _stand_in(env)
        path = _stale_naming(env, stand_in.pid)
        check = otel._open_check_file(otel.check_path(path))
        held = otel._open_pid_file(path)
        assert otel._try_lock(check) and otel._try_lock(held)       # the checker, mid-check
        with pytest.raises(otel.CheckBusy, match=BUSY):
            ctl.stop_sink(env)
        assert path.exists()
        for fd in (held, check):
            otel._unlock(fd)
            os.close(fd)
        check = held = -1
        assert ctl.stop_sink(env) == f"removed a stale pid file, {path}; no sink was running"
        assert not path.exists()
        time.sleep(0.3)
        assert stand_in.poll() is None, "stop signalled the process a stale pid file named"
        assert msvcrt.held == {}
    finally:
        for fd in (held, check):
            if fd >= 0:
                os.close(fd)
        _end(stand_in)


@pytest.mark.parametrize("posix", [True, False])
def test_stop_of_a_stale_pid_file_beside_a_status_loop_never_signals(home, monkeypatch, posix):
    # The race: status checks in a loop while stop meets a stale file
    # naming a stand-in pid, over and over; without the check lock stop read the
    # status's momentary lock as a live sink and signalled that pid.
    import threading

    ctl = _ctl()
    monkeypatch.setattr(ctl, "is_posix", lambda: posix)
    monkeypatch.setattr(ctl, "WAIT_S", 0.05)
    monkeypatch.setattr(ctl, "POLL_S", 0.005)
    env = _env(home)
    stand_in = 999_999
    path = _stale_naming(env, stand_in)
    kills: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: kills.append((pid, sig)))
    done = threading.Event()
    errors: list[BaseException] = []

    def status_loop():
        while not done.is_set():
            try:
                otel.pid_file_state(path)
            except BaseException as exc:            # kept: any error fails the test
                errors.append(exc)

    loops = [threading.Thread(target=status_loop) for _ in range(2)]
    for loop in loops:
        loop.start()
    said = []
    try:
        for _ in range(500):
            path.write_text(json.dumps({"pid": stand_in, "port": 4318}), encoding="utf-8")
            said.append(ctl.stop_sink(env))
    finally:
        done.set()
        for loop in loops:
            loop.join()
    assert kills == [], f"{len(kills)} of 500 stops signalled the stale file's pid"
    assert errors == []
    assert all("no sink was running" in line for line in said), set(said)


@pytest.mark.skipif(not POSIX, reason="symbolic links and owners: POSIX")
@pytest.mark.parametrize("nofollow", [True, False])
@pytest.mark.parametrize("bad", ["link", "dangling", "fifo", "not mine"])
def test_a_check_lock_file_that_is_a_link_or_not_mine_is_refused(home, monkeypatch, bad,
                                                                  nofollow):
    # nofollow False: the lstat-first path Windows takes (it has no O_NOFOLLOW)
    ctl = _ctl()
    env = _env(home)
    if not nofollow:
        monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    path = _stale_naming(env, os.getpid())
    check = otel.check_path(path)
    victim = home / "victim"
    if bad == "link":
        victim.write_text("keep", encoding="utf-8")
        check.symlink_to(victim)
    elif bad == "dangling":
        check.symlink_to(victim)
    elif bad == "fifo":
        os.mkfifo(check)
    else:
        check.write_text("", encoding="utf-8")
        mine = os.getuid()
        monkeypatch.setattr(otel, "_my_uid", lambda: mine + 1)
    killed = []
    monkeypatch.setattr(os, "kill", lambda *a: killed.append(a))
    for call in (otel.pid_file_state, otel.remove_stale_pid_file):
        with pytest.raises(otel.SettingsRefused, match="check-lock file") as refused:
            call(path)
        assert "is not a regular file of yours" in str(refused.value) or (
            "cannot open" in str(refused.value))
    with pytest.raises(otel.SettingsRefused, match="check-lock file"):
        ctl.stop_sink(env)
    assert killed == [] and path.exists()
    assert ctl._sink_line(env).startswith("sink: not checked: ")
    if bad == "link":
        assert victim.read_text(encoding="utf-8") == "keep"
    if bad == "dangling":
        assert not victim.exists()                  # never created through the link
    assert os.path.lexists(check)                   # left as it is


def test_with_no_pid_file_no_check_lock_file_is_made(home):
    env = _env(home)
    otel.sink_token(env)
    path = otel.pid_path(env)
    assert otel.pid_file_state(path) == ("none", None)
    assert otel.remove_stale_pid_file(path) is True
    assert not otel.check_path(path).exists()


def test_stop_of_a_stale_pid_file_a_sink_took_meanwhile_says_so_and_signals_nothing(home,
                                                                                    monkeypatch):
    # stop reads the file stale; a sink replaces it before stop removes it
    ctl = _ctl()
    env = _env(home)
    path = _stale_naming(env, os.getpid() + 1)
    real = otel.pid_file_state
    held = []

    def state(p):
        found = real(p)
        if not held:                        # the sink takes the file right after the look
            os.unlink(p)
            held.append(otel.hold_pid_file(p, 4318))
        return found

    killed = []
    monkeypatch.setattr(otel, "pid_file_state", state)
    monkeypatch.setattr(os, "kill", lambda *a: killed.append(a))
    try:
        said = ctl.stop_sink(env)
        assert said == (f"a sink took the pid file {path} meanwhile (pid {os.getpid()}); no "
                        "process was signalled and the file was left as it is")
        assert killed == [] and path.exists()
    finally:
        for fd in held:
            otel.release_pid_file(path, fd)


def test_windows_lock_a_stale_pid_file_stop_cannot_remove_is_named_left(home, msvcrt,
                                                                        monkeypatch):
    # Windows: a reader holding the stale file open makes its removal fail
    ctl = _ctl()
    monkeypatch.setattr(ctl, "is_posix", lambda: False)
    env = _env(home)
    path = _stale_naming(env, os.getpid() + 1)
    real_unlink = os.unlink

    def unlink(p, *a, **k):
        if Path(p) == path:
            raise PermissionError(13, "in use")
        return real_unlink(p, *a, **k)

    killed = []
    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(os, "kill", lambda *a: killed.append(a))
    said = ctl.stop_sink(env)
    assert said == (f"the stale pid file {path} could not be removed and was left as it is; "
                    "no sink was running and no process was signalled")
    assert killed == [] and path.exists()


@pytest.mark.parametrize("gone, line", [
    ("none", "no sink alr otel start ran is running"),
    ("changed", "the pid file {path} changed while it was checked and was left as it is; "
                "no process was signalled"),
])
def test_stop_says_removed_only_when_it_removed_the_stale_file(home, monkeypatch, gone, line):
    ctl = _ctl()
    env = _env(home)
    path = _stale_naming(env, os.getpid() + 1)
    monkeypatch.setattr(otel, "remove_stale", lambda p: gone)
    said = ctl.stop_sink(env)
    assert said == line.format(path=path) and "removed a stale" not in said


def test_windows_stop_names_a_pid_file_the_terminated_sink_left_that_cannot_be_removed(
        winstop, monkeypatch):
    env, sink, kills, removed = winstop
    monkeypatch.setattr(otel, "remove_stale", lambda p: removed.append(p) or otel.STALE_LEFT)
    path = otel.pid_path(env)
    assert _ctl().stop_sink(env) == (f"stopped the sink (pid 4242); the pid file it left, "
                                     f"{path}, could not be removed and was left as it is")
    assert removed == [path]


def test_windows_stop_a_sink_that_took_the_left_file_is_named_not_stopped(winstop, monkeypatch):
    import signal

    env, sink, kills, removed = winstop
    looks = []

    def state(path):                    # 4242 until terminated; stale once; then 5151 holds it
        if (4242, signal.SIGTERM) not in kills:
            return "alive", {"pid": 4242, "port": 4318}
        looks.append(1)
        return ("stale", None) if len(looks) == 1 else ("alive", {"pid": 5151, "port": 4319})

    monkeypatch.setattr(otel, "pid_file_state", state)
    monkeypatch.setattr(otel, "remove_stale", lambda p: otel.STALE_HELD)
    assert _ctl().stop_sink(env) == _ctl()._swapped_line(4242, 5151)
    assert kills == [(4242, signal.SIGTERM)]


def test_start_reports_the_pid_the_sink_wrote_never_the_childs(home, monkeypatch):
    # A venv's python.exe and pythonw.exe are redirectors: the Popen child's pid
    # is not the sink's, so start names the pid in the sink's pid file.
    ctl = _ctl()
    env = _env(home)
    otel.sink_token(env)
    monkeypatch.setattr(ctl, "POLL_S", 0.01)

    class Child:
        pid = 1111

        def poll(self):
            return None

    spawned = []
    monkeypatch.setattr(ctl, "spawn_sink", lambda env, port: spawned.append(port) or Child())
    monkeypatch.setattr(ctl, "_answers", lambda url: (bool(spawned), not spawned))
    monkeypatch.setattr(otel, "pid_file_state", lambda path: (
        ("alive", {"pid": 2222, "port": 4318}) if spawned else ("none", None)))
    said = ctl.run_sink(env, 4318, "t")
    assert said.startswith(f"started the sink at http://{LB}:4318/<token>/v1/logs (pid 2222; log ")
    assert "pid 1111" not in said


def test_the_sink_exits_cleanly_on_sigbreak_as_on_sigterm(home, monkeypatch):
    import signal

    class Server:
        server_address = (LB, 4318)

        def serve_forever(self):
            assert otel.pid_file_state(otel.pid_path())[0] == "alive"

        def server_close(self):
            return None

    handlers = {}
    monkeypatch.setattr(signal, "SIGBREAK", 21, raising=False)
    monkeypatch.setattr(signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
    monkeypatch.setattr(otel, "make_server", lambda *a, **k: Server())
    _under(otel.pid_path(), home)
    assert cli.main(["otel-sink", "--pid-file"]) == 0
    assert handlers[signal.SIGBREAK] is handlers[signal.SIGTERM]
    with pytest.raises(KeyboardInterrupt):
        handlers[signal.SIGBREAK](signal.SIGBREAK, None)
    assert not otel.pid_path().exists()                     # removed on the clean exit


def test_posix_spawn_is_unchanged_its_own_session_and_no_creation_flags(popen, monkeypatch):
    calls, env, bindir = popen
    monkeypatch.setattr(_ctl(), "is_posix", lambda: True)
    (bindir / "pythonw.exe").write_bytes(b"")
    _ctl().spawn_sink(env, 4318)
    (argv, kwargs), = calls
    assert argv[0] == str(bindir / "python.exe") and kwargs["start_new_session"] is True
    assert "creationflags" not in kwargs

def test_start_and_stop_run_on_windows_and_set_then_remove_alrs_keys(home, monkeypatch, capsys):
    # Windows through otel_ctl's one seam, never os.name: patching os.name makes
    # pathlib build WindowsPath (on 3.10 at every Path() call, pytest's own included).
    ctl = _ctl()
    monkeypatch.setattr(ctl, "is_posix", lambda: False)
    monkeypatch.setattr(ctl, "run_sink", lambda env, port, token: "the sink is running")
    settings = home / ".claude" / "settings.json"
    assert cli.main(["otel", "start", "--home", str(home)]) == 0
    said = capsys.readouterr()
    assert "this runs on Linux and macOS only" not in said.err
    assert "alr otel start: the sink is running" in said.out and "restart claude" in said.out
    assert sorted(json.loads(settings.read_text(encoding="utf-8"))["env"]) == sorted(KEYS)
    assert cli.main(["otel", "stop", "--home", str(home)]) == 0
    said = capsys.readouterr()
    assert "no sink alr otel start ran is running" in said.out
    assert f"removed {', '.join(KEYS)} from {settings}" in said.out
    assert "restart claude" in said.out
    assert not settings.exists()        # alr created it, and the removal left it empty


def test_the_otel_help_summary_names_no_operating_system(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--help"])
    flat = " ".join(capsys.readouterr().out.split())
    # The otel line in `alr -h` is the command name plus this literal help string (written
    # here, not read back from the parser), then the next command's name.
    sub = next(a for a in cli.build_parser()._actions
               if isinstance(a, argparse._SubParsersAction))
    helptext = "start, stop or check alr otel-sink and Claude Code's telemetry settings for it"
    line = "otel " + helptext
    assert line in flat
    rest = flat.split(line, 1)[1].split()
    assert not rest or rest[0] in sub.choices or rest[0] == "options:", rest[:3]
    for name in ("Linux", "macOS", "Windows", "POSIX", "Darwin"):
        assert name not in helptext


def test_the_windows_refusal_is_gone():
    assert not hasattr(_ctl(), "WINDOWS") and not hasattr(_ctl(), "posix_only")


windows_only = pytest.mark.skipif(os.name != "nt", reason="a real detached sink on Windows: "
                                  "proven by the windows-latest CI leg")


def _win_env(env):
    """The sink child needs SYSTEMROOT on Windows (its sockets do)."""
    return {**env, "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}


def _stop_no_break(env, home):
    """``alr otel stop`` with SIGBREAK RECORDED in this process meanwhile (never
    ignored): stop sends no console break, so none may arrive here."""
    import signal

    arrived = []
    before = signal.signal(signal.SIGBREAK, lambda sig, frame: arrived.append(sig))
    try:
        said = _stop(env, home)
    finally:
        signal.signal(signal.SIGBREAK, before)
    assert arrived == [], "alr otel stop sent a CTRL_BREAK that reached its caller"
    return said


@windows_only
def test_windows_round_trip_start_status_second_start_stop(sink, home, managed):
    from alr_emit import otel_probe

    env, port = sink
    env = _win_env(env)
    try:
        said = _start(env, home, port)
        state, info = otel.pid_file_state(otel.pid_path(env))
        assert state == "alive" and info["port"] == port and info["pid"] != os.getpid()
        # the stamp is the creation time GetProcessTimes gives: a broken binding fails here
        assert isinstance(info.get("start"), int)
        assert _ctl().process_start(info["pid"]) == info["start"]
        # the pid the sink wrote in its pid file (a venv's pythonw.exe is a redirector)
        assert (f"started the sink at http://{LB}:{port}/<token>/v1/logs "
                f"(pid {info['pid']}; log ") in said
        token = otel.sink_token(env, create=False)
        url = otel.endpoint(LB, port, token)
        assert "otel-sink: /v1/logs answers" in otel_probe.probe(url)
        code, lines = _status(env, home)
        assert code == 0 and "otel-sink: /v1/logs answers" in lines
        # (v) on msvcrt with a live sink: status reads the locked pid file's pid
        assert f"sink: running (pid {info['pid']}) at http://{LB}:{port}/<token>/v1/logs" in lines
        assert "OTEL_LOGS_EXPORTER: set by alr" in lines
        again = _start(env, home, port)
        assert f"already running at http://{LB}:{port}/<token>/v1/logs (pid {info['pid']})" in again
        stopped = _stop_no_break(env, home)
        assert f"stopped the sink (pid {info['pid']})" in stopped
        assert f"removed {', '.join(KEYS)} from" in stopped and "restart claude" in stopped
        assert otel.pid_file_state(otel.pid_path(env)) == ("none", None)
        assert not otel.pid_path(env).exists()
        # no settings file before start: start created it, stop removes it once empty
        assert not (home / ".claude" / "settings.json").exists()
        assert otel_probe.probe(url)[0].startswith("otel-sink: no sink is running")
        assert token not in said + again + stopped
        assert token not in otel.log_path(env).read_text(encoding="utf-8")
    finally:
        if otel.pid_file_state(otel.pid_path(env))[0] == "alive":
            _stop_no_break(env, home)


@windows_only
def test_windows_round_trip_a_stale_pid_file_is_replaced_and_never_signalled(sink, home,
                                                                              monkeypatch):
    env, port = sink
    env = _win_env(env)
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir()
    before = _dump({"env": {"MY_KEY": "x"}}).encode("utf-8")    # the user's file, first
    settings.write_bytes(before)                    # bytes: no CRLF translation on Windows
    otel.sink_token(env)
    path = otel.pid_path(env)
    path.write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")
    killed = []
    with monkeypatch.context() as m:
        m.setattr(os, "kill", lambda *a: killed.append(a))
        assert "removed a stale pid file" in _stop(env, home)
    assert killed == [] and not path.exists()
    path.write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")
    try:
        _start(env, home, port)
        state, info = otel.pid_file_state(path)
        assert state == "alive" and info["pid"] != os.getpid()
        assert isinstance(info.get("start"), int)
        assert _ctl().process_start(info["pid"]) == info["start"]
        stopped = _stop_no_break(env, home)
        assert f"stopped the sink (pid {info['pid']})" in stopped
        assert f"removed {', '.join(KEYS)} from" in stopped and "restart claude" in stopped
    finally:
        if otel.pid_file_state(path)[0] == "alive":
            _stop_no_break(env, home)
    assert not path.exists()
    # a file that was there before start stays, the user's key byte for byte
    assert settings.read_bytes() == before


def test_status_works_read_only_on_windows(home, managed, monkeypatch):
    env = _env(home)
    monkeypatch.setattr(_ctl(), "is_posix", lambda: False)     # os.name itself breaks pathlib here
    code, lines = _status(env, home)
    assert code == 0
    assert "sink: not running" in lines                        # checked on Windows too
    assert not any("not checked on this OS" in line for line in lines)
    assert "OTEL_LOGS_EXPORTER: missing" in lines
    assert not (home / "emit").exists()


# --------------------------------------------------------------------------
# the README
# --------------------------------------------------------------------------

README = Path(__file__).resolve().parent.parent / "MANUAL.md"


def _readme() -> str:
    return README.read_text(encoding="utf-8")


def _limits() -> str:
    text = _readme()
    start = text.index("## Known limitations")
    return text[start:text.index("\n## ", start + 1)]


def test_the_one_command_setup_comes_before_the_manual_recipe():
    text = _readme()
    section = text.index("## Per-turn cost for Claude Code: `alr otel-sink`")
    passage = text.index("**One-command setup: `alr otel start`.**")
    manual = text.index("By hand, run the sink and point Claude Code at it:")
    assert section < passage < manual < text.index("alr otel-sink &", section)
    body = text[passage:manual]
    for needle in ("alr otel status", "alr otel stop", "`$CLAUDE_CONFIG_DIR/settings.json`",
                   "OpenALR rewrites the file with two-space indentation; your keys and their order "
                   "are kept.", "restart any running\n`claude`", "a project or local settings file",
                   "does not start again after a reboot",
                   "On Windows, macOS, and Linux one command\ndoes the setup below",
                   "On Windows the sink runs detached with no console window",
                   "`alr otel stop` ends it (TerminateProcess, never a\nconsole break) and "
                   "removes the pid file it leaves behind."):
        assert needle in body, needle
    assert "On Windows, use the recipe below." not in body
    assert "CTRL_BREAK" not in body


def test_the_readme_says_a_linked_settings_file_is_refused_and_a_linked_directory_followed():
    text = _readme()
    body = text[text.index("**One-command setup: `alr otel start`.**"):
                text.index("By hand, run the sink and point Claude Code at it:")]
    flat = " ".join(body.split())
    assert ("and so is a symbolic link at the settings file itself; a linked settings directory "
            "(`~/.claude`, or the directory `CLAUDE_CONFIG_DIR` names) is followed, as Claude "
            "Code follows it.") in flat
    assert "and so is a link at its path." not in flat


def test_the_readme_names_the_temp_file_a_windows_stop_leaves_and_why():
    flat = " ".join(_readme().split())
    assert ("A Windows stop leaves a `.sink.pid.*.tmp` file in `<state>/otel` (the second name "
            "the sink gave that pid file): stop does not sweep it; the next `alr otel start` "
            "removes it.") in flat
    assert "A stop can also leave a `.sink.pid.*.tmp` file" not in flat
    assert "which Windows cannot remove while the sink has it open" not in flat


def test_the_readme_limits_the_0600_promise_to_linux_and_macos():
    flat = " ".join(_readme().split())
    assert ("the token file and the spool files are created 0600, so only you can read them on "
            "macOS and Linux), so the address") in flat
    assert "so only you can read them), so the address" not in flat
    assert ("On Windows, the sink's token file and otel.env are protected only by your user "
            "profile's default access controls") in _limits()


def test_the_commands_list_has_the_three_subcommands():
    text = _readme()
    block = text[text.index("alr otel-env                    #"):]
    block = block[:block.index("```")]
    for verb in ("start", "status", "stop"):
        assert f"\nalr otel {verb} " in block, verb


@pytest.mark.parametrize("line", [
    "The sink `alr otel start` runs does not start again after a reboot, on Windows, macOS, or "
    "Linux: run `alr otel start` again.",
    "A running `claude` keeps the telemetry settings it started with until it is restarted.",
    "Managed settings win over the settings `alr otel start` writes.",
    "`alr otel status` does not detect a macOS MDM profile (`com.anthropic.claudecode`), and a "
    "`remote-settings.json` is only a hint of server-managed settings.",
    "With `CLAUDE_CONFIG_DIR` set, `alr otel` uses `$CLAUDE_CONFIG_DIR/settings.json`, but "
    "`alr install claude-code` still writes its hooks under `<home>/.claude`",
    "`alr otel start` rewrites Claude Code's settings file with two-space indentation",
])
def test_the_known_limitations_carry_the_otel_command_limits(line):
    assert line in _limits()


@pytest.mark.skipif(sys.version_info < (3, 14), reason="argparse lays out --help differently "
                    "before 3.14; the README states 3.14's figures")
def test_the_help_figures_line_matches_the_help_alr_prints(capsys, monkeypatch):
    import math

    monkeypatch.setenv("COLUMNS", "80")

    with pytest.raises(SystemExit):
        cli.main(["--help"])
    lines = capsys.readouterr().out.splitlines()
    lists = [len(line) for line in lines if line.lstrip().startswith("{summary")]
    # the line counts differ by Python version, so the limit states none
    assert len(lists) == 2 and all(n > 150 for n in lists)
    assert any(math.ceil(len(line) / 80) > 1 for line in lines)
    assert "At 80 columns it prints" not in _limits().replace(
        "At 80 columns it wraps the longer command summaries", "")
    assert ("its two lines that list the commands are each over 150 characters long and are not "
            "wrapped, so they run past the edge of an 80-column terminal.") in _limits()
    assert "Fifteen command summaries wrap to a second row" not in _limits()
