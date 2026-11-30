"""``/alr-plan``'s file on each harness, through the kit's owned-file planners.

``alr install`` plans and writes it, a second install changes nothing,
``alr uninstall`` removes it, ``--purge`` leaves nothing, and ``alr check``
reports it as it reports the kit's other files. Always a scratch home; nothing
here starts a process (Hermes's own CLI is never reached: no Hermes is on PATH,
and its plans are applied with ``kit.apply``).
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fake_hermes import hermes_home_of, profile_layout

import alr_emit
from alr_emit import kit, plan_interview, purge
from alr_emit.viewer import cli

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CLAUDE_FILE = PACKAGE_ROOT / "plugins" / "claude-code" / "commands" / "alr-plan.md"
VERSION = alr_emit.__version__


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "home" / ".alr-emit" / "records.jsonl"))
    # no Hermes anywhere: nothing here may start one
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def files_of(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def plan_file(name: str, home: Path) -> Path:
    if name == "claude-code":
        return home / ".claude" / "commands" / "alr-plan.md"
    if name == "grok":
        return home / ".grok" / "skills" / "alr-plan" / "SKILL.md"
    return hermes_home_of(home) / "skills" / "alr-plan" / "SKILL.md"


def expected(name: str) -> str:
    return {"claude-code": plan_interview.claude_command,
            "grok": plan_interview.grok_skill,
            "hermes": lambda: plan_interview.hermes_skill(VERSION)}[name]()


def install(name: str, home: Path, yes: bool = True) -> str:
    """``alr install <name>``; Hermes's plan (which would run Hermes's own CLI) is
    applied file by file instead, as its owned-file planners give it."""
    if name != "hermes":
        code, out = run("install", name, "--home", str(home), *(["--yes"] if yes else []))
        assert code == 0, out
        return out
    plan = kit.get("hermes").install(home)
    out = "\n".join([*(f"{c.path}: {c.summary}" for c in plan.changes), *plan.notes])
    if yes:
        kit.apply(plan)
    return out


# ------------------------------------------------------------- the file itself

def test_the_shipped_claude_code_file_is_the_render():
    # the one body: the committed command file is exactly what plan_interview renders
    assert CLAUDE_FILE.read_text(encoding="utf-8") == plan_interview.claude_command()


def test_alr_plan_is_installed_as_a_file_but_is_no_hook_command():
    assert "alr-plan" in kit.CLAUDE_COMMAND_FILES
    assert "alr-plan" not in kit.INSTALLED_COMMANDS and "alr-plan" not in kit.CLAUDE_COMMANDS
    assert kit.GROK_PLAN_SKILL == ".grok/skills/alr-plan/SKILL.md"
    assert kit.HERMES_PLAN_SKILL == "skills/alr-plan/SKILL.md"


# ------------------------------------------------------------- install, twice, uninstall

@pytest.mark.parametrize("name", ("claude-code", "grok", "hermes"))
def test_install_plans_then_writes_the_alr_plan_file(home, name):
    path = plan_file(name, home)
    out = install(name, home, yes=False)
    assert str(path) in out and "add the kit's own file" in out, out
    assert not path.exists()                                  # the preview wrote nothing
    install(name, home)
    assert path.read_text(encoding="utf-8") == expected(name)


@pytest.mark.parametrize("name", ("claude-code", "grok", "hermes"))
def test_a_second_install_changes_nothing(home, name):
    install(name, home)
    before = files_of(home)
    out = install(name, home)
    assert f"{plan_file(name, home)}: already installed" in out, out
    assert files_of(home) == before                           # no write, no backup copy


@pytest.mark.parametrize("name", ("claude-code", "grok", "hermes"))
def test_uninstall_removes_it_and_the_directories_it_made(home, name):
    install(name, home)
    path = plan_file(name, home)
    code, out = run("uninstall", name, "--home", str(home), "--yes")
    assert code == 0, out
    assert not path.exists()
    if name != "claude-code":
        assert not path.parent.exists() and not path.parent.parent.exists()   # skills/alr-plan
    assert files_of(home) == {}


@pytest.mark.parametrize("name", ("claude-code", "grok", "hermes"))
def test_uninstall_purge_leaves_nothing(home, name, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    monkeypatch.delenv("ALR_EMIT_SINK")         # the purge reads the default record file
    sink = home / ".alr-emit" / "records.jsonl"
    sink.parent.mkdir()
    harness = purge.record_names(name)[0]
    sink.write_text(json.dumps({"alr_schema": "alr/0.1", "harness": harness}) + "\n",
                    encoding="utf-8")
    install(name, home)
    assert plan_file(name, home).is_file()
    code, out = run("uninstall", name, "--home", str(home), "--purge", "--yes")
    assert code == 0 and "records deleted" in out, out
    assert files_of(home) == {}, files_of(home)


def test_a_user_file_of_that_name_is_left_alone(home):
    path = plan_file("grok", home)
    path.parent.mkdir(parents=True)
    path.write_text("my own skill\n", encoding="utf-8")
    out = install("grok", home)
    assert "left alone" in out and path.read_text(encoding="utf-8") == "my own skill\n"
    run("uninstall", "grok", "--home", str(home), "--yes")
    assert path.read_text(encoding="utf-8") == "my own skill\n"


# ------------------------------------------------------------- where the files go

def test_grok_skill_goes_beside_the_hook_file_and_grok_home_is_only_noted(home, monkeypatch,
                                                                           tmp_path):
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "elsewhere"))
    out = install("grok", home)
    assert "$GROK_HOME is set" in out
    assert (home / kit.GROK_HOOK_FILE).is_file() and plan_file("grok", home).is_file()
    assert not (tmp_path / "elsewhere").exists()


def test_hermes_skill_goes_into_a_named_hermes_home(home, tmp_path):
    named = tmp_path / "named-hermes"
    named.mkdir()
    harness = kit.get("hermes", hermes_home=named)
    kit.apply(harness.install(home))
    skill = named / "skills" / "alr-plan" / "SKILL.md"
    assert skill.read_text(encoding="utf-8") == expected("hermes")
    assert not (home / ".hermes").exists()
    again = harness.install(home)
    assert not again.changes and f"{skill}: already installed" in again.notes
    kit.apply(harness.uninstall(home))
    assert not list(named.iterdir()) and files_of(home) == {}


def test_an_older_hermes_skill_the_kit_wrote_is_refreshed(home, monkeypatch):
    install("hermes", home)
    skill = plan_file("hermes", home)
    monkeypatch.setattr(alr_emit, "__version__", "9.9.9")
    plan = kit.get("hermes").install(home)
    change = next(c for c in plan.changes if c.path == skill)
    assert change.summary == "refresh the kit's file from an older install"
    kit.apply(plan)
    assert skill.read_text(encoding="utf-8") == plan_interview.hermes_skill("9.9.9")


# ------------------------------------------------------------- alr check

@pytest.mark.parametrize("name", ("claude-code", "grok"))
def test_check_reports_the_alr_plan_file_as_it_reports_the_kits_other_files(home, name):
    # Claude Code's command files and Grok's hook file are not records: alr check
    # says nothing of them, so it says nothing of /alr-plan's file either
    before = run("check", "--home", str(home))
    install(name, home)
    assert run("check", "--home", str(home)) == before
    plan_file(name, home).unlink()
    assert run("check", "--home", str(home)) == before


def _hermes_lines(home: Path) -> list[str]:
    _, out = run("check", "--home", str(home))
    return [line for line in out.splitlines() if "hermes: " in line]


def test_check_names_a_missing_hermes_skill_the_install_wrote(home):
    install("hermes", home)
    lines = _hermes_lines(home)
    assert lines and not any("alr-plan" in line for line in lines), lines
    skill = plan_file("hermes", home)
    skill.unlink()
    missing = [line for line in _hermes_lines(home) if "alr-plan" in line]
    assert missing == [f"problem: hermes: the /alr-plan skill {skill} is missing, so Hermes "
                       "does not offer /alr-plan; recover with: alr install hermes --yes"]


def test_check_is_silent_on_a_hermes_skill_the_kit_never_wrote(home):
    install("hermes", home)
    state_path = kit.paths.kit_dir(home) / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state = {k: v for k, v in state.items() if "alr-plan" not in k}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    plan_file("hermes", home).unlink()
    assert not any("alr-plan" in line for line in _hermes_lines(home))
