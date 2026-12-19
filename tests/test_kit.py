"""``alr install`` / ``uninstall`` / ``hook``, always under a scratch home."""

from __future__ import annotations

import io
import json
import types
from pathlib import Path

import alr_emit
import pytest
from capture_support import needs_real_captures
from fake_hermes import hermes_home_of, hermes_left, profile_layout
from alr_emit import kit, plan_interview, prices_interview, purge
from alr_emit.viewer import cli

EVENTS = {"Stop": kit.hook_command("demo", "--event Stop"),
          "SessionEnd": kit.hook_command("demo", "--event SessionEnd")}


@pytest.fixture
def demo(monkeypatch):
    install, uninstall = kit.json_hook_plans("demo", ".demo/settings.json", EVENTS)
    monkeypatch.setitem(kit.HARNESSES, "demo", kit.Harness("demo", "Demo", install, uninstall))
    seen = []
    monkeypatch.setitem(kit.HOOK_TARGETS, "demo", lambda argv: seen.append(argv) or 0)
    # its emitter, as purge.record_names finds one: a module with a HARNESS constant
    real = purge.emitters
    monkeypatch.setattr(purge, "emitters",
                        lambda: {**real(), "demo": (types.SimpleNamespace(HARNESS="demo"),)})
    return seen


@pytest.fixture
def home(tmp_path, monkeypatch):
    # Belt and braces: even a test that forgot --home could not reach the real home.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    # Set, not unset: the test home guard starts no child (Hermes) without it.
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "home" / ".alr-emit" / "records.jsonl"))
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def settings(home):
    return json.loads((home / ".demo" / "settings.json").read_text(encoding="utf-8"))


USER_SETTINGS = {
    "theme": "dark",
    "hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "my-own-hook"}]}]},
}


def test_install_previews_then_applies_with_backup(demo, home):
    path = home / ".demo" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps(USER_SETTINGS), encoding="utf-8")
    before = path.read_bytes()

    code, out = run("install", "demo", "--home", str(home))
    assert code == 0 and "run again with --yes" in out and "+" in out
    assert path.read_bytes() == before                      # a preview changes nothing

    code, out = run("install", "demo", "--home", str(home), "--yes")
    assert code == 0 and "installed for demo" in out
    data = settings(home)
    assert data["theme"] == "dark"
    commands = [h["command"] for g in data["hooks"]["Stop"] for h in g["hooks"]]
    # the kit's group goes FIRST, so no existing line changes (the diff shows only added lines)
    assert commands == ["alr hook demo --event Stop", "my-own-hook"]
    assert data["hooks"]["SessionEnd"][0]["hooks"][0]["command"] == "alr hook demo --event SessionEnd"
    backups = list(path.parent.glob("settings.json.alr-backup-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == before


def test_install_twice_changes_nothing(demo, home):
    run("install", "demo", "--home", str(home), "--yes")
    first = (home / ".demo" / "settings.json").read_bytes()
    code, out = run("install", "demo", "--home", str(home), "--yes")
    assert code == 0 and "already installed" in out
    assert (home / ".demo" / "settings.json").read_bytes() == first


def test_install_into_a_missing_file_creates_it(demo, home):
    assert run("install", "demo", "--home", str(home), "--yes")[0] == 0
    assert set(settings(home)["hooks"]) == {"Stop", "SessionEnd"}
    assert not list((home / ".demo").glob("*.alr-backup-*"))   # nothing to back up


def test_uninstall_removes_only_the_kits_hooks(demo, home):
    path = home / ".demo" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps(USER_SETTINGS), encoding="utf-8")
    run("install", "demo", "--home", str(home), "--yes")
    code, out = run("uninstall", "demo", "--home", str(home))
    assert "run again with --yes" in out
    code, out = run("uninstall", "demo", "--home", str(home), "--yes")
    assert code == 0 and "records kept" in out
    assert settings(home) == USER_SETTINGS


def test_uninstall_keeps_records_unless_purged(demo, home, tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)  # the default location is under test
    monkeypatch.delenv("ALR_EMIT_SINK")         # the purge deletes only the default sink
    sink = home / ".alr-emit" / "records.jsonl"
    sink.parent.mkdir()
    sink.write_text('{"alr_schema": "alr/0.1", "harness": "demo"}\n', encoding="utf-8")
    run("install", "demo", "--home", str(home), "--yes")
    run("uninstall", "demo", "--home", str(home), "--yes")
    assert sink.exists()
    run("install", "demo", "--home", str(home), "--yes")
    code, out = run("uninstall", "demo", "--home", str(home), "--purge")
    assert "delete 1 documents of demo (--purge)" in out and sink.exists()          # preview only
    code, out = run("uninstall", "demo", "--home", str(home), "--purge", "--yes")
    assert code == 0 and "records deleted" in out and not sink.exists()


def test_broken_settings_refuse(demo, home, capsys):
    path = home / ".demo" / "settings.json"
    path.parent.mkdir()
    path.write_text("{not json", encoding="utf-8")
    assert run("install", "demo", "--home", str(home), "--yes")[0] == 1
    assert path.read_text(encoding="utf-8") == "{not json"
    assert "fix it by hand" in capsys.readouterr().err


def test_file_changed_after_the_plan_refuses(demo, home):
    plan = kit.HARNESSES["demo"].install(home)
    path = home / ".demo" / "settings.json"
    path.parent.mkdir()
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(kit.KitError, match="changed since the preview"):
        kit.apply(plan)


def test_unknown_harness_refuses_by_name(home, capsys):
    assert run("install", "nope", "--home", str(home))[0] == 1
    assert "unknown harness 'nope'" in capsys.readouterr().err


def test_unknown_harness_lists_them_in_the_help_lines_order(home, capsys):
    import argparse
    import re

    from alr_emit.viewer import cli

    sub = next(a for a in cli.build_parser()._actions
               if isinstance(a, argparse._SubParsersAction))
    install = sub.choices["install"]
    helpline = next(a.help for a in install._actions if a.dest == "harness")
    named = re.findall(r"[a-z][a-z-]*[a-z]", re.sub(r"\([^)]*\)|\bor\b", "", helpline))
    assert named == ["claude-code", "grok", "hermes", "claude-sdk"] == list(kit.HARNESSES)
    assert run("install", "nope", "--home", str(home))[0] == 1
    assert "one of claude-code, grok, hermes, claude-sdk" in capsys.readouterr().err


def test_only_uninstalls_home_help_names_purge(capsys):
    from alr_emit.viewer import cli

    shown = {}
    for name in ("install", "uninstall"):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args([name, "--help"])
        shown[name] = " ".join(capsys.readouterr().out.split())
    install_home = shown["install"].split("--home DIR", 2)[2].split("--hermes-home", 1)[0]
    assert "the home to install into" in install_home and "--purge" not in shown["install"]
    uninstall_home = shown["uninstall"].split("--home DIR", 2)[2].split("--hermes-home", 1)[0]
    assert "--purge also looks there for the record file" in uninstall_home
    # uninstall removes from a home; it does not install into one
    assert "the home to remove from" in uninstall_home and "install into" not in uninstall_home


def test_hook_hands_the_event_on(demo):
    assert run("hook", "demo", "--event", "Stop")[0] == 0
    assert demo == [["--event", "Stop"]]
    assert run("hook", "no-such-harness")[0] == 0          # a hook never breaks the harness


def test_is_marked_matches_the_prefix_only():
    assert kit.is_marked({"type": "command", "command": "alr hook claude-code --event Stop"})
    assert not kit.is_marked({"type": "command", "command": "alr-emit-claude"})
    assert not kit.is_marked({"type": "command", "command": "echo alr hook"})


# --------------------------------------------------------------------------
# The user's formatting survives
# --------------------------------------------------------------------------

HAND_FORMATTED = (
    '{\r\n'
    '    "theme": "dunkel — ñandú",\r\n'
    '    "env": {"A": "1", "B": "ü"},\r\n'
    '    "hooks": {\r\n'
    '        "Stop": [\r\n'
    '            {"matcher": "", "hooks": [{"type": "command", "command": "my-own-hook"}]}\r\n'
    '        ]\r\n'
    '    }\r\n'
    '}\r\n'
)

STYLES = {
    "crlf-4space-inline-nonascii": HAND_FORMATTED,
    "tabs-lf": '{\n\t"a": [1, 2],\n\t"hooks": {\n\t\t"Stop": []\n\t}\n}\n',
    "no-hooks-key": '{\n    "a": 1\n}',
    "bom": '\ufeff{\n  "a": "é"\n}\n',
    "one-line": '{"a": {"b": [1, 2]}, "hooks": {}}',
    "empty-object": "{}\n",
}


def seed(home, text):
    path = home / ".demo" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.mark.parametrize("name", sorted(STYLES))
def test_install_then_uninstall_is_byte_identical(demo, home, name):
    path = seed(home, STYLES[name])
    original = path.read_bytes()
    assert run("install", "demo", "--home", str(home), "--yes")[0] == 0
    installed = json.loads(path.read_bytes().decode("utf-8").lstrip("\ufeff"))
    assert len(installed["hooks"]["Stop"]) >= 1 and "SessionEnd" in installed["hooks"]
    assert run("uninstall", "demo", "--home", str(home), "--yes")[0] == 0
    assert path.read_bytes() == original


@pytest.mark.parametrize("name", sorted(STYLES))
def test_uninstall_after_a_user_edit_cuts_only_the_kits_entries(demo, home, name):
    """The file changed since install, so no backup restore: the minimal cut must still be exact."""
    path = seed(home, STYLES[name])
    original = path.read_bytes().decode("utf-8")
    run("install", "demo", "--home", str(home), "--yes")
    text = path.read_bytes().decode("utf-8")
    marker = " "  # a change the user made elsewhere: a trailing space at the end
    path.write_bytes((text + marker).encode("utf-8"))
    assert run("uninstall", "demo", "--home", str(home), "--yes")[0] == 0
    assert path.read_bytes().decode("utf-8") == original + marker


def test_preview_shows_only_added_lines(demo, home):
    seed(home, HAND_FORMATTED)
    _, out = run("install", "demo", "--home", str(home))
    diff = [line for line in out.splitlines()
            if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    assert diff and all(line.startswith("+") for line in diff), diff
    # the CRLF style and the 4-space indent are kept in what is added
    plan = kit.HARNESSES["demo"].install(home)
    after = plan.changes[0].after
    assert "\r\n" in after and after.count("\n") == after.count("\r\n")
    assert "dunkel — ñandú" in after and "\\u" not in after


def test_install_created_file_is_removed_by_uninstall(demo, home):
    run("install", "demo", "--home", str(home), "--yes")
    path = home / ".demo" / "settings.json"
    path.write_bytes(path.read_bytes() + b"\n")        # touched since: the cut path
    assert run("uninstall", "demo", "--home", str(home), "--yes")[0] == 0
    assert not path.exists()


def test_jsonedit_round_trips():
    from alr_emit import jsonedit

    for text in STYLES.values():
        root = jsonedit.parse(text)
        assert root.kind == "object"
        style = jsonedit.detect_style(text)
        added = jsonedit.add_member(text, root, "zz", {"k": ["ü", 1]}, style)
        assert json.loads(added.lstrip("\ufeff"))["zz"] == {"k": ["ü", 1]}
        again = jsonedit.parse(added)
        removed = jsonedit.remove_child(added, again, [k for k, _ in again.members].index("zz"))
        assert removed == text


# --------------------------------------------------------------------------
# The four harnesses, each under a scratch home
# --------------------------------------------------------------------------

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PLUGINS = PACKAGE_ROOT / "plugins"
HARNESS_NAMES = ("claude-code", "grok", "claude-sdk", "hermes")


def hermes_plugin_bytes(name):
    """A Hermes plugin file as the kit installs it: plugin.yaml with alr-emit pinned."""
    data = (PLUGINS / "hermes" / name).read_bytes()
    if name != "plugin.yaml":
        return data
    return kit.pin_plugin_yaml(data.decode("utf-8"), alr_emit.__version__).encode("utf-8")


def tree(root):
    """Every file (with its bytes) and directory under ``root``, less the kit's own records."""
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if rel.startswith(".alr-emit") or ".alr-backup-" in rel:
            continue
        out[rel] = p.read_bytes() if p.is_file() else None
    return out


@pytest.mark.parametrize("name", HARNESS_NAMES)
def test_a_preview_writes_nothing(home, name):
    before = tree(home)
    assert run("install", name, "--home", str(home))[0] == 0
    assert tree(home) == before


@pytest.mark.smoke
@pytest.mark.parametrize("name", ("claude-code", "grok", "hermes"))
def test_install_then_uninstall_leaves_an_empty_home_empty(home, name, fake_hermes):
    code, out = run("install", name, "--home", str(home), "--yes")
    assert code == 0, out
    assert tree(home)
    code, out = run("uninstall", name, "--home", str(home), "--yes")
    assert code == 0, out
    # files, the directories made for them and the kit's own state: nothing left
    # (for Hermes, only Hermes's own config.yaml, which its CLI wrote)
    left = hermes_left(home) if name == "hermes" else []
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) == left


def test_claude_code_wires_emit_and_tag_hooks_and_the_stub(home):
    run("install", "claude-code", "--home", str(home), "--yes")
    value = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    hooks = value["hooks"]
    for event in ("Stop", "SubagentStop", "SessionEnd"):
        assert hooks[event] == [{"hooks": [{"type": "command",
                                            "command": f"alr hook claude-code --event {event}"}]}]
    assert hooks["UserPromptExpansion"] == [
        {"matcher": "alr-tag|alr-ctl|alr-turns|alr-grade|alr-help|alr",
         "hooks": [{"type": "command", "command": "alr hook claude-code-tag"}]}]
    assert hooks["UserPromptSubmit"] == [
        {"hooks": [{"type": "command", "command": "alr hook claude-code-tag"}]}]
    for name in ("alr-tag", "alr-ctl", "alr-turns", "alr-grade", "alr-help", "alr"):  # one stub each
        stub = home / ".claude" / "commands" / f"{name}.md"
        assert stub.read_bytes() == (PLUGINS / "claude-code" / "commands" / f"{name}.md").read_bytes()


CLAUDE_USER = (
    '{\n'
    '  "model": "opus",\n'
    '  "hooks": {\n'
    '    "UserPromptSubmit": [\n'
    '      {"hooks": [{"type": "command", "command": "my-prompt-guard"}]}\n'
    '    ]\n'
    '  }\n'
    '}\n'
)


def test_claude_code_round_trip_keeps_the_users_hooks_byte_for_byte(home):
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(CLAUDE_USER, encoding="utf-8")
    run("install", "claude-code", "--home", str(home), "--yes")
    groups = json.loads(settings_path.read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"]
    assert [g["hooks"][0]["command"] for g in groups] == ["alr hook claude-code-tag",
                                                          "my-prompt-guard"]
    run("uninstall", "claude-code", "--home", str(home), "--yes")
    assert settings_path.read_text(encoding="utf-8") == CLAUDE_USER
    assert not (home / ".claude" / "commands").exists()
    assert sorted(p.name for p in (home / ".claude").iterdir()
                  if ".alr-backup-" not in p.name) == ["settings.json"]


def test_a_users_own_alr_tag_command_is_left_alone(home):
    stub = home / ".claude" / "commands" / "alr-tag.md"
    stub.parent.mkdir(parents=True)
    stub.write_text("my own command\n", encoding="utf-8")
    _, out = run("install", "claude-code", "--home", str(home), "--yes")
    assert "left alone" in out and stub.read_text(encoding="utf-8") == "my own command\n"
    run("uninstall", "claude-code", "--home", str(home), "--yes")
    assert stub.read_text(encoding="utf-8") == "my own command\n"


def test_an_owned_file_edited_after_install_stays_and_becomes_the_users(home):
    run("install", "grok", "--home", str(home), "--yes")
    hook_file = home / ".grok" / "hooks" / "alr-emit.json"
    edited = hook_file.read_text(encoding="utf-8") + " "
    hook_file.write_text(edited, encoding="utf-8")
    code, out = run("uninstall", "grok", "--home", str(home), "--yes")
    assert code == 0 and "left in place" in out
    assert hook_file.read_text(encoding="utf-8") == edited
    assert not list(hook_file.parent.glob("*.alr-backup-*"))      # not written, not copied
    assert not (home / ".alr-emit").exists()                      # the kit forgot it
    _, out = run("install", "grok", "--home", str(home), "--yes")
    assert "left alone" in out and hook_file.read_text(encoding="utf-8") == edited
    _, out = run("uninstall", "grok", "--home", str(home), "--yes")
    assert "nothing of the kit's to remove" in out and hook_file.exists()


def test_grok_gets_a_hook_file_of_its_own_and_config_toml_is_untouched(home):
    config = home / ".grok" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_bytes(b'model = "grok-4"\r\n[[hooks.Stop]]\r\ncommand = "mine"\r\n')
    original = config.read_bytes()
    run("install", "grok", "--home", str(home), "--yes")
    value = json.loads((home / ".grok" / "hooks" / "alr-emit.json").read_text(encoding="utf-8"))
    assert value == {"hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "alr hook grok", "timeout": 30}]}],
        "SessionEnd": [{"hooks": [{"type": "command", "command": "alr hook grok", "timeout": 30}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "alr hook grok-tag",
                                         "timeout": 5}]}],
        "SubagentStart": [{"hooks": [{"type": "command", "command": "alr hook grok-tag",
                                      "timeout": 5}]}],
        "SubagentStop": [{"hooks": [{"type": "command", "command": "alr hook grok",
                                     "timeout": 30}]}]}}
    assert config.read_bytes() == original
    run("uninstall", "grok", "--home", str(home), "--yes")
    assert config.read_bytes() == original
    assert sorted(p.name for p in (home / ".grok").iterdir()) == ["config.toml"]


def test_grok_install_says_when_grok_home_points_elsewhere(home, monkeypatch, tmp_path):
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "elsewhere"))
    code, out = run("install", "grok", "--home", str(home))
    assert code == 0 and "$GROK_HOME is set" in out


@pytest.mark.parametrize("name,variable,default", [
    ("grok", "GROK_HOME", lambda home: home / ".grok"),
    ("hermes", "HERMES_HOME", hermes_home_of)])
def test_no_env_note_when_the_variable_names_the_default(home, monkeypatch, name, variable,
                                                         default):
    monkeypatch.setenv(variable, str(default(home)))
    _, out = run("install", name, "--home", str(home))
    assert f"${variable} is set" not in out


def test_hermes_copies_the_plugin_with_alr_emit_pinned(home, fake_hermes):
    code, out = run("install", "hermes", "--home", str(home), "--yes")
    assert code == 0, out
    target = hermes_home_of(home) / "plugins" / "alr-emit"
    for n in ("plugin.yaml", "__init__.py", "README.md"):
        assert (target / n).read_bytes() == hermes_plugin_bytes(n)


def test_claude_sdk_prints_the_guide_and_writes_nothing(home):
    code, out = run("install", "claude-sdk", "--home", str(home), "--yes")
    assert code == 0 and "record_from_sdk_usage" in out and "nothing was written" in out
    assert tree(home) == {}


def test_every_kit_hook_command_has_a_target():
    commands = [spec if isinstance(spec, str) else spec[0] for spec in kit.CLAUDE_EVENTS.values()]
    commands += [command for command, _ in kit.GROK_EVENTS.values()]
    for command in commands:
        assert command.split()[2] in kit.HOOK_TARGETS, command
    assert set(kit.HOOK_TARGETS) == {"claude-code", "claude-code-tag", "grok", "grok-tag"}


# The targets hand a real event to the emitters.

def test_alr_hook_claude_code_emits_turn_records(tmp_path, monkeypatch):
    pytest.importorskip("alr_emit.taghook")
    transcript = min((PACKAGE_ROOT / "fixtures" / "claude-code" / "multi-turn").glob("*/*.jsonl"))
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
        "hook_event_name": "Stop", "session_id": transcript.stem,
        "transcript_path": str(transcript), "cwd": "/work/project"})))
    assert run("hook", "claude-code", "--event", "Stop")[0] == 0
    assert sink.read_text(encoding="utf-8").count("\n") >= 1


@needs_real_captures
def test_alr_hook_grok_emits_from_a_session_end(tmp_path, monkeypatch):
    pytest.importorskip("alr_emit.adapters.grok_tui")
    real = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50"
    sink = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    monkeypatch.setenv("GROK_HOME", str(real / "grok-home"))
    payload = (real / "hook-payloads" / "session-end.json").read_text(encoding="utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert run("hook", "grok")[0] == 0
    assert sink.read_text(encoding="utf-8").count("\n") >= 1


@pytest.mark.parametrize("target,event", [
    ("claude-code-tag", {"hook_event_name": "UserPromptExpansion", "session_id": "s1",
                         "command_name": "alr-tag", "command_args": "kit-trial"}),
    ("grok-tag", {"hook_event_name": "UserPromptSubmit", "sessionId": "s1",
                  "prompt": "alr-tag: kit-trial"}),
])
def test_alr_hook_tag_targets_answer_the_tag_command(monkeypatch, capsys, target, event):
    pytest.importorskip("alr_emit.taghook")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert run("hook", target)[0] == 0
    assert "kit-trial" in capsys.readouterr().out


def test_the_wheel_carries_the_plugin_files_the_kit_installs(tmp_path):
    """Built in-process with the package's own backend: the four files, no bytecode."""
    pytest.importorskip("hatchling", reason="hatchling not installed; CI runs this")
    import zipfile

    from hatchling.builders.wheel import WheelBuilder

    wheel = next(iter(WheelBuilder(str(PACKAGE_ROOT)).build(directory=str(tmp_path),
                                                             versions=["standard"])))
    names = zipfile.ZipFile(wheel).namelist()
    assert sorted(n for n in names if n.startswith("alr_emit/plugins/")) == [
        "alr_emit/plugins/claude-code/commands/alr-ctl.md",
        "alr_emit/plugins/claude-code/commands/alr-grade.md",
        "alr_emit/plugins/claude-code/commands/alr-help.md",
        "alr_emit/plugins/claude-code/commands/alr-plan.md",
        "alr_emit/plugins/claude-code/commands/alr-prices.md",
        "alr_emit/plugins/claude-code/commands/alr-tag.md",
        "alr_emit/plugins/claude-code/commands/alr-turns.md",
        "alr_emit/plugins/claude-code/commands/alr.md",
        "alr_emit/plugins/hermes/README.md",
        "alr_emit/plugins/hermes/__init__.py",
        "alr_emit/plugins/hermes/plugin.yaml",
    ]
    assert not [n for n in names if "__pycache__" in n or n.endswith(".pyc")]


# --hermes-home: a Hermes kept outside <home>/.hermes (named, never read from the environment)

def test_hermes_home_round_trip_leaves_both_directories_as_they_were(home, tmp_path,
                                                                    fake_hermes):
    hermes_home = tmp_path / "elsewhere" / "hermes-home"
    hermes_home.mkdir(parents=True)
    code, out = run("install", "hermes", "--home", str(home), "--hermes-home", str(hermes_home),
                    "--yes")
    assert code == 0, out
    for n in ("plugin.yaml", "__init__.py", "README.md"):
        assert (hermes_home / "plugins" / "alr-emit" / n).read_bytes() == hermes_plugin_bytes(n)
    assert str(hermes_home / "config.yaml") in out
    assert not hermes_home_of(home).exists()
    code, out = run("uninstall", "hermes", "--home", str(home), "--hermes-home", str(hermes_home),
                    "--yes")
    assert code == 0, out
    assert str(hermes_home / "config.yaml") in out
    # only Hermes's own config.yaml, which its CLI wrote
    assert sorted(p.relative_to(hermes_home).as_posix() for p in hermes_home.rglob("*")) == [
        "config.yaml"]
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) == []


def test_hermes_home_must_exist_and_is_for_hermes_only(home, tmp_path, capsys):
    assert run("install", "hermes", "--home", str(home),
               "--hermes-home", str(tmp_path / "missing"))[0] == 1
    assert "is not a directory" in capsys.readouterr().err
    assert run("install", "grok", "--home", str(home), "--hermes-home", str(tmp_path))[0] == 1
    assert "hermes harness only" in capsys.readouterr().err
    assert not (tmp_path / "missing").exists()                  # nothing created


def test_hermes_home_env_note_compares_with_the_named_directory(home, tmp_path, monkeypatch):
    hermes_home = tmp_path / "hh"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    _, out = run("install", "hermes", "--home", str(home), "--hermes-home", str(hermes_home))
    assert "$HERMES_HOME is set" not in out
    _, out = run("install", "hermes", "--home", str(home))
    assert "$HERMES_HOME is set" in out and "--hermes-home" in out


def test_installs_into_two_hermes_homes_are_tracked_apart(home, tmp_path, fake_hermes):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    run("install", "hermes", "--home", str(home), "--hermes-home", str(a), "--yes")
    run("install", "hermes", "--home", str(home), "--hermes-home", str(b), "--yes")
    run("uninstall", "hermes", "--home", str(home), "--hermes-home", str(a), "--yes")
    assert [p.name for p in a.rglob("*")] == ["config.yaml"]       # Hermes's own
    assert (b / "plugins" / "alr-emit" / "plugin.yaml").exists()
    run("uninstall", "hermes", "--home", str(home), "--hermes-home", str(b), "--yes")
    assert [p.name for p in b.rglob("*")] == ["config.yaml"] and not list(home.rglob("*"))


def test_hermes_home_naming_the_default_directory_is_the_same_install(home, fake_hermes):
    default = hermes_home_of(home)
    default.mkdir(parents=True)
    run("install", "hermes", "--home", str(home), "--hermes-home", str(default), "--yes")
    code, out = run("uninstall", "hermes", "--home", str(home), "--yes")      # the default form
    assert code == 0 and "delete the file the install added" in out, out
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) == hermes_left(home)
    run("install", "hermes", "--home", str(home), "--yes")
    _, out = run("install", "hermes", "--home", str(home), "--hermes-home", str(default))
    assert "already installed" in out and "left alone" not in out
    run("uninstall", "hermes", "--home", str(home), "--hermes-home", str(default), "--yes")
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) == hermes_left(home)


def test_an_empty_hermes_home_is_refused(home, capsys):
    assert run("install", "hermes", "--home", str(home), "--hermes-home", "")[0] == 1
    assert "--hermes-home needs a directory" in capsys.readouterr().err


# The default Hermes directory is Hermes's own (hermes_constants.get_hermes_home):
# %LOCALAPPDATA%\hermes on native Windows, ~/.hermes elsewhere. Platform and
# environment are injected, so these run the same on any host.

def _hermes_round_trip(harness, home, plugin_dir):
    """Install, check the plugin (and the /alr-plan and /alr-prices skills beside it, in
    the same Hermes home) landed in ``plugin_dir``, uninstall, check all are gone."""
    skill_dir = plugin_dir.parent.parent / "skills" / "alr-plan"
    prices_dir = plugin_dir.parent.parent / "skills" / "alr-prices"
    planned = {plugin_dir, skill_dir, prices_dir}
    plan = harness.install(home)
    assert {c.path.parent for c in plan.changes} == planned, plan.changes
    kit.apply(plan)
    for n in kit.HERMES_FILES:
        assert (plugin_dir / n).read_bytes() == hermes_plugin_bytes(n)
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == \
        plan_interview.hermes_skill(alr_emit.__version__)
    assert (prices_dir / "SKILL.md").read_text(encoding="utf-8") == \
        prices_interview.hermes_skill(alr_emit.__version__)
    plan = harness.uninstall(home)
    assert {c.path.parent for c in plan.changes} == planned, plan.changes
    assert all(c.after is None for c in plan.changes)
    kit.apply(plan)
    assert not plugin_dir.exists() and not skill_dir.parent.exists()
    return plan


def test_hermes_default_on_windows_is_localappdata_hermes(home, tmp_path):
    local = tmp_path / "Users" / "u" / "AppData" / "Local"
    (local / "hermes").mkdir(parents=True)
    harness = kit.hermes_harness(platform="win32", env={"LOCALAPPDATA": str(local)})
    assert f"Hermes home {local / 'hermes'}" in "\n".join(harness.install(home).notes)
    _hermes_round_trip(harness, home, local / "hermes" / "plugins" / "alr-emit")
    assert not (home / ".hermes").exists()
    assert sorted(p.relative_to(local).as_posix() for p in local.rglob("*")) == ["hermes"]


def test_hermes_default_on_windows_without_localappdata(home):
    harness = kit.hermes_harness(platform="win32", env={})
    _hermes_round_trip(harness, home, home / "AppData" / "Local" / "hermes" / "plugins" / "alr-emit")
    assert not (home / ".hermes").exists()


def test_hermes_default_on_windows_with_a_missing_localappdata_hermes_is_refused(home, tmp_path):
    harness = kit.hermes_harness(platform="win32", env={"LOCALAPPDATA": str(tmp_path / "nope")})
    with pytest.raises(kit.KitError, match="--hermes-home"):
        harness.install(home)
    assert not (tmp_path / "nope").exists()


def test_hermes_default_on_linux_is_dot_hermes(home, tmp_path):
    harness = kit.hermes_harness(platform="linux", env={"LOCALAPPDATA": str(tmp_path / "x")})
    _hermes_round_trip(harness, home, home / ".hermes" / "plugins" / "alr-emit")


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_named_hermes_home_wins_on_every_platform(home, tmp_path, platform):
    named = tmp_path / "named"
    named.mkdir()
    local = tmp_path / "LocalAppData"
    (local / "hermes").mkdir(parents=True)
    harness = kit.hermes_harness(named, platform=platform, env={"LOCALAPPDATA": str(local)})
    _hermes_round_trip(harness, home, named / "plugins" / "alr-emit")
    assert not list((local / "hermes").iterdir()) and not (home / ".hermes").exists()
