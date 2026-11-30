"""``alr otel-env`` writes Claude Code's telemetry settings for the sink (its
token in the endpoint) to a 0600 file, atomically and never through a link,
and prints the file's path and the line to source it, never the token."""

from __future__ import annotations

import os
import shlex
import socket
import stat
from pathlib import Path

import pytest

from alr_emit import otel
from alr_emit.viewer import cli

LB = socket.inet_ntoa(b"\x7f\x00\x00\x01")
POSIX = os.name == "posix"
KEYS = ("CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER",
        "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT")


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    return tmp_path


def _settings(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line:
            continue
        assert line.startswith("export "), line
        key, _, value = line[len("export "):].partition("=")
        out[key] = value
    return out


def test_it_writes_the_four_settings_with_the_token_in_the_endpoint(home, capsys):
    old = os.umask(0)
    try:
        assert cli.main(["otel-env"]) == 0
    finally:
        os.umask(old)
    seen = capsys.readouterr()
    path = otel.env_path()
    assert path == home / "emit" / "state" / "otel" / "otel.env"
    token = otel.sink_token(create=False)          # made by the command, as the sink would
    assert token and len(token) >= 24
    values = _settings(path)
    assert tuple(values) == KEYS
    assert values["CLAUDE_CODE_ENABLE_TELEMETRY"] == "1"
    assert values["OTEL_LOGS_EXPORTER"] == "otlp"
    assert values["OTEL_EXPORTER_OTLP_LOGS_PROTOCOL"] == "http/json"
    assert values["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] == otel.endpoint(LB, 4318, token)
    assert values["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] == f"http://{LB}:4318/{token}/v1/logs"
    if POSIX:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(otel.token_path().stat().st_mode) == 0o600
    # the path and the line that loads it; never the token
    assert token not in seen.out and token not in seen.err
    assert str(path) in seen.out
    assert f". {shlex.quote(str(path))}" in seen.out     # quoted where the path needs it
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def test_the_endpoint_is_the_one_the_sink_serves(home, capsys):
    assert cli.main(["otel-env"]) == 0
    token = otel.sink_token(create=False)
    url = _settings(otel.env_path())["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"]
    server = otel.make_server("localhost", 0, otel.Spool(home / "spool"), token=token)
    try:
        host, port = server.server_address[:2]
        assert url == otel.endpoint(host, 4318, token)
    finally:
        server.server_close()


def test_an_existing_token_is_kept(home, capsys):
    first = otel.sink_token()
    assert cli.main(["otel-env"]) == 0
    assert otel.sink_token(create=False) == first
    assert first in _settings(otel.env_path())["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"]


def test_a_wider_file_of_yours_is_replaced_by_a_0600_one(home, capsys):
    target = home / "mine.env"
    target.write_bytes(b"old\n")
    if POSIX:
        os.chmod(target, 0o644)
    assert cli.main(["otel-env", "--file", str(target)]) == 0
    assert tuple(_settings(target)) == KEYS
    if POSIX:
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_link_at_the_path_is_refused_and_its_target_untouched(home, capsys):
    outside = home / "outside.txt"
    outside.write_bytes(b"untouched\n")
    link = home / "link.env"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert cli.main(["otel-env", "--file", str(link)]) == 1
    assert outside.read_bytes() == b"untouched\n"
    assert os.path.islink(link)
    err = capsys.readouterr().err
    assert "not a regular file" in err
    token = otel.sink_token(create=False)
    assert token and token not in err


def test_a_dangling_link_is_refused_and_creates_nothing(home, capsys):
    missing = home / "nowhere" / "made.env"
    link = home / "dangling.env"
    try:
        os.symlink(missing, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert cli.main(["otel-env", "--file", str(link)]) == 1
    assert not missing.exists() and not missing.parent.exists()


def test_a_linked_settings_directory_is_refused_and_its_target_untouched(home, capsys):
    outside = home / "outside-dir"
    outside.mkdir()
    if POSIX:
        os.chmod(outside, 0o755)
    linked = otel.env_path().parent
    linked.parent.mkdir(parents=True)
    try:
        os.symlink(outside, linked, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert cli.main(["otel-env"]) == 1
    assert os.path.islink(linked)
    assert list(outside.iterdir()) == []            # no settings file, no token made there
    if POSIX:
        assert stat.S_IMODE(outside.stat().st_mode) == 0o755
    err = capsys.readouterr().err
    assert "symbolic link" in err


def test_a_linked_state_directory_is_refused_and_its_target_untouched(home, capsys):
    outside = home / "outside-state"
    outside.mkdir()
    if POSIX:
        os.chmod(outside, 0o755)
    linked = otel.env_path().parent.parent          # <state> itself, one level up
    linked.parent.mkdir(parents=True)
    try:
        os.symlink(outside, linked, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert otel.settings_dir_chain() == (home / "emit", linked, linked / "otel")
    assert cli.main(["otel-env"]) == 1
    assert os.path.islink(linked)
    assert list(outside.iterdir()) == []            # no otel/, no settings file, no token
    if POSIX:
        assert stat.S_IMODE(outside.stat().st_mode) == 0o755
    err = capsys.readouterr().err
    assert "symbolic link" in err and str(linked) in err


def _link_dir(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


def test_a_linked_alr_emit_home_is_refused_and_its_target_untouched(monkeypatch, tmp_path, capsys):
    """The state root is named from ALR_EMIT_HOME (``<it>/state``): a link there is on the
    chain too, refused with the same note, and nothing is made in its target."""
    outside = tmp_path / "outside-home"
    outside.mkdir()
    linked = tmp_path / "emit-link"
    _link_dir(linked, outside)
    monkeypatch.setenv("ALR_EMIT_HOME", str(linked))
    assert otel.settings_dir_chain() == (linked, linked / "state", linked / "state" / "otel")
    assert cli.main(["otel-env"]) == 1
    assert os.path.islink(linked) and list(outside.iterdir()) == []
    err = capsys.readouterr().err
    assert "symbolic link" in err and str(linked) in err


def test_a_linked_xdg_state_home_is_refused_and_its_target_untouched(monkeypatch, tmp_path,
                                                                     capsys):
    outside = tmp_path / "outside-xdg"
    outside.mkdir()
    linked = tmp_path / "xdg-link"
    _link_dir(linked, outside)
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(linked))
    assert otel.settings_dir_chain() == (linked, linked / "openalr", linked / "openalr" / "otel")
    assert cli.main(["otel-env"]) == 1
    assert list(outside.iterdir()) == []
    err = capsys.readouterr().err
    assert "symbolic link" in err and str(linked) in err


def test_with_no_variable_the_chain_starts_at_the_state_root(monkeypatch, tmp_path):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".local" / "state" / "openalr"
    assert otel.settings_dir_chain() == (root, root / "otel")


def test_a_dangling_linked_settings_directory_is_refused(home, capsys):
    linked = otel.env_path().parent
    linked.parent.mkdir(parents=True)
    missing = home / "nowhere"
    try:
        os.symlink(missing, linked, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    assert cli.main(["otel-env"]) == 1
    assert not missing.exists()


def test_a_directory_at_the_path_is_refused(home, capsys):
    target = home / "a-dir"
    target.mkdir()
    assert cli.main(["otel-env", "--file", str(target)]) == 1
    assert target.is_dir() and not list(target.iterdir())


def test_another_users_file_is_refused(home, capsys, monkeypatch):
    if not POSIX:
        pytest.skip("POSIX ownership")
    target = home / "theirs.env"
    target.write_bytes(b"theirs\n")
    mine = os.getuid()
    monkeypatch.setattr(otel, "_my_uid", lambda: mine + 1)
    assert cli.main(["otel-env", "--file", str(target)]) == 1
    assert target.read_bytes() == b"theirs\n"
    assert "another user" in capsys.readouterr().err


def test_a_token_file_holding_shell_syntax_is_refused(home, capsys):
    path = otel.token_path()
    otel.private_dir(path.parent)
    hostile = "abcdefghijklmnop$(touch pwned)" + chr(0x1B) + "[31m"
    path.write_bytes(hostile.encode("utf-8"))
    assert cli.main(["otel-env"]) == 1
    seen = capsys.readouterr()
    assert not otel.env_path().exists()
    assert "touch pwned" not in seen.err and chr(0x1B) not in seen.err
    assert "does not hold a token alr made" in seen.err


def test_a_token_file_that_is_not_utf8_is_refused_by_its_name(home, capsys):
    path = otel.token_path()
    otel.private_dir(path.parent)
    path.write_bytes(b"\xff\xfe" + b"x" * 30)
    assert cli.main(["otel-env"]) == 1
    assert "is not UTF-8 text" in capsys.readouterr().err
    assert not otel.env_path().exists()


def test_a_hostile_file_name_is_shown_clean(home, capsys):
    if not POSIX:
        pytest.skip("control characters in a file name: POSIX only")
    target = home / ("bad" + chr(0x1B) + "]0;x" + chr(7) + ".env")
    assert cli.main(["otel-env", "--file", str(target)]) == 0
    out = capsys.readouterr().out
    assert chr(0x1B) not in out and chr(7) not in out
    assert tuple(_settings(target)) == KEYS


def test_the_sink_names_the_command_in_its_listening_line(home, capsys, monkeypatch):
    def _interrupted(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(otel._BoundedServer, "serve_forever", _interrupted)
    assert cli.main(["otel-sink", "--port", "0"]) == 0
    assert "'alr otel-env'" in capsys.readouterr().out


def test_the_readme_uses_the_command_not_a_hand_copy():
    text = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = text.split("## Per-turn cost for Claude Code: `alr otel-sink`", 1)[1]
    section = section.split("\n## ", 1)[0]
    assert "umask 077" not in section
    assert "> otel.env" not in section
    assert "\nalr otel-env " in section
    assert "It never prints the token" in section
    assert "never prints the token" in section
