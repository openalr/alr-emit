"""``alr install`` over an older kit's wiring (rc-0.1a) refreshes it to this version's.

The rc-0.1a wiring is made here with rc-0.1a's own hook shapes and file
list, through the same planners an rc-0.1a ``alr install --yes`` ran, so
the kit's state matches what such an install left behind.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import alr_emit
import pytest
from alr_emit import kit
from alr_emit.viewer import cli
from fake_hermes import hermes_home_of, hermes_left, profile_layout

PLUGINS = Path(kit.__file__).resolve().parent.parent / "plugins"

# rc-0.1a (0.1.0): the UserPromptExpansion matcher named
# alr-tag only, one stub, and no Grok SubagentStart.
OLD_CLAUDE_EVENTS = {
    **kit.CLAUDE_EVENTS,
    "UserPromptExpansion": (kit.hook_command("claude-code-tag"), "alr-tag"),
}
OLD_GROK_EVENTS = {e: spec for e, spec in kit.GROK_EVENTS.items() if e != "SubagentStart"}


def old_grok_file() -> dict[str, str]:
    value = {"hooks": {event: [{"hooks": [{"type": "command", "command": command,
                                           "timeout": timeout}]}]
                       for event, (command, timeout) in OLD_GROK_EVENTS.items()}}
    return {kit.GROK_HOOK_FILE: json.dumps(value, indent=2) + "\n"}


def old_hermes_files(rel: str = kit.HERMES_PLUGIN) -> dict[str, str]:
    """rc-0.1a's plugin: another __init__.py, and a plugin.yaml without the
    python_dependencies rc-0.1c added, at ``rel`` under the home."""
    files = kit.plugin_files("hermes", rel, kit.HERMES_FILES)()

    def old(path: str, text: str) -> str:
        if path.endswith("__init__.py"):
            return "# rc-0.1a plugin\n"
        if path.endswith("plugin.yaml"):
            return text.split("# Hermes's package manager installs")[0]
        return text

    return {path: old(path, text) for path, text in files.items()}


def hermes_plugin_bytes(name: str) -> bytes:
    data = (PLUGINS / "hermes" / name).read_bytes()
    if name != "plugin.yaml":
        return data
    return kit.pin_plugin_yaml(data.decode("utf-8"), alr_emit.__version__).encode("utf-8")


OLD = {
    "claude-code": kit.combined(
        "claude-code",
        kit.json_hook_plans("claude-code", ".claude/settings.json", OLD_CLAUDE_EVENTS),
        kit.owned_file_plans("claude-code", kit.plugin_files(
            "claude-code/commands", ".claude/commands", ("alr-tag.md",)))),
    "grok": kit.owned_file_plans("grok", old_grok_file),
}


def hermes_plugin_of(home: Path) -> Path:
    """The plugin directory in the Hermes home the kit installs into on this platform
    (``<home>/.hermes`` off Windows, LOCALAPPDATA's hermes under the scratch home on it)."""
    return hermes_home_of(home) / "plugins" / "alr-emit"


def old_plans(name: str, home: Path):
    """An older install's plans; the Hermes plugin's files sit where this platform's
    Hermes home is, so the refresh in place is judged there."""
    if name != "hermes":
        return OLD[name]
    rel = hermes_plugin_of(home).relative_to(home).as_posix()
    return kit.owned_file_plans("hermes", lambda: old_hermes_files(rel))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    # Set, not unset: the test home guard starts no child (Hermes) without it.
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "home" / ".alr-emit" / "records.jsonl"))
    monkeypatch.delenv("GROK_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def install_old(name: str, home: Path) -> None:
    plan = old_plans(name, home)[0](home)
    assert plan.changes
    kit.apply(plan)


def files_of(home: Path) -> list[str]:
    return sorted(p.relative_to(home).as_posix() for p in home.rglob("*"))


CLAUDE_USER = (
    '{\n'
    '  "model": "opus",\n'
    '  "hooks": {\n'
    '    "UserPromptSubmit": [\n'
    '      {"hooks": [{"type": "command", "command": "my-prompt-guard"}]}\n'
    '    ],\n'
    '    "UserPromptExpansion": [\n'
    '      {"matcher": "deploy", "hooks": [{"type": "command", "command": "my-expander"}]}\n'
    '    ]\n'
    '  }\n'
    '}\n'
)


def test_claude_code_over_rc01a_refreshes_the_matcher_and_adds_the_stubs(home):
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(CLAUDE_USER, encoding="utf-8")
    install_old("claude-code", home)
    groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["UserPromptExpansion"]
    assert [g.get("matcher") for g in groups] == ["alr-tag", "deploy"]

    code, out = run("install", "claude-code", "--home", str(home))
    assert code == 0 and "refresh hooks from an older install: UserPromptExpansion" in out
    code, out = run("install", "claude-code", "--home", str(home), "--yes")
    assert code == 0 and "installed for claude-code" in out, out

    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    assert hooks["UserPromptExpansion"] == [
        {"matcher": kit.CLAUDE_COMMAND_MATCHER,
         "hooks": [{"type": "command", "command": "alr hook claude-code-tag"}]},
        {"matcher": "deploy", "hooks": [{"type": "command", "command": "my-expander"}]}]
    assert [g["hooks"][0]["command"] for g in hooks["UserPromptSubmit"]] == [
        "alr hook claude-code-tag", "my-prompt-guard"]
    for name in kit.CLAUDE_COMMAND_FILES:          # the stubs and the interviews' files
        stub = home / ".claude" / "commands" / f"{name}.md"
        assert stub.read_bytes() == (PLUGINS / "claude-code" / "commands" / f"{name}.md").read_bytes()

    # now current: a second install changes nothing
    before = settings.read_bytes()
    code, out = run("install", "claude-code", "--home", str(home), "--yes")
    assert code == 0 and "installed for" not in out, out
    # settings, the stubs and /alr-plan's file
    assert out.count("already installed") == 1 + len(kit.CLAUDE_COMMAND_FILES), out
    assert settings.read_bytes() == before

    # uninstall gives the user's file back byte for byte, from the rc-0.1a backup
    run("uninstall", "claude-code", "--home", str(home), "--yes")
    assert settings.read_text(encoding="utf-8") == CLAUDE_USER
    assert not (home / ".claude" / "commands").exists()


def test_claude_code_rc01a_into_an_empty_home_upgrades_and_uninstalls_clean(home):
    install_old("claude-code", home)
    assert run("install", "claude-code", "--home", str(home), "--yes")[0] == 0
    value = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert value["hooks"]["UserPromptExpansion"][0]["matcher"] == kit.CLAUDE_COMMAND_MATCHER
    assert kit.stale_events(value, kit.CLAUDE_EVENTS) == []
    run("uninstall", "claude-code", "--home", str(home), "--yes")
    assert files_of(home) == []


def test_grok_over_rc01a_refreshes_the_hook_file(home):
    install_old("grok", home)
    hook_file = home / kit.GROK_HOOK_FILE
    assert "SubagentStart" not in hook_file.read_text(encoding="utf-8")
    code, out = run("install", "grok", "--home", str(home), "--yes")
    assert code == 0 and "refresh the kit's file from an older install" in out, out
    assert hook_file.read_text(encoding="utf-8") == kit.grok_hook_file()[kit.GROK_HOOK_FILE]
    assert "SubagentStart" in json.loads(hook_file.read_text(encoding="utf-8"))["hooks"]
    assert not list(hook_file.parent.glob("*.alr-backup-*"))   # the kit's own file: no copy
    _, out = run("install", "grok", "--home", str(home), "--yes")
    assert "already installed" in out and "installed for" not in out
    run("uninstall", "grok", "--home", str(home), "--yes")
    assert files_of(home) == []


# Every refresh line the kit prints ends with this phrase ("refresh the kit's
# file from an older install", "refresh hooks from an older install: ...").
# A bare "refresh" substring is not a refresh: the output prints the scratch
# home, whose pytest directory is named after the test, so a test whose name
# contains "refresh" would always see the word.
REFRESH_PHRASE = "from an older install"


def refreshed(out: str) -> bool:
    return REFRESH_PHRASE in out


def test_hermes_over_rc01a_refreshes_the_plugin(home, fake_hermes):
    install_old("hermes", home)
    target = hermes_plugin_of(home)
    code, out = run("install", "hermes", "--home", str(home), "--yes")
    assert code == 0 and out.count("refresh the kit's file from an older install") == 2, out
    for n in kit.HERMES_FILES:
        assert (target / n).read_bytes() == hermes_plugin_bytes(n)
    _, out = run("install", "hermes", "--home", str(home))
    # the files are current; --yes would still re-run enable and the proof (the recovery)
    # the plugin's files and the /alr-plan and /alr-prices skills
    assert out.count("already installed") == len(kit.HERMES_FILES) + len(
        kit.HERMES_INTERVIEW_SKILLS) and not refreshed(out)
    run("uninstall", "hermes", "--home", str(home), "--yes")
    assert files_of(home) == hermes_left(home)      # Hermes's own config


def test_a_current_hermes_install_answers_already_installed_and_reproves(home, fake_hermes):
    assert run("install", "hermes", "--home", str(home), "--yes")[0] == 0
    code, out = run("install", "hermes", "--home", str(home), "--yes")
    assert code == 0 and "already installed" in out and not refreshed(out)
    assert "proved: alr-emit" in out


def test_an_older_kit_file_the_user_edited_is_left_alone(home):
    install_old("grok", home)
    hook_file = home / kit.GROK_HOOK_FILE
    edited = hook_file.read_text(encoding="utf-8") + " "
    hook_file.write_text(edited, encoding="utf-8")
    code, out = run("install", "grok", "--home", str(home), "--yes")
    assert code == 0 and "you changed it since the install" in out, out
    assert hook_file.read_text(encoding="utf-8") == edited


@pytest.mark.parametrize("name", ("claude-code", "grok"))
def test_a_current_wiring_answers_already_installed(home, name):
    assert run("install", name, "--home", str(home), "--yes")[0] == 0
    code, out = run("install", name, "--home", str(home), "--yes")
    assert code == 0 and "already installed" in out and not refreshed(out)
    assert "installed for" not in out


def test_refreshed_sees_every_refresh_line_the_kit_prints():
    import inspect
    import re
    lines = re.findall(r'"(refresh [^"{]*)', inspect.getsource(kit))
    assert len(lines) >= 2, lines
    for line in lines:
        assert refreshed(line), line
    assert not refreshed("/tmp/pytest-0/test_x_refreshes_the_plugin0/home: already installed")
