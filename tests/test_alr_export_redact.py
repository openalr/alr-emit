"""``alr export --redact``: names become keyed tokens, the lines stay valid and canonical."""

from __future__ import annotations

import json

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

from alr_emit import jcs
from alr_emit.viewer import corpus

KEY = bytes(range(1, 33))
SECRETS = ("MARK-agent", "MARK-session", "MARK-req", "MARK-alr", "MARK-proj", "MARK-task",
           "MARK-person", "MARK-note", "MARK-tag", "MARK-cred", "MARK-conv", "MARK-extra",
           "MARK-reason", "MARK-evidence", "MARK-role", "MARK-source", "MARK-tool")


def hostile(tmp_path):
    """One of every document type, every free-text field holding a marker."""
    rec = record(
        1, project="MARK-proj", task="MARK-task", agent_id="MARK-agent",
        session_id="MARK-session", alr_id="MARK-alr-1", request_id="MARK-req-1",
        conversation_id="MARK-conv", chain_id="MARK-conv-chain", task_class="mark-class",
        tags=["project:MARK-proj", "task:MARK-task", "MARK-tag", "MARK-tag:free"],
        credential={"kind": "api_key", "id": "MARK-cred", "label": "MARK-cred-label"},
        tool_calls=[{"name": "MARK-tool", "path": "/work/MARK-extra/x"}],
        extra_member="MARK-extra", model="gpt/MARK-extra", models=["m-large", "/p/MARK-extra"])
    second = record(2, project="MARK-proj", task="MARK-task", agent_id="MARK-agent",
                    request_id="MARK-req-2", alr_id="MARK-alr-2", supersedes="MARK-alr-1",
                    parent_request_id="MARK-req-1")
    docs = [
        rec, second,
        tag_event(1, 1, "project:MARK-proj", request_id="MARK-req-1", alr_id="MARK-alr-1",
                  tagged_by="MARK-person", reason="MARK-reason"),
        grade(1, 1, request_id="MARK-req-1", grader="MARK-person", comment="MARK-reason"),
        cost_fix(1, 1, request_id="MARK-req-1", alr_id="MARK-alr-1", source="MARK-source",
                 reason="MARK-reason"),
        plan("MARK-proj", plan_version=2, issued_by="MARK-person", reason="MARK-reason",
             tasks=[{"task": "MARK-task", "budget_usd": 12.5, "change": "scope", "planned_start": "2026-03-01",
                     "planned_finish": "2026-03-09",
                     "human_baseline": [{"role": "MARK-role", "hours": 8, "rate_usd": 100}],
                     "baseline_method": "estimate", "baseline_note": "MARK-note"}],
             dropped_tasks=[{"task": "MARK-task-old", "change": "scope"}]),
        acceptance("MARK-proj", "MARK-task", accepted_by="MARK-person", evidence="MARK-evidence",
                   reason="MARK-reason"),
    ]
    return write(tmp_path / "r.jsonl", *(line(d) for d in docs)), docs


@pytest.fixture
def key(tmp_path):
    path = tmp_path / "key.bin"
    path.write_bytes(KEY)
    return path


def export(args, capsys):
    code, out, err = run(["--redact", *args], capsys)
    return code, out, err


def test_no_planted_value_survives_in_any_field(tmp_path, key, capsys):
    f, docs = hostile(tmp_path)
    code, out, err = export(["--redact-key-file", str(key), str(f)], capsys)
    assert code == 0 and "exported 7 lines" in err
    assert "MARK" not in out and "MARK" not in err
    assert "marker" not in out.lower() and "/work/" not in out


MARK = "zqxmark"


def marked(tmp_path):
    """One of every document type with a unique marker in EVERY string field (the three public
    name fields carry a path-like value, which is not a plain public name), and in the NAME
    of an extension member at every level."""
    m = lambda field: f"{MARK}-{field}"   # noqa: E731
    rec = record(
        1, alr_id=m("alr_id"), supersedes=m("supersedes"), request_id=m("request_id"),
        parent_request_id=m("parent_request_id"), agent_id=m("agent_id"),
        session_id=m("session_id"), conversation_id=m("conversation_id"),
        chain_id=m("chain_id"), task_class=m("task_class"),
        tags=[f"project:{m('project')}", f"task:{m('task')}", m("freetag"), f"{m('key')}:v"],
        credential={"kind": "api_key", "id": m("cred_id"), "label": m("cred_label"),
                    m("cred_ext_name"): {m("cred_ext_inner"): m("cred_ext_value")}},
        model="/" + m("model"), models=["/" + m("models")], provider="/" + m("provider"),
        harness="/" + m("harness"), harness_version=m("harness_version"),
        runtime=m("runtime"), billing_basis=m("billing_basis"),
        pricing_version=m("pricing_version"), cost_allocation=m("cost_allocation"),
        turn_index_space=m("turn_index_space"), turn_index=1,
        tokens={"input": 10, "output": 1, m("tokens_key"): m("tokens_value"),
                m("tokens_obj"): {m("tokens_inner"): 1}},
        tool_calls=[{m("tool_key"): m("tool_value"), "n": {m("tool_inner"): 2}}],
        **{m("ext_member"): {m("ext_inner"): [m("ext_value")]}})
    docs = [
        rec,
        tag_event(1, 1, f"project:{m('project')}", tag_id=m("tag_id"),
                  request_id=m("request_id"), alr_id=m("alr_id"), tagged_by=m("tagged_by"),
                  reason=m("tag_reason"), **{m("tag_ext"): m("tag_ext_value")}),
        grade(1, 1, grade_id=m("grade_id"), request_id=m("request_id"), grader=m("grader"),
              comment=m("comment"), **{m("grade_ext"): 1}),
        cost_fix(1, 1, correction_id=m("correction_id"), request_id=m("request_id"),
                 alr_id=m("alr_id"), source=m("source"), reason=m("cost_reason"),
                 **{m("cost_ext"): "x"}),
        plan(m("project"), issued_by=m("issued_by"), reason=m("plan_reason"),
             tasks=[{"task": m("task"), "budget_usd": 12.5,
                     "human_baseline": [{"role": m("role"), "hours": 8, "rate_usd": 100,
                                         m("role_ext"): m("role_ext_value")}],
                     "baseline_method": "estimate", "baseline_note": m("baseline_note"),
                     m("task_ext"): m("task_ext_value")}],
             dropped_tasks=[{"task": m("dropped"), "change": "scope", m("drop_ext"): 1}],
             plan_version=2, **{m("plan_ext"): [m("plan_ext_value")]}),
        acceptance(m("project"), m("task"), accepted_by=m("accepted_by"),
                   evidence=m("evidence"), reason=m("accept_reason"),
                   **{m("accept_ext"): m("accept_ext_value")}),
    ]
    return write(tmp_path / "marked.jsonl", *(line(d) for d in docs)), docs


def test_no_marker_survives_in_any_string_field_or_member_name_of_any_document(
        tmp_path, key, capsys):
    f, docs = marked(tmp_path)
    code, out, err = export(["--redact-key-file", str(key), str(f)], capsys)
    assert code == 0 and "exported 6 lines" in err, err
    assert MARK not in out and MARK not in err
    assert sup.assert_schema_valid(out.splitlines()) == 6


@pytest.mark.parametrize("name", ["billing_basis", "cost_allocation", "pricing_version",
                                  "runtime", "harness_version", "turn_index_space"])
def test_each_named_free_field_becomes_a_token(tmp_path, key, capsys, name):
    f = write(tmp_path / "r.jsonl", line(record(1, **{name: f"{MARK}-acme-contract"})))
    code, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    assert code == 0 and MARK not in out
    assert json.loads(out)[name] != f"{MARK}-acme-contract"


def test_a_string_in_the_token_counts_and_the_name_of_an_extension_member_are_tokens(
        tmp_path, key, capsys):
    f = write(tmp_path / "r.jsonl", line(record(
        1, tokens={"input": 3, "output": 4, "vendor_note": "acme-private"},
        **{"acme-extra-member": "v"})))
    code, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    doc = json.loads(out)
    assert code == 0 and "acme" not in out and "vendor_note" not in out
    assert doc["tokens"]["input"] == 3 and doc["tokens"]["output"] == 4
    assert any(k.startswith("key_") for k in doc) and "acme-extra-member" not in doc


def test_spec_defined_member_names_stay_readable(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    rec, _, tag, _, _, pl, acc = [json.loads(x) for x in out.splitlines()]
    assert "alr_id" in rec and "tokens" in rec and "credential" in rec
    assert set(rec["credential"]) == {"kind", "id", "label"}
    assert "tagged_by" in tag and "human_baseline" in pl["tasks"][0] and "evidence" in acc
    assert "extra_member" not in rec and any(k.startswith("key_") for k in rec)


def test_every_member_the_frozen_schemas_define_has_a_handler():
    """A schema member with no handler would have its NAME tokenized: keep the tables whole."""
    from alr_export_support import SCHEMA_DIR, SCHEMA_FILES

    from alr_emit.viewer import export_redact

    kinds = {"alr/0.1": corpus.RECORD, "alr-grade/0.1": corpus.GRADE, "alr-cost/0.1": corpus.COST,
             "alr-tag/0.1": corpus.TAG, "alr-plan/0.1": corpus.PLAN,
             "alr-acceptance/0.1": corpus.ACCEPTANCE}
    for name, file in SCHEMA_FILES.items():
        props = json.loads((SCHEMA_DIR / file).read_text(encoding="utf-8"))["properties"]
        assert set(props) <= set(export_redact.HANDLERS[kinds[name]]), name


def test_the_turn_index_space_word_is_the_one_the_package_stamps():
    from alr_emit import commands
    from alr_emit.viewer import export_redact

    assert export_redact.TURN_INDEX_SPACES == (commands.INDEX_SPACE,)


def test_enumerated_words_stay_readable_and_an_unknown_one_is_a_token():
    from alr_emit.dashboard.redact import Redactor
    from alr_emit.record import OUTCOMES
    from alr_emit.viewer import export_redact

    red = Redactor(KEY)
    handler = export_redact._RECORD["outcome"]
    assert [handler(red, w) for w in OUTCOMES] == list(OUTCOMES)
    assert handler(red, "acme-outcome") != "acme-outcome"
    assert export_redact._RECORD["turn_index_space"](red, "eager") == "eager"
    assert export_redact._RECORD["turn_index_space"](red, "acme") != "acme"


def test_same_input_and_key_give_the_same_bytes_in_every_run(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    _, a, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    _, b, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    assert a == b and a != ""
    other = tmp_path / "other.bin"
    other.write_bytes(bytes(range(40, 72)))
    _, c, _ = export(["--redact-key-file", str(other), str(f)], capsys)
    assert c != a


def test_without_a_key_file_the_key_is_random_per_run(tmp_path, capsys):
    f, _ = hostile(tmp_path)
    _, a, _ = export([str(f)], capsys)
    _, b, _ = export([str(f)], capsys)
    assert a != b


def test_every_output_line_is_rfc_8785_canonical(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    for text in out.splitlines():
        assert jcs.canonical_text(text) == text


def test_the_same_line_spelled_two_ways_redacts_to_the_same_bytes(tmp_path, key, capsys):
    """The canonical form is what makes two exports merge: copies collapse."""
    doc = record(1, project="MARK-proj")
    a = write(tmp_path / "a.jsonl", line(doc))
    b = write(tmp_path / "b.jsonl", line(doc, spaced=True))
    _, x, _ = export(["--redact-key-file", str(key), str(a)], capsys)
    _, y, _ = export(["--redact-key-file", str(key), str(b)], capsys)
    assert x == y
    merged = write(tmp_path / "m.jsonl", *x.splitlines()[0].encode().split(b"\n"),
                   *y.splitlines()[0].encode().split(b"\n"))
    c = corpus.load([merged])
    assert len(c.records) == 1 and len(c.collapsed) == 1 and c.problems == []


def test_the_output_validates_against_the_frozen_schemas(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    assert sup.assert_schema_valid(out.splitlines()) == 7


def test_the_redacted_file_loads_with_no_problems_and_the_same_figures(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    g = write(tmp_path / "red.jsonl", *[x.encode() for x in out.splitlines()])
    plain, red = corpus.load([f]), corpus.load([g])
    assert red.problems == [] and red.plan_problems == [] and dict(red.other) == {}
    assert len(red.records) == len(plain.records) == 2
    assert (len(red.grades), len(red.corrections), len(red.tag_events), len(red.plans),
            len(red.acceptances)) == (1, 1, 1, 1, 1)
    figures = lambda c: sorted((r["cost_usd"], tuple(sorted(r["tokens"].items())))  # noqa: E731
                               for r in c.records.values())
    assert figures(plain) == figures(red)
    assert sorted(red.ignored_links.values()) == sorted(plain.ignored_links.values())


def test_one_value_gets_one_token_in_every_document(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    rows = [json.loads(x) for x in out.splitlines()]
    rec, second, tag, gr, cost, pl, acc = rows
    assert rec["request_id"] == tag["request_id"] == gr["request_id"] == cost["request_id"] \
        == second["parent_request_id"]
    assert rec["alr_id"] == tag["alr_id"] == cost["alr_id"] == second["supersedes"]
    project = rec["tags"][0].split(":")[1]
    assert project == tag["tag"].split(":")[1] == pl["project"] == acc["project"]
    task = rec["tags"][1].split(":")[1]
    assert task == pl["tasks"][0]["task"] == acc["task"]
    assert tag["tagged_by"] == gr["grader"] == pl["issued_by"] == acc["accepted_by"]
    assert rec["agent_id"] == second["agent_id"]


def test_numbers_dates_and_enumerated_words_are_kept(tmp_path, key, capsys):
    f, docs = hostile(tmp_path)
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    rec, _, _, gr, cost, pl, acc = [json.loads(x) for x in out.splitlines()]
    assert rec["finished_at"] == docs[0]["finished_at"] and rec["tokens"] == docs[0]["tokens"]
    assert rec["cost_usd"] == 0.5 and rec["outcome"] == "ok" and rec["harness"] == "claude-code"
    assert rec["model"].startswith("model_")                       # not a plain public name
    assert rec["models"][0] == "m-large" and rec["models"][1].startswith("model_")
    assert rec["credential"]["kind"] == "api_key"
    assert gr["grade"] == 4 and cost["cost_usd"] == 3.25 and acc["grade"] == 5
    assert pl["tasks"][0]["budget_usd"] == 12.5 and pl["tasks"][0]["planned_start"] == "2026-03-01"
    assert pl["tasks"][0]["human_baseline"][0]["hours"] == 8


def test_the_dashboards_token_rule_is_the_one_used(tmp_path, key, capsys):
    from alr_emit.dashboard.redact import Redactor
    f = write(tmp_path / "r.jsonl", line(record(1, project="MARK-proj")))
    _, out, _ = export(["--redact-key-file", str(key), str(f)], capsys)
    red = Redactor(KEY)
    assert json.loads(out)["tags"][0] == red.tag("project:MARK-proj")
    assert json.loads(out)["agent_id"] == red.token("agent", "agent-1")


def test_redact_composes_with_the_filters(tmp_path, key, capsys):
    f = write(tmp_path / "r.jsonl", line(record(1, project="pa")), line(record(2, project="pb")),
              line(plan("pa")))
    code, out, _ = export(["--redact-key-file", str(key), "--project", "pa", str(f)], capsys)
    assert code == 0 and len(out.splitlines()) == 2 and "pb" not in out


def test_redact_to_a_file_is_private_and_atomic(tmp_path, key, capsys):
    f, _ = hostile(tmp_path)
    target = tmp_path / "red.jsonl"
    code, out, _ = export(["--redact-key-file", str(key), "--out", str(target), str(f)], capsys)
    assert code == 0 and out == "" and "MARK" not in target.read_text()


# ------------------------------------------------------------------ keys

def test_a_short_or_empty_or_missing_key_file_is_refused_and_nothing_is_written(
        tmp_path, capsys):
    f, _ = hostile(tmp_path)
    for name, data in (("short", b"x" * 15), ("empty", b""), ("blank", b"   \n")):
        k = tmp_path / name
        k.write_bytes(data)
        code, out, err = export(["--redact-key-file", str(k), str(f)], capsys)
        assert code == 1 and out == "" and "nothing was written" in err, name
    code, out, err = export(["--redact-key-file", str(tmp_path / "none"), str(f)], capsys)
    assert code == 1 and out == "" and "cannot read" in err


# ------------------------------------------------------------------ the run-time validator

def test_a_field_that_cannot_carry_a_token_and_stay_valid_stops_the_export(
        tmp_path, key, capsys, monkeypatch):
    """The writer checks every redacted line with the package validators. Here the token
    rule is made to produce a tag the schema refuses: nothing is written."""
    from alr_emit.dashboard import redact

    f = write(tmp_path / "r.jsonl", line(record(1)), line(record(2)))
    target = tmp_path / "out.jsonl"
    monkeypatch.setattr(redact.Redactor, "tag", lambda self, tag: "has a space")
    code, out, err = export(["--redact-key-file", str(key), "--out", str(target), str(f)], capsys)
    assert code == 1 and out == "" and not target.exists()
    assert f"{f}:1" in err and "not a valid record" in err and "nothing was written" in err


def test_the_stop_names_the_line_and_never_prints_a_value(tmp_path, key, capsys, monkeypatch):
    from alr_emit.dashboard import redact

    f = write(tmp_path / "r.jsonl", line(record(1, project="MARK-proj")))
    monkeypatch.setattr(redact.Redactor, "tag", lambda self, tag: "a b")   # a tag the schema refuses
    code, out, err = export(["--redact-key-file", str(key), str(f)], capsys)
    assert code == 1 and out == "" and "MARK" not in err


def test_a_line_with_no_canonical_form_stops_the_export(tmp_path, key, capsys):
    big = line(record(1, tokens={"input": 2**60, "output": 1}))
    f = write(tmp_path / "r.jsonl", big)
    code, out, err = export(["--redact-key-file", str(key), str(f)], capsys)
    assert code == 1 and out == "" and "canonical form" in err
    code, out, _ = run([str(f)], capsys)                  # unredacted, the line is written as it is
    assert code == 0 and out.strip().encode() == big
