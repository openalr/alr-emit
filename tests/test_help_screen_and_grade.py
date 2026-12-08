"""The in-session help screen, ``/alr-help`` and its alias ``/alr``, ``help`` after
any command, ``/alr-grade``, and the version on ``/alr-ctl`` and ``alr --version``.

Every help, grade and version reply is answered by the hook (or Hermes's command
handler): no model call, no turn, and no record for the command itself; the grade
event is the one write, through the shell ``alr grade``'s own writer.
"""

from __future__ import annotations

import importlib.metadata
import io
import json
import uuid
from pathlib import Path

import pytest
from fake_hermes import hermes_home_of, profile_layout

import alr_emit
from alr_emit import about, commands, kit, taghook
from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.record import build_record
from alr_emit.session import TURN_LINE, SessionStore
from alr_emit.sink import JsonlSink
from alr_emit.validate import validate_grade
from alr_emit.viewer import cli

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
# /alr shares /alr-help's row (the same screen), so its own row is not counted
SLASH_ROWS = sum(len(commands.COMMAND_FORMS[name]) for name in kit.INSTALLED_COMMANDS
                 if name != commands.ALIAS)
PLAN_ROWS = 1       # /alr-plan's entry: one row
# The shell verbs of the screen before /alr-plan was added: every one stays on it.
BASE_SHELL_VERBS = ("summary", "turns", "tag", "grade", "check", "report", "dashboard",
                    "install")


def _sid() -> str:
    return f"s-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def sink(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(path))
    return path


def _ctx(harness: str = "claude-code", sid: str | None = None) -> commands.Context:
    return commands.Context(harness=harness, session_id=sid or _sid(), who="tester")


def _managed(monkeypatch, tmp_path) -> None:
    cfg = tmp_path / "xdg" / "openalr" / "config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('profile = "managed"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def _store(ctx: commands.Context) -> SessionStore:
    return SessionStore(ctx.harness, ctx.session_id)


def _screen(profile: str = "personal", emitting: bool = True) -> str:
    return commands.help_screen(profile, emitting)


# ------------------------------------------------------------- the screen

@pytest.mark.parametrize("profile", ["personal", "managed"])
def test_the_screen_fits_24_rows_by_80_columns(profile, monkeypatch):
    for version in (about.installed_version(), "10.20.300rc400"):
        monkeypatch.setattr(commands, "installed_version", lambda v=version: v)
        lines = _screen(profile).splitlines()
        assert len(lines) <= 24, len(lines)
        assert max(len(line) for line in lines) <= 80, max(lines, key=len)


def test_the_screen_lists_every_installed_command_and_verb_one_line_each():
    lines = _screen().splitlines()
    assert lines[0] == f"alr-emit {about.installed_version()} · profile personal · metering on"
    slash = lines[1:1 + SLASH_ROWS]
    expected = [" ".join(p for p in ("/alr, /alr-help" if name == "alr-help" else f"/{name}",
                                     verb, args) if p)
                for name in kit.INSTALLED_COMMANDS if name != "alr"
                for verb, args, _what, _lock in commands.COMMAND_FORMS[name]]
    # a usage wider than the column (the move's) runs on, one space before its text
    assert [line[:max(commands.SLASH_COLUMN, len(usage) + 1)].rstrip()
            for line, usage in zip(slash, expected)] == expected
    assert all(line.startswith(usage + " ") for line, usage in zip(slash, expected))
    # /alr and /alr-help print the same screen: one row names both
    folded = [line for line in lines if line.startswith(("/alr ", "/alr,", "/alr-help"))]
    assert folded == [f"{'/alr, /alr-help':<{commands.SLASH_COLUMN - 1}} "
                      "this screen (also: help after any command)"]
    # the verb tables the commands dispatch are the rows the screen lists
    assert set(commands.COMMAND_FORMS) == set(kit.INSTALLED_COMMANDS) == set(commands.NAMES)
    assert commands.TAG_VERBS == ("list", "set", "add", "rm", "move", "clear", "undo")
    # a folded verb is named in the text of the row it is folded into
    rows = {verb: what for verb, _args, what, _lock in commands.TAG_VERB_TABLE}
    assert [(v, r) for v, r in commands.TAG_FOLDED_VERBS if v not in rows[r]] == []
    assert commands.CTL_VERBS == ("status", "start", "stop", "config")
    # /alr-plan, the agent interview, in its own entry after the hook commands: one row
    plan = lines[1 + SLASH_ROWS:1 + SLASH_ROWS + PLAN_ROWS]
    assert plan == commands.plan_rows()
    assert plan == [f"{'/alr-plan, /alr-prices':<{commands.SLASH_COLUMN - 1}} "
                    "agent interviews: a plan, a local rate"]
    assert [line for line in lines if "alr-plan" in line] == plan
    shell = lines[1 + SLASH_ROWS + PLAN_ROWS:-1]
    # every shell verb the screen listed before /alr-plan is still on it, within 24 rows
    assert commands.SHELL_VERBS == BASE_SHELL_VERBS
    assert [line.split()[1] for line in shell] == list(BASE_SHELL_VERBS)
    assert len(lines) <= 24 and max(len(line) for line in lines) <= 80
    helps = commands._shell_help()
    for line, verb in zip(shell, commands.SHELL_VERBS):
        assert helps[verb].startswith(line[commands.SHELL_COLUMN:]), line
    assert lines[-1] == "more: https://openalr.org/, and alr <verb> --help"


def test_a_new_installed_command_reaches_the_screen(monkeypatch):
    monkeypatch.setattr(commands, "NAMES", (*commands.NAMES, "alr-extra"))
    monkeypatch.setitem(commands.COMMAND_FORMS, "alr-extra", (("", "", "a new one", None),))
    assert "/alr-extra" in _screen()
    assert len(_screen().splitlines()) <= 24       # a shell verb gave way, not a slash line
    assert "alr install" not in _screen()


def test_the_managed_profile_marks_the_verbs_it_locks():
    personal = {line.split()[0] + " " + line.split()[1]: line for line in _screen().splitlines()[1:]}
    managed = {line.split()[0] + " " + line.split()[1]: line
               for line in _screen("managed").splitlines()[1:]}
    assert "locked" not in _screen()
    assert "profile managed" in _screen("managed").splitlines()[0]
    locked = sorted(k for k, line in managed.items() if "locked" in line)
    assert locked == ["/alr-ctl config", "/alr-ctl stop"]
    assert {k for k in personal if personal[k] != managed[k]} == {*locked, "/alr-ctl start"}


def test_the_managed_profile_shows_the_reason_start_requires():
    start = {profile: next(line for line in _screen(profile).splitlines()
                           if line.startswith("/alr-ctl start"))
             for profile in ("personal", "managed")}
    assert start["personal"].startswith("/alr-ctl start [<reason>] ")
    assert start["managed"].startswith("/alr-ctl start <reason> ")
    assert "required" in start["managed"] and "locked" not in start["managed"]


def test_a_stopped_session_shows_metering_off():
    assert _screen(emitting=False).splitlines()[0].endswith("· metering off")


# ------------------------------------------------------------- /alr-help and /alr

@pytest.mark.parametrize("prompt", ["/alr-help", "/alr-help help", "alr-help", "alr-help:",
                                    "/alr", "/alr help", " /alr  "])
def test_help_and_its_alias_print_the_screen(prompt, sink):
    ctx = _ctx()
    result = commands.run(prompt, ctx)
    assert result.text == _screen()
    assert result.records == [] and result.refused is None


@pytest.mark.parametrize("prompt,arg", [("/alr-help tag", "tag"), ("/alr-help x y", "x y"),
                                        ("/alr tag add x", "tag add x"), ("/alr status", "status")])
def test_an_argument_is_named_unknown_then_the_screen(prompt, arg, sink):
    ctx = _ctx()
    result = commands.run(prompt, ctx)
    assert result.text == f"unknown: {arg}\n{_screen()}"
    assert _store(ctx).changes() == []       # /alr dispatches nothing
    assert commands.run("/alr-tag", ctx).text.startswith("alr tags: (none)")


@pytest.mark.parametrize("prompt", ["alr summary", "alr: help", "alr", "/alrx", "/alr-helpx",
                                    "please /alr-help"])
def test_alr_is_a_command_only_in_its_slash_form(prompt):
    assert commands.recognize(prompt) is None


# ------------------------------------------------------------- help after any command

@pytest.mark.parametrize("prompt", ["/alr-ctl help", "/alr-turns help", "/alr-grade help",
                                    "/alr-tag help", "alr-ctl: help"])
def test_help_after_any_command_prints_the_screen(prompt, sink):
    ctx = _ctx()
    assert commands.run(prompt, ctx).text == _screen()
    assert _store(ctx).changes() == []


def test_a_bare_tag_help_tags_nothing_but_add_help_adds_it(sink):
    ctx = _ctx()
    commands.run("/alr-tag help", ctx)
    assert commands.run("/alr-tag list", ctx).text == "alr tags: (none)"
    assert _store(ctx).changes() == []
    added = commands.run("/alr-tag add help", ctx)
    assert added.changed and added.text.startswith("alr tags: (none) → help")


def test_help_answers_with_no_session_from_the_configuration(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    ctx = commands.Context(harness="hermes", session_id="")
    assert commands.run("/alr-help", ctx).text == _screen("managed")
    assert commands.run("/alr-ctl", ctx).refused == "unsafe_session"


# ------------------------------------------------------------- /alr-grade

def _turn(sid: str, n: int, *, harness: str = "claude-code", at: str = "2026-11-06T10:00:0",
          **extra) -> dict:
    record = build_record(request_id=f"{sid}:t{n:04d}", agent_id="agent", outcome="ok",
                          finished_at=f"{at}{n}Z", cost_usd=None, pricing_source="unknown",
                          harness=harness, session_id=sid, turn_index=n, **extra)
    return commands.stamp_eager(record, n)


def _write(path: Path, *records: dict) -> None:
    sink = JsonlSink(path)
    for record in records:
        sink(record)


def _grades(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [d for d in map(json.loads, lines) if d.get("alr_schema") == "alr-grade/0.1"]


def _aux(sid: str) -> dict:
    """An auxiliary call outside a turn (Hermes's title call): its own record, no turn."""
    return build_record(request_id=f"aux-{uuid.uuid4().hex[:8]}", agent_id="agent",
                        outcome="ok", finished_at="2026-11-06T11:00:00Z", cost_usd=None,
                        pricing_source="unknown", harness="claude-code", session_id=sid,
                        task_class="aux:title")


def test_grade_takes_the_last_finished_turn_never_an_aux_or_subagent_record(sink):
    ctx = _ctx()
    sid = ctx.session_id
    child = _turn(sid, 7, parent_request_id=f"{sid}:t0002")
    child["request_id"] = f"{sid}:sub:x:t0007"
    _write(sink, _turn(sid, 1), _turn(sid, 2), _aux(sid), child, _turn(_sid(), 9))
    result = commands.run("/alr-grade 4", ctx)
    assert result.text == "alr grade: turn 2 graded 4/5" and result.refused is None
    [grade] = _grades(sink)
    assert grade["request_id"] == f"{sid}:t0002" and grade["grade"] == 4
    assert grade["grader"] == "tester" and "comment" not in grade
    assert validate_grade(grade) == (True, "")


def test_grade_turn_n_and_a_comment(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 2))
    assert commands.run("/alr-grade 5 turn 1", ctx).text == "alr grade: turn 1 graded 5/5"
    assert commands.run("/alr-grade 2  good work, mostly", ctx).text == (
        "alr grade: turn 2 graded 2/5 with a comment")
    first, second = _grades(sink)
    assert (first["request_id"], first["grade"]) == (f"{sid}:t0001", 5)
    assert (second["request_id"], second["comment"]) == (f"{sid}:t0002", "good work, mostly")


@pytest.mark.parametrize("prompt,code", [
    ("/alr-grade 0", "bad_grade"), ("/alr-grade 6", "bad_grade"),
    ("/alr-grade 4.5", "bad_grade"), ("/alr-grade x", "bad_grade"), ("/alr-grade -3", "bad_grade"),
    ("/alr-grade ٤", "bad_grade"), ("/alr-grade 4 turn", "usage"),
    ("/alr-grade 4 turn x", "usage"), ("/alr-grade 4 turn 0", "usage"),
    ("/alr-grade 4 turn 9", "unknown_turn"),
])
def test_a_bad_grade_or_turn_is_refused_and_writes_nothing(prompt, code, sink):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 1))
    before = sink.read_bytes()
    result = commands.run(prompt, ctx)
    assert result.refused == code
    assert result.text.startswith(f"alr grade: refused ({code}): ")
    assert result.text.endswith("; nothing changed")
    assert sink.read_bytes() == before


def test_no_finished_turn_yet_is_refused(sink):
    ctx = _ctx()
    commands.turn_start(ctx, 1)       # a turn open, not finished: no record yet
    _write(sink, _aux(ctx.session_id))
    before = sink.read_bytes()
    result = commands.run("/alr-grade 3", ctx)
    assert result.refused == "no_finished_turn" and result.text.endswith("nothing changed")
    assert sink.read_bytes() == before


def test_grade_writes_through_the_shell_grade_writer(sink, monkeypatch):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 1))
    calls = []
    real = cli.write_grade
    monkeypatch.setattr(cli, "write_grade", lambda *a: calls.append(a) or real(*a))
    commands.run("/alr-grade 3 fine", ctx)
    assert calls == [(sink, f"{ctx.session_id}:t0001", 3, "tester", "fine")]
    out = io.StringIO()
    assert cli.main(["grade", "last", "5", "--grader", "tester", "--file", str(sink)], out) == 0
    assert len(calls) == 2 and len(_grades(sink)) == 2


# ------------------------------------------------------------- the version

def test_status_starts_with_the_version_and_config_with_the_header(sink):
    ctx = _ctx()
    version = importlib.metadata.version("alr-emit")
    assert commands.run("/alr-ctl", ctx).text.startswith(f"alr-emit {version} · emitting · ")
    assert commands.run("/alr-ctl status", ctx).text.startswith(f"alr-emit {version} · ")
    config = commands.run("/alr-ctl config", ctx).text.splitlines()
    assert config[0] == f"alr-emit {version} · profile personal · metering on"
    assert config[1] == "alr config:"
    commands.run("/alr-ctl stop lunch", ctx)
    assert commands.run("/alr-ctl config", ctx).text.splitlines()[0].endswith("metering off")


def test_the_version_is_the_installed_metadata(sink, monkeypatch):
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "7.8.9")
    assert about.installed_version() == "7.8.9"
    assert commands.run("/alr-ctl", _ctx()).text.startswith("alr-emit 7.8.9 · ")
    assert _screen().startswith("alr-emit 7.8.9 · ")


def test_alr_version_prints_the_version_and_exits_0(capsys):
    with pytest.raises(SystemExit) as exit_:
        cli.main(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out == (
        f"OpenALR alr-emit {importlib.metadata.version('alr-emit')}\n")


def test_alr_version_names_openalr_and_the_release_exactly(capsys):
    """The exact line, the trademark specimen: the mark is OpenALR, one word, that case."""
    with pytest.raises(SystemExit) as exit_:
        cli.main(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out == "OpenALR alr-emit 0.1.2\n"
    assert alr_emit.__version__ == "0.1.2"


def test_every_version_line_reads_the_package_metadata(sink, monkeypatch, capsys):
    """One source: a version the metadata answers reaches alr --version, the
    /alr-ctl status line and the config header alike."""
    real = importlib.metadata.version
    monkeypatch.setattr(importlib.metadata, "version",
                        lambda name: "9.8.7.sentinel" if name == "alr-emit" else real(name))
    with pytest.raises(SystemExit) as exit_:
        cli.main(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out == "OpenALR alr-emit 9.8.7.sentinel\n"
    ctx = _ctx()
    assert commands.run("/alr-ctl", ctx).text.startswith("alr-emit 9.8.7.sentinel · emitting · ")
    assert commands.run("/alr-ctl config", ctx).text.splitlines()[0] == (
        "alr-emit 9.8.7.sentinel · profile personal · metering on")


# ------------------------------------------------------------- no turn, no record, per harness

COMMAND_PROMPTS = ("/alr-help", "/alr", "/alr help", "/alr-ctl help", "/alr-tag help",
                   "/alr-ctl", "/alr-ctl status", "/alr-ctl config", "/alr-grade 4")


def _quiet(ctx: commands.Context, sink: Path, before: bytes) -> None:
    """No turn journalled, no session event, and the record file holds what it held
    plus at most the one grade event."""
    store = _store(ctx)
    assert store.turns_of(TURN_LINE) == [] and store.changes() == []
    after = sink.read_bytes()
    assert after.startswith(before)
    added = [json.loads(x) for x in after[len(before):].decode("utf-8").splitlines()]
    assert all(d["alr_schema"] == "alr-grade/0.1" for d in added)


@pytest.mark.parametrize("prompt", COMMAND_PROMPTS)
def test_claude_code_answers_as_a_block_with_no_turn_and_no_record(prompt, sink, tmp_path):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 1))
    before = sink.read_bytes()
    for event in (
        {"hook_event_name": "UserPromptSubmit", "prompt": prompt},
        {"hook_event_name": "UserPromptExpansion", "command_name": prompt.split()[0][1:],
         "command_args": prompt.split(None, 1)[1] if " " in prompt.strip() else ""},
    ):
        event.update(session_id=ctx.session_id, cwd=str(tmp_path),
                     transcript_path=str(tmp_path / "transcript.jsonl"))
        out = json.loads(taghook.claude_response(event))
        assert out["decision"] == "block" and out["hookSpecificOutput"]["suppressOriginalPrompt"]
        assert out["reason"].startswith(("alr-emit ", "alr grade: turn 1 graded 4/5")), out
    _quiet(ctx, sink, before)
    assert len(_grades(sink)) == (2 if prompt.startswith("/alr-grade") else 0)


@pytest.mark.parametrize("prompt", COMMAND_PROMPTS)
def test_grok_answers_as_a_block_with_no_turn_and_no_record(prompt, sink, tmp_path):
    ctx = _ctx("grok-cli")
    _write(sink, _turn(ctx.session_id, 1, harness="grok-cli"))
    before = sink.read_bytes()
    out = json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": ctx.session_id, "promptId": "p-1",
        "cwd": str(tmp_path), "prompt": prompt}))
    assert out["decision"] == "block"
    assert out["reason"].startswith(("alr-emit ", "alr grade: turn 1 graded 4/5")), out
    _quiet(ctx, sink, before)
    # the next real prompt is turn 1: the command took no number
    taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": ctx.session_id,
                           "promptId": "p-2", "cwd": str(tmp_path), "prompt": "hello"})
    assert [line["n"] for line in _store(ctx).turns_of(TURN_LINE)] == [1]


@pytest.mark.parametrize("prompt", COMMAND_PROMPTS)
def test_hermes_answers_inline_with_no_turn_and_no_record(prompt, sink):
    ctx = _ctx("hermes")
    _write(sink, _turn(ctx.session_id, 1, harness="hermes"))
    before = sink.read_bytes()
    obs = AlrEmitObserver(agent_id="agent", record_sink=JsonlSink(sink))
    name, rest = commands.recognize(prompt)
    answer = obs.run_command(name, rest, session_id=ctx.session_id)
    assert answer.startswith(("alr-emit ", "alr grade: turn 1 graded 4/5")), answer
    obs.flush_all()
    _quiet(ctx, sink, before)


def test_hermes_grades_its_turn_not_its_late_title_record(sink):
    sid = _sid()
    obs = AlrEmitObserver(agent_id="agent", record_sink=JsonlSink(sink))
    usage = {"input_tokens": 10, "output_tokens": 2}
    obs.start_turn(turn_id="t1", session_id=sid)
    obs.capture_api_usage(turn_id="t1", session_id=sid, usage=usage, model="m")
    obs.flush_turn(turn_id="t1", session_id=sid)
    obs.capture_auxiliary_usage(turn_id="t1", session_id=sid, api_request_id="title-1",
                                aux_task="title", usage=usage, model="m")
    records = [d for d in map(json.loads, sink.read_text(encoding="utf-8").splitlines())]
    assert [r.get("task_class") for r in records][-1] == "aux:title"   # the latest record
    assert obs.run_command("alr-grade", "4", session_id=sid) == "alr grade: turn 1 graded 4/5"
    [grade] = _grades(sink)
    assert grade["request_id"] == records[0]["request_id"] != "title-1"


def _hermes_turns(sink: Path, sid: str, count: int) -> AlrEmitObserver:
    obs = AlrEmitObserver(agent_id="agent", record_sink=JsonlSink(sink))
    usage = {"input_tokens": 10, "output_tokens": 2}
    for n in range(1, count + 1):
        obs.start_turn(turn_id=f"t{n}", session_id=sid)
        obs.capture_api_usage(turn_id=f"t{n}", session_id=sid, usage=usage, model="m")
        obs.flush_turn(turn_id=f"t{n}", session_id=sid)
    return obs


def _latest(sid: str, n: int, **fields) -> dict:
    """A record of session ``sid`` with turn index ``n`` in the eager space, finished
    after every other record of the test."""
    record = build_record(request_id=f"late-{uuid.uuid4().hex[:8]}", agent_id="agent",
                          outcome="ok", finished_at="2999-01-01T00:00:00Z", cost_usd=None,
                          pricing_source="unknown", harness="hermes", session_id=sid,
                          turn_index=n, **fields)
    return commands.stamp_eager(record, n)


def test_an_aux_record_that_carries_a_turn_index_is_never_graded(sink):
    sid = _sid()
    obs = _hermes_turns(sink, sid, 2)
    obs.capture_auxiliary_usage(turn_id="t2", session_id=sid, api_request_id="title-1",
                                aux_task="title", usage={"input_tokens": 3}, model="m")
    title = _latest(sid, 3, task_class="aux:title")
    _write(sink, title)
    assert obs.run_command("alr-grade", "4", session_id=sid) == "alr grade: turn 2 graded 4/5"
    before = sink.read_bytes()
    refused = obs.run_command("alr-grade", "4 turn 3", session_id=sid)
    assert refused.startswith("alr grade: refused (unknown_turn): ")
    assert refused.endswith("; nothing changed") and sink.read_bytes() == before
    assert all(g["request_id"] != title["request_id"] for g in _grades(sink))


def test_a_subagent_turn_under_the_root_session_is_never_graded(sink):
    """A child turn linked when no parent turn was open: the root's session id, its
    own turn index, a subagent object and no parent request id."""
    sid = _sid()
    obs = _hermes_turns(sink, sid, 1)
    child = _latest(sid, 2, task_class=None)
    child["hermes_subagent"] = {"parent_session_id": sid, "child_session_id": _sid(),
                                "parent_turn": "not-open-at-link"}
    assert "parent_request_id" not in child
    _write(sink, child)
    assert obs.run_command("alr-grade", "5", session_id=sid) == "alr grade: turn 1 graded 5/5"
    before = sink.read_bytes()
    assert obs.run_command("alr-grade", "5 turn 2", session_id=sid).startswith(
        "alr grade: refused (unknown_turn): ")
    assert sink.read_bytes() == before
    assert all(g["request_id"] != child["request_id"] for g in _grades(sink))


# ------------------------------------------------------------- the reply journal

@pytest.mark.parametrize("name", kit.INSTALLED_COMMANDS)
def test_every_command_s_reply_is_journalled_without_a_warning(name, sink, capsys):
    ctx = _ctx()
    for rest in ("", " help"):
        commands.run(f"/{name}{rest}", ctx)
    rows = _store(ctx).replies()
    assert [row["command"] for row in rows] == [f"/{name}", f"/{name} help"]
    assert rows[1]["reply"] == _screen()
    assert "reply journal not written" not in capsys.readouterr().err


def test_hermes_answers_help_before_any_session(sink):
    obs = AlrEmitObserver(agent_id="agent", record_sink=JsonlSink(sink))
    assert obs.run_command("alr-help", "") == _screen()
    assert obs.run_command("alr", "help") == _screen()
    for name in kit.INSTALLED_COMMANDS:                 # help after any command
        assert obs.run_command(name, "help") == _screen(), name
    assert obs.run_command("alr-ctl", "").startswith("alr: refused (no_session)")


# ------------------------------------------------------------- install and uninstall

NEW = ("alr-help", "alr", "alr-grade")


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def _run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def _check_says(home: Path) -> str:
    _code, out = _run("check", "--home", str(home))
    return out


def test_claude_code_installs_and_uninstalls_the_new_commands(home, sink):
    assert _run("install", "claude-code", "--home", str(home), "--yes")[0] == 0
    commands_dir = home / ".claude" / "commands"
    for name in NEW:
        assert (commands_dir / f"{name}.md").read_bytes() == (
            PACKAGE_ROOT / "plugins" / "claude-code" / "commands" / f"{name}.md").read_bytes()
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    matcher = settings["hooks"]["UserPromptExpansion"][0]["matcher"]
    assert matcher.split("|") == list(kit.INSTALLED_COMMANDS)
    assert _run("uninstall", "claude-code", "--home", str(home), "--yes")[0] == 0
    assert not any((commands_dir / f"{name}.md").exists() for name in NEW)
    assert not (home / ".claude").exists()
    said = _check_says(home)
    assert not any(name in said for name in NEW)


def test_grok_installs_the_one_dispatcher_and_uninstall_removes_it(home, sink):
    assert _run("install", "grok", "--home", str(home), "--yes")[0] == 0
    hook_file = home / kit.GROK_HOOK_FILE
    hooks = json.loads(hook_file.read_text(encoding="utf-8"))["hooks"]
    assert hooks["UserPromptSubmit"][0]["hooks"][0]["command"] == "alr hook grok-tag"
    assert _run("uninstall", "grok", "--home", str(home), "--yes")[0] == 0
    assert not hook_file.exists() and not (home / ".grok").exists()
    said = _check_says(home)
    assert not any(name in said for name in NEW)


def test_hermes_registers_the_new_commands_and_uninstall_removes_them(home, sink, fake_hermes):
    code, out = _run("install", "hermes", "--home", str(home), "--yes")
    assert code == 0, out
    plugin = hermes_home_of(home) / "plugins" / "alr-emit"
    loaded = kit._probe_plugin(plugin)
    assert loaded["registered"] == 8 + len(kit.INSTALLED_COMMANDS)
    assert ["--run-module", "alr_emit.kit"] in fake_hermes.argvs()
    code, out = _run("uninstall", "hermes", "--home", str(home), "--yes")
    assert code == 0, out
    assert not plugin.exists()
    assert kit.hermes_check(home) == []
    said = _check_says(home)
    assert not any(name in said for name in NEW)


def test_the_hermes_plugin_registers_every_installed_command(monkeypatch, sink):
    import atexit
    import importlib.util
    import sys

    monkeypatch.setattr(atexit, "register", lambda *_: None)
    shim = PACKAGE_ROOT / "plugins" / "hermes" / "__init__.py"
    spec = importlib.util.spec_from_file_location("alr_emit_hermes_shim_help", shim)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        registered: dict = {}

        class Ctx:
            def register_hook(self, name, callback):
                pass

            def register_command(self, name, handler):
                registered[name] = handler

        module.register(Ctx())
    finally:
        sys.modules.pop(spec.name, None)
    assert tuple(registered) == kit.INSTALLED_COMMANDS
    assert registered["alr-help"]() == _screen()
    assert registered["alr"](args="help") == _screen()
