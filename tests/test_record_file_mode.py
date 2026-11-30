"""``record_file_mode`` ("0600" or "0640", user or provisioned config only):
alr creates the record file with that mode, its new directories without group
or world write, and never makes it world-readable. ``alr check`` reports an
existing record file looser than the setting and never changes it. On Windows
the key is accepted and has no effect.

Everything runs in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import io
import os
import stat
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit import sink
from alr_emit.viewer import cli as viewer_cli

POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")


@pytest.fixture
def where(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state")}
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    logs = tmp_path / "logs" / "deeper"
    old = os.umask(0o022)
    yield env, user, logs
    os.umask(old)


def _write_user(user: Path, logs: Path, mode: str | None) -> None:
    lines = [f"log_dir = '{logs}'"]
    if mode is not None:
        lines.append(f'record_file_mode = "{mode}"')
    user.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


@POSIX
@pytest.mark.parametrize("mode, file_mode, dir_mode", [
    (None, 0o600, 0o700), ("0600", 0o600, 0o700), ("0640", 0o640, 0o750)])
def test_a_new_record_file_has_the_configured_mode(where, mode, file_mode, dir_mode):
    env, user, logs = where
    _write_user(user, logs, mode)
    s = sink.JsonlSink()
    assert s.path == logs / "records.jsonl"
    s({"probe": 1})
    assert stat.S_IMODE(os.stat(s.path).st_mode) == file_mode
    for d in (logs, logs.parent):
        assert stat.S_IMODE(os.stat(d).st_mode) == dir_mode, d


@pytest.mark.parametrize("bad", ["0644", "0666", "0604", "600", "0o640", "", "0640 "])
def test_any_other_value_is_a_config_error_naming_the_two(where, bad):
    env, user, logs = where
    _write_user(user, logs, bad)
    with pytest.raises(cf.ConfigError, match='must be "0600" or "0640"'):
        cf.load_config(None, env)
    assert cf.user_record_file_mode(env) == 0o600          # the file is never looser


@pytest.fixture(params=["stdlib", "minimal"])
def reader(request, monkeypatch):
    """Each TOML reader: stdlib ``tomllib`` (3.11+) and the minimal one Python 3.10 uses."""
    if request.param == "stdlib" and cf._tomllib is None:
        pytest.skip("no tomllib on this Python")
    if request.param == "minimal":
        monkeypatch.setattr(cf, "_tomllib", None)
    return request.param


# Unquoted values: the natural 0640 and 0600 (a leading-zero integer, which TOML
# refuses), and spellings tomllib reads as a float, a date or a table.
UNQUOTED = ["0640", "0600", "00", "640.0", "6.4e2", "1e3", "inf", "nan", "1979-05-27",
            "{ a = 1 }"]


@pytest.mark.parametrize("bad", UNQUOTED)
def test_an_unquoted_value_names_the_two_values_in_quotes_on_every_reader(where, reader, bad):
    env, user, logs = where
    user.write_bytes(f"log_dir = '{logs}'\nrecord_file_mode = {bad}\n".encode())
    with pytest.raises(cf.ConfigError) as caught:
        cf.load_config(None, env)
    message = str(caught.value)
    assert '"0600"' in message and '"0640"' in message, message
    assert "quote" in message, message
    assert cf.user_record_file_mode(env) == 0o600          # fails closed


@pytest.mark.parametrize("text", ["v = 0640\n", "v = 00\n", "v = -01\n", "v = 0_1\n"])
def test_a_leading_zero_decimal_is_refused_as_tomllib_refuses_it(text):
    with pytest.raises(cf.ConfigError):
        cf.parse_toml_minimal(text)
    if cf._tomllib is not None:
        with pytest.raises(cf._tomllib.TOMLDecodeError):
            cf._tomllib.loads(text)


@pytest.mark.parametrize("text, want", [("v = 0\n", 0), ("v = -0\n", 0), ("v = 640\n", 640),
                                        ("v = 1_000\n", 1000), ("v = +10\n", 10)])
def test_a_decimal_without_a_leading_zero_still_reads_as_in_tomllib(text, want):
    assert cf.parse_toml_minimal(text) == {"v": want}
    if cf._tomllib is not None:
        assert cf._tomllib.loads(text) == {"v": want}


def test_a_number_is_refused_too(where):
    env, user, logs = where
    user.write_bytes(b"record_file_mode = 640\n")
    with pytest.raises(cf.ConfigError, match="record_file_mode"):
        cf.load_config(None, env)


def test_only_the_user_config_sets_it(where, tmp_path):
    env, user, logs = where
    _write_user(user, logs, None)
    c = cf.load_config(None, dict(env, ALR_RECORD_FILE_MODE="0640"),
                       flags={"record_file_mode": "0640"})
    assert c.values["record_file_mode"] == "0600"
    assert {(k, s) for k, _v, s in c.refused} == {("record_file_mode", "env"),
                                                  ("record_file_mode", "flag")}
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    (clone / ".alr" / "config.toml").write_bytes(b'record_file_mode = "0640"\n')
    user.write_bytes(user.read_bytes() + b'repo_settings = "trusted"\n')
    c = cf.load_config(clone, env)
    assert c.values["record_file_mode"] == "0600"
    assert ("record_file_mode", "0640", "project") in c.refused
    assert cf.scope_of("record_file_mode") == cf.SCOPE_PERSONAL


@POSIX
def test_alr_check_reports_a_looser_file_and_never_changes_it(where):
    env, user, logs = where
    _write_user(user, logs, "0600")
    logs.mkdir(parents=True)
    records = logs / "records.jsonl"
    records.write_bytes(b"")
    os.chmod(records, 0o644)
    out = io.StringIO()
    assert viewer_cli.main(["check"], out=out) == 0
    want = (f"warning: record file .../{logs.name}/records.jsonl is mode 0644, looser than "
            "record_file_mode 0600; alr does not change it (chmod 600 it to match)")
    assert want in out.getvalue().splitlines()
    assert str(records) not in out.getvalue()
    assert stat.S_IMODE(os.stat(records).st_mode) == 0o644
    # appending keeps an existing file's mode too
    sink.JsonlSink()({"probe": 1})
    assert stat.S_IMODE(os.stat(records).st_mode) == 0o644
    # a file at or under the setting is not reported
    os.chmod(records, 0o600)
    out = io.StringIO()
    viewer_cli.main(["check"], out=out)
    assert "record file" not in out.getvalue()
    _write_user(user, logs, "0640")
    os.chmod(records, 0o640)
    out = io.StringIO()
    viewer_cli.main(["check"], out=out)
    assert "record file" not in out.getvalue()


@pytest.mark.skipif(os.name != "nt", reason="the Windows behaviour")
def test_on_windows_the_key_is_accepted_and_has_no_effect(where):
    env, user, logs = where
    _write_user(user, logs, "0640")
    assert cf.load_config(None, env).values["record_file_mode"] == "0640"
    sink.JsonlSink()({"probe": 1})
    assert viewer_cli.record_mode_lines(cf.load_config(None, env), env) == []
