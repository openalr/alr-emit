"""The published ``alr-prices/0.3`` test vectors, read as a stored book.

tests/pricebook_vectors_0_3/ holds the format's three 0.3 vectors byte for
byte: test-book.json, its detached signature test-book.json.sig (made with
the RFC 8032 TEST 1 key) and test-book-tampered.json (one rate changed under
the same signature). Their generator omits a `redirects_to` that is not set,
so three of the four entries carry no `redirects_to` key at all; the reader
takes an absent key as no redirect. The explicit-null and empty
`redirects_to` cases stay in test_pricebook_v03.py.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from alr_emit.viewer import pricesig
from alr_emit.viewer.pricebook import read_price_book, read_stored_book

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors_0_3"
TEST_KEY = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # RFC 8032 TEST 1, public
SHA256 = {
    "test-book.json": "8f88986411c8bdae5c09d1aec8559039047b387131bc20d30d78202f6510d118",
    "test-book.json.sig": "9cfdd1f8179b06b381cade85fbba57d6bcaf753e48c84a1fd968435336d0e82c",
    "test-book-tampered.json": "544d1ac513f6e274b4208bf4ae1ac7aa57eb6b7fc8f7ece51da2d76de807de86",
}
STORED_NAME = "alr-prices-2026-11-19.json"


@pytest.fixture(autouse=True)
def test_key(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY,))


def _bytes(name: str) -> bytes:
    return (VECTORS / name).read_bytes()


def _stored(tmp_path: Path, book: str) -> Path:
    """The vector stored under the store's own name, its signature beside it."""
    path = tmp_path / STORED_NAME
    path.write_bytes(_bytes(book))
    (tmp_path / f"{STORED_NAME}.sig").write_bytes(_bytes("test-book.json.sig"))
    return path


def record(model: str, finished_at: str) -> dict:
    return {"model": model, "tokens": {"input": 1_000_000}, "finished_at": finished_at}


@pytest.mark.parametrize("name", sorted(SHA256))
def test_the_vectors_are_the_published_bytes(name):
    assert hashlib.sha256(_bytes(name)).hexdigest() == SHA256[name]


def test_the_generator_omits_an_unset_redirects_to():
    entries = json.loads(_bytes("test-book.json"))["entries"]
    absent = [e["model"] for e in entries if "redirects_to" not in e]
    assert absent == ["test-model-a", "test-model-a", "test-model-c"]
    assert [e.get("redirects_to") for e in entries if "redirects_to" in e] == ["test-model-c"]


def test_the_signed_vector_loads_and_an_absent_redirects_to_reads_as_no_redirect(tmp_path):
    book = read_stored_book(_stored(tmp_path, "test-book.json"))
    assert (book.schema, book.as_of) == ("alr-prices/0.3", "2026-11-19")
    entries = [(model, entry) for model, periods in sorted(book.periods.items())
               for _, entry in periods]
    redirects = [(model, entry["redirects_to"]) for model, entry in entries]
    assert redirects == [("test-model-a", None), ("test-model-a", None),
                         ("test-model-b", "test-model-c"), ("test-model-c", None)]
    for model, entry in entries:
        assert "redirects_to" in entry and "note" in entry, model
    assert book.models["test-model-c"]["note"] is None
    assert book.models["test-model-b"]["note"] == "redirected to test-model-c"
    # the prices are each entry's own; a redirect is never followed
    assert book.estimate(record("test-model-a", "2026-10-31T23:59:59Z")).cost_usd == 3.0
    assert book.estimate(record("test-model-a", "2026-11-01T00:00:00Z")).cost_usd == 2.0
    assert book.estimate(record("test-model-b", "2026-11-05T00:00:00Z")).cost_usd == 1.0
    assert book.estimate(record("test-model-c", "2026-11-05T00:00:00Z")).cost_usd == 1.0


def test_the_tampered_vector_under_the_same_signature_is_refused(tmp_path):
    tampered = _bytes("test-book-tampered.json")
    assert read_price_book(tampered, "t").schema == "alr-prices/0.3"   # it still parses
    pricesig.verify_book(_bytes("test-book.json"), _bytes("test-book.json.sig"), "good")
    with pytest.raises(pricesig.SignatureError,
                       match="the signature does not verify with the price-book key "
                             "built into this release"):
        pricesig.verify_book(tampered, _bytes("test-book.json.sig"), "tampered")
    with pytest.raises(pricesig.SignatureError):
        read_stored_book(_stored(tmp_path, "test-book-tampered.json"))
