"""``alr-prices/0.3``: a 0.2 book with per-model metadata keys on each entry.

The books here are synthetic: the 0.2 test vector's entries, renamed to
0.3 and given metadata where a test needs it.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from alr_emit.viewer.pricebook import PriceBookError, newest, parse_price_book, read_price_book

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
TEST_BOOK_02 = (VECTORS / "test-book.json").read_bytes()


def doc03():
    doc = json.loads(TEST_BOOK_02)
    doc["alr_schema"] = "alr-prices/0.3"
    return doc


def book03(doc=None):
    return parse_price_book(doc if doc is not None else doc03(), "t")


def record(model="test-model-a", finished_at="2026-11-01T00:00:00Z"):
    return {"model": model, "tokens": {"input": 1_000_000}, "finished_at": finished_at}


def _refused(doc, match):
    with pytest.raises(PriceBookError, match=match):
        parse_price_book(doc, "t")


# ------------------------------------------------------------ the schema

def test_a_0_3_book_reads_with_the_0_2_rules():
    book = book03()
    assert book.schema == "alr-prices/0.3"
    assert book.version == "alr-prices/0.3 as of 2026-11-12"
    assert [s for s, _ in book.periods["test-model-a"]] == ["2026-01-01", "2026-11-01"]
    assert book.estimate(record(finished_at="2026-10-31T23:59:59Z")).cost_usd == 3.0
    assert book.estimate(record(finished_at="2026-11-01T00:00:00Z")).cost_usd == 2.0
    assert book.estimate(record(finished_at="2025-12-31T23:00:00Z")) is None
    assert book.estimate(record(finished_at=None)) is None


def test_the_0_2_and_0_1_books_still_load():
    assert read_price_book(TEST_BOOK_02, "t").schema == "alr-prices/0.2"
    doc = json.loads(TEST_BOOK_02)
    doc["alr_schema"] = "alr-prices/0.1"
    doc["entries"] = [dict(doc["entries"][0])]
    del doc["entries"][0]["effective_from"]
    assert parse_price_book(doc, "t").schema == "alr-prices/0.1"


@pytest.mark.parametrize("value", ["alr-prices/0.4", "alr-prices/0.30", "alr-prices/1.0", None])
def test_an_unknown_schema_is_still_refused(value):
    doc = doc03()
    doc["alr_schema"] = value
    _refused(doc, "not an alr-prices/0.3, alr-prices/0.2 or alr-prices/0.1 price book")


def test_the_schema_alias_is_refused_in_0_3():
    doc = doc03()
    doc["schema"] = doc.pop("alr_schema")
    _refused(doc, "an alr-prices/0.3 book names its schema in 'alr_schema' only; "
                  "the 'schema' key is not accepted")
    doc = doc03()
    doc["schema"] = "alr-prices/0.3"
    _refused(doc, "'schema' key is not accepted")


def test_0_3_still_requires_effective_from():
    doc = doc03()
    del doc["entries"][1]["effective_from"]
    _refused(doc, "'effective_from' is required")


def test_0_3_refuses_the_same_model_and_effective_from_twice():
    doc = doc03()
    doc["entries"][1]["effective_from"] = doc["entries"][0]["effective_from"]
    _refused(doc, "listed twice with effective_from 2026-01-01")


def test_0_3_refuses_one_model_with_two_vendors():
    doc = doc03()
    doc["entries"][1]["vendor"] = "xai"
    _refused(doc, "names vendor 'xai'; its other entries name 'anthropic'")


def test_0_3_ignores_unknown_keys_and_keeps_the_prefix_lookup():
    doc = doc03()
    doc["generator"] = {"anything": [1, 2]}
    doc["entries"][0]["cache_write_1h"] = 6.0
    book = book03(copy.deepcopy(doc))
    assert book.estimate(record("anthropic/test-model-a", "2026-10-31T23:59:59Z")).cost_usd == 3.0
    assert book.estimate(record("x-ai/test-model-a", "2026-11-01T00:00:00Z")) is None
    est = book.estimate(record("test-model-b", "2026-07-01T00:00:00Z"))
    assert est.cost_usd == 1.0 and est.lower_bound


def test_a_0_3_book_and_a_0_2_book_compete_by_as_of_then_published_at():
    later = doc03()
    later["published_at"] = "2026-11-12T00:00:01Z"
    assert newest([read_price_book(TEST_BOOK_02, "t"), book03(later)]).schema == "alr-prices/0.3"
    earlier = doc03()
    earlier["as_of"] = "2026-11-11"
    assert newest([book03(earlier), read_price_book(TEST_BOOK_02, "t")]).schema == "alr-prices/0.2"


# ------------------------------------------------------------ the metadata keys

METADATA = ("added", "confirmed", "deprecated", "redirects_to", "note")


def test_the_metadata_keys_are_kept_on_the_parsed_entry():
    doc = doc03()
    for entry in doc["entries"][:2]:
        entry["added"] = "2025-12-20"
    doc["entries"][0]["confirmed"] = None
    doc["entries"][1]["confirmed"] = "2026-11-10"
    doc["entries"][2].update({"added": "2026-05-01", "deprecated": "2026-12-31",
                              "redirects_to": "test-model-c", "note": "x" * 200})
    book = book03(doc)
    old, new = (e for _, e in book.periods["test-model-a"])
    assert (old["added"], old["confirmed"]) == ("2025-12-20", None)
    assert (new["added"], new["confirmed"]) == ("2025-12-20", "2026-11-10")
    b = book.models["test-model-b"]
    assert (b["deprecated"], b["redirects_to"], b["note"]) == ("2026-12-31", "test-model-c",
                                                                "x" * 200)


def test_a_missing_metadata_key_reads_as_null():
    book = book03()
    for _, entry in [p for periods in book.periods.values() for p in periods]:
        assert {key: entry[key] for key in METADATA} == dict.fromkeys(METADATA)


def test_a_0_2_entry_is_left_as_it_was():
    doc = json.loads(TEST_BOOK_02)
    doc["entries"][0]["note"] = None                # unchecked in 0.2: an unknown key
    doc["entries"][0]["added"] = 7
    entry = parse_price_book(doc, "t").periods["test-model-a"][0][1]
    assert entry["note"] is None and entry["added"] == 7 and "deprecated" not in entry


@pytest.mark.parametrize("key, value, match", [
    ("added", "2026-13-01", "'added' must be a date, YYYY-MM-DD, or null"),
    ("added", "2026-11-01T00:00:00Z", "'added' must be a date, YYYY-MM-DD, or null"),
    ("added", 20261101, "'added' must be a date, YYYY-MM-DD, or null"),
    ("confirmed", "2026-02-30", "'confirmed' must be a date, YYYY-MM-DD, or null"),
    ("confirmed", "", "'confirmed' must be a date, YYYY-MM-DD, or null"),
    ("confirmed", True, "'confirmed' must be a date, YYYY-MM-DD, or null"),
    ("deprecated", "2026-12-31\n", "'deprecated' must be a date, YYYY-MM-DD, or null"),
    ("deprecated", ["2026-12-31"], "'deprecated' must be a date, YYYY-MM-DD, or null"),
    ("redirects_to", 3, "'redirects_to' must be a model id or null"),
    ("redirects_to", {"model": "test-model-c"}, "'redirects_to' must be a model id or null"),
    ("note", ["text"], "'note' must be text or null"),
])
def test_a_metadata_key_of_the_wrong_type_or_shape_refuses_the_book(key, value, match):
    doc = doc03()
    doc["entries"][2][key] = value
    with pytest.raises(PriceBookError, match=match) as raised:
        parse_price_book(doc, "t")
    assert str(raised.value).startswith("t: entries[2]: model 'test-model-b': ")


@pytest.mark.parametrize("key, value", [("confirmed", None), ("deprecated", None),
                                        ("redirects_to", None), ("note", ""),
                                        ("deprecated", "2026-12-31")])
def test_a_null_or_well_formed_metadata_key_is_accepted(key, value):
    doc = doc03()
    doc["entries"][2][key] = value
    assert book03(doc).models["test-model-b"][key] == value


@pytest.mark.parametrize("key", METADATA)
def test_an_explicit_null_metadata_key_reads_as_null(key):
    doc = doc03()
    doc["entries"][2][key] = None
    entry = book03(doc).models["test-model-b"]
    assert key in entry and entry[key] is None


def test_an_empty_redirects_to_loads_and_reads_as_null():
    doc = doc03()
    doc["entries"][2]["redirects_to"] = ""
    entry = book03(doc).models["test-model-b"]
    assert "redirects_to" in entry and entry["redirects_to"] is None


def test_a_long_note_loads_and_the_book_still_prices():
    doc = doc03()
    for entry in doc["entries"]:
        entry["note"] = "n" * 201
    doc["entries"][0]["note"] = "a long note; " * 40
    book = book03(doc)
    assert book.models["test-model-b"]["note"] == "n" * 201
    assert book.periods["test-model-a"][0][1]["note"] == "a long note; " * 40
    assert book.estimate(record(finished_at="2026-10-31T23:59:59Z")).cost_usd == 3.0
    assert book.estimate(record(finished_at="2026-11-01T00:00:00Z")).cost_usd == 2.0


def test_the_rules_across_a_models_entries_are_left_to_the_generator():
    doc = doc03()
    doc["entries"][0].update({"added": "2025-12-20", "confirmed": "2026-11-10"})
    doc["entries"][1].update({"added": "2026-01-05", "confirmed": None})
    book = book03(doc)
    assert [e["added"] for _, e in book.periods["test-model-a"]] == ["2025-12-20", "2026-01-05"]


def test_metadata_never_changes_a_price():
    doc = doc03()
    for entry in doc["entries"]:
        entry.update({"added": "2025-01-01", "confirmed": "2026-11-10",
                      "deprecated": "2026-11-02", "note": "a note"})
    book = book03(doc)
    assert book.estimate(record(finished_at="2026-11-30T00:00:00Z")).cost_usd == 2.0
    assert book.estimate(record(finished_at="2026-10-31T23:59:59Z")).cost_usd == 3.0
