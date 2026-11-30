"""``/alr-turns`` and the record file it reads.

``/alr-turns [n]`` lists the last n turns (default 5) by their 1-based eager
index with the tags in force at each turn's start, and flags a turn whose
record has not reached the record file. With no records handed in, the core
reads the record file the resolved config names (``$ALR_EMIT_SINK`` >
``log_dir``), the same file ``resolve_sink_path`` gives the emitters.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from alr_emit import commands as cmd
from alr_emit import config, kit, taghook
from alr_emit.sink import DEFAULT_SINK, JsonlSink, resolve_sink_path

S = "5e551011-0000-4000-8000-0000000000b3"


def _user_config(text: str) -> None:
    import os

    path = Path(os.environ["XDG_CONFIG_HOME"]) / "openalr"
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.toml").write_text(text, encoding="utf-8")


def _record(harness: str, n: int, *, session: str = S, eager: bool = True, **extra) -> dict:
    rec = {"alr_schema": "alr/0.1", "harness": harness, "session_id": session,
           "request_id": f"{session}:{n}", "alr_id": f"a-{session}-{n}",
           "turn_index": n, "model": "m-1", "tokens": {"input": 100 + n, "output": n},
           "cost_usd": 0.001 * n, **extra}
    if eager:
        rec["turn_index_space"] = "eager"
    return rec


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    d = tmp_path / "records"
    _user_config(f'log_dir = "{d.as_posix()}"\n')
    return d


def _ctx(harness: str, tmp_path: Path) -> cmd.Context:
    return cmd.Context(harness=harness, session_id=S, cwd=str(tmp_path), who="tester")


# ------------------------------------------------------------- the record file

def test_resolve_sink_path_follows_a_configured_log_dir(log_dir, tmp_path, monkeypatch):
    assert resolve_sink_path(cwd=tmp_path) == log_dir / "records.jsonl"
    monkeypatch.setenv("ALR_LOG_DIR", str(tmp_path / "env-dir"))
    assert resolve_sink_path(cwd=tmp_path) == tmp_path / "env-dir" / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "file.jsonl"))
    assert resolve_sink_path(cwd=tmp_path) == tmp_path / "file.jsonl"
    assert resolve_sink_path(tmp_path / "arg.jsonl") == tmp_path / "arg.jsonl"


def test_an_unset_log_dir_keeps_the_rc01a_record_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    assert resolve_sink_path(cwd=tmp_path) == DEFAULT_SINK
    cfg = config.load_config(tmp_path)
    assert cfg.values["log_dir"] == "~/.alr-emit" and cfg.sources["log_dir"] == "default"


def test_a_project_config_log_dir_never_moves_the_record_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".alr").mkdir()
    (repo / ".alr" / "config.toml").write_text(f'log_dir = "{(tmp_path / "p").as_posix()}"\n')
    (repo / "src").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    assert resolve_sink_path(cwd=repo / "src") == resolve_sink_path(cwd=outside)
    assert resolve_sink_path(cwd=repo / "src") != tmp_path / "p" / "records.jsonl"


def test_an_unreadable_config_falls_back_to_the_default_file(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.delenv("ALR_EMIT_HOME", raising=False)
    _user_config("log_dir = [broken\n")
    assert resolve_sink_path(cwd=tmp_path) == DEFAULT_SINK
    assert "config unreadable" in capsys.readouterr().err


def test_record_file_expands_the_home_tilde():
    cfg = config.load_config(None, {"HOME": "/h", "XDG_CONFIG_HOME": "/nonexistent-cfg"})
    assert config.record_file(cfg, {"HOME": "/h"}) == Path("/h/.alr-emit/records.jsonl")


def test_purge_names_a_configured_record_file(tmp_path, monkeypatch, log_dir):
    import os

    log_dir.mkdir()
    (log_dir / "records.jsonl").write_text("{}\n")
    env = {k: v for k, v in os.environ.items() if k != "ALR_EMIT_SINK"}
    assert log_dir / "records.jsonl" in kit.purge_paths(tmp_path / "home", env)


# ------------------------------------------------------------- /alr-turns

def test_default_five_one_based_with_the_tags_in_force_and_the_open_turn(tmp_path, log_dir):
    ctx = _ctx("grok-cli", tmp_path)
    for n in range(1, 8):
        if n == 4:
            cmd.run("/alr-tag add phase-b", ctx)
        cmd.turn_start(ctx, n)
    sink = JsonlSink(log_dir / "records.jsonl")
    for n in range(1, 7):
        sink(_record("grok-cli", n))
    text = cmd.run("/alr-turns", ctx).text
    lines = text.splitlines()
    assert lines[0] == "#  started (UTC)  model  in/out tok  cost  tags"
    assert [ln.split()[0] for ln in lines[1:6]] == ["3", "4", "5", "6", "7"]
    assert lines[1].endswith("(none)")          # turn 3: before the change
    assert lines[2].endswith("phase-b")         # turn 4: the change applies from here
    assert "104/4" in lines[2] and "$0.0040" in lines[2]
    assert "(not yet emitted)" in lines[5] and lines[5].endswith("phase-b")
    assert lines[6] == "turn 7 not yet emitted"
    assert len(cmd.run("/alr-turns 20", ctx).text.splitlines()) == 1 + 7 + 1


def test_status_names_the_record_file_turns_reads(tmp_path, log_dir):
    ctx = _ctx("grok-cli", tmp_path)
    assert cmd.run("/alr-ctl status", ctx).text.endswith(
        f"sink file {log_dir / 'records.jsonl'}")


def test_only_this_sessions_eager_records_of_this_harness_count(tmp_path, log_dir):
    ctx = _ctx("claude-code", tmp_path)
    cmd.turn_start(ctx, 1)
    cmd.turn_start(ctx, 2)
    sink = JsonlSink(log_dir / "records.jsonl")
    sink(_record("grok-cli", 1))                 # another harness
    sink(_record("claude-code", 2, session="other"))
    sink(_record("claude-code", 2, eager=False))  # a fallback index: not this space
    text = cmd.run("/alr-turns", ctx).text
    assert text.splitlines()[-1] == "turns 1, 2 not yet emitted"


def test_a_restated_record_replaces_the_earlier_one(tmp_path, log_dir):
    ctx = _ctx("claude-code", tmp_path)
    cmd.turn_start(ctx, 1)
    sink = JsonlSink(log_dir / "records.jsonl")
    sink(_record("claude-code", 1, cost_usd=None))
    sink(_record("claude-code", 1, cost_usd=0.5))   # same request: the exit-time cost
    line = cmd.run("/alr-turns", ctx).text.splitlines()[1]
    assert "$0.5000" in line and "not yet" not in line


def test_a_claude_code_turn_shows_its_share_as_alr_turns_does(tmp_path, log_dir):
    """A Claude Code turn's cost is inside its session's: the turn record carries no
    ``cost_usd`` of its own but states its share (``cost_share_usd``). /alr-turns shows
    that share with the figure and label ``alr turns`` uses, never an em dash."""
    import io

    from alr_emit.record import build_record
    from alr_emit.viewer import cli

    def turn(n, share=None, allocation=None):
        rec = build_record(
            request_id=f"{S}:{n}", agent_id="agent-1", outcome="ok", harness="claude-code",
            finished_at=f"2026-10-23T10:2{n}:00Z", emitted_at=f"2026-10-23T10:2{n}:00Z",
            cost_usd=None, pricing_source="harness_reported", cost_basis="api-equivalent",
            session_id=S, turn_index=n, tokens={"input": 100 + n, "output": n}, model="m-1",
            parent_request_id=S, parent_inclusion="cost_in_parent", cost_share_usd=share,
            cost_allocation=allocation)
        rec["turn_index_space"] = "eager"
        return rec

    ctx = _ctx("claude-code", tmp_path)
    for n in (1, 2, 3):
        cmd.turn_start(ctx, n)
    sink = JsonlSink(log_dir / "records.jsonl")
    sink(turn(1, 0.03))                              # the sink's own figure for the turn
    sink(turn(2, 0.02, "price-weighted"))            # allocated at session end
    sink(turn(3))                                    # no share yet
    lines = cmd.run("/alr-turns", ctx).text.splitlines()
    assert "  share $0.0300 a  " in lines[1]
    assert "  share $0.0200 a alloc.  " in lines[2]
    assert f"  {chr(0x2014)}  " in lines[3] and "share" not in lines[3]
    out = io.StringIO()
    assert cli.main(["turns", S, str(log_dir / "records.jsonl")], out=out) == 0
    listed = out.getvalue()
    assert "share $0.0300 a" in listed and "share $0.0200 a alloc." in listed


def test_a_hostile_cost_basis_on_a_share_is_shown_as_unstated(tmp_path, log_dir):
    ctx = _ctx("claude-code", tmp_path)
    cmd.turn_start(ctx, 1)
    sink = JsonlSink(log_dir / "records.jsonl")
    sink(_record("claude-code", 1, parent_request_id=S, parent_inclusion="cost_in_parent",
                 cost_usd=None, cost_share_usd=0.5, cost_basis=["\x1b[31m"]))
    line = cmd.run("/alr-turns", ctx).text.splitlines()[1]
    assert "share $0.5000 ?" in line and "\x1b" not in line


def test_a_stopped_turn_shows_its_gap_not_a_warning(tmp_path, log_dir):
    ctx = _ctx("grok-cli", tmp_path)
    cmd.run("/alr-ctl stop lunch", ctx)
    cmd.turn_start(ctx, 1)
    text = cmd.run("/alr-turns", ctx).text
    assert "unmetered: lunch" in text and "not yet emitted" not in text


def test_turns_is_resend_safe_and_writes_nothing(tmp_path, log_dir):
    ctx = _ctx("grok-cli", tmp_path)
    cmd.turn_start(ctx, 1)
    first = cmd.run("/alr-turns", ctx)
    assert first.records == [] and not first.changed
    assert cmd.run("/alr-turns", ctx).text == first.text
    assert ctx.store().changes() == []


# ------------------------------------------------------------- the three harnesses

def test_claude_code_answers_turns_from_the_configured_file(tmp_path, log_dir):
    ctx = _ctx("claude-code", tmp_path)
    cmd.turn_start(ctx, 1)
    JsonlSink(log_dir / "records.jsonl")(_record("claude-code", 1))
    out = json.loads(taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "cwd": str(tmp_path),
        "transcript_path": str(tmp_path / "none.jsonl"), "prompt": "/alr-turns"}))
    assert out["decision"] == "block"
    assert out["reason"].splitlines()[1].startswith("1  ") and "101/1" in out["reason"]


def test_grok_answers_turns_from_the_configured_file(tmp_path, log_dir):
    ctx = _ctx("grok-cli", tmp_path)
    cmd.turn_start(ctx, 1)
    cmd.turn_start(ctx, 2)
    JsonlSink(log_dir / "records.jsonl")(_record("grok-cli", 1))
    out = json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": S, "cwd": str(tmp_path),
        "prompt": "alr-turns 2"}))
    assert out["decision"] == "block"
    assert "101/1" in out["reason"] and out["reason"].endswith("turn 2 not yet emitted")


def test_hermes_answers_turns_from_the_configured_file(tmp_path, log_dir, monkeypatch):
    from alr_emit.adapters.hermes import AlrEmitObserver

    monkeypatch.chdir(tmp_path)
    obs = AlrEmitObserver(agent_id="capture")
    assert obs.record_sink.path == log_dir / "records.jsonl"
    hctx = _ctx("hermes", tmp_path)
    cmd.turn_start(hctx, 1)
    JsonlSink(log_dir / "records.jsonl")(_record("hermes", 1))
    text = obs.run_command("alr-turns", "", session_id=S)
    assert text.splitlines()[1].startswith("1  ") and "101/1" in text
