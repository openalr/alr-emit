"""Claude Code hook wiring: the real TUI capture replayed through
EVERY hook it fired, prompts included.

``fixtures/claude-code/real-tui-2.1.296`` fired 14 hooks (plus 4 on the resume). The rc-0.1a
replay (``test_claude_code_real_tui_296``) skipped the prompt hooks; here they run through
``alr-emit-claude-tag`` too, so each ordinary ``UserPromptSubmit`` journals its turn start and the
``/alr-tag`` expansion runs the rc-0.1b command core. The transcript each hook sees is staged from
the final file: a prompt hook sees the lines BEFORE its own opening line (the visibility the
eager-index tests call ``absent``; the rule holds for ``present`` too), and every other hook sees
the file up to the next prompt's opening line.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from cc_support import renumber_capture
from reserved_key_support import (
    TWO_VALUES,
    assert_one_value_per_reserved_key,
    assert_shipped_schemas_accept,
    journal_two_values,
)

from alr_emit import commands, taghook, validate_record
from alr_emit.about import banner
from alr_emit.adapters.claude_code import is_user_turn, main
from alr_emit.session import SessionStore

pytestmark = needs_real_captures


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REAL = PACKAGE_ROOT / "fixtures" / "claude-code" / "real-tui-2.1.296"
CONT = REAL / "continue"
S = "a166a7f5-0707-4ae9-a747-0d3556628c3c"
AGENT = "a258219ec925060fd"
CHILD_RID = f"{S}:sub:{AGENT}:t0002"
EMIT_EVENTS = {"Stop", "SubagentStop", "SessionEnd"}
SPAWNING_PROMPT = "c43aaf0f-759f-4dac-aa01-2397311692d3"  # turn 3 (UPS 07) spawned the child
# provider (SPEC §2.2) is newer than the captures; its value is pinned
# in test_the_figures_are_the_captures_less_tags_and_the_marker.
MOVING = {"emitted_at", "tags", "turn_index_space", "provider"}


def _raw(path: Path) -> list[str]:
    return [x for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _payloads(directory: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))]


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in _raw(path)] if path.exists() else []


class Session:
    """A sandbox copy of the capture whose transcript is staged per hook."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.mp = monkeypatch
        self.project = tmp_path / "projects" / "-capture-workspace"
        self.project.mkdir(parents=True)
        self.spawned = False  # the subagent files appear when the turn that spawned them runs
        self.transcript = self.project / f"{S}.jsonl"
        self.stage1 = _raw(REAL / f"{S}.jsonl")
        self.full = self.stage1 + _raw(CONT / f"{S}.appended.jsonl")
        self.sink = tmp_path / "records.jsonl"
        self.answers: list[str] = []

    def _opening(self, prompt_id: str) -> int:
        for pos, line in enumerate(self.full):
            entry = json.loads(line)
            if is_user_turn(entry) and entry.get("promptId") == prompt_id:
                return pos
        raise AssertionError(prompt_id)

    def _relocate(self, event: dict) -> dict:
        out = dict(event)
        if "transcript_path" in out:
            out["transcript_path"] = str(self.transcript)
        if "agent_transcript_path" in out:
            name = Path(out["agent_transcript_path"]).name
            out["agent_transcript_path"] = str(self.project / S / "subagents" / name)
        return out

    def stage(self, upto: int) -> None:
        self.transcript.write_text("\n".join(self.full[:upto]) + "\n", encoding="utf-8")

    def fire(self, event: dict) -> None:
        event = self._relocate(event)
        name = event["hook_event_name"]
        if name in EMIT_EVENTS:
            self.mp.setattr("sys.stdin", io.StringIO(json.dumps(event)))
            assert main(["--sink", str(self.sink), "--agent-id", "capture", "--event", name]) == 0
        else:
            out = taghook.claude_response(event)
            if out is not None:
                self.answers.append(json.loads(out)["reason"])

    def spawn(self) -> None:
        if not self.spawned:
            shutil.copytree(REAL / S, self.project / S)
            self.spawned = True

    def replay(self, events: list[dict], end: int) -> None:
        """Fire ``events`` in order, staging the transcript before each one."""
        prompts = [i for i, e in enumerate(events) if e["hook_event_name"] == "UserPromptSubmit"]
        for i, event in enumerate(events):
            if event.get("prompt_id") == SPAWNING_PROMPT and event["hook_event_name"] != "UserPromptSubmit":
                self.spawn()
            if event["hook_event_name"] == "UserPromptSubmit":
                upto = self._opening(event["prompt_id"])
            else:
                later = [j for j in prompts if j > i]
                upto = self._opening(events[later[0]]["prompt_id"]) if later else end
            self.stage(upto)
            self.fire(event)

    def stage1_replay(self) -> None:
        self.replay(_payloads(REAL / "hook-payloads"), len(self.stage1))

    def resume_replay(self) -> None:
        self.spawn()
        self.replay(_payloads(CONT / "hook-payloads"), len(self.full))

    def records(self) -> list[dict]:
        return _jsonl(self.sink)

    def store(self) -> SessionStore:
        return SessionStore("claude-code", S)


@pytest.fixture
def session(tmp_path, monkeypatch) -> Session:
    return Session(tmp_path, monkeypatch)


def _by_rid(records: list[dict]) -> dict[str, dict]:
    return {r["request_id"]: r for r in records}


# ------------------------------------------------------------- eager index


def test_each_prompt_journals_its_eager_index_and_native_key(session):
    session.stage1_replay()
    session.resume_replay()
    ups = [e for e in _payloads(REAL / "hook-payloads") + _payloads(CONT / "hook-payloads")
           if e["hook_event_name"] == "UserPromptSubmit"]
    journal = session.store().turns()
    assert [(x["n"], x["prompt_id"]) for x in journal] == list(
        zip([1, 2, 3, 4, 5], [e["prompt_id"] for e in ups]))
    # the expansion's own prompt_id opened no turn and took no number
    expansion = json.loads((REAL / "hook-payloads" / "03-UserPromptExpansion.json").read_text())
    assert expansion["prompt_id"] not in {x["prompt_id"] for x in journal}


def test_turn_records_carry_the_eager_marker_only_where_a_turn_start_assigned_the_index(session):
    session.stage1_replay()
    session.resume_replay()
    records = session.records()
    eager = {r["request_id"]: r["turn_index"] for r in records if "turn_index_space" in r}
    assert eager == {f"{S}:t{n:04d}": n for n in (1, 2, 3, 4, 5)}
    assert all(r["turn_index_space"] == "eager" for r in records if "turn_index_space" in r)
    # the session record and the subagent's turn have no eager index
    assert {r["request_id"] for r in records if "turn_index_space" not in r} == {S, CHILD_RID}
    assert all(r.get("turn_index") != 0 for r in records)
    for r in records:
        assert validate_record(r) == (True, ""), r["request_id"]


def test_the_figures_are_the_captures_less_tags_and_the_marker(session):
    session.stage1_replay()
    session.resume_replay()
    replayed = session.records()
    captured = renumber_capture(_jsonl(REAL / "records-emitted.jsonl")
                                + _jsonl(CONT / "records-emitted.jsonl"))

    def keyed(records):
        return {(r["request_id"], r["attempt"]): {k: v for k, v in r.items() if k not in MOVING}
                for r in records}

    assert keyed(replayed) == keyed(captured)
    assert {r.get("provider") for r in replayed} == {"anthropic"}  # no provider switch set
    assert all("provider" not in r for r in captured)


# ------------------------------------------------------------- tags and the command


def test_the_tag_command_is_answered_by_the_core_and_lands_from_the_next_turn(session):
    session.stage1_replay()
    assert len(session.answers) == 1
    assert session.answers[0].startswith("alr tags: (none) → probe:e6 (from turn 2)")
    changes = session.store().changes()
    assert len(changes) == 1 and changes[0]["effective_from_turn"] == 2
    assert changes[0]["cause"] == "command" and changes[0]["x_command"] == "add probe:e6"
    recs = _by_rid(session.records())
    assert "tags" not in recs[f"{S}:t0001"]  # turn 1 started before the command
    for rid in (f"{S}:t0002", f"{S}:t0003", f"{S}:t0004", CHILD_RID, S):
        assert recs[rid]["tags"] == ["probe:e6"], rid


def test_a_change_after_a_turn_started_does_not_reach_that_turn(session):
    """The record takes journal line n, however late it is emitted."""
    events = _payloads(REAL / "hook-payloads")
    session.replay(events[:7], len(session.stage1))  # through UPS 07: turn 3 has started
    late = {"hook_event_name": "UserPromptSubmit", "session_id": S, "cwd": "/capture/workspace",
            "transcript_path": events[6]["transcript_path"], "prompt": "/alr-tag add late:x"}
    session.fire(late)
    assert "(from turn 4)" in session.answers[-1]
    session.replay(events[7:], len(session.stage1))
    recs = _by_rid(session.records())
    assert recs[f"{S}:t0003"]["tags"] == ["probe:e6"]  # its turn-start snapshot
    assert recs[CHILD_RID]["tags"] == ["probe:e6"]  # the child inherits the spawning turn's
    assert recs[f"{S}:t0004"]["tags"] == ["probe:e6", "late:x"]


def test_a_turn_journalled_with_two_values_of_a_reserved_key_is_emitted_with_the_later(
        session, monkeypatch, capsys):
    """A journal line from an older release holds two ``project:`` values: the turn record
    and the child that inherits it carry the later one (SPEC 2.3), and the earlier is named."""
    journal_two_values(monkeypatch)
    session.stage1_replay()
    session.resume_replay()
    assert session.store().turns()[1]["tags"] == ["probe:e6", *TWO_VALUES]  # the line as written
    records = session.records()
    recs = _by_rid(records)
    assert recs[f"{S}:t0001"]["tags"] == ["project:beta"]
    for rid in (f"{S}:t0002", f"{S}:t0003", f"{S}:t0004", CHILD_RID):
        assert recs[rid]["tags"] == ["probe:e6", "project:beta"], rid
    for record in records:
        assert_one_value_per_reserved_key(record)
    assert_shipped_schemas_accept(records)
    assert "project: holds one value; 'project:beta' replaces 'project:alpha'" in capsys.readouterr().err


def test_without_a_turn_start_the_record_keeps_its_index_but_not_the_marker(session):
    events = [e for e in _payloads(REAL / "hook-payloads")
              if e["hook_event_name"] in EMIT_EVENTS]
    session.replay(events, len(session.stage1))
    records = session.records()
    assert records and all("turn_index_space" not in r for r in records)
    assert {r["turn_index"] for r in records if "turn_index" in r} == {1, 2, 3, 4}


def test_a_resent_command_changes_nothing_and_writes_no_record(session):
    expansion = json.loads((REAL / "hook-payloads" / "03-UserPromptExpansion.json").read_text())
    session.stage(0)
    session.fire(expansion)
    session.fire(expansion)
    assert session.answers[1] == "alr tags: unchanged (probe:e6)" + (
        "\n(note: '/alr-tag <tags>' is deprecated; use "
        "'/alr-tag add <tags>' or '/alr-tag rm <tag>')")
    assert len(session.store().changes()) == 1


@pytest.mark.parametrize("command,args,start", [
    ("alr-ctl", "", f"{banner()} · emitting · session "),
    ("alr-ctl", "status", f"{banner()} · emitting · session "),
    ("alr-turns", "", "alr turns: "),
    ("alr-tag", "list", "alr tags"),
    ("alr-emit:alr-ctl", "status", f"{banner()} · emitting · session "),
])
def test_every_command_is_answered_as_a_block_reason(session, command, args, start):
    session.stage(0)
    for event in (
        {"hook_event_name": "UserPromptExpansion", "session_id": S, "cwd": "/capture/workspace",
         "transcript_path": "x", "command_name": command, "command_args": args},
        {"hook_event_name": "UserPromptSubmit", "session_id": S, "cwd": "/capture/workspace",
         "transcript_path": "x", "prompt": f"/{command.split(':')[-1]} {args}".rstrip()},
    ):
        event = session._relocate(event)
        out = json.loads(taghook.claude_response(event))
        assert out["decision"] == "block" and out["reason"].startswith(start), out
        assert out["hookSpecificOutput"]["suppressOriginalPrompt"] is True
    assert session.store().turns() == []  # a command is no turn


def test_a_multi_line_expansion_is_refused_not_sent_to_the_model(session):
    out = taghook.claude_response({"hook_event_name": "UserPromptExpansion", "session_id": S,
                                   "command_name": "alr-tag", "command_args": "a\nb"})
    assert json.loads(out)["reason"].startswith("alr: refused (usage)")
    assert session.store().changes() == []


def test_a_stopped_personal_session_leaves_its_turns_unrecorded(session):
    events = _payloads(REAL / "hook-payloads")
    session.replay(events[:5], session._opening(events[6]["prompt_id"]))  # t1, t2 emitted
    stop = {"hook_event_name": "UserPromptSubmit", "session_id": S, "cwd": "/capture/workspace",
            "transcript_path": events[3]["transcript_path"], "prompt": "/alr-ctl stop lunch"}
    session.fire(stop)
    assert session.answers[-1].startswith("alr: stopped")
    session.replay(events[5:], len(session.stage1))
    rids = {r["request_id"] for r in session.records()}
    assert f"{S}:t0003" not in rids and f"{S}:t0004" not in rids and CHILD_RID not in rids
    assert {f"{S}:t0001", f"{S}:t0002"} <= rids  # started and emitted before the stop
    gap = [x for x in session.store().turns() if x["emitting"] is False]
    assert [x["n"] for x in gap] == [3, 4] and all(x["unmetered"] == "lunch" for x in gap)


# ------------------------------------------------------------- the managed profile


@pytest.fixture
def managed(tmp_path, monkeypatch):
    cfg = Path(__import__("os").environ["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('profile = "managed"\n', encoding="utf-8")
    monkeypatch.setenv("ALR_PROFILE", "personal")  # an env downgrade attempt: refused


@pytest.mark.parametrize("prompt,refusal", [
    ("/alr-ctl stop", commands.MANAGED_STOP_REFUSAL),
    ("/alr-ctl config transmit true", "alr config: refused (config_locked_managed)"),
])
def test_the_managed_protections_hold_through_the_claude_hook(session, managed, prompt, refusal):
    session.stage(0)
    out = taghook.claude_response(session._relocate(
        {"hook_event_name": "UserPromptSubmit", "session_id": S, "cwd": "/capture/workspace",
         "transcript_path": "x", "prompt": prompt}))
    assert json.loads(out)["reason"].startswith(refusal)
    assert session.store().changes() == []
