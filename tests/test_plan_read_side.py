"""The viewer reads plans and acceptances without counting them (SPEC §9).

They sit in the same files as the records. ``alr summary`` is byte-identical
with and without them (they change no total, no problem count and no count of
documents of another schema), and ``alr check`` validates them and lists
conflicts, gaps and unexplained changes.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from alr_emit import plans
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load

EXAMPLES = Path(__file__).resolve().parent / "fixtures" / "openalr_examples"
PLAN_SCHEMAS = ("alr-plan/0.1", "alr-acceptance/0.1")


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def example_docs(*names):
    docs = []
    for name in names:
        docs += json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
    return docs


def write(path, docs):
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    return path


def interleave(records, extra):
    """The records with the extra documents spread between them."""
    out, extra = [], list(extra)
    for i, record in enumerate(records):
        out.append(record)
        if extra and i % 2 == 0:
            out.append(extra.pop(0))
    return out + extra


def split(docs):
    return ([d for d in docs if d["alr_schema"] not in PLAN_SCHEMAS],
            [d for d in docs if d["alr_schema"] in PLAN_SCHEMAS])


@pytest.fixture
def mixed():
    records, docs = split(example_docs("plan-accepted.json", "replan-withdrawal.json",
                                       "plan-no-human-effort.json"))
    records += example_docs("tag-amendments.json", "graded-lineage.json")
    bad = {"alr_schema": "alr-plan/0.1", "project": "P", "cost_basis": "metered",
           "plan_version": 1, "tasks": []}                         # invalid
    conflicting = dict(docs[0], issued_by="someone-else")          # a conflict with docs[0]
    resend = dict(docs[0])
    return records, docs + [bad, conflicting, resend]


@pytest.mark.parametrize("by", ["day", "model", "harness", "agent", "tag"])
def test_summary_json_is_byte_identical_with_and_without_plans(tmp_path, mixed, by):
    records, extra = mixed
    path = tmp_path / "records.jsonl"
    write(path, records)
    without = run("summary", "--json", "--tz", "utc", "--by", by, path)
    write(path, interleave(records, extra))                  # the same file, plans added
    with_them = run("summary", "--json", "--tz", "utc", "--by", by, path)
    assert with_them == without
    doc = json.loads(with_them[1])
    assert doc["total"]["records"] > 0 and doc["problems"] == []
    assert not set(doc["other_schemas"]) & set(PLAN_SCHEMAS)


def test_the_human_summary_is_identical_too(tmp_path, mixed):
    records, extra = mixed
    path = tmp_path / "records.jsonl"
    write(path, records)
    without = run("summary", "--tz", "utc", "--by", "tag", path)
    write(path, interleave(records, extra))
    assert run("summary", "--tz", "utc", "--by", "tag", path) == without
    assert "another schema" not in without[1]


def test_the_corpus_keeps_plans_apart_from_records(tmp_path, mixed):
    records, extra = mixed
    corpus = load([write(tmp_path / "r.jsonl", interleave(records, extra))])
    alone = load([write(tmp_path / "s.jsonl", records)])
    assert corpus.records == alone.records and corpus.problems == alone.problems == []
    assert dict(corpus.other) == dict(alone.other)
    assert len(corpus.plans) == 7 and len(corpus.acceptances) == 6
    assert [p.reason for p in corpus.plan_problems] == [
        "invalid alr-plan/0.1: missing required field 'issued_at'"]


def test_check_lists_plans_and_exits_0_when_they_are_sound(tmp_path):
    path = write(tmp_path / "r.jsonl", example_docs("plan-accepted.json",
                                                    "replan-withdrawal.json"))
    code, text = run("check", path)
    assert code == 0
    assert "4 plan versions and 6 acceptances (2 projects); they change no total" in text
    assert "problem:" not in text and "warning:" not in text
    assert "another schema" not in text


def test_check_fails_on_an_invalid_plan_or_a_conflict(tmp_path):
    docs = example_docs("plan-accepted.json")
    path = write(tmp_path / "r.jsonl", docs + [dict(docs[0], issued_by="other")])
    code, text = run("check", path)
    assert code == 1
    assert any(l.startswith("problem: plan ACME-2026-14 (api-equivalent) version 1: 2 different "
                            "documents (") and l.endswith("that version is treated as missing")
               for l in text.splitlines())
    accept = next(d for d in docs if d["alr_schema"] == "alr-acceptance/0.1")
    write(path, docs + [dict(accept, grade=2)])
    code, text = run("check", path)
    assert code == 1 and "problem: acceptance of ACME-2026-14:design of ACME-2026-14 seq 1: " \
                          "2 different documents" in text
    write(path, docs + [dict(accept, seq=2, withdrawn=True)])           # grade on a withdrawal
    code, text = run("check", path)
    assert code == 1 and "invalid alr-acceptance/0.1: a withdrawal carries no grade" in text


def test_a_resend_is_no_problem(tmp_path):
    docs = example_docs("plan-accepted.json")
    path = write(tmp_path / "r.jsonl", docs + [d for d in docs
                                              if d["alr_schema"] in PLAN_SCHEMAS])
    code, text = run("check", path)
    assert code == 0 and "problem:" not in text


def test_check_warns_of_a_gap_and_an_unexplained_change_without_failing(tmp_path):
    docs = example_docs("replan-withdrawal.json")
    v1, v2 = [d for d in docs if d["alr_schema"] == "alr-plan/0.1"]
    quiet = json.loads(json.dumps(v2))
    for task in quiet["tasks"]:
        task.pop("change", None)                     # the re-estimate and the new task unexplained
    v4 = dict(v1, plan_version=4, issued_at="2026-10-20T09:00:00Z")
    v4["tasks"] = [dict(t) for t in v1["tasks"]]
    v4["tasks"][0]["change"] = "scope"
    path = write(tmp_path / "r.jsonl", [v1, quiet, v4])
    code, text = run("check", path)
    lines = text.splitlines()
    assert code == 0
    assert "warning: plan ACME-2026-15 (metered): version 3 missing (held: 1, 2, 4)" in lines
    assert ("warning: plan ACME-2026-15 (metered) version 2: unexplained change: task "
            "ACME-2026-15:spec differs from version 1 without a change") in lines
    assert ("warning: plan ACME-2026-15 (metered) version 2: unexplained change: task "
            "ACME-2026-15:migrate differs from version 1 without a change") in lines


def test_check_escapes_what_it_prints(tmp_path):
    hostile = tmp_path / ("bad" + chr(0x202E) + "name.jsonl")
    write(hostile, [{"alr_schema": "alr-plan/0.1", "project": "P" + chr(0x1B) + "[2J"}])
    code, text = run("check", hostile)
    assert code == 1 and chr(0x202E) not in text and chr(0x1B) not in text
    assert "\\u202e" in text


# Gaps are intervals between consecutive held keys, found from the held keys alone:
# a version or seq far from the one before it is judged at once, never enumerated.

BIG_VERSION = 10 ** 12
LONG_NUMBER = 10 ** 4299          # 4300 digits, the longest integer literal the reader takes


def _plan(project, version):
    return {"alr_schema": "alr-plan/0.1", "project": project, "cost_basis": "metered",
            "plan_version": version, "issued_at": "2026-11-01T00:00:00Z", "issued_by": "p",
            "tasks": [{"task": f"{project}:t", "budget_usd": 1}]}


def _acceptance(seq):
    return {"alr_schema": "alr-acceptance/0.1", "project": "E", "task": "E:t", "seq": seq,
            "accepted_at": "2026-11-01T00:00:00Z", "accepted_by": "p", "withdrawn": False}


def _cli(*argv, timeout=5):
    """Run the viewer CLI in a child process; a timeout is a failure, never a hang."""
    import os
    import subprocess
    import sys
    import time
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    start = time.monotonic()
    try:
        proc = subprocess.run([sys.executable, "-B", "-m", "alr_emit.viewer.cli",
                               *[str(a) for a in argv]], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=env, stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail(f"alr {argv[0]} did not finish within {timeout} s")
    return proc.returncode, proc.stdout, time.monotonic() - start


@pytest.fixture
def far_keys(tmp_path):
    return write(tmp_path / "r.jsonl", [
        _plan("E", 1), _plan("E", BIG_VERSION),
        _plan("G", 2), _plan("G", LONG_NUMBER),
        _acceptance(1), _acceptance(LONG_NUMBER)])


def test_check_reports_each_gap_as_one_interval_at_once(far_keys):
    code, text, took = _cli("check", far_keys)
    assert code == 0, text
    assert took < 2, took
    warnings = [line for line in text.splitlines() if line.startswith("warning:")]
    assert warnings == [
        (f"warning: plan E (metered): versions 2 to {BIG_VERSION - 1} missing "
         f"(held: 1, {BIG_VERSION})"),
        (f"warning: plan G (metered): versions 1, 3 to {LONG_NUMBER - 1} missing "
         f"(held: 2, {LONG_NUMBER})")]


def test_plan_show_reports_each_gap_as_one_interval_at_once(far_keys):
    code, text, took = _cli("plan", "show", "--project", "E", "--json", far_keys)
    assert code == 0 and took < 2, (text, took)
    (item,) = json.loads(text)["plans"]
    assert item["versions_held"] == [1, BIG_VERSION]
    assert item["versions_missing"] == [[2, BIG_VERSION - 1]]
    code, text, took = _cli("plan", "show", "--project", "G", far_keys)
    assert code == 0 and took < 2, (text, took)
    assert f"  missing versions: 1, 3 to {LONG_NUMBER - 1}" in text.splitlines()


@pytest.mark.parametrize("argv, refusal", [
    (["plan", "show", "--project", "NONE"], "alr: no plan for NONE in "),
    (["accept", "--withdraw", "--project", "E", "--task", "E:t", "--reason", "r",
      "--by", "qa", "--file"], "alr: E:t is not accepted (it has no acceptance)"),
])
def test_the_module_entry_turns_a_plan_or_accept_refusal_into_its_line(tmp_path, argv,
                                                                       refusal):
    """``python -m alr_emit.viewer.cli`` runs the module once, through the same main()
    as the ``alr`` console script: a Refusal raised in plan_cli or accept_cli is one
    line on stderr and exit 1, never a traceback (it once escaped main(), which caught
    the Refusal of a second copy of the module)."""
    import os
    import subprocess
    import sys
    path = write(tmp_path / "r.jsonl", [])
    proc = subprocess.run([sys.executable, "-B", "-m", "alr_emit.viewer.cli", *argv, str(path)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), check=False)
    assert (proc.returncode, proc.stdout) == (1, ""), proc.stderr
    assert proc.stderr.startswith(refusal) and "Traceback" not in proc.stderr, proc.stderr
    assert len(proc.stderr.splitlines()) == 1, proc.stderr


def test_plan_show_reads_what_the_viewer_reads(tmp_path):
    path = write(tmp_path / "r.jsonl", example_docs("replan-withdrawal.json"))
    code, text = run("plan", "show", "--project", "ACME-2026-15", "--json", path)
    assert code == 0
    (item,) = json.loads(text)["plans"]
    assert item["plan_version"] == 2 and item["budget_usd"] == 21.0
    assert plans.validate_plan(item["plan"]) == (True, "")
