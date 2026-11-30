"""``alr plan new|revise|show|template``: who, where, idempotency, races (SPEC §9.1)."""

from __future__ import annotations

import io
import json
import os
import threading
import time

import pytest

from alr_emit import plans
from alr_emit.viewer import cli, corpus, plan_cli

V1 = """
{"tasks": [
  {"task": "P-1:design", "budget_usd": "6.0",
   "planned_start": "2026-10-23", "planned_finish": "2026-10-24",
   "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"}],
   "baseline_method": "estimate", "baseline_note": "contractor rate"},
  {"task": "P-1:build", "budget_usd": "1234.5"},
  {"task": "P-1:docs", "budget_usd": "3"}
]}
"""

V2 = """
{"tasks": [
  {"task": "P-1:design", "budget_usd": "6.0",
   "planned_start": "2026-10-23", "planned_finish": "2026-10-24",
   "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": "150"}],
   "baseline_method": "estimate", "baseline_note": "contractor rate"},
  {"task": "P-1:build", "budget_usd": "1300.25", "change": "re_estimate"}
],
 "dropped_tasks": [{"task": "P-1:docs", "change": "scope"}]}
"""

# V1 in TOML: read only where tomllib exists (Python 3.11+).
V1_TOML = """
[[tasks]]
task = "P-1:design"
budget_usd = "6.0"
planned_start = "2026-10-23"
planned_finish = "2026-10-24"
baseline_method = "estimate"
baseline_note = "contractor rate"

[[tasks.human_baseline]]
role = "senior engineer"
hours = 8
rate_usd = "150"

[[tasks]]
task = "P-1:build"
budget_usd = "1234.5"

[[tasks]]
task = "P-1:docs"
budget_usd = "3"
"""

STAMP = "2026-10-22T09:00:00Z"


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)
    monkeypatch.setenv("USER", "os-user")
    monkeypatch.setenv("LOGNAME", "os-user")


@pytest.fixture
def sink(tmp_path):
    return tmp_path / "records.jsonl"


def planfile(tmp_path, text, name="plan.json"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def new(sink, path, *extra, project="P-1", basis="metered", by="owner-1"):
    return run("plan", "new", "--project", project, "--basis", basis, "--from", path,
               "--file", sink, *(("--by", by) if by is not None else ()), *extra)


def revise(sink, path, *extra, project="P-1", basis="metered", by="owner-1",
           reason="build re-estimated; docs moved out"):
    return run("plan", "revise", "--project", project, "--basis", basis, "--from", path,
               "--file", sink, "--by", by, "--reason", reason, *extra)


def lines(sink):
    return sink.read_text(encoding="utf-8").splitlines() if sink.exists() else []


def docs_of(sink):
    """The sink's documents as the product reads them (``corpus.sink_lines``)."""
    out = []
    for _, doc, why in corpus.sink_lines(sink):
        assert why is None, why
        out.append(doc)
    return out


# ------------------------------------------------------------------ new

def test_plan_new_writes_one_valid_line_with_exact_figures(tmp_path, sink):
    code, text = new(sink, planfile(tmp_path, V1), "--reason", "first budget")
    assert code == 0
    assert text == (f"wrote plan P-1 (metered) version 1: 3 tasks, budget $1,243.50 metered, "
                    f"issued by owner-1 at {STAMP}, to {sink}\n")
    (line,) = lines(sink)
    assert line == (
        '{"alr_schema":"alr-plan/0.1","project":"P-1","cost_basis":"metered","plan_version":1,'
        '"issued_at":"2026-10-22T09:00:00Z","issued_by":"owner-1","tasks":['
        '{"task":"P-1:design","budget_usd":6.0,"planned_start":"2026-10-23",'
        '"planned_finish":"2026-10-24","human_baseline":[{"role":"senior engineer","hours":8,'
        '"rate_usd":150}],"baseline_method":"estimate","baseline_note":"contractor rate"},'
        '{"task":"P-1:build","budget_usd":1234.5},{"task":"P-1:docs","budget_usd":3}],'
        '"reason":"first budget"}')
    assert plans.validate_plan(json.loads(line)) == (True, "")


def test_who_is_by_then_the_variable_and_never_the_os_user(tmp_path, sink, monkeypatch, capsys):
    path = planfile(tmp_path, V1)
    code, text = new(sink, path, by=None)
    assert (code, text, lines(sink)) == (2, "", [])
    err = capsys.readouterr().err
    assert "--by NAME or $ALR_PRINCIPAL" in err and "os-user" not in err
    monkeypatch.setenv("ALR_PRINCIPAL", "from-env")
    assert new(sink, path, by=None)[0] == 0
    assert json.loads(lines(sink)[0])["issued_by"] == "from-env"
    assert "os-user" not in sink.read_text(encoding="utf-8")


@pytest.mark.parametrize("who", ["", " ", "owner" + chr(0x202E), "a" + chr(0x1B) + "b"])
def test_an_empty_or_hidden_principal_exits_2(tmp_path, sink, who, capsys):
    code, _ = new(sink, planfile(tmp_path, V1), by=who)
    assert code == 2 and lines(sink) == []
    assert capsys.readouterr().err.isascii()


@pytest.mark.parametrize("who, rule", [
    (" owner", "leading or trailing whitespace"), ("owner ", "leading or trailing whitespace"),
    (chr(9) + "owner", "leading or trailing whitespace"),
    ("owner" + chr(0xA0), "leading or trailing whitespace"),
    (chr(0x3000) + "owner", "leading or trailing whitespace"),
    ("owner" + chr(10), "leading or trailing whitespace"),
    ("own" + chr(0x1B) + "er", "a control, bidi or invisible character"),
    ("own" + chr(9) + "er", "a control, bidi or invisible character"),
    ("own" + chr(0xA0) + "er", "a control, bidi or invisible character"),
    ("own" + chr(0x200B) + "er", "a control, bidi or invisible character"),
])
def test_by_refuses_surrounding_whitespace_and_hidden_characters_by_name(tmp_path, sink, capsys,
                                                                          monkeypatch, who, rule):
    code, _ = new(sink, planfile(tmp_path, V1), by=who)
    err = capsys.readouterr().err
    assert code == 2 and lines(sink) == [] and rule in err and err.isascii(), err
    monkeypatch.setenv("ALR_PRINCIPAL", who)                   # the variable, the same rule
    code, _ = new(sink, planfile(tmp_path, V1), by=None)
    assert code == 2 and lines(sink) == [] and rule in capsys.readouterr().err


@pytest.mark.parametrize("who", ["Ada Lovelace", "q a", "team  lead"])
def test_by_allows_inner_spaces(tmp_path, sink, who):
    assert new(sink, planfile(tmp_path, V1), by=who)[0] == 0
    assert json.loads(lines(sink)[0])["issued_by"] == who


def test_an_empty_variable_is_no_principal(tmp_path, sink, monkeypatch):
    monkeypatch.setenv("ALR_PRINCIPAL", "")
    assert new(sink, planfile(tmp_path, V1), by=None)[0] == 2


PLACEHOLDER_REFUSAL = "alr: refused (principal_placeholder): issued_by: "


@pytest.mark.parametrize("who", ["<your id>", "<NAME>", "owner<", "a > b", "<"])
def test_a_principal_holding_an_angle_bracket_is_refused_and_nothing_changes(
        tmp_path, sink, monkeypatch, capsys, who):
    path = planfile(tmp_path, V1)
    assert new(sink, path)[0] == 0                              # version 1, by owner-1
    before = sink.read_bytes()
    for command in (lambda: new(sink, path, project="P-2", by=who),
                    lambda: revise(sink, planfile(tmp_path, V2, "v2.json"), by=who)):
        code, text = command()
        err = capsys.readouterr().err
        assert (code, text, sink.read_bytes()) == (2, "", before), err
        assert err.startswith(PLACEHOLDER_REFUSAL) and err.endswith("; nothing changed\n"), err
        assert err.isascii(), err
    monkeypatch.setenv("ALR_PRINCIPAL", who)                   # the variable, the same rule
    code, _ = new(sink, path, project="P-2", by=None)
    assert code == 2 and sink.read_bytes() == before
    assert capsys.readouterr().err.startswith(PLACEHOLDER_REFUSAL)


def test_running_new_again_with_the_same_content_writes_nothing(tmp_path, sink, monkeypatch):
    path = planfile(tmp_path, V1)
    assert new(sink, path)[0] == 0
    before = sink.read_bytes()
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T10:00:00Z")   # later, same content
    code, text = new(sink, path)
    assert code == 0 and "already holds this content" in text and "nothing was written" in text
    assert sink.read_bytes() == before


def test_a_different_version_one_is_never_written(tmp_path, sink, capsys):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    before = sink.read_bytes()
    code, _ = new(sink, planfile(tmp_path, V1.replace('"1234.5"', '"1234.6"'), "other.json"))
    assert code == 1 and sink.read_bytes() == before
    assert "use alr plan revise" in capsys.readouterr().err


def test_new_with_version_ones_content_after_a_revision_is_refused(tmp_path, sink, capsys):
    # A no-op is judged against the latest version only: v1's content is not in force.
    path = planfile(tmp_path, V1)
    assert new(sink, path)[0] == 0
    assert revise(sink, planfile(tmp_path, V2, "v2.json"))[0] == 0
    before = sink.read_bytes()
    code, text = new(sink, path)
    err = capsys.readouterr().err
    assert (code, text, sink.read_bytes()) == (1, "", before)
    assert "a plan exists" in err and "versions 1, 2" in err and "use alr plan revise" in err


def test_new_with_version_ones_content_beside_a_later_invalid_version_is_refused(
        tmp_path, sink, capsys):
    path = planfile(tmp_path, V1)
    assert new(sink, path)[0] == 0
    with sink.open("a", encoding="utf-8") as fh:
        fh.write('{"alr_schema":"alr-plan/0.1","project":"P-1","cost_basis":"metered",'
                 '"plan_version":2,"tasks":[]}\n')               # invalid, but it holds v2
    before = sink.read_bytes()
    code, text = new(sink, path)
    assert (code, text, sink.read_bytes()) == (1, "", before)
    assert "a plan exists" in capsys.readouterr().err


def test_an_invalid_document_under_the_key_still_holds_it(tmp_path, sink, capsys):
    sink.write_text('{"alr_schema":"alr-plan/0.1","project":"P-1","cost_basis":"metered",'
                    '"plan_version":1,"tasks":[]}\n', encoding="utf-8")
    before = sink.read_bytes()
    assert new(sink, planfile(tmp_path, V1))[0] == 1
    assert sink.read_bytes() == before


def test_each_basis_is_its_own_plan(tmp_path, sink):
    path = planfile(tmp_path, V1)
    assert new(sink, path, basis="metered")[0] == 0
    assert new(sink, path, basis="api-equivalent")[0] == 0
    assert [json.loads(l)["cost_basis"] for l in lines(sink)] == ["metered", "api-equivalent"]


def one(figure, extra=""):
    return '{"tasks": [{"task": "t", "budget_usd": ' + figure + extra + "}]}"


@pytest.mark.parametrize("text, fragment", [
    (one("0.30000000000000004"), "more than 15 significant digits"),
    (one("1.005"), "more than 2 decimal places"),
    (one("1e3"), "is not a decimal figure"),
    (one("NaN"), "NaN is not a figure"),
    (one('"0.1+0.2"'), "is not a decimal figure"),
    (one('"-5"'), "is negative"),
    (one("-5"), "is negative"),
    (one('"1.005"'), "more than 2 decimal places"),
    (one('"1"', ', "planned_start": "2026-10-24", "planned_finish": "2026-10-23"'),
     "is before planned_start"),
    (one('"1", "budget_usd": "2"'), "is given twice"),
    ('{"tasks": [', "not a JSON plan file"),
])
def test_a_bad_plan_file_is_refused_and_nothing_is_written(tmp_path, sink, capsys, text,
                                                           fragment):
    code, _ = new(sink, planfile(tmp_path, text))
    err = capsys.readouterr().err
    assert code == 1 and lines(sink) == [] and fragment in err and "nothing was written" in err


@pytest.mark.parametrize("project", ["P" + chr(0x202E) + "1", "P\n", "x" * 3000, "a b"])
def test_a_hostile_project_exits_2_with_an_escaped_message(tmp_path, sink, capsys, project):
    code, _ = new(sink, planfile(tmp_path, V1), project=project)
    err = capsys.readouterr().err
    assert code == 2 and lines(sink) == []
    assert err.isascii() and all(c.isprintable() for c in err.rstrip("\n")) and len(err) < 400


def test_a_json_number_budget_is_written_as_its_digits(tmp_path, sink):
    path = planfile(tmp_path, one("1234.5") .replace('"t"', '"P-1:build"'))
    assert new(sink, path)[0] == 0
    assert '"budget_usd":1234.5}' in lines(sink)[0]


def test_toml_on_a_python_without_tomllib_exits_2_naming_json(tmp_path, sink, capsys,
                                                              monkeypatch):
    monkeypatch.setattr(plans, "_tomllib", None)
    code, _ = new(sink, planfile(tmp_path, V1_TOML, "plan.toml"))
    err = capsys.readouterr().err
    assert code == 2 and lines(sink) == []
    assert "needs Python 3.11 or later" in err and "write the plan as JSON" in err
    assert "alr plan template --format json" in err
    code, _ = new(sink, tmp_path / "missing.toml")                # refused before it is read
    assert code == 2 and "needs Python 3.11" in capsys.readouterr().err


def test_toml_is_read_where_tomllib_exists(tmp_path, sink, capsys):
    if plans._tomllib is None:
        assert new(sink, planfile(tmp_path, V1_TOML, "plan.toml"))[0] == 2
        assert "write the plan as JSON" in capsys.readouterr().err
        return
    assert new(sink, planfile(tmp_path, V1_TOML, "plan.toml"))[0] == 0
    toml_line = lines(sink)[0]
    other = tmp_path / "other.jsonl"
    assert new(other, planfile(tmp_path, V1))[0] == 0
    assert lines(other)[0] == toml_line                          # the same document either way
    sink.unlink()
    float_toml = V1_TOML.replace('budget_usd = "1234.5"', "budget_usd = 1234.5")
    assert new(sink, planfile(tmp_path, float_toml, "float.toml"))[0] == 1
    assert "is a TOML float" in capsys.readouterr().err and lines(sink) == []


@pytest.mark.parametrize("name", ["plan.yaml", "plan", "plan.txt"])
def test_a_plan_file_of_another_kind_exits_2(tmp_path, sink, capsys, name):
    assert new(sink, planfile(tmp_path, V1, name))[0] == 2
    assert "ending in .json" in capsys.readouterr().err and lines(sink) == []


def test_a_missing_plan_file_is_refused(tmp_path, sink, capsys):
    assert new(sink, tmp_path / "nope.json")[0] == 1
    assert "cannot read" in capsys.readouterr().err and lines(sink) == []


# ------------------------------------------------------------------ revise

def test_revise_writes_the_next_version_with_dropped_tasks_computed(tmp_path, sink):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    code, text = revise(sink, planfile(tmp_path, V2, "v2.json"))
    assert code == 0 and "version 2: 2 tasks, budget $1,306.25 metered" in text
    v2 = docs_of(sink)[1]
    assert v2["plan_version"] == 2 and v2["reason"] == "build re-estimated; docs moved out"
    assert v2["dropped_tasks"] == [{"task": "P-1:docs", "change": "scope"}]
    assert '"budget_usd":1300.25' in lines(sink)[1]
    assert plans.validate_plan(json.loads(lines(sink)[1])) == (True, "")


def test_revise_again_with_the_same_file_writes_nothing(tmp_path, sink, monkeypatch):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    path = planfile(tmp_path, V2, "v2.json")
    assert revise(sink, path)[0] == 0
    before = sink.read_bytes()
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-23T09:00:00Z")
    code, text = revise(sink, path)
    assert code == 0 and "version 2 already holds this content" in text
    assert sink.read_bytes() == before


def test_revise_back_to_an_earlier_versions_content_writes_the_next_version(tmp_path, sink):
    # A no-op is judged against the latest version only: going back to version 1's
    # content after versions 2 and 3 is a new version, never "already holds".
    def with_note(note):
        return V1.replace('"contractor rate"', json.dumps(note))
    assert new(sink, planfile(tmp_path, with_note("n1")), "--reason", "r")[0] == 0
    assert revise(sink, planfile(tmp_path, with_note("n2"), "n2.json"), reason="r")[0] == 0
    assert revise(sink, planfile(tmp_path, with_note("n3"), "n3.json"), reason="r")[0] == 0
    code, text = revise(sink, planfile(tmp_path, with_note("n1"), "n1.json"), reason="r")
    assert code == 0 and "wrote plan P-1 (metered) version 4" in text, text
    docs = docs_of(sink)
    assert [d["plan_version"] for d in docs] == [1, 2, 3, 4]
    assert plans.same_content(plans.plan_payload(docs[3]), plans.plan_payload(docs[0]))


def test_revise_with_nothing_changed_is_refused(tmp_path, sink, capsys):
    path = planfile(tmp_path, V1)
    assert new(sink, path)[0] == 0
    before = sink.read_bytes()
    assert revise(sink, path)[0] == 1
    assert "nothing changed from version 1" in capsys.readouterr().err
    assert sink.read_bytes() == before


def test_revise_needs_a_plan_and_a_reason(tmp_path, sink, capsys):
    path = planfile(tmp_path, V2)
    assert revise(sink, path)[0] == 1
    assert "use alr plan new" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        run("plan", "revise", "--project", "P-1", "--basis", "metered", "--from", path,
            "--file", sink, "--by", "o")
    assert exc.value.code == 2
    assert new(sink, planfile(tmp_path, V1, "v1.json"))[0] == 0
    assert revise(sink, path, reason="  ")[0] == 2


def test_revise_of_a_version_in_conflict_is_refused(tmp_path, sink, capsys):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    other = json.loads(lines(sink)[0])
    other["issued_by"] = "someone-else"
    with sink.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(other) + "\n")
    before = sink.read_bytes()
    assert revise(sink, planfile(tmp_path, V2, "v2.json"))[0] == 1
    assert "is in conflict" in capsys.readouterr().err
    assert sink.read_bytes() == before


# ------------------------------------------------------------------ races

def _slow_reads(monkeypatch, inside):
    real = plan_cli.read_plan_documents

    def slow(paths):
        docs = real(paths)
        inside.set()
        time.sleep(0.3)               # hold the lock while the other writer waits
        return docs
    monkeypatch.setattr(plan_cli, "read_plan_documents", slow)


def _race(first, second, monkeypatch):
    inside = threading.Event()
    _slow_reads(monkeypatch, inside)
    results = {}
    a = threading.Thread(target=lambda: results.setdefault("a", first()))
    a.start()
    assert inside.wait(5)
    b = threading.Thread(target=lambda: results.setdefault("b", second()))
    b.start()
    a.join(10)
    b.join(10)
    return results["a"], results["b"]


def test_two_plans_racing_for_version_one_write_one(tmp_path, sink, monkeypatch):
    one, two = planfile(tmp_path, V1, "one.json"), planfile(tmp_path, V1.replace('"3"', '"4"'), "two.json")
    a, b = _race(lambda: new(sink, one), lambda: new(sink, two), monkeypatch)
    assert (a[0], b[0]) == (0, 1)
    assert [json.loads(l)["plan_version"] for l in lines(sink)] == [1]


def test_two_identical_plans_racing_write_one_and_the_loser_says_so(tmp_path, sink, monkeypatch):
    path = planfile(tmp_path, V1)
    a, b = _race(lambda: new(sink, path), lambda: new(sink, path), monkeypatch)
    assert (a[0], b[0]) == (0, 0) and "already holds this content" in b[1]
    assert len(lines(sink)) == 1


def test_two_revisions_racing_take_versions_two_and_three(tmp_path, sink, monkeypatch):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    first = planfile(tmp_path, V1.replace(
        '{"task": "P-1:build", "budget_usd": "1234.5"}',
        '{"task": "P-1:build", "budget_usd": "1250", "change": "re_estimate"}'), "a.json")
    second = planfile(tmp_path, V1.replace(
        '{"task": "P-1:docs", "budget_usd": "3"}',
        '{"task": "P-1:docs", "budget_usd": "5", "change": "scope"}'), "b.json")
    a, b = _race(lambda: revise(sink, first, reason="a"),
                 lambda: revise(sink, second, reason="b"), monkeypatch)
    assert (a[0], b[0]) == (0, 1)
    # the loser re-read version 2 under the lock: against it, its file's build line
    # (1234.5 again) differs without a change, so it is refused, never written as 2
    assert [json.loads(l)["plan_version"] for l in lines(sink)] == [1, 2]


# ------------------------------------------------------------------ the sink

def test_a_symlinked_sink_appends_to_its_target_under_the_targets_lock(tmp_path):
    target = tmp_path / "real" / "records.jsonl"
    target.parent.mkdir()
    target.write_text("", encoding="utf-8")
    link = tmp_path / "link.jsonl"
    os.symlink(target, link)
    assert new(link, planfile(tmp_path, V1))[0] == 0
    assert link.is_symlink() and len(lines(target)) == 1
    from alr_emit.sink import JsonlSink
    assert JsonlSink(link).lock_path == JsonlSink(target).lock_path == target.with_name(
        "records.jsonl.lock")


def test_a_sink_line_never_holds_a_line_break(tmp_path):
    from alr_emit.sink import JsonlSink
    path = tmp_path / "s.jsonl"
    for bad in ('{"a":1}\n{"b":2}', '{"a":1}\r'):
        with pytest.raises(ValueError):
            JsonlSink(path).append_line(bad)
    assert not path.exists()


def test_the_default_sink_is_the_records_sink(tmp_path, monkeypatch):
    sink = tmp_path / "env-sink.jsonl"
    monkeypatch.setenv("ALR_EMIT_SINK", str(sink))
    code, _ = run("plan", "new", "--project", "P-1", "--basis", "metered", "--from",
                  planfile(tmp_path, V1), "--by", "owner-1")
    assert code == 0 and len(lines(sink)) == 1


# ------------------------------------------------------------------ show

def test_plan_show_prints_the_latest_version_of_each_basis_never_summed(tmp_path, sink):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    assert revise(sink, planfile(tmp_path, V2, "v2.json"))[0] == 0
    assert new(sink, planfile(tmp_path, V1), basis="api-equivalent")[0] == 0
    code, text = run("plan", "show", "--project", "P-1", sink)
    assert code == 0
    out = text.splitlines()
    assert out[0] == (f"plan P-1 (metered): version 2 (the files hold versions 1, 2), issued "
                      f"{STAMP} by owner-1")
    assert out[1] == "  reason: build re-estimated; docs moved out"
    assert out[4].split() == ["P-1:design", "$6.00", "2026-10-23", "to", "2026-10-24",
                              "$1,200.00", "estimate,", "1", "role", "-"]
    assert out[5].split() == ["P-1:build", "$1,300.25", "-", "not", "stated", "re_estimate"]
    assert "  dropped: P-1:docs (scope)" in out
    assert "  budget: $1,306.25 metered" in out
    assert "  budget: $1,243.50 api-equivalent" in out
    assert out[-1] == "each basis is its own plan; their budgets are never added"
    assert "$2,549.75" not in text                     # metered + api-equivalent


def test_plan_show_json_is_exact_and_per_basis(tmp_path, sink):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    assert new(sink, planfile(tmp_path, V1), basis="api-equivalent")[0] == 0
    code, text = run("plan", "show", "--project", "P-1", "--basis", "metered", "--json", sink)
    assert code == 0
    doc = json.loads(text)
    assert doc["plan_show_version"] == 2 and doc["project"] == "P-1"
    (item,) = doc["plans"]
    assert set(item) == {"cost_basis", "plan_version", "versions_held", "versions_missing",
                         "versions_in_conflict", "budget_usd", "plan"}
    assert (item["cost_basis"], item["plan_version"], item["versions_held"]) == (
        "metered", 1, [1])
    assert '"budget_usd": 1243.5' in text and '"budget_usd": 1234.5' in text
    assert item["plan"] == json.loads(lines(sink)[0])
    both = json.loads(run("plan", "show", "--project", "P-1", "--json", sink)[1])
    assert [p["cost_basis"] for p in both["plans"]] == ["metered", "api-equivalent"]
    assert set(both) == {"plan_show_version", "project", "plans"}        # no sum of bases


def test_plan_show_reports_conflicts_and_gaps(tmp_path, sink):
    assert new(sink, planfile(tmp_path, V1))[0] == 0
    v1 = json.loads(lines(sink)[0])
    other = dict(v1, issued_by="someone-else")
    v3 = dict(v1, plan_version=3, reason="x")
    v3["tasks"] = [dict(t, change="scope") if t["task"] == "P-1:docs" else t
                   for t in v1["tasks"]]
    with sink.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(other) + "\n" + json.dumps(v3) + "\n")
    out = run("plan", "show", "--project", "P-1", sink)[1].splitlines()
    assert out[0].startswith("plan P-1 (metered): version 3 (the files hold versions 1, 3)")
    assert "  missing versions: 2" in out
    (item,) = json.loads(run("plan", "show", "--project", "P-1", "--json", sink)[1])["plans"]
    assert item["versions_missing"] == [[2, 2]]
    assert any(l.startswith("  version 1 is in conflict") for l in out)


def test_plan_show_with_no_plan_is_refused(tmp_path, sink, capsys):
    sink.write_text("", encoding="utf-8")
    assert run("plan", "show", "--project", "P-1", sink)[0] == 1
    assert "no plan for P-1" in capsys.readouterr().err


def test_plan_show_escapes_free_text(tmp_path, sink):
    hostile = "late " + chr(0x202E) + "gnp " + chr(0x1B) + "[2J " + chr(0x2028) + " end"
    assert new(sink, planfile(tmp_path, V1), "--reason", hostile)[0] == 0
    raw = sink.read_text(encoding="utf-8")
    assert raw.isascii() and json.loads(raw)["reason"] == hostile
    text = run("plan", "show", "--project", "P-1", sink)[1]
    assert chr(0x202E) not in text and chr(0x1B) not in text and chr(0x2028) not in text
    assert "late \\u202egnp \\u001b[2J \\u2028 end" in text
    as_json = run("plan", "show", "--project", "P-1", "--json", sink)[1]
    assert as_json.isascii() and json.loads(as_json)["plans"][0]["plan"]["reason"] == hostile


# ------------------------------------------------------------------ template

def test_the_template_prints_both_forms_and_each_is_a_plan_file(tmp_path, sink):
    code, both = run("plan", "template")
    assert code == 0
    assert plan_cli.JSON_TEMPLATE in both and plan_cli.TOML_TEMPLATE in both
    assert both.index(plan_cli.JSON_TEMPLATE) < both.index(plan_cli.TOML_TEMPLATE)
    assert run("plan", "template", "--format", "json") == (0, plan_cli.JSON_TEMPLATE)
    assert run("plan", "template", "--format", "toml") == (0, plan_cli.TOML_TEMPLATE)
    path = planfile(tmp_path, plan_cli.JSON_TEMPLATE)
    assert run("plan", "new", "--project", "PROJECT", "--basis", "metered", "--from", path,
               "--file", sink, "--by", "o")[0] == 0
    doc = json.loads(lines(sink)[0])
    assert [t["task"] for t in doc["tasks"]] == ["PROJECT:design", "PROJECT:orchestration"]
    assert doc["tasks"][1]["human_baseline"] == []


def test_the_two_templates_are_the_same_plan():
    data = plans.read_plan_json(plan_cli.JSON_TEMPLATE)
    if plans._tomllib is None:
        return
    as_toml = plans.read_plan_toml(plan_cli.TOML_TEMPLATE)
    args = dict(project="PROJECT", cost_basis="metered", plan_version=1,  # noqa: C408
                issued_at=STAMP, issued_by="o")
    assert plans.dumps(plans.build_plan(data, **args)) == \
        plans.dumps(plans.build_plan(as_toml, **args))


def test_the_readme_plan_file_is_one_alr_plan_new_takes(tmp_path, sink):
    from pathlib import Path
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Plans and acceptances", 1)[1].split("\n## ", 1)[0]
    block = section.split("```json\n", 1)[1].split("```", 1)[0]
    code, _ = run("plan", "new", "--project", "ACME-2026-14", "--basis", "api-equivalent",
                  "--from", planfile(tmp_path, block), "--file", sink, "--by", "owner-1")
    assert code == 0
    doc = json.loads(lines(sink)[0])
    if plans._tomllib is not None:                  # the TOML block is the same plan
        toml_block = section.split("```toml\n", 1)[1].split("```", 1)[0]
        other = tmp_path / "other.jsonl"
        assert run("plan", "new", "--project", "ACME-2026-14", "--basis", "api-equivalent",
                   "--from", planfile(tmp_path, toml_block, "plan.toml"), "--file", other,
                   "--by", "owner-1")[0] == 0
        assert lines(other) == lines(sink)
    assert [t["task"] for t in doc["tasks"]] == ["ACME-2026-14:design",
                                                 "ACME-2026-14:orchestration"]
    for flag in ("--project", "--basis", "--from", "--by", "--reason", "--json", "--withdraw",
                 "--grade", "--evidence", "--task", "--file", "ALR_PRINCIPAL"):
        assert flag in section, flag
