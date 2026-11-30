"""Tagging at emit: the layers, the command grammar, the hooks, the records."""

from __future__ import annotations

import io
import json
import shutil
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import tags, taghook, validate_record
from alr_emit.adapters import grok_tui
from alr_emit.adapters.claude_code import main as claude_main
from alr_emit.adapters.grok import record_from_grok_json
from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.adapters.sdk import record_from_sdk_usage

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
MULTI = PACKAGE_ROOT / "fixtures" / "claude-code" / "multi-turn"
GROK_HOME = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50" / "grok-home"
GROK_HOOKS = PACKAGE_ROOT / "fixtures" / "grok-tui" / "real-1.0.50" / "hook-payloads"
S = "5e551011-0000-4000-8000-000000000001"
GROK_PARENT = "01a13077-b7a6-7582-91e6-8d92c182cc0c"


@pytest.fixture
def env(tmp_path):
    return {"ALR_EMIT_HOME": str(tmp_path / "emit"), "HOME": str(tmp_path / "home")}


# --------------------------------------------------------------- parser

@pytest.mark.parametrize("prompt,expected", [
    ("/alr-tag", []),
    ("/alr-tag a b c", ["a", "b", "c"]),
    ("/alr-tag a,b", ["a", "b"]),
    ("/alr-tag -a", ["-a"]),
    ("/alr-tag clear", ["clear"]),
    ("/alr-tag a b\n", ["a", "b"]),
    ("alr-tag:", []),
    ("alr-tag: a b", ["a", "b"]),
    ("alr-tag:a", ["a"]),
    # Leading blanks are dropped: Grok 1.0.50 delivered " /alr-tag probe:e6".
    (" /alr-tag a", ["a"]),
    ("\t /alr-tag a b", ["a", "b"]),
    ("  alr-tag: a", ["a"]),
])
def test_parser_accepts_exact_forms(prompt, expected):
    assert tags.parse_prompt(prompt) == expected


@pytest.mark.parametrize("prompt", [
    "please run /alr-tag a",
    "hello alr-tag: a",
    "\n/alr-tag a",
    "\r\n/alr-tag a",
    " \n /alr-tag a",
    "   ",
    "/alr-tag a\nand then fix the bug",
    "/alr-tag a\n\nmore",
    "/alr-tagx a",
    "/ALR-TAG a",
    "alr-tag a",
    "Alr-tag: a",
    "/alr-tags a",
    "",
    None,
])
def test_parser_rejects_everything_else(prompt):
    assert tags.parse_prompt(prompt) is None


# --------------------------------------------------------------- layers

def test_merge_order_and_bytewise_dedupe(tmp_path, env):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".alr-tags").write_text("# comment\nproj1\nenv1  # trailing\n\nCase\n")
    env["ALR_TAGS"] = "env1, env2 case"
    tags.apply_command("claude-code", "s1", ["sess1", "env2"], cwd=proj, env=env)
    got = tags.resolve_tags("claude-code", "s1", proj, env)
    assert got == ["proj1", "env1", "Case", "env2", "case", "sess1"]   # lowest layer first


def test_session_removal_hits_env_and_project_layers(tmp_path, env):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".alr-tags").write_text("p1\np2\n")
    env["ALR_TAGS"] = "e1 p1"
    got, msg = tags.apply_command("claude-code", "s1", ["-p1", "-e1"], cwd=proj, env=env)
    assert got == ["p2"]
    assert tags.resolve_tags("claude-code", "s2", proj, env) == ["p1", "p2", "e1"]
    # re-adding cancels the removal
    got, _ = tags.apply_command("claude-code", "s1", ["p1"], cwd=proj, env=env)
    assert got == ["p1", "p2"]


def test_clear_empties_the_session_layer_only(tmp_path, env):
    env["ALR_TAGS"] = "e1"
    tags.apply_command("claude-code", "s1", ["a", "-e1"], env=env)
    got, msg = tags.apply_command("claude-code", "s1", ["clear"], env=env)
    assert got == ["e1"] and "cleared" in msg


def test_show_with_no_args(env):
    got, msg = tags.apply_command("claude-code", "s1", [], env=env)
    assert got == [] and msg == "(none)"
    tags.apply_command("claude-code", "s1", ["x"], env=env)
    assert tags.apply_command("claude-code", "s1", [], env=env) == (["x"], "x")


def test_invalid_tags_dropped_with_one_note(env, capsys, tmp_path):
    env["ALR_TAGS"] = "good bad!tag " + "x" * 129
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / ".alr-tags").write_text("ok\nhas space\nünï\n", encoding="utf-8")
    got = tags.resolve_tags("claude-code", "s1", proj, env)
    assert got == ["ok", "good"]
    err = capsys.readouterr().err
    # named by number and counted, never echoed
    assert "dropping 2 invalid tags from ALR_TAGS (entries 2, 3)" in err
    assert "dropping 2 invalid tags from .alr-tags (lines 2, 3)" in err
    assert "bad!tag" not in err and "has space" not in err and "ünï" not in err
    assert err.count("\n") == 2


def test_a_reserved_key_keeps_one_value_the_later_one(env, capsys, tmp_path):
    # SPEC 2.3: a record never carries two tags with one reserved key; the later
    # tag replaces the earlier (SPEC 3.3.1 step 4), layer over layer and line
    # over line.
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / ".alr-tags").write_text("project:p1\nclient:c\nproject:p2\n", encoding="utf-8")
    env["ALR_TAGS"] = "project:e task:t1,task:t2 Project:x Project:y"
    got = tags.resolve_tags("claude-code", "s1", proj, env)
    # ALR_TAGS is the higher layer: its project:e replaces the file's project:p2
    assert got == ["client:c", "project:e", "task:t2", "Project:x", "Project:y"]
    tags.apply_command("claude-code", "s1", ["project:s", "cost_center:a", "cost_center:b"],
                       cwd=proj, env=env)
    got = tags.resolve_tags("claude-code", "s1", proj, env)
    assert got == ["client:c", "task:t2", "Project:x", "Project:y", "project:s", "cost_center:b"]
    err = capsys.readouterr().err
    assert "'project:e' replaces 'project:p2'" in err and "'project:p2' replaces 'project:p1'" in err
    assert err.count("'task:t2' replaces 'task:t1'") == 1


def test_a_headless_record_carries_one_value_per_reserved_key(env, monkeypatch, tmp_path):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ALR_TAGS", "project:alpha project:beta review")
    monkeypatch.chdir(tmp_path)
    record = record_from_sdk_usage({"input_tokens": 1, "output_tokens": 1}, agent_id="a",
                                   request_id="r1", session_id="s1")
    assert record["tags"] == ["project:beta", "review"]
    assert validate_record(record) == (True, "")


def test_a_journal_line_with_two_values_of_a_reserved_key_is_stamped_with_the_later(
        monkeypatch, capsys, tmp_path):
    # An older release's journal line may hold two values of one reserved key (SPEC 2.3):
    # the stamp (turn_stamp, also for a child inheriting its parent's line) and turn_tags
    # take the later one and name the earlier, before any record is built.
    from alr_emit import commands
    from reserved_key_support import TWO_VALUES, journal_two_values

    journal_two_values(monkeypatch)
    ctx = taghook.context("grok-cli", "sess-two", str(tmp_path))
    assert commands.run("/alr-tag add review", ctx).changed
    commands.turn_start(ctx, 1)
    assert ctx.store().turns()[-1]["tags"] == ["review", *TWO_VALUES]
    assert commands.turn_tags(ctx, 1)[0] == ["review", "project:beta"]
    assert taghook.turn_stamp("grok-cli", "sess-two", 1, cwd=str(tmp_path)).tags == [
        "review", "project:beta"]
    inherited = taghook.turn_stamp("grok-cli", "child-two", None, cwd=str(tmp_path),
                                   parent=("sess-two", 1, None))
    assert (inherited.tags, inherited.basis) == (["review", "project:beta"], "inherited")
    err = capsys.readouterr().err
    assert err.count("project: holds one value; 'project:beta' replaces 'project:alpha'") == 1


def test_non_utf8_line_drops_only_that_line(env, capsys, tmp_path):
    """A file saved in a legacy code page (cp1252 Notepad) or with a UTF-8
    BOM keeps its valid tags: only the undecodable line is invalid."""
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / ".alr-tags").write_bytes(b"\xef\xbb\xbfok\r\ncaf\xe9\r\nfine\r\n")
    assert tags.resolve_tags("claude-code", "s1", proj, env) == ["ok", "fine"]
    err = capsys.readouterr().err
    assert "dropping 1 invalid tag from .alr-tags (line 2)" in err and "caf" not in err


def test_command_refuses_invalid_tag_and_changes_nothing(env):
    got, msg = tags.apply_command("claude-code", "s1", ["good", "bad!"], env=env)
    assert got == [] and msg.startswith("refused") and "bad!" not in msg
    assert "1 invalid tag (argument 2)" in msg
    assert tags.resolve_tags("claude-code", "s1", None, env) == []


@pytest.mark.parametrize("sid", ["../x", "a/b", "a\\b", "..", "a..b", ""])
def test_unsafe_session_ids_refused(sid, env, tmp_path, capsys):
    got, msg = tags.apply_command("claude-code", sid, ["a"], env=env)
    assert got == [] and msg.startswith("refused")
    assert tags.resolve_tags("claude-code", sid, None, env) == []
    assert not (tmp_path / "emit").exists()


def test_project_file_in_cwd_beats_ancestor(tmp_path, env):
    repo = tmp_path / "repo"
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".alr-tags").write_text("root\n")
    assert tags.resolve_tags("h", None, sub, env) == ["root"]
    (sub / ".alr-tags").write_text("here\n")
    assert tags.resolve_tags("h", None, sub, env) == ["here"]


def test_upward_walk_stops_at_git_root_and_home(tmp_path, env):
    home = tmp_path / "home"
    work = home / "work" / "deep"
    work.mkdir(parents=True)
    (home / ".alr-tags").write_text("home-tag\n")
    (tmp_path / ".alr-tags").write_text("above-home\n")
    assert tags.resolve_tags("h", None, work, env) == []
    # an inner repo without a file does not fall through to a file above it
    inner = home / "work"
    (inner / ".git").mkdir()
    (home / "work" / "deep" / "x").mkdir()
    assert tags.resolve_tags("h", None, work / "x", env) == []


# --------------------------------------------------------------- hooks

def _claude(event: dict) -> str | None:
    return taghook.claude_response(event)


# The hooks run the command core; the rc-0.1a spelling
# '/alr-tag a b' is the one-release alias for 'add a b' and says so.
ALIAS_NOTE = ("\n(note: '/alr-tag <tags>' is deprecated; use "
              "'/alr-tag add <tags>' or '/alr-tag rm <tag>')")


def _added(tags: str, turn: int = 1) -> str:
    return f"alr tags: (none) → {tags} (from turn {turn}){ALIAS_NOTE}"


def _first_reply(tags: str, turn: int = 1) -> str:
    """Claude Code's first alr reply of a session: the reply, then the one line on its label."""
    return _added(tags, turn) + "\n" + taghook.HOOK_LABEL_NOTE


def _now(harness: str, sid: str) -> list[str]:
    """The session's tags in force, from the rc-0.1b state the hooks write."""
    return taghook.tags_now(harness, sid, "") or []


def test_claude_submit_hook_blocks_with_reason(env, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    out = _claude({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                   "cwd": "/nowhere", "prompt": "/alr-tag a b"})
    body = json.loads(out)
    assert body == {
        "decision": "block",
        "reason": _first_reply("a b"),
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                               "suppressOriginalPrompt": True},
    }
    assert _now("claude-code", "s1") == ["a", "b"]


def test_claude_expansion_hook_uses_command_args(env, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    out = _claude({"hook_event_name": "UserPromptExpansion", "session_id": "s1",
                   "expansion_type": "slash_command", "command_name": "alr-tag",
                   "command_args": "x y", "prompt": "/alr-tag x y"})
    body = json.loads(out)
    assert body["decision"] == "block" and body["reason"] == _first_reply("x y")
    assert body["hookSpecificOutput"]["hookEventName"] == "UserPromptExpansion"
    assert _now("claude-code", "s1") == ["x", "y"]


def test_claude_expansion_other_command_passes(env):
    assert _claude({"hook_event_name": "UserPromptExpansion", "session_id": "s1",
                    "command_name": "review", "command_args": "a"}) is None


@pytest.mark.parametrize("prompt", [
    "fix the bug", "please /alr-tag a", "/alr-tag a\nsecond line", "",
])
def test_claude_non_command_prompt_is_silent(prompt, env, monkeypatch, capsys):
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": prompt})))
    assert taghook.claude_main() == 0
    assert capsys.readouterr().out == ""
    assert not Path(env["ALR_EMIT_HOME"], "sessions").exists()


def test_claude_hook_main_prints_json_and_exits_zero(env, monkeypatch, capsys):
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
         "prompt": "alr-tag: z"})))
    assert taghook.claude_main() == 0
    assert json.loads(capsys.readouterr().out)["reason"] == _first_reply("z")


def test_claude_hook_internal_error_exits_zero(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(taghook.commands, "run", boom)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
         "prompt": "/alr-tag a"})))
    assert taghook.claude_main() == 0
    cap = capsys.readouterr()
    assert cap.out == "" and "tagging failed (RuntimeError)" in cap.err and cap.err.count("\n") == 1
    assert "disk on fire" not in cap.err   # the message is never shown


def test_hook_garbage_stdin_exits_zero(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert taghook.claude_main() == 0
    assert capsys.readouterr().out == ""


def test_grok_hook(env, monkeypatch, capsys):
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hookEventName": "user_prompt_submit", "sessionId": "g1",
         "cwd": "/nowhere", "prompt": "alr-tag: a b"})))
    assert taghook.grok_main() == 0
    # the command takes no turn index, so the change is from the first real turn
    assert json.loads(capsys.readouterr().out) == {
        "decision": "block", "reason": _added("a b", turn=1)}
    assert _now("grok-cli", "g1") == ["a", "b"]
    # an ordinary prompt and a different event stay silent
    for payload in (
        {"hook_event_name": "UserPromptSubmit", "session_id": "g1", "prompt": "hi"},
        {"hook_event_name": "Stop", "session_id": "g1", "prompt": "alr-tag: q"},
    ):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert taghook.grok_main() == 0
        assert capsys.readouterr().out == ""


@needs_real_captures
def test_grok_hook_real_payload_with_a_leading_space(env, monkeypatch, capsys):
    """The REAL Grok 1.0.50 UserPromptSubmit capture: the prompt arrived as
    " /alr-tag probe:e6" and, before the fix, passed through untagged."""
    payload = json.loads((GROK_HOOKS / "user-prompt-submit-alr-tag.json").read_text())
    assert payload["prompt"] == " /alr-tag probe:e6"
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert taghook.grok_main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "decision": "block", "reason": _added("probe:e6", turn=1)}
    assert _now("grok-cli", payload["sessionId"]) == ["probe:e6"]


def test_claude_hook_prompt_with_a_leading_space(env, monkeypatch, capsys):
    """Claude Code sends a typed " /alr-tag" (not a slash command) as UserPromptSubmit."""
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
         "prompt": " /alr-tag probe:e6"})))
    assert taghook.claude_main() == 0
    assert json.loads(capsys.readouterr().out)["reason"] == _first_reply("probe:e6")


# ------------------------------------------------------- emission (claude)

def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def _stop_hook(monkeypatch, sink: Path, transcript: Path, cwd: str, event="Stop"):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
        "hook_event_name": event, "session_id": S,
        "transcript_path": str(transcript), "cwd": cwd})))
    return claude_main(["--sink", str(sink), "--agent-id", "a1", "--event", event])


def test_tag_set_mid_session_lands_on_later_records_only(tmp_path, monkeypatch):
    tree = tmp_path / "projects"
    shutil.copytree(MULTI, tree)
    transcript = tree / "demo-project" / f"{S}.jsonl"
    full = transcript.read_text().splitlines(keepends=True)
    sink = tmp_path / "sink.jsonl"
    proj = tmp_path / "work"
    proj.mkdir()
    # the first part of the session is emitted untagged
    keep = len(full) // 2
    transcript.write_text("".join(full[:keep]))
    assert _stop_hook(monkeypatch, sink, transcript, str(proj)) == 0
    before = _lines(sink)
    assert before and all("tags" not in r for r in before)
    # tag, then the rest arrives
    tags.apply_command("claude-code", S, ["phase-2"], cwd=proj)
    transcript.write_text("".join(full))
    assert _stop_hook(monkeypatch, sink, transcript, str(proj)) == 0
    after = _lines(sink)
    assert after[: len(before)] == before  # nothing rewritten
    new = after[len(before):]
    assert new and all(r["tags"] == ["phase-2"] for r in new)
    assert all(validate_record(r)[0] for r in after)


def test_session_grain_record_carries_tags(tmp_path, monkeypatch):
    tree = tmp_path / "projects"
    shutil.copytree(MULTI, tree)
    transcript = tree / "demo-project" / f"{S}.jsonl"
    sink = tmp_path / "sink.jsonl"
    monkeypatch.setenv("ALR_TAGS", "ci")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
        "hook_event_name": "SessionEnd", "session_id": S,
        "transcript_path": str(transcript), "cwd": str(tmp_path)})))
    assert claude_main(["--sink", str(sink), "--agent-id", "a1", "--grain", "session"]) == 0
    recs = _lines(sink)
    assert recs and all(r["tags"] == ["ci"] for r in recs)


def test_turn_hook_session_record_carries_tags(tmp_path, monkeypatch):
    tree = tmp_path / "projects"
    shutil.copytree(MULTI, tree)
    transcript = tree / "demo-project" / f"{S}.jsonl"
    sink = tmp_path / "sink.jsonl"
    proj = tmp_path / "work"
    proj.mkdir()
    (proj / ".alr-tags").write_text("from-project\n")
    assert _stop_hook(monkeypatch, sink, transcript, str(proj)) == 0
    recs = _lines(sink)
    session = [r for r in recs if r["request_id"] == S]
    turns = [r for r in recs if r["request_id"] != S]
    assert session and turns
    assert all(r["tags"] == ["from-project"] for r in recs)


# ---------------------------------------------------------- emission (grok)

@needs_real_captures
def test_grok_tui_records_carry_tags_and_validate(tmp_path, monkeypatch):
    home = tmp_path / "grok-home"
    shutil.copytree(GROK_HOME, home)
    sink = tmp_path / "sink.jsonl"
    tags.apply_command("grok-cli", GROK_PARENT, ["g-tag"])
    payload = (GROK_HOOKS / "session-end.json").read_text()
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert grok_tui.main(["--sink", str(sink), "--grok-home", str(home),
                          "--agent-id", "t"]) == 0
    recs = _lines(sink)
    assert recs and all(r["tags"] == ["g-tag"] for r in recs)
    assert all(validate_record(r)[0] for r in recs)


@needs_real_captures
def test_grok_tui_builder_output_unchanged_fields(tmp_path):
    home = tmp_path / "grok-home"
    shutil.copytree(GROK_HOME, home)
    sess = grok_tui.locate_session(home, GROK_PARENT, ["/capture/cwd"])
    recs = grok_tui.session_records(sess, children=True, agent_id="t")
    top = [r for r in recs if "parent_request_id" not in r]
    kids = [r for r in recs if "parent_request_id" in r]
    assert top and all("turn_index" in r for r in top)
    assert kids and all(r["parent_inclusion"] == "included_in_parent" for r in kids)
    assert all("turn_index" not in r for r in kids)


# ------------------------------------------- emission (headless/sdk/hermes)

@needs_real_captures
def test_headless_and_sdk_use_env_and_process_cwd_project_file(tmp_path, monkeypatch):
    work = tmp_path / "w"
    work.mkdir()
    (work / ".alr-tags").write_text("filetag\n")
    monkeypatch.chdir(work)
    monkeypatch.setenv("ALR_TAGS", "envtag")
    usage = {"input_tokens": 3, "output_tokens": 4}
    rec = record_from_sdk_usage(usage, agent_id="a", model="m", request_id="r1")
    assert rec["tags"] == ["filetag", "envtag"]
    assert validate_record(rec)[0]
    payload = json.loads((PACKAGE_ROOT / "fixtures" / "grok" / "result-cost-reported.json").read_text())
    rec = record_from_grok_json(payload, agent_id="a")
    assert rec["tags"] == ["filetag", "envtag"]
    assert validate_record(rec)[0]


def test_sdk_session_file_applies_by_session_id(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tags.apply_command("anthropic-sdk", "sess-9", ["later"])
    usage = {"input_tokens": 1, "output_tokens": 1}
    first = record_from_sdk_usage(usage, agent_id="a", request_id="r1", session_id="sess-0")
    second = record_from_sdk_usage(usage, agent_id="a", request_id="r2", session_id="sess-9")
    assert "tags" not in first and second["tags"] == ["later"]


def test_hermes_records_carry_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ALR_TAGS", "hx")
    records: list[dict] = []
    obs = AlrEmitObserver(agent_id="a", record_sink=records.append)
    obs.capture_api_usage(turn_id="t1", session_id="s", usage={"input_tokens": 1,
                          "output_tokens": 1}, model="m", started_at=1.0, ended_at=2.0)
    obs.flush_turn(turn_id="t1", session_id="s", cost_usd=None)
    assert records and records[0]["tags"] == ["hx"]
    assert validate_record(records[0])[0]


def test_record_without_any_tags_has_no_tags_field(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rec = record_from_sdk_usage({"input_tokens": 1, "output_tokens": 1},
                                agent_id="a", request_id="r")
    assert "tags" not in rec


# ------------------------------------------------------------ edge cases

@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows refuses to delete a directory that is a process's cwd",
)
def test_stamp_survives_deleted_cwd(tmp_path, monkeypatch, env):
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    monkeypatch.setenv("ALR_TAGS", "envtag")
    assert tags.stamp("claude-code", "s1") == ["envtag"]
    from alr_emit.adapters.claude_code import _tags_for
    assert _tags_for("s1", None) == ["envtag"]


def test_stamp_never_raises(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("kaput")
    monkeypatch.setattr(tags, "resolve_tags", boom)
    assert tags.stamp("claude-code", "s1", "/x") is None
    err = capsys.readouterr().err
    # the note names the class only: an exception message may quote a configured value
    assert "RuntimeError" in err and "kaput" not in err and err.count("\n") == 1
    rec = record_from_sdk_usage({"input_tokens": 1, "output_tokens": 1},
                                agent_id="a", request_id="r")
    assert "tags" not in rec


def test_invalid_tag_noted_once_per_process(env, capsys):
    env["ALR_TAGS"] = "bad!once"
    tags._NOTED.clear()
    for _ in range(3):
        tags.resolve_tags("h", None, None, env)
    err = capsys.readouterr().err
    assert err.count("dropping 1 invalid tag from ALR_TAGS (entry 1)") == 1
    assert "bad!once" not in err


def test_parallel_session_writers_lose_no_update(env):
    import threading
    names = [f"t{i}" for i in range(24)]
    errs = []

    def add(name):
        try:
            tags.apply_command("claude-code", "par", [name], env=env)
        except Exception as exc:  # pragma: no cover
            errs.append(exc)

    threads = [threading.Thread(target=add, args=(n,)) for n in names]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errs
    assert sorted(tags.resolve_tags("claude-code", "par", None, env)) == sorted(names)
    leftovers = [p.name for p in Path(env["ALR_EMIT_HOME"], "sessions", "claude-code").iterdir()]
    assert not [n for n in leftovers if n.endswith(".tmp")]


def test_symlinked_cwd_cannot_read_home_file(tmp_path, env):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".alr-tags").write_text("home-tag\n")
    link = tmp_path / "link"
    link.symlink_to(home)
    assert tags.resolve_tags("h", None, link, env) == []
    assert tags.resolve_tags("h", None, home, env) == ["home-tag"]
    sub = home / "w"
    sub.mkdir()
    (sub / ".git").mkdir()
    link2 = tmp_path / "link2"
    link2.symlink_to(sub)
    assert tags.resolve_tags("h", None, link2, env) == []


def test_cwd_outside_home_reads_own_file_and_git_ancestor_only(tmp_path, env):
    base = tmp_path / "elsewhere"
    deep = base / "a" / "b"
    deep.mkdir(parents=True)
    (tmp_path / ".alr-tags").write_text("far\n")
    (base / ".alr-tags").write_text("mid\n")
    assert tags.resolve_tags("h", None, deep, env) == []
    (base / ".git").mkdir()
    assert tags.resolve_tags("h", None, deep, env) == ["mid"]


def test_namespaced_expansion_command_name(env, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_HOME", env["ALR_EMIT_HOME"])
    out = _claude({"hook_event_name": "UserPromptExpansion", "session_id": "s1",
                   "command_name": "alr-emit:alr-tag", "command_args": "ns"})
    assert json.loads(out)["reason"] == _first_reply("ns")
    assert _claude({"hook_event_name": "UserPromptExpansion", "session_id": "s1",
                    "command_name": "x:not-alr-tag", "command_args": "ns"}) is None
