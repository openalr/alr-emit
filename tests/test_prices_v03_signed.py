"""Signed ``alr-prices/0.3`` books: stored, updated and priced.

Every book here is synthetic, built in the test from the 0.2 test
vector's entries and signed with the RFC 8032 TEST 1 key
(``older_price_book.sign_with_test_key``); the tests trust that key by
replacing the built-in key tuple.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

import older_price_book
from alr_emit.viewer import cli, prices_update, pricesig
from alr_emit.viewer.pricebook import load_price_book, parse_price_book, stored_price_books

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
TEST_KEY = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # RFC 8032 TEST 1, public
MODEL_C = {"vendor": "xai", "model": "test-model-c", "effective_from": "2026-01-01",
           "input": 4.0, "output": 20.0, "cache_read": None, "cache_write": None,
           "source_url": "https://example.invalid/c", "accessed": "2026-11-12",
           "verified_by": "test", "higher_tier_above_prompt_tokens": None}


def doc03(as_of="2026-11-12", published_at=None):
    """A 0.3 book: test-model-b is an alias of test-model-c, priced by its own entry."""
    doc = json.loads((VECTORS / "test-book.json").read_bytes())
    doc.update({"alr_schema": "alr-prices/0.3", "as_of": as_of,
                "published_at": published_at or f"{as_of}T00:00:00Z"})
    for entry in doc["entries"][:2]:
        entry["added"] = "2025-12-20"
    doc["entries"][1]["confirmed"] = "2026-11-10"
    doc["entries"][2].update({"added": "2026-05-01", "redirects_to": "test-model-c",
                              "note": "alias of test-model-c"})
    doc["entries"].append(dict(MODEL_C, added="2025-12-01"))
    return doc


def body(doc):
    return json.dumps(doc, indent=1).encode("utf-8")


def record(model, finished_at):
    return {"model": model, "tokens": {"input": 1_000_000}, "finished_at": finished_at}


@pytest.fixture(autouse=True)
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    monkeypatch.delenv("ALR_EMIT_PRICES_URL", raising=False)
    older_price_book.use_older_bundled_book(monkeypatch, globals())
    return path


@pytest.fixture
def test_key(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY,))


def _store(prices_dir, data, sig=None, name=None):
    name = name or f"alr-prices-{json.loads(data)['as_of']}.json"
    (prices_dir / name).write_bytes(data)
    (prices_dir / f"{name}.sig").write_bytes(
        sig if sig is not None else older_price_book.sign_with_test_key(data))
    return name


# ------------------------------------------------------------ an alias entry

def test_an_alias_is_priced_by_its_own_entry_never_its_target():
    book = parse_price_book(doc03(), "t")
    alias = book.models["test-model-b"]
    assert (alias["redirects_to"], alias["note"]) == ("test-model-c", "alias of test-model-c")
    assert book.estimate(record("test-model-b", "2026-07-01T00:00:00Z")).cost_usd == 1.0
    assert book.estimate(record("test-model-c", "2026-07-01T00:00:00Z")).cost_usd == 4.0
    # before the alias's own first period it has no rate, though its target has one
    assert book.estimate(record("test-model-b", "2026-05-31T23:59:59Z")) is None
    assert book.estimate(record("test-model-c", "2026-05-31T23:59:59Z")).cost_usd == 4.0


def test_a_signed_stored_0_3_book_with_an_alias_is_used(test_key, prices_dir):
    _store(prices_dir, body(doc03()))
    books, notes = stored_price_books()
    assert [b.schema for b in books] == ["alr-prices/0.3"] and notes == []
    book = load_price_book()
    assert book.as_of == "2026-11-12" and book.schema == "alr-prices/0.3"
    assert book.estimate(record("test-model-b", "2026-07-01T00:00:00Z")).cost_usd == 1.0
    assert book.estimate(record("x-ai/test-model-b", "2026-07-01T00:00:00Z")).cost_usd == 1.0


# ------------------------------------------------------------ a tampered book

def _tampered(data):
    """The same bytes with one rate changed: test-model-c's input, 4.0 to 0.4."""
    assert data.count(b'"input": 4.0') == 1
    return data.replace(b'"input": 4.0', b'"input": 0.4')


def test_a_tampered_0_3_book_under_its_original_sig_is_refused(test_key, prices_dir):
    good = body(doc03())
    sig = older_price_book.sign_with_test_key(good)
    assert parse_price_book(json.loads(_tampered(good)), "t").schema == "alr-prices/0.3"
    pricesig.verify_book(good, sig, "good")                     # the original verifies
    with pytest.raises(pricesig.SignatureError,
                       match="the signature does not verify with the price-book key "
                             "built into this release"):
        pricesig.verify_book(_tampered(good), sig, "tampered")
    with pytest.raises(prices_update.UpdateRefused, match="the signature does not verify"):
        prices_update.check(_tampered(good), sig, "tampered", load_price_book())


def test_a_stored_tampered_0_3_book_is_skipped_and_the_signed_one_used(test_key, prices_dir):
    good = body(doc03())
    _store(prices_dir, good)
    later = body(doc03("2026-11-19"))
    _store(prices_dir, _tampered(later), sig=older_price_book.sign_with_test_key(later))
    books, notes = stored_price_books()
    assert [(b.as_of, b.schema) for b in books] == [("2026-11-12", "alr-prices/0.3")]
    assert len(notes) == 1 and "alr-prices-2026-11-19.json" in notes[0]
    assert "its signature is not valid" in notes[0]
    assert load_price_book().as_of == "2026-11-12"


# ------------------------------------------------------------ a re-signed edition

URL = "https://prices.example.test/prices/v2/latest.json"


@pytest.fixture
def served(monkeypatch):
    """Replace the fetch with a table of served files (no network)."""
    table: dict[str, bytes] = {}

    def fake_fetch(url, limit=None):
        prices_update.check_url(url)
        return table[url]

    monkeypatch.setattr(prices_update, "fetch", fake_fetch)
    return table


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def _serve(table, data):
    table[URL] = data
    table[URL + ".sig"] = older_price_book.sign_with_test_key(data)


def _edition(as_of, published_at):
    """A later edition: the same entries and rates, with changed metadata."""
    doc = doc03(as_of, published_at)
    doc["entries"][0]["confirmed"] = "2026-11-18"           # on a past period
    doc["entries"][1]["confirmed"] = "2026-11-18"
    doc["entries"][2]["note"] = "alias of test-model-c; a changed note"
    doc["entries"][3]["deprecated"] = "2027-06-30"
    return doc


@pytest.mark.parametrize("as_of, published_at", [
    ("2026-11-12", "2026-11-12T06:00:00Z"),     # the same as_of, published later
    ("2026-11-19", None),                       # a later as_of
])
def test_update_takes_a_re_signed_0_3_edition_with_changed_metadata(
        test_key, served, prices_dir, as_of, published_at):
    _serve(served, body(doc03()))
    code, out = run("prices", "update", "--url", URL)
    assert code == 0 and "stored the price book as of 2026-11-12" in out
    first = load_price_book()
    assert first.schema == "alr-prices/0.3" and first.models["test-model-b"]["note"] == \
        "alias of test-model-c"

    _serve(served, body(_edition(as_of, published_at)))
    code, out = run("prices", "update", "--url", URL)
    assert code == 0 and f"stored the price book as of {as_of}" in out, out
    book = load_price_book()
    assert (book.as_of, book.schema) == (as_of, "alr-prices/0.3")
    assert [e["confirmed"] for _, e in book.periods["test-model-a"]] == ["2026-11-18"] * 2
    assert book.models["test-model-b"]["note"] == "alias of test-model-c; a changed note"
    assert book.models["test-model-c"]["deprecated"] == "2027-06-30"
    assert book.estimate(record("test-model-a", "2026-10-31T23:59:59Z")).cost_usd == 3.0


def test_the_newest_stored_0_3_edition_is_used(test_key, prices_dir):
    _store(prices_dir, body(doc03()))
    _store(prices_dir, body(_edition("2026-11-19", None)))
    books, notes = stored_price_books()
    assert sorted(b.as_of for b in books) == ["2026-11-12", "2026-11-19"] and notes == []
    book = load_price_book()
    assert book.as_of == "2026-11-19"
    assert book.models["test-model-c"]["deprecated"] == "2027-06-30"
