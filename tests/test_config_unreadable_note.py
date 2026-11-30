"""The emitters' "config unreadable" note names the exception's class and
the config file, cleaned and cut, and never quotes a configured value."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

import pytest
from hostile_names import POSIX_ONLY_REASON, windows_can_hold

from alr_emit import display, paths, sink

MARK = "SEKRETVALUE"
HOSTILE = MARK + chr(0x1B) + "[2J" + chr(0x202E) + chr(0x2028) + chr(0x85) + chr(0)
NASTY_DIR = "cfg" + chr(0x1B) + "[31m" + chr(0x202E) + chr(0x200B) + "x"
# The same hidden characters less the control one: a directory Windows can hold.
LEGAL_NASTY_DIR = "cfg" + chr(0x202E) + chr(0x200B) + chr(0x2066) + "x"

CONFIGS = {
    # Unquoted: neither TOML reader takes it (the stdlib-free one quotes it back).
    "bad value": f"log_dir = {HOSTILE}\n",
    "bad line": f"{HOSTILE}\n",
    "wrong type": f'task_class = ["{MARK}"]\n',
    "not UTF-8": None,
}


def _hidden(text: str) -> list[str]:
    return [ch for ch in text if unicodedata.category(ch) in display.HIDDEN]


def _note(tmp_path: Path, monkeypatch, capsys, name: str, config_dir: str):
    root = tmp_path / config_dir
    if config_dir != "plain":
        # The test home guard refuses a watched variable (XDG_CONFIG_HOME among them)
        # that carries a control character, so the hostile directory reaches the note
        # as the project config's, found from the working directory, instead.
        (root / ".git").mkdir(parents=True)
        path, cwd, config_home = root / ".alr" / "config.toml", root, tmp_path / "trusting-config"
        # A project file applies only when trusted; this user trusts every one.
        (config_home / "openalr").mkdir(parents=True)
        (config_home / "openalr" / "config.toml").write_text('repo_settings = "trusted"\n',
                                                             encoding="utf-8")
    else:
        path, cwd, config_home = root / "openalr" / "config.toml", tmp_path, root
    path.parent.mkdir(parents=True)
    if CONFIGS[name] is None:
        path.write_bytes(b'log_dir = "' + MARK.encode() + bytes([0xFF]) + b'"\n')
    else:
        path.write_text(CONFIGS[name], encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    assert sink.resolve_sink_path(cwd=cwd) == paths.default_records_path()
    return path, capsys.readouterr().err


@pytest.mark.parametrize("config_dir", [
    "plain", LEGAL_NASTY_DIR,
    pytest.param(NASTY_DIR, marks=pytest.mark.skipif(
        not windows_can_hold(NASTY_DIR) and os.name == "nt", reason=POSIX_ONLY_REASON))])
@pytest.mark.parametrize("name", sorted(CONFIGS))
def test_the_note_names_the_class_and_the_file_only(tmp_path, monkeypatch, capsys, name,
                                                     config_dir):
    path, err = _note(tmp_path, monkeypatch, capsys, name, config_dir)
    lines = [line for line in err.splitlines() if "config unreadable" in line]
    if config_dir != "plain" and name == "wrong type":
        # A repository's value of the wrong type is refused, that key only:
        # the file is read, so there is nothing unreadable to note.
        assert lines == [] and MARK not in err
        return
    assert len(lines) == 1 and err.endswith("\n")
    line = lines[0]
    assert MARK not in err
    assert _hidden(line) == []
    if config_dir != "plain":
        # A repository's file never fails the load: it is set aside, the user's
        # config (here, the defaults) stays in force, and the note says so.
        assert line.startswith("alr-emit: project config unreadable (")
        assert line.endswith("); its settings ignored")
        detail = line.split("config unreadable (", 1)[1].rsplit("); its settings", 1)[0]
        where = display.clean(str(path))
        room = 64 - len("ConfigError in ")
        assert detail == "ConfigError in " + (
            where if len(where) <= room else "..." + where[-(room - 3):])
        return
    detail = line.split("config unreadable (", 1)[1].rsplit("); using ", 1)[0]
    assert len(detail) <= display.NOTE_DETAIL_MAX_CHARS == 64
    where = display.clean(str(path))
    room = 64 - len("ConfigError in ")
    # cut from the front of the file name, so the file's own name stays
    expected = "ConfigError in " + (where if len(where) <= room else "..." + where[-(room - 3):])
    assert detail == expected and detail.endswith("config.toml")
    assert line.endswith("; using " + display.clean(str(paths.default_records_path())))


def test_the_detail_of_an_error_with_no_file_is_its_class():
    assert display.exception_detail(ValueError(HOSTILE)) == "ValueError"
    name = "/x/" + NASTY_DIR + "y" * 200 + "/config.toml"
    detail = display.exception_detail(OSError(5, HOSTILE, name))      # its message is never shown
    assert detail == "OSError in ..." + display.clean(name)[-(64 - len("OSError in ...")):]
    assert len(detail) == 64 and detail.endswith("y/config.toml")
    assert MARK not in detail and _hidden(detail) == []
