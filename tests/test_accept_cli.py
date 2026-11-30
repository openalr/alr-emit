"""``alr accept`` and ``alr accept --withdraw`` (SPEC §9.2): seq, who, idempotency, races."""

from __future__ import annotations

import io
import json
import threading
import time

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, corpus, plan_cli

PLAN = '{"tasks": [{"task": "P-1:design", "budget_usd": "6"}]}'


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    stamps = iter(f"2026-10-24T18:00:{s:02d}Z" for s in range(60))
    monkeypatch.setattr(plan_cli, "now", lambda: next(stamps))
    from alr_emit.viewer import accept_cli
    monkeypatch.setattr(accept_cli, "now", plan_cli.now)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)
    monkeypatch.setenv("USER", "os-user")


@pytest.fixture
def sink(tmp_path):
    path = tmp_path / "records.jsonl"
    plan = tmp_path / "plan.json"
    plan.write_text(PLAN, encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["plan", "new", "--project", "P-1", "--basis", "metered", "--from", str(plan),
                     "--file", str(path), "--by", "owner-1"], out=out) == 0
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def accept(sink, *extra, task="P-1:design", by="reviewer-1"):
    return run("accept", "--project", "P-1", "--task", task, "--file", sink,
               *(("--by", by) if by is not None else ()), *extra)


def acceptances(sink):
    """The sink's acceptances, read and told apart as the product does (never by raw text)."""
    return [doc for _, doc, _ in corpus.sink_lines(sink)
            if plans.schema_of(doc) == plans.ACCEPTANCE_SCHEMA]


def test_the_acceptances_helper_reads_an_escaped_line_as_the_product_does(sink):
    other = json.dumps({"alr_schema": "alr-acceptance/0.1", "project": "P-1",
                        "task": "P-1:design", "seq": 1, "accepted_at": "2026-10-24T17:00:00Z",
                        "accepted_by": "other-producer", "withdrawn": False},
                       separators=(",", ":"))
    escaped = other.replace('"alr-acceptance/0.1"', '"alr-acceptance\\/0.1"')
    assert escaped != other and json.loads(escaped) == json.loads(other)
    with sink.open("a", encoding="utf-8") as fh:
        fh.write(escaped + "\n")
    assert [(a["seq"], a["accepted_by"]) for a in acceptances(sink)] == [(1, "other-producer")]
    assert accept(sink)[0] == 0
    assert [a["seq"] for a in acceptances(sink)] == [1, 2]


def test_accept_writes_seq_1_with_the_grade_and_evidence(sink):
    code, text = accept(sink, "--grade", "4", "--evidence", "https://git.example.com/c/5f2c9a1")
    assert code == 0
    assert text == f"accepted P-1:design: seq 1, by reviewer-1, grade 4, to {sink}\n"
    line = sink.read_text(encoding="utf-8").splitlines()[-1]
    assert line == ('{"alr_schema":"alr-acceptance/0.1","project":"P-1","task":"P-1:design",'
                    '"seq":1,"accepted_at":"2026-10-24T18:00:01Z","accepted_by":"reviewer-1",'
                    '"withdrawn":false,"grade":4,"evidence":"https://git.example.com/c/5f2c9a1"}')
    assert plans.validate_acceptance(json.loads(line)) == (True, "")


def test_a_task_named_after_its_project_is_not_followed_by_the_project_again(sink):
    """``P-1:design`` already says its project: no "P-1:design of P-1". A task whose name
    does not start with its project keeps "of P-1"."""
    code, text = accept(sink, "--grade", "4")
    assert code == 0 and text.startswith("accepted P-1:design: seq 1,") and " of P-1" not in text
    code, text = accept(sink, "--grade", "4")
    assert text.startswith("P-1:design is already accepted with this content as seq 1"), text
    code, text = accept(sink, task="P-1x:design")
    assert code == 0 and "accepted P-1x:design of P-1: seq 1," in text, text
    code, text = accept(sink, task="design")
    assert code == 0 and "accepted design of P-1: seq 1," in text, text


def test_withdraw_takes_the_next_seq_and_carries_no_grade(sink, capsys):
    assert accept(sink, "--grade", "3")[0] == 0
    code, text = accept(sink, "--withdraw", "--reason", "review found gaps; back for rework")
    assert code == 0
    assert text == (f"withdrew the acceptance of P-1:design: seq 2, by reviewer-1, "
                    f"to {sink}\n")
    one, two = acceptances(sink)
    assert (one["seq"], one["withdrawn"], two["seq"], two["withdrawn"]) == (1, False, 2, True)
    assert "grade" not in two and two["reason"] == "review found gaps; back for rework"
    assert accept(sink, "--grade", "5")[0] == 0
    assert [a["seq"] for a in acceptances(sink)] == [1, 2, 3]


def test_a_withdrawal_with_a_grade_or_without_a_reason_exits_2(sink, capsys):
    assert accept(sink)[0] == 0
    assert accept(sink, "--withdraw", "--grade", "2", "--reason", "x")[0] == 2
    assert "carries no grade" in capsys.readouterr().err
    assert accept(sink, "--withdraw")[0] == 2
    assert accept(sink, "--withdraw", "--reason", "   ")[0] == 2
    assert len(acceptances(sink)) == 1


def test_withdrawing_what_is_not_accepted_is_refused(sink, capsys):
    assert accept(sink, "--withdraw", "--reason", "x")[0] == 1
    assert "it has no acceptance" in capsys.readouterr().err
    assert accept(sink)[0] == 0
    assert accept(sink, "--withdraw", "--reason", "x")[0] == 0
    assert accept(sink, "--withdraw", "--reason", "another reason")[0] == 1
    assert "is a withdrawal" in capsys.readouterr().err
    assert [a["seq"] for a in acceptances(sink)] == [1, 2]


def test_running_accept_again_with_the_same_content_writes_nothing(sink):
    assert accept(sink, "--grade", "4")[0] == 0
    before = sink.read_bytes()
    code, text = accept(sink, "--grade", "4")
    assert code == 0 and "already accepted with this content as seq 1" in text
    assert sink.read_bytes() == before
    assert accept(sink, "--withdraw", "--reason", "r")[0] == 0
    before = sink.read_bytes()
    code, text = accept(sink, "--withdraw", "--reason", "r")
    assert code == 0 and "already withdrawn with this content as seq 2" in text
    assert sink.read_bytes() == before


# A no-op is judged against the greatest seq only, never an earlier one: the
# same content as an earlier seq is a new decision and takes the next seq.

def _payloads(sink):
    return [plans.acceptance_payload(a) for a in acceptances(sink)]


def test_re_accepting_after_a_withdrawal_writes_seq_3_with_seq_1s_content(sink):
    assert accept(sink, "--grade", "4", "--evidence", "e", "--reason", "done")[0] == 0
    assert accept(sink, "--withdraw", "--reason", "gaps")[0] == 0
    code, text = accept(sink, "--grade", "4", "--evidence", "e", "--reason", "done")
    assert code == 0 and text.startswith("accepted P-1:design: seq 3"), text
    one, _, three = _payloads(sink)
    assert one == three and [a["seq"] for a in acceptances(sink)] == [1, 2, 3]


def test_withdrawing_again_after_a_re_acceptance_writes_seq_4_with_seq_2s_content(sink):
    assert accept(sink)[0] == 0
    assert accept(sink, "--withdraw", "--reason", "gaps")[0] == 0
    assert accept(sink)[0] == 0
    code, text = accept(sink, "--withdraw", "--reason", "gaps")
    assert code == 0 and "seq 4" in text, text
    _, two, _, four = _payloads(sink)
    assert two == four and [a["seq"] for a in acceptances(sink)] == [1, 2, 3, 4]


def test_the_same_content_as_seq_1_under_an_invalid_seq_2_is_written_as_seq_3(sink):
    assert accept(sink, "--grade", "4")[0] == 0
    with sink.open("a", encoding="utf-8") as fh:
        fh.write('{"alr_schema":"alr-acceptance/0.1","project":"P-1","task":"P-1:design",'
                 '"seq":2}\n')                                   # invalid, but the latest seq
    code, text = accept(sink, "--grade", "4")
    assert code == 0 and "seq 3" in text and "already" not in text, text
    assert [a["seq"] for a in acceptances(sink)] == [1, 2, 3]


def test_a_different_acceptance_takes_the_next_seq(sink):
    assert accept(sink, "--grade", "3")[0] == 0
    assert accept(sink, "--grade", "4")[0] == 0           # a regrade is a new acceptance
    assert [(a["seq"], a["grade"]) for a in acceptances(sink)] == [(1, 3), (2, 4)]


def test_a_conflicting_or_invalid_seq_is_never_reused(sink):
    with sink.open("a", encoding="utf-8") as fh:
        fh.write('{"alr_schema":"alr-acceptance/0.1","project":"P-1","task":"P-1:design",'
                 '"seq":1}\n')                                   # invalid, but it holds seq 1
    assert accept(sink)[0] == 0
    assert [a["seq"] for a in acceptances(sink)] == [1, 2]


def test_a_task_no_plan_holds_is_accepted_with_a_warning(sink):
    code, text = accept(sink, task="P-1:unplanned")
    assert code == 0
    first, second = text.splitlines()
    assert first.startswith("warning: no plan of P-1 in ") and "holds P-1:unplanned" in first
    assert second.startswith("accepted P-1:unplanned: seq 1")
    assert acceptances(sink)[0]["task"] == "P-1:unplanned"
    assert "warning" not in accept(sink)[1]                  # P-1:design is planned


def test_a_grade_outside_1_to_5_is_a_usage_error(sink):
    for grade in ("0", "6", "x"):
        with pytest.raises(SystemExit) as exc:
            accept(sink, "--grade", grade)
        assert exc.value.code == 2
    assert acceptances(sink) == []


@pytest.mark.parametrize("grade", [chr(0x0664), chr(0xFF14), " 4", "+4"],
                         ids=["arabic-indic", "full-width", "space", "sign"])
def test_a_grade_takes_one_ascii_digit(sink, grade):
    with pytest.raises(SystemExit) as exc:
        accept(sink, "--grade", grade)
    assert exc.value.code == 2
    assert acceptances(sink) == []


def test_who_accepts_is_by_then_the_variable_never_the_os_user(sink, monkeypatch, capsys):
    assert accept(sink, by=None)[0] == 2
    assert "os-user" not in capsys.readouterr().err
    monkeypatch.setenv("ALR_PRINCIPAL", "env-reviewer")
    assert accept(sink, by=None)[0] == 0
    assert acceptances(sink)[0]["accepted_by"] == "env-reviewer"


@pytest.mark.parametrize("withdraw", [False, True])
def test_an_accepting_principal_holding_an_angle_bracket_is_refused(sink, capsys, withdraw):
    """``alr accept`` shares ``alr plan``'s principal check, so the same refusal."""
    before = sink.read_bytes()
    extra = ("--withdraw", "--reason", "gaps") if withdraw else ()
    assert accept(sink, *extra, by="<your id>") == (2, "")
    err = capsys.readouterr().err
    assert err.startswith("alr: refused (principal_placeholder): accepted_by: "), err
    assert err.endswith("; nothing changed\n") and sink.read_bytes() == before, err


def test_accepted_by_allows_inner_spaces_and_refuses_surrounding_ones(sink, capsys):
    assert accept(sink, by="Grace Hopper")[0] == 0
    assert acceptances(sink)[0]["accepted_by"] == "Grace Hopper"
    assert accept(sink, "--grade", "2", by="Grace Hopper ")[0] == 2
    assert "leading or trailing whitespace" in capsys.readouterr().err
    assert len(acceptances(sink)) == 1


@pytest.mark.parametrize("task", ["P-1:" + chr(0x202E), "t" + chr(0x1B), "x" * 3000, "a\n"])
def test_a_hostile_task_exits_2_and_writes_nothing(sink, capsys, task):
    assert accept(sink, task=task)[0] == 2
    err = capsys.readouterr().err
    assert err.isascii() and len(err) < 400 and acceptances(sink) == []


def test_hostile_free_text_is_stored_escaped_and_printed_escaped(sink):
    hostile = "ok " + chr(0x202E) + " " + chr(0x1B) + "]0;x" + chr(0x7) + " " + "y" * 900   # under MAX_FREE_TEXT_CHARS
    assert accept(sink, "--reason", hostile, "--evidence", hostile)[0] == 0
    raw = sink.read_text(encoding="utf-8")
    assert raw.isascii()
    (doc,) = acceptances(sink)
    assert doc["reason"] == hostile and doc["evidence"] == hostile


def _race(sink, monkeypatch, first, second):
    inside = threading.Event()
    from alr_emit.viewer import accept_cli
    real = accept_cli.read_plan_documents

    def slow(paths):
        docs = real(paths)
        inside.set()
        time.sleep(0.3)
        return docs
    monkeypatch.setattr(accept_cli, "read_plan_documents", slow)
    results = {}
    a = threading.Thread(target=lambda: results.setdefault("a", first()))
    a.start()
    assert inside.wait(5)
    b = threading.Thread(target=lambda: results.setdefault("b", second()))
    b.start()
    a.join(10)
    b.join(10)
    return results["a"], results["b"]


def test_two_acceptances_racing_for_one_seq_take_seq_1_and_2(sink, monkeypatch):
    a, b = _race(sink, monkeypatch, lambda: accept(sink, "--grade", "3", by="r1"),
                 lambda: accept(sink, "--grade", "4", by="r2"))
    assert (a[0], b[0]) == (0, 0)
    assert [(x["seq"], x["accepted_by"]) for x in acceptances(sink)] == [(1, "r1"), (2, "r2")]


def test_two_identical_acceptances_racing_write_one(sink, monkeypatch):
    a, b = _race(sink, monkeypatch, lambda: accept(sink, "--grade", "4"),
                 lambda: accept(sink, "--grade", "4"))
    assert (a[0], b[0]) == (0, 0) and "already accepted" in b[1]
    assert len(acceptances(sink)) == 1


def test_accept_creates_the_sink_when_none_exists(tmp_path):
    path = tmp_path / "new" / "records.jsonl"
    code, text = accept(path)
    assert code == 0 and "warning: no plan of P-1" in text
    assert len(acceptances(path)) == 1
