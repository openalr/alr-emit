"""The dashboard data contract: conformance, separate bases, health (nothing silent), header, scale."""

from __future__ import annotations

import importlib.util
import json
import os
import random
import re
import sys
import uuid
from pathlib import Path

import pytest
from capture_support import needs_real_captures
from dashboard_conformance import assert_conforms, dense
from reserved_key_support import as_written_tags

from alr_emit.amendments import build_cost_correction, build_grade, build_tag
from alr_emit.dashboard import DATA_VERSION, build_data
from alr_emit.dashboard.builder import AMBIGUOUS, NULL
from alr_emit.record import build_record
from alr_emit.viewer.corpus import load
from alr_emit.viewer.resolve import reserved_tags

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "measure_dashboard", PACKAGE_ROOT / "tools" / "measure_dashboard.py")
measure_dashboard = importlib.util.module_from_spec(_spec)
sys.modules["measure_dashboard"] = measure_dashboard
_spec.loader.exec_module(measure_dashboard)
synthetic_corpus = measure_dashboard.synthetic_corpus
FIXTURES = PACKAGE_ROOT / "fixtures"

LATE_FIELDS = ("turn_index", "parent_request_id", "parent_inclusion")

BOOK = {
    "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
    "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
    "entries": [
        {"vendor": "test", "model": m, "input": 1.0, "output": 10.0, "cache_read": 0.1,
         "cache_write": 2.0, "higher_tier_above_prompt_tokens": None,
         "source_url": "https://example.invalid/prices", "accessed": "2026-10-01",
         "verified_by": "maintainer"}
        for m in ("model-a", "model-b")],
}


def rec(**kw):
    late = {k: kw.pop(k) for k in LATE_FIELDS if k in kw}
    late.update(as_written_tags(kw))     # tags exactly as a record file may hold them
    defaults = dict(  # noqa: C408
        request_id=kw.pop("request_id", str(uuid.uuid4())), agent_id="agent-1", outcome="ok",
        finished_at="2026-10-01T12:00:00Z", emitted_at="2026-10-01T12:00:01Z",
        cost_usd=None, pricing_source="unknown", harness="test-cli", model="model-a",
        tokens={"input": 1000, "output": 200},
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


@pytest.fixture
def book_file(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps(BOOK), encoding="utf-8")
    return path


# ---- conformance with alr summary --json ------------------------------

def _fixture_files():
    out = []
    for path in sorted(FIXTURES.rglob("*.jsonl")):
        if '"alr_schema"' in path.read_text(encoding="utf-8", errors="replace"):
            out.append(path)
    return out


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: str(p.relative_to(FIXTURES)))
def test_conforms_on_every_record_fixture(path):
    doc = assert_conforms([path])
    assert doc["rows"] > 0


def test_conforms_on_all_record_fixtures_together():
    files = _fixture_files()
    assert files
    assert_conforms(files, tz="utc")


def _random_corpus(rnd: random.Random):
    docs: list[dict] = []
    ids: list[tuple[str, str, str]] = []   # (alr_id, request_id, agent)
    requests = [str(uuid.uuid4()) for _ in range(rnd.randint(2, 6))]
    tags_pool = ["project:p1", "project:p2", "client:c1", "client:c2", "task:t1",
                 "cost_center:cc1", "plain", "other"]
    for i in range(rnd.randint(5, 25)):
        rid = rnd.choice(requests)
        basis = rnd.choice(["metered", "api-equivalent", None])
        cost = rnd.choice([None, round(rnd.random() * 3, 4), 0.0])
        kw = dict(  # noqa: C408
            request_id=rid, agent_id=rnd.choice(["agent-1", "agent-2"]),
            finished_at=f"2026-10-0{rnd.randint(1, 3)}T{rnd.randint(0, 23):02d}:30:00Z",
            emitted_at=f"2026-10-0{rnd.randint(1, 3)}T{rnd.randint(0, 23):02d}:31:00Z",
            cost_usd=cost, cost_basis=basis if cost is not None else None,
            cost_is_partial=rnd.random() < 0.15, synthetic=rnd.random() < 0.1,
            model=rnd.choice(["model-a", "model-b", "unpriced-model", None]),
            harness=rnd.choice(["h1", "h2", None]),
            session_id=rnd.choice(["s1", "s2", None]),
            tokens=rnd.choice([{}, {"input": 10, "output": 5, "reasoning": 2},
                               {"input": 1000, "output": 100, "cache_read": 500}]),
            tags=rnd.sample(tags_pool, rnd.randint(0, 3)),
        )
        if ids and rnd.random() < 0.2:
            prior = rnd.choice(ids)
            kw["supersedes"] = prior[0]
        record = rec(**kw)
        if rnd.random() < 0.3:
            record["parent_request_id"] = rnd.choice(requests)
            record["parent_inclusion"] = rnd.choice(
                ["separate", "cost_in_parent", "included_in_parent"])
            record["turn_index"] = i + 1
        docs.append(record)
        ids.append((record["alr_id"], rid, record["agent_id"]))
    for _ in range(rnd.randint(0, 3)):
        a = rnd.choice(ids)
        docs.append(build_cost_correction(
            request_id=a[1], cost_usd=round(rnd.random() * 2, 3), reason="r",
            alr_id=a[0] if rnd.random() < 0.6 else None,
            cost_basis=rnd.choice([None, "metered", "api-equivalent"]),
            occurred_at="2026-10-04T00:00:00Z"))
    for _ in range(rnd.randint(0, 3)):
        a = rnd.choice(ids)
        docs.append(build_tag(
            request_id=rnd.choice([a[1], str(uuid.uuid4())]), tag=rnd.choice(tags_pool),
            tagged_by="t", action=rnd.choice(["add", "remove"]),
            tagged_at=f"2026-10-0{rnd.randint(1, 5)}T00:00:00Z"))
    for r in rnd.sample(requests, rnd.randint(0, 2)):
        docs.append(build_grade(request_id=r, grade=rnd.randint(1, 5), grader="g"))
    rnd.shuffle(docs)
    return docs


@pytest.mark.parametrize("seed", range(40))
def test_conforms_on_random_record_sets(seed, tmp_path, book_file):
    rnd = random.Random(seed)
    path = write_jsonl(tmp_path / "r.jsonl", _random_corpus(rnd))
    assert_conforms([path], tz=rnd.choice(["local", "utc"]),
                    include_synthetic=rnd.random() < 0.5, price_book=book_file)


# ---- bases and the estimate stay separate -----------------------------

def test_bases_are_separate_columns_and_the_estimate_is_its_own(tmp_path, book_file):
    path = write_jsonl(tmp_path / "r.jsonl", [
        rec(cost_usd=1.0, cost_basis="metered"),
        rec(cost_usd=2.0, cost_basis="api-equivalent"),
        rec(cost_usd=4.0),                      # unstated basis
        rec(cost_usd=None),                     # unknown: estimated
    ])
    doc = build_data([path], price_book=book_file)
    c = dense(doc)
    assert sorted(x for x in c["cost_metered"] if x is not None) == [1.0]
    assert sorted(x for x in c["cost_api_equivalent"] if x is not None) == [2.0]
    assert sorted(x for x in c["cost_unstated"] if x is not None) == [4.0]
    # no column carries a sum across bases, and the estimate sits apart
    assert not any("total" in name for name in c)
    assert [x for x in c["est_cost"] if x is not None] == [pytest.approx(0.003)]
    for i in range(doc["rows"]):
        assert sum(x is not None for x in (c["cost_metered"][i], c["cost_api_equivalent"][i],
                                           c["cost_unstated"][i])) <= 1
    assert_conforms([path], price_book=book_file)


def test_an_included_child_carries_no_tokens_and_no_booking(tmp_path):
    parent = rec(request_id="req-p", cost_usd=1.0, cost_basis="metered",
                 tokens={"input": 50, "output": 5})
    child = rec(request_id="req-c", cost_usd=0.5, cost_basis="metered",
                tokens={"input": 7, "output": 3, "cache_read": 2, "reasoning": 1},
                parent_request_id="req-p", parent_inclusion="included_in_parent")
    path = write_jsonl(tmp_path / "r.jsonl", [parent, child])
    doc = assert_conforms([path], tz="utc")
    c = dense(doc)
    assert sum(c["tok_input"]) == 50 and sum(c["tok_output"]) == 5
    assert sum(c["tok_cache_read"]) == 0 and sum(c["tok_reasoning"]) == 0
    assert sum(c["bk_metered"]) == 1


# ---- one rule, one place: the per-record figures are the engine's -------------

def _fake_contribution(real):
    def fake(corpus, record, book, covered):
        out = real(corpus, record, book, covered)
        out.tokens["input"] = 424242
        return out
    return fake


def test_the_builder_takes_per_record_figures_from_the_engine(tmp_path, monkeypatch):
    from alr_emit.viewer import summary
    monkeypatch.setattr(summary, "contribution", _fake_contribution(summary.contribution))
    path = write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered")])
    assert dense(build_data([path]))["tok_input"] == [424242]


def test_the_engine_summary_uses_the_same_per_record_figures(tmp_path, monkeypatch):
    from alr_emit.viewer import summary
    monkeypatch.setattr(summary, "contribution", _fake_contribution(summary.contribution))
    path = write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered")])
    from alr_emit.viewer.pricebook import load_price_book
    s = summary.summarize(load([path]), "day", load_price_book(None), tz="utc")
    assert s.total.tokens["input"] == 424242


def test_the_builder_copies_no_completeness_or_inclusion_rule():
    source = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "builder.py").read_text(encoding="utf-8")
    for copied in ("corpus.bookings", ".correction_id", '!= "included"', "counts_tokens"):
        assert copied not in source, copied


BUCKET_COLUMNS = ("included", "unknown", "no_tokens", "in_session", "unpriced",
                  "for_parent", "estimated", "est_lower")


def test_bucket_columns_are_the_engines_per_record_buckets(tmp_path, book_file):
    from alr_emit.viewer import summary
    from alr_emit.viewer.pricebook import load_price_book
    path = write_jsonl(tmp_path / "r.jsonl", _random_corpus(random.Random(3)) + [
        rec(tokens={}), rec(model="unpriced-model"), rec(cost_usd=1.0, cost_basis="metered")])
    doc = build_data([path], price_book=book_file, tz="utc")
    corpus = load([path])
    records = corpus.current_records()
    covered = summary.reported_sessions(corpus, records)
    book = load_price_book(book_file)
    c = dense(doc)
    for i, record in enumerate(records):
        mine = summary.contribution(corpus, record, book, covered)
        for name in BUCKET_COLUMNS:
            assert c[name][i] == getattr(mine, name), (i, name)
            assert c[name][i] in (0, 1), (i, name)
        assert c["est_cost"][i] == mine.estimate_cost


def test_a_for_parent_row_without_an_estimate_is_unpriced_but_not_unknown(tmp_path):
    child = rec(request_id="req-c", parent_request_id="req-missing",
                parent_inclusion="cost_in_parent", model="unpriced-model", turn_index=1)
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [child])])
    c = dense(doc)
    assert (c["unpriced"], c["unknown"], c["for_parent"], c["estimated"]) == ([1], [0], [0], [0])


def test_the_builder_derives_no_bucket_from_the_verdict():
    source = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "builder.py").read_text(encoding="utf-8")
    for derived in ("verdict.kind ==", "verdict.kind in", "verdict.estimate", "by_kind",
                    ".lower_bound", 'k in ("own"'):
        assert derived not in source, derived


# ---- nothing silent ---------------------------------------------------

def test_every_problem_is_carried_with_a_count(tmp_path, book_file):
    dup = rec(alr_id="dup")
    parent = rec(request_id="req-parent", cost_usd=1.0, cost_basis="metered")
    bad = rec(cost_usd=1.0)
    bad["cost_usd"] = "oops"
    docs = [
        "not json at all",
        "[1, 2]",
        bad,
        {"no": "schema"},
        {"alr_schema": "other/9", "x": 1},
        dup, dict(dup, x_second_copy=True),   # not an exact copy: refused
        rec(),                                           # unknown cost, priced
        rec(model="unpriced-model"),                     # unknown cost, no rate
        rec(cost_usd=3.0, cost_basis="metered", cost_is_partial=True),
        rec(cost_usd=2.0),                               # unstated basis
        rec(synthetic=True),
        rec(tags=["client:a", "client:b", "project:p"]),  # ambiguous client
        parent,
        build_tag(request_id=str(uuid.uuid4()), tag="x", tagged_by="t"),   # unmatched
        build_cost_correction(request_id=parent["request_id"], alr_id=parent["alr_id"],
                              cost_usd=1.0, reason="r", occurred_at="2026-10-02T00:00:00Z"),
        build_cost_correction(request_id="elsewhere", alr_id=parent["alr_id"],
                              cost_usd=1.0, reason="r"),                    # cross-request
    ]
    first = rec(request_id="req-x", alr_id="first")
    stray = rec(request_id="req-y", supersedes="first")   # a link across requests
    docs += [first, stray]
    path = write_jsonl(tmp_path / "r.jsonl", docs)
    doc = build_data([path], price_book=book_file)
    corpus = load([path])
    h = doc["health"]
    n = h["counts"]
    assert n["problems"] == len(corpus.problems) == len(h["problems"])
    assert n["problems"] >= 5       # two bad lines, invalid record, no schema, repeated id
    assert any("repeated" in p["reason"] for p in h["problems"])
    assert h["other_schemas"] == {"other/9": 1} and n["other_schema_documents"] == 1
    assert n["unmatched_tag_events"] == 1 and len(h["unmatched_tag_events"]) == 1
    assert n["ignored_cost_corrections"] == 1 and len(h["ignored_cost_corrections"]) == 1
    assert n["ignored_supersedes_links"] == 1 and h["ignored_supersedes_links"][0]["reason"] == "cross-request"
    assert n["synthetic_left_out"] == 1
    assert n["rows_unknown_cost"] >= 2 and n["rows_unpriced"] >= 1
    assert n["rows_cost_is_partial"] == 1 and n["rows_unstated_basis"] >= 1
    assert n["rows_ambiguous_client"] == 1
    assert dense(doc)["rk_client"].count(AMBIGUOUS) == 1
    assert n["rows_without_project"] == dense(doc)["rk_project"].count(NULL)
    assert n["rows_ungraded"] == doc["rows"]
    assert_conforms([path], price_book=book_file)


def _basis_name(basis):
    return "unstated" if basis is None else basis


def _reported(corpus, record, book):
    """One record's dollars as the engine reports them, per basis."""
    from alr_emit.viewer.summary import contribution, reported_sessions
    covered = reported_sessions(corpus, corpus.current_records())
    mine = contribution(corpus, record, book, covered)
    return {_basis_name(basis): {
        "cost_usd": None if figure.cost_or_none is None else round(figure.cost_or_none, 10),
        "complete": figure.complete,
    } for basis, figure in mine.reported.items()}


def _add_basis(total, part):
    for name, fig in part.items():
        got = total.setdefault(name, {"cost": 0.0, "known": 0, "complete": True})
        got["complete"] = got["complete"] and fig["complete"]
        if fig["cost_usd"] is not None:
            got["cost"] += fig["cost_usd"]
            got["known"] += 1


def _finish(total):
    return {name: {"cost_usd": None if not part["known"] else round(part["cost"], 10),
                   "complete": part["complete"]}
            for name, part in total.items()}


def test_health_spend_is_the_engines_reported_figures_per_basis(tmp_path, book_file):
    """The health dollars fold the engine's own reported figures, per basis, never summed."""
    from alr_emit.viewer.pricebook import load_price_book
    priced = rec(session_id="sess-big", cost_usd=4.0, cost_basis="metered", tags=["task:t"])
    smaller = rec(session_id="sess-small", cost_usd=1.5, cost_basis="api-equivalent")
    partial = rec(session_id="sess-big", cost_usd=0.5, cost_basis="metered", cost_is_partial=True)
    unknown = rec(session_id="sess-none", cost_usd=None, model="unpriced-model")
    unstated = rec(session_id="sess-plain", cost_usd=2.0, tags=["project:p", "client:a", "client:b"])
    tagged = rec(session_id="sess-tagged", cost_usd=9.0, cost_basis="metered", tags=["project:p"])
    path = write_jsonl(tmp_path / "r.jsonl", [priced, smaller, partial, unknown, unstated, tagged])
    doc = build_data([path], price_book=book_file)
    corpus = load([path])
    book = load_price_book(book_file)
    records = corpus.current_records()
    spend = doc["health"]["spend"]

    def of(predicate):
        total: dict = {}
        for record in records:
            if predicate(record):
                _add_basis(total, _reported(corpus, record, book))
        return _finish(total)

    assert spend["untagged"] == of(
        lambda r: "project" not in reserved_tags(corpus.tags.get(r["alr_id"]) or []).reserved)
    assert spend["untagged"]["metered"]["cost_usd"] == pytest.approx(4.5)
    assert spend["untagged"]["api-equivalent"]["cost_usd"] == pytest.approx(1.5)
    # The unknown-cost record names no basis, so its missing dollar is unstated.
    assert spend["untagged"]["unstated"] == {"cost_usd": None, "complete": False}
    # An uncorrected partial figure is a known dollar the engine marks incomplete.
    assert spend["cost_is_partial"]["metered"] == {"cost_usd": 0.5, "complete": False}
    assert spend["unknown_cost"]["unstated"] == {"cost_usd": None, "complete": False}
    assert spend["unknown_basis"]["unstated"]["cost_usd"] == pytest.approx(2.0)
    assert spend["ambiguous_reserved"]["client"]["unstated"]["cost_usd"] == pytest.approx(2.0)
    assert spend["ambiguous_reserved"]["project"] == {}
    assert spend["untagged"]["metered"]["cost_usd"] != pytest.approx(13.5)
    sessions = doc["health"]["untagged_sessions"]
    assert [s["session"] for s in sessions] == ["sess-big", "sess-small", "sess-none"]
    assert sessions[0]["records"] == 2
    assert sessions[0]["by_basis"]["metered"] == {"cost_usd": 4.5, "complete": False}
    assert sessions[0]["session_index"] == doc["dicts"]["session"].index("sess-big")
    contract = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text()
    assert "spend" in contract and "inc_<basis>" in contract


def test_untagged_sessions_keeps_ten_and_tokens_the_session(tmp_path):
    docs = [rec(session_id=f"sess-{i:02d}", cost_usd=float(i), cost_basis="metered")
            for i in range(12)]
    docs.append(rec(cost_usd=20.0, cost_basis="metered"))
    path = write_jsonl(tmp_path / "r.jsonl", docs)
    health = build_data([path])["health"]
    shown = health["untagged_sessions"]
    assert len(shown) == 10
    assert shown[0]["session"] is None and shown[0]["session_index"] == -1
    assert shown[0]["by_basis"]["metered"]["cost_usd"] == pytest.approx(20.0)
    assert [s["session"] for s in shown[1:]] == [f"sess-{i:02d}" for i in range(11, 2, -1)]
    from alr_emit.dashboard.redact import Redactor
    red = Redactor(b"k" * 16).health(health)
    assert red["spend"] == health["spend"]
    assert all(s["session"] is None or s["session"].startswith("session_") for s in red["untagged_sessions"])
    assert [s["session_index"] for s in red["untagged_sessions"]] == \
        [s["session_index"] for s in shown]


def test_the_no_project_count_is_not_named_untagged(tmp_path):
    """The engine's ``(untagged)`` means no tags at all; this count means no project."""
    path = write_jsonl(tmp_path / "r.jsonl", [rec(tags=["plain"]), rec(tags=["project:p"]), rec()])
    n = build_data([path])["health"]["counts"]
    assert not any("untagged" in name for name in n)
    assert n["rows_without_project"] == 2


def test_a_clean_input_has_empty_problem_lists(tmp_path):
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered")])])
    h = doc["health"]
    assert h["problems"] == [] and h["unmatched_tag_events"] == [] and h["other_schemas"] == {}
    assert h["counts"]["problems"] == 0


def test_an_unreadable_input_is_a_problem_not_a_crash(tmp_path):
    doc = build_data([tmp_path / "missing.jsonl"])
    assert doc["rows"] == 0 and doc["health"]["counts"]["problems"] == 1
    assert doc["header"]["inputs"][0]["sha256"] is None


# ---- header and shape ---------------------------------------------------------

def test_header_and_shape(tmp_path, book_file):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered",
                                                  tags=["project:p1", "x"])])
    doc = build_data([path], price_book=book_file, tz="utc")
    h = doc["header"]
    import hashlib
    assert doc["data_version"] == DATA_VERSION == "10" and h["data_version"] == "10"
    assert h["inputs"] == [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                            "bytes": path.stat().st_size}]
    assert h["price_book"]["version"] == "alr-prices/0.1 as of 2026-10-01"
    assert h["generated_at"] and h["engine_version"] and h["tz"] == "utc"
    n = doc["rows"]
    assert all(len(col) == n for col in dense(doc).values())
    assert not set(doc["columns"]) & set(doc["sparse"])
    assert len(doc["tags"]["offsets"]) == n + 1
    p = dense(doc)["rk_project"][0]
    assert doc["reserved_dicts"]["project"][p] == "p1"
    assert sorted(doc["tag_dict"]) == ["project:p1", "x"]
    json.dumps(doc)


def test_reserved_key_columns_cannot_be_mistaken_for_cost_columns(tmp_path):
    """Only the three basis columns are named ``cost_*``; reserved keys are ``rk_<key>``."""
    path = write_jsonl(tmp_path / "r.jsonl", [rec(tags=["cost_center:cc1", "project:p"])])
    doc = build_data([path])
    c = dense(doc)
    assert sorted(n for n in c if n.startswith("cost_")) == [
        "cost_api_equivalent", "cost_metered", "cost_unstated"]
    assert {n for n in c if n.startswith("rk_")} == {
        "rk_project", "rk_task", "rk_client", "rk_cost_center", "rk_work_type"}
    assert doc["reserved_dicts"]["cost_center"][c["rk_cost_center"][0]] == "cc1"


# ---- reserved keys: the engine's split (``resolve.reserved_tags``), pinned ----

# Each case is the engine's own reading (``resolve.reserved_tags``), checked against it
# below, and the cell the builder writes for it. Two cases differ from the dashboard's
# earlier provisional split, which dropped an empty value: the engine reads ``project:``
# as the value "" (its ``required_tags`` check counts the key as carried), so
# ``project:`` beside ``project:p1`` is two values, ambiguous.
RESERVED_SPLIT_CASES = [
    ([], {}),
    (["project:p1", "project:p1"], {"project": "p1"}),                          # same value twice
    (["project:p1", "project:p2", "project:p1"], {"project": "ambiguous"}),     # still two values
    (["project:"], {"project": ""}),                                            # empty value
    (["project:", "project:p1"], {"project": "ambiguous"}),                     # empty beside value
    (["project", "task"], {}),                                                  # bare key
    (["project", "project:p1"], {"project": "p1"}),                             # bare is free only
    (["project:p1", "x"], {"project": "p1"}),
    (["client:a", "client:b"], {"client": "ambiguous"}),
    (["task:t1", "cost_center:cc:9"], {"task": "t1", "cost_center": "cc:9"}),   # first ':' only
    (["other:v", "projects:p"], {}),                                            # not reserved
]


@pytest.mark.parametrize(("tags", "expect"), RESERVED_SPLIT_CASES)
def test_the_reserved_key_columns_are_the_engines_split(tags, expect, tmp_path):
    from alr_emit.dashboard.builder import RESERVED_KEYS
    from alr_emit.viewer.resolve import AMBIGUOUS as ENGINE_AMBIGUOUS
    from alr_emit.viewer.resolve import reserved_tags
    engine = {k: ("ambiguous" if v is ENGINE_AMBIGUOUS else v)
              for k, v in reserved_tags(tags).reserved.items()}
    assert engine == expect      # the table is the engine's figure, not the dashboard's
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [rec(tags=tags)])], tz="utc")
    c = dense(doc)
    cells = {}
    for key in RESERVED_KEYS:
        code = c["rk_" + key][0]
        if code != NULL:
            cells[key] = "ambiguous" if code == AMBIGUOUS else doc["reserved_dicts"][key][code]
    assert cells == expect


def _project_cells(tmp_path, *tag_lists):
    path = write_jsonl(tmp_path / "r.jsonl", [
        rec(tags=tags, finished_at=f"2026-10-01T12:00:0{i}Z") for i, tags in enumerate(tag_lists)])
    doc = build_data([path], tz="utc")
    values = doc["reserved_dicts"]["project"]
    return [("ambiguous" if v == AMBIGUOUS else None if v == NULL else values[v])
            for v in dense(doc)["rk_project"]], doc


def test_an_empty_reserved_value_is_the_engines_value(tmp_path):
    cells, doc = _project_cells(tmp_path, ["project:"], ["project:", "project:p1"])
    assert cells == ["", "ambiguous"]
    counts = doc["health"]["counts"]
    assert counts["rows_without_project"] == 0 and counts["rows_ambiguous_project"] == 1
    # the engine's figures for the same file: both records carry the key, one is ambiguous
    corpus = load([tmp_path / "r.jsonl"])
    corpus.required_tags = ["project"]
    assert corpus.missing_required() == {}
    assert list(corpus.ambiguous_tags.values()) == [["project"]]


def test_a_bare_reserved_key_is_a_free_tag_only(tmp_path):
    cells, doc = _project_cells(tmp_path, ["project"])
    assert cells == [None]
    assert doc["tag_dict"] == ["project"]


def test_reserved_keys_and_values_are_case_sensitive(tmp_path):
    cells, doc = _project_cells(tmp_path, ["Project:p1"], ["project:P1", "project:p1"])
    assert cells == [None, "ambiguous"]
    assert doc["health"]["counts"]["rows_ambiguous_project"] == 1


def test_a_repeated_same_value_is_one_value_not_ambiguous(tmp_path):
    record = rec(tags=["project:p1"])
    path = write_jsonl(tmp_path / "r.jsonl", [
        record,
        build_tag(request_id=record["request_id"], alr_id=record["alr_id"], tag="project:p1",
                  tagged_by="t", tagged_at="2026-10-02T00:00:00Z"),
    ])
    doc = build_data([path], tz="utc")
    assert doc["reserved_dicts"]["project"][dense(doc)["rk_project"][0]] == "p1"
    assert doc["health"]["counts"]["rows_ambiguous_project"] == 0
    cells, _ = _project_cells(tmp_path, ["project:p1", "project:p1"])
    assert cells == ["p1"]


def test_the_tag_index_books_an_ambiguous_key_in_its_one_engine_row(tmp_path):
    """The tag dimension holds the rows ``summary.keys_for`` books: ``client:(ambiguous)``, once,
    and never ``client:a`` or ``client:b``; the record's other tags are as they are."""
    from alr_emit.viewer.summary import keys_for
    record = rec(tags=["client:a", "client:b", "project:p", "free"])
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [record])], tz="utc")
    held = [doc["tag_dict"][t] for t in doc["tags"]["values"]]
    assert held == keys_for(record, "tag", "utc") == ["client:(ambiguous)", "project:p", "free"]
    assert dense(doc)["rk_client"] == [AMBIGUOUS]


def test_the_contract_pins_the_reserved_key_edge_cases():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## Reserved keys", 1)[1].split("\n## ", 1)[0]
    for phrase in ("empty value", "bare key", "case-sensitive", "same value", "(ambiguous)"):
        assert phrase in section, phrase


def test_the_builder_holds_no_reserved_key_rule_of_its_own():
    """The split and the ambiguity rule are the engine's; the builder only encodes the result."""
    source = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "builder.py").read_text(encoding="utf-8")
    assert ".partition(" not in source and 'split(":"' not in source
    assert "provisional" not in source.lower()
    assert "reserved_tags(" in source and "keys_for(" in source


def test_the_contract_names_the_engine_as_the_reserved_key_source():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    assert "provisional_reserved_split" not in text and "PROVISIONAL" not in text
    section = text.split("## Reserved keys", 1)[1].split("\n## ", 1)[0]
    for name in ("rk_project", "rk_task", "rk_client", "rk_cost_center", "reserved_dicts",
                 "rows_without_project", "rows_ambiguous_<key>", "tag_dict"):
        assert f"`{name}`" in section, name
    assert "resolve.reserved_tags" in section and "summary.keys_for" in section


def test_the_document_is_deterministic_apart_from_generated_at(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered"), rec()])
    a, b = build_data([path], tz="utc"), build_data([path], tz="utc")
    a["header"].pop("generated_at"), b["header"].pop("generated_at")
    # ev's as_of defaults to that same clock reading (DATA_CONTRACT.md, Earned value)
    a["ev"].pop("as_of"), b["ev"].pop("as_of")
    assert a == b


# ---- measurement: 200,000 records --------------------------------------------

def test_the_synthetic_corpus_is_valid_and_conforms_small(tmp_path):
    path = synthetic_corpus(tmp_path / "s.jsonl", 500)
    assert load([path]).problems == []
    assert_conforms([path], tz="utc")


def test_encode_columns_is_lossless_and_sparse_only_where_it_pays():
    from alr_emit.dashboard.builder import SPARSE_RATIO, encode_columns
    n = 100
    cols = {
        "all_null": [None] * n,
        "all_zero": [0] * n,
        "mostly_null": [None if i % 50 else 7 for i in range(n)],        # 2 of 100
        "mostly_zero_float": [0.0 if i != 3 else 0 for i in range(n)],    # 0 is not 0.0
        "mixed": [i % 2 for i in range(n)],                              # half and half
        "at_the_limit": [1 if i < n // SPARSE_RATIO else 0 for i in range(n)],
        "over_the_limit": [1 if i <= n // SPARSE_RATIO else 0 for i in range(n)],
        "empty_after": [],
    }
    dense_cols, sparse = encode_columns(cols)
    assert set(sparse) == {"all_null", "all_zero", "mostly_null", "mostly_zero_float",
                           "at_the_limit"}
    assert set(dense_cols) == {"mixed", "over_the_limit", "empty_after"}
    assert sparse["all_null"] == {"default": None, "at": [], "values": []}
    assert sparse["mostly_null"] == {"default": None, "at": [0, 50], "values": [7, 7]}
    assert sparse["mostly_zero_float"]["default"] == 0.0
    assert sparse["mostly_zero_float"]["at"] == [3]
    assert type(sparse["mostly_zero_float"]["values"][0]) is int
    # a document holds no column of another length: leave the empty one out
    doc = {"rows": n, "columns": {k: v for k, v in dense_cols.items() if v}, "sparse": sparse}
    for name, col in cols.items():
        if col:
            got = dense(doc)[name]
            assert [(type(a), a) for a in got] == [(type(b), b) for b in col], name


def test_the_sparse_default_is_the_most_common_value_by_type():
    from alr_emit.dashboard.builder import encode_columns
    # int 0 comes first, so a count that merged 0 with 0.0 would take int 0 as the
    # default (95 of 100) and store the column sparse around it.
    by_type = [0] * 10 + [0.0] * 85 + [1] * 5
    split = [0] * 30 + [0.0] * 60 + [1] * 10
    dense_cols, sparse = encode_columns({"by_type": by_type, "split": split})
    assert type(sparse["by_type"]["default"]) is float and sparse["by_type"]["default"] == 0.0
    assert sparse["by_type"]["at"] == [*range(10), *range(95, 100)]
    assert [type(v) for v in sparse["by_type"]["values"]] == [int] * 15
    # 0.0 is the most common value (60), and 40 rows differ from it: dense.
    assert "split" not in sparse and dense_cols["split"] is split


def test_an_all_null_column_is_absent_from_columns_and_declared_sparse(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [
        rec(request_id=f"r{i}", finished_at=f"2026-10-01T12:00:{i:02d}Z") for i in range(10)])
    doc = build_data([path], tz="utc")
    for name in ("grade", "turn_index", "turns", "wall_ms", "rk_client", "tok_reasoning",
                 "cost_metered", "est_cost"):
        assert name not in doc["columns"], name
    assert doc["sparse"]["grade"] == {"default": None, "at": [], "values": []}
    assert doc["sparse"]["rk_client"]["default"] == NULL
    assert len(dense(doc)["grade"]) == 10


def test_a_mostly_null_column_lists_only_the_rows_that_differ(tmp_path):
    from alr_emit.amendments import build_grade
    records = [rec(request_id=f"r{i}", finished_at=f"2026-10-01T12:00:{i:02d}Z")
               for i in range(20)]
    grades = [build_grade(request_id=records[i]["request_id"], grade=g, grader="t",
                          graded_at="2026-10-02T00:00:00Z") for i, g in ((3, 4), (17, 2))]
    path = write_jsonl(tmp_path / "r.jsonl", [*records, *grades])
    doc = build_data([path], tz="utc")
    assert doc["sparse"]["grade"] == {"default": None, "at": [3, 17], "values": [4, 2]}
    assert "grade" not in doc["columns"]
    assert_conforms([path], tz="utc")


@pytest.mark.skipif(not os.environ.get("ALR_MEASURE_200K"),
                    reason="set ALR_MEASURE_200K=1 to run the (about 1 minute) scale measurement")
def test_the_200k_document_is_within_the_size_target(capsys):
    figures = measure_dashboard.measure(measure_dashboard.DEFAULT_RECORDS)
    with capsys.disabled():
        print("\n[measure]", figures)
    assert figures["doc_gzip_bytes"] <= measure_dashboard.SIZE_TARGET_GZIP_BYTES
    assert figures["doc_raw_bytes"] <= measure_dashboard.SIZE_TARGET_RAW_BYTES


def test_without_the_resource_module_the_memory_figure_reads_unavailable(monkeypatch):
    """Windows has no ``resource`` module: the tool still imports and measures, and its
    memory figures say "unavailable" (never 0, never a crash); every other figure is a
    number as before."""
    monkeypatch.setitem(sys.modules, "resource", None)       # import resource -> ImportError
    figures = measure_dashboard.measure(50)
    assert figures["peak_rss_mb_after_build"] == "unavailable"
    assert figures["peak_rss_mb_end"] == "unavailable"
    rest = {k: v for k, v in figures.items() if not k.startswith("peak_rss")}
    assert rest["records"] == 50 and all(isinstance(v, (int, float)) for v in rest.values()), rest


def test_the_memory_figure_is_a_number_where_the_platform_has_resource():
    try:
        import resource
    except ImportError:                     # Windows: the figure says so instead
        resource = None
    figures = measure_dashboard.measure(50)
    if resource is None:
        assert figures["peak_rss_mb_after_build"] == figures["peak_rss_mb_end"] == "unavailable"
    else:
        assert isinstance(figures["peak_rss_mb_after_build"], float)
        assert figures["peak_rss_mb_end"] >= figures["peak_rss_mb_after_build"] > 0


def test_the_contract_and_the_tool_state_the_same_size_target():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## Size target (v0)", 1)[1].split("\n## ", 1)[0]
    assert f"{measure_dashboard.SIZE_TARGET_GZIP_BYTES:,} bytes gzip" in section
    assert f"{measure_dashboard.SIZE_TARGET_RAW_BYTES:,} bytes raw" in section
    assert "no first-render time target" in section


def test_the_contract_declares_the_sparse_encoding():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    for phrase in ("`sparse`", '"default": D, "at": [i, ...], "values": [v, ...]', "SPARSE_RATIO",
                   "exactly one of"):
        assert phrase in text, phrase


def test_the_request_column_is_a_first_appearance_ordinal_with_no_dictionary(tmp_path):
    a, b = rec(request_id="req-a"), rec(request_id="req-b", finished_at="2026-10-01T12:00:01Z")
    c = rec(request_id="req-a", finished_at="2026-10-01T12:00:02Z")
    path = write_jsonl(tmp_path / "r.jsonl", [a, b, c])
    doc = build_data([path], tz="utc")
    assert "request" not in doc["dicts"]
    assert dense(doc)["request"] == [0, 1, 0]
    assert "req-a" not in json.dumps({k: v for k, v in doc.items() if k != "header"})
    assert_conforms([path], tz="utc")


def test_the_contract_checks_a_reserved_value_against_its_tag_row_shares_read():
    """A reserved key moves the shares as the tag rows do, so the coverage paragraph says what
    the Shares section and the suite's oracle (the tag row as it is) say: plain equality."""
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    coverage = " ".join(text.split("## Conformance coverage", 1)[1].split("\n## ", 1)[0].split())
    assert "the tag row `key:value` and its ambiguous records against the tag row" in coverage
    assert "shares read on both" in coverage and "less the shares" not in coverage
    shares = " ".join(text.split("## Shares", 1)[1].split("\n## ", 1)[0].split())
    assert "equally its tag row `key:value`" in shares and "less the shares" not in shares
    assert '"split by turn shares"' in shares and "before shares" not in shares
    assert "`sh_alloc`" in shares


def test_the_contract_says_ambiguous_reserved_dollars_fold_each_records_own_figures():
    """The ambiguous reserved-key dollars are the records' own reported figures.

    Shares the tag view moves onto the ``<key>:(ambiguous)`` row are left out.
    """
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    health = " ".join(text.split("## Health (nothing silent)", 1)[1].split("\n## ", 1)[0].split())
    assert ("Its dollars fold each record's own reported figures and leave out "
            "shares moved by the tag row.") in health


def test_the_contract_records_that_spec_example_conformance_is_closed():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## Conformance coverage", 1)[1].split("## Header", 1)[0]
    assert "tests/fixtures/openalr_examples/" in section and "867991a77" in section
    assert "All twenty-two example files of that" in " ".join(section.split())
    assert "is **open**" not in section
    # A shipped file names no repository owner: no owner/openalr path in the contract.
    assert re.search(r"[A-Za-z0-9_.-]+/openalr\b", text) is None


def test_the_contract_document_names_every_column_and_count(tmp_path):
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    assert 'data_version: "10"' in text
    path = write_jsonl(tmp_path / "r.jsonl", [rec()])
    doc = build_data([path])
    for name in dense(doc):
        assert f"`{name}`" in text, name
    for name in doc["health"]["counts"]:
        if not name.startswith("rows_ambiguous_"):
            assert f"`{name}`" in text, name
    assert "`rows_ambiguous_<key>`" in text
    for key in doc["health"]:
        assert f"`{key}`" in text or key == "counts", key


# ---- row key and parent link (the session drill) -------------------------------

def _assert_request_is_a_request_key(doc, records):
    """Each ordinal names one request, and the rows of one request share it."""
    ordinals = dense(doc)["request"]
    assert len(records) == len(ordinals) == doc["rows"] > 0
    request_of_ordinal: dict[int, str] = {}
    ordinal_of_request: dict[str, int] = {}
    for ordinal, record in zip(ordinals, records, strict=True):
        assert request_of_ordinal.setdefault(ordinal, record["request_id"]) == record["request_id"]
        assert ordinal_of_request.setdefault(record["request_id"], ordinal) == ordinal
    return ordinals


def test_the_request_ordinal_is_a_request_key_on_the_fixtures():
    files = _fixture_files()
    doc = build_data(files, tz="utc")
    _assert_request_is_a_request_key(doc, load(files).current_records(include_synthetic=False))


def test_rows_of_one_request_tie_on_the_request_ordinal(tmp_path):
    # The row key is the row index; ties on `request` are normal, and a seeded
    # corpus holds them, so no test may pin the ordinal as distinct per row.
    ties = 0
    for seed in range(5):
        path = write_jsonl(tmp_path / f"r{seed}.jsonl", _random_corpus(random.Random(seed)))
        doc = build_data([path], tz="utc")
        records = load([path]).current_records(include_synthetic=False)
        ordinals = _assert_request_is_a_request_key(doc, records)
        ties += len(ordinals) - len(set(ordinals))
    assert ties > 0


@needs_real_captures
def test_every_fixture_child_row_points_at_its_parents_row():
    from alr_emit.dashboard.builder import NO_PARENT, PARENT_NOT_IN_DOCUMENT
    files = _fixture_files()
    doc = build_data(files, tz="utc")
    records = load(files).current_records(include_synthetic=False)
    assert len(records) == doc["rows"]
    c = dense(doc)
    row_of_request = {r["request_id"]: i for i, r in enumerate(records)}
    children = nested = 0
    for i, record in enumerate(records):
        parent = record.get("parent_request_id")
        if not parent:
            assert c["parent_request"][i] == NO_PARENT, i
            continue
        children += 1
        if parent in row_of_request:
            nested += 1
            assert c["parent_request"][i] == c["request"][row_of_request[parent]], i
        else:
            assert c["parent_request"][i] == PARENT_NOT_IN_DOCUMENT, i
    assert children and nested   # the fixtures do hold nested subagent records


def test_the_parent_sentinels_are_pinned(tmp_path):
    from alr_emit.dashboard.builder import NO_PARENT, PARENT_NOT_IN_DOCUMENT
    assert (NO_PARENT, PARENT_NOT_IN_DOCUMENT) == (-1, -2)
    early_child = rec(request_id="req-c1", parent_request_id="req-p",
                      finished_at="2026-10-01T12:00:00Z")
    parent = rec(request_id="req-p", finished_at="2026-10-01T12:00:01Z")
    child = rec(request_id="req-c2", parent_request_id="req-p",
                finished_at="2026-10-01T12:00:02Z")
    orphan = rec(request_id="req-o", parent_request_id="req-absent",
                 finished_at="2026-10-01T12:00:03Z")
    path = write_jsonl(tmp_path / "r.jsonl", [early_child, parent, child, orphan])
    doc = build_data([path], tz="utc")
    c = dense(doc)
    assert c["request"] == [0, 1, 2, 3]
    assert c["parent_request"] == [1, NO_PARENT, 1, PARENT_NOT_IN_DOCUMENT]
    assert "req-p" not in json.dumps({k: v for k, v in doc.items() if k != "header"})
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    assert "`-1` (`builder.NO_PARENT`)" in text
    assert "`-2` (`builder.PARENT_NOT_IN_DOCUMENT`)" in text


def test_the_contract_names_the_row_key_and_not_session_and_turn_index():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## Request ids", 1)[1].split("\n## ", 1)[0]
    assert "A row is identified by its row index" in section
    assert "`request` is a request key, not a row key" in section
    assert "ties are normal" in section
    assert "named by its `request` ordinal" not in text
    assert "(tested)" not in section
    assert "Session and `turn_index` are **not** a row key" in section
    assert "identifies a turn by its session and `turn_index`" not in text


# ---- a malformed sparse column is refused, never decoded (nothing silent) ---------------

def _sparse_doc(at, values, n=4, columns=None):
    return {"rows": n, "columns": columns or {},
            "sparse": {"c": {"default": 0, "at": at, "values": values}}}


@pytest.mark.parametrize(("doc", "reason"), [
    (_sparse_doc([1, 2], [5]), "2 at entries, 1 values"),
    (_sparse_doc([-1], [5]), "at entry -1 is not a row"),
    (_sparse_doc([4], [5]), "at entry 4 is not a row"),
    (_sparse_doc([1.0], [5]), "at entry 1.0 is not a row"),
    (_sparse_doc([True], [5]), "at entry True is not a row"),
    (_sparse_doc([2, 1], [5, 6]), "not strictly increasing"),
    (_sparse_doc([1, 1], [5, 6]), "not strictly increasing"),
    (_sparse_doc([], [], columns={"c": [0, 0, 0, 0]}), "in both columns and sparse"),
    (_sparse_doc([], [], columns={"d": [0, 0, 0]}), "dense column of length 3, not 4"),
    (_sparse_doc([], [], columns={"d": "abcd"}), "dense column is a str, not a list"),
    (_sparse_doc([], [], n=True), "rows True is not a non-negative integer"),
    ({"rows": 4, "columns": {}, "sparse": {"c": {"at": [], "values": []}}},
     "sparse column without default"),
    ({"rows": 4, "columns": {}, "sparse": {"c": {"default": 0, "at": []}}},
     "sparse column without values"),
], ids=["length", "negative", "past-end", "float", "bool", "decreasing", "repeated",
        "both-places", "dense-length", "dense-not-list", "rows-not-int", "no-default",
        "no-values"])
def test_the_reference_reader_refuses_a_malformed_column(doc, reason):
    from dashboard_conformance import MalformedDocument
    with pytest.raises(MalformedDocument, match=reason):
        dense(doc)


def test_the_reference_reader_decodes_a_well_formed_sparse_column():
    assert dense(_sparse_doc([0, 3], [5, 6]))["c"] == [5, 0, 0, 6]


def test_the_contract_says_a_reader_refuses_a_malformed_column():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("**A reader refuses a malformed column**", 1)[1].split("\n## ", 1)[0]
    for phrase in ("in both `columns`", "length is not N", "differ in length",
                   "`0 .. N-1`", "strictly increasing"):
        assert phrase in section, phrase


def test_the_contract_says_the_size_target_is_a_synthetic_regression_ceiling():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## Size target (v0)", 1)[1].split("\n## ", 1)[0]
    assert "regression ceiling on the synthetic corpus, not an estimate for real" in section
    for field in ("`turn_index`", "`turns`", "`wall_ms`", "`parent_request_id`", "grades",
                  "amendments"):
        assert field in section, field


def test_the_contract_says_how_to_see_the_opt_in_skip():
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## Size target (v0)", 1)[1].split("\n## ", 1)[0]
    assert "`ALR_MEASURE_200K=1`" in section and "-rs" in section


def test_negative_zero_among_zeros_decodes_as_zero_as_the_contract_says():
    import math

    from alr_emit.dashboard.builder import encode_columns
    col = [0.0] * 9 + [-0.0]
    dense_cols, sparse = encode_columns({"c": col})
    assert sparse["c"] == {"default": 0.0, "at": [], "values": []}
    assert math.copysign(1.0, dense({"rows": 10, "columns": dense_cols, "sparse": sparse})["c"][9]) == 1.0
    text = (PACKAGE_ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    assert "a `-0.0` among\n`0.0`s is not listed in `at` and decodes as `0.0`" in text
