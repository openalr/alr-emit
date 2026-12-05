"""``alr tag --move`` and ``/alr-tag move``: retag turns already done.

For each turn a move appends a ``remove`` of the old tag and an ``add`` of the new
one, every line carrying the reason and one shared ``x_move`` id, all in ONE append
under the sink lock. All or nothing; past turns only unless ``--from-now``; the
in-session form writes the same lines through the same writer; ``/alr-tag undo``
never undoes a move.
"""

from __future__ import annotations

import argparse
import io
import json
import re
from pathlib import Path
from urllib.parse import urlunsplit

import pytest
from capture_support import release_notes
from syslog_support import LOOPBACK

from alr_emit import commands
from alr_emit.record import build_record
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import summarize

ROOT = Path(__file__).resolve().parents[1]
SID = "5e551011-0000-4000-8000-00000000a0e1"
BASE = ["task:a", "phase:x", "free"]


def _turn(n: int, *, sid: str = SID, harness: str = "claude-code", tags=BASE,
          cost: float | None = None) -> dict:
    record = build_record(request_id=f"{sid}:t{n:04d}", agent_id="agent", outcome="ok",
                          finished_at=f"2026-11-06T10:00:{n:02d}Z",
                          cost_usd=0.01 * n if cost is None else cost,
                          pricing_source="harness_reported", harness=harness, session_id=sid,
                          turn_index=n, tags=list(tags))
    return commands.stamp_eager(record, n)


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    values = {"HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
              "XDG_CONFIG_HOME": str(tmp_path / "config"),
              "ALR_EMIT_HOME": str(tmp_path / "emit"),
              "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ALR_TAGGER", "tester")
    return values


@pytest.fixture
def sink(env) -> Path:
    path = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(path)
    for n in range(1, 9):
        write(_turn(n))
    return path


def _ctx(env, harness: str = "claude-code") -> commands.Context:
    return commands.Context(harness=harness, session_id=SID, env=env, cwd=env["HOME"],
                            who="tester")


def _docs(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _tag_lines(path: Path) -> list[dict]:
    return [d for d in _docs(path) if d.get("alr_schema") == "alr-tag/0.1"]


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out), out.getvalue()


def _move(*extra: str, turns: str = "3-7", old: str = "task:a", new: str = "task:b",
          reason: str | None = "wrong task") -> tuple[int, str]:
    argv = ["tag", SID, "--session", "--turns", turns, "--move", old, new]
    if reason is not None:
        argv += ["--reason", reason]
    return _alr(*argv, *extra)


def _costs(path: Path, by: str) -> dict[str, tuple[int, float]]:
    """``alr summary --by <by>``'s rows: key -> (records, reported cost)."""
    rows = summarize(load([path]), by, load_price_book(), tz="utc").rows
    return {r.key: (r.records, round(sum(f.cost_usd for f in r.reported.values()), 9))
            for r in rows}


def _tags_by_turn(path: Path) -> dict[int, set[str]]:
    corpus = load([path])
    return {r["turn_index"]: set(corpus.tags[r["alr_id"]])
            for r in corpus.current_records() if r.get("session_id") == SID}


# ------------------------------------------------------------- what is written

def test_a_move_writes_a_remove_and_an_add_per_turn_sharing_one_id(sink):
    before = sink.read_bytes()
    code, out = _move()
    assert code == 0, out
    assert sink.read_bytes().startswith(before)          # appended; nothing rewritten
    lines = _tag_lines(sink)
    assert len(lines) == 10
    assert [(d["action"], d["tag"]) for d in lines] == [("remove", "task:a"), ("add", "task:b")] * 5
    assert len({d["x_move"] for d in lines}) == 1
    assert {d["reason"] for d in lines} == {"wrong task"}
    assert {d["tagged_by"] for d in lines} == {"tester"}
    turns = {r["turn_index"]: r for r in load([sink]).current_records()}
    # each pair names its turn's record (that record's lineage), adjacent
    assert [d["alr_id"] for d in lines] == [turns[n]["alr_id"] for n in range(3, 8) for _ in (0, 1)]
    assert [d["request_id"] for d in lines[::2]] == [f"{SID}:t{n:04d}" for n in range(3, 8)]
    assert out.startswith("moved task:a -> task:b on turns 3-7 of session ")
    assert f"x_move {lines[0]['x_move']}" in out
    assert "tags in force for the session's next turns: unchanged" in out


def test_the_tags_a_reader_computes_are_the_old_ones_with_the_tag_replaced(sink):
    _move()
    tags = _tags_by_turn(sink)
    for n in range(1, 9):
        want = {"task:b", "phase:x", "free"} if 3 <= n <= 7 else set(BASE)
        assert tags[n] == want, n
    code, out = _alr("turns", SID, str(sink))
    rows = {line.split()[0]: line for line in out.splitlines() if line[:1].isdigit()}
    assert "task:b" in rows["5"] and "task:a" not in rows["5"] and "phase:x" in rows["5"]
    assert "task:a" in rows["2"] and "task:b" not in rows["2"]


def test_summary_by_task_moves_the_cost_of_the_moved_turns(sink):
    _move()
    rows = {key.split(":")[-1]: figure for key, figure in _costs(sink, "task").items()}
    assert rows["b"][0] == 5 and rows["b"][1] == pytest.approx(sum(0.01 * n for n in range(3, 8)))
    assert rows["a"][0] == 3 and rows["a"][1] == pytest.approx(0.01 * (1 + 2 + 8))


def test_a_reader_that_ignores_x_fields_gets_the_same_totals(sink, tmp_path):
    _move()
    plain = tmp_path / "plain.jsonl"
    plain.write_text("".join(json.dumps({k: v for k, v in d.items() if not k.startswith("x_")}) + "\n"
                             for d in _docs(sink)), encoding="utf-8")
    for by in ("task", "tag"):
        assert _costs(plain, by) == _costs(sink, by), by


def test_the_whole_move_is_one_append_under_one_lock(sink, monkeypatch):
    calls: list[int] = []
    one_line = JsonlSink.__call__
    many = JsonlSink.append_lines

    def counted(self, lines):
        calls.append(len(lines))
        return many(self, lines)

    def refused(self, doc):
        if doc.get("alr_schema") == "alr-tag/0.1":
            raise AssertionError("a move line was appended on its own")
        return one_line(self, doc)

    monkeypatch.setattr(JsonlSink, "append_lines", counted)
    monkeypatch.setattr(JsonlSink, "__call__", refused)
    assert _move()[0] == 0
    assert calls == [10]


def test_the_lines_outrank_a_tag_event_written_in_the_same_instant(sink, monkeypatch):
    # a coarse clock: the tag that put task:z there carries the instant the move reads
    from datetime import datetime, timezone

    frozen = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(cli, "_utc_now", lambda: frozen)
    JsonlSink(sink)({"alr_schema": "alr-tag/0.1", "tag_id": "f" * 8, "tag": "task:z",
                     "action": "add", "request_id": f"{SID}:t0002", "tagged_by": "t",
                     "tagged_at": "2026-11-28T12:00:00+00:00"})
    assert _move(turns="2", old="task:z", new="task:y")[0] == 0
    assert "task:y" in _tags_by_turn(sink)[2] and "task:z" not in _tags_by_turn(sink)[2]
    assert _tag_lines(sink)[-1]["tagged_at"] == "2026-11-28T12:00:00.000001+00:00"


def test_a_future_dated_old_tag_is_moved_and_a_later_plain_tag_of_the_new_one_still_wins(sink):
    from datetime import datetime, timedelta, timezone

    # (a many-value key: a one-value add at 2099 would also remove every other value)
    JsonlSink(sink)({"alr_schema": "alr-tag/0.1", "tag_id": "f" * 8, "tag": "phase:z",
                     "action": "add", "request_id": f"{SID}:t0002", "tagged_by": "t",
                     "tagged_at": "2099-01-01T00:00:00+00:00"})
    assert _move(turns="2", old="phase:z", new="phase:y")[0] == 0
    # the remove of phase:z outranks the 2099 event that put it there
    assert "phase:z" not in _tags_by_turn(sink)[2] and "phase:y" in _tags_by_turn(sink)[2]
    remove, add = _tag_lines(sink)[-2:]
    assert remove["tagged_at"] == "2099-01-01T00:00:00.000001+00:00"
    # the add of phase:y is dated now: nothing on the turn names phase:y
    assert datetime.fromisoformat(add["tagged_at"]) <= datetime.now(timezone.utc) + timedelta(seconds=1)
    # so a plain alr tag written after the move, stamped now, still outranks it
    assert _alr("tag", f"{SID}:t0002", "phase:y", "--remove")[0] == 0
    assert "phase:y" not in _tags_by_turn(sink)[2]


def test_a_one_value_new_tag_outranks_a_future_dated_add_of_its_key(sink):
    JsonlSink(sink)({"alr_schema": "alr-tag/0.1", "tag_id": "f" * 8, "tag": "task:z",
                     "action": "add", "request_id": f"{SID}:t0002", "tagged_by": "t",
                     "tagged_at": "2099-01-01T00:00:00+00:00"})
    assert _move(turns="2", old="task:z", new="task:y")[0] == 0
    tags = _tags_by_turn(sink)[2]
    assert "task:y" in tags and "task:z" not in tags and "task:a" not in tags


def test_the_known_limit_after_a_move_over_a_future_dated_add_holds_as_written(sink):
    """README Known limits: on a one-value key, until the future event's time every later
    plain tag of the key loses (an add of any value, the old one, a remove of NEW), and the
    turn keeps NEW; on a many-value key a later plain tag of NEW still wins."""
    write = JsonlSink(sink)
    for tag in ("task:z", "phase:w"):
        write({"alr_schema": "alr-tag/0.1", "tag_id": "f" * 8, "tag": tag, "action": "add",
               "request_id": f"{SID}:t0002", "tagged_by": "t",
               "tagged_at": "2099-01-01T00:00:00+00:00"})
    assert _move(turns="2", old="task:z", new="task:y")[0] == 0
    assert _move(turns="2", old="phase:w", new="phase:v")[0] == 0
    for argv in (("task:c",), ("task:y", "--remove"), ("task:z",)):
        assert _alr("tag", f"{SID}:t0002", *argv)[0] == 0
        assert {t for t in _tags_by_turn(sink)[2] if t.startswith("task:")} == {"task:y"}
    assert _alr("tag", f"{SID}:t0002", "phase:v", "--remove")[0] == 0
    assert "phase:v" not in _tags_by_turn(sink)[2]
    known = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())
    assert ("On a one-value key, EVERY later plain tag of that key on those turns loses: an "
            "add of any value (the old one included) and a `--remove` of the new tag. On a "
            "many-value key (`phase:`), a later plain add of another value still wins, and so "
            "does a later plain tag of the new tag when no event dated later than now names "
            "it.") in known


@pytest.mark.parametrize("old,new,other", [("phase:x", "phase:y", "phase:z"),
                                           ("task:a", "task:b", "task:c")])
def test_a_future_dated_event_naming_only_the_new_tag_dates_the_moves_add_after_it(
        sink, old, new, other):
    """README Known limits: the trigger is an event dated later than now that gave the old
    tag OR names the new one. Here only a 2099 remove of NEW is future-dated (it changed
    nothing): the move's add of NEW is dated after it, so until then a later plain remove of
    NEW loses on any key; a later plain add of another value wins on a many-value key only."""
    JsonlSink(sink)({"alr_schema": "alr-tag/0.1", "tag_id": "f" * 8, "tag": new,
                     "action": "remove", "request_id": f"{SID}:t0002", "tagged_by": "t",
                     "tagged_at": "2099-01-01T00:00:00+00:00"})
    assert _move(turns="2", old=old, new=new)[0] == 0
    remove, add = _tag_lines(sink)[-2:]
    assert (remove["action"], add["action"]) == ("remove", "add")
    assert remove["tagged_at"] < "2099"                 # nothing future-dated names OLD
    assert add["tagged_at"] == "2099-01-01T00:00:00.000001+00:00"
    assert _alr("tag", f"{SID}:t0002", new, "--remove")[0] == 0
    assert new in _tags_by_turn(sink)[2]                # the plain remove loses
    assert _alr("tag", f"{SID}:t0002", other)[0] == 0
    key = old.split(":")[0] + ":"
    values = {t for t in _tags_by_turn(sink)[2] if t.startswith(key)}
    assert values == ({new, other} if key == "phase:" else {new})
    known = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())
    assert ("If the event names the new tag (an add or a remove of it, on any key), the move's "
            "add of the new tag is so dated. While the add of the new tag is so dated, a later "
            "plain `--remove` of the new tag on those turns loses, and the turns keep the new "
            "tag.") in known


def test_only_the_named_tag_moves_on_a_many_value_key(sink):
    assert _move(turns="1-2", old="phase:x", new="phase:y")[0] == 0
    assert _tags_by_turn(sink)[1] == {"task:a", "phase:y", "free"}


def test_a_turn_already_carrying_the_new_tag_is_left_alone_so_moving_back_is_exact(env):
    sink = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(sink)
    write(_turn(1, tags=["phase:x", "phase:y"]))
    write(_turn(2, tags=["phase:x"]))
    code, out = _move(turns="1-2", old="phase:x", new="phase:y")
    assert code == 0 and len(_tag_lines(sink)) == 2           # turn 2's pair only
    assert {d["request_id"] for d in _tag_lines(sink)} == {f"{SID}:t0002"}
    assert "moved phase:x -> phase:y on turn 2 of session " in out
    assert "phase:y already on turn 1: not changed (no lines)" in out
    assert _tags_by_turn(sink) == {1: {"phase:x", "phase:y"}, 2: {"phase:y"}}
    code, out = _move(turns="1-2", old="phase:y", new="phase:x", reason="back")
    assert code == 0 and "phase:x already on turn 1: not changed" in out
    assert _tags_by_turn(sink) == {1: {"phase:x", "phase:y"}, 2: {"phase:x"}}


def test_a_move_where_every_target_already_carries_the_new_tag_is_refused(env, capsys):
    sink = Path(env["ALR_EMIT_SINK"])
    JsonlSink(sink)({**_turn(1), "tags": ["project:a", "project:b"]})   # as another producer wrote it
    before = sink.read_bytes()
    code, _ = _move(turns="1", old="project:a", new="project:b")
    assert code == 1 and sink.read_bytes() == before
    assert ("'project:b' is already on turn 1 (every target), so the move would change "
            "nothing; nothing was written") in capsys.readouterr().err


def test_a_move_without_turns_takes_the_targets_alr_tag_takes(sink):
    code, out = _alr("tag", f"{SID}:t0008", "--move", "task:a", "task:c", "--reason", "r")
    assert code == 0 and "on 1 request" in out
    [remove, add] = _tag_lines(sink)
    assert "alr_id" not in remove and remove["request_id"] == f"{SID}:t0008"
    assert _tags_by_turn(sink)[8] == {"task:c", "phase:x", "free"}


def _sub(name: str, parent: str, tags=BASE, tokens: int = 100000, at: int = 30) -> dict:
    """A subagent's record (cost in its parent's), started by request ``parent``."""
    return build_record(request_id=f"{SID}:sub:{name}", agent_id="agent", outcome="ok",
                        finished_at=f"2026-11-06T10:00:{at}Z", cost_usd=None,
                        pricing_source="unknown", harness="claude-code", session_id=SID,
                        parent_request_id=parent, parent_inclusion="cost_in_parent",
                        model="claude-sonnet-4-5", tags=list(tags),
                        tokens={"input": tokens, "output": 5000})


def _started_file(env) -> Path:
    sink = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(sink)
    for n in range(1, 6):
        write(_turn(n))
    write(_sub("a1", f"{SID}:t0003"))                      # turn 3 started it
    write(_sub("a2", f"{SID}:sub:a1", tokens=7, at=31))    # ... and its own subagent
    write(_sub("b1", f"{SID}:t0004", tags=["task:q"]))     # turn 4's, without task:a
    write(_sub("c1", f"{SID}:t0005"))                      # turn 5 is not moved
    return sink


def _sub_tags(sink: Path) -> dict[str, set[str]]:
    corpus = load([sink])
    return {r["request_id"].rsplit(":", 1)[1]: set(corpus.tags[r["alr_id"]])
            for r in corpus.current_records() if ":sub:" in r["request_id"]}


def test_a_move_covers_the_records_its_turns_started_and_skips_one_without_the_tag(env):
    sink = _started_file(env)
    code, out = _move(turns="3-4")
    assert code == 0, out
    assert out.startswith("moved task:a -> task:b on turns 3-4 and the 2 subagent records "
                          "they started of session ")
    assert "8 lines" in out and "1 subagent record they started does not carry task:a: " \
        "skipped" in out
    assert _sub_tags(sink) == {"a1": {"task:b", "phase:x", "free"},
                               "a2": {"task:b", "phase:x", "free"},
                               "b1": {"task:q"}, "c1": set(BASE)}
    lines = _tag_lines(sink)
    assert len({d["x_move"] for d in lines}) == 1
    # each started record's pair follows its turn's pair
    assert [d["request_id"].rsplit(":", 1)[1] for d in lines[::2]] == ["t0003", "a1", "a2", "t0004"]
    # all of turn 3's tokens are now booked under task:b
    rows = {key.split(":")[-1]: figure for key, figure in _costs(sink, "task").items()}
    assert rows["b"][0] == 4


def test_the_session_form_moves_the_same_started_records(env):
    shapes = []
    for form in ("shell", "session"):
        sink = Path(env["ALR_EMIT_SINK"])
        if sink.exists():
            sink.unlink()
        _started_file(env)
        if form == "shell":
            assert _move(turns="3-4")[0] == 0
        else:
            r = commands.run("/alr-tag move task:a task:b turn 3-4 wrong task", _ctx(env))
            assert r.refused is None, r.text
            assert "and the 2 subagent records they started" in r.text
        shapes.append([(d["request_id"], d["action"], d["tag"]) for d in _tag_lines(sink)])
    assert shapes[0] == shapes[1] and len(shapes[0]) == 8


# ------------------------------------------------------------- refusals

def test_all_or_nothing_a_turn_without_the_old_tag_writes_nothing(sink, capsys):
    JsonlSink(sink)(_turn(9, tags=["task:q"]))
    before = sink.read_bytes()
    code, _ = _move(turns="7-9")
    err = capsys.readouterr().err
    assert code == 1 and sink.read_bytes() == before
    assert "'task:a' is not on turn 9 (1 of 3); nothing was written" in err


@pytest.mark.parametrize("argv, said", [
    (dict(turns="9"), "has no turn 9 (its turns: 1-8)"),
    (dict(turns="0"), "give N or N-M"),
    (dict(turns="5-3"), "give N or N-M"),
    (dict(new="phase:b"), "use --remove for the old tag, then add the new one"),
    (dict(new="task:a"), "the two tags are the same"),
    (dict(reason=None), "--move needs --reason TEXT"),
    (dict(reason="  "), "--move needs --reason TEXT"),
    (dict(new="has space"), "does not match"),
    (dict(old="task_class:x", new="task_class:y"), "task_class_is_a_field"),
])
def test_a_bad_move_is_refused_and_writes_nothing(sink, capsys, argv, said):
    before = sink.read_bytes()
    code, _ = _move(**argv)
    assert code == 1 and said in capsys.readouterr().err
    assert sink.read_bytes() == before


def test_turns_needs_session_and_from_now_needs_move(sink, capsys):
    assert _alr("tag", SID, "--turns", "1", "--move", "task:a", "task:b", "--reason", "r")[0] == 1
    assert "add --session" in capsys.readouterr().err
    assert _alr("tag", SID, "task:b", "--from-now")[0] == 1
    assert "--from-now goes with --move" in capsys.readouterr().err
    assert _alr("tag", SID, "task:b", "--move", "task:a", "task:b", "--reason", "r")[0] == 1
    assert "give no TAG" in capsys.readouterr().err
    assert _alr("tag", SID)[0] == 1
    assert "name the TAG" in capsys.readouterr().err


def test_a_session_with_no_numbered_turns_is_refused_naming_why(env, capsys):
    sink = Path(env["ALR_EMIT_SINK"])
    record = build_record(request_id=f"{SID}:r1", agent_id="a", outcome="ok",
                          finished_at="2026-11-06T10:00:00Z", cost_usd=None,
                          pricing_source="unknown", harness="hermes", session_id=SID,
                          tags=["task:a"])
    JsonlSink(sink)(record)
    assert _move(turns="1")[0] == 1
    err = capsys.readouterr().err
    assert "has no numbered turns" in err and "hermes records carry no turn index" in err


def test_turns_from_two_harnesses_are_refused_in_the_shell(env, capsys):
    sink = Path(env["ALR_EMIT_SINK"])
    JsonlSink(sink)(_turn(1))
    JsonlSink(sink)({**_turn(2, harness="grok-cli"), "request_id": "other-2"})
    assert _move(turns="1")[0] == 1
    assert "come from more than one harness (claude-code, grok-cli)" in capsys.readouterr().err


def test_the_old_forms_still_work_and_turns_also_takes_a_plain_add(sink):
    assert _alr("tag", "last", "review:done")[0] == 0
    assert _alr("tag", "last", "review:done", "--remove")[0] == 0
    code, out = _alr("tag", SID, "sprint-3", "--session")
    assert code == 0 and out.startswith("tagged sprint-3 on 8 requests")
    code, out = _alr("tag", SID, "late", "--session", "--turns", "2-3")
    assert (code, out) == (0, "tagged late on turns 2-3\n")
    assert "late" in _tags_by_turn(sink)[2] and "late" not in _tags_by_turn(sink)[4]


# ------------------------------------------------------------- in the session

def test_the_session_form_writes_the_same_lines_as_the_shell(env, tmp_path):
    shapes = []
    for form in ("shell", "session"):
        sink = Path(env["ALR_EMIT_SINK"])
        if sink.exists():
            sink.unlink()
        for n in range(1, 4):
            JsonlSink(sink)(_turn(n))
        if form == "shell":
            assert _move(turns="2-3", reason="booked wrong, sorry")[0] == 0
        else:
            r = commands.run("/alr-tag move task:a task:b turn 2-3 booked wrong, sorry", _ctx(env))
            assert r.refused is None, r.text
            assert r.text.startswith("alr tags: moved task:a -> task:b on turns 2-3 of session ")
            assert not r.changed and r.records == []
        turn_of = {r["alr_id"]: r["turn_index"] for r in load([sink]).current_records()}
        shapes.append([{**{k: v for k, v in d.items() if k not in ("tag_id", "tagged_at", "x_move")},
                        "alr_id": turn_of[d["alr_id"]]} for d in _tag_lines(sink)])
    assert shapes[0] == shapes[1] and len(shapes[0]) == 4
    assert shapes[0][0]["reason"] == "booked wrong, sorry"


def test_past_turns_only_by_default_leaves_the_tags_in_force(env, sink):
    ctx = _ctx(env)
    commands.run("/alr-tag add task:a", ctx)
    events = len(ctx.store().changes())
    r = commands.run("/alr-tag move task:a task:b t 3 wrong task", ctx)
    assert r.refused is None and "tags in force unchanged (add from-now" in r.text
    assert len(ctx.store().changes()) == events
    assert commands.run("/alr-tag list", ctx).text.startswith("alr tags (from turn 1): task:a")


def test_from_now_also_changes_the_tags_in_force_with_one_session_event(env, sink):
    ctx = _ctx(env)
    commands.run("/alr-tag add task:a team:x", ctx)
    r = commands.run("/alr-tag move task:a task:b turn 3-4 from-now wrong task", ctx)
    assert r.refused is None and r.changed and len(r.records) == 1
    event = r.records[0]
    assert event["x_move"] == _tag_lines(sink)[0]["x_move"]
    assert sorted(event["to"]["tags"]) == ["task:b", "team:x"]
    assert event["reason"] == "wrong task"
    assert event["x_command"] == "move task:a task:b turn 3-4 from-now"
    assert "tags in force: task:a team:x -> team:x task:b" in r.text
    assert len(_tag_lines(sink)) == 4


def test_undo_does_not_undo_a_move(env, sink):
    ctx = _ctx(env)
    commands.run("/alr-tag add task:a", ctx)
    commands.run("/alr-tag move task:a task:b turn 3 from-now wrong", ctx)
    commands.run("/alr-tag add team:x", ctx)
    assert commands.run("/alr-tag undo", ctx).refused is None      # the add is undone
    events, lines = len(ctx.store().changes()), len(_tag_lines(sink))
    r = commands.run("/alr-tag undo", ctx)
    assert r.refused == "move_not_undone" and "undo does not undo a move" in r.text
    assert "move it back with '/alr-tag move <new> <old> turn" in r.text
    assert (len(ctx.store().changes()), len(_tag_lines(sink))) == (events, lines)
    assert commands.run("/alr-tag list", ctx).text.startswith("alr tags (from turn 1): task:b")


@pytest.mark.parametrize("prompt", [
    "/alr-tag move task:a task:b turn 3",
    "/alr-tag move task:a task:b turn 3 from-now",
    "/alr-tag move task:a task:b 3 wrong",
    "/alr-tag move task:a",
])
def test_a_session_move_without_its_reason_or_turn_word_is_refused(env, sink, prompt):
    r = commands.run(prompt, _ctx(env))
    assert r.refused == "usage" and "a reason is required" in r.text
    assert _tag_lines(sink) == []


def test_a_session_move_refused_by_the_writer_writes_nothing(env, sink):
    r = commands.run("/alr-tag move task:q task:b turn 3 wrong", _ctx(env))
    assert r.refused == "move_not_written" and "nothing was written" in r.text
    r = commands.run("/alr-tag move task:a task:b turn 30 wrong", _ctx(env))
    assert r.refused == "move_not_written" and "has no turn 30" in r.text
    assert _tag_lines(sink) == []
    # the journal never keeps the typed tags of a refusal
    assert "task:q" not in json.dumps(_ctx(env).store().replies())


def test_another_harness_turns_are_refused_in_the_session(env, sink):
    r = commands.run("/alr-tag move task:a task:b turn 3 wrong", _ctx(env, "grok-cli"))
    assert r.refused == "move_not_written"
    assert "are claude-code turns, not grok-cli turns" in r.text
    assert _tag_lines(sink) == []


def test_the_shell_from_now_writes_the_session_event(env, sink, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    ctx = _ctx(env)
    commands.run("/alr-tag add task:a", ctx)
    code, out = _move("--from-now", turns="3")
    assert code == 0, out
    event = ctx.store().changes()[-1]
    assert event["x_move"] == _tag_lines(sink)[0]["x_move"] and event["to"]["tags"] == ["task:b"]
    assert "tags in force from turn 1: task:a -> task:b" in out


def test_the_shell_from_now_needs_the_session_state_here(sink, capsys):
    before = sink.read_bytes()
    assert _move("--from-now", turns="3")[0] == 1
    assert "has no state here" in capsys.readouterr().err
    assert sink.read_bytes() == before


def test_the_shell_from_now_takes_the_record_file_lock_before_the_session_lock(
        env, sink, monkeypatch, tmp_path):
    from alr_emit import sink as sink_mod
    from alr_emit.session import SessionStore

    monkeypatch.chdir(tmp_path)
    ctx = _ctx(env)
    commands.run("/alr-tag add task:a", ctx)
    key = sink_mod._held_key(JsonlSink(sink).lock_path)
    seen: list[bool] = []
    plain = SessionStore.locked

    def watched(self):
        seen.append(sink_mod._HELD.get(key) is not None)
        return plain(self)

    monkeypatch.setattr(SessionStore, "locked", watched)
    assert _move("--from-now", turns="3")[0] == 0
    assert seen and all(seen)


@pytest.mark.parametrize("prompt, first", [
    ("/alr-tag move task:a task:b turn 3 wrong", True),
    ("/alr-tag move task:a task:b turn 3 from-now wrong", True),
    ("/alr-grade 4 turn 3", False),        # /alr-grade keeps its order
    ("/alr-tag add team:x", False),
])
def test_the_session_move_takes_the_record_file_lock_before_the_session_lock(
        env, sink, monkeypatch, prompt, first):
    from alr_emit import sink as sink_mod
    from alr_emit.session import SessionStore

    ctx = _ctx(env)
    commands.run("/alr-tag add task:a", ctx)
    key = sink_mod._held_key(JsonlSink(sink).lock_path)
    seen: list[bool] = []
    plain = SessionStore.locked

    def watched(self):
        seen.append(sink_mod._HELD.get(key) is not None)
        return plain(self)

    monkeypatch.setattr(SessionStore, "locked", watched)
    r = commands.run(prompt, ctx)
    assert r.refused is None, r.text
    assert seen and seen[0] is first


def test_a_busy_record_file_lock_refuses_a_session_move_by_name(env, sink, monkeypatch):
    import contextlib

    from alr_emit.sink import SinkLockTimeout

    ctx = _ctx(env)

    @contextlib.contextmanager
    def busy(self, timeout=None):
        raise SinkLockTimeout("sink lock busy (records.jsonl.lock) after 10s")
        yield

    monkeypatch.setattr(JsonlSink, "locked", busy)
    before = sink.read_bytes()
    r = commands.run("/alr-tag move task:a task:b turn 3 wrong", ctx)
    assert r.refused == "move_not_written" and "sink lock busy" in r.text
    assert r.text.endswith("try again; nothing changed") and "nothing was written" not in r.text
    assert sink.read_bytes() == before


@pytest.mark.parametrize("argv", [
    ["tag", "last", "review:done"],
    ["tag", "last", "review:done", "--remove"],
    ["tag", SID, "--session", "--turns", "3", "--move", "task:a", "task:b", "--reason", "r"],
    ["tag", SID, "--session", "--turns", "3", "--move", "task:a", "task:b", "--reason", "r",
     "--from-now"],
    ["grade", "last", "4"],
])
def test_a_busy_record_file_lock_is_a_named_refusal_not_a_traceback(
        env, sink, monkeypatch, tmp_path, capsys, argv):
    import contextlib

    from alr_emit.sink import SinkLockTimeout

    monkeypatch.chdir(tmp_path)
    commands.run("/alr-tag add task:a", _ctx(env))

    @contextlib.contextmanager
    def busy(self, timeout=None):
        raise SinkLockTimeout("sink lock busy (records.jsonl.lock) after 10s")
        yield

    monkeypatch.setattr(JsonlSink, "locked", busy)
    before = sink.read_bytes()
    assert _alr(*argv)[0] == 1
    err = capsys.readouterr().err
    assert err.startswith("alr: sink lock busy") and "nothing was written" in err
    assert "Traceback" not in err and sink.read_bytes() == before


def test_a_from_now_move_on_turns_already_carrying_new_writes_only_the_session_event(env):
    sink = Path(env["ALR_EMIT_SINK"])
    JsonlSink(sink)(_turn(1, tags=["phase:x", "phase:y"]))
    ctx = _ctx(env)
    commands.run("/alr-tag add phase:x", ctx)
    before = sink.read_bytes()
    r = commands.run("/alr-tag move phase:x phase:y turn 1 from-now r", ctx)
    assert r.refused is None and r.changed and len(r.records) == 1, r.text
    assert sink.read_bytes() == before                    # no tag line
    assert "no line written: every target of session " in r.text
    assert "already carries phase:y (only the tags in force change)" in r.text
    assert r.records[0]["to"]["tags"] == ["phase:y"]
    assert commands.run("/alr-tag list", ctx).text.startswith("alr tags (from turn 1): phase:y")
    # without from-now it is still refused as changing nothing
    r = commands.run("/alr-tag move phase:y phase:x turn 1 r", ctx)
    assert r.refused == "move_not_written" and "would change nothing" in r.text


def test_the_readme_says_a_from_now_move_on_turns_already_carrying_new_is_not_refused():
    readme = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())
    assert ("unless it is a `from-now` move that changes the tags in force: then it writes "
            "no tag line, only its session event, and says so.") in readme


WORK_WARNING = ("(warning: the work_type: value is on neither the starter list nor the "
                "configured work_types; accepted)")


def test_a_from_now_move_gives_the_warnings_alr_tag_add_gives(env, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sink = Path(env["ALR_EMIT_SINK"])
    for n in range(1, 4):
        JsonlSink(sink)(_turn(n, tags=["work_type:build"]))
    ctx = _ctx(env)
    commands.run("/alr-tag add work_type:build", ctx)
    added = commands.run("/alr-tag add work_type:pairing", ctx)
    assert WORK_WARNING in added.text                     # what /alr-tag add says
    commands.run("/alr-tag add work_type:build", ctx)
    r = commands.run("/alr-tag move work_type:build work_type:pairing turn 2 from-now r", ctx)
    assert r.refused is None and r.changed, r.text
    assert r.text.endswith(WORK_WARNING) and r.journal.endswith(WORK_WARNING)
    r = commands.run("/alr-tag move work_type:build work_type:pairing turn 3 r", ctx)
    assert WORK_WARNING in r.text                         # past turns too: the new tag is checked


def test_the_shell_from_now_move_prints_the_warnings(env, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sink = Path(env["ALR_EMIT_SINK"])
    for n in range(1, 4):
        JsonlSink(sink)(_turn(n, tags=["work_type:build"]))
    commands.run("/alr-tag add work_type:build", _ctx(env))
    code, out = _alr("tag", SID, "--session", "--turns", "2", "--move", "work_type:build",
                     "work_type:pairing", "--reason", "r", "--from-now")
    assert code == 0 and out.rstrip("\n").endswith(WORK_WARNING), out


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("y_first", [False, True])
def test_one_numbering_names_one_record_for_alr_turns_alr_turns_grade_and_the_move(
        env, y_first, bound):
    sink = Path(env["ALR_EMIT_SINK"])
    write = JsonlSink(sink)
    write(_turn(1))
    write(_turn(2))
    # two records claim turn 3: x is the later as text, y the later instant; either
    # file order (y first: the later-finishing record before the other)
    x = {**_turn(3, cost=0.05), "request_id": f"{SID}:t0003x",
         "finished_at": "2026-11-06T10:05:00+01:00"}
    y = {**_turn(3, cost=0.07), "request_id": f"{SID}:t0003y",
         "finished_at": "2026-11-06T09:30:00Z"}
    for record in ((y, x) if y_first else (x, y)):
        # bound: the records carry the harness's own turn numbers, so /alr-turns lists
        # them in its other branch (by turn index and finish, not by journal number)
        write({**record, "x_claude_code_turn_number": 3} if bound else record)
    # and a record of the session with no turn index: no number at all
    write(build_record(request_id=f"{SID}:loose", agent_id="agent", outcome="ok",
                       finished_at="2026-11-06T09:40:00Z", cost_usd=0.01,
                       pricing_source="harness_reported", harness="claude-code",
                       session_id=SID, tags=list(BASE)))
    ctx = _ctx(env)
    # /alr-turns: turn 3 is y; x, which y outranks, reads (3)
    listed = {line.split()[0]: line for line in commands.run("/alr-turns", ctx).text.splitlines()[1:]}
    assert sorted(listed) == ["(3)", "1", "2", "3"]
    assert "$0.0700" in listed["3"] and "$0.0500" in listed["(3)"]
    assert commands.run("/alr-grade 4 turn 3", ctx).refused is None
    [grade] = [d for d in _docs(sink) if d.get("alr_schema") == "alr-grade/0.1"]
    assert grade["request_id"] == y["request_id"]
    r = commands.run("/alr-tag move task:a task:b turn 3 wrong", ctx)
    assert r.refused is None, r.text
    assert {d["request_id"] for d in _tag_lines(sink)} == {y["request_id"]}
    # alr turns: every bare number it shows names the record --turns takes; the record
    # that lost turn 3 shows (3), the record with no turn index shows -
    code, doc = _alr("turns", SID, str(sink), "--json")
    labels = [(t["label"], t["request_id"]) for t in json.loads(doc)["turns"]]
    assert sorted(labels) == sorted([("1", f"{SID}:t0001"), ("2", f"{SID}:t0002"),
                                     ("3", y["request_id"]), ("(3)", x["request_id"]),
                                     ("-", f"{SID}:loose")])
    code, out = _alr("turns", SID, str(sink))
    assert sorted(line.split()[0] for line in out.splitlines()
                  if line.startswith(("1 ", "2 ", "3 ", "(3) ", "- "))) == ["(3)", "-", "1", "2", "3"]


# ------------------------------------------------------------- sinks

def test_syslog_forwards_each_pair_adjacent(sink, capsys):
    _move(turns="3-4")
    target = urlunsplit(("tcp", f"{LOOPBACK}:514", "", "", ""))
    assert cli.main(["syslog", "send", "--to", target, "--dry-run", str(sink)]) == 0
    frames = [line for line in capsys.readouterr().out.splitlines() if line]
    msgs = [json.loads(f[f.index("{"):]) for f in frames]
    moved = [i for i, m in enumerate(msgs) if "x_move" in m]
    assert len(moved) == 4 and moved == list(range(moved[0], moved[0] + 4))
    assert [msgs[i]["action"] for i in moved] == ["remove", "add"] * 2


def test_a_real_send_after_a_move_delivers_its_lines_once_from_the_cursor(sink):
    from syslog_support import Receiver

    port: list[int] = []      # one target (the cursor is per target): the same port each time

    def send() -> list[dict]:
        receiver = Receiver(port=port[0]) if port else Receiver()
        port[:] = [receiver.port]
        target = urlunsplit(("tcp", f"{LOOPBACK}:{receiver.port}", "", "", ""))
        assert cli.main(["syslog", "send", "--to", target, str(sink)]) == 0
        receiver.finish()
        assert receiver.problems == [] and receiver.partial == 0, receiver.problems
        return [json.loads(body) for body in receiver.bodies()]

    assert len(send()) == 8                           # the turns, before the move
    _move(turns="3-4")
    moved = send()                                    # only what the cursor has not sent
    assert [(m["action"], m["tag"]) for m in moved] == [("remove", "task:a"), ("add", "task:b")] * 2
    assert len({m["x_move"] for m in moved}) == 1
    assert send() == []                               # the cursor is past the move


# ------------------------------------------------------------- help and docs

def _all_parsers(parser) -> list:
    """The parser and every subparser under it, at every depth."""
    found = [parser]
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                found += _all_parsers(child)
    return found


@pytest.mark.parametrize("columns", ["60", "80", "100", "200"])
def test_the_help_names_move_turns_and_from_now(monkeypatch, columns):
    monkeypatch.setenv("COLUMNS", columns)
    parser = cli.build_parser()
    help_text = parser._subparsers._group_actions[0].choices["tag"].format_help()
    # a flag name is never split at its hyphen, whatever the width
    assert "--from-now" in help_text and "--from-\n" not in help_text
    text = " ".join(help_text.split())
    for word in ("--move OLD NEW", "--turns N[-M]", "--from-now", "x_move",
                 "the subagent records each target started (one without OLD is skipped)",
                 "a target already carrying NEW is left alone (no lines), and refused when "
                 "every one does (with --from-now, when the tags in force change, it "
                 "writes only the session event); needs --reason",
                 "moving back restores the turns exactly (not a started record that carried "
                 "NEW but not OLD: it is moved back)"):
        assert word in text, word
    assert "--move OLD NEW --reason TEXT" in cli.__doc__
    screen = commands.help_screen("personal", True)
    # the move's syntax is on a row of its own
    [row] = [line for line in screen.splitlines() if line.startswith("/alr-tag move ")]
    assert row == ("/alr-tag move <old> <new> turn <N>[-<M>] [from-now] <reason> "
                   "retag past turns")
    assert commands.TAG_MOVE_FORM in commands.TAG_VERB_TABLE
    assert "(also: clear, undo)" in screen
    assert {v for v, *_ in commands.FOLDED_FORMS["alr-tag"]} == {"clear", "undo"}
    assert "move" in commands.TAG_VERBS


_HYPHEN_SPLIT = re.compile(r"--[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-$")


@pytest.mark.parametrize("columns", ["40", "60", "80", "100", "200"])
def test_no_help_line_of_any_subcommand_ends_in_a_split_flag_name(monkeypatch, columns):
    monkeypatch.setenv("COLUMNS", columns)
    parsers = _all_parsers(cli.build_parser())
    assert len(parsers) > 30                 # the walk reaches the nested subcommands
    for parser in parsers:
        assert parser.formatter_class is cli.HelpFormatter, parser.prog
        for line in parser.format_help().splitlines():
            assert not _HYPHEN_SPLIT.search(line.rstrip()), (parser.prog, line)


def test_the_readme_and_release_notes_say_what_a_move_does():
    readme = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())
    for phrase in ('"I booked turns 3-7 to the wrong task."',
                   "alr tag last --session --turns 3-7 --move task:a task:b --reason \"wrong task\"",
                   "/alr-tag move task:a task:b turn 3-7 wrong task",
                   "**Past turns only, unless `--from-now`.**",
                   "**What is written: two linked lines per turn, never a rewrite.**",
                   "**All or nothing.**",
                   "**The records a turn started move with it.**",
                   "In the session only this harness's records count toward the turn numbers (the records a turn started move with it whatever their harness or session).",
                   "are named in the `rm` row's text, so that `/alr-tag move` has a row of its own",
                   "A bare number is always the record `/alr-turns`, `/alr-grade`, and `alr tag --turns` name by it",
                   'it is left alone: no line is written for it, and the reply names it "already on, not changed"',
                   "When every target already carries the new tag, the move would change nothing and is refused, unless",
                   "moving back restores every moved turn's tags exactly",
                   '("turns 3-5 and the 4 subagent records they started")',
                   "A started record that does not carry the old tag is skipped, never a refusal",
                   "**`/alr-tag undo` does not undo a move.**",
                   "(`move_not_undone`)",
                   "each turn's two lines arrive adjacent, sharing `x_move`",
                   "Contrast `/alr-tag add task:b` on a one-value key"):
        assert phrase in readme, phrase
    notes = release_notes().read_text(encoding="utf-8")
    new = notes.split("\n## Highlights\n", 1)[1].split("\n## ", 1)[0]
    assert "- `alr tag --move OLD NEW --reason TEXT` and `/alr-tag move" in new
    assert ("A move also moves the records of the subagents that the moved turns started, and "
            "of their subagents. A "
            "subagent record that does not carry the old tag is skipped, and the reply counts "
            "the skipped ones.") in new
    assert "started move with it" not in new
    assert ("Moving back restores the moved turns exactly. One case is not exact: a subagent "
            "record that carried the new tag but not the old one is skipped by the move and "
            "moved by the move back.") in new
    assert "(one without the old tag is skipped and counted)" not in new
    assert "exact undo" not in new


def test_the_known_limits_name_a_moves_lines_dated_after_a_future_event():
    phrase = ("This happens only when a tag event is dated later than now (a clock set back, "
              "or a future-dated record) and that event gave the old tag or names the new one. "
              "`alr tag --move` then dates its own line for that tag just after that event.")
    narrower = "When the old tag came from a tag event dated later than now"
    readme = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    notes = release_notes().read_text(encoding="utf-8")
    for section in (readme.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0],
                    notes.split("\n## Known limits\n", 1)[1]):
        assert phrase in section and narrower not in section


def test_the_refusal_codes_the_readme_names_are_the_codes_the_code_uses():
    source = (ROOT / "alr_emit" / "commands.py").read_text(encoding="utf-8")
    readme = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    for code in ("move_not_undone",):
        assert f'"{code}"' in source and f"`{code}`" in readme
    assert commands.MOVE_FIELD == "x_move" and "`x_move`" in readme
