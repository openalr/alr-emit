"""``/alr-plan`` reaches the model: no hook answers it, on any harness.

It is not one of the hook commands (``kit.INSTALLED_COMMANDS``), so the command
parser does not read it as ``/alr``, Claude Code's expansion and submit hook and
Grok's submit hook let it through (a submit is journalled as the turn start it
is), and the Hermes plugin registers no command for it. The hook commands still
answer exactly as before. Nothing here starts a process.
"""

from __future__ import annotations

import atexit
import importlib.util
import io
import json
import re
import sys
import uuid
from pathlib import Path

import pytest

from alr_emit import commands, kit, taghook
from alr_emit.session import TURN_LINE, SessionStore

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PLAN_PROMPTS = ("/alr-plan", "/alr-plan acme", "  /alr-plan  ", "alr-plan", "alr-plan:",
                "alr-plan acme", "/alr-plan help")


def _sid() -> str:
    return f"s-{uuid.uuid4().hex[:12]}"


def _screen() -> str:
    return commands.help_screen("personal", True)


@pytest.fixture
def sink(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(path))
    return path


# ------------------------------------------------------------- the parser

@pytest.mark.parametrize("prompt", PLAN_PROMPTS)
def test_the_parser_never_reads_alr_plan_as_a_command(prompt):
    assert commands.recognize(prompt) is None


def test_alr_and_the_hook_commands_are_still_recognized():
    assert commands.recognize("/alr") == ("alr", "")
    assert commands.recognize("/alr help") == ("alr", "help")
    for name in kit.INSTALLED_COMMANDS:
        assert commands.recognize(f"/{name} help") == (name, "help")
    assert "alr-plan" not in commands.NAMES


# ------------------------------------------------------------- Claude Code

def _claude_event(kind: str, prompt: str, tmp_path: Path, sid: str) -> dict:
    event = {"hook_event_name": kind, "session_id": sid, "cwd": str(tmp_path),
             "transcript_path": str(tmp_path / "transcript.jsonl")}
    if kind == "UserPromptSubmit":
        event["prompt"] = prompt
    else:
        name, _, args = prompt.strip().lstrip("/").partition(" ")
        event.update(command_name=name, command_args=args)
    return event


def test_the_installed_expansion_matcher_does_reach_alr_plan():
    # why the hook itself must let it through: the matcher is a pattern, and
    # "alr" in it matches inside "alr-plan"
    assert re.search(kit.CLAUDE_COMMAND_MATCHER, "alr-plan")


@pytest.mark.parametrize("command_name", ("alr-plan", "openalr:alr-plan"))
def test_claude_code_expansion_lets_alr_plan_through(command_name, sink, tmp_path):
    event = {"hook_event_name": "UserPromptExpansion", "session_id": _sid(),
             "cwd": str(tmp_path), "command_name": command_name, "command_args": "acme"}
    assert taghook.claude_response(event) is None
    assert not sink.exists()


def test_claude_code_submit_of_alr_plan_is_a_turn_start_not_an_answer(sink, tmp_path):
    sid = _sid()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")
    event = _claude_event("UserPromptSubmit", "/alr-plan acme", tmp_path, sid)
    event["prompt_id"] = "p-1"
    assert taghook.claude_response(event) is None              # no block, no answer
    store = SessionStore("claude-code", sid)
    assert [line["n"] for line in store.turns_of(TURN_LINE)] == [1]   # the model turn's start
    assert not sink.exists()


def test_claude_code_hook_main_prints_nothing_for_alr_plan(monkeypatch, capsys, tmp_path):
    event = {"hook_event_name": "UserPromptExpansion", "session_id": _sid(),
             "cwd": str(tmp_path), "command_name": "alr-plan", "command_args": ""}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
    assert taghook.claude_main([]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("kind", ("UserPromptSubmit", "UserPromptExpansion"))
@pytest.mark.parametrize("name", kit.INSTALLED_COMMANDS)
def test_claude_code_still_answers_every_hook_command(kind, name, sink, tmp_path):
    out = json.loads(taghook.claude_response(_claude_event(kind, f"/{name} help", tmp_path,
                                                           _sid())))
    # The session's first alr reply: the screen, then the one line on Claude Code's label.
    assert out == {"decision": "block", "reason": _screen() + "\n" + taghook.HOOK_LABEL_NOTE,
                   "hookSpecificOutput": {"hookEventName": kind, "suppressOriginalPrompt": True}}


# ------------------------------------------------------------- Grok Build

def _grok(prompt: str, sid: str, tmp_path: Path, prompt_id: str) -> str | None:
    return taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": sid,
                                  "promptId": prompt_id, "cwd": str(tmp_path), "prompt": prompt})


@pytest.mark.parametrize("prompt", PLAN_PROMPTS)
def test_grok_submit_lets_alr_plan_through_as_a_turn(prompt, sink, tmp_path):
    sid = _sid()
    assert _grok(prompt, sid, tmp_path, "p-1") is None          # no block, no answer
    assert _grok("hello", sid, tmp_path, "p-2") is None
    # both are real turns: /alr-plan took turn 1, the next prompt turn 2
    assert [line["n"] for line in SessionStore("grok-cli", sid).turns_of(TURN_LINE)] == [1, 2]
    assert not sink.exists()


@pytest.mark.parametrize("name", kit.INSTALLED_COMMANDS)
def test_grok_still_answers_every_hook_command(name, sink, tmp_path):
    out = json.loads(_grok(f"/{name} help", _sid(), tmp_path, "p-1"))
    assert out == {"decision": "block", "reason": _screen()}


# ------------------------------------------------------------- Hermes

def _registered(monkeypatch) -> dict:
    monkeypatch.setattr(atexit, "register", lambda *_: None)
    shim = PACKAGE_ROOT / "plugins" / "hermes" / "__init__.py"
    spec = importlib.util.spec_from_file_location("alr_emit_hermes_shim_plan", shim)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    registered: dict = {}

    class Ctx:
        def register_hook(self, name, callback):
            pass

        def register_command(self, name, handler):
            registered[name] = handler

    try:
        spec.loader.exec_module(module)
        module.register(Ctx())
    finally:
        sys.modules.pop(spec.name, None)
    return registered


def test_hermes_registers_no_inline_command_for_alr_plan(monkeypatch, sink):
    registered = _registered(monkeypatch)
    # Hermes's own skill (an installed skill is a slash command there) serves it
    assert "alr-plan" not in registered
    assert tuple(registered) == kit.INSTALLED_COMMANDS
    for name in kit.INSTALLED_COMMANDS:
        assert registered[name](args="help") == _screen(), name


# ------------------------------------------------------------- the help screen

def test_the_help_screen_lists_alr_plan_in_its_own_entry():
    lines = _screen().splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("/alr-plan, /alr-prices "))
    # one row for both interviews, at the description column like every slash command
    assert lines[at] == f"{'/alr-plan, /alr-prices':<{commands.SLASH_COLUMN - 1}} " \
        "agent interviews: a plan, a local rate"
    assert [line for line in lines if "alr-plan" in line] == [lines[at]]
    # after every hook command's lines (the last is /alr folded into /alr-help's
    # row), before the shell verbs
    assert lines[at - 1].startswith("/alr, /alr-help ")
    assert lines[at + 1].startswith("alr summary")
    assert max(len(line) for line in lines) <= 80 and len(lines) <= 24


@pytest.mark.parametrize("profile", ["personal", "managed"])
def test_alr_plan_is_on_the_screen_under_either_profile(profile):
    lines = commands.help_screen(profile, True).splitlines()
    assert [line.split("  ", 1)[0] for line in lines if "alr-plan" in line] == \
        ["/alr-plan, /alr-prices"]
    assert [line for line in lines if "/alr-prices" in line] == \
        [line for line in lines if "alr-plan" in line]
    # every shell verb of the screen before /alr-plan, within 24 rows of 80 columns
    shown = [line.split()[1] for line in lines if line.startswith("alr ")]
    assert shown == ["summary", "turns", "tag", "grade", "check", "report", "dashboard",
                     "install"] == list(commands.SHELL_VERBS)
    assert len(lines) <= 24 and max(len(line) for line in lines) <= 80
