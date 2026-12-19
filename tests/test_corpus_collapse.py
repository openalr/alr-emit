"""A repeated ``alr_id`` whose copies are the same record is read as ONE record.

The set is still invalid (SPEC section 2), but copies whose RFC 8785 canonical
forms are equal (``alr_emit.jcs``: key order, number spelling and spacing aside)
are collapsed into one record, and ``alr check`` names the id and every copy's
place as a warning. Two different records under one id are refused as before:
every copy is left out and the id is a problem. Every reader goes through the
corpus, so every figure on a set with exact copies equals the figure on the set
without them.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cli_json_support import SESSION, corpus_file, run
from test_ev import EXAMPLES
from test_viewer import rec, write_jsonl

from alr_emit import jsonl
from alr_emit.dashboard import build_data
from alr_emit.viewer.corpus import build, canonical_form, load

AS_OF = "2026-11-01T00:00:00Z"


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _is_record(line: str) -> bool:
    try:
        doc = json.loads(line)
    except ValueError:
        return False
    return isinstance(doc, dict) and doc.get("alr_schema") == "alr/0.1"


def _reordered(line: str) -> str:
    doc = json.loads(line)
    return json.dumps(dict(reversed(list(doc.items()))), indent=None, separators=(" , ", " : "))


def _respelled(line: str) -> str:
    """The same record with each float written another way (``0.5`` as ``5e-1``)."""
    doc = json.loads(line)
    text = json.dumps(doc)
    if isinstance(doc.get("cost_usd"), float):
        text = text.replace(f'"cost_usd": {json.dumps(doc["cost_usd"])}',
                            f'"cost_usd": {doc["cost_usd"]!r}e0', 1)
    return text


def _base(tmp_path: Path) -> tuple[Path, Path]:
    """One file: the ``--json`` tests' session (with a grade, a damaged line and a
    foreign document) and the earned-value example's plans, acceptances and records."""
    path, book = corpus_file(tmp_path)
    docs = json.loads((EXAMPLES / "replan-withdrawal.json").read_text(encoding="utf-8"))
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        for doc in docs:
            fh.write(json.dumps(doc) + "\n")
    return path, book


def _figures(path: Path, book: Path, out_dir: Path) -> dict:
    """What every reader shows for ``path``: summary, turns, ev, check, report, dashboard."""
    common = ("--price-book", str(book), "--tz", "utc")
    figures = {}
    for by in ("model", "tag", "project", "day"):
        code, text = run("summary", "--by", by, *common, "--json", str(path))
        assert code == 0, text
        figures[f"summary-{by}"] = json.loads(text)
    code, text = run("turns", SESSION, *common, "--json", str(path))
    assert code == 0, text
    figures["turns"] = json.loads(text)
    code, text = run("ev", "--json", "--as-of", AS_OF, str(path))
    assert code == 0, text
    figures["ev"] = json.loads(text)
    code, text = run("check", "--json", str(path))
    check = json.loads(text)
    figures["check-collapsed"] = check.pop("collapsed_repeats")
    figures["check"] = check
    report = out_dir / "report.html"
    code, text = run("report", *common, "--html", str(report), str(path))
    assert code == 0, text
    # the one clock reading in the page is its "generated" time
    page, n = re.subn(r"generated [^<]*?\u00b7", "generated (now) \u00b7",
                      report.read_text(encoding="utf-8"))
    assert n == 1
    figures["report"] = page
    data = build_data([path], price_book=str(book), tz="utc", required_tags=[],
                      as_of=datetime(2026, 11, 1, tzinfo=timezone.utc))
    for key in ("inputs", "generated_at"):
        data["header"].pop(key)
    figures["dashboard"] = data
    return figures


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "no-such-sink.jsonl"))
    return tmp_path


@pytest.mark.parametrize("copy", [lambda line: line, _reordered, _respelled],
                         ids=["byte-identical", "key-order", "number-spelling"])
def test_every_reader_shows_the_copy_free_figures(isolated, copy):
    path, book = _base(isolated)
    before = _lines(path)
    records = [line for line in before if _is_record(line)]
    assert len(records) >= 7
    out_dir = isolated / "out"
    out_dir.mkdir()
    clean = _figures(path, book, out_dir)
    assert clean["check-collapsed"] == [] and clean["check"]["records"] == len(records)

    # Every record line again at the end (the earlier line numbers do not move),
    # and the first record a third time.
    copies = [copy(line) for line in records] + [copy(records[0])]
    path.write_text("\n".join(before + copies) + "\n", encoding="utf-8")
    collapsed = _figures(path, book, out_dir)

    for key in clean:
        if key != "check-collapsed":
            assert collapsed[key] == clean[key], key
    named = collapsed["check-collapsed"]
    assert len(named) == len(records)
    first_id = json.loads(records[0])["alr_id"]
    by_id = {c["alr_id"]: c["places"] for c in named}
    n = len(before)
    first_line = before.index(records[0]) + 1
    assert by_id[first_id] == [f"{path}:{first_line}", f"{path}:{n + 1}",
                               f"{path}:{n + len(records) + 1}"]
    # The text names each as a warning; the exit status is the copy-free one.
    code, text = run("check", str(path))
    clean_code = 1                                   # the base file holds a damaged line
    assert code == clean_code
    assert (f"warning: alr_id {first_id} repeated 3 times as exact copies "
            f"({', '.join(by_id[first_id])}); read as one record") in text
    assert "every copy left out" not in text


def test_a_conflicting_repeat_is_still_refused_everywhere(isolated):
    path, book = _base(isolated)
    before = _lines(path)
    records = [line for line in before if _is_record(line)]
    doc = json.loads(records[0])
    doc["outcome"] = "error" if doc["outcome"] != "error" else "ok"
    path.write_text("\n".join(before + [json.dumps(doc)]) + "\n", encoding="utf-8")
    corpus = load([path])
    assert doc["alr_id"] not in corpus.records and corpus.collapsed == {}
    first_line = before.index(records[0]) + 1
    # Today's refusal, byte for byte.
    assert (f"alr_id {doc['alr_id']}: repeated 2 times ({path}:{first_line}, "
            f"{path}:{len(before) + 1}); every copy left out") in [str(p) for p in corpus.problems]
    code, text = run("check", "--json", str(path))
    check = json.loads(text)
    assert code == 1 and check["collapsed_repeats"] == []
    assert any("every copy left out" in p for p in check["problems"])
    code, text = run("summary", "--by", "model", "--price-book", str(book), "--json", str(path))
    assert code == 0 and any("every copy left out" in p for p in json.loads(text)["problems"])
    data = build_data([path], price_book=str(book), tz="utc", required_tags=[])
    assert any("every copy left out" in p["reason"] for p in data["health"]["problems"])


def _record_line(**kw) -> str:
    return json.dumps(rec(**kw))


@pytest.mark.parametrize("first,second", [
    ('"cost_usd": 1', '"cost_usd": 1.0'),
    ('"cost_usd": 100', '"cost_usd": 1e2'),
    ('"cost_usd": 0.5', '"cost_usd": 5E-1'),
    ('"cost_usd": 0.5', '"cost_usd":0.50'),
])
def test_copies_differing_only_in_number_spelling_collapse(tmp_path, first, second):
    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered")
    line = json.dumps(base).replace('"cost_usd": 0.25', first)
    assert first in line
    path = write_jsonl(tmp_path / "r.jsonl", [line, line.replace(first, second)])
    corpus = load([path])
    assert list(corpus.records) == [base["alr_id"]] and corpus.problems == []
    assert corpus.collapsed == {base["alr_id"]: [f"{path}:1", f"{path}:2"]}


def test_copies_differing_only_in_key_order_and_spacing_collapse(tmp_path):
    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered", tags=["b:1", "a:2"])
    path = write_jsonl(tmp_path / "r.jsonl", [json.dumps(base), _reordered(json.dumps(base))])
    corpus = load([path])
    assert list(corpus.records) == [base["alr_id"]] and corpus.problems == []
    assert corpus.collapsed[base["alr_id"]] == [f"{path}:1", f"{path}:2"]


@pytest.mark.parametrize("change", [
    {"cost_usd": 0.2500001}, {"cost_usd": None}, {"outcome": "error"},
    {"tags": ["a:2", "b:1"]},                # array order is a value
    {"x_extension": 1},                      # one more member
    {"model": "model-a "},
], ids=["cost", "cost-null", "outcome", "tag-order", "extra-member", "text"])
def test_copies_differing_in_any_value_are_refused(tmp_path, change):
    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered", tags=["b:1", "a:2"])
    other = dict(base, **change)
    path = write_jsonl(tmp_path / "r.jsonl", [base, other])
    corpus = load([path])
    assert corpus.records == {} and corpus.collapsed == {}
    assert [str(p) for p in corpus.problems] == [
        f"alr_id {base['alr_id']}: repeated 2 times ({path}:1, {path}:2); every copy left out"]


def test_no_money_tolerance(tmp_path):
    base = rec(request_id="r-1", cost_usd=1.9589796999999995, cost_basis="metered")
    path = write_jsonl(tmp_path / "r.jsonl", [base, dict(base, cost_usd=1.9589797)])
    assert load([path]).records == {}


# -------------------------------------------- lines the strict parse refuses

def _today(path: Path) -> list[tuple[str, str]]:
    """The problems as the line reader alone names them (no repeat involved)."""
    return [(f"{path}:{n}", why) for n, doc, why in jsonl.read_lines(path) if doc is None]


@pytest.mark.parametrize("damage,reason", [
    (lambda line: line.replace('{"alr_id"', '{"outcome": "ok", "alr_id"', 1),
     jsonl.REPEATED_KEY),
    (lambda line: line.replace('"agent-1"', '"agent-1\\ud800"', 1), jsonl.NOT_UNICODE),
], ids=["duplicate-key", "lone-surrogate"])
def test_a_line_the_strict_parse_refuses_is_an_invalid_line_as_before(tmp_path, damage, reason):
    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered")
    line = json.dumps(base)
    bad = damage(line)
    assert bad != line
    path = write_jsonl(tmp_path / "r.jsonl", [line, bad])
    corpus = load([path])
    # The damaged line is named by its fixed reason; the good line is the one record.
    assert [(p.source, p.reason) for p in corpus.problems] == [(f"{path}:2", reason)]
    assert _today(path) == [(f"{path}:2", reason)]
    assert list(corpus.records) == [base["alr_id"]] and corpus.collapsed == {}


def test_a_number_outside_the_ijson_range_is_read_as_before(tmp_path):
    """A record line whose number is outside the I-JSON range (``1e16`` input
    tokens is not refused by the reader) is valid alone, as before; two copies of
    it have no canonical form, so they cannot be proved the same and are refused."""
    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered",
               tokens={"input": 10, "output": 1})
    line = json.dumps(base).replace('"cost_usd": 0.25', '"cost_usd": 1e16')
    alone = write_jsonl(tmp_path / "alone.jsonl", [line])
    assert list(load([alone]).records) == [base["alr_id"]]
    assert canonical_form(json.loads(line), line.encode()) is None
    twice = write_jsonl(tmp_path / "twice.jsonl", [line, line])
    corpus = load([twice])
    assert corpus.records == {} and corpus.collapsed == {}
    assert [str(p) for p in corpus.problems] == [
        f"alr_id {base['alr_id']}: repeated 2 times ({twice}:1, {twice}:2); every copy left out"]


def test_the_range_is_judged_on_the_line_not_on_the_parsed_float(tmp_path):
    """9007199254740991.4 reads as the float 9007199254740991.0, which is in range;
    the literal is not, so the copies are refused, not collapsed."""
    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered")
    line = json.dumps(base).replace('"cost_usd": 0.25', '"cost_usd": 9007199254740991.4')
    path = write_jsonl(tmp_path / "r.jsonl", [line, line])
    assert load([path]).records == {}


def test_documents_built_in_memory_compare_on_their_values():
    a = rec(request_id="r-1", cost_usd=1.0, cost_basis="metered")
    b = json.loads(json.dumps(a).replace('"cost_usd": 1.0', '"cost_usd": 1'))
    corpus = build([("m:1", a), ("m:2", b)])
    assert corpus.collapsed == {a["alr_id"]: ["m:1", "m:2"]} and corpus.problems == []
    corpus = build([("m:1", a), ("m:2", dict(a, cost_usd=2.0))])
    assert corpus.records == {} and corpus.collapsed == {}


def test_grades_corrections_and_tag_events_are_not_collapsed(tmp_path):
    """Only records are judged by alr_id; the other documents are read as before."""
    from alr_emit.amendments import build_grade

    base = rec(request_id="r-1", cost_usd=0.25, cost_basis="metered")
    grade = build_grade(request_id="r-1", grade=4, grader="me", graded_at="2026-10-02T00:00:00Z")
    path = write_jsonl(tmp_path / "r.jsonl", [base, grade, grade])
    corpus = load([path])
    assert len(corpus.grades) == 2 and corpus.collapsed == {}
