"""The writers of plans and acceptances read the sink as the viewer does.

``alr plan new|revise`` and ``alr accept`` decide which lines of the sink are
plans and acceptances by the PARSED ``alr_schema``, through the same reader
as the viewer's loader (``viewer.corpus.sink_lines`` and ``plans.schema_of``),
so another producer's line spelled with JSON escapes still holds its key.
"""

from __future__ import annotations

import io
import json
from decimal import Decimal, localcontext

import pytest

from alr_emit import jsonl, plans
from alr_emit.viewer import cli, corpus, plan_cli

STAMP = "2026-11-02T09:00:00Z"
OTHER_PLAN = {"alr_schema": "alr-plan/0.1", "project": "E", "cost_basis": "metered",
              "plan_version": 1, "issued_at": "2026-11-01T00:00:00Z",
              "issued_by": "other-producer", "tasks": [{"task": "E:t", "budget_usd": 1}]}
OTHER_ACCEPTANCE = {"alr_schema": "alr-acceptance/0.1", "project": "E", "task": "E:t", "seq": 1,
                    "accepted_at": "2026-11-01T00:00:00Z", "accepted_by": "other-producer",
                    "withdrawn": False}


def _unicode_escaped(value: str) -> str:
    """``value`` as a JSON string with every character written as a \\u escape."""
    return '"' + "".join("\\" + "u" + format(ord(c), "04x") for c in value) + '"'


def _solidus_escaped(value: str) -> str:
    return json.dumps(value).replace("/", "\\/")


ESCAPES = {"solidus": _solidus_escaped, "unicode": _unicode_escaped}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    from alr_emit.viewer import accept_cli
    monkeypatch.setattr(accept_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


@pytest.fixture(params=sorted(ESCAPES))
def sink(tmp_path, request):
    """A sink holding another producer's plan v1 and acceptance seq 1, schema escaped."""
    escape = ESCAPES[request.param]
    lines = []
    for doc in (OTHER_PLAN, OTHER_ACCEPTANCE):
        schema = doc["alr_schema"]
        line = json.dumps(doc, separators=(",", ":"))
        line = line.replace(json.dumps(schema), escape(schema))
        assert json.dumps(schema) not in line and json.loads(line) == doc
        lines.append(line + "\n")
    path = tmp_path / "records.jsonl"
    path.write_text("".join(lines), encoding="utf-8")
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def planfile(tmp_path, tasks, name="plan.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
    return path


def written(sink):
    return [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]


def check_has_no_problem(sink):
    code, text = run("check", sink)
    assert code == 0 and "problem:" not in text, text
    return text


def test_plan_new_sees_an_escaped_version_one_and_is_refused(tmp_path, sink, capsys):
    before = sink.read_bytes()
    code, _ = run("plan", "new", "--project", "E", "--basis", "metered", "--from",
                  planfile(tmp_path, [{"task": "E:t", "budget_usd": "2"}]), "--by", "qa",
                  "--file", sink)
    assert code == 1 and sink.read_bytes() == before
    assert "use alr plan revise" in capsys.readouterr().err
    check_has_no_problem(sink)


def test_plan_revise_takes_the_version_after_an_escaped_one(tmp_path, sink):
    code, text = run("plan", "revise", "--project", "E", "--basis", "metered", "--from",
                     planfile(tmp_path, [{"task": "E:t", "budget_usd": "2",
                                          "change": "re_estimate"}]),
                     "--by", "qa", "--reason", "re-estimated", "--file", sink)
    assert code == 0 and "version 2" in text, text
    assert [d.get("plan_version") for d in written(sink)] == [1, None, 2]
    check_has_no_problem(sink)


def test_accept_takes_the_seq_after_an_escaped_one(sink):
    code, text = run("accept", "--project", "E", "--task", "E:t", "--grade", "2", "--by", "qa",
                     "--file", sink)
    assert code == 0 and "seq 2" in text, text
    assert [d.get("seq") for d in written(sink)] == [None, 1, 2]
    check_has_no_problem(sink)


def test_an_escaped_acceptance_is_in_force_and_can_be_withdrawn(sink):
    code, text = run("accept", "--withdraw", "--project", "E", "--task", "E:t", "--reason",
                     "rework", "--by", "qa", "--file", sink)
    assert code == 0 and "seq 2" in text, text
    assert written(sink)[-1]["withdrawn"] is True
    check_has_no_problem(sink)


def test_the_writer_and_the_viewer_read_the_same_documents(sink):
    loaded = corpus.load([sink])
    viewer = [(w, d) for w, d in loaded.plans + loaded.acceptances]
    writer = plan_cli.read_plan_documents([sink])
    assert [w for w, _ in writer] == [w for w, _ in viewer] == [f"{sink}:1", f"{sink}:2"]
    assert [plans.schema_of(d) for _, d in writer] == [plans.PLAN_SCHEMA,
                                                       plans.ACCEPTANCE_SCHEMA]


# Every JSON parse in the product outside the one strict reader (alr_emit/jsonl.py)
# and the syslog frame decoder (alr_emit/syslog_frame.py), by file: how many, and
# what each file parses. None of them is a sink line (a line of the record file):
# a sink line is read only through jsonl.parse_line (SINK_LINE_READERS below). A
# parse added anywhere, under any name, fails the inventory until it is classified here.
JSON_PARSES = {
    "alr_emit/adapters/claude_code.py": (4, "Claude Code transcripts and the hook payload"),
    "alr_emit/adapters/grok.py": (1, "a Grok session payload file"),
    "alr_emit/adapters/grok_tui.py": (4, "Grok TUI session files and summary.json"),
    "alr_emit/commands.py": (1, "a session's state.json"),
    "alr_emit/dashboard/site.py": (2, "a dashboard data.js literal"),
    "alr_emit/hookio.py": (1, "a hook's stdin"),
    # Never the reader of a line: a record line jsonl.parse_line already read is parsed
    # again, strictly, only to compare the copies of a repeated alr_id (viewer.corpus).
    "alr_emit/jcs.py": (1, "canonical JSON: a record line's copies compared (RFC 8785)"),
    "alr_emit/jsonedit.py": (1, "one number token of a settings file being edited"),
    "alr_emit/kit.py": (5, "the kit state, settings files, probe answers, direct_url.json"),
    "alr_emit/otel.py": (4, "OTLP request bodies, the otel problem journal and the sink's pid file"),
    "alr_emit/otel_ctl.py": (3, "Claude Code's user and managed settings files and the record "
                                "of the settings alr otel start set"),
    "alr_emit/plans.py": (1, "the plan FILE given to --from (exact: parse_float hook)"),
    "alr_emit/session.py": (1, "a session's state.json"),
    # The one cursor reader (alr syslog send, alr send and alr export --state share it): a
    # file this package wrote with json.dumps, whose dev and ino may exceed 2**53 and so
    # cannot go through the strict reader. Not a sink line.
    "alr_emit/offsets.py": (1, "a send, syslog or export cursor file"),
    "alr_emit/taghook.py": (2, "a session's state.json and transcript lines"),
    "alr_emit/viewer/pricebook.py": (1, "a price book file"),
    "alr_emit/viewer/local_rates.py": (1, "a local rates file"),
}
# The sink-line parses besides jsonl.py: none. purge.py, which deletes lines, reads
# them through jsonl.parse_line like the viewer, and keeps every line it refuses.
SINK_LINE_PARSES: set[str] = set()
# The modules that call jsonl.parse_line itself, by file, and what each reads.
SINK_LINE_READERS = {
    "alr_emit/adapters/hermes.py": "the record file's tail, to resume a session's turn count",
    "alr_emit/purge.py": "the record file's lines an uninstall --purge judges (exact as the viewer)",
    "alr_emit/viewer/cli.py": "the lines alr tail --follow reads as they arrive",
    "alr_emit/viewer/corpus.py": "every sink line the viewer and the plan writers read",
}
_PARSE_NAMES = {"loads", "load", "JSONDecoder", "raw_decode"}


def _parse_line_calls(source: str) -> bool:
    import ast
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "parse_line" and \
                isinstance(node.value, ast.Name) and node.value.id == "jsonl":
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "jsonl" \
                and any(a.name in ("parse_line", "*") for a in node.names):
            return True
    return False


def _json_parses(source: str) -> int:
    import ast
    count = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in _PARSE_NAMES and \
                isinstance(node.value, ast.Name) and node.value.id == "json":
            count += 1
        elif isinstance(node, ast.ImportFrom) and node.module == "json":
            count += sum(a.name in _PARSE_NAMES or a.name == "*" for a in node.names)
        elif isinstance(node, ast.Import):
            count += sum(a.name == "json" and a.asname is not None for a in node.names)
    return count


def test_the_product_holds_no_second_sink_line_parser():
    # corpus.sink_lines (jsonl.parse_line) is the one reader; a lenient json.loads
    # beside it (one that accepts NaN, repeated keys and any depth) would read lines it
    # refuses. The plan module exposes no parser of its own, and no module of the
    # product parses JSON beyond the inventory above.
    from pathlib import Path
    assert not hasattr(plans, "loads")
    root = Path(plans.__file__).resolve().parents[1]
    found = {}
    readers = set()
    for path in sorted((root / "alr_emit").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in ("alr_emit/jsonl.py", "alr_emit/syslog_frame.py"):
            continue
        source = path.read_text(encoding="utf-8")
        count = _json_parses(source)
        if count:
            found[rel] = count
        if _parse_line_calls(source):
            readers.add(rel)
    assert found == {rel: count for rel, (count, _) in JSON_PARSES.items()}
    assert SINK_LINE_PARSES <= set(JSON_PARSES)
    assert readers == set(SINK_LINE_READERS)
    assert "alr_emit/purge.py" not in found and "alr_emit/purge.py" in readers


@pytest.mark.parametrize("source, reads", [
    ("from alr_emit import jsonl\njsonl.parse_line(b'')\n", True),
    ("from alr_emit.jsonl import parse_line\n", True),
    ("from .jsonl import parse_line\n", True),
    ("from alr_emit.jsonl import read_lines\n", False),
])
def test_the_reader_scan_sees_each_form(source, reads):
    assert _parse_line_calls(source) is reads


@pytest.mark.parametrize("source, count", [
    ("import json\njson.loads(x)\n", 1),
    ("import json\nf = json.load\n", 1),
    ("from json import loads as parse\n", 1),
    ("from json import *\n", 1),
    ("import json as j\n", 1),
    ("import json\njson.JSONDecoder().raw_decode(x)\n", 1),
    ("import json\njson.dumps(x)\n", 0),
])
def test_the_parser_scan_sees_each_form(source, count):
    assert _json_parses(source) == count


@pytest.mark.parametrize("doc, schema", [
    ({"alr_schema": "alr-plan/0.1"}, plans.PLAN_SCHEMA),
    ({"alr_schema": "alr-acceptance/0.1"}, plans.ACCEPTANCE_SCHEMA),
    ({"alr_schema": "alr/0.1"}, None),
    ({"alr_schema": ["alr-plan/0.1"]}, None),
    ({"note": "alr-plan/0.1"}, None),
    (["alr-plan/0.1"], None),
])
def test_schema_of_reads_the_parsed_member_only(doc, schema):
    assert plans.schema_of(doc) == schema


# A line the reader cannot read might be a plan or an acceptance: a writer cannot
# prove its key is free, so it refuses, naming the line; nothing is written.

RECORD = b'{"alr_schema":"alr/0.1","note":"a record line"}\n'
UNREADABLE = {
    "not-utf-8": (RECORD + b'{"alr_schema":"alr/0.1","note":"cut \xe2\x80\n', "not valid UTF-8"),
    "not-json": (RECORD + b'{"alr_schema":"alr-plan/0.1","project":"E","cost_ba', "not JSON"),
    "repeated-key": (RECORD + b'{"alr_schema":"alr-plan/0.1","project":"E","project":"F"}\n',
                     "repeats a key within one object"),
    "too-deep": (RECORD + b'{"alr_schema":"alr-plan/0.1","x":' + b"[" * 64 + b"]" * 64 + b"}\n",
                 "nested too deeply"),
}


@pytest.fixture(params=sorted(UNREADABLE))
def damaged(tmp_path, request):
    raw, why = UNREADABLE[request.param]
    path = tmp_path / "records.jsonl"
    path.write_bytes(raw)
    return path, why


@pytest.mark.parametrize("command", ["new", "revise", "accept", "withdraw"])
def test_a_writer_refuses_a_sink_line_it_cannot_read(tmp_path, damaged, command, capsys):
    path, why = damaged
    plan = planfile(tmp_path, [{"task": "E:t", "budget_usd": "2"}])
    argv = {"new": ["plan", "new", "--project", "E", "--basis", "metered", "--from", plan],
            "revise": ["plan", "revise", "--project", "E", "--basis", "metered", "--from", plan,
                       "--reason", "r"],
            "accept": ["accept", "--project", "E", "--task", "E:t"],
            "withdraw": ["accept", "--withdraw", "--project", "E", "--task", "E:t",
                         "--reason", "r"]}[command]
    before = path.read_bytes()
    code, text = run(*argv, "--by", "qa", "--file", path)
    err = capsys.readouterr().err
    assert (code, text, path.read_bytes()) == (1, "", before)
    assert f"{path}:2: {why}" in err and "nothing was written" in err, err
    assert "Traceback" not in err and err.isascii()


# A NaN or Infinity literal is refused while the line is parsed, before its schema is
# known, so a plan or an acceptance line holding one is unreadable too: the writers
# refuse beside it (nothing is written) and the viewer reports it as a problem.

CONSTANTS = ["NaN", "Infinity", "-Infinity"]


def _with_constant(tmp_path, which, constant):
    """A sink: another producer's plan v1 and acceptance seq 1, then a damaged v2 plan
    (its budget is ``constant``) or a damaged acceptance (its seq is ``constant``)."""
    if which == "plan":
        doc = dict(OTHER_PLAN, plan_version=2, tasks=[{"task": "E:t", "budget_usd": 1}])
        damaged = json.dumps(doc, separators=(",", ":")).replace('"budget_usd":1',
                                                                  f'"budget_usd":{constant}')
    else:
        damaged = _spelled(OTHER_ACCEPTANCE, "seq", constant)
    assert constant in damaged
    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps(OTHER_PLAN) + "\n" + json.dumps(OTHER_ACCEPTANCE) + "\n"
                    + damaged + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("which", ["plan", "acceptance"])
@pytest.mark.parametrize("constant", CONSTANTS)
@pytest.mark.parametrize("command", ["revise", "accept"])
def test_a_writer_refuses_beside_a_plan_or_acceptance_line_with_a_non_finite_literal(
        tmp_path, which, constant, command, capsys):
    path = _with_constant(tmp_path, which, constant)
    argv = {"revise": ["plan", "revise", "--project", "E", "--basis", "metered", "--from",
                       planfile(tmp_path, [{"task": "E:t", "budget_usd": "2",
                                            "change": "re_estimate"}]), "--reason", "r"],
            "accept": ["accept", "--project", "E", "--task", "E:t", "--grade", "2"]}[command]
    before = path.read_bytes()
    code, text = run(*argv, "--by", "qa", "--file", path)
    err = capsys.readouterr().err
    assert (code, text, path.read_bytes()) == (1, "", before), err
    assert f"{path}:3: {jsonl.NOT_FINITE}" in err and "nothing was written" in err, err
    assert "Traceback" not in err and err.isascii()


@pytest.mark.parametrize("which", ["plan", "acceptance"])
@pytest.mark.parametrize("constant", CONSTANTS)
def test_the_viewer_reports_a_plan_or_acceptance_line_with_a_non_finite_literal(
        tmp_path, which, constant):
    path = _with_constant(tmp_path, which, constant)
    loaded = corpus.load([path])
    assert [str(p) for p in loaded.problems] == [f"{path}:3: {jsonl.NOT_FINITE}"]
    assert [w for w, _ in loaded.plans + loaded.acceptances] == [f"{path}:1", f"{path}:2"]
    code, text = run("check", path)
    assert code == 1 and f"problem: {path}:3: {jsonl.NOT_FINITE}" in text, text


def test_a_number_too_large_for_a_float_is_judged_after_the_schema(tmp_path, capsys):
    # As corpus.UNREADABLE's comment says: in a plan line 1e999 is a finite Decimal
    # (the plan is read, and is invalid); in a record line it is refused, and a
    # writer, which cannot tell the two refusals apart, refuses beside it.
    plan = _spelled(OTHER_PLAN, "plan_version", "1e999")
    doc, why = corpus.parse_line(plan.encode())
    assert why is None and doc["plan_version"] == Decimal("1e999")
    record = b'{"alr_schema":"alr/0.1","figure":1e999}'
    assert corpus.parse_line(record) == (None, jsonl.NOT_FINITE)
    path = tmp_path / "records.jsonl"
    path.write_bytes(record + b"\n")
    code, text = run("accept", "--project", "E", "--task", "E:t", "--by", "qa", "--file", path)
    err = capsys.readouterr().err
    assert (code, text, path.read_bytes()) == (1, "", record + b"\n")
    assert f"{path}:1: {jsonl.NOT_FINITE}" in err and "nothing was written" in err, err


def test_the_viewer_names_a_line_that_is_not_utf8_and_reads_the_rest(tmp_path):
    path = tmp_path / "records.jsonl"
    path.write_bytes(b"\n" + b'{"note":"cut \xff\n' + json.dumps(OTHER_PLAN).encode() + b"\n")
    loaded = corpus.load([path])
    assert [str(p) for p in loaded.problems] == [f"{path}:2: {corpus.NOT_UTF8}"]
    assert [w for w, _ in loaded.plans] == [f"{path}:3"]
    code, text = run("check", path)
    assert code == 1 and f"problem: {path}:2: not valid UTF-8" in text


def test_plan_show_reads_past_a_line_it_cannot_read(tmp_path):
    path = tmp_path / "records.jsonl"
    path.write_bytes(b'{"note":"cut \xff\n' + json.dumps(OTHER_PLAN).encode() + b"\n")
    code, text = run("plan", "show", "--project", "E", path)
    assert code == 0 and text.startswith("plan E (metered): version 1"), text


def test_a_record_that_mentions_the_plan_schema_in_text_is_not_a_plan(tmp_path):
    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps({"alr_schema": "alr-grade/0.1",
                                "note": '"alr-plan/0.1"'}) + "\n", encoding="utf-8")
    assert plan_cli.read_plan_documents([path]) == []


# One number mode: the viewer and the writers decide a plan or an acceptance line
# (its schema, its validity, its key) from the same exact parse, where every JSON
# number is a Decimal. An integer member (plan_version, seq, grade) is an integer
# when its exact value is integral (1, 1.0 and 1e0 are all 1); any other exact
# value is invalid on both sides, never rounded to the nearest integer.

NOT_INTEGRAL = ["1.00000000000000001", "0.99999999999999999"]
INTEGRAL = ["1.0", "1e0", "1E0"]


def _spelled(doc, member, text):
    """``doc`` as one compact JSON line, with ``member``'s number written as ``text``."""
    line = json.dumps(doc, separators=(",", ":"))
    plain = f'"{member}":{json.dumps(doc[member])}'
    assert line.count(plain) == 1
    return line.replace(plain, f'"{member}":{text}')


def other_producer(tmp_path, text):
    """A sink holding another producer's plan and acceptance, plan_version and seq as ``text``."""
    path = tmp_path / "records.jsonl"
    path.write_text(_spelled(OTHER_PLAN, "plan_version", text) + "\n"
                    + _spelled(OTHER_ACCEPTANCE, "seq", text) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("text", NOT_INTEGRAL)
def test_a_non_integral_version_or_seq_is_invalid_with_no_key_on_both_sides(tmp_path, text):
    path = other_producer(tmp_path, text)
    loaded = corpus.load([path])
    assert (loaded.plans, loaded.acceptances) == ([], [])
    assert [str(p) for p in loaded.plan_problems] == [
        f"{path}:1: invalid alr-plan/0.1: plan_version must be an integer >= 1",
        f"{path}:2: invalid alr-acceptance/0.1: seq must be an integer >= 1"]
    held = plan_cli.Held(plan_cli.read_plan_documents([path]))
    assert [w for w, _, _ in held.invalid] == [f"{path}:1", f"{path}:2"]
    assert (held.plans, held.acceptances) == ({}, {})
    assert plans.plan_key(held.docs[0][1]) is None
    assert plans.acceptance_key(held.docs[1][1]) is None


@pytest.mark.parametrize("text", NOT_INTEGRAL)
def test_plan_new_and_accept_beside_a_non_integral_key_write_no_conflict(tmp_path, text):
    path = other_producer(tmp_path, text)
    code, out = run("plan", "new", "--project", "E", "--basis", "metered", "--from",
                    planfile(tmp_path, [{"task": "E:t", "budget_usd": "2"}]), "--by", "qa",
                    "--file", path)
    assert code == 0 and "version 1" in out, out
    code, out = run("accept", "--project", "E", "--task", "E:t", "--grade", "2", "--by", "qa",
                    "--file", path)
    assert code == 0 and "seq 1" in out, out
    code, out = run("check", path)
    assert "different documents" not in out, out
    problems = [line for line in out.splitlines() if line.startswith("problem:")]
    assert problems == [
        f"problem: {path}:1: invalid alr-plan/0.1: plan_version must be an integer >= 1",
        f"problem: {path}:2: invalid alr-acceptance/0.1: seq must be an integer >= 1"], out
    assert code == 1


@pytest.mark.parametrize("text", INTEGRAL)
def test_an_integral_spelling_of_one_is_key_1_on_both_sides(tmp_path, text, capsys):
    path = other_producer(tmp_path, text)
    loaded = corpus.load([path])
    assert [plans.plan_key(d) for _, d in loaded.plans] == [("E", "metered", 1)]
    assert [plans.acceptance_key(d) for _, d in loaded.acceptances] == [("E", "E:t", 1)]
    held = plan_cli.Held(plan_cli.read_plan_documents([path]))
    assert (list(held.plans), list(held.acceptances)) == ([("E", "metered", 1)], [("E", "E:t", 1)])
    before = path.read_bytes()
    code, _ = run("plan", "new", "--project", "E", "--basis", "metered", "--from",
                  planfile(tmp_path, [{"task": "E:t", "budget_usd": "2"}]), "--by", "qa",
                  "--file", path)
    assert code == 1 and path.read_bytes() == before
    assert "use alr plan revise" in capsys.readouterr().err
    code, out = run("accept", "--project", "E", "--task", "E:t", "--by", "qa", "--file", path)
    assert code == 0 and "seq 2" in out, out
    check_has_no_problem(path)


@pytest.mark.parametrize("text", ["3.00000000000000001", "2.99999999999999999"])
def test_a_non_integral_grade_is_invalid_on_both_sides(tmp_path, text):
    path = tmp_path / "records.jsonl"
    path.write_text(_spelled(dict(OTHER_ACCEPTANCE, grade=3), "grade", text) + "\n",
                    encoding="utf-8")
    loaded = corpus.load([path])
    assert loaded.acceptances == []
    assert [str(p) for p in loaded.plan_problems] == [
        f"{path}:1: invalid alr-acceptance/0.1: grade must be an integer from 1 to 5 or null"]
    held = plan_cli.Held(plan_cli.read_plan_documents([path]))
    assert [w for w, _, _ in held.invalid] == [f"{path}:1"] and held.acceptances == {}


def test_an_integer_too_long_for_the_json_reader_is_no_integer_on_both_sides(tmp_path):
    # The JSON reader refuses an integer literal of more than 4300 digits; the same
    # integer spelled with an exponent is no integer either, and is judged at once.
    assert plans.as_int(Decimal("1e4299")) == 10 ** 4299
    assert plans.as_int(Decimal("1e4300")) is None
    assert plans.as_int(Decimal("-1e999999999999")) is None
    path = other_producer(tmp_path, "1e100000")
    loaded = corpus.load([path])
    assert (loaded.plans, loaded.acceptances) == ([], [])
    assert len(loaded.plan_problems) == 2
    held = plan_cli.Held(plan_cli.read_plan_documents([path]))
    assert [w for w, _, _ in held.invalid] == [f"{path}:1", f"{path}:2"]


def test_the_viewer_reads_a_plan_line_exactly_and_a_record_line_as_before(tmp_path):
    path = tmp_path / "records.jsonl"
    plan = dict(OTHER_PLAN, tasks=[{"task": "E:t", "budget_usd": 0.1}])
    path.write_text(json.dumps(plan) + "\n"
                    + json.dumps({"alr_schema": "x-other/1", "figure": 0.1}) + "\n",
                    encoding="utf-8")
    docs, problems = corpus.read_documents([path])
    assert problems == []
    budget = docs[0][1]["tasks"][0]["budget_usd"]
    assert type(budget) is Decimal and budget == Decimal("0.1")
    assert type(docs[1][1]["figure"]) is float      # records and other documents: unchanged
    assert plan_cli.read_plan_documents([path]) == [docs[0]]


# Figure bounds: a plan line's budget_usd, hours and rate_usd are below 10**15 with at
# most 30 decimal places, or the line is invalid and named; within the bounds every
# budget and baseline sum is exact (never decimal.Overflow, never rounded at 28 digits).

FORTY_FIVE = "999999999999999." + "9" * 30      # the greatest figure: 15 + 30 digits


def _plan_line(budget="1", hours=None, rate=None):
    """Another producer's plan line with these figures written as raw JSON number text."""
    task = {"task": "E:t", "budget_usd": "@budget@"}
    if hours is not None:
        task.update(human_baseline=[{"role": "r", "hours": "@hours@", "rate_usd": "@rate@"}],
                    baseline_method="estimate")
    line = json.dumps(dict(OTHER_PLAN, tasks=[task]), separators=(",", ":"))
    for mark, text in (("budget", budget), ("hours", hours), ("rate", rate)):
        line = line.replace(f'"@{mark}@"', text) if text is not None else line
    return line


@pytest.mark.parametrize("member, text, why", [
    ("budget_usd", "1e999999999", "is 10**15 or more"),
    ("budget_usd", "1e15", "is 10**15 or more"),
    ("budget_usd", "1000000000000000", "is 10**15 or more"),
    ("budget_usd", "0." + "0" * 30 + "1", "has more than 30 decimal places"),
    ("budget_usd", "0e-999999999", "has more than 30 decimal places"),
    ("hours", "1e999999999", "is 10**15 or more"),
    ("rate_usd", "1e-31", "has more than 30 decimal places"),
])
def test_a_figure_beyond_the_bounds_is_invalid_and_named(tmp_path, capsys, member, text, why):
    path = tmp_path / "records.jsonl"
    line = (_plan_line(budget=text) if member == "budget_usd" else
            _plan_line(hours=text, rate="1") if member == "hours" else
            _plan_line(hours="1", rate=text))
    path.write_text(line + "\n", encoding="utf-8")
    where = "budget_usd" if member == "budget_usd" else f"human_baseline {member}"
    named = f"{path}:1: invalid alr-plan/0.1: task E:t: {where} {why}"
    assert [str(p) for p in corpus.load([path]).plan_problems] == [named]
    code, out = run("check", path)
    assert code == 1 and f"problem: {named}" in out.splitlines(), out
    for show in ([], ["--json"]):          # once a decimal.Overflow traceback
        code, out = run("plan", "show", "--project", "E", *show, path)
        assert (code, out) == (1, "")
        assert f"no plan for E in {path}" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["999999999999999", "1E+14", "0." + "0" * 29 + "1",
                                  FORTY_FIVE, "0e999999999"])
def test_a_figure_at_the_bounds_is_valid(text):
    budget = Decimal(text)
    assert plans.figure_out_of_bounds(budget) == ""
    ok, why = plans.validate(json.loads(_plan_line(budget=text), parse_float=Decimal))
    assert ok, why


def test_budgets_and_baselines_at_the_bounds_are_summed_exactly(tmp_path):
    path = tmp_path / "records.jsonl"
    line = _plan_line(budget=FORTY_FIVE, hours=FORTY_FIVE, rate=FORTY_FIVE)
    two = line.replace('"tasks":[', '"tasks":[' + json.dumps(
        {"task": "E:u", "budget_usd": 1}, separators=(",", ":")).replace(
        '"budget_usd":1', '"budget_usd":' + FORTY_FIVE) + ",")
    path.write_text(two + "\n", encoding="utf-8")
    check_has_no_problem(path)
    with localcontext() as wide:
        wide.prec = 200
        square = Decimal(FORTY_FIVE) * Decimal(FORTY_FIVE)       # 90 digits, exact here
    total = Decimal("1999999999999999." + "9" * 29 + "8")          # 46 digits, exact
    code, out = run("plan", "show", "--project", "E", "--json", path)
    assert code == 0, out
    doc = json.loads(out, parse_float=Decimal)
    assert doc["plans"][0]["budget_usd"] == total
    assert plan_cli.budget_total(doc["plans"][0]["plan"]) == total
    product = plan_cli.baseline_value(doc["plans"][0]["plan"]["tasks"][1])
    assert product == square and len(product.as_tuple().digits) == 90
    code, out = run("plan", "show", "--project", "E", path)
    assert code == 0, out
    assert f"  budget: ${total:,f} metered" in out.splitlines(), out
    assert f"${square:,f} estimate, 1 role" in out, out


def test_a_whole_baseline_of_more_than_28_digits_is_shown_in_cents(tmp_path):
    # hours x rate = 999999999999998000000000000001, 30 digits: shown with its cents
    # (once an InvalidOperation traceback: quantize in the 28-digit default context).
    path = tmp_path / "records.jsonl"
    path.write_text(_plan_line(hours="999999999999999", rate="999999999999999") + "\n",
                    encoding="utf-8")
    code, out = run("plan", "show", "--project", "E", path)
    assert code == 0, out
    assert "$999,999,999,999,998,000,000,000,000,001.00 estimate, 1 role" in out, out


def test_the_writer_refuses_a_figure_with_more_than_30_places():
    assert plans.money("0." + "0" * 29 + "1", "hours") == Decimal("1e-30")
    with pytest.raises(plans.PlanError, match="more than 30 decimal places"):
        plans.money("0." + "0" * 30 + "1", "hours")


# The next version or seq follows the greatest one held. Beside a foreign key below 1,
# or one whose successor the reader could not read back as an integer (4300 nines),
# a writer refuses and names the line: never a traceback, never an unnamed refusal.

NINES = int("9" * plans.MAX_INT_DIGITS)


def _foreign(tmp_path, version=None, seq=None):
    path = tmp_path / "records.jsonl"
    lines = []
    if version is not None:
        lines.append(json.dumps(dict(OTHER_PLAN, plan_version=version)))
    if seq is not None:
        lines.append(json.dumps(dict(OTHER_ACCEPTANCE, seq=seq)))
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def _revise(tmp_path, path):
    return run("plan", "revise", "--project", "E", "--basis", "metered", "--from",
               planfile(tmp_path, [{"task": "E:t", "budget_usd": "2", "change": "re_estimate"}]),
               "--reason", "r",
               "--by", "qa", "--file", path)


def _accept(path):
    return run("accept", "--project", "E", "--task", "E:t", "--by", "qa", "--file", path)


@pytest.mark.parametrize("command", ["accept", "revise"])
def test_beside_4300_nines_a_writer_names_the_line_and_writes_nothing(tmp_path, capsys,
                                                                      command):
    path = (_foreign(tmp_path, seq=NINES) if command == "accept"
            else _foreign(tmp_path, version=NINES))
    before = path.read_bytes()
    code, out = _accept(path) if command == "accept" else _revise(tmp_path, path)
    err = capsys.readouterr().err
    noun = "seq" if command == "accept" else "version"
    assert (code, out, path.read_bytes()) == (1, "", before)
    assert (f"alr: {path}:1 holds a {noun} of 4300 nines, the greatest a reader reads back "
            f"as an integer, so the next {noun} cannot be chosen; nothing was written") in err
    assert "Traceback" not in err


@pytest.mark.parametrize("command", ["accept", "revise"])
@pytest.mark.parametrize("number", [-1, 0, -(10 ** 4299)],
                         ids=["minus-one", "zero", "minus-4300-digits"])
def test_beside_a_foreign_key_below_1_a_writer_names_the_line(tmp_path, capsys, command,
                                                              number):
    path = (_foreign(tmp_path, seq=number) if command == "accept"
            else _foreign(tmp_path, version=number))
    before = path.read_bytes()
    code, out = _accept(path) if command == "accept" else _revise(tmp_path, path)
    err = capsys.readouterr().err
    noun = "seq" if command == "accept" else "version"
    assert (code, out, path.read_bytes()) == (1, "", before)
    assert f"alr: {path}:1 holds {noun} {plans.short(number)}, which is below 1 (alr check " \
           f"lists it), so the next {noun} cannot be chosen; nothing was written" in err, err


def test_below_the_greatest_number_the_next_one_is_taken(tmp_path):
    path = _foreign(tmp_path, version=NINES - 1, seq=NINES - 1)
    code, out = _accept(path)
    assert code == 0 and f"seq {NINES}" in out
    code, out = _revise(tmp_path, path)
    assert code == 0 and f"version {NINES}" in out
    assert [plans.as_int(d.get("seq", d.get("plan_version"))) for d in written(path)][-2:] \
        == [NINES, NINES]
    path = _foreign(tmp_path, seq=-1)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(OTHER_ACCEPTANCE, seq=2)) + "\n")
    code, out = _accept(path)
    assert code == 0 and "seq 3" in out, out
