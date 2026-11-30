"""Stored price books are checked again when read: signatures, and an unsigned
book of any schema is skipped."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

import older_price_book
from alr_emit.viewer import cli, pricesig
from alr_emit.viewer.pricebook import bundled_price_book, load_price_book, stored_price_books

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
SIG = (VECTORS / "test-book.json.sig").read_bytes()
TAMPERED = (VECTORS / "test-book-tampered.json").read_bytes()
TEST_KEY = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # RFC 8032 TEST 1, public
SIGNED_NAME = "alr-prices-2026-11-12.json"


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    older_price_book.use_older_bundled_book(monkeypatch, globals())
    return path


@pytest.fixture
def test_key(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY,))


def _store(prices_dir, book=BOOK, sig=SIG, name=SIGNED_NAME):
    (prices_dir / name).write_bytes(book)
    if sig is not None:
        (prices_dir / f"{name}.sig").write_bytes(sig)


def _store_01(prices_dir, as_of, sig=None):
    book = older_price_book.book_data(as_of, "alr-prices/0.1")
    _store(prices_dir, json.dumps(book).encode("utf-8"), sig, f"alr-prices-{as_of}.json")


def _skipped(notes, name, match):
    assert len(notes) == 1 and notes[0].startswith("stored price book skipped")
    assert name in notes[0] and match in notes[0], notes


def test_a_signed_stored_0_2_book_is_used(test_key, prices_dir):
    _store(prices_dir)
    books, notes = stored_price_books()
    assert [b.as_of for b in books] == ["2026-11-12"] and notes == []
    assert load_price_book().schema == "alr-prices/0.2"


def test_a_stored_0_2_book_without_its_sig_is_skipped_and_named(test_key, prices_dir):
    _store(prices_dir, sig=None)
    books, notes = stored_price_books()
    assert books == []
    _skipped(notes, SIGNED_NAME, "its signature is missing")
    assert load_price_book().as_of == bundled_price_book().as_of
    out = run("prices", "show")[1]
    assert "stored price book skipped" in out and SIGNED_NAME in out


def test_a_stored_book_whose_sig_no_longer_verifies_is_skipped_and_named(test_key, prices_dir):
    _store(prices_dir, book=TAMPERED)
    books, notes = stored_price_books()
    assert books == []
    _skipped(notes, SIGNED_NAME, "its signature is not valid")
    assert load_price_book().as_of == bundled_price_book().as_of


def test_a_stored_book_whose_sig_is_malformed_is_skipped(test_key, prices_dir):
    _store(prices_dir, sig=SIG + b"second line\n")
    books, notes = stored_price_books()
    assert books == []
    _skipped(notes, SIGNED_NAME, "its signature is not valid")


def test_a_stored_book_signed_with_a_key_this_release_does_not_carry_is_skipped(prices_dir):
    _store(prices_dir)                      # the shipped key tuple holds no test key
    books, notes = stored_price_books()
    assert books == []
    _skipped(notes, SIGNED_NAME, "its signature is not valid")


def test_a_stored_0_1_book_with_no_sig_is_skipped_and_named(prices_dir):
    _store_01(prices_dir, "2099-11-01")      # far in the future: it would win if read
    books, notes = stored_price_books()
    assert books == []
    _skipped(notes, "alr-prices-2099-11-01.json", "its signature is missing")
    assert load_price_book().as_of == bundled_price_book().as_of
    # the per-run path for an unsigned book still reads it
    assert load_price_book(prices_dir / "alr-prices-2099-11-01.json").as_of == "2099-11-01"


def test_a_stored_0_1_book_with_a_sig_that_does_not_verify_is_skipped(test_key, prices_dir):
    _store_01(prices_dir, "2026-11-01", sig=SIG)
    books, notes = stored_price_books()
    assert books == []
    _skipped(notes, "alr-prices-2026-11-01.json", "its signature is not valid")


def test_the_newest_of_the_remaining_books_is_used(test_key, prices_dir):
    _store(prices_dir)                                              # signed 0.2, 2026-11-12
    _store_01(prices_dir, "2026-12-01")                             # unsigned 0.1, newer: skipped
    _store(prices_dir, book=TAMPERED.replace(b"2026-11-12", b"2099-01-01"),
           name="alr-prices-2099-01-01.json")                       # newest, but skipped
    books, notes = stored_price_books()
    assert sorted(b.as_of for b in books) == ["2026-11-12"]
    assert len(notes) == 2
    assert any("alr-prices-2099-01-01.json" in n and "its signature is not valid" in n
               for n in notes)
    assert any("alr-prices-2026-12-01.json" in n and "its signature is missing" in n
               for n in notes)
    assert load_price_book().as_of == "2026-11-12"


@pytest.mark.parametrize("suffix", [".bak", ".old", "~", ".json", ".sig.json"])
def test_a_signed_book_under_a_longer_name_is_not_read_as_a_stored_book(test_key, prices_dir,
                                                                       suffix):
    """Only the exact stored name is read: the whole name must match, not its start."""
    name = SIGNED_NAME + suffix
    _store(prices_dir, name=name)                   # with a valid signature beside it
    assert (prices_dir / f"{name}.sig").read_bytes() == SIG
    books, notes = stored_price_books()
    assert books == [] and notes == []
    assert load_price_book().as_of == bundled_price_book().as_of
    _store(prices_dir)                              # the stored name itself is read
    assert [b.as_of for b in stored_price_books()[0]] == ["2026-11-12"]
