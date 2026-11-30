"""``alr-prices/0.2``: dated price periods, chosen by the UTC date of ``finished_at``.

The test book is ``tests/pricebook_vectors/test-book.json``, a copy of the
format's published test vector.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from alr_emit.viewer.pricebook import (
    PriceBookError,
    newest,
    parse_price_book,
    pricing_day,
    read_price_book,
)

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
TEST_BOOK = (VECTORS / "test-book.json").read_bytes()
MILLION = {"input": 1_000_000}


def book02():
    return read_price_book(TEST_BOOK, "test-book.json")


def doc02():
    return json.loads(TEST_BOOK)


def doc01(as_of="2026-10-01", published_at=None, input_rate=7.0):
    return {
        "alr_schema": "alr-prices/0.1", "as_of": as_of,
        "published_at": published_at or f"{as_of}T00:00:00Z",
        "currency": "USD", "unit": "per_million_tokens",
        "entries": [{"vendor": "anthropic", "model": "test-model-a", "input": input_rate,
                     "output": 1.0, "cache_read": None, "cache_write": None,
                     "source_url": "https://example.invalid/a", "accessed": as_of,
                     "verified_by": "test", "higher_tier_above_prompt_tokens": None}],
    }


def record(model="test-model-a", finished_at="2026-11-01T00:00:00Z", tokens=None):
    out = {"model": model, "tokens": tokens or dict(MILLION)}
    if finished_at is not None:
        out["finished_at"] = finished_at
    return out


# ------------------------------------------------------------ the format note's test cases

def test_the_test_book_reads_as_0_2():
    book = book02()
    assert book.schema == "alr-prices/0.2"
    assert book.version == "alr-prices/0.2 as of 2026-11-12"
    assert sorted(book.models) == ["test-model-a", "test-model-b"]
    assert [s for s, _ in book.periods["test-model-a"]] == ["2026-01-01", "2026-11-01"]
    assert book.models["test-model-a"]["input"] == 2.0       # the newest period


@pytest.mark.parametrize("finished_at, cost", [
    ("2026-10-31T23:59:59Z", 3.0),
    ("2026-11-01T00:00:00Z", 2.0),
    ("2026-01-01T00:00:00Z", 3.0),          # the first period's own day
    ("2026-12-31T23:59:59Z", 2.0),
    ("2026-11-01T01:00:00+02:00", 3.0),     # 2026-10-31 23:00 in UTC
    ("2026-10-31T22:00:00-02:00", 2.0),     # 2026-11-01 00:00 in UTC
])
def test_a_record_is_priced_from_the_period_of_its_utc_finish_date(finished_at, cost):
    est = book02().estimate(record(finished_at=finished_at))
    assert est is not None and est.cost_usd == pytest.approx(cost) and not est.lower_bound


@pytest.mark.parametrize("finished_at", [
    "2025-12-31T23:00:00Z",                 # before the model's first period
    "2026-01-01T01:00:00+02:00",            # 2025-12-31 23:00 in UTC
    None,                                   # no finished_at
    "2026-11-01",                           # not a date-time
    "2026-11-01T00:00:00",                  # no offset
    "not a time",
    12345,
])
def test_a_record_before_the_first_period_or_with_no_readable_finish_has_no_rate(finished_at):
    assert book02().estimate(record(finished_at=finished_at)) is None


def test_test_model_b_is_a_lower_bound_with_a_tier_and_null_caches():
    book = book02()
    est = book.estimate(record("test-model-b", "2026-07-01T00:00:00Z"))
    assert est.cost_usd == pytest.approx(1.0) and est.lower_bound          # the tier
    est = book.estimate(record("test-model-b", "2026-07-01T00:00:00Z",
                               {"input": 1_000_000, "cache_read": 5, "cache_write": 5}))
    assert est.cost_usd == pytest.approx(1.0) and est.lower_bound
    assert book.estimate(record("test-model-b", "2026-05-31T23:59:59Z")) is None


def test_the_vendor_prefix_lookup_runs_per_period():
    book = book02()
    assert book.estimate(record("anthropic/test-model-a", "2026-10-31T23:59:59Z")).cost_usd == 3.0
    assert book.estimate(record("openrouter/anthropic/test-model-a",
                                "2026-11-01T00:00:00Z")).cost_usd == 2.0
    assert book.estimate(record("anthropic/test-model-a", "2025-12-31T23:00:00Z")) is None
    assert book.estimate(record("x-ai/test-model-a", "2026-11-01T00:00:00Z")) is None
    assert book.estimate(record("x-ai/test-model-b", "2026-07-01T00:00:00Z")).cost_usd == 1.0
    assert book.rates_on("anthropic/test-model-b", "2026-07-01") is None


def test_pricing_day_is_the_utc_date():
    assert pricing_day({"finished_at": "2026-11-01T01:00:00+02:00"}) == "2026-10-31"
    assert pricing_day({"finished_at": "2026-11-01T00:00:00Z"}) == "2026-11-01"
    assert pricing_day({}) is None and pricing_day({"finished_at": "x"}) is None


# ------------------------------------------------------------ 0.1 books still read

def test_a_0_1_book_is_effective_from_the_beginning_of_time():
    book = parse_price_book(doc01(), "old")
    assert book.schema == "alr-prices/0.1" and book.version == "alr-prices/0.1 as of 2026-10-01"
    for finished_at in ("1990-01-01T00:00:00Z", "2026-11-01T00:00:00Z", None, "unreadable"):
        assert book.estimate(record(finished_at=finished_at)).cost_usd == pytest.approx(7.0)


def test_the_0_1_alias_key_still_reads_in_0_1():
    doc = doc01()
    doc["schema"] = doc.pop("alr_schema")
    assert parse_price_book(doc, "old").schema == "alr-prices/0.1"


def test_a_0_1_book_still_refuses_a_model_listed_twice():
    doc = doc01()
    doc["entries"].append(dict(doc["entries"][0], effective_from="2026-11-01"))
    with pytest.raises(PriceBookError, match="listed twice"):
        parse_price_book(doc, "old")


@pytest.mark.parametrize("old_as_of, old_published, winner", [
    ("2026-11-13", None, "alr-prices/0.1"),                     # later as_of wins
    ("2026-11-11", None, "alr-prices/0.2"),
    ("2026-11-12", "2026-11-12T00:00:01Z", "alr-prices/0.1"),   # same as_of: later published_at
    ("2026-11-12", "2026-11-11T23:59:59Z", "alr-prices/0.2"),
])
def test_mixed_0_1_and_0_2_books_resolve_by_as_of_then_published_at(old_as_of, old_published,
                                                                    winner):
    old = parse_price_book(doc01(old_as_of, old_published), "old")
    assert newest([old, book02()]).schema == winner
    assert newest([book02(), old]).schema == winner


# ------------------------------------------------------------ 0.2 refusals (format section 2)

def _refused(doc, match):
    with pytest.raises(PriceBookError, match=match):
        parse_price_book(doc, "t")


def test_the_schema_alias_is_refused_in_0_2():
    doc = doc02()
    doc["schema"] = doc.pop("alr_schema")
    _refused(doc, "'schema' key is not accepted")
    doc = doc02()
    doc["schema"] = "alr-prices/0.2"
    _refused(doc, "'schema' key is not accepted")


def test_another_schema_is_refused():
    doc = doc02()
    doc["alr_schema"] = "alr-prices/0.4"
    _refused(doc, "not an alr-prices/0.3, alr-prices/0.2 or alr-prices/0.1 price book")


@pytest.mark.parametrize("value, match", [
    (None, "'effective_from' is required"),
    ("", "'effective_from' is required"),
    (20261101, "'effective_from' is required"),
    ("2026-13-01", "effective_from must be a date"),
    ("2026-02-30", "effective_from must be a date"),
    ("2026-11-01T00:00:00Z", "effective_from must be a date"),
    ("2026-11-1", "effective_from must be a date"),
    ("٢٠٢٦-11-01", "effective_from must be a date"),   # Arabic-Indic digits
    ("2026-11-01\n", "effective_from must be a date"),
])
def test_effective_from_is_required_and_checked_like_as_of(value, match):
    doc = doc02()
    if value is None:
        del doc["entries"][1]["effective_from"]
    else:
        doc["entries"][1]["effective_from"] = value
    _refused(doc, match)


def test_the_same_model_and_effective_from_twice_refuses_the_book():
    doc = doc02()
    doc["entries"][1]["effective_from"] = doc["entries"][0]["effective_from"]
    _refused(doc, "listed twice with effective_from 2026-01-01")


def test_one_model_with_two_vendors_refuses_the_book():
    doc = doc02()
    doc["entries"][1]["vendor"] = "xai"
    _refused(doc, "names vendor 'xai'; its other entries name 'anthropic'")


def test_unknown_keys_are_ignored_at_the_top_level_and_in_entries():
    doc = doc02()
    doc["generator"] = {"anything": [1, 2]}
    doc["entries"][0]["cache_write_1h"] = 6.0
    book = parse_price_book(copy.deepcopy(doc), "t")
    assert book.estimate(record(finished_at="2026-10-31T23:59:59Z")).cost_usd == 3.0


def test_entries_out_of_order_are_sorted_by_period():
    doc = doc02()
    doc["entries"].reverse()
    book = parse_price_book(doc, "t")
    assert [s for s, _ in book.periods["test-model-a"]] == ["2026-01-01", "2026-11-01"]
    assert book.models["test-model-a"]["input"] == 2.0
    assert book.estimate(record(finished_at="2026-10-31T23:59:59Z")).cost_usd == 3.0
