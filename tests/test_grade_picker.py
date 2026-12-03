"""``/alr-grade`` alone: the session's ungraded finished turns, listed by the hook.

The listing is a hook answer (no model turn, no turn index), reads only what the session
already keeps, and never shows a turn's prompt or reply text (no store holds it): each
line is keyed by what its record holds, its finished time, its task tag and its cost
share. Every test runs in-process; all data is synthetic.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from alr_emit import commands, taghook
from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.record import build_record
from alr_emit.session import TURN_LINE, SessionStore
from alr_emit.sink import JsonlSink

FOOTER = "Grade one with /alr-grade 1-5 turn N"
HEAD = "alr grade: ungraded finished turns, newest first:"
NONE = "alr grade: no ungraded finished turn in this session"


def _sid() -> str:
    return f"s-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def sink(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "records.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(path))
    return path


def _ctx(harness: str = "claude-code", sid: str | None = None) -> commands.Context:
    return commands.Context(harness=harness, session_id=sid or _sid(), who="tester")


def _finished(n: int) -> str:
    return f"2026-11-06T{n // 60:02d}:{n % 60:02d}:00Z"


def _turn(sid: str, n: int, *, harness: str = "claude-code", **extra) -> dict:
    record = build_record(request_id=f"{sid}:t{n:04d}", agent_id="agent", outcome="ok",
                          finished_at=_finished(n), cost_usd=None, pricing_source="unknown",
                          harness=harness, session_id=sid, turn_index=n, **extra)
    return commands.stamp_eager(record, n)


def _aux(sid: str, n: int) -> dict:
    record = build_record(request_id=f"aux-{uuid.uuid4().hex[:8]}", agent_id="agent",
                          outcome="ok", finished_at=_finished(n), cost_usd=None,
                          pricing_source="unknown", harness="claude-code", session_id=sid,
                          turn_index=n, task_class="aux:title")
    return commands.stamp_eager(record, n)


def _write(path: Path, *records: dict) -> None:
    sink = JsonlSink(path)
    for record in records:
        sink(record)


def _local(n: int) -> str:
    stamp = _finished(n).replace("Z", "+00:00")
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M")


def _line(n: int) -> str:
    return f"  {n:>3}  {_local(n)}  no task tag  cost unknown"


def _ready(n: int) -> str:
    return f"/alr-grade <G> turn {n}"


def _listed(text: str) -> list[int]:
    return [int(line.split()[0]) for line in text.splitlines()[1:]
            if line.startswith("  ") and line.split()[0].isdigit()]


# ------------------------------------------------------------- the listing

def test_no_ungraded_turn_is_one_line(sink):
    ctx = _ctx()
    _write(sink, _aux(ctx.session_id, 1))
    result = commands.run("/alr-grade", ctx)
    assert result.text == NONE and result.refused is None and result.records == []


def test_several_turns_newest_first_each_keyed_by_time_task_tag_and_cost_share(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 3), _turn(sid, 2), _turn(_sid(), 9))
    before = sink.read_bytes()
    result = commands.run("/alr-grade", ctx)
    lines = result.text.splitlines()
    assert lines[0] == HEAD
    assert [line[:len(_line(n))] for line, n in zip(lines[1:4], (3, 2, 1))] == [
        _line(3), _line(2), _line(1)]
    assert _listed(result.text) == [3, 2, 1]
    assert lines[-1].startswith("Grade one with /alr-grade")
    assert result.refused is None and not result.changed
    assert sink.read_bytes() == before          # the listing writes nothing


def test_side_records_are_never_listed(sink):
    ctx = _ctx()
    sid = ctx.session_id
    child = _turn(sid, 5, parent_request_id=f"{sid}:t0001")
    child["request_id"] = f"{sid}:sub:x:t0005"
    hermes_child = _turn(sid, 6)
    hermes_child["request_id"] = f"{sid}:hsub"
    hermes_child["hermes_subagent"] = {"parent_session_id": sid}
    _write(sink, _turn(sid, 1), _aux(sid, 4), child, hermes_child)
    assert _listed(commands.run("/alr-grade", ctx).text) == [1]


def test_a_graded_turn_is_not_listed(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 2), _turn(sid, 3))
    assert commands.run("/alr-grade 4 turn 2", ctx).refused is None
    assert _listed(commands.run("/alr-grade", ctx).text) == [3, 1]
    commands.run("/alr-grade 5 turn 1", ctx)
    commands.run("/alr-grade 5 turn 3", ctx)
    assert commands.run("/alr-grade", ctx).text == NONE


def test_more_than_twenty_shows_twenty_and_says_how_many_more(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, *(_turn(sid, n) for n in range(1, 24)))
    text = commands.run("/alr-grade", ctx).text
    assert _listed(text) == list(range(23, 3, -1))
    assert "  (3 more not shown)" in text.splitlines()


def test_the_record_file_s_grades_unreadable_fails_closed(sink, monkeypatch):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 1))
    import alr_emit.jsonl as jsonl

    def broken(*_a, **_k):
        raise PermissionError("synthetic")

    monkeypatch.setattr(jsonl, "read_lines", broken)
    result = commands.run("/alr-grade", ctx)
    assert result.refused == "grades_unreadable" and "no task tag" not in result.text


# ------------------------------------------------------------- what keys a line

def _shared(sid: str, n: int, share: float, *tags: str) -> dict:
    record = _turn(sid, n, parent_request_id=sid, parent_inclusion="cost_in_parent",
                   cost_share_usd=share, cost_basis="api-equivalent")
    if tags:
        record["tags"] = list(tags)
    return record


def test_each_line_is_keyed_by_its_time_task_tag_and_cost_share(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _shared(sid, 1, 0.03, "project:ACME", "task:T-7"), _shared(sid, 2, 0.02))
    lines = commands.run("/alr-grade", ctx).text.splitlines()
    assert lines[1] == f"    2  {_local(2)}  no task tag  share $0.0200 a  {_ready(2)}"
    assert lines[2] == f"    1  {_local(1)}  task:T-7  share $0.0300 a  {_ready(1)}"


def test_no_line_holds_a_placeholder_for_words_not_kept(sink):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 1))
    text = commands.run("/alr-grade", ctx).text
    assert "no text kept" not in text and "(" not in text.splitlines()[1]
    assert not hasattr(commands, "NO_TEXT_KEPT") and not hasattr(commands, "GRADE_USAGE")


def test_the_journal_keeps_the_time_as_written(sink):
    """The finished time holds a space; the reply journal's copy keeps it a space."""
    ctx = _ctx()
    _write(sink, _shared(ctx.session_id, 1, 0.03, "task:T-7"))
    commands.run("/alr-tag list", ctx)       # the session's state exists
    result = commands.run("/alr-grade", ctx)
    assert " " in _local(1)
    assert result.journal.splitlines()[1] == result.text.splitlines()[1]
    assert f"  {_local(1)}  " in result.journal


def test_a_hostile_task_tag_is_inert(sink):
    ctx = _ctx()
    record = _shared(ctx.session_id, 1, 0.03)
    record["tags"] = ["task:" + chr(0x1B) + "[31mRED" + chr(0x202E)]
    _write(sink, record)
    result = commands.run("/alr-grade", ctx)
    for text in (result.text, result.journal):
        assert chr(0x1B) not in text and chr(0x202E) not in text
        assert all(ch == "\n" or (0x20 <= ord(ch) < 0x7F) for ch in text), repr(text)


def test_a_long_task_tag_is_cut_to_128_on_the_screen_as_in_the_journal(sink):
    ctx = _ctx()
    tag = "task:" + "L" * 4995                      # a 5000-character tag
    record = _shared(ctx.session_id, 1, 0.03)
    record["tags"] = [tag]
    _write(sink, record)
    result = commands.run("/alr-grade", ctx)
    screen = result.text.splitlines()[1]
    assert screen == f"    1  {_local(1)}  {tag[:128]}...  share $0.0300 a  {_ready(1)}"
    journal = result.journal.splitlines()[1]       # the journal's copy, as it was
    assert journal == f"    1  {_local(1)}  {tag[:128]}  share $0.0300 a  {_ready(1)}"
    assert tag[:129] not in result.text and tag[:129] not in result.journal


def test_a_null_cost_with_no_share_reads_cost_unknown_never_no_cost(sink):
    """A null cost_usd is unknown, never zero: an interrupted turn (cost_is_partial)
    and a cost_in_parent child whose share is not stated both read 'cost unknown'."""
    ctx = _ctx()
    sid = ctx.session_id
    interrupted = _turn(sid, 1)
    interrupted["cost_is_partial"] = True
    child = _turn(sid, 2, parent_request_id=sid, parent_inclusion="cost_in_parent")
    child.pop("cost_share_usd", None)
    _write(sink, interrupted, child)
    result = commands.run("/alr-grade", ctx)
    lines = result.text.splitlines()
    assert lines[1] == f"    2  {_local(2)}  no task tag  cost unknown  {_ready(2)}"
    assert lines[2] == f"    1  {_local(1)}  no task tag  cost unknown  {_ready(1)}"
    for text in (result.text, result.journal):
        assert "no cost" not in text and "no?cost" not in text
    assert not hasattr(commands, "NO_COST")


def test_the_own_cost_keeps_the_partial_and_allocated_markers_alr_turns_writes(sink):
    """A turn with no share shows its own cost with the '+' (lower bound) and ' alloc.'
    markers, written as /alr-turns writes them for the same records."""
    ctx = _ctx()
    sid = ctx.session_id
    shared = _shared(sid, 1, 0.03)
    own = _turn(sid, 2)
    own["cost_usd"] = 0.01
    for record in (shared, own):
        record["cost_is_partial"] = True
        record["cost_allocation"] = "price-weighted"
    plain = _turn(sid, 3)
    plain["cost_usd"] = 0.01
    _write(sink, shared, own, plain)
    turns = commands.run("/alr-turns", ctx).text.splitlines()
    picker = commands.run("/alr-grade", ctx).text.splitlines()
    turns_line = {int(line.split()[0]): line for line in turns if line[:1].isdigit()}
    listed = {int(line.split()[0]): line for line in picker[1:] if line.strip()[:1].isdigit()}
    # the share: the same cell on both, markers and all
    assert "  share $0.0300+ a alloc.  " in turns_line[1]
    assert f"  share $0.0300+ a alloc.  {_ready(1)}" in listed[1]
    # the own cost: /alr-turns' figure with the same two markers after it
    assert "  $0.0100  " in turns_line[2]
    assert listed[2] == f"    2  {_local(2)}  no task tag  $0.0100+ alloc.  {_ready(2)}"
    # a measured, whole own cost carries neither
    assert listed[3] == f"    3  {_local(3)}  no task tag  $0.0100  {_ready(3)}"


# ------------------------------------------------------------- grading by number

def test_each_line_ends_with_its_ready_command_and_the_footer_is_exact(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 12))
    lines = commands.run("/alr-grade", ctx).text.splitlines()
    assert lines == [HEAD, f"{_line(12)}  {_ready(12)}", f"{_line(1)}  {_ready(1)}", FOOTER]


def test_the_ready_command_grades_the_turn_it_names(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 2))
    line = commands.run("/alr-grade", ctx).text.splitlines()[2]
    ready = line[line.index("/alr-grade"):].replace("<G>", "4")
    assert commands.run(ready, ctx).text == "alr grade: turn 1 graded 4/5"
    assert _listed(commands.run("/alr-grade", ctx).text) == [2]


def _grades(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [d for d in map(json.loads, lines) if d.get("alr_schema") == "alr-grade/0.1"]


def test_two_numbers_stay_a_grade_of_the_last_turn_with_a_comment(sink):
    """No two-number form: '/alr-grade 3 4' grades the last turn 3, comment "4"."""
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 4))
    result = commands.run("/alr-grade 3 4", ctx)
    assert result.text == "alr grade: turn 4 graded 3/5 with a comment"
    [grade] = _grades(sink)
    assert (grade["request_id"], grade["grade"], grade["comment"]) == (f"{sid}:t0004", 3, "4")


def test_the_existing_forms_keep_their_meanings(sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 2))
    assert commands.run("/alr-grade 5", ctx).text == "alr grade: turn 2 graded 5/5"
    assert commands.run("/alr-grade 2 turn 1", ctx).text == "alr grade: turn 1 graded 2/5"
    assert commands.run("/alr-grade 4 so so", ctx).text == (
        "alr grade: turn 2 graded 4/5 with a comment")
    assert [(g["request_id"], g["grade"], g.get("comment")) for g in _grades(sink)] == [
        (f"{sid}:t0002", 5, None), (f"{sid}:t0001", 2, None), (f"{sid}:t0002", 4, "so so")]


# ------------------------------------------------------------- t and -t

@pytest.mark.parametrize("short", ["t", "-t"])
def test_t_and_dash_t_grade_turn_n(short, sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 3), _turn(sid, 5))
    assert commands.run(f"/alr-grade 4 {short} 3", ctx).text == "alr grade: turn 3 graded 4/5"
    [grade] = _grades(sink)
    assert (grade["request_id"], grade["grade"]) == (f"{sid}:t0003", 4)
    assert "comment" not in grade


@pytest.mark.parametrize("prompt,code", [
    ("/alr-grade 4 t 9", "unknown_turn"), ("/alr-grade 4 -t 9", "unknown_turn"),
    ("/alr-grade 6 t 3", "bad_grade"), ("/alr-grade 0 -t 3", "bad_grade"),
    ("/alr-grade 4 t 0", "usage"), ("/alr-grade 4 -t 0", "usage"),
])
def test_a_short_form_s_bad_turn_or_grade_is_refused_and_writes_nothing(prompt, code, sink):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 3))
    before = sink.read_bytes()
    result = commands.run(prompt, ctx)
    assert result.refused == code and result.text.endswith("; nothing changed")
    assert sink.read_bytes() == before


@pytest.mark.parametrize("args,comment", [
    ("t 3 extra", "t 3 extra"), ("-t 3 extra", "-t 3 extra"),
    ("t x", "t x"), ("-t x", "-t x"), ("t", "t"), ("-t", "-t"),
    ("t 3.0", "t 3.0"), ("t +3", "t +3"), ("-t -3", "-t -3"),
    ("t " + chr(0x0663), "t " + chr(0x0663)),       # a non-ASCII digit
    ("T 3", "T 3"), ("tt 3", "tt 3"), ("--t 3", "--t 3"),
])
def test_each_near_miss_stays_a_comment_on_the_last_turn(args, comment, sink):
    ctx = _ctx()
    sid = ctx.session_id
    _write(sink, _turn(sid, 1), _turn(sid, 3))
    assert commands.run(f"/alr-grade 4 {args}", ctx).text == (
        "alr grade: turn 3 graded 4/5 with a comment")
    [grade] = _grades(sink)
    assert (grade["request_id"], grade["comment"]) == (f"{sid}:t0003", comment)


# ------------------------------------------------------------- the texts agree

ROOT = Path(__file__).resolve().parents[1]


def test_the_help_rows_name_the_listing_and_the_short_forms():
    screen = commands.help_screen("personal", True).splitlines()
    rows = [line for line in screen if line.startswith("/alr-grade")]
    assert [row[:commands.SLASH_COLUMN].rstrip() for row in rows] == [
        "/alr-grade [<1-5> [<comment>]]", "/alr-grade <1-5> turn|t|-t <N>"]
    assert rows[0].endswith("grade the last turn; alone: list ungraded")
    assert len(screen) <= commands.SCREEN_ROWS
    assert max(len(line) for line in screen) <= commands.SCREEN_COLS


def test_alr_grade_help_prints_the_same_screen(sink):
    assert commands.run("/alr-grade help", _ctx()).text == commands.help_screen("personal", True)


def test_the_readme_command_list_and_passage_agree_with_the_code():
    readme = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    for line in ("/alr-grade                        # list this session's ungraded finished turns",
                 "/alr-grade <1-5> turn <N>         # grade turn N of this session "
                 "(also: t <N>, -t <N>)"):
        assert line in readme.splitlines()
    passage = readme.split("### `/alr-grade`", 1)[1].split("\n### ", 1)[0]
    flat = " ".join(passage.split())
    for words in ("`/alr-grade 4 t 3`, `/alr-grade 4 -t 3`", "at most 20",
                  "`/alr-grade <G> turn <N>`", f"`{FOOTER}`", "`no task tag`", "`cost unknown`",
                  "its cost share as `/alr-turns` shows it or, when there is no share, "
                  "the turn's own cost with `+` for a lower bound and ` alloc.` for an "
                  "allocated cost (or `cost unknown`)",
                  "a turn's first words are not shown",
                  "`/alr-grade 3 4` grades the last turn 3 with the comment `4`",
                  "a turn with no finished record (`unknown_turn`), and a turn number that "
                  "is not one whole number of 1 or more (`usage`: `turn` alone, `turn 0`, "
                  "`t 0`, `-t 0`) are refused with `nothing changed`"):
        assert words in flat, words
    # Only the share form is the one /alr-turns shows; the own cost carries markers it
    # does not, so no text may claim the own cost matches it.
    assert "own cost when there is no share, as `/alr-turns`" not in flat
    cost_doc = " ".join((commands._turn_cost.__doc__ or "").split())
    assert "its share of the session's cost as ``/alr-turns`` shows it" in cost_doc
    assert "else its own cost with the ``+`` and `` alloc.`` markers" in cost_doc
    doc = " ".join((commands._ungraded_list.__doc__ or "").split())
    assert "its cost share or, when there is no share, its own cost" in doc
    assert str(commands.GRADE_LIST_MAX) == "20" and commands.GRADE_LIST_FOOTER == FOOTER
    assert commands.GRADE_TURN_SHORT == ("t", "-t")


def test_the_plugin_stub_says_alone_it_lists_the_ungraded_turns():
    stub = (ROOT / "plugins" / "claude-code" / "commands" / "alr-grade.md").read_text(
        encoding="utf-8")
    [description] = [line for line in stub.splitlines() if line.startswith("description:")]
    assert description.endswith("from 1 to 5; alone, list the ungraded turns")


# ------------------------------------------------------------- hostile input

HOSTILE_PARTS = (
    chr(0x1B) + "[31mRED",           # an escape sequence
    "ctl" + chr(0x07) + chr(0x08),    # control characters
    chr(0x202E) + "evil" + chr(0x2066),   # bidi overrides
    "surrogate" + chr(0xDC80),        # what invalid UTF-8 decodes to with surrogateescape
    "W" * 5000,                       # a very long first word
)


def _no_hostile(text: str) -> None:
    for part in HOSTILE_PARTS:
        assert part not in text
    for word in ("RED", "evil", "surrogate", "W" * 61):
        assert word not in text
    assert all(ch == "\n" or (0x20 <= ord(ch) < 0x7F) for ch in text), repr(text)


def test_a_hostile_prompt_is_never_shown_and_each_line_is_keyed_by_its_record(sink, tmp_path):
    sid = _sid()
    prompt = " ".join(HOSTILE_PARTS)
    taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": sid,
                           "promptId": "p-1", "cwd": str(tmp_path), "prompt": prompt})
    record = _turn(sid, 1, harness="grok-cli")
    writable = " ".join(p for p in HOSTILE_PARTS if chr(0xDC80) not in p)   # a record is UTF-8
    record["x_note"] = writable
    record["model"] = writable[:40]
    late = _turn(sid, 2, harness="grok-cli")
    late["finished_at"] = chr(0x1B) + "[2J" + "2026-11-06T10:00:00Z"
    _write(sink, record, late)
    with sink.open("ab") as fh:             # a line that is not UTF-8
        fh.write(b'{"alr_schema":"alr/0.1","model":"\xff\xfe"}\n')
    out = json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": sid, "promptId": "p-2",
        "cwd": str(tmp_path), "prompt": "/alr-grade"}))
    reason = out["reason"]
    assert out["decision"] == "block"
    assert _listed(reason) == [2, 1]
    assert reason.splitlines()[1].startswith("    2  ?  no task tag")
    assert _line(1) in reason.splitlines()[2]
    _no_hostile(reason)
    replies = SessionStore("grok-cli", sid).replies()
    assert replies[-1]["command"] == "/alr-grade"
    _no_hostile(replies[-1]["reply"])


# ------------------------------------------------------------- no model turn, no index

def _journal(ctx: commands.Context) -> tuple[list, object]:
    store = SessionStore(ctx.harness, ctx.session_id)
    return store.turns_of(TURN_LINE), store.load("personal").get("next_turn")


def test_claude_code_answers_the_listing_as_a_block_and_takes_no_turn(sink, tmp_path):
    ctx = _ctx()
    _write(sink, _turn(ctx.session_id, 1))
    commands.run("/alr-tag list", ctx)       # the session's state exists
    before = _journal(ctx)
    for event in ({"hook_event_name": "UserPromptSubmit", "prompt": "/alr-grade"},
                  {"hook_event_name": "UserPromptExpansion", "command_name": "alr-grade",
                   "command_args": ""}):
        event.update(session_id=ctx.session_id, cwd=str(tmp_path),
                     transcript_path=str(tmp_path / "transcript.jsonl"))
        out = json.loads(taghook.claude_response(event))
        assert out["decision"] == "block" and out["hookSpecificOutput"]["suppressOriginalPrompt"]
        assert out["reason"].startswith(HEAD)
        assert _journal(ctx) == before


def test_grok_answers_the_listing_as_a_block_and_takes_no_index(sink, tmp_path):
    ctx = _ctx("grok-cli")
    _write(sink, _turn(ctx.session_id, 1, harness="grok-cli"))
    out = json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": ctx.session_id, "promptId": "p-1",
        "cwd": str(tmp_path), "prompt": "/alr-grade"}))
    assert out["decision"] == "block" and out["reason"].startswith(HEAD)
    assert SessionStore(ctx.harness, ctx.session_id).turns_of(TURN_LINE) == []
    taghook.grok_response({"hook_event_name": "UserPromptSubmit", "sessionId": ctx.session_id,
                           "promptId": "p-2", "cwd": str(tmp_path), "prompt": "hello"})
    assert [line["n"] for line in SessionStore(ctx.harness, ctx.session_id)
            .turns_of(TURN_LINE)] == [1]


def test_hermes_answers_the_listing_inline_and_takes_no_turn(sink):
    ctx = _ctx("hermes")
    _write(sink, _turn(ctx.session_id, 1, harness="hermes"))
    obs = AlrEmitObserver(agent_id="agent", record_sink=JsonlSink(sink))
    before = sink.read_bytes()
    answer = obs.run_command("alr-grade", "", session_id=ctx.session_id)
    assert answer.startswith(HEAD) and _listed(answer) == [1]
    obs.flush_all()
    assert SessionStore(ctx.harness, ctx.session_id).turns_of(TURN_LINE) == []
    assert sink.read_bytes() == before
