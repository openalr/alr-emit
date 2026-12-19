"""``alr export`` (the filtered form): which lines are written, and how."""

from __future__ import annotations

import json
import os

import alr_export_support as sup
import pytest
from alr_export_support import (
    acceptance,
    cost_fix,
    grade,
    line,
    plan,
    record,
    run,
    tag_event,
    write,
)

from alr_emit.otel_ctl import is_posix
from alr_emit.viewer import corpus


def lines_of(text: str) -> list[bytes]:
    return [ln.encode("utf-8") for ln in text.splitlines()]


def mixed(tmp_path):
    """One file holding every 0.1 type, some lines spelled with spaces."""
    items = [line(record(1), spaced=True), line(tag_event(1, 1, "client:acme")),
             line(grade(1, 1)), line(cost_fix(1, 1)), line(plan()), line(acceptance()),
             line(record(2, day=5))]
    return write(tmp_path / "r.jsonl", *items), items


def test_every_usable_document_is_written_as_its_own_line_bytes_in_file_order(tmp_path, capsys):
    f, items = mixed(tmp_path)
    code, out, err = run([str(f)], capsys)
    assert code == 0 and lines_of(out) == items
    assert items[0] != line(record(1))                 # the spaced spelling is kept, not rewritten
    assert "exported 7 lines" in err


def test_the_default_file_is_the_emitters_sink(tmp_path, monkeypatch, capsys):
    f, items = mixed(tmp_path)
    monkeypatch.setenv("ALR_EMIT_SINK", str(f))
    code, out, _ = run([], capsys)
    assert code == 0 and lines_of(out) == items


def test_a_missing_file_or_default_is_a_refusal(tmp_path, monkeypatch, capsys):
    code, out, err = run([str(tmp_path / "gone.jsonl")], capsys)
    assert code == 1 and out == "" and "gone.jsonl" in err
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    code, _, err = run([], capsys)
    assert code == 1 and "no records yet" in err


def test_a_directory_contributes_its_jsonl_files_sorted(tmp_path, capsys):
    d = tmp_path / "d"
    d.mkdir()
    write(d / "b.jsonl", line(record(2)))
    write(d / "a.jsonl", line(record(1)))
    code, out, _ = run([str(d)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-1", "alr-2"]


def test_the_output_validates_against_the_frozen_schemas_and_loads_the_same(tmp_path, capsys):
    f, _ = mixed(tmp_path)
    code, out, _ = run([str(f)], capsys)
    assert code == 0 and sup.assert_schema_valid(lines_of(out)) == 7
    g = write(tmp_path / "again.jsonl", *lines_of(out))
    a, b = corpus.load([f]), corpus.load([g])
    assert (sorted(a.records), len(a.grades), len(a.corrections), len(a.tag_events),
            len(a.plans), len(a.acceptances)) == (
        sorted(b.records), len(b.grades), len(b.corrections), len(b.tag_events),
        len(b.plans), len(b.acceptances))


# ------------------------------------------------------------------ copies

def test_exact_copies_of_one_alr_id_are_written_once_as_the_first(tmp_path, capsys):
    first = line(record(1))
    respelled = line(record(1), spaced=True)          # the same record, spelled differently
    f = write(tmp_path / "r.jsonl", first, line(record(2)), respelled, first)
    code, out, _ = run([str(f)], capsys)
    assert code == 0 and lines_of(out) == [first, line(record(2))]


def test_exact_copies_in_two_files_are_written_once(tmp_path, capsys):
    a = write(tmp_path / "a.jsonl", line(record(1)))
    b = write(tmp_path / "b.jsonl", line(record(1)), line(record(2)))
    code, out, _ = run([str(a), str(b)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-1", "alr-2"]


def test_copies_that_differ_are_all_left_out_and_counted(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)), line(record(1, cost_usd=9.0)),
              line(record(2)))
    code, out, err = run([str(f)], capsys)
    assert code == 0 and [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-2"]
    assert "2 copies of one alr_id that differ" in err


# ------------------------------------------------------------------ what is left out

def test_unusable_lines_are_counted_by_kind_and_never_named_or_echoed(tmp_path, capsys):
    f = tmp_path / "r.jsonl"
    f.write_bytes(
        line(record(1)) + b"\n" + b'{"note":"PRIVATE-MARKER"\n' + b"[1]\n"
        + line({"alr_schema": "alr/0.1", "alr_id": "x"}) + b"\n"
        + line({"alr_schema": "other/9", "n": "PRIVATE-MARKER"}) + b"\n"
        + b'{"a":"\xff"}\n' + b"\n   \n")
    code, out, err = run([str(f)], capsys)
    assert code == 0 and lines_of(out) == [line(record(1))]
    assert "3 not readable as a document" in err and "1 invalid" in err
    assert "1 of another schema" in err and "alr check" in err
    assert "PRIVATE-MARKER" not in err and "r.jsonl:" not in err


def test_the_session_schema_is_not_a_document_of_the_family_and_is_left_out(tmp_path, capsys):
    other = {"alr_schema": "alr-session/0.1", "session_id": "s"}
    f = write(tmp_path / "r.jsonl", line(other), line(record(1)))
    code, out, err = run([str(f)], capsys)
    assert code == 0 and len(lines_of(out)) == 1 and "1 of another schema" in err


def test_an_unterminated_last_line_that_is_whole_is_written(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)), tail=line(record(2)))
    code, out, _ = run([str(f)], capsys)
    assert code == 0 and len(lines_of(out)) == 2


def test_a_crlf_line_keeps_its_carriage_return(tmp_path, capsys):
    f = tmp_path / "r.jsonl"
    f.write_bytes(line(record(1)) + b"\r\n")
    code, out, _ = run([str(f)], capsys)
    assert code == 0 and out == line(record(1)).decode() + "\r\n"


# ------------------------------------------------------------------ filters

def three_days(tmp_path):
    items = [line(record(1, day=1)), line(record(2, day=2)), line(record(3, day=3))]
    return write(tmp_path / "r.jsonl", *items), items


def test_since_is_inclusive_and_until_is_exclusive_on_finished_at(tmp_path, capsys):
    f, items = three_days(tmp_path)
    _, out, _ = run(["--since", "2026-03-02T05:06:07Z", str(f)], capsys)
    assert lines_of(out) == items[1:]
    _, out, _ = run(["--until", "2026-03-03T05:06:07Z", str(f)], capsys)
    assert lines_of(out) == items[:2]
    _, out, _ = run(["--since", "2026-03-02T05:06:07Z", "--until", "2026-03-03T05:06:07Z", str(f)],
                    capsys)
    assert lines_of(out) == items[1:2]


def test_times_are_compared_as_instants_across_offsets(tmp_path, capsys):
    f, items = three_days(tmp_path)
    # seven o'clock at +02:00 is five o'clock at Z: the same instant as day 2's finish
    _, out, _ = run(["--since", "2026-03-02T07:06:07+02:00", str(f)], capsys)
    assert lines_of(out) == items[1:]


@pytest.mark.parametrize("flag, value", [
    ("--since", "2026-03-02"), ("--until", "2026-03-02T05:06:07"), ("--since", "yesterday"),
])
def test_a_time_without_an_offset_is_refused(flag, value, tmp_path, capsys):
    f, _ = three_days(tmp_path)
    code, out, err = run([flag, value, str(f)], capsys)
    assert code == 1 and out == "" and "RFC 3339" in err


def test_since_after_until_is_refused(tmp_path, capsys):
    f, _ = three_days(tmp_path)
    code, out, err = run(["--since", "2026-03-03T00:00:00Z", "--until", "2026-03-01T00:00:00Z",
                          str(f)], capsys)
    assert code == 1 and out == "" and "--since is after --until" in err


def test_amendments_go_with_the_request_they_target(tmp_path, capsys):
    items = [line(record(1, day=1)), line(record(2, day=3)),
             line(tag_event(1, 1, "client:a")), line(tag_event(2, 2, "client:b")),
             line(grade(1, 1)), line(grade(2, 2)), line(cost_fix(1, 1)), line(cost_fix(2, 2))]
    f = write(tmp_path / "r.jsonl", *items)
    _, out, _ = run(["--until", "2026-03-02T00:00:00Z", str(f)], capsys)
    assert lines_of(out) == [items[0], items[2], items[4], items[6]]


def test_an_amendment_with_no_record_is_left_out_when_a_filter_is_given(tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1)), line(grade(9, 9)))
    _, out, _ = run([str(f)], capsys)
    assert len(lines_of(out)) == 2
    _, out, _ = run(["--since", "2026-01-01T00:00:00Z", str(f)], capsys)
    assert len(lines_of(out)) == 1


def test_project_matches_the_resolved_project_tag(tmp_path, capsys):
    items = [line(record(1, project="pa")), line(record(2, project="pb")),
             line(plan("pa")), line(plan("pb")), line(acceptance("pa")), line(acceptance("pb")),
             line(grade(1, 1)), line(grade(2, 2))]
    f = write(tmp_path / "r.jsonl", *items)
    _, out, _ = run(["--project", "pa", str(f)], capsys)
    assert lines_of(out) == [items[0], items[2], items[4], items[6]]


def test_a_tag_event_that_moves_the_project_is_followed(tmp_path, capsys):
    """Record 1 was tagged pa; an event adds pb and removes pa: its project is pb now."""
    move = [line(tag_event(1, 1, "project:pa", action="remove")),
            line(tag_event(2, 1, "project:pb"))]
    # a record that carries no project of its own, given one by an event
    bare = record(2, tags=[])
    f = write(tmp_path / "r.jsonl", line(record(1, project="pa")), *move, line(bare),
              line(tag_event(3, 2, "project:pb")))
    _, out, _ = run(["--project", "pb", str(f)], capsys)
    ids = [json.loads(x).get("alr_id") for x in lines_of(out)]
    assert ids.count("alr-1") == 1 and ids.count("alr-2") == 1
    _, out, _ = run(["--project", "pa", str(f)], capsys)
    assert [json.loads(x).get("alr_id") for x in lines_of(out) if b"alr_id" in x] == []


def test_a_superseded_record_follows_its_lineage_for_the_project(tmp_path, capsys):
    old = record(1, project="pa")
    new = record(2, project="pb", supersedes="alr-1", request_id="req-1", agent_id="agent-1")
    f = write(tmp_path / "r.jsonl", line(old), line(new))
    _, out, _ = run(["--project", "pb", str(f)], capsys)
    assert [json.loads(x)["alr_id"] for x in lines_of(out)] == ["alr-1", "alr-2"]


def test_plans_and_acceptances_ignore_the_time_window(tmp_path, capsys):
    items = [line(record(1, day=1)), line(plan()), line(acceptance())]
    f = write(tmp_path / "r.jsonl", *items)
    _, out, _ = run(["--since", "2027-01-01T00:00:00Z", str(f)], capsys)
    assert lines_of(out) == items[1:]


# ------------------------------------------------------------------ --out

def test_out_is_written_atomically_with_mode_0600(tmp_path, capsys):
    f, items = mixed(tmp_path)
    target = tmp_path / "x.jsonl"
    code, out, _ = run(["--out", str(target), str(f)], capsys)
    assert code == 0 and out == "" and target.read_bytes() == b"".join(i + b"\n" for i in items)
    if is_posix():
        assert target.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_out_that_is_an_input_is_refused_and_the_input_is_untouched(tmp_path, capsys):
    f, _ = mixed(tmp_path)
    before = f.read_bytes()
    code, _, err = run(["--out", str(f), str(f)], capsys)
    assert code == 1 and "one of the files being read" in err and f.read_bytes() == before


@pytest.mark.skipif(not is_posix(), reason="a symbolic link needs POSIX")
def test_out_that_is_a_link_to_an_input_is_refused(tmp_path, capsys):
    f, _ = mixed(tmp_path)
    link = tmp_path / "link.jsonl"
    link.symlink_to(f)
    before = f.read_bytes()
    code, _, err = run(["--out", str(link), str(f)], capsys)
    assert code == 1 and "one of the files being read" in err and f.read_bytes() == before


def test_out_in_a_missing_directory_is_a_refusal(tmp_path, capsys):
    f, _ = mixed(tmp_path)
    code, _, err = run(["--out", str(tmp_path / "no" / "x.jsonl"), str(f)], capsys)
    assert code == 1 and "cannot write" in err and not os.path.exists(tmp_path / "no")


# ------------------------------------------------------------------ usage

def test_usage_errors_exit_2(tmp_path, capsys):
    code, _, _ = run(["--no-such-option"], capsys)
    assert code == 2


def test_a_key_file_without_redact_is_refused(tmp_path, capsys):
    f, _ = mixed(tmp_path)
    key = tmp_path / "k"
    key.write_bytes(bytes(range(32)))
    code, out, err = run(["--redact-key-file", str(key), str(f)], capsys)
    assert code == 1 and out == "" and "needs --redact" in err
