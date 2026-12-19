"""Several Claude Code settings files on one sink: ``<state>/otel/settings-owned.json``
is version 2, one entry per settings file ("home"); ``alr otel stop`` detaches
one home and stops the sink only when the last one goes; a version 1 record
reads as its homes. Every path a test uses is under its own tmp dir."""

from __future__ import annotations

import io
import json
import os
import socket
import threading
from pathlib import Path

import pytest

from alr_emit import otel, otel_ctl
from alr_emit.viewer import cli

POSIX = os.name == "posix"
KEYS = ("CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER",
        "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT")
TOKEN = "T" * 32
EMPTY = {"version": 2, "homes": {}}


@pytest.fixture
def home(monkeypatch, tmp_path):
    for name in ("ALR_EMIT_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR", *KEYS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))   # Windows' Path.home() reads this
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


def _env(home: Path, config: Path | None = None) -> dict[str, str]:
    env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": os.environ.get("PATH", ""),
           "ALR_EMIT_HOME": str(home / "emit"), "ALR_EMIT_SINK": str(home / "records.jsonl")}
    if config is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config)
    return env


def _record(env) -> dict:
    return json.loads(otel_ctl.owned_path(env).read_text(encoding="utf-8"))


def _dump(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _stop(env, home) -> str:
    out = io.StringIO()
    assert otel_ctl.stop(env=env, home=home, out=out) == 0
    return out.getvalue()


def _status(env, home) -> list[str]:
    out = io.StringIO()
    otel_ctl.status(env=env, home=home, out=out)
    return out.getvalue().splitlines()


@pytest.fixture
def two(home, monkeypatch):
    """Two settings files on one state directory, each attached (A first, then B);
    stop_sink recorded, never a real signal: (env A, env B, path A, path B, stops)."""
    stops: list = []
    monkeypatch.setattr(otel_ctl, "stop_sink",
                        lambda env: stops.append(env) or "stopped the sink (pid 4242)")
    monkeypatch.setattr(otel_ctl, "MANAGED_SETTINGS_PATH", home / "managed" / "m.json")
    a_env, b_env = _env(home, home / "cfg-a"), _env(home, home / "cfg-b")
    a, b = home / "cfg-a" / "settings.json", home / "cfg-b" / "settings.json"
    want = otel_ctl.wanted(4318, TOKEN)
    otel_ctl.claim_settings(a_env, a, want)
    b.parent.mkdir()
    b.write_text(_dump({"env": {"OTEL_LOGS_EXPORTER": "console"}}), encoding="utf-8")
    otel_ctl.claim_settings(b_env, b, want)
    return a_env, b_env, a, b, stops


# --------------------------------------------------------------------------
# the record
# --------------------------------------------------------------------------

def test_the_record_is_version_2_one_entry_per_settings_file(two):
    a_env, b_env, a, b, _ = two
    want = otel_ctl.wanted(4318, TOKEN)
    assert otel_ctl.owned_path(a_env) == otel_ctl.owned_path(b_env)       # one state directory
    assert _record(a_env) == {"version": 2, "homes": {
        str(a): {"owned": want, "prior": {}, "created": True},
        str(b): {"owned": want, "prior": {"OTEL_LOGS_EXPORTER": "console"}, "created": False}}}


def test_a_version_1_record_reads_as_its_homes_and_is_written_back_as_version_2(home):
    env = _env(home)
    path = home / ".claude" / "settings.json"
    want = otel_ctl.wanted(4318, TOKEN)
    otel_ctl.claim_settings(env, path, want)        # makes the file and the state directory
    other = str(home / "cfg" / "settings.json")
    # what 0.1.x wrote: {path: owned}, "prior": {path: ...}, "created": [path]
    v1 = {str(path): want, other: {"OTEL_LOGS_EXPORTER": "otlp"},
          "prior": {str(path): {"OTEL_LOGS_EXPORTER": "console"}}, "created": [str(path)]}
    otel_ctl.owned_path(env).write_text(json.dumps(v1), encoding="utf-8")
    assert otel_ctl.load_owned(env) == {
        str(path): {"owned": want, "prior": {"OTEL_LOGS_EXPORTER": "console"}, "created": True},
        other: {"owned": {"OTEL_LOGS_EXPORTER": "otlp"}, "prior": {}, "created": False}}
    assert otel_ctl.restore_settings(env, path) == (
        [KEYS[0], KEYS[2], KEYS[3]], [], [KEYS[1]])
    assert json.loads(path.read_text(encoding="utf-8")) == {"env": {"OTEL_LOGS_EXPORTER": "console"}}
    assert _record(env) == {"version": 2, "homes": {
        other: {"owned": {"OTEL_LOGS_EXPORTER": "otlp"}, "prior": {}, "created": False}}}


def test_an_empty_version_1_record_reads_as_no_home(home):
    env = _env(home)
    otel.sink_token(env)
    otel_ctl.owned_path(env).write_text("{}", encoding="utf-8")
    assert otel_ctl.load_owned(env) == {}


def test_a_home_whose_four_keys_were_already_the_users_is_still_attached(home, monkeypatch):
    stops: list = []
    monkeypatch.setattr(otel_ctl, "stop_sink", lambda env: stops.append(env) or "stopped")
    a_env, b_env = _env(home, home / "cfg-a"), _env(home, home / "cfg-b")
    a, b = home / "cfg-a" / "settings.json", home / "cfg-b" / "settings.json"
    want = otel_ctl.wanted(4318, TOKEN)
    a.parent.mkdir()
    a.write_text(_dump({"env": dict(want)}), encoding="utf-8")      # all four already the user's
    assert otel_ctl.claim_settings(a_env, a, want) == ([], [])
    otel_ctl.claim_settings(b_env, b, want)
    assert _record(a_env)["homes"][str(a)] == {"owned": {}, "prior": {}, "created": False}
    assert "the sink keeps running" in _stop(b_env, home) and stops == []
    assert "stopped" in _stop(a_env, home) and len(stops) == 1
    assert json.loads(a.read_text(encoding="utf-8")) == {"env": dict(want)}     # the user's, kept


# --------------------------------------------------------------------------
# stop detaches one home; the last one stops the sink
# --------------------------------------------------------------------------

def test_stop_of_one_home_restores_only_its_keys_and_keeps_the_sink_for_the_other(two):
    a_env, b_env, a, b, stops = two
    b_before = b.read_bytes()
    said = _stop(a_env, home=Path(a_env["HOME"]))
    assert stops == []
    assert (f"alr otel stop: the sink keeps running: it still serves 1 other settings file, {b} "
            "(run alr otel stop with CLAUDE_CONFIG_DIR set to that file's directory to detach "
            "it, and keep the same --home, or none, as the start used)\n") in said
    assert f"removed {a}: alr otel start created it and it is now empty" in said
    assert not a.exists() and b.read_bytes() == b_before
    assert list(_record(a_env)["homes"]) == [str(b)]
    said = _stop(b_env, home=Path(b_env["HOME"]))
    assert len(stops) == 1 and "alr otel stop: stopped the sink (pid 4242)\n" in said
    assert "put back your own earlier value of OTEL_LOGS_EXPORTER" in said
    assert json.loads(b.read_text(encoding="utf-8")) == {"env": {"OTEL_LOGS_EXPORTER": "console"}}
    assert _record(a_env) == EMPTY


def test_stop_of_a_home_that_is_not_attached_leaves_the_others_and_the_sink(two):
    a_env, _, a, b, stops = two
    c_env = _env(Path(a_env["HOME"]), Path(a_env["HOME"]) / "cfg-c")
    said = _stop(c_env, home=Path(a_env["HOME"]))
    c = Path(a_env["HOME"]) / "cfg-c" / "settings.json"
    assert stops == []
    assert said.splitlines()[0] == (
        f"alr otel stop: {c} was not attached to the sink, so nothing was restored; the sink "
        f"still serves 2 other settings files, {a}, {b}")
    assert "no setting alr set is left to remove" not in said and "keeps running" not in said
    assert "restart claude" not in said
    assert sorted(_record(a_env)["homes"]) == sorted([str(a), str(b)])


def test_stop_with_no_home_attached_stops_the_sink_as_before(home, monkeypatch):
    stops: list = []
    monkeypatch.setattr(otel_ctl, "stop_sink", lambda env: stops.append(env) or "no sink")
    said = _stop(_env(home), home)
    assert len(stops) == 1 and "alr otel stop: no sink\n" in said


def test_plain_alr_otel_stop_with_several_homes_detaches_only_its_own(home, monkeypatch, capsys):
    # no --home and no CLAUDE_CONFIG_DIR: the OS user home's settings file is detached;
    # the sink keeps running for the CLAUDE_CONFIG_DIR one
    stops: list = []
    monkeypatch.setattr(otel_ctl, "stop_sink", lambda env: stops.append(env) or "stopped")
    monkeypatch.setenv("ALR_EMIT_HOME", str(home / "emit"))
    plain = home / ".claude" / "settings.json"
    moved = home / "cfg" / "settings.json"
    want = otel_ctl.wanted(4318, TOKEN)
    otel_ctl.claim_settings(dict(os.environ), plain, want)
    otel_ctl.claim_settings(dict(os.environ), moved, want)
    assert cli.main(["otel", "stop"]) == 0
    said = capsys.readouterr().out
    assert stops == [] and f"it still serves 1 other settings file, {moved}" in said
    assert not plain.exists() and moved.exists()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "cfg"))
    assert cli.main(["otel", "stop"]) == 0
    assert len(stops) == 1 and not moved.exists()


def test_the_otel_home_help_says_it_switches_the_state_directory(capsys):
    with pytest.raises(SystemExit):
        cli.main(["otel", "stop", "--help"])
    flat = " ".join(capsys.readouterr().out.split())
    assert ("it also switches to that home's own state directory (its own sink, token and "
            "record), so homes on different state directories never share a sink") in flat


def test_the_stop_help_says_what_it_does_with_several_settings_files(capsys):
    with pytest.raises(SystemExit):
        cli.main(["otel", "stop", "--help"])
    flat = " ".join(capsys.readouterr().out.split())
    assert "With no other settings file attached, it also stops the sink, as before." in flat
    assert ("the sink keeps running for them, and stop names them; run alr otel stop with each "
            "one's CLAUDE_CONFIG_DIR to detach it, and the last one stops the sink.") in flat


# --------------------------------------------------------------------------
# status lists the homes; start names the others
# --------------------------------------------------------------------------

def test_status_lists_every_attached_home_and_marks_its_own(two):
    a_env, _, a, b, _ = two
    lines = _status(a_env, Path(a_env["HOME"]))
    assert [line for line in lines if line.startswith("attached: ")] == sorted(
        [f"attached: {a} (this settings file)", f"attached: {b}"])
    assert "OTEL_LOGS_EXPORTER: set by alr" in lines


def test_status_with_no_home_attached_says_so_and_makes_nothing(home, monkeypatch):
    monkeypatch.setattr(otel_ctl, "MANAGED_SETTINGS_PATH", home / "managed" / "m.json")
    lines = _status(_env(home), home)
    assert "attached: no settings file (alr otel start attaches one)" in lines
    assert not (home / "emit").exists()


def test_start_for_a_second_home_reuses_the_sink_and_names_the_first(two, monkeypatch):
    a_env, b_env, a, b, _ = two
    monkeypatch.setattr(otel_ctl, "run_sink", lambda env, port, token: "the sink is already "
                        "running; not started again")
    c = Path(a_env["HOME"]) / "cfg-c" / "settings.json"
    out = io.StringIO()
    otel_ctl.start(env=_env(Path(a_env["HOME"]), c.parent), home=Path(a_env["HOME"]), out=out)
    said = out.getvalue()
    assert "alr otel start: the sink is already running; not started again\n" in said
    assert f"alr otel start: the sink also serves 2 other settings files, {a}, {b}\n" in said
    assert sorted(_record(a_env)["homes"]) == sorted([str(a), str(b), str(c)])


# --------------------------------------------------------------------------
# the record changes under its lock
# --------------------------------------------------------------------------

def _lock_is_held(env) -> bool:
    """True when another thread cannot take the record's lock at once."""
    from alr_emit.sink import SinkLockTimeout, exclusive_lock

    taken: list = []

    def attempt():
        try:
            with exclusive_lock(otel_ctl.owned_path(env).with_name(otel_ctl.RECORD_LOCK),
                                timeout=0):
                taken.append(True)
        except SinkLockTimeout:
            taken.append(False)

    other = threading.Thread(target=attempt)
    other.start()
    other.join()
    return taken == [False]


def test_each_write_of_the_record_is_made_under_its_lock(home, monkeypatch):
    env = _env(home)
    real = otel_ctl.save_owned
    held: list = []

    def save(env_, homes):
        held.append(_lock_is_held(env_))
        real(env_, homes)

    monkeypatch.setattr(otel_ctl, "save_owned", save)
    path = home / ".claude" / "settings.json"
    otel_ctl.claim_settings(env, path, otel_ctl.wanted(4318, TOKEN))
    otel_ctl.restore_settings(env, path)
    assert held == [True, True]


def test_start_runs_the_sink_and_attaches_under_one_hold_of_the_lock(home, monkeypatch):
    env = _env(home)
    seen: list = []
    monkeypatch.setattr(otel_ctl, "run_sink",
                        lambda env_, port, token: seen.append(_lock_is_held(env_)) or "ok")
    otel_ctl.start(env=env, home=home, out=io.StringIO(), port=4318)
    monkeypatch.setattr(otel_ctl, "stop_sink",
                        lambda env_: seen.append(_lock_is_held(env_)) or "stopped")
    _stop(env, home)
    assert seen == [True, True]


def test_two_homes_attached_at_once_from_two_threads_both_stay(home):
    env = _env(home)
    otel.sink_token(env)
    want = otel_ctl.wanted(4318, TOKEN)
    errors: list = []

    def attach(tag):
        try:
            for n in range(15):
                otel_ctl.claim_settings(env, home / f"{tag}{n}" / "settings.json", want)
        except BaseException as exc:            # kept: any error fails the test
            errors.append(exc)

    threads = [threading.Thread(target=attach, args=(t,)) for t in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(_record(env)["homes"]) == 30


def test_a_lock_held_too_long_refuses_and_changes_nothing(home, monkeypatch):
    from alr_emit.sink import exclusive_lock

    env = _env(home)
    otel.sink_token(env)
    monkeypatch.setattr(otel_ctl, "RECORD_WAIT_S", 0.05)
    path = home / ".claude" / "settings.json"
    lock = otel_ctl.owned_path(env).with_name(otel_ctl.RECORD_LOCK)
    ready, done = threading.Event(), threading.Event()

    def hold():
        with exclusive_lock(lock):
            ready.set()
            done.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        ready.wait(10)
        with pytest.raises(otel.SettingsRefused, match="another alr otel command has held"):
            otel_ctl.claim_settings(env, path, otel_ctl.wanted(4318, TOKEN))
    finally:
        done.set()
        holder.join()
    assert not path.exists() and not otel_ctl.owned_path(env).exists()


# --------------------------------------------------------------------------
# a REAL sink shared by two settings files (POSIX: the Windows round trip runs
# one home in test_otel_start_stop_status)
# --------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind((otel.LOOPBACK_V4, 0))
        return s.getsockname()[1]


@pytest.mark.skipif(not POSIX, reason="a real detached sink: POSIX here")
def test_a_real_sink_serves_two_homes_and_stops_with_the_last(home, monkeypatch):
    import signal
    import time

    monkeypatch.setattr(otel_ctl, "MANAGED_SETTINGS_PATH", home / "managed" / "m.json")
    port = _free_port()
    a_env, b_env = _env(home, home / "cfg-a"), _env(home, home / "cfg-b")
    pid_path = otel.pid_path(a_env)
    try:
        out = io.StringIO()
        otel_ctl.start(env=a_env, home=home, out=out, port=port)
        pid = otel.pid_file_state(pid_path)[1]["pid"]
        out = io.StringIO()
        otel_ctl.start(env=b_env, home=home, out=out, port=port)
        assert f"(pid {pid}); not started again" in out.getvalue()
        said = _stop(a_env, home)
        assert "the sink keeps running: it still serves 1 other settings file" in said
        assert otel.pid_file_state(pid_path)[0] == "alive"
        assert not (home / "cfg-a" / "settings.json").exists()
        said = _stop(b_env, home)
        assert f"alr otel stop: stopped the sink (pid {pid})\n" in said
        assert otel.pid_file_state(pid_path) == ("none", None)
        assert _record(a_env) == EMPTY
    finally:
        state, info = otel.pid_file_state(pid_path)
        if state == "alive" and info:              # the sink this test started
            os.kill(info["pid"], signal.SIGTERM)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and otel.pid_file_state(pid_path)[0] == "alive":
                time.sleep(0.05)
