"""``alr check``'s config lines: an environment refusal names no file, a
named-file check with ``--home`` is checked, and ``alr check --home DIR``
lists DIR's refusals, never those of the directory it runs in."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit.viewer import cli as viewer_cli

README = Path(__file__).resolve().parents[1] / "MANUAL.md"
ALR_VARS = ("ALR_EMIT_SINK", "ALR_LOG_DIR", "ALR_TRANSMIT", "ALR_DESTINATION",
            "ALR_PROVIDER", "ALR_CREDENTIAL_LABEL", "ALR_CREDENTIAL_KIND",
            "ALR_CREDENTIAL_ID", "ALR_TASK_CLASS", "ALR_PROFILE")
BAD_CLASS = "Not A Class!"


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = viewer_cli.main(list(argv), out=out)
    return code, out.getvalue()


def _config_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("config: ")]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A process home with its own user config, a clone whose project file
    sets a refused key, a second home DIR whose user config holds a refused
    value, and an empty record file. Returns (clone, DIR, DIR's config, records)."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ALR_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    (tmp_path / "cfg" / "openalr").mkdir(parents=True)
    (tmp_path / "cfg" / "openalr" / "config.toml").write_text(
        'provider = "acme"\nrepo_settings = "trusted"\n', encoding="utf-8")
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    (clone / ".alr" / "config.toml").write_text(
        'log_dir = "inside-the-clone"\nprofile = "managed"\n', encoding="utf-8")
    other = tmp_path / "other-home"
    other_cfg = other / ".config" / "openalr" / "config.toml"
    other_cfg.parent.mkdir(parents=True)
    other_cfg.write_text(f'task_class = "{BAD_CLASS}"\n', encoding="utf-8")
    records = tmp_path / "records.jsonl"
    records.write_text("", encoding="utf-8")
    return clone, other, other_cfg, records


def test_an_environment_refusal_names_no_file(machine, monkeypatch):
    clone, _other, _cfg, records = machine
    monkeypatch.chdir(clone)
    monkeypatch.setenv("ALR_PROFILE", "managed")
    code, text = _alr("check", "--hermes-home", str(clone / "no-hermes"), str(records))
    assert code == 0, text
    assert ("config: profile = 'managed' from env: refused (provisioned config only)"
            in _config_lines(text)), text


def test_the_readme_gives_the_environment_form_and_the_checked_rule():
    text = README.read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("| `config` |"))
    assert "`config: <key> = <value> from env: refused (<reason>)`" in row
    assert "A refusal from the environment has no file" in row
    assert ("`checked` is false for a check of named files with neither `--home` nor "
            "`--hermes-home` (it reads no config), and true when either is given") in row
    assert "Neither reads the project file of the directory you run `alr` in" in row


def test_a_named_file_check_with_home_is_checked(machine, monkeypatch):
    clone, other, _cfg, records = machine
    monkeypatch.chdir(clone)
    doc = json.loads(_alr("check", str(records), "--home", str(other), "--json")[1])
    assert doc["config"]["checked"] is True
    doc = json.loads(_alr("check", str(records), "--json")[1])
    assert doc["config"] == {"checked": False, "lines": []}


def test_check_home_lists_that_homes_refusals_not_the_working_directorys(machine, monkeypatch):
    clone, other, other_cfg, records = machine
    monkeypatch.chdir(clone)
    # With no home named the clone's own refusals are listed (the machine check).
    _code, here = _alr("check")
    assert any(line.startswith("warning: project config ") for line in here.splitlines()), here
    code, text = _alr("check", str(records), "--home", str(other))
    lines = _config_lines(text)
    assert code == 0, text
    assert not any(" from project" in line for line in lines), lines
    want = (f"config: task_class = {cf.attempt_text(BAD_CLASS)} from user ({other_cfg}): "
            f"refused ({cf.refusal_reason('task_class')})")
    assert lines == [want], lines
    doc = json.loads(_alr("check", str(records), "--home", str(other), "--json")[1])
    assert doc["config"] == {"checked": True, "lines": [want]}


def test_check_hermes_home_lists_no_refusal_of_the_working_directory(machine, monkeypatch):
    clone, _other, _cfg, records = machine
    monkeypatch.chdir(clone)
    monkeypatch.setenv("ALR_PROFILE", "managed")
    env_line = "config: profile = 'managed' from env: refused (provisioned config only)"
    code, text = _alr("check", str(records), "--hermes-home", str(clone / "no-hermes"))
    lines = _config_lines(text)
    assert code == 0, text
    assert not any(" from project" in line for line in lines), lines
    assert [line for line in lines if "refused" in line] == [env_line], lines
    # and each value set outside the defaults, with its source (none from a project)
    assert lines[1:] == ["config: provider = 'acme'  (user)",
                         "config: repo_settings = 'trusted'  (user)"], lines
    doc = json.loads(_alr("check", str(records), "--hermes-home", str(clone / "no-hermes"),
                          "--json")[1])
    assert doc["config"] == {"checked": True, "lines": lines}


def test_the_readme_gives_the_hermes_home_rule():
    text = README.read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("| `config` |"))
    assert ("With `--hermes-home DIR` and no `--home`, they are your own user config's "
            "and the environment's.") in row
