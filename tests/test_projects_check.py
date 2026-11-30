"""``alr projects check``: codes in records against the project list."""

from __future__ import annotations

import io
import json
import uuid

import pytest

from alr_emit.amendments import build_tag
from alr_emit.record import build_record
from alr_emit.viewer import cli

PROJECTS = (
    "project,name,client,cost_center,owner,status,opened,closed\n"
    "ACME-1,Billing rebuild,acme,CC-10,ana,open,2026-01-05,\n"
    "ORPH-1,Never tagged,,,bo,open,2026-02-01,\n"
    "BADS-1,Bad status,,,,archived,,\n"
)


def rec(tags, cost, basis="metered", **kw):
    doc = build_record(
        request_id=str(uuid.uuid4()), agent_id="agent-1", outcome="ok",
        finished_at=kw.pop("finished_at", "2026-10-01T12:00:00Z"),
        emitted_at="2026-10-01T12:00:01Z", cost_usd=cost,
        pricing_source="harness_reported" if cost is not None else "unknown",
        harness="test-cli", model="model-a", tags=tags,
        cost_basis=basis if cost is not None else None, **kw)
    # These tests model record FILES, which an older producer may have written with
    # two values of one reserved key (SPEC 2.3: read, ambiguous for that key);
    # build_record keeps one, so the tags are set on the document as written.
    doc["tags"] = list(tags)
    return doc


def write_records(path, docs):
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    return path


@pytest.fixture
def records(tmp_path):
    return write_records(tmp_path / "records.jsonl", [
        rec(["project:ACME-1"], 1.0),
        rec(["project:ACME-1", "draft"], 1.5),
        rec(["project:ZED-9"], 5.0),
        rec(["project:ZED-9"], 2.0, "api-equivalent"),
        rec(["project:NEW-2"], 0.5),
        rec(["project:NEW-2"], None),
        rec(["project:ACME-1", "project:AMB-X"], 3.0),      # ambiguous: allocated to neither
        rec(["task:no-project"], 9.0),                      # no project: not this command's
    ])


@pytest.fixture
def plist(tmp_path):
    path = tmp_path / "projects.csv"
    path.write_text(PROJECTS, encoding="utf-8")
    return path


def run(*argv, env=None):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def test_the_human_output_lists_the_four_things(records, plist):
    code, text = run("projects", "check", "--projects", str(plist), str(records))
    assert code == 1
    lines = text.splitlines()
    assert lines[0].startswith(f"project list: {plist} (--projects); 3 rows, 4 project codes")
    # (a) missing codes, biggest metered spend first, bases kept in their own columns
    head = lines.index("missing from the project list (3), biggest spend first; "
                       "cost bases are never added:")
    assert lines[head + 1].split() == ["project", "records", "metered", "api-equiv", "unstated"]
    assert lines[head + 3].split() == ["ZED-9", "2", "$5.00", "$2.00", "-"]
    assert lines[head + 4].split() == ["NEW-2", "2", "$0.5000", "-", "?"]
    # AMB-X is only on the ambiguous record and the list lacks it: missing, no spend
    assert lines[head + 5].split() == ["AMB-X", "0", "-", "-", "-"]
    assert lines[head + 6] == ("  AMB-X: ambiguous only (1 record carries it with project: "
                               "value ACME-1); its spend is unallocated")
    # the ambiguous record is its own line and is not assigned to either code
    assert any(l.startswith("ambiguous: 1 record, each carrying 2 project: values")
               for l in lines)
    assert "  ACME-1 / AMB-X  (1 record)" in lines
    # (b) a file row never seen
    assert "in the project list but never seen in records (2):" in lines
    assert "  ORPH-1  Never tagged  (line 3)" in lines
    assert "  BADS-1  Bad status  (line 4)" in lines
    # (c) the file's problem, with file:line
    assert f"  {plist}:4: status 'archived' is not open or closed" in lines
    assert "AMB-X" not in [l.split()[0] for l in lines[head + 3:head + 5]]


def test_spend_per_basis_is_kept_separate_and_ordered(records, plist):
    _code, text = run("projects", "check", "--projects", str(plist), "--json", str(records))
    doc = json.loads(text)
    zed, new, amb = doc["missing"]
    assert (zed["project"], new["project"], amb["project"]) == ("ZED-9", "NEW-2", "AMB-X")
    assert amb["records"] == 0 and amb["reported"] == {} and amb["ambiguous_only"] is True
    assert zed["records"] == 2
    assert zed["reported"]["metered"]["cost_usd"] == 5.0
    assert zed["reported"]["api-equivalent"]["cost_usd"] == 2.0
    assert new["records"] == 2 and new["unknown_cost_records"] == 1
    assert new["reported"]["metered"]["cost_usd"] == 0.5


def test_json_is_versioned_and_complete(records, plist):
    code, text = run("projects", "check", "--projects", str(plist), "--json", str(records))
    doc = json.loads(text)
    assert code == 1 and doc["projects_check_version"] == 1 and doc["ok"] is False
    assert doc["projects_file"] == str(plist) and doc["projects_source"] == "--projects"
    assert doc["project_rows"] == 3 and doc["project_codes_in_records"] == 4
    assert doc["unused"] == [{"project": "ORPH-1", "name": "Never tagged", "line": 3},
                             {"project": "BADS-1", "name": "Bad status", "line": 4}]
    assert doc["ambiguous"]["records"] == 1
    assert doc["ambiguous"]["combinations"] == [{"values": ["ACME-1", "AMB-X"], "records": 1}]
    assert doc["ambiguous"]["reported"]["metered"]["cost_usd"] == 3.0
    assert [(p["line"], p["level"]) for p in doc["problems"]] == [(4, "problem")]
    assert set(doc) == {"projects_check_version", "projects_file", "projects_source",
                        "project_rows", "project_codes_in_records", "missing", "unused",
                        "ambiguous", "problems", "ok"}


def test_missing_codes_are_ordered_basis_by_basis_never_by_a_sum_of_bases(tmp_path):
    # X: metered 1 + api-equivalent 10 (11 if the bases were added); Y: metered 2.
    # The order compares metered first, so Y comes before X.
    recs = write_records(tmp_path / "r.jsonl", [
        rec(["project:X"], 1.0), rec(["project:X"], 10.0, "api-equivalent"),
        rec(["project:Y"], 2.0),
        rec(["project:Z"], 4.0, "api-equivalent"),       # no metered spend: after both
        rec(["project:W"], None),                        # no spend at all: last
    ])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    assert code == 1
    assert [m["project"] for m in json.loads(text)["missing"]] == ["Y", "X", "Z", "W"]
    human = run("projects", "check", "--projects", str(lst), str(recs))[1].splitlines()
    head = human.index("missing from the project list (4), biggest spend first; "
                       "cost bases are never added:")
    assert [line.split()[0] for line in human[head + 3:head + 7]] == ["Y", "X", "Z", "W"]


def test_every_member_of_every_json_item_is_pinned(records, plist):
    _, text = run("projects", "check", "--projects", str(plist), "--json", str(records))
    doc = json.loads(text)
    assert doc["missing"] == [
        {"project": "ZED-9", "records": 2, "unknown_cost_records": 0,
         "ambiguous_only": False, "ambiguous_records": 0,
         "reported": {"metered": {"cost_usd": 5.0, "complete": True, "records": 1},
                      "api-equivalent": {"cost_usd": 2.0, "complete": True, "records": 1}}},
        {"project": "NEW-2", "records": 2, "unknown_cost_records": 1,
         "ambiguous_only": False, "ambiguous_records": 0,
         "reported": {"metered": {"cost_usd": 0.5, "complete": True, "records": 1},
                      "unstated": {"cost_usd": None, "complete": False, "records": 1}}},
        {"project": "AMB-X", "records": 0, "unknown_cost_records": 0,
         "ambiguous_only": True, "ambiguous_records": 1, "reported": {}},
    ]
    assert doc["unused"] == [{"project": "ORPH-1", "name": "Never tagged", "line": 3},
                             {"project": "BADS-1", "name": "Bad status", "line": 4}]
    assert doc["ambiguous"] == {
        "records": 1, "unknown_cost_records": 0,
        "reported": {"metered": {"cost_usd": 3.0, "complete": True, "records": 1}},
        "combinations": [{"values": ["ACME-1", "AMB-X"], "records": 1}],
    }
    assert doc["problems"] == [{"path": str(plist), "line": 4, "level": "problem",
                                "message": "status 'archived' is not open or closed"}]
    # names come from the list only: no item about a record's code carries one
    assert all("name" not in m for m in doc["missing"])
    assert "name" not in doc["ambiguous"]


def test_a_code_only_on_ambiguous_records_and_not_in_the_list_is_missing(tmp_path):
    # B is carried only by an ambiguous record and the list lacks it: missing,
    # marked ambiguous only, its spend unallocated, and the gate fails.
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A", "project:B"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nA,Alpha\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    doc = json.loads(text)
    assert code == 1 and doc["ok"] is False
    assert doc["missing"] == [{"project": "B", "records": 0, "reported": {},
                               "unknown_cost_records": 0, "ambiguous_only": True,
                               "ambiguous_records": 1}]
    assert doc["unused"] == []                  # A is named by the ambiguous record
    assert doc["ambiguous"]["records"] == 1
    assert doc["ambiguous"]["reported"]["metered"]["cost_usd"] == 1.0     # still unallocated
    code, text = run("projects", "check", "--projects", str(lst), str(recs))
    lines = text.splitlines()
    assert code == 1
    head = lines.index("missing from the project list (1), biggest spend first; "
                       "cost bases are never added:")
    assert lines[head + 3].split() == ["B", "0", "-", "-", "-"]
    assert ("  B: ambiguous only (1 record carries it with project: value A); "
            "its spend is unallocated") in lines
    assert "ok: every project code in the records is in the list" not in lines


def test_an_ambiguous_record_whose_codes_are_all_listed_passes(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A", "project:B"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nA,Alpha\nB,Beta\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    doc = json.loads(text)
    assert code == 0 and doc["ok"] is True
    assert doc["missing"] == [] and doc["unused"] == []
    assert doc["ambiguous"]["records"] == 1


def test_a_missing_code_also_on_an_ambiguous_record_counts_those_records(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 2.0),
                                                rec(["project:A", "project:B"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nB,Beta\n", encoding="utf-8")
    doc = json.loads(run("projects", "check", "--projects", str(lst), "--json", str(recs))[1])
    (a,) = doc["missing"]
    assert (a["project"], a["records"], a["ambiguous_only"], a["ambiguous_records"]) == (
        "A", 1, False, 1)
    assert a["reported"]["metered"]["cost_usd"] == 2.0      # the ambiguous record's 1.0 is not added


def test_exit_0_when_everything_matches(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0), rec(["project:B"], 2.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nA,Alpha\nB,Beta\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), str(recs))
    assert code == 0
    assert text.splitlines()[-1] == "ok: every project code in the records is in the list"


def test_a_warning_alone_does_not_fail_the_gate(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name,budget\nA,Alpha,5\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), str(recs))
    assert code == 0 and f"  warning: {lst}:1: ignored unknown column: 'budget'" in text.splitlines()


def test_exit_1_for_missing_codes_alone_and_for_file_problems_alone(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nB,Beta\n", encoding="utf-8")
    assert run("projects", "check", "--projects", str(lst), str(recs))[0] == 1
    lst.write_text("project,name\nA,Alpha\nA,Again\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), str(recs))
    assert code == 1 and f"{lst}:2: duplicate project code 'A'" in text


def test_an_unterminated_quote_fails_the_gate_with_file_and_line(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text('project,name\nA,"Alpha\nB,Beta\n', encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    doc = json.loads(text)
    assert code == 1 and doc["ok"] is False
    assert [(p["line"], p["level"]) for p in doc["problems"]] == [(2, "problem")]
    assert "not readable as CSV" in doc["problems"][0]["message"]
    assert [m["project"] for m in doc["missing"]] == ["A"]


def test_a_duplicated_code_is_reported_once_as_the_duplicate_never_as_missing(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0),
                                                rec(["project:A", "project:D"], 2.0),
                                                rec(["project:B"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nA,Alpha\nA,Again\nD,Delta\nD,Dup\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    doc = json.loads(text)
    assert code == 1
    assert [m["project"] for m in doc["missing"]] == ["B"]       # not A, not D
    assert [(p["line"], "duplicate project code" in p["message"]) for p in doc["problems"]] == [
        (2, True), (3, True), (4, True), (5, True)]
    human = run("projects", "check", "--projects", str(lst), str(recs))[1].splitlines()
    head = human.index("missing from the project list (1), biggest spend first; "
                       "cost bases are never added:")
    assert human[head + 3].split()[0] == "B" and human[head + 4] == ""   # the one row
    assert not any("ambiguous only" in l for l in human)


def test_the_ambiguous_line_states_the_actual_number_of_values(tmp_path):
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nA,Alpha\nB,Beta\nC,Gamma\n", encoding="utf-8")
    three = write_records(tmp_path / "three.jsonl",
                          [rec(["project:A", "project:B", "project:C"], 1.0)])
    lines = run("projects", "check", "--projects", str(lst), str(three))[1].splitlines()
    assert any(l.startswith("ambiguous: 1 record, each carrying 3 project: values, "
                            "allocated to neither") for l in lines)
    assert "  A / B / C  (1 record)" in lines
    mixed = write_records(tmp_path / "mixed.jsonl",
                          [rec(["project:A", "project:B", "project:C"], 1.0),
                           rec(["project:A", "project:B"], 1.0)])
    lines = run("projects", "check", "--projects", str(lst), str(mixed))[1].splitlines()
    assert any(l.startswith("ambiguous: 2 records, each carrying 2 to 3 project: values, "
                            "allocated to neither") for l in lines)
    assert not any("two project: values" in l for l in lines)


def test_the_codes_header_counts_codes_only_ambiguous_records_carry(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0),
                                                rec(["project:A", "project:Q1", "project:Q2"], 4.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nA,Alpha\nQ1,One\n", encoding="utf-8")
    doc = json.loads(run("projects", "check", "--projects", str(lst), "--json", str(recs))[1])
    assert doc["project_codes_in_records"] == 3              # A, and Q1 and Q2 (ambiguous only)
    lines = run("projects", "check", "--projects", str(lst), str(recs))[1].splitlines()
    assert lines[0] == f"project list: {lst} (--projects); 2 rows, 3 project codes in records"


def test_the_ambiguous_only_line_names_the_other_values(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [
        rec(["project:IN", "project:Q1", "project:Q2"], 4.0),
        rec(["project:Q2", "project:Z9"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nIN,In\nZ9,Zed\n", encoding="utf-8")
    lines = run("projects", "check", "--projects", str(lst), str(recs))[1].splitlines()
    assert ("  Q1: ambiguous only (1 record carries it with project: values IN, Q2); "
            "its spend is unallocated") in lines
    assert ("  Q2: ambiguous only (2 records carry it with project: values IN, Q1, Z9); "
            "its spend is unallocated") in lines
    assert not any("another project: value" in line for line in lines)


def test_a_line_break_in_a_cell_is_a_warning_naming_its_lines_and_never_fails(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:P1"], 1.0)])
    lst = tmp_path / "p.csv"
    # two stray quotes that pair up: valid CSV that folds P2 and P3 into P1's name
    lst.write_text('project,name\nP1,"open\nP2,b\nP3,"\n', encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    doc = json.loads(text)
    assert code == 0 and doc["ok"] is True
    (warning,) = doc["problems"]
    assert (warning["line"], warning["level"]) == (2, "warning")
    assert "a cell holds a line break (lines 2 to 4, column 'name')" in warning["message"]
    human = run("projects", "check", "--projects", str(lst), str(recs))[1].splitlines()
    assert any(line.startswith(f"  warning: {lst}:2: a cell holds a line break (lines 2 to 4")
               for line in human)
    assert human[-1] == "ok: every project code in the records is in the list"


def test_effective_tags_after_amendments_decide_the_code(tmp_path):
    first = rec(["project:OLD-1"], 1.0)
    event = build_tag(request_id=first["request_id"], tag="project:ACME-1", tagged_by="ana",
                      tagged_at="2026-10-02T00:00:00Z")
    recs = write_records(tmp_path / "r.jsonl", [first, event])
    lst = tmp_path / "p.csv"
    lst.write_text("project,name\nACME-1,Acme\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    assert code == 0 and json.loads(text)["missing"] == []


def test_no_list_at_all_reports_every_code_missing(tmp_path, monkeypatch):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "empty"))
    monkeypatch.delenv("ALR_PROJECTS", raising=False)
    code, text = run("projects", "check", str(recs))
    assert code == 1
    assert text.startswith("no project list found (looked for "
                           f"{tmp_path / 'empty' / 'alr-projects.csv'})")
    doc = json.loads(run("projects", "check", "--json", str(recs))[1])
    assert doc["projects_file"] is None and doc["projects_source"] is None
    assert [m["project"] for m in doc["missing"]] == ["A"]


def test_discovery_order_option_then_variable_then_default(tmp_path, monkeypatch):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    home = tmp_path / "home"
    home.mkdir()
    (home / "alr-projects.csv").write_text("project\nA\n", encoding="utf-8")
    var = tmp_path / "var.csv"
    var.write_text("project\nB\n", encoding="utf-8")
    opt = tmp_path / "opt.csv"
    opt.write_text("project\nC\n", encoding="utf-8")
    monkeypatch.setenv("ALR_EMIT_HOME", str(home))
    monkeypatch.delenv("ALR_PROJECTS", raising=False)

    def source(*extra):
        return json.loads(run("projects", "check", "--json", *extra, str(recs))[1])["projects_source"]

    assert source() == "default"
    monkeypatch.setenv("ALR_PROJECTS", str(var))
    assert source() == "ALR_PROJECTS"
    assert source("--projects", str(opt)) == "--projects"


def test_a_missing_named_list_exits_2_and_says_so(tmp_path, capsys, monkeypatch):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    code, text = run("projects", "check", "--projects", str(tmp_path / "gone.csv"), str(recs))
    assert (code, text) == (2, "")
    assert "--projects" in capsys.readouterr().err
    monkeypatch.setenv("ALR_PROJECTS", str(tmp_path / "gone.csv"))
    assert run("projects", "check", str(recs))[0] == 2


@pytest.mark.parametrize("value", ["", " ", "\t "])
def test_an_empty_projects_option_is_a_usage_error(tmp_path, capsys, monkeypatch, value):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:A"], 1.0)])
    var = tmp_path / "var.csv"
    var.write_text("project\nA\n", encoding="utf-8")
    monkeypatch.setenv("ALR_PROJECTS", str(var))      # never a silent fall-through to it
    code, text = run("projects", "check", "--projects", value, str(recs))
    assert (code, text) == (2, "")
    assert "--projects" in capsys.readouterr().err


def test_usage_errors_exit_2(records):
    for argv in (["projects"], ["projects", "check", "--nonsense"], ["projects", "list"]):
        with pytest.raises(SystemExit) as exc:
            run(*argv)
        assert exc.value.code == 2


def test_the_command_reads_but_never_writes_the_list_or_the_records(records, plist):
    before = (plist.read_bytes(), records.read_bytes())
    run("projects", "check", "--projects", str(plist), str(records))
    run("projects", "check", "--projects", str(plist), "--json", str(records))
    assert (plist.read_bytes(), records.read_bytes()) == before


# ------------------------------------------------------------ hostile content

HOSTILE = (
    'project,name,owner\n'
    'ORPH-2,"Evil \x1b[2J \u202egnp.exe \u2028 \U000e0041 name","=HYPERLINK(""#a"")"\n'
    'ORPH-3,@SUM(1+1),+cmd\n'
)


def test_human_output_escapes_invisible_characters_and_shows_formulas_as_text(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:ACME-1"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text(HOSTILE + "ACME-1,ok,\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), str(recs))
    assert code == 0
    assert text.isprintable() or all(ch == "\n" or ch.isprintable() for ch in text)
    assert "\x1b" not in text and "\u202e" not in text and "\u2028" not in text
    assert "Evil \\u001b[2J \\u202egnp.exe \\u2028 \\U000e0041 name  (line 2)" in text
    assert "  ORPH-3  @SUM(1+1)  (line 3)" in text          # text, not interpreted, not altered


def test_json_carries_the_characters_as_data(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:ACME-1"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text(HOSTILE + "ACME-1,ok,\n", encoding="utf-8")
    _, text = run("projects", "check", "--projects", str(lst), "--json", str(recs))
    name = json.loads(text)["unused"][0]["name"]
    assert name == "Evil \x1b[2J \u202egnp.exe \u2028 \U000e0041 name"
    assert "\x1b" not in text and "\u202e" not in text      # JSON-escaped on the wire


def test_a_hostile_problem_message_is_escaped_too(tmp_path):
    recs = write_records(tmp_path / "r.jsonl", [rec(["project:ACME-1"], 1.0)])
    lst = tmp_path / "p.csv"
    lst.write_text("project,status\nACME-1,\x1b]0;pwn\x07\n", encoding="utf-8")
    code, text = run("projects", "check", "--projects", str(lst), str(recs))
    assert code == 1 and "\x1b" not in text and "\x07" not in text


def test_no_list_and_no_codes_is_one_clear_line(tmp_path, monkeypatch):
    recs = write_records(tmp_path / "r.jsonl", [rec([], 1.0)])
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "empty-home"))
    code, text = run("projects", "check", str(recs))
    lines = [line for line in text.splitlines() if line]
    assert code == 0
    assert len(lines) == 1 and lines[0].startswith("no project list found (looked for ")
    assert lines[0].endswith("; ok: the records carry no project codes")
    assert "missing" not in text
