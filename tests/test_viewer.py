"""The ``alr`` viewer: loading, resolution, summary, turns, tail, report, grade."""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import random
import sys
import uuid
from pathlib import Path

import pytest

from alr_emit.amendments import build_cost_correction, build_grade
from alr_emit.record import build_record
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import build, load
from alr_emit.viewer.html_report import build_report
from alr_emit.viewer.pricebook import PriceBookError, load_price_book
from alr_emit.viewer.summary import summarize

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
# ALR_SPEC_ROOT points at a spec checkout kept elsewhere than beside the package
SPEC_ROOT = Path(os.environ.get("ALR_SPEC_ROOT") or PACKAGE_ROOT.parent / "openalr")
SPEC_TOTALS = SPEC_ROOT / "tools" / "totals.py"
SPEC_FIXTURES = SPEC_ROOT / "tests" / "fixtures"
SPEC_EXAMPLES = SPEC_ROOT / "examples"

def _entry(model, i, o, cr, cw, tier=None):
    return {"vendor": "test", "model": model, "input": i, "output": o, "cache_read": cr,
            "cache_write": cw, "higher_tier_above_prompt_tokens": tier,
            "source_url": "https://example.invalid/prices", "accessed": "2026-10-01",
            "verified_by": "maintainer"}


BOOK = {
    "alr_schema": "alr-prices/0.1",
    "as_of": "2026-10-01",
    "currency": "USD",
    "unit": "per_million_tokens",
    "published_at": "2026-10-01T00:00:00Z",
    "entries": [
        _entry("model-a", 1.0, 10.0, 0.1, 2.0),
        _entry("model-b", 1.0, 10.0, None, None),
        _entry("model-tier", 1.0, 1.0, 1.0, 1.0, tier=200000),
    ],
}


# rc-0.1a fields the record builder may not take yet; set on the dict
LATE_FIELDS = ("turn_index", "parent_request_id", "parent_inclusion")


def rec(**kw):
    """A valid record with test defaults."""
    late = {k: kw.pop(k) for k in LATE_FIELDS if k in kw}
    defaults = dict(
        request_id=kw.pop("request_id", str(uuid.uuid4())),
        agent_id="agent-1",
        outcome="ok",
        finished_at="2026-10-01T12:00:00Z",
        emitted_at="2026-10-01T12:00:01Z",
        cost_usd=None,
        pricing_source="unknown",
        harness="test-cli",
        model="model-a",
    )
    defaults.update(kw)
    if defaults["cost_usd"] is not None and defaults["pricing_source"] == "unknown":
        defaults["pricing_source"] = "harness_reported"
    record = build_record(**defaults)
    record.update(late)
    return record


def write_jsonl(path: Path, docs) -> Path:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for doc in docs:
            fh.write((doc if isinstance(doc, str) else json.dumps(doc)) + "\n")
    return path


def corpus_of(*docs):
    return build([(f"mem:{i}", d) for i, d in enumerate(docs, start=1)])


@pytest.fixture
def book_file(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps(BOOK), encoding="utf-8")
    return path


@pytest.fixture
def book(book_file):
    return load_price_book(book_file)


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


# --------------------------------------------------------------------------
# conformance: the spec's reference consumer is the oracle
# --------------------------------------------------------------------------

def _oracle():
    if not SPEC_TOTALS.exists():
        pytest.skip("spec tree not beside the package")
    spec = importlib.util.spec_from_file_location("openalr_totals_oracle", SPEC_TOTALS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def _viewer_totals(corpus):
    """Per request and basis, the sum of the viewer's bookings (and completeness)."""
    out: dict = {}
    for alr_id, bookings in corpus.bookings.items():
        rid = corpus.records[alr_id]["request_id"]
        for b in bookings:
            cost, complete = out.setdefault(rid, {}).get(b.basis, (0.0, True))
            if b.cost_usd is None:
                complete = False
            else:
                cost += b.cost_usd
            out[rid][b.basis] = (cost, complete)
    return out


def assert_conforms(records, corrections, tag_events=()):
    oracle = _oracle()
    expected = oracle.effective_costs(records, corrections)
    corpus = corpus_of(*records, *corrections, *tag_events)
    assert not corpus.problems, corpus.problems
    assert corpus.current == expected.current
    got = _viewer_totals(corpus)
    want = {rid: {basis: (t.cost_usd, t.complete) for basis, t in per.items()}
            for rid, per in expected.by_request.items()}
    assert set(got) == set(want)
    for rid in want:
        assert set(got[rid]) == set(want[rid]), rid
        for basis, (cost, complete) in want[rid].items():
            assert got[rid][basis][0] == pytest.approx(cost), (rid, basis)
            assert got[rid][basis][1] == complete, (rid, basis)
    assert corpus.ambiguous_corrections == expected.ambiguous
    assert corpus.ignored_corrections == expected.ignored_corrections
    assert corpus.ignored_links == expected.ignored_links
    if hasattr(expected, "tokens"):  # an rc-0.1a spec tree: parent inclusion and tags
        got_tokens: dict = {}
        for alr_id in corpus.current:
            record = corpus.records[alr_id]
            if not corpus.counts_tokens(record):
                continue
            bucket = got_tokens.setdefault(record["request_id"],
                                           {k: 0 for k in oracle.TOKEN_KEYS})
            for key, value in (record.get("tokens") or {}).items():
                bucket[key] += value
        assert got_tokens == expected.tokens
        tagging = oracle.effective_tags(records, tag_events)
        assert {a: set(corpus.tags[a]) for a in corpus.current} == {
            a: tagging.tags[a] for a in corpus.current}
        assert {e["tag_id"]: r for e, r in corpus.unmatched_tags} == tagging.unmatched


def _jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_conforms_on_spec_fixtures():
    if not SPEC_FIXTURES.exists():
        pytest.skip("spec tree not beside the package")
    docs = _jsonl(SPEC_FIXTURES / "alr_records.jsonl") + _jsonl(SPEC_FIXTURES / "cost_corrections.jsonl")
    records = [d for d in docs if d.get("alr_schema") == "alr/0.1"]
    corrections = [d for d in docs if d.get("alr_schema") == "alr-cost/0.1"]
    assert records and corrections
    assert_conforms(records, corrections)


def test_conforms_on_spec_examples():
    if not SPEC_EXAMPLES.exists():
        pytest.skip("spec tree not beside the package")
    for path in sorted(SPEC_EXAMPLES.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        docs = data if isinstance(data, list) else [data]
        records = [d for d in docs if d.get("alr_schema") == "alr/0.1"]
        corrections = [d for d in docs if d.get("alr_schema") == "alr-cost/0.1"]
        tag_events = [d for d in docs if d.get("alr_schema") == "alr-tag/0.1"]
        assert_conforms(records, corrections, tag_events)


@pytest.mark.parametrize("seed", range(40))
def test_conforms_on_random_record_sets(seed):
    """Chains, forks, cycles, cross-request links and every correction shape."""
    rnd = random.Random(seed)
    rc01a = hasattr(_oracle(), "effective_tags")   # parent links and tags in the spec tree
    records, corrections, tag_events = [], [], []
    requests = [f"req-{i}" for i in range(rnd.randint(1, 4))]
    for _ in range(rnd.randint(1, 12)):
        rid = rnd.choice(requests)
        alr_id = f"a{len(records):02d}"
        supersedes = None
        if records and rnd.random() < 0.5:
            supersedes = rnd.choice([r["alr_id"] for r in records] + ["unseen-1", alr_id])
        if supersedes == alr_id:
            supersedes = None
        cost = rnd.choice([None, 0.5, 1.25, 3.0])
        late = {}
        if rc01a and rnd.random() < 0.4:
            late["parent_request_id"] = rnd.choice(requests)
            late["parent_inclusion"] = rnd.choice(
                [None, "separate", "cost_in_parent", "included_in_parent"])
        elif rc01a and rnd.random() < 0.1:
            late["parent_inclusion"] = "included_in_parent"   # ignored without a link
        late = {k: v for k, v in late.items() if v is not None}
        records.append(rec(**late,
            request_id=rid, alr_id=alr_id, supersedes=supersedes,
            agent_id=rnd.choice(["agent-1", "agent-1", "agent-2"]),
            emitted_at=f"2026-10-01T12:{rnd.randint(0, 59):02d}:00Z",
            tokens={"input": rnd.randint(0, 99), "output": rnd.randint(0, 9)},
            tags=rnd.choice([None, ["a"], ["a", "b"]]),
            cost_usd=cost,
            cost_basis=rnd.choice([None, "metered", "api-equivalent"]),
        ))
    for i in range(rnd.randint(0, 5)):
        target = rnd.choice(records)
        corrections.append(build_cost_correction(
            request_id=rnd.choice([target["request_id"], target["request_id"], "req-x"]),
            cost_usd=rnd.choice([0.1, 2.0, 7.5]),
            reason="test",
            correction_id=f"c{i}",
            occurred_at=f"2026-10-01T12:{rnd.randint(0, 59):02d}:30Z",
            alr_id=rnd.choice([None, target["alr_id"]]),
            cost_basis=rnd.choice([None, "metered", "api-equivalent"]),
        ))
    for i in range(rnd.randint(0, 6) if rc01a else 0):
        target = rnd.choice(records)
        tag_events.append(tag_event(
            rnd.choice([target["request_id"], target["request_id"], "req-unseen"]),
            rnd.choice(["a", "b", "c"]), rnd.choice(["add", "remove"]),
            f"2026-10-0{rnd.randint(1, 3)}T00:00:00Z", tag_id=f"t{rnd.randint(0, 3)}{i}",
            alr_id=rnd.choice([None, target["alr_id"], "unseen-alr"])))
    assert_conforms(records, corrections, tag_events)


# --------------------------------------------------------------------------
# loading never drops a line silently
# --------------------------------------------------------------------------

def test_problems_are_named(tmp_path):
    good = rec()
    dup = rec()
    bad = dict(rec(), finished_at="yesterday")
    path = write_jsonl(tmp_path / "r.jsonl", [
        good, "{not json", "[1, 2]", {"hello": 1}, bad, dup, dict(dup, outcome="error"),
        {"alr_schema": "something-else/9"},
    ])
    corpus = load([path])
    reasons = [str(p) for p in corpus.problems]
    assert any(":2: not JSON" in r for r in reasons)
    assert any(":3: not a JSON object" in r for r in reasons)
    assert any(":4: no alr_schema" in r for r in reasons)
    assert any(":5: invalid alr/0.1" in r for r in reasons)
    assert any(dup["alr_id"] in r and "repeated 2 times" in r for r in reasons)
    assert set(corpus.records) == {good["alr_id"]}
    assert corpus.other == {"something-else/9": 1}
    code, out = run("check", str(path))
    assert code == 1 and "problem:" in out


def test_a_line_that_is_not_utf8_is_counted_once_and_the_rest_is_read(tmp_path):
    before, after = rec(), rec()
    path = tmp_path / "r.jsonl"
    path.write_bytes(json.dumps(before).encode() + b"\n"
                     + b'{"alr_schema":"alr/0.1","note":"cut \xe2\x80\n'
                     + json.dumps(after).encode() + b"\n")
    corpus = load([path])
    assert [str(p) for p in corpus.problems] == [f"{path}:2: not valid UTF-8"]
    assert set(corpus.records) == {before["alr_id"], after["alr_id"]}
    code, out = run("check", str(path))
    assert code == 1 and f"problem: {path}:2: not valid UTF-8" in out, out


def test_missing_default_file_refuses(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    code, _ = run("summary")
    assert code == 1
    assert "no records yet" in capsys.readouterr().err


def test_directory_reads_its_jsonl_files(tmp_path):
    write_jsonl(tmp_path / "a.jsonl", [rec()])
    write_jsonl(tmp_path / "b.jsonl", [rec()])
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert len(load([tmp_path]).records) == 2


# --------------------------------------------------------------------------
# summary
# --------------------------------------------------------------------------

def test_superseded_records_are_not_counted(book):
    first = rec(request_id="r1", cost_usd=1.0, tokens={"input": 100})
    second = rec(request_id="r1", cost_usd=2.0, tokens={"input": 300}, supersedes=first["alr_id"],
                 emitted_at="2026-10-01T12:05:00Z")
    s = summarize(corpus_of(first, second), "day", book, tz="utc")
    assert s.total.records == 1
    assert s.total.tokens["input"] == 300
    assert s.total.reported[None].cost_usd == 2.0


def test_bases_are_never_added(book):
    a = rec(cost_usd=1.0, cost_basis="metered")
    b = rec(cost_usd=5.0, cost_basis="api-equivalent")
    c = rec(cost_usd=0.25)
    s = summarize(corpus_of(a, b, c), "harness", book, tz="utc")
    row = s.rows[0]
    assert row.reported["metered"].cost_usd == 1.0
    assert row.reported["api-equivalent"].cost_usd == 5.0
    assert row.reported[None].cost_usd == 0.25


def test_summary_text_keeps_bases_in_columns(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [
        rec(cost_usd=1.0, cost_basis="metered"), rec(cost_usd=5.0, cost_basis="api-equivalent")])
    code, out = run("summary", "--tz", "utc", str(path))
    assert code == 0
    header = out.splitlines()[0]
    assert "metered" in header and "api-equiv" in header
    assert "$1.00" in out and "$5.00" in out and "$6.00" not in out


def test_estimates(book):
    priced = rec(model="model-a", tokens={"input": 1_000_000, "output": 1_000_000,
                                          "reasoning": 500_000, "cache_read": 1_000_000,
                                          "cache_write": 1_000_000})
    s = summarize(corpus_of(priced), "model", book, tz="utc")
    # reasoning is inside output and is never priced on its own
    assert s.total.estimated == pytest.approx(1.0 + 10.0 + 0.1 + 2.0)
    assert not s.total.estimate_lower_bound

    unknown_rate = rec(model="model-b", tokens={"input": 1_000_000, "cache_read": 5})
    s = summarize(corpus_of(unknown_rate), "model", book, tz="utc")
    assert s.total.estimated == pytest.approx(1.0) and s.total.estimate_lower_bound

    tier = rec(model="model-tier", tokens={"input": 10})
    assert summarize(corpus_of(tier), "model", book, tz="utc").total.estimate_lower_bound

    no_rate = rec(model="model-z", tokens={"input": 10})
    s = summarize(corpus_of(no_rate), "model", book, tz="utc")
    assert s.total.unpriced == 1 and s.total.estimated_records == 0


def test_estimate_never_touches_reported_or_corrected(book):
    reported = rec(cost_usd=3.0, tokens={"input": 1_000_000})
    null = rec(tokens={"input": 1_000_000})
    fixed = build_cost_correction(request_id=null["request_id"], alr_id=null["alr_id"],
                                  cost_usd=0.5, reason="invoice", occurred_at="2026-10-02T00:00:00Z")
    s = summarize(corpus_of(reported, null, fixed), "day", book, tz="utc")
    assert s.total.estimated_records == 0
    assert s.total.reported[None].cost_usd == pytest.approx(3.5)


def test_session_with_a_reported_cost_is_not_estimated_again(book):
    parent = rec(session_id="s1", cost_usd=4.0, tokens={"input": 1000})
    child = rec(session_id="s1", tokens={"input": 1_000_000})
    other = rec(session_id="s2", tokens={"input": 1_000_000})
    s = summarize(corpus_of(parent, child, other), "day", book, tz="utc")
    assert s.total.in_reported_session == 1
    assert s.total.estimated_records == 1
    assert s.total.estimated == pytest.approx(1.0)


def test_empty_book_estimates_nothing(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({**BOOK, "entries": []}), encoding="utf-8")
    book = load_price_book(path)
    s = summarize(corpus_of(rec(tokens={"input": 10})), "day", book, tz="utc")
    assert s.total.estimated_records == 0 and s.total.unpriced == 1


def test_bundled_book_is_the_public_list(tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(tmp_path / "none"))
    book = load_price_book()
    data = json.loads((PACKAGE_ROOT / "alr_emit" / "viewer" / "pricebook.json").read_text(
        encoding="utf-8"))
    assert data["alr_schema"] == "alr-prices/0.3"
    assert data["published_at"] == "2026-11-20T21:28:00Z"
    assert book.as_of == "2026-11-20"
    assert book.label == "estimate at public API list prices as of 2026-11-20; not a bill"
    assert len(book.models) == 33 and len(data["entries"]) == 52
    for entry in data["entries"]:
        assert entry["source_url"].startswith("https://"), entry["model"]
        assert entry["verified_by"] == "OpenALR price book"
        assert "higher_tier_above_prompt_tokens" in entry        # null, never absent
        assert entry["vendor"] in ("anthropic", "google", "openai", "xai")
    assert book.models["claude-sonnet-5-5"]["input"] == 2
    assert book.models["grok-4.5"]["cache_write"] is None
    est = book.estimate(rec(model="claude-opus-5-5", finished_at="2026-10-12T00:00:00Z",
                            tokens={"input": 1_000_000, "output": 1_000_000, "reasoning": 999}))
    assert est.cost_usd == pytest.approx(24.0) and not est.lower_bound
    # each price starts on its own effective_from: before a model's first one there is no rate
    assert book.periods["claude-opus-5-5"][0][0] == "2026-09-25"
    assert book.estimate(rec(model="claude-opus-5-5", finished_at="2026-09-24T23:59:59Z",
                             tokens={"input": 1_000_000})) is None


def test_absent_tier_field_reads_as_unknown(tmp_path):
    entry = {k: v for k, v in BOOK["entries"][0].items()
             if k != "higher_tier_above_prompt_tokens"}
    path = tmp_path / "b.json"
    path.write_text(json.dumps({**BOOK, "entries": [entry]}), encoding="utf-8")
    est = load_price_book(path).estimate(rec(model="model-a", tokens={"input": 10}))
    assert est.lower_bound


def test_tags_count_in_each_row(book):
    s = summarize(corpus_of(rec(tags=["x", "y"]), rec(tags=["y"]), rec()), "tag", book, tz="utc")
    rows = {r.key: r.records for r in s.rows}
    assert rows == {"x": 1, "y": 2, "(untagged)": 1}
    assert s.total.records == 3


def test_days_follow_the_time_zone(book):
    late = rec(finished_at="2026-10-01T23:30:00-05:00")
    assert [r.key for r in summarize(corpus_of(late), "day", book, tz="utc").rows] == ["2026-10-02"]


def test_synthetic_left_out_by_default(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(synthetic=True), rec(cost_usd=1.0)])
    code, out = run("summary", "--tz", "utc", str(path))
    assert "1 synthetic" in out and "1 current records" in out
    code, out = run("summary", "--tz", "utc", "--include-synthetic", str(path))
    assert "2 current records" in out


def test_summary_json(tmp_path, book_file):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(tokens={"input": 2_000_000})])
    code, out = run("summary", "--json", "--by", "model", "--tz", "utc",
                    "--price-book", str(book_file), str(path))
    data = json.loads(out)
    assert data["price_book"]["as_of"] == "2026-10-01"
    assert data["total"]["estimate"]["cost_usd"] == pytest.approx(2.0)
    assert data["total"]["reported"]["unstated"]["cost_usd"] is None


def test_unknown_sum_shows_question_mark_not_zero(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(model="model-z")])
    code, out = run("summary", "--tz", "utc", str(path))
    assert "$0.0000" not in out and "?" in out


def test_price_book_errors(tmp_path):
    bad = tmp_path / "bad.json"
    for broken in (
        {**BOOK, "entries": [{**BOOK["entries"][0], "input": -1}]},
        {**BOOK, "entries": [BOOK["entries"][0], BOOK["entries"][0]]},       # listed twice
        {**BOOK, "currency": "EUR"},
        {**BOOK, "unit": "per_token"},
        {k: v for k, v in BOOK.items() if k != "as_of"},
        {**BOOK, "entries": [{k: v for k, v in BOOK["entries"][0].items() if k != "cache_write"}]},
        {**BOOK, "entries": [{**BOOK["entries"][0], "verified_by": ""}]},
    ):
        bad.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(PriceBookError):
            load_price_book(bad)
    with pytest.raises(PriceBookError):
        load_price_book(tmp_path / "missing.json")


# --------------------------------------------------------------------------
# turns
# --------------------------------------------------------------------------

def test_turns_in_order_with_grade(tmp_path):
    t2 = rec(session_id="sess-abc", turn_index=2, finished_at="2026-10-01T12:00:00Z",
             model="model-two")
    t1 = rec(session_id="sess-abc", turn_index=1, finished_at="2026-10-01T12:10:00Z",
             model="model-one")
    grade = build_grade(request_id=t1["request_id"], grade=4, grader="me",
                        graded_at="2026-10-02T00:00:00Z")
    path = write_jsonl(tmp_path / "r.jsonl", [t2, t1, grade, rec(session_id="sess-xyz")])
    code, out = run("turns", "sess-a", "--tz", "utc", str(path))
    assert code == 0
    assert out.index("model-one") < out.index("model-two")
    assert "2 records" in out


def test_turns_refuses_unknown_and_ambiguous(tmp_path, capsys):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(session_id="sess-1"), rec(session_id="sess-2")])
    assert run("turns", "nope", str(path))[0] == 1
    assert run("turns", "sess-", str(path))[0] == 1
    err = capsys.readouterr().err
    assert "no session" in err and "matches 2 sessions" in err


# --------------------------------------------------------------------------
# tail
# --------------------------------------------------------------------------

def test_tail_last_lines(tmp_path):
    records = [rec(model=f"m{i}", finished_at=f"2026-10-01T12:0{i}:00Z") for i in range(5)]
    path = write_jsonl(tmp_path / "r.jsonl", records)
    code, out = run("tail", "-n", "2", "--tz", "utc", str(path))
    lines = out.splitlines()
    assert len(lines) == 2 and "m3" in lines[0] and "m4" in lines[1]


def test_tail_follow_picks_up_appends_and_partial_lines(tmp_path, monkeypatch):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(model="old")])
    new = json.dumps(rec(model="new-one"))
    steps = [new[:20], new[20:] + "\n"]

    def fake_sleep(_):
        if steps:
            with path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(steps.pop(0))

    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    args = cli.build_parser().parse_args(["tail", "-f", "-n", "0", "--tz", "utc", str(path)])
    out = io.StringIO()
    cli.cmd_tail(args, out, max_polls=3)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1 and "new-one" in lines[0]


# --------------------------------------------------------------------------
# grade
# --------------------------------------------------------------------------

def test_grade_appends_a_valid_event(tmp_path):
    target = rec(request_id="request-123")
    path = write_jsonl(tmp_path / "r.jsonl", [target, rec(request_id="other-9")])
    code, out = run("grade", "request-1", "5", "--comment", "great", "--grader", "me",
                    "--file", str(path))
    assert code == 0 and "request-123" in out
    events = [d for d in _jsonl(path) if d.get("alr_schema") == "alr-grade/0.1"]
    assert len(events) == 1
    assert events[0]["grade"] == 5 and events[0]["request_id"] == "request-123"
    assert load([path]).latest_grade["request-123"]["comment"] == "great"


def test_grade_refuses_without_a_match_and_writes_nothing(tmp_path, capsys):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(request_id="aa-1"), rec(request_id="aa-2")])
    before = path.read_bytes()
    assert run("grade", "zz", "3", "--file", str(path))[0] == 1
    assert run("grade", "aa-", "3", "--file", str(path))[0] == 1
    assert path.read_bytes() == before
    assert "nothing was written" in capsys.readouterr().err


def test_grade_last(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [
        rec(request_id="early", finished_at="2026-10-01T10:00:00Z"),
        rec(request_id="late", finished_at="2026-10-01T11:00:00Z")])
    assert run("grade", "last", "2", "--grader", "me", "--file", str(path))[0] == 0
    assert "late" in load([path]).latest_grade


def test_grade_rejects_out_of_range():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["grade", "x", "6"])


# --------------------------------------------------------------------------
# HTML report
# --------------------------------------------------------------------------

def test_report_is_self_contained_and_escaped(tmp_path, book):
    corpus = corpus_of(rec(model="<synthetic>", tokens={"input": 5}),
                       rec(cost_usd=1.0, cost_basis="metered"))
    page = build_report(corpus, book, tz="utc")
    assert "<script" not in page.lower()
    assert "&lt;synthetic&gt;" in page and "<synthetic>" not in page
    assert "http://" not in page and "https://" not in page
    assert "ESTIMATE" in page
    out = tmp_path / "report.html"
    code, msg = run("report", "--html", str(out), "--tz", "utc",
                    str(write_jsonl(tmp_path / "r.jsonl", [rec()])))
    assert code == 0 and out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


# --------------------------------------------------------------------------
# no telemetry, ever
# --------------------------------------------------------------------------

# Modules that open connections (``urllib.parse`` only splits and quotes
# strings, so it is not here; ``urllib.request`` and friends are).
NETWORK_MODULES = {"socket", "ssl", "http", "urllib.request", "urllib.response",
                   "urllib.robotparser", "ftplib", "smtplib", "poplib", "imaplib",
                   "telnetlib", "xmlrpc", "webbrowser", "asyncio", "requests", "httpx",
                   "urllib3", "aiohttp", "subprocess", "multiprocessing"}


def _is_network(name: str) -> bool:
    return any(name == m or name.startswith(m + ".") for m in NETWORK_MODULES)
# Calls that could reach the network indirectly: a dynamic import or a shell.
FORBIDDEN_CALLS = {"import_module", "__import__", "system", "popen", "spawnl", "spawnv",
                   "execv", "execl", "startfile"}


# The modules allowed to use the network, each with the network modules it may
# import: ``alr prices update`` (the fetch), ``alr send`` (posts records to the
# ingest endpoint the user configures; ssl for its verifying context), and the
# clock that bounds every socket operation of an HTTPS exchange (``https_clock``,
# lifted out of the fetch). ``alr send`` imports its module only when it sends
# (test_send_guard).
# http.client is urllib.request's own HTTP layer: the clock subclasses its HTTPS
# connection to bound every socket operation by the deadline, and the fetch
# refuses its HTTPException. socket is there only for that connection's address
# walk (the stdlib connect's, each attempt timed by the clock).
NETWORK_EXEMPT = {
    "alr_emit/viewer/prices_update.py": {"urllib.request", "http.client"},
    "alr_emit/https_clock.py": {"urllib.request", "http.client", "socket"},
    "alr_emit/send.py": {"urllib.request", "http.client", "ssl"},
}
# The one module that names anything of ``socket``, and the only names it uses:
# the lookup, the stream type and the socket constructor.
SOCKET_NAMES = {"alr_emit/https_clock.py": {"getaddrinfo", "SOCK_STREAM", "socket"}}

# The ONE module allowed to start a process: ``alr install hermes`` and
# ``alr check`` run Hermes's own CLI (``hermes plugins enable``, the gateway
# restart, the load probe), as the rc-0.1c Hermes install does. Only
# ``subprocess``, and only in ``kit._run_hermes`` (test_kit_hermes).
#
# The ONE module allowed to hand a file to the user's browser: ``alr dashboard --open``
# (``webbrowser.open`` on the built ``index.html``, no server; pinned to
# ``_open_in_browser`` in test_dashboard_open).
#
# ``alr otel start`` starts the sink in the background: ``subprocess``, and only
# its one ``subprocess.Popen`` of this Python running ``alr otel-sink``
# (``otel_ctl.spawn_sink``; never a shell, never an ``alr`` binary).
PROCESS_EXEMPT = {("alr_emit/kit.py", "subprocess"), ("alr_emit/viewer/cli.py", "webbrowser"),
                  ("alr_emit/otel_ctl.py", "subprocess")}

# ``alr otel-sink`` listens for Claude Code's telemetry: one module, one import
# (``http.server``), a loopback address only (``make_server`` refuses any other).
LISTEN_EXEMPT = {("alr_emit/otel.py", "http.server")}

# ``alr check`` probes a running sink: one module, one client import
# (``http.client``), a loopback host only (``otel_probe.probe`` contacts no other).
PROBE_EXEMPT = {("alr_emit/otel_probe.py", "http.client")}

# The ONE module allowed to open a socket: ``alr syslog send`` (TCP and TLS
# to the receiver the user names). Only ``socket`` and ``ssl``, nowhere else;
# the command imports it only when it sends (test_syslog_send).
SOCKET_EXEMPT = {("alr_emit/syslog_transport.py", "socket"),
                 ("alr_emit/syslog_transport.py", "ssl")}


def _imported(tree) -> set[str]:
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    return imported | {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}


@pytest.mark.parametrize("module", sorted(NETWORK_EXEMPT))
def test_each_network_module_uses_only_its_own_network_imports(module):
    tree = ast.parse((PACKAGE_ROOT / module).read_text(encoding="utf-8"))
    imported = _imported(tree)
    assert {"urllib.request"} <= imported
    # no processes, no dynamic imports, and no network module beyond its own list
    assert {m for m in imported if _is_network(m)} <= NETWORK_EXEMPT[module]
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                and n.module == "socket"]
    socket_names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                    and isinstance(n.value, ast.Name) and n.value.id == "socket"}
    assert socket_names == SOCKET_NAMES.get(module, set())
    # the pin above sees only ``socket.<name>``; these two close the other ways to
    # reach the module: an alias (``import socket as x``) and a bare use of the name
    # (``_sk = socket``, ``getattr(socket, ...)``)
    assert not [a for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
                if a.name == "socket" and a.asname is not None]
    bases = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)
             and isinstance(n.value, ast.Name) and n.value.id == "socket"
             and n.attr in socket_names}
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "socket"
                and id(n) not in bases]
    calls = {getattr(n.func, "id", None) or getattr(n.func, "attr", None)
             for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not calls & FORBIDDEN_CALLS


def test_the_price_update_fetch_reaches_sockets_only_through_the_clock():
    tree = ast.parse((PACKAGE_ROOT / "alr_emit/viewer/prices_update.py").read_text(encoding="utf-8"))
    assert "alr_emit.https_clock" in _imported(tree)
    assert "socket" not in _imported(tree)


def test_the_syslog_transport_uses_only_sockets_and_tls():
    tree = ast.parse((PACKAGE_ROOT / "alr_emit" / "syslog_transport.py").read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    # socket and ssl for the stream; fcntl and termios only to read a TCP socket's
    # unacknowledged send-queue bytes (SIOCOUTQ); os, sys and time are not networking
    assert imported == {"__future__", "socket", "ssl", "fcntl", "termios", "os", "sys", "time"}
    calls = {getattr(n.func, "id", None) or getattr(n.func, "attr", None)
             for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not calls & FORBIDDEN_CALLS


def test_url_parsing_is_not_networking():
    assert not _is_network("urllib.parse") and not _is_network("urllib")
    assert _is_network("urllib.request") and _is_network("http.client") and _is_network("socket")


def test_no_module_in_the_package_imports_networking():
    offenders = []
    for path in sorted((PACKAGE_ROOT / "alr_emit").rglob("*.py")):
        if path.relative_to(PACKAGE_ROOT).as_posix() in NETWORK_EXEMPT:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            elif isinstance(node, ast.Call):
                func = node.func
                called = getattr(func, "id", None) or getattr(func, "attr", None) or ""
                if called in FORBIDDEN_CALLS or called.startswith(("spawn", "exec")) and (
                    getattr(getattr(func, "value", None), "id", "") == "os"
                ):
                    offenders.append(f"{path.relative_to(PACKAGE_ROOT)}: call {called}()")
            for name in names:
                if _is_network(name) and (path.relative_to(PACKAGE_ROOT).as_posix(), name) \
                        not in PROCESS_EXEMPT | LISTEN_EXEMPT | SOCKET_EXEMPT | PROBE_EXEMPT:
                    offenders.append(f"{path.relative_to(PACKAGE_ROOT)}: {name}")
    assert offenders == []


# --------------------------------------------------------------------------
# rc-0.1a: parent inclusion
# --------------------------------------------------------------------------

def test_parent_inclusion_values(book):
    parent = rec(request_id="p", session_id="s", turn_index=1, cost_usd=1.0,
                 tokens={"input": 100})
    separate = rec(request_id="c1", session_id="s", parent_request_id="p",
                   parent_inclusion="separate", cost_usd=0.5, tokens={"input": 10})
    unflagged = rec(request_id="c2", session_id="s", parent_request_id="p",
                    cost_usd=0.25, tokens={"input": 20})
    cost_in = rec(request_id="c3", session_id="s", parent_request_id="p",
                  parent_inclusion="cost_in_parent", cost_usd=9.0, tokens={"input": 40})
    included = rec(request_id="c4", session_id="s", parent_request_id="p",
                   parent_inclusion="included_in_parent", cost_usd=9.0, tokens={"input": 80})
    corpus = corpus_of(parent, separate, unflagged, cost_in, included)
    s = summarize(corpus, "day", book, tz="utc")
    assert s.total.tokens["input"] == 100 + 10 + 20 + 40
    assert s.total.reported[None].cost_usd == pytest.approx(1.75)
    assert s.total.included_children == 1
    assert s.total.estimated_records == 0 and s.total.unknown_cost == 0


def _session(sid, cost=None, **kw):
    """A Claude-Code-style session record: tokens 0, the reported cost (or null)."""
    return rec(request_id=sid, session_id=sid, tokens={}, cost_usd=cost, **kw)


def _turn(sid, n, tokens=1_000_000, parent=None, **kw):
    return rec(request_id=f"{sid}:t{n:04d}", session_id=sid, turn_index=n,
               parent_request_id=parent or sid, parent_inclusion="cost_in_parent",
               tokens={"input": tokens}, **kw)


def test_parent_cost_known_no_turn_estimate(book):
    corpus = corpus_of(_session("s", cost=2.5), _turn("s", 1), _turn("s", 2))
    s = summarize(corpus, "day", book, tz="utc")
    assert s.total.estimated_records == 0 and s.total.for_parent_records == 0
    assert s.total.reported[None].cost_usd == pytest.approx(2.5)
    assert s.total.tokens["input"] == 2_000_000


def test_parent_cost_null_turn_estimates_stand_for_the_parent(book, tmp_path):
    corpus = corpus_of(_session("s"), _turn("s", 1), _turn("s", 2))
    s = summarize(corpus, "day", book, tz="utc")
    assert s.total.for_parent_records == 2
    assert s.total.for_parent_estimated == pytest.approx(2.0)     # 2M input at 1.0 per M
    assert s.total.estimated == pytest.approx(2.0)
    assert s.total.empty == 1 and s.total.unpriced == 0          # the session: nothing to price
    path = write_jsonl(tmp_path / "r.jsonl", [_session("s"), _turn("s", 1)])
    book_path = tmp_path / "b.json"
    book_path.write_text(json.dumps(BOOK), encoding="utf-8")
    out = run("summary", "--tz", "utc", "--price-book", str(book_path), str(path))[1]
    assert "stands in for that cost" in out
    out = run("turns", "s", "--tz", "utc", "--price-book", str(book_path), str(path))[1]
    assert "(for parent)" in out


def test_session_cost_arriving_later_replaces_the_estimate(book):
    turns = [_turn("s", 1), _turn("s", 2)]
    before = summarize(corpus_of(*turns), "day", book, tz="utc")     # no session record yet
    assert before.total.for_parent_records == 2
    after = summarize(corpus_of(*turns, _session("s", cost=3.0)), "day", book, tz="utc")
    assert after.total.for_parent_records == 0 and after.total.estimated == 0
    assert after.total.reported[None].cost_usd == pytest.approx(3.0)
    # a null session restated upward with its reported cost: the estimate goes too
    null_first = _session("s", emitted_at="2026-10-01T12:00:01Z")
    restated = _session("s", cost=3.0, supersedes=null_first["alr_id"],
                        emitted_at="2026-10-01T13:00:00Z")
    restated["request_id"] = null_first["request_id"]
    final = summarize(corpus_of(*turns, null_first, restated), "day", book, tz="utc")
    assert final.total.for_parent_records == 0
    assert final.total.reported[None].cost_usd == pytest.approx(3.0)


def test_a_correction_giving_the_session_a_cost_ends_the_estimate(book):
    session = _session("s")
    fix = build_cost_correction(request_id="s", alr_id=session["alr_id"], cost_usd=1.25,
                                reason="invoice", occurred_at="2026-10-02T00:00:00Z")
    s = summarize(corpus_of(session, _turn("s", 1), fix), "day", book, tz="utc")
    assert s.total.for_parent_records == 0
    assert s.total.reported[None].cost_usd == pytest.approx(1.25)


def test_subagent_turns_follow_their_chain_up_to_the_session(book):
    spawning = _turn("s", 1)
    sub = _turn("s:sub:a1", 1, parent=spawning["request_id"])
    unknown = summarize(corpus_of(_session("s"), spawning, sub), "day", book, tz="utc")
    assert unknown.total.for_parent_records == 2
    known = summarize(corpus_of(_session("s", cost=4.0), spawning, sub), "day", book, tz="utc")
    assert known.total.for_parent_records == 0 and known.total.estimated == 0


def test_one_hour_cache_writes_mark_a_lower_bound(book):
    r = rec(model="model-a", tokens={"input": 10, "cache_write": 100})
    r["claude_code_usage"] = {"cache_write_5m": 40, "cache_write_1h": 60}
    assert book.estimate(r).lower_bound
    r["claude_code_usage"] = {"cache_write_5m": 100, "cache_write_1h": 0}
    assert not book.estimate(r).lower_bound


def test_turn_records_in_a_partly_reported_session_are_estimated(book):
    t1 = rec(session_id="s", turn_index=1, cost_usd=1.0)
    t2 = rec(session_id="s", turn_index=2, tokens={"input": 1_000_000})
    s = summarize(corpus_of(t1, t2), "day", book, tz="utc")
    assert s.total.estimated_records == 1 and s.total.in_reported_session == 0


def test_unknown_parent_inclusion_is_a_problem():
    bad = rec(parent_request_id="p", parent_inclusion="half")
    corpus = corpus_of(bad)
    assert not corpus.records and "parent_inclusion" in str(corpus.problems[0])


# --------------------------------------------------------------------------
# rc-0.1a: tag events and alr tag
# --------------------------------------------------------------------------

def tag_event(request_id, tag, action="add", at="2026-10-02T00:00:00Z", **kw):
    from alr_emit.amendments import build_tag
    return build_tag(request_id=request_id, tag=tag, action=action, tagged_by="me",
                     tagged_at=at, **kw)


def test_effective_tags_latest_wins_per_tag(book):
    r = rec(request_id="r", tags=["keep", "drop"])
    events = [
        tag_event("r", "drop", "remove", "2026-10-02T00:00:00Z"),
        tag_event("r", "New.Tag", "add", "2026-10-02T00:00:00Z"),
        tag_event("r", "late", "add", "2026-10-03T00:00:00Z"),
        tag_event("r", "late", "remove", "2026-10-02T00:00:00Z"),
        tag_event("nobody", "x"),
    ]
    corpus = corpus_of(r, *events)
    assert corpus.tags[r["alr_id"]] == ["keep", "New.Tag", "late"]
    assert [(e["request_id"], r) for e, r in corpus.unmatched_tags] == [
        ("nobody", "request_id-unseen")]
    s = summarize(corpus, "tag", book, tz="utc")
    assert {row.key for row in s.rows} == {"keep", "New.Tag", "late"}


def test_tag_tie_goes_to_greater_tag_id():
    r = rec(request_id="r")
    a = tag_event("r", "t", "add", tag_id="b-2")
    b = tag_event("r", "t", "remove", tag_id="a-1")
    assert corpus_of(r, a, b).tags[r["alr_id"]] == ["t"]


def test_tag_event_scoped_to_a_lineage():
    first = rec(request_id="r")
    restated = rec(request_id="r", supersedes=first["alr_id"], emitted_at="2026-10-01T13:00:00Z")
    sibling = rec(request_id="r")
    corpus = corpus_of(first, restated, sibling, tag_event("r", "t", alr_id=first["alr_id"]))
    assert corpus.tags[restated["alr_id"]] == ["t"]
    assert corpus.tags[sibling["alr_id"]] == []


def test_alr_tag_appends_and_refuses(tmp_path, capsys):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(request_id="req-1", session_id="s1"),
                                              rec(request_id="req-2", session_id="s1")])
    assert run("tag", "req-1", "Proj:Alpha", "--by", "me", "--file", str(path))[0] == 0
    assert load([path]).tags[next(a for a, r in load([path]).records.items()
                                  if r["request_id"] == "req-1")] == ["Proj:Alpha"]
    before = path.read_bytes()
    assert run("tag", "nothing", "x", "--file", str(path))[0] == 1          # no match
    assert run("tag", "req-1", "bad tag!", "--file", str(path))[0] == 1     # pattern
    assert run("tag", "req-2", "Proj:Alpha", "--remove", "--file", str(path))[0] == 1  # not on it
    assert path.read_bytes() == before
    assert "nothing was written" in capsys.readouterr().err
    assert run("tag", "s1", "sprint-3", "--session", "--by", "me", "--file", str(path))[0] == 0
    corpus = load([path])
    assert all("sprint-3" in tags for tags in corpus.tags.values())
    assert run("tag", "req-1", "Proj:Alpha", "--remove", "--by", "me", "--file", str(path))[0] == 0
    corpus = load([path])
    assert all("Proj:Alpha" not in tags for tags in corpus.tags.values())


def test_invalid_tag_event_is_a_problem():
    bad = dict(tag_event("r", "t"), action="toggle")
    assert "invalid alr-tag/0.1" in str(corpus_of(rec(request_id="r"), bad).problems[0])


def test_alr_tag_refuses_a_tag_that_ends_in_a_newline(tmp_path, capsys):
    """The schema's tag pattern ends the value at ``$`` (ECMA-262): a final
    newline breaks it, so ``alr tag`` writes nothing."""
    path = write_jsonl(tmp_path / "r.jsonl", [rec(request_id="req-1")])
    before = path.read_bytes()
    code, out = run("tag", "req-1", "task:x\n", "--by", "me", "--file", str(path))
    assert code == 1 and out == ""
    assert "does not match" in capsys.readouterr().err
    assert path.read_bytes() == before


@pytest.mark.parametrize(("field", "value"), [
    ("tags", ["x:y\n"]),
    ("task_class", "abc\n"),
    ("finished_at", "2026-10-01T12:00:00Z\n"),
    ("emitted_at", "2026-10-01T12:00:01Z\n"),
])
def test_a_record_value_that_ends_in_a_newline_is_a_problem(field, value):
    from alr_emit.validate import validate_record

    doc = rec(request_id="r")
    assert validate_record(doc) == (True, "")
    doc[field] = value
    ok, _ = validate_record(doc)
    assert not ok, field
    corpus = corpus_of(doc)
    assert doc["alr_id"] not in corpus.records
    assert "invalid alr/0.1" in str(corpus.problems[0]), field


@pytest.mark.parametrize(("field", "value"), [
    ("tag", "x:y\n"),
    ("tagged_at", "2026-10-02T00:00:00Z\n"),
])
def test_a_tag_event_value_that_ends_in_a_newline_is_a_problem(field, value):
    from alr_emit.validate import validate_tag_event
    from alr_emit.viewer.resolve import is_rfc3339
    from alr_emit.viewer.tags import TAG_RE, _local_validate_tag

    event = tag_event("r", "x:y")
    assert validate_tag_event(event) == (True, "")
    event[field] = value
    for check in (validate_tag_event, _local_validate_tag):
        assert not check(event)[0], (field, check)
    assert "invalid alr-tag/0.1" in str(corpus_of(rec(request_id="r"), event).problems[0])
    assert TAG_RE.fullmatch("x:y\n") is None and not is_rfc3339("2026-10-02T00:00:00Z\n")


# --------------------------------------------------------------------------
# Edge cases
# --------------------------------------------------------------------------

def test_other_schemas_show_beyond_check(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(session_id="s"), {"alr_schema": "future/9"}])
    for argv in (["summary"], ["turns", "s"]):
        code, out = run(*argv, "--tz", "utc", str(path))
        assert "1 documents of another schema (future/9)" in out, argv
    data = json.loads(run("summary", "--json", str(path))[1])
    assert data["other_schemas"] == {"future/9": 1}
    page = build_report(load([path]), load_price_book(), tz="utc")
    assert "another schema" in page


def test_real_price_book_needs_as_of(tmp_path):
    book = dict(BOOK)
    del book["as_of"]
    path = tmp_path / "b.json"
    path.write_text(json.dumps(book), encoding="utf-8")
    with pytest.raises(PriceBookError, match="as_of"):
        load_price_book(path)


def test_control_characters_never_reach_the_terminal(tmp_path):
    evil = "\x1b[2J\x1b]0;owned\x07\u202e"
    path = write_jsonl(tmp_path / "r.jsonl", [rec(session_id="s" + evil, model="m" + evil,
                                                   harness="h" + evil)])
    outputs = [run("summary", "--by", by, "--tz", "utc", str(path))[1]
               for by in ("model", "harness", "agent")]
    outputs.append(run("turns", "last", "--tz", "utc", str(path))[1])
    outputs.append(run("tail", "--tz", "utc", str(path))[1])
    for out in outputs:
        assert "\x1b" not in out and "\x07" not in out and "\u202e" not in out


def test_tail_keeps_split_multibyte_characters(tmp_path, monkeypatch):
    path = write_jsonl(tmp_path / "r.jsonl", [])
    data = (json.dumps(rec(model="modèle-é"), ensure_ascii=False) + "\n").encode("utf-8")
    cut = data.index("è".encode("utf-8")) + 1          # inside the two-byte character
    steps = [data[:cut], data[cut:]]

    def fake_sleep(_):
        if steps:
            with path.open("ab") as fh:
                fh.write(steps.pop(0))

    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    args = cli.build_parser().parse_args(["tail", "-f", "-n", "0", "--tz", "utc", str(path)])
    out = io.StringIO()
    cli.cmd_tail(args, out, max_polls=3)
    assert "modèle-é" in out.getvalue()


def test_dark_mode_colours_the_whole_page(book):
    page = build_report(corpus_of(rec()), book, tz="utc")
    assert ":root { color-scheme: dark" in page
    assert "html, body { margin:0; background:var(--surface-1)" in page


def test_keys_for_tag_with_no_tags_anywhere_is_untagged():
    from alr_emit.viewer.summary import keys_for

    assert keys_for({"finished_at": "2026-10-01T12:00:00Z"}, "tag", "UTC") == ["(untagged)"]
    assert keys_for({"tags": None}, "tag", "UTC") == ["(untagged)"]
    assert keys_for({"tags": ["a:b"]}, "tag", "UTC") == ["a:b"]
    assert keys_for({"tags": ["a:b"]}, "tag", "UTC", []) == ["(untagged)"]
