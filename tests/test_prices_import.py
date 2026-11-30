"""``alr prices import FILE [--sig SIGFILE]``: a signed book from a local file.

The same checks and the same store as ``alr prices update``; only the
fetch differs. The signed book is the format's published test vector,
signed with the RFC 8032 TEST 1 key, which the tests trust by replacing
the built-in key tuple.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

import older_price_book
from alr_emit.viewer import cli, pricebook, prices_update, pricesig
from alr_emit.viewer.pricebook import load_price_book

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
SIG = (VECTORS / "test-book.json.sig").read_bytes()
TAMPERED = (VECTORS / "test-book-tampered.json").read_bytes()
TEST_KEY = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # RFC 8032 TEST 1, public


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    older_price_book.use_older_bundled_book(monkeypatch, globals())
    return path


@pytest.fixture(autouse=True)
def no_fetch(monkeypatch):
    """An import never touches the network."""
    def refuse(url, limit=None):
        raise AssertionError(f"an import fetched {url}")
    monkeypatch.setattr(prices_update, "fetch", refuse)


@pytest.fixture
def test_key(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY,))


def _write(directory: Path, book=BOOK, sig=SIG, name="latest.json", sig_name=None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(book)
    if sig is not None:
        (directory / (sig_name or f"{name}.sig")).write_bytes(sig)
    return str(directory / name)


def _nothing_stored(prices_dir):
    return not prices_dir.exists() or list(prices_dir.iterdir()) == []


def _refused(prices_dir, capsys, *argv, match, unsigned_hint=True):
    code, _ = run(*argv)
    err = capsys.readouterr().err
    assert code == 1 and match in err and "nothing stored" in err, err
    assert ("--price-book FILE" in err) == unsigned_hint, err
    assert _nothing_stored(prices_dir)


def test_import_stores_a_signed_book_and_its_sig(test_key, tmp_path, prices_dir):
    path = _write(tmp_path / "mirror")
    code, out = run("prices", "import", path)
    assert code == 0 and "as of 2026-11-12" in out
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK
    assert (prices_dir / "alr-prices-2026-11-12.json.sig").read_bytes() == SIG
    assert load_price_book().as_of == "2026-11-12"


def test_import_takes_the_signature_from_sig(test_key, tmp_path, prices_dir):
    path = _write(tmp_path / "mirror", sig_name="detached.txt")
    code, _ = run("prices", "import", path, "--sig", str(tmp_path / "mirror" / "detached.txt"))
    assert code == 0
    assert (prices_dir / "alr-prices-2026-11-12.json.sig").read_bytes() == SIG


def test_an_unsigned_file_is_refused_naming_price_book(test_key, tmp_path, prices_dir, capsys):
    path = _write(tmp_path / "mirror", sig=None)
    _refused(prices_dir, capsys, "prices", "import", path, match="is not signed")


def test_a_wrongly_signed_file_is_refused_naming_price_book(test_key, tmp_path, prices_dir,
                                                            capsys):
    path = _write(tmp_path / "mirror", book=TAMPERED)
    _refused(prices_dir, capsys, "prices", "import", path, match="does not verify")


@pytest.mark.parametrize("book, sig, match", [
    (BOOK + b"\n", SIG, "does not verify"),                         # a trailing newline
    (BOOK, SIG.rstrip(b"\n").rstrip(b"="), "is not a signature"),   # padding removed
    (BOOK, SIG + b"second line\n", "is not a signature"),           # a second line
])
def test_the_format_notes_refusals_hold_for_import(test_key, tmp_path, prices_dir, capsys,
                                                    book, sig, match):
    path = _write(tmp_path / "mirror", book=book, sig=sig)
    _refused(prices_dir, capsys, "prices", "import", path, match=match)


def test_without_the_test_key_the_vector_book_is_refused(tmp_path, prices_dir, capsys):
    path = _write(tmp_path / "mirror")
    _refused(prices_dir, capsys, "prices", "import", path, match="does not verify")


def test_a_missing_book_is_refused(test_key, tmp_path, prices_dir, capsys):
    _refused(prices_dir, capsys, "prices", "import", str(tmp_path / "absent.json"),
             match="cannot read", unsigned_hint=False)


def test_a_book_over_the_size_cap_is_refused(test_key, tmp_path, prices_dir, capsys,
                                             monkeypatch):
    monkeypatch.setattr(pricesig, "PRICE_BOOK_MAX_BYTES", 100)
    path = _write(tmp_path / "mirror")
    _refused(prices_dir, capsys, "prices", "import", path, match="larger than 100 bytes",
             unsigned_hint=False)


def test_an_older_signed_book_is_refused_like_update(test_key, tmp_path, prices_dir, capsys,
                                                     monkeypatch):
    # the book in use, in the bundled book's place (an unsigned stored book is never used)
    book = older_price_book.book_data("2026-12-01", "alr-prices/0.1")
    in_use = pricebook.read_price_book(json.dumps(book), f"bundled {pricebook.BUNDLED}")
    monkeypatch.setattr(pricebook, "bundled_price_book", lambda: in_use)
    code, _ = run("prices", "import", _write(tmp_path / "mirror"))
    assert code == 1 and "older than the one in use" in capsys.readouterr().err
    assert not prices_dir.exists() or list(prices_dir.iterdir()) == []


def test_price_book_still_reads_an_unsigned_book_per_run(tmp_path, prices_dir):
    path = _write(tmp_path / "mine", book=TAMPERED, sig=None)
    code, out = run("prices", "show", "--price-book", path)
    assert code == 0 and "alr-prices/0.2 as of 2026-11-12" in out
    assert _nothing_stored(prices_dir)
