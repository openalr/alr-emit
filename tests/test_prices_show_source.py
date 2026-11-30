"""``alr prices show`` names the source kind of the book in use and its signing key's id.

The source is ``bundled``, ``stored`` or a per-run ``--price-book FILE``.
A signed book's key id is the first 16 hex digits of the SHA-256 of the
built-in public key's 32 raw bytes (``pricesig.key_id``); a per-run book
is ``unsigned``. A stored book with no ``.sig`` is never the book in use:
it is named as refused and not in use, beside the book that is. Every
line the command printed before stays. All stored books here are synthetic.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path

import pytest

import older_price_book
from alr_emit.viewer import cli, pricebook, pricesig

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
SIG = (VECTORS / "test-book.json.sig").read_bytes()
RFC_TEST_1_PUBLIC = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="
PRODUCTION_PUBLIC = "ezrKVhSePOyyCp9slkN+P8HHk03hAebP4+GfM0eJqpU="
PRODUCTION_ID = "ef70aea38947ec91"
RFC_TEST_1_ID = "21fe31dfa154a261"

BUNDLED_LINE = "source: bundled (shipped with this release)"
STORED_LINE = "source: stored (by alr prices update or alr prices import)"
FILE_LINE = "source: per-run --price-book FILE (for this run only, never stored)"
KEY_NOTE = ("(key id: the first 16 hex digits of the SHA-256 of the built-in public key's "
            "32 raw bytes)")
UNSIGNED_LINE = "signing key: unsigned"
FILE_UNSIGNED_LINE = ("signing key: unsigned (a --price-book file is used without a signature "
                      "check)")
NOT_VERIFIED_LINE = "signing key: not verified (its signature could not be checked again)"
REFUSED_PREFIX = "refused, not in use: "


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    return path


def _lines_today(book) -> list[str]:
    """The lines ``alr prices show`` printed before this change, for ``book``."""
    lines = [f"in use: {book.version}, published {book.published_at}, "
             f"{len(book.models)} models ({book.origin})", f"label: {book.label}"]
    return lines + [f"note: {note}" for note in book.notes]


def _without_new_lines(out: str) -> list[str]:
    return [line for line in out.splitlines()
            if not line.startswith(("source: ", "signing key: "))]


# ------------------------------------------------------------ the key id

def test_the_key_id_is_the_first_16_hex_digits_of_the_sha256_of_the_raw_key():
    assert pricesig.PRODUCTION_KEY == PRODUCTION_PUBLIC
    derived = hashlib.sha256(base64.b64decode(PRODUCTION_PUBLIC)).hexdigest()[:16]
    assert pricesig.key_id(PRODUCTION_PUBLIC) == derived == PRODUCTION_ID
    assert pricesig.key_id(RFC_TEST_1_PUBLIC) == RFC_TEST_1_ID
    with pytest.raises(pricesig.SignatureError):
        pricesig.key_id("not-a-key")


def test_verify_book_returns_the_key_that_verified(monkeypatch):
    other = base64.b64encode(bytes(range(32))).decode()
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (other, RFC_TEST_1_PUBLIC))
    assert pricesig.verify_book(BOOK, SIG, "b") == RFC_TEST_1_PUBLIC


# ------------------------------------------------------------ bundled, stored, per-run

def test_the_bundled_book_is_named_bundled_with_the_production_key_id():
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    bundled = pricebook.bundled_price_book()        # whatever book this release ships
    assert lines[0] == (f"in use: {bundled.version}, published {bundled.published_at}, "
                        f"{len(bundled.models)} models (bundled pricebook.json)")
    assert lines[1] == BUNDLED_LINE
    assert lines[2] == f"signing key: {PRODUCTION_ID} {KEY_NOTE}"
    # The bundled book is an alr-prices/0.3 book: its per-model metadata lines follow.
    meta = cli.model_metadata_lines(bundled)
    assert bundled.schema == "alr-prices/0.3" and meta
    shown = _without_new_lines(out)
    assert [line for line in shown if line not in meta] == _lines_today(bundled)
    assert [line for line in shown if line in meta] == meta


def test_a_stored_signed_book_is_named_stored_with_its_key_id(prices_dir, monkeypatch):
    older_price_book.use_older_bundled_book(monkeypatch, {})
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (RFC_TEST_1_PUBLIC,))
    (prices_dir / "alr-prices-2026-11-12.json").write_bytes(BOOK)
    (prices_dir / "alr-prices-2026-11-12.json.sig").write_bytes(SIG)
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    assert lines[0].startswith("in use: alr-prices/0.2 as of 2026-11-12, published "
                               "2026-11-12T00:00:00Z, ")
    assert lines[0].endswith(f"({prices_dir / 'alr-prices-2026-11-12.json'})")
    assert lines[1] == STORED_LINE
    assert lines[2] == f"signing key: {RFC_TEST_1_ID} {KEY_NOTE}"
    assert _without_new_lines(out) == _lines_today(pricebook.load_price_book())


def test_a_stored_unsigned_0_1_book_is_refused_and_not_in_use(prices_dir, monkeypatch):
    older_price_book.use_older_bundled_book(monkeypatch, {})
    data = older_price_book.book_data("2026-11-01", "alr-prices/0.1")
    stored = prices_dir / "alr-prices-2026-11-01.json"
    stored.write_bytes(json.dumps(data).encode("utf-8"))
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    # the book in use is the bundled one, newer stored book or not
    assert lines[0] == ("in use: alr-prices/0.2 as of 2026-10-12, published "
                        "2026-10-12T00:00:00Z, "
                        f"{len(pricebook.load_price_book().models)} models "
                        "(bundled pricebook.json)")
    assert lines[1] == BUNDLED_LINE
    assert UNSIGNED_LINE not in lines and STORED_LINE not in lines
    refused = [line for line in lines if line.startswith(REFUSED_PREFIX)]
    assert len(refused) == 1, out
    assert refused[0].startswith(f"{REFUSED_PREFIX}stored price book skipped, its signature "
                                 "is missing (UnsignedStoredBook in ")
    assert refused[0].endswith(f"{stored.name})")


def test_a_stored_book_whose_signature_cannot_be_checked_again_is_not_verified(
        prices_dir, monkeypatch):
    older_price_book.use_older_bundled_book(monkeypatch, {})
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (RFC_TEST_1_PUBLIC,))
    (prices_dir / "alr-prices-2026-11-12.json").write_bytes(BOOK)
    (prices_dir / "alr-prices-2026-11-12.json.sig").write_bytes(SIG)
    monkeypatch.setattr(pricebook, "signing_key_id", lambda book: None)
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    assert lines[1:3] == [STORED_LINE, NOT_VERIFIED_LINE]
    assert UNSIGNED_LINE not in lines


@pytest.mark.parametrize("with_sig", [False, True])
def test_a_per_run_price_book_is_named_per_run_and_unsigned(tmp_path, monkeypatch, with_sig):
    """A ``--price-book`` file is never checked against a signature, even with a ``.sig`` beside it."""
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (RFC_TEST_1_PUBLIC,))
    path = tmp_path / "mine.json"
    path.write_bytes(BOOK)
    if with_sig:
        (tmp_path / "mine.json.sig").write_bytes(SIG)
    code, out = run("prices", "show", "--price-book", str(path))
    assert code == 0, out
    lines = out.splitlines()
    assert lines[0].startswith("in use: alr-prices/0.2 as of 2026-11-12, ")
    assert lines[1:3] == [FILE_LINE, FILE_UNSIGNED_LINE]
    assert _without_new_lines(out) == _lines_today(pricebook.load_price_book(str(path)))


def test_the_loaders_name_each_source(prices_dir, tmp_path, monkeypatch):
    assert pricebook.bundled_price_book().source == "bundled"
    path = tmp_path / "mine.json"
    path.write_bytes(BOOK)
    assert pricebook.load_price_book(str(path)).source == "file"
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (RFC_TEST_1_PUBLIC,))
    (prices_dir / "alr-prices-2026-11-12.json").write_bytes(BOOK)
    (prices_dir / "alr-prices-2026-11-12.json.sig").write_bytes(SIG)
    assert [b.source for b in pricebook.stored_price_books()[0]] == ["stored"]


# ------------------------------------------------------------ help and the module usage

def test_help_and_usage_name_the_source_and_key_id(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["prices", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert ("which price book is in use, its source (bundled, stored or --price-book) and its "
            "signing key's id") in text
    usage = " ".join(cli.__doc__.split())
    assert ("alr prices show [--price-book FILE] (the book in use, its source: bundled, stored "
            "or --price-book, and its signing key's id)") in usage
    assert "first 16 lowercase hex digits of the SHA-256" in " ".join(pricesig.__doc__.split())
