"""A turn's cost_share_usd is a breakdown of its session's cost, never a sum."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from alr_emit.record import build_record
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import build
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import summarize

BOOK = {"alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z", "entries": []}


def _record(request_id, *, cost=None, share=None, tags=("t:a",), turn=None, parent=None,
            basis="metered", allocation=None, alr_id=None, **kw):
    record = build_record(
        request_id=request_id, alr_id=alr_id, agent_id="agent-h", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z",
        cost_usd=cost, pricing_source="harness_reported" if (cost or share) else "unknown",
        harness="acme-cli", tags=list(tags), cost_basis=basis, session_id="sess",
        tokens={"input": 100, "output": 10} if turn else None,
        turn_index=turn, parent_request_id=parent,
        parent_inclusion="cost_in_parent" if parent else None,
        cost_share_usd=share, cost_allocation=allocation, **kw)
    return record


def _corpus(*docs):
    return build([(f"mem:{i}", d) for i, d in enumerate(docs, start=1)])


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "b.json"
    path.write_text(json.dumps(BOOK), encoding="utf-8")
    return load_price_book(path)


def _by_tag(corpus, book):
    return {r.key: r for r in summarize(corpus, "tag", book, tz="utc").rows}


def test_by_tag_uses_the_shares_and_keeps_the_remainder_on_the_session(book):
    corpus = _corpus(
        _record("sess", cost=0.10, tags=["sess:own"]),
        _record("sess:t1", share=0.024, turn=1, parent="sess", tags=["task:x"]),
        _record("sess:t2", share=0.036, turn=2, parent="sess", tags=["task:y"],
                allocation="token-weighted"),
    )
    rows = _by_tag(corpus, book)
    assert rows["task:x"].reported["metered"].cost_usd == pytest.approx(0.024)
    assert rows["task:y"].reported["metered"].cost_usd == pytest.approx(0.036)
    assert rows["sess:own"].reported["metered"].cost_usd == pytest.approx(0.04)
    assert rows["sess:own"].as_dict()["remainder"]["metered"] == {"cost_usd": 0.04,
                                                                  "negative": False}
    total = summarize(corpus, "tag", book, tz="utc").total
    assert total.reported["metered"].cost_usd == pytest.approx(0.10)   # shares never added
    assert "remainder" not in total.as_dict()


def test_no_remainder_is_reported_when_the_shares_use_the_whole_cost(book):
    corpus = _corpus(
        _record("sess", cost=0.06, tags=["sess:own"]),
        _record("sess:t1", share=0.024, turn=1, parent="sess"),
        _record("sess:t2", share=0.036, turn=2, parent="sess"),
    )
    assert "remainder" not in _by_tag(corpus, book)["sess:own"].as_dict()


def test_shares_above_the_session_cost_are_flagged_negative(book):
    corpus = _corpus(
        _record("sess", cost=0.03, tags=["sess:own"]),
        _record("sess:t1", share=0.05, turn=1, parent="sess"),
    )
    entry = _by_tag(corpus, book)["sess:own"].as_dict()["remainder"]["metered"]
    assert entry["negative"] is True and entry["cost_usd"] == pytest.approx(-0.02)


def test_a_share_in_another_basis_is_not_taken_off_the_session(book):
    corpus = _corpus(
        _record("sess", cost=0.10, tags=["sess:own"], basis="metered"),
        _record("sess:t1", share=0.02, turn=1, parent="sess", basis="api-equivalent"),
    )
    rows = _by_tag(corpus, book)
    assert rows["sess:own"].reported["metered"].cost_usd == pytest.approx(0.10)
    assert rows["t:a"].reported == {} and rows["t:a"].share_records == 0


def test_an_older_numeric_cost_usd_on_a_child_is_never_added_or_used_as_a_share(book):
    old = _record("sess:t1", turn=1, parent="sess")
    old["cost_usd"] = 9.0
    corpus = _corpus(_record("sess", cost=0.10, tags=["sess:own"]), old)
    total = summarize(corpus, "day", book, tz="utc").total
    assert total.reported["metered"].cost_usd == pytest.approx(0.10)
    rows = _by_tag(corpus, book)
    assert rows["sess:own"].reported["metered"].cost_usd == pytest.approx(0.10)


def test_a_nested_share_is_a_breakdown_of_its_parents_share(book):
    corpus = _corpus(
        _record("sess", cost=0.10, tags=["sess:own"]),
        _record("sess:t1", share=0.06, turn=1, parent="sess", tags=["task:x"]),
        _record("sub:t1", share=0.02, turn=1, parent="sess:t1", tags=["task:sub"]),
    )
    rows = _by_tag(corpus, book)
    assert rows["task:x"].reported["metered"].cost_usd == pytest.approx(0.04)
    assert rows["task:sub"].reported["metered"].cost_usd == pytest.approx(0.02)
    assert rows["sess:own"].reported["metered"].cost_usd == pytest.approx(0.04)


def test_a_share_is_left_out_when_its_parent_is_left_out_of_the_summary(book):
    session = _record("sess", cost=0.10, tags=["sess:own"], synthetic=True)
    turn = _record("sess:t1", share=0.04, turn=1, parent="sess", tags=["task:x"])
    corpus = _corpus(session, turn)
    summary = summarize(corpus, "tag", book, tz="utc")
    rows = {r.key: r for r in summary.rows}
    assert "metered" not in summary.total.reported
    assert "metered" not in rows["task:x"].reported and rows["task:x"].share_records == 0
    # With the parent counted, the share counts too.
    rows = {r.key: r for r in summarize(corpus, "tag", book, tz="utc",
                                        include_synthetic=True).rows}
    assert rows["task:x"].reported["metered"].cost_usd == pytest.approx(0.04)
    assert rows["sess:own"].reported["metered"].cost_usd == pytest.approx(0.06)


def test_summary_json_totals_are_the_same_with_shares_or_old_style_costs(tmp_path):
    new = [_record("sess", cost=0.10, tags=["sess:own"]),
           _record("sess:t1", share=0.024, turn=1, parent="sess", tags=["task:x"]),
           _record("sess:t2", share=0.036, turn=2, parent="sess", tags=["task:y"])]
    old = json.loads(json.dumps(new))
    for r in old:
        if "cost_share_usd" in r:
            r["cost_usd"] = r.pop("cost_share_usd")
    book_path = tmp_path / "b.json"
    book_path.write_text(json.dumps(BOOK), encoding="utf-8")
    totals = {}
    for name, docs in (("new", new), ("old", old)):
        path = tmp_path / f"{name}.jsonl"
        path.write_text("\n".join(json.dumps(d) for d in docs) + "\n", encoding="utf-8")
        for by in ("day", "tag"):
            out = io.StringIO()
            assert cli.main(["summary", "--json", "--by", by, "--tz", "utc",
                             "--price-book", str(book_path), str(path)], out=out) == 0
            totals[(name, by)] = json.loads(out.getvalue())["total"]
    assert totals[("new", "day")] == totals[("old", "day")]
    assert totals[("new", "tag")] == totals[("old", "tag")]
    assert totals[("new", "day")]["reported"]["metered"]["cost_usd"] == 0.1


def test_the_turn_listing_shows_a_share_and_labels_an_allocated_one(tmp_path):
    docs = [_record("sess", cost=0.10),
            _record("sess:t1", share=0.024, turn=1, parent="sess"),
            _record("sess:t2", share=0.036, turn=2, parent="sess", allocation="token-weighted")]
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(d) for d in docs) + "\n", encoding="utf-8")
    book_path = tmp_path / "b.json"
    book_path.write_text(json.dumps(BOOK), encoding="utf-8")
    out = io.StringIO()
    cli.main(["turns", "sess", "--tz", "utc", "--price-book", str(book_path), str(path)],
             out=out)
    text = out.getvalue()
    assert "share $0.0240 m" in text and "share $0.0360 m alloc." in text


def test_the_turn_listing_shows_an_older_cost_usd_on_a_child_as_in_parent(tmp_path):
    old = _record("sess:t1", turn=1, parent="sess")
    old["cost_usd"] = 9.0
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(d) for d in (_record("sess", cost=0.10), old)) + "\n",
                    encoding="utf-8")
    book_path = tmp_path / "b.json"
    book_path.write_text(json.dumps(BOOK), encoding="utf-8")
    out = io.StringIO()
    cli.main(["turns", "sess", "--tz", "utc", "--price-book", str(book_path), str(path)],
             out=out)
    line = next(ln for ln in out.getvalue().splitlines() if "in parent" in ln)
    assert "9.0" not in line and "share" not in line
    # ... and the README says so.
    readme = " ".join((Path(__file__).resolve().parent.parent / "MANUAL.md")
                      .read_text(encoding="utf-8").split())
    assert ("on a `cost_in_parent` record (this emitter never writes one) is shown in the "
            "`turns` listing as `in parent` (its figure is not printed)") in readme
    assert "older emitter" not in readme


def test_check_surfaces_the_record_notes(tmp_path):
    import io

    from test_viewer import write_jsonl

    from alr_emit.viewer import cli

    from alr_emit.validate import readable_record, validate_record

    ignored = _record("s:t1", share=0.02, turn=1, parent="s")
    ignored["parent_inclusion"] = "separate"            # a share that is not cost_in_parent
    # Invalid (the schema's const), and still read: a consumer ignores the share and
    # reports it (SPEC 2.2).
    assert validate_record(ignored)[0] is False
    assert readable_record(ignored) == (True, "")
    path = write_jsonl(tmp_path / "r.jsonl", [ignored])
    out = io.StringIO()
    assert cli.main(["check", str(path)], out=out) == 0
    assert "note: record " in out.getvalue()
    assert "cost_share_usd on a record that is not cost_in_parent: ignored" in out.getvalue()
