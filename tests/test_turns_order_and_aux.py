"""``alr turns``: a subagent's row comes right after the turn that spawned it (by its
``parent_request_id``) on every harness, and an auxiliary call with no turn index is
labelled ``aux``, never a number, in the table and in ``--json``. ``alr tag last`` and
``alr grade last`` take the latest finished turn by the rule ``/alr-grade`` uses, so never
an auxiliary call.

The reported shapes: the Claude Code and Grok ``sub`` rows came last, after ``session``;
Hermes's ``sub`` (its own ``turn_index`` 1, spawned in turn 2) sorted after turn 1; and
Hermes's title record (``turn_index`` null) was labelled ``7``.
"""

from __future__ import annotations

import io
import json

import pytest

from alr_emit.viewer import cli


def _rec(rid, *, sid="S", index=None, parent=None, finished=10, task=None, harness="h",
         inclusion=None, space=None):
    doc = {"alr_schema": "alr/0.1", "alr_id": f"id-{rid}", "request_id": rid, "agent_id": "a",
           "outcome": "ok", "emitted_at": "2026-11-04T10:00:00Z",
           "started_at": f"2026-11-04T10:00:{finished - 1:02d}Z",
           "finished_at": f"2026-11-04T10:00:{finished:02d}Z", "tokens": {"input": 1},
           "cost_usd": None, "cost_is_partial": False, "pricing_source": "unknown",
           "synthetic": False, "session_id": sid, "harness": harness}
    if index is not None:
        doc["turn_index"] = index
        doc["turn_index_space"] = space or "eager"
    if parent is not None:
        doc["parent_request_id"] = parent
        doc["parent_inclusion"] = inclusion or "cost_in_parent"
    if task is not None:
        doc["task_class"] = task
    return doc


def _write(tmp_path, records):
    path = tmp_path / "r.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _turns(path, session="S"):
    buf = io.StringIO()
    assert cli.main(["turns", session, "--json", "--tz", "utc", str(path)], out=buf) == 0
    return [(row["request_id"], row["label"]) for row in json.loads(buf.getvalue())["turns"]]


@pytest.mark.parametrize("harness", ["claude-code", "grok-cli"])
def test_a_sub_row_follows_its_spawning_turn(tmp_path, harness):
    records = [
        _rec("S", finished=30, harness=harness),                        # the session record
        _rec("S:t0001", index=1, parent="S", finished=5, harness=harness),
        _rec("S:t0002", index=2, parent="S", finished=12, harness=harness),
        _rec("S:t0003", index=3, parent="S", finished=20, harness=harness),
        _rec("S:sub:a1:t0001", parent="S:t0002", finished=11, harness=harness),
    ]
    rows = _turns(_write(tmp_path, records))
    assert rows == [("S:t0001", "1"), ("S:t0002", "2"), ("S:sub:a1:t0001", "sub"),
                    ("S:t0003", "3"), ("S", "session")]


def test_hermes_sub_and_aux_rows(tmp_path):
    records = [
        _rec("S:t1", index=1, finished=5, harness="hermes"),
        _rec("S:t2", index=2, finished=15, harness="hermes"),
        _rec("child:t1", index=1, parent="S:t2", inclusion="separate", finished=12,
             harness="hermes"),
        _rec("aux-3cfb", task="aux:title", finished=6, harness="hermes"),
    ]
    path = _write(tmp_path, records)
    rows = _turns(path)
    assert rows == [("S:t1", "1"), ("S:t2", "2"), ("child:t1", "sub"), ("aux-3cfb", "aux")]
    buf = io.StringIO()
    assert cli.main(["turns", "S", "--tz", "utc", str(path)], out=buf) == 0
    aux_line = next(line for line in buf.getvalue().splitlines() if line.startswith("aux"))
    assert aux_line.split()[0] == "aux"
    assert "aux = an auxiliary call, no turn of its own" in " ".join(buf.getvalue().split())


def test_tag_and_grade_last_skip_an_auxiliary_call(tmp_path):
    records = [
        _rec("S:t1", index=1, finished=5, harness="hermes"),
        _rec("aux-late", task="aux", finished=40, harness="hermes"),   # the latest record
    ]
    path = _write(tmp_path, records)
    from alr_emit.viewer import corpus as corpus_mod

    assert cli.select_request(corpus_mod.load([path]), "last") == "S:t1"
    assert cli.main(["grade", "last", "4", "--file", str(path)], out=io.StringIO()) == 0
    grades = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()
              if json.loads(x).get("alr_schema") == "alr-grade/0.1"]
    assert [g["request_id"] for g in grades] == ["S:t1"]


def _last(tmp_path, records):
    from alr_emit.viewer import corpus as corpus_mod

    return cli.select_request(corpus_mod.load([_write(tmp_path, records)]), "last")


def test_last_is_the_finished_turn_rule_itself(tmp_path, monkeypatch):
    """Only ``commands.is_finished_turn`` skips the later records here: the session record
    (no turn index, not an auxiliary call) and a subagent's turn with an index of its own
    finish after the last turn, and neither is a finished turn of the session."""
    from alr_emit import commands

    records = [
        _rec("S:t1", index=1, parent="S", finished=5, harness="claude-code"),
        _rec("S:sub:a1:t0001", index=1, parent="S:t1", finished=30, harness="claude-code"),
        _rec("S", finished=50, harness="claude-code"),                 # the session record
    ]
    assert _last(tmp_path, records) == "S:t1"
    seen = []
    real = commands.is_finished_turn

    def spy(rec, sid):
        seen.append(rec["request_id"])
        return real(rec, sid)

    monkeypatch.setattr(commands, "is_finished_turn", spy)
    assert _last(tmp_path, records) == "S:t1"
    assert sorted(seen) == sorted(r["request_id"] for r in records)  # the rule decided


def test_last_without_turn_indexes_never_picks_a_subagent(tmp_path):
    """Records with no turn index (headless runs) fall back to the latest that is no side
    record: a subagent's record that finished later is never ``last``."""
    records = [
        _rec("run-1", finished=5, harness="grok-cli"),
        _rec("run-1:sub:c1", parent="run-1", inclusion="included_in_parent", finished=40,
             harness="grok-cli"),
    ]
    assert _last(tmp_path, records) == "run-1"
