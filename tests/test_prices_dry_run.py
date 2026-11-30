"""``alr prices update --dry-run``: every check ``update`` runs, and nothing stored.

The fetch is replaced by a table of served files (no network), or, for
the transport, the redirect rule and the fetch's size cap, served by the
loopback https server ``test_prices_update`` uses (a test CA). The signed
book is the format's test vector, trusted by replacing the built-in key
tuple, as ``test_prices_update`` does. "Nothing stored" is proved from the
file tree: every path under the test's directory, with each file's hash,
is the same before and after.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

import older_price_book
from alr_emit.viewer import cli, prices_update, pricesig
from alr_emit.viewer.pricebook import load_price_book

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
SIG = (VECTORS / "test-book.json.sig").read_bytes()
TAMPERED = (VECTORS / "test-book-tampered.json").read_bytes()
RFC_TEST_1_PUBLIC = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="
URL = "https://prices.example.test/prices/v2/latest.json"

AVAILABLE_LINE = ("available: alr-prices/0.2 as of 2026-11-12, published 2026-11-12T00:00:00Z "
                  f"({URL})")
IN_USE_BUNDLED_LINE = ("in use: alr-prices/0.2 as of 2026-10-12, published 2026-10-12T00:00:00Z "
                       "(bundled pricebook.json)")
WOULD_STORE_LINE = ("dry run: nothing stored; without --dry-run, the book as of 2026-11-12 "
                    "would be stored")
CURRENT_LINE = "dry run: nothing stored; the book in use is already current"


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    monkeypatch.delenv("ALR_EMIT_PRICES_URL", raising=False)
    older_price_book.use_older_bundled_book(monkeypatch, globals())
    return path


@pytest.fixture
def trusted(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (RFC_TEST_1_PUBLIC,))


@pytest.fixture
def served(monkeypatch):
    """Replace the fetch with a table of served files; ``served.calls`` lists each URL asked for."""
    site = _Site()

    def fake_fetch(url, limit=None):
        site.calls.append(url)
        prices_update.check_url(url)
        if url not in site.table:
            raise prices_update.UpdateRefused(f"could not fetch {url} (HTTP Error 404)")
        return site.table[url]

    monkeypatch.setattr(prices_update, "fetch", fake_fetch)
    return site


class _Site:
    def __init__(self):
        self.table: dict[str, bytes] = {}
        self.calls: list[str] = []

    def serve(self, url=URL, book=BOOK, sig=SIG):
        self.table[url] = book
        if sig is not None:
            self.table[url + ".sig"] = sig
        return url


def tree(root: Path) -> dict[str, str]:
    """Every path under ``root``: a directory as ``dir``, a file as its SHA-256."""
    found = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        found[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _stored_01(prices_dir, as_of, signed=False):
    """A stored 0.1 book; with ``signed``, its ``.sig`` (the test key) beside it.

    A stored book with no ``.sig`` is never the book in use.
    """
    book = older_price_book.book_data(as_of, "alr-prices/0.1")
    book.update(published_at=f"{as_of}T00:00:00Z")
    body = json.dumps(book).encode("utf-8")
    prices_dir.mkdir(parents=True, exist_ok=True)
    (prices_dir / f"alr-prices-{as_of}.json").write_bytes(body)
    if signed:
        (prices_dir / f"alr-prices-{as_of}.json.sig").write_bytes(
            older_price_book.sign_with_test_key(body))


# ------------------------------------------------------------ a newer book: shown, not stored

def test_dry_run_shows_the_book_available_against_the_one_in_use_and_stores_nothing(
        trusted, served, prices_dir, tmp_path):
    before, in_use = tree(tmp_path), load_price_book().version
    code, out = run("prices", "update", "--dry-run", "--url", served.serve())
    assert code == 0, out
    assert out.splitlines() == [AVAILABLE_LINE, IN_USE_BUNDLED_LINE, WOULD_STORE_LINE]
    assert served.calls == [URL, URL + ".sig"]          # the same two fetches as update
    assert not prices_dir.exists()                      # no directory created
    assert tree(tmp_path) == before                     # no file written anywhere
    assert load_price_book().version == in_use          # the book in use is unchanged


def test_dry_run_leaves_a_store_with_an_unsigned_book_byte_for_byte(trusted, served, prices_dir,
                                                                    tmp_path):
    """An unsigned stored book is not in use: the dry run compares with the bundled one."""
    _stored_01(prices_dir, "2026-11-01")
    before = tree(tmp_path)
    assert before == {"stored-prices": "dir",
                      "stored-prices/alr-prices-2026-11-01.json": before[
                          "stored-prices/alr-prices-2026-11-01.json"]}
    code, out = run("prices", "update", "--dry-run", "--url", served.serve())
    assert code == 0, out
    assert out.splitlines() == [AVAILABLE_LINE, IN_USE_BUNDLED_LINE, WOULD_STORE_LINE]
    assert tree(tmp_path) == before
    assert load_price_book().as_of == "2026-10-12"


def test_dry_run_leaves_a_signed_stored_book_in_use_byte_for_byte(trusted, served, prices_dir,
                                                                  tmp_path):
    _stored_01(prices_dir, "2026-11-01", signed=True)
    before = tree(tmp_path)
    assert sorted(before) == ["stored-prices", "stored-prices/alr-prices-2026-11-01.json",
                              "stored-prices/alr-prices-2026-11-01.json.sig"]
    code, out = run("prices", "update", "--dry-run", "--url", served.serve())
    assert code == 0, out
    assert out.splitlines()[1] == (
        "in use: alr-prices/0.1 as of 2026-11-01, published 2026-11-01T00:00:00Z "
        f"({prices_dir / 'alr-prices-2026-11-01.json'})")
    assert out.splitlines()[2] == WOULD_STORE_LINE
    assert tree(tmp_path) == before
    assert load_price_book().as_of == "2026-11-01"


def test_the_same_run_without_dry_run_stores_the_book(trusted, served, prices_dir):
    """The control: the book the dry run reported is the book update stores."""
    url = served.serve()
    assert run("prices", "update", "--dry-run", "--url", url)[0] == 0
    assert not prices_dir.exists()
    assert run("prices", "update", "--url", url)[0] == 0
    assert sorted(p.name for p in prices_dir.iterdir()) == [
        "alr-prices-2026-11-12.json", "alr-prices-2026-11-12.json.sig"]


def test_dry_run_with_the_same_signed_book_stored_says_already_current(trusted, served,
                                                                      prices_dir, tmp_path):
    prices_dir.mkdir()
    (prices_dir / "alr-prices-2026-11-12.json").write_bytes(BOOK)
    (prices_dir / "alr-prices-2026-11-12.json.sig").write_bytes(SIG)
    before = tree(tmp_path)
    code, out = run("prices", "update", "--dry-run", "--url", served.serve())
    assert code == 0, out
    assert out.splitlines()[0] == AVAILABLE_LINE
    assert out.splitlines()[2] == CURRENT_LINE
    assert tree(tmp_path) == before


def test_dry_run_with_an_unsigned_stored_book_of_the_same_date_would_store_the_book(
        trusted, served, prices_dir, tmp_path):
    """The unsigned stored book is not in use, so the served one is newer than the bundled one."""
    _stored_01(prices_dir, "2026-11-12")
    before = tree(tmp_path)
    code, out = run("prices", "update", "--dry-run", "--url", served.serve())
    assert code == 0, out
    assert out.splitlines() == [AVAILABLE_LINE, IN_USE_BUNDLED_LINE, WOULD_STORE_LINE]
    assert tree(tmp_path) == before


# ------------------------------------------------------------ refusals: as update reports them

def _both(capsys, *argv):
    """``argv`` run as ``update`` and as ``update --dry-run``: each one's exit status and stderr."""
    results = []
    for extra in ([], ["--dry-run"]):
        code, out = run("prices", "update", *extra, *argv)
        results.append((code, out, capsys.readouterr().err))
    return results


@pytest.mark.parametrize("case", ["bad-signature", "older-than-a-signed-stored-book", "http-url",
                                  "missing-sig"])
def test_a_refusal_is_reported_as_update_reports_it(trusted, served, prices_dir, tmp_path,
                                                     capsys, case):
    url = URL
    if case == "bad-signature":
        served.serve(book=TAMPERED)
    elif case == "older-than-a-signed-stored-book":
        served.serve()
        _stored_01(prices_dir, "2026-12-01", signed=True)
    elif case == "http-url":
        url = "http://prices.example.test/latest.json"
        served.serve(url)
    else:
        served.serve(sig=None)
    before = tree(tmp_path)
    (code, out, err), (dry_code, dry_out, dry_err) = _both(capsys, "--url", url)
    assert code == dry_code == 1
    assert out == dry_out == ""
    assert dry_err == err and "nothing stored" in err, (err, dry_err)
    assert tree(tmp_path) == before
    if case == "http-url":
        assert served.calls == []                       # a refused URL is never fetched


def test_a_newer_unsigned_stored_book_does_not_make_the_served_book_older(
        trusted, served, prices_dir, tmp_path):
    """Not in use, an unsigned stored book cannot refuse a signed book as older."""
    served.serve()
    _stored_01(prices_dir, "2026-12-01")
    before = tree(tmp_path)
    code, out = run("prices", "update", "--dry-run", "--url", URL)
    assert code == 0, out
    assert out.splitlines() == [AVAILABLE_LINE, IN_USE_BUNDLED_LINE, WOULD_STORE_LINE]
    assert tree(tmp_path) == before


def test_dry_run_over_the_size_cap_is_refused(trusted, served, prices_dir, tmp_path, capsys,
                                              monkeypatch):
    served.serve()
    monkeypatch.setattr(pricesig, "PRICE_BOOK_MAX_BYTES", 100)
    before = tree(tmp_path)
    code, _ = run("prices", "update", "--dry-run", "--url", URL)
    err = capsys.readouterr().err
    assert code == 1 and "larger than 100 bytes" in err and "nothing stored" in err, err
    assert tree(tmp_path) == before


# ------------------------------------------------------------ a URL with userinfo and a query

# synthetic markers, built from parts so no line holds a credential-shaped URL whole
WHO = "zqxwho" + ":" + "zqxwhat"
ASK = "zqxask=zqxval"


def test_dry_run_hides_userinfo_and_query_and_fetches_the_sig_update_fetches(
        trusted, served, prices_dir, tmp_path, capsys):
    url = f"https://{WHO}@prices.example.test/prices/v2/latest.json?{ASK}"
    sig = prices_update.sig_url(url)
    assert sig == f"https://{WHO}@prices.example.test/prices/v2/latest.json.sig?{ASK}"
    served.table[url] = BOOK
    served.table[sig] = SIG
    before = tree(tmp_path)
    code, out = run("prices", "update", "--dry-run", "--url", url)
    err = capsys.readouterr().err
    assert code == 0, (out, err)
    assert out.splitlines() == [
        "available: alr-prices/0.2 as of 2026-11-12, published 2026-11-12T00:00:00Z "
        "(https://prices.example.test/prices/v2/latest.json)",
        IN_USE_BUNDLED_LINE, WOULD_STORE_LINE]
    for marker in ("zqxwho", "zqxwhat", "zqxask", "zqxval"):
        assert marker not in out and marker not in err, (out, err)
    assert tree(tmp_path) == before
    dry_calls = list(served.calls)
    served.calls.clear()
    assert run("prices", "update", "--url", url)[0] == 0      # update itself, for the URLs
    assert dry_calls == served.calls == [url, sig]


# ------------------------------------------------------------ over a real https server on this machine

@pytest.fixture
def https_site(tmp_path, monkeypatch):
    """The loopback https server ``test_prices_update`` uses (a test CA); the real fetch.
    Its "localhost" is looked up as only the address the server listens on, as there."""
    from test_prices_update import LB, _https_site, _localhost_is_only

    servers = []

    def make(redirects=None):
        _localhost_is_only(monkeypatch, LB)
        (tmp_path / "tls").mkdir(exist_ok=True)
        server, client = _https_site(tmp_path / "tls", {
            "/prices/v2/latest.json": BOOK, "/prices/v2/latest.json.sig": SIG}, redirects or {})
        servers.append(server)
        monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener(client))
        return f"https://localhost:{server.server_address[1]}"

    yield make
    for server in servers:
        server.shutdown()
        server.server_close()


def test_the_local_https_sites_localhost_is_only_its_address(https_site):
    import socket
    from test_prices_update import LB

    https_site()
    found = {info[4][0] for info in socket.getaddrinfo("localhost", 443, 0, socket.SOCK_STREAM)}
    assert found == {LB}


def test_dry_run_over_a_local_https_server_stores_nothing(trusted, https_site, prices_dir,
                                                          tmp_path):
    base = https_site()
    url = f"{base}/prices/v2/latest.json"
    before = tree(tmp_path)                             # the test CA's files only
    code, out = run("prices", "update", "--dry-run", "--url", url)
    assert code == 0, out
    assert out.splitlines() == [
        f"available: alr-prices/0.2 as of 2026-11-12, published 2026-11-12T00:00:00Z ({url})",
        IN_USE_BUNDLED_LINE, WOULD_STORE_LINE]
    assert not prices_dir.exists()
    assert tree(tmp_path) == before


@pytest.mark.parametrize("location", [
    "http://localhost:PORT/prices/v2/latest.json",      # down to plain http, same host and port
    "https://localhost:1/prices/v2/latest.json",        # another port
])
def test_dry_run_refuses_a_redirect_off_https_or_the_origin(trusted, https_site, prices_dir,
                                                             capsys, location):
    base = https_site({"/moved.json": location})
    code, out = run("prices", "update", "--dry-run", "--url", f"{base}/moved.json")
    err = capsys.readouterr().err
    assert code == 1 and out == ""
    assert "refusing a redirect" in err and "nothing stored" in err, err
    assert not prices_dir.exists()


def test_dry_run_over_the_fetch_size_cap_is_refused_by_the_fetch(trusted, https_site,
                                                                  prices_dir, capsys,
                                                                  monkeypatch):
    base = https_site()
    monkeypatch.setattr(pricesig, "PRICE_BOOK_MAX_DOWNLOAD_BYTES", 100)
    url = f"{base}/prices/v2/latest.json"
    code, out = run("prices", "update", "--dry-run", "--url", url)
    err = capsys.readouterr().err
    assert code == 1 and out == ""
    assert f"{url} is larger than 100 bytes (the download limit, 8 MiB); nothing stored" in err, err
    assert not prices_dir.exists()


# ------------------------------------------------------------ help and the module usage

def test_help_and_usage_name_dry_run(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["prices", "update", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "--dry-run" in text
    assert ("fetch and check the book as update does, show the version available against "
            "the one in use, and store nothing") in text
    assert "alr prices update [--url URL] [--dry-run]" in cli.__doc__
    assert "--dry-run checks the book and stores nothing" in " ".join(cli.__doc__.split())
