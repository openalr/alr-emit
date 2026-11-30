"""``alr summary --by project|task|client|cost_center``: one row per record, split by turn shares.

Each record is in exactly one row of a reserved-key dimension: its value of that key as the
engine reads its effective tags (``resolve.reserved_tags``), ``(ambiguous)`` when it holds two
values (never split, never guessed) and ``(none)`` when it holds none. A turn's cost share is
booked under the turn's own value and taken off its session's (the same arithmetic as the tag
rows), so the rows still add up to the total, basis by basis, and no basis is ever summed into
another. The split itself is pinned in ``test_summary_taskshare.py``.
"""

from __future__ import annotations

import io
import json

import pytest

from alr_emit.record import TOKEN_KEYS, build_record
from alr_emit.viewer import cli
from alr_emit.viewer import render as render_mod
from alr_emit.viewer import summary as summary_mod
from alr_emit.viewer.corpus import build
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import DIMENSIONS, RESERVED_DIMENSIONS, summarize

from reserved_key_support import as_written_tags

BOOK = {"alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z", "entries": []}


def _record(request_id, *, cost=None, share=None, tags=(), turn=None, parent=None,
            basis="metered", tokens=None, **kw):
    doc = build_record(
        request_id=request_id, agent_id="agent-h", outcome="ok",
        finished_at="2026-10-23T10:20:00Z", emitted_at="2026-10-23T10:20:00Z",
        cost_usd=cost, pricing_source="harness_reported" if (cost or share) else "unknown",
        harness="acme-cli", cost_basis=basis, session_id="sess",
        tokens=tokens if tokens is not None else ({"input": 100, "output": 10} if turn else None),
        turn_index=turn, parent_request_id=parent,
        parent_inclusion="cost_in_parent" if parent else None,
        cost_share_usd=share, **kw)
    # a record FILE as any producer may have written it, two values of one reserved key included
    # (SPEC 2.3): build_record keeps one value per key, so the tags are set on the document
    doc.update(as_written_tags({"tags": list(tags)}))
    return doc


def _docs():
    """A record per case: values, an empty value, two values, no key, two bases, shares."""
    return [
        _record("r1", cost=1.0, tags=["project:alpha", "task:t1", "client:acme"],
                tokens={"input": 10, "output": 1}),
        _record("r2", cost=2.0, tags=["project:alpha", "cost_center:cc1"],
                tokens={"input": 20, "output": 2}),
        _record("r3", cost=0.5, basis="api-equivalent", tags=["project:alpha"],
                tokens={"input": 5, "output": 5}),
        _record("r4", cost=4.0, tags=["project:alpha", "project:beta", "task:t1"],
                tokens={"input": 40, "output": 4}),
        _record("r5", cost=8.0, tags=["free", "Project:upper"], tokens={"input": 80, "output": 8}),
        _record("r6", cost=0.25, tags=["project:"], tokens={"input": 1, "output": 1}),
        _record("r7", cost=16.0, basis=None, tags=["project:beta"], tokens={"input": 160, "output": 16}),
        # a session of 3.0 whose two turns state shares of it, under other projects
        _record("sess", cost=3.0, tags=["project:gamma"], tokens={"input": 0, "output": 0}),
        _record("sess:t1", share=1.25, turn=1, parent="sess", tags=["project:delta", "task:t2"]),
        _record("sess:t2", share=0.5, turn=2, parent="sess", tags=["project:alpha"]),
    ]


def _write(tmp_path, docs, name="r.jsonl"):
    path = tmp_path / name
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    return path


def _summary_json(paths, by, *extra):
    out = io.StringIO()
    assert cli.main(["summary", "--by", by, "--json", "--tz", "utc", *extra, *map(str, paths)], out=out) == 0
    return json.loads(out.getvalue())


def _summary_text(paths, by):
    out = io.StringIO()
    assert cli.main(["summary", "--by", by, "--tz", "utc", *map(str, paths)], out=out) == 0
    return out.getvalue()


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "b.json"
    path.write_text(json.dumps(BOOK), encoding="utf-8")
    return load_price_book(path)


def _costs(row):
    return {b: f["cost_usd"] for b, f in row["reported"].items()}


def test_the_five_reserved_keys_are_dimensions():
    assert RESERVED_DIMENSIONS == ("project", "task", "client", "cost_center", "work_type")
    assert DIMENSIONS[:5] == ("day", "model", "harness", "agent", "tag")
    assert DIMENSIONS[5:] == RESERVED_DIMENSIONS


def test_by_project_books_each_record_once_by_its_value(tmp_path):
    got = _summary_json([_write(tmp_path, _docs())], "project")
    assert got["by"] == "project"
    rows = {r["key"]: r for r in got["rows"]}
    assert set(rows) == {"alpha", "beta", "gamma", "delta", "", "(ambiguous)", "(none)"}
    assert rows["alpha"]["records"] == 4                      # r1 r2 r3 sess:t2
    # r1 + r2, and sess:t2's share 0.5; bases kept apart
    assert _costs(rows["alpha"]) == {"metered": 3.5, "api-equivalent": 0.5}
    assert rows["beta"]["records"] == 1 and _costs(rows["beta"]) == {"unstated": 16.0}
    assert rows["(ambiguous)"]["records"] == 1 and _costs(rows["(ambiguous)"]) == {"metered": 4.0}
    assert rows["(none)"]["records"] == 1 and _costs(rows["(none)"]) == {"metered": 8.0}   # Project: is not reserved
    assert rows[""]["records"] == 1 and _costs(rows[""]) == {"metered": 0.25}   # the tag project:
    # the rows that name no value come last (biggest first among them, as among the values)
    assert [r["key"] for r in got["rows"]][-2:] == ["(none)", "(ambiguous)"]


def test_a_turn_share_moves_to_its_own_value_as_on_the_tag_rows(tmp_path):
    """The session keeps the remainder on its own project; each turn's share is under the turn's
    own project; the reserved rows equal the tag rows of the same names."""
    paths = [_write(tmp_path, _docs())]
    rows = {r["key"]: r for r in _summary_json(paths, "project")["rows"]}
    assert _costs(rows["gamma"]) == {"metered": pytest.approx(3.0 - 1.25 - 0.5)}
    assert rows["gamma"]["remainder"] == {"metered": {"cost_usd": 1.25, "negative": False}}
    assert _costs(rows["delta"]) == {"metered": 1.25} and rows["delta"]["share_records"] == 1
    tag = {r["key"]: r for r in _summary_json(paths, "tag")["rows"]}
    for value in ("gamma", "delta", "alpha"):
        assert tag[f"project:{value}"]["reported"]["metered"]["cost_usd"] == pytest.approx(
            rows[value]["reported"]["metered"]["cost_usd"]), value
    tasks = {r["key"]: r for r in _summary_json(paths, "task")["rows"]}
    assert _costs(tasks["t2"]) == {"metered": 1.25}          # sess:t1's share is booked here
    assert tasks["t2"]["tokens"]["input"] == 100              # and its tokens, as for any dimension
    # the session has no task: its remainder (its cost less both shares) is in (none), beside
    # sess:t2's share, which has no task either
    assert tasks["(none)"]["remainder"]["metered"]["cost_usd"] == pytest.approx(3.0 - 1.25 - 0.5)


@pytest.mark.parametrize("by", RESERVED_DIMENSIONS)
def test_the_rows_add_up_to_the_total_basis_by_basis(tmp_path, by):
    """One row per record: records, requests, tokens, every basis's cost and the estimate sum to
    the total exactly (a share added and the share taken are the same number); the bookings sum
    to the total's plus one per share reported; no basis is ever summed into another."""
    got = _summary_json([_write(tmp_path, _docs())], by)
    total = got["total"]
    assert sum(r["records"] for r in got["rows"]) == total["records"] == 10
    assert sum(r["requests"] for r in got["rows"]) == total["requests"]
    for key in TOKEN_KEYS:
        assert sum(r["tokens"][key] for r in got["rows"]) == total["tokens"][key], key
    assert set(total["reported"]) == {"metered", "api-equivalent", "unstated"}
    shares = sum(r.get("share_records", 0) for r in got["rows"])
    assert shares == 2                                        # both turns' shares, every key
    for basis, fig in total["reported"].items():
        rows = [r["reported"][basis] for r in got["rows"] if basis in r["reported"]]
        assert sum(f["records"] for f in rows) == fig["records"] + (
            shares if basis == "metered" else 0), basis
        assert sum(f["cost_usd"] or 0.0 for f in rows) == pytest.approx(fig["cost_usd"], abs=1e-12), basis
    assert sum(r["estimate"]["cost_usd"] for r in got["rows"]) == pytest.approx(total["estimate"]["cost_usd"])
    assert total == _summary_json([tmp_path / "r.jsonl"], "day")["total"]   # the total is every dimension's


@pytest.mark.parametrize("by", RESERVED_DIMENSIONS)
def test_the_json_has_the_shape_of_every_other_dimension(tmp_path, by):
    paths = [_write(tmp_path, _docs())]
    got, model = _summary_json(paths, by), _summary_json(paths, "model")
    assert set(got) == set(model) and got["by"] == by
    plain = set(model["rows"][0])
    # a row that a share moved also holds, as a tag row does, share_records and remainder (and
    # share_allocation for an allocated share)
    optional = {"share_records", "remainder", "share_allocation"}
    assert all(plain <= set(r) <= plain | optional for r in got["rows"]), by
    assert any("share_records" in r for r in got["rows"]), by
    assert {k: v for k, v in got.items() if k not in ("by", "rows")} == \
           {k: v for k, v in model.items() if k not in ("by", "rows")}


def test_each_record_is_in_the_row_keys_for_gives_it():
    record = {"tags": ["project:a", "project:b", "task:x", "client:"]}
    assert summary_mod.keys_for(record, "project", "utc") == ["(ambiguous)"]
    assert summary_mod.keys_for(record, "task", "utc") == ["x"]
    assert summary_mod.keys_for(record, "client", "utc") == [""]
    assert summary_mod.keys_for(record, "cost_center", "utc") == ["(none)"]
    assert summary_mod.keys_for({"tags": None}, "project", "utc") == ["(none)"]
    # the effective tags passed in win over the record's own
    assert summary_mod.keys_for(record, "project", "utc", ["project:c"]) == ["c"]


def test_the_human_table_is_like_the_other_dimensions(tmp_path):
    text = _summary_text([_write(tmp_path, _docs())], "project")
    lines = text.splitlines()
    assert lines[0].split()[:2] == ["project", "records"]
    assert "metered" in lines[0] and "api-equiv" in lines[0] and "unstated" in lines[0]
    first = [line.split()[0] for line in lines[2:] if line.strip() and not line.startswith("-")]
    assert '""' in first and "(ambiguous)" in first and "(none)" in first and "total" in first
    assert "Each record counts once, in the row of its project value" in text
    assert "Split by turn shares" in text and "By record, before shares" not in text
    assert "A record with several tags counts in each tag's row" not in text


def test_a_hostile_value_is_text_in_the_table_and_data_in_the_json(tmp_path, book):
    """The record loader refuses such tags (the schema pattern), so they are put in the engine's
    effective tags directly: the human table shows every control and bidi character as '?' and
    markup as itself; the JSON carries each value as data, escaped by the encoder."""
    bidi, bell, nul = chr(0x202E), chr(7), chr(0)
    hostile = {"project": "p" + bidi + "x", "task": "t" + bell + "\n" + nul,
               "client": "<b onmouseover=x>", "cost_center": "c" * 3000}
    corpus = build([("mem:1", _record("h1", cost=1.0, tokens={"input": 1, "output": 1}))])
    alr_id = corpus.current_records()[0]["alr_id"]
    corpus.tags[alr_id] = [f"{k}:{v}" for k, v in hostile.items()]
    shown = {"project": "p?x", "task": "t???", "client": "<b onmouseover=x>", "cost_center": "c" * 3000}
    for by, value in hostile.items():
        summary = summarize(corpus, by, book, tz="utc")
        assert [r.key for r in summary.rows] == [value], by
        lines = render_mod.summary_lines(summary, corpus, 0)
        text = "\n".join(lines)
        assert not any(ch in line for line in lines for ch in (bidi, bell, nul, "\n")), by
        assert lines[2].startswith(shown[by] + "  "), by   # its own row, the value as plain text
        encoded = json.dumps([r.as_dict() for r in summary.rows])   # as the CLI writes it: ASCII
        assert json.loads(encoded)[0]["key"] == value, by
        assert not any(ch in encoded for ch in (bidi, bell, nul, "\n")), by
        assert "total" in text, by


def test_a_hostile_tag_in_a_file_is_refused_and_forms_no_row(tmp_path):
    """Through the loader, a tag outside the schema pattern refuses its record: it is a problem,
    never a row of any reserved key."""
    good = _record("g1", cost=1.0, tags=["project:ok"], tokens={"input": 1, "output": 1})
    bad = []
    for i, tag in enumerate(["project:a" + chr(0x202E), "project:<i>", "project:" + "p" * 3000,
                             "task:x" + chr(0)]):
        doc = _record(f"b{i}", cost=1.0, tokens={"input": 1, "output": 1})
        doc["tags"] = [tag]
        bad.append(doc)
    paths = [_write(tmp_path, [good, *bad])]
    for by in RESERVED_DIMENSIONS:
        got = _summary_json(paths, by)
        assert got["total"]["records"] == 1, by
        assert len(got["problems"]) == 4, by
        assert {r["key"] for r in got["rows"]} == ({"ok"} if by == "project" else {"(none)"}), by
