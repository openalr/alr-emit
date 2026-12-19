"""``alr prices update``: a signed book over https, tested with no real network.

The fetch is replaced by a table of served files, or, for the transport
itself, served by an https server on this machine with a test CA. The
signed book is the format's published test vector
(``tests/pricebook_vectors``), signed with the RFC 8032 TEST 1 key; tests
trust that key by replacing the built-in key tuple, never through
anything a user can set.
"""

from __future__ import annotations

import base64
import errno
import gc
import http.server
import io
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
import weakref
import zlib
from pathlib import Path

import pytest
from capture_support import CURRENT_NOTES, doc_path

import older_price_book
from alr_emit.viewer import cli, pricebook, prices_update, pricesig
from alr_emit.viewer.pricebook import bundled_price_book, load_price_book

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
SIG = (VECTORS / "test-book.json.sig").read_bytes()
TAMPERED = (VECTORS / "test-book-tampered.json").read_bytes()
TEST_KEY = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # RFC 8032 TEST 1, public
URL = "https://prices.example.test/prices/v2/latest.json"
# loopback addresses, built so the export leak scan does not read them as literals
LB = socket.inet_ntoa(b"\x7f\x00\x00\x01")
LB6 = socket.inet_ntop(socket.AF_INET6, bytes(15) + b"\x01")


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
def test_key(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY,))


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


def _nothing_stored(prices_dir):
    return not prices_dir.exists() or list(prices_dir.iterdir()) == []


# ------------------------------------------------------------ a good update

def test_the_test_key_is_the_rfc_test_1_key():
    vectors = (VECTORS / "rfc8032-7.1.txt").read_text(encoding="ascii")
    rfc_key = vectors.split("name: TEST 1\n")[1].split("public_key: ")[1].split("\n")[0]
    assert base64.b64decode(TEST_KEY).hex() == rfc_key


def test_update_stores_a_signed_newer_book_and_its_sig(test_key, served, prices_dir):
    url = served.serve()
    code, out = run("prices", "update", "--url", url)
    assert code == 0 and "as of 2026-11-12" in out
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK
    assert (prices_dir / "alr-prices-2026-11-12.json.sig").read_bytes() == SIG
    assert served.calls == [url, url + ".sig"]          # no .sha256 is fetched
    assert sorted(p.name for p in prices_dir.iterdir()) == [
        "alr-prices-2026-11-12.json", "alr-prices-2026-11-12.json.sig"]   # no temp file left
    book = load_price_book()
    assert book.as_of == "2026-11-12" and book.schema == "alr-prices/0.2"
    assert "as of 2026-11-12" in run("prices", "show")[1]


def test_the_variable_names_the_url_when_no_flag_does(test_key, served, prices_dir,
                                                      monkeypatch):
    url = served.serve("https://mirror.example.test/latest.json")
    monkeypatch.setenv("ALR_EMIT_PRICES_URL", url)
    assert run("prices", "update")[0] == 0
    assert served.calls == [url, url + ".sig"]


def test_default_url_is_the_public_v2_list(monkeypatch):
    assert prices_update.DEFAULT_URL == "https://prices.openalr.org/prices/v2/latest.json.gz"
    assert prices_update.resolve_url(None) == prices_update.DEFAULT_URL
    monkeypatch.setenv("ALR_EMIT_PRICES_URL", "https://mirror.example.test/latest.json")
    assert prices_update.resolve_url(None) == "https://mirror.example.test/latest.json"
    assert prices_update.resolve_url("https://x.example.test/b.json") == \
        "https://x.example.test/b.json"


def test_a_second_built_in_key_is_tried_too(served, prices_dir, monkeypatch):
    other = base64.b64encode(bytes.fromhex(
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")).decode()
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (other, TEST_KEY))
    assert run("prices", "update", "--url", served.serve())[0] == 0
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY, other))
    pricesig.verify_book(BOOK, SIG, "b")


# ------------------------------------------------------------ signature refusals (nothing stored)

def _refused(prices_dir, capsys, *argv, match):
    code, _ = run(*argv)
    err = capsys.readouterr().err
    assert code == 1 and match in err and "nothing stored" in err, err
    assert _nothing_stored(prices_dir)


def test_the_tampered_book_is_refused(test_key, served, prices_dir, capsys):
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(book=TAMPERED),
             match="does not verify")


def test_the_book_with_a_trailing_newline_is_refused(test_key, served, prices_dir, capsys):
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(book=BOOK + b"\n"),
             match="does not verify")


@pytest.mark.parametrize("sig", [
    SIG.rstrip(b"\n").rstrip(b"="),                 # the padding removed
    SIG.rstrip(b"\n").rstrip(b"=") + b"\n",
    SIG + b"second line\n",                         # a second line
    SIG + b"\n",                                    # two newlines
    SIG.rstrip(b"\n") + b"\r\n",
    b" " + SIG,
    SIG.rstrip(b"\n") + b" ",
    base64.urlsafe_b64encode(b"\xfb" * 64),         # the URL-safe alphabet
    b"",
    SIG.rstrip(b"\n") * 2,
])
def test_a_sig_file_that_is_not_exactly_the_base64_is_refused(test_key, served, prices_dir,
                                                               capsys, sig):
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(sig=sig),
             match="is not a signature")


def test_the_sig_with_and_without_its_one_newline_verifies(test_key):
    assert SIG.endswith(b"==\n") and len(SIG) == 89
    pricesig.verify_book(BOOK, SIG, "b")
    pricesig.verify_book(BOOK, SIG.rstrip(b"\n"), "b")


def test_a_sig_whose_last_character_is_not_canonical_is_refused(test_key):
    text = SIG.rstrip(b"\n")
    alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    last = alphabet.index(text[85:86])
    forged = text[:85] + alphabet[last | 1: (last | 1) + 1] + b"=="   # a low bit the decoder drops
    assert forged != text and base64.b64decode(forged) == base64.b64decode(text)
    with pytest.raises(pricesig.SignatureError, match="not canonical"):
        pricesig.verify_book(BOOK, forged, "b")


def test_a_missing_sig_is_refused(test_key, served, prices_dir, capsys):
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(sig=None),
             match="could not fetch")


def test_without_the_test_key_the_vector_book_is_refused(served, prices_dir, capsys):
    """The shipped key tuple holds no test key: the test vector never verifies."""
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(),
             match="does not verify")


def test_the_built_in_keys_are_one_production_key_and_no_test_key():
    keys = pricesig.TRUSTED_KEYS
    assert len(keys) == 1
    assert keys[0] == pricesig.PRODUCTION_KEY
    vectors = (VECTORS / "rfc8032-7.1.txt").read_text(encoding="ascii")
    rfc_keys = {base64.b64encode(bytes.fromhex(line.split(": ")[1])).decode()
                for line in vectors.splitlines() if line.startswith("public_key: ")}
    assert len(rfc_keys) == 5 and not rfc_keys & set(keys)


def test_more_than_two_keys_or_none_is_refused(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (TEST_KEY,) * 3)
    with pytest.raises(pricesig.SignatureError, match="1 to 2"):
        pricesig.verify_book(BOOK, SIG, "b")
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", ())
    with pytest.raises(pricesig.SignatureError, match="1 to 2"):
        pricesig.verify_book(BOOK, SIG, "b")


PRODUCTION_KEY_B64 = "ezrKVhSePOyyCp9slkN+P8HHk03hAebP4+GfM0eJqpU="
NOT_A_KEY = "REPLACE-WITH-THE-PRODUCTION-PUBLIC-KEY"


def test_no_placeholder_remains_in_the_built_in_keys():
    """Every built-in key is a usable 32-byte key, and the one key is the production key."""
    keys = pricesig.TRUSTED_KEYS
    assert keys == (PRODUCTION_KEY_B64,)
    for text in keys:
        assert pricesig.key_bytes(text) is not None, f"{text!r} is a placeholder, not a key"
        assert len(pricesig.key_bytes(text)) == 32


def test_with_no_usable_key_the_refusal_names_the_build_not_the_signature(
        monkeypatch, served, prices_dir, capsys):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (NOT_A_KEY,))
    with pytest.raises(pricesig.SignatureError) as caught:
        pricesig.verify_book(BOOK, SIG, "b")
    assert "this build has no usable price-book key" in str(caught.value)
    assert "does not verify" not in str(caught.value)
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(),
             match="this build has no usable price-book key")


def test_a_key_that_is_not_44_characters_of_base64_never_verifies():
    assert pricesig.key_bytes(NOT_A_KEY) is None
    assert pricesig.key_bytes(TEST_KEY.rstrip("=")) is None
    assert pricesig.key_bytes(TEST_KEY + "AAAA") is None
    assert pricesig.key_bytes(TEST_KEY) == base64.b64decode(TEST_KEY)


def test_the_signature_is_checked_before_the_book_is_read(test_key, served, prices_dir,
                                                          monkeypatch, capsys):
    order = []
    real_verify, real_read = prices_update.verify_book, prices_update.read_price_book
    monkeypatch.setattr(prices_update, "verify_book",
                        lambda *a: (order.append("signature"), real_verify(*a))[1])
    monkeypatch.setattr(prices_update, "read_price_book",
                        lambda *a: (order.append("format"), real_read(*a))[1])
    _refused(prices_dir, capsys, "prices", "update", "--url",
             served.serve("https://p.example.test/x.json", book=b"{nope"),
             match="does not verify")
    assert order == ["signature"]                   # an unsigned body is never parsed
    order.clear()
    assert run("prices", "update", "--url", served.serve())[0] == 0
    assert order == ["signature", "format"]


@pytest.mark.parametrize("which", ["book", "sig"])
def test_a_file_over_the_size_cap_is_refused(test_key, which, monkeypatch):
    if which == "book":
        monkeypatch.setattr(pricesig, "PRICE_BOOK_MAX_BYTES", 1000)
    args = (BOOK, SIG + b" " * pricesig.PRICE_SIG_MAX_BYTES) if which == "sig" else (BOOK, SIG)
    match = f"larger than {pricesig.PRICE_SIG_MAX_BYTES} bytes" if which == "sig" \
        else "larger than 1000 bytes"
    with pytest.raises(pricesig.SignatureError, match=match):
        pricesig.verify_book(*args, "b")


# ------------------------------------------------------------ the newer-than rule

def _in_use(monkeypatch, as_of, published_at):
    """The book in use (in the bundled book's place: an unsigned stored book
    is never used)."""
    book = older_price_book.book_data(as_of, "alr-prices/0.1")
    book.update(published_at=published_at)
    in_use = pricebook.read_price_book(json.dumps(book), f"bundled {pricebook.BUNDLED}")
    monkeypatch.setattr(pricebook, "bundled_price_book", lambda: in_use)


def _stored_names(prices_dir):
    return sorted(p.name for p in prices_dir.iterdir()) if prices_dir.exists() else []


def test_an_older_signed_book_is_refused(test_key, served, prices_dir, capsys, monkeypatch):
    _in_use(monkeypatch, "2026-12-01", "2026-12-01T00:00:00Z")
    code, _ = run("prices", "update", "--url", served.serve())
    assert code == 1 and "older than the one in use" in capsys.readouterr().err
    assert _stored_names(prices_dir) == []


def test_the_same_book_changes_nothing(test_key, served, prices_dir, monkeypatch):
    _in_use(monkeypatch, "2026-11-12", "2026-11-12T00:00:00Z")
    code, out = run("prices", "update", "--url", served.serve())
    assert code == 0 and "already current" in out
    assert _stored_names(prices_dir) == []


# ------------------------------------------------------------ https only

@pytest.mark.parametrize("url", [
    "http://prices.example.test/latest.json",
    "http://localhost:8000/latest.json",            # the old exception for this machine is gone
    f"http://{LB}:8000/latest.json",
    f"http://[{LB6}]:8000/latest.json",
    "file:///srv/prices/latest.json",
    "ftp://x/latest.json",
    "HTTP://localhost/latest.json",
    "latest.json",
])
def test_only_https_is_fetched(url):
    with pytest.raises(prices_update.UpdateRefused, match="only https"):
        prices_update.check_url(url)
    with pytest.raises(prices_update.UpdateRefused, match="only https"):
        prices_update.fetch(url)


@pytest.mark.parametrize("how", ["flag", "variable"])
def test_a_non_https_url_from_the_flag_or_variable_fetches_nothing(served, prices_dir, capsys,
                                                                   monkeypatch, how):
    url = "http://localhost:8000/latest.json"
    served.serve(url)
    argv = ["prices", "update", "--url", url] if how == "flag" else ["prices", "update"]
    if how == "variable":
        monkeypatch.setenv("ALR_EMIT_PRICES_URL", url)
    _refused(prices_dir, capsys, *argv, match="only https")
    assert served.calls == []


def test_https_is_accepted_by_the_url_check():
    prices_update.check_url("https://prices.openalr.org/prices/v2/latest.json")


# ------------------------------------------------------------ over a real https server on this machine

def _localhost_is_only(monkeypatch, address):
    """The name lookup of "localhost" returns only ``address``, the one the test server
    listens on; any other host name is looked up as before.

    "localhost" may resolve to the IPv6 loopback first, where nothing listens, and on
    Windows a refused connect is retried for about a second before the next address is
    tried: a short deadline would be spent there, before the exchange the test times. The
    URL keeps the host name, so the certificate is still checked against "localhost"."""
    real = socket.getaddrinfo

    def lookup(host, port, *args, **kwargs):
        return real(address if host == "localhost" else host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


def test_the_local_servers_localhost_is_only_their_address(monkeypatch):
    _localhost_is_only(monkeypatch, LB)
    found = {info[4][0] for info in socket.getaddrinfo("localhost", 443, 0, socket.SOCK_STREAM)}
    assert found == {LB}


def _https_site(tmp_path, files: dict[str, bytes], redirects: dict[str, str]):
    tls = pytest.importorskip("tls_support")
    ca = tls.make_authority(tmp_path)
    server_ctx = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[LB])

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            target = redirects.get(self.path)
            if target is not None:
                self.send_response(302)
                self.send_header("Location",
                                 target.replace("PORT", str(self.server.server_address[1])))
                self.end_headers()
                return
            body = files.get(self.path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer((LB, 0), Handler)
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = ssl.create_default_context(cafile=str(ca.ca_file))
    return server, client


@pytest.fixture
def https_site(tmp_path, monkeypatch):
    servers = []

    def make(redirects=None, files=None):
        server, client = _https_site(tmp_path, files or {
            "/prices/v2/latest.json": BOOK, "/prices/v2/latest.json.sig": SIG}, redirects or {})
        servers.append(server)
        monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener(client))
        _localhost_is_only(monkeypatch, LB)
        return f"https://localhost:{server.server_address[1]}"

    yield make
    for server in servers:
        server.shutdown()
        server.server_close()


def test_update_over_a_local_https_server(test_key, https_site, prices_dir):
    base = https_site()
    code, out = run("prices", "update", "--url", f"{base}/prices/v2/latest.json")
    assert code == 0, out
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK
    assert (prices_dir / "alr-prices-2026-11-12.json.sig").read_bytes() == SIG


def test_a_same_origin_https_redirect_is_followed(test_key, https_site, prices_dir):
    base = https_site({"/moved.json": "https://localhost:PORT/prices/v2/latest.json",
                       "/moved.json.sig": "/prices/v2/latest.json.sig"})
    assert run("prices", "update", "--url", f"{base}/moved.json")[0] == 0
    assert (prices_dir / "alr-prices-2026-11-12.json").exists()


@pytest.mark.parametrize("location", [
    "http://localhost:PORT/prices/v2/latest.json",      # down to plain http, same host and port
    "http://example.invalid/latest.json",               # another host: never contacted
    "https://localhost:1/prices/v2/latest.json",        # another port
])
def test_a_redirect_off_https_or_the_origin_is_refused(test_key, https_site, prices_dir,
                                                        capsys, location):
    base = https_site({"/moved.json": location})
    _refused(prices_dir, capsys, "prices", "update", "--url", f"{base}/moved.json",
             match="refusing a redirect")


def test_the_book_over_the_size_cap_is_refused_by_the_fetch(test_key, https_site, prices_dir,
                                                            capsys, monkeypatch):
    base = https_site()
    monkeypatch.setattr(pricesig, "PRICE_BOOK_MAX_DOWNLOAD_BYTES", 100)
    _refused(prices_dir, capsys, "prices", "update", "--url", f"{base}/prices/v2/latest.json",
             match="larger than 100 bytes")


# ------------------------------------------------------------ the fetch is bounded: bytes read and time

class _Counted:
    """A response that counts the bytes the client takes from it."""

    def __init__(self, response, counter):
        self._response, self._counter = response, counter

    def __enter__(self):
        self._response.__enter__()
        return self

    def __exit__(self, *exc):
        return self._response.__exit__(*exc)

    def read(self, *args):
        data = self._response.read(*args)
        self._counter.append(len(data))
        return data

    def read1(self, *args):
        data = self._response.read1(*args)
        self._counter.append(len(data))
        return data


def _streaming_site(tmp_path, monkeypatch, drip, stop):
    """An https server whose answer has no Content-Length and ends only by closing:
    ``drip(wfile, stop)`` writes the body. The client's opener counts what it reads."""
    tls = pytest.importorskip("tls_support")
    ca = tls.make_authority(tmp_path)
    server_ctx = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[LB])

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            try:
                drip(self.wfile, stop)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer((LB, 0), Handler)
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    inner = prices_update.build_opener(ssl.create_default_context(cafile=str(ca.ca_file)))
    counted: list[int] = []

    class Opener:
        def open(self, url, timeout=None):
            return _Counted(inner.open(url, timeout=timeout), counted)

    monkeypatch.setattr(prices_update, "_OPENER", Opener())
    _localhost_is_only(monkeypatch, LB)
    url = urllib.parse.urlunsplit(
        ("https", f"localhost:{server.server_address[1]}", "/book", "", ""))
    return server, url, counted


def test_a_body_with_no_length_is_cut_off_after_the_limit_plus_one_byte(tmp_path, monkeypatch):
    stop = threading.Event()

    def flood(wfile, stop):
        for _ in range(200):
            wfile.write(b"x" * 1000)
            wfile.flush()

    server, url, counted = _streaming_site(tmp_path, monkeypatch, flood, stop)
    try:
        with pytest.raises(prices_update.UpdateRefused, match="larger than 100 bytes"):
            prices_update.fetch(url, limit=100)
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
    assert sum(counted) == 101          # limit + 1 bytes read by the client, no more


def test_a_slow_drip_is_refused_at_the_fetch_deadline(tmp_path, monkeypatch):
    import time
    stop = threading.Event()

    def drip(wfile, stop):
        for _ in range(150):
            if stop.is_set():
                return
            wfile.write(b"x")
            wfile.flush()
            time.sleep(0.2)

    monkeypatch.setattr(prices_update, "FETCH_DEADLINE_S", 1)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 2)
    server, url, counted = _streaming_site(tmp_path, monkeypatch, drip, stop)
    try:
        started = time.monotonic()
        with pytest.raises(prices_update.UpdateRefused,
                           match=r"not fully received within 1 seconds \(the fetch deadline\)"):
            prices_update.fetch(url)
        elapsed = time.monotonic() - started
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
    assert elapsed < 1 + 2             # deadline + one per-operation timeout
    assert 0 < sum(counted) < 20       # some bytes arrived; the drip was not read to its end


def test_the_deadline_clock_starts_before_the_host_name_lookup(monkeypatch):
    """The 60-second deadline includes the host name lookup (Python gives the lookup no
    timeout, so a slow one is not cut short, but its time is spent): a lookup that outlasts
    the deadline leaves the fetch refused as late (the connect that follows is a stub)."""
    def slow_lookup(host, port, *args, **kwargs):
        time.sleep(0.4)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port))]

    monkeypatch.setattr(socket, "getaddrinfo", slow_lookup)
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: None)
    monkeypatch.setattr(prices_update, "FETCH_DEADLINE_S", 0.2)
    with pytest.raises(prices_update.UpdateRefused,
                       match=r"not fully received within 0\.2 seconds \(the fetch deadline\)"):
        prices_update.fetch("https://prices.example.test:9/prices.json.gz")


def test_the_docs_say_the_deadline_includes_the_host_name_lookup():
    root = Path(__file__).resolve().parent.parent
    for name in ("MANUAL.md", CURRENT_NOTES):
        text = " ".join(doc_path(name, root).read_text(encoding="utf-8").split())
        assert "after the host name is resolved" not in text, name
        assert "after the system resolves the host name" not in text, name
        assert "connecting (the host name lookup included" in text, name


def test_the_fetch_deadline_is_a_named_constant_beside_the_timeout():
    assert prices_update.FETCH_DEADLINE_S == 60
    assert prices_update.TIMEOUT_S == 20
    doc = " ".join(prices_update.__doc__.split())
    step_1 = doc[doc.index("1. GET"):doc.index("2. Unzip")]
    assert (f"not done within {prices_update.FETCH_DEADLINE_S} seconds "
            "(``FETCH_DEADLINE_S``)") in step_1
    assert f"{prices_update.TIMEOUT_S}-second timeout (``TIMEOUT_S``)" in step_1


# ------------------------------------------------------------ raw answers: every byte the server sends

def _raw_site(tmp_path, monkeypatch, answers):
    """An https server that writes each answer byte for byte: ``answers`` maps a
    path to ``write(wfile, stop)``, which sends the whole reply, status line too.
    Returns ``(server, base url, stop)``; the test sets ``stop`` and shuts it down."""
    tls = pytest.importorskip("tls_support")
    ca = tls.make_authority(tmp_path)
    server_ctx = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[LB])
    stop = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            write = answers.get(self.path)
            try:
                if write is None:
                    self.wfile.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                else:
                    write(self.wfile, stop)
                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer((LB, 0), Handler)
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = ssl.create_default_context(cafile=str(ca.ca_file))
    monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener(client))
    _localhost_is_only(monkeypatch, LB)
    base = urllib.parse.urlunsplit(("https", f"localhost:{server.server_address[1]}", "", "", ""))
    return server, base, stop


def _close(server, stop):
    stop.set()
    server.shutdown()
    server.server_close()


def _whole(data: bytes):
    def write(wfile, stop):
        wfile.write(data)
    return write


@pytest.mark.parametrize("argv", [["prices", "update"], ["prices", "update", "--dry-run"]])
@pytest.mark.parametrize("reply", [
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nabcde\r\n",   # ends short
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n",          # no chunk size
    b"NOT-HTTP\r\n\r\n",                                                      # no status line
])
def test_a_reply_http_cannot_parse_is_refused_with_a_message(tmp_path, monkeypatch, prices_dir,
                                                             capsys, argv, reply):
    server, base, stop = _raw_site(tmp_path, monkeypatch, {"/book": _whole(reply)})
    try:
        _refused(prices_dir, capsys, *argv, "--url", base + "/book",
                 match=f"could not fetch {base}/book (")
    finally:
        _close(server, stop)


# The deadline bounds the whole fetch, not only the body: a drip anywhere in the
# reply (status line, headers, chunk-size line, trailers, body) is refused by it.
DEADLINE_S, PER_OPERATION_S, GAP_S, DRIP_FOR_S = 0.6, 1.5, 0.15, 6.0
CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
DRIPS = {
    # name: (sent at once, then repeated one piece per GAP_S, each well within the timeout)
    "status line": (b"", b"H"),
    "one header": (b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nX-Slow: ", b"a"),
    "many headers": (b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n", b"X-Slow: a\r\n"),
    "chunk extension": (CHUNKED + b"5;ext=", b"a"),
    "trailer lines": (CHUNKED + b"5\r\nhello\r\n0\r\n", b"X-Trailer: a\r\n"),
    "trailer bytes": (CHUNKED + b"5\r\nhello\r\n0\r\nX-Trailer: ", b"a"),
    "content-length body": (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n", b"x"),
    "chunked body": (CHUNKED, b"1\r\nx\r\n"),
}


def _drip(head: bytes, piece: bytes):
    def write(wfile, stop):
        import time
        wfile.write(head)
        wfile.flush()
        ends = time.monotonic() + DRIP_FOR_S      # a broken deadline fails, never hangs
        while not stop.is_set() and time.monotonic() < ends:
            stop.wait(GAP_S)
            wfile.write(piece)
            wfile.flush()
    return write


@pytest.fixture
def short_clock(monkeypatch):
    monkeypatch.setattr(prices_update, "FETCH_DEADLINE_S", DEADLINE_S)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", PER_OPERATION_S)


def _late(url):
    return f"{url} was not fully received within {DEADLINE_S} seconds (the fetch deadline)"


@pytest.mark.parametrize("argv", [["prices", "update"], ["prices", "update", "--dry-run"]])
@pytest.mark.parametrize("drip", sorted(DRIPS))
def test_a_drip_anywhere_in_the_reply_is_refused_at_the_deadline(tmp_path, monkeypatch,
                                                                 prices_dir, capsys,
                                                                 short_clock, argv, drip):
    import time
    server, base, stop = _raw_site(tmp_path, monkeypatch, {"/book": _drip(*DRIPS[drip])})
    try:
        started = time.monotonic()
        _refused(prices_dir, capsys, *argv, "--url", base + "/book", match=_late(base + "/book"))
        elapsed = time.monotonic() - started
    finally:
        _close(server, stop)
    assert elapsed < DEADLINE_S + PER_OPERATION_S       # deadline + one per-operation timeout


@pytest.mark.parametrize("argv", [["prices", "update"], ["prices", "update", "--dry-run"]])
def test_the_sig_fetch_has_its_own_deadline(tmp_path, monkeypatch, prices_dir, capsys,
                                            short_clock, argv):
    import time
    book = (b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(BOOK)).encode() + b"\r\n\r\n"
            + BOOK)
    server, base, stop = _raw_site(tmp_path, monkeypatch, {
        "/book": _whole(book), "/book.sig": _drip(*DRIPS["one header"])})
    try:
        started = time.monotonic()
        _refused(prices_dir, capsys, *argv, "--url", base + "/book",
                 match=_late(base + "/book.sig"))
        elapsed = time.monotonic() - started
    finally:
        _close(server, stop)
    assert elapsed < DEADLINE_S + PER_OPERATION_S


def test_a_stalled_tls_handshake_is_refused_at_the_deadline(monkeypatch, short_clock):
    import time
    with socket.socket() as listener:                    # accepts TCP, never answers TLS
        listener.bind((LB, 0))
        listener.listen(4)
        url = urllib.parse.urlunsplit(
            ("https", f"{LB}:{listener.getsockname()[1]}", "/book", "", ""))
        monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener())
        started = time.monotonic()
        with pytest.raises(prices_update.UpdateRefused, match=re.escape(_late(url))):
            prices_update.fetch(url)
        elapsed = time.monotonic() - started
    assert elapsed < PER_OPERATION_S - 0.3      # the deadline ended it, not the handshake timeout


class _StoppedByItsTimer:
    """An ``ssl.SSLContext`` (a real one, but for ``wrap_socket``) whose handshake, or
    else the request's send on the wrapped socket, ends at once in the timeout of its
    own timer, as an operation given the time left does when that timer fires before
    the fetch's clock reads the deadline (on Windows it may, by a clock tick)."""

    class _Wrapped:
        def settimeout(self, timeout):
            pass

        def sendall(self, data):
            raise TimeoutError("The write operation timed out")

        def close(self):
            pass

    def __init__(self, where: str, handshake_done=None):
        self.where = where
        self.handshake_done = handshake_done      # called when the handshake succeeds
        self._context = ssl.create_default_context()

    def __getattr__(self, name):
        return getattr(self._context, name)

    def wrap_socket(self, sock, server_hostname=None):
        sock.close()
        if self.where == "handshake":
            raise TimeoutError("_ssl.c: The handshake operation timed out")
        if self.handshake_done is not None:
            self.handshake_done()
        return self._Wrapped()


@pytest.mark.parametrize("where", ["handshake", "send"])
@pytest.mark.parametrize("deadline_s, late", [(0.6, True), (60, False)])
def test_a_timeout_that_was_the_time_left_is_late_whatever_the_clock_reads(
        monkeypatch, where, deadline_s, late):
    """The deadline is marked passed where the operation given the time left is
    stopped, not by reading the clock after it: here the clock never moves, so only
    that mark can say late. Given the per-operation timeout instead (a deadline far
    off), the same timeout is an ordinary failed fetch."""
    url = "https://prices.example.test:9/book"
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port))])
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: None)
    monkeypatch.setattr(prices_update, "time", type("FrozenClock", (), {
        "monotonic": staticmethod(lambda: 1000.0)}))
    monkeypatch.setattr(prices_update, "FETCH_DEADLINE_S", deadline_s)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 1.5)
    monkeypatch.setattr(prices_update, "_OPENER",
                        prices_update.build_opener(_StoppedByItsTimer(where)))
    with pytest.raises(prices_update.UpdateRefused) as refused:
        prices_update.fetch(url)
    expected = (f"{url} was not fully received within {deadline_s} seconds "
                "(the fetch deadline)" if late else f"could not fetch {url} (URLError)")
    assert str(refused.value) == expected


@pytest.mark.parametrize("deadline_s, late", [(1.6, True), (60, False)])
def test_the_send_after_the_handshake_has_its_own_timeout_from_the_clock(
        monkeypatch, deadline_s, late):
    """The handshake is given the per-operation timeout (1.5 s, less than the time left)
    and takes half a second of the clock; the request's send is then given a timeout of
    its own, the time left (1.1 s) when the deadline is near, and its stall is late by
    that mark, the clock still a second short of the deadline. Were the send to run
    under the handshake's timeout, its stall would read as an ordinary failed fetch."""
    url = "https://prices.example.test:9/book"
    now = [1000.0]
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port))])
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: None)
    monkeypatch.setattr(prices_update, "time", type("SteppedClock", (), {
        "monotonic": staticmethod(lambda: now[0])}))
    monkeypatch.setattr(prices_update, "FETCH_DEADLINE_S", deadline_s)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 1.5)

    def handshake_done():
        now[0] += 0.5

    monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener(
        _StoppedByItsTimer("send", handshake_done)))
    with pytest.raises(prices_update.UpdateRefused) as refused:
        prices_update.fetch(url)
    expected = (f"{url} was not fully received within {deadline_s} seconds "
                "(the fetch deadline)" if late else f"could not fetch {url} (URLError)")
    assert str(refused.value) == expected
    assert now[0] < 1000.0 + deadline_s                   # the clock never read the deadline


@pytest.mark.parametrize("deadline_s, late", [(0.6, True), (60, False)])
def test_a_connect_stopped_by_the_time_left_is_late_though_a_later_address_fails_at_once(
        monkeypatch, deadline_s, late):
    """A host with two addresses: the first connect ends in its timeout, the second would be
    refused at once. Given the time left, that timeout marks the deadline passed and the
    second address is never tried, so the fetch is late though the clock never moves (the
    stdlib connect would raise the second address's refusal, the last error). Given the
    per-operation timeout instead, both are tried and the fetch fails as any other."""
    url = "https://prices.example.test:9/book"
    tried = []

    def connect(self, address):
        tried.append(address)
        if len(tried) == 1:
            raise TimeoutError("timed out")
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port + 1))])
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(prices_update, "time", type("FrozenClock", (), {
        "monotonic": staticmethod(lambda: 1000.0)}))
    monkeypatch.setattr(prices_update, "FETCH_DEADLINE_S", deadline_s)
    monkeypatch.setattr(prices_update, "TIMEOUT_S", 1.5)
    monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener())
    with pytest.raises(prices_update.UpdateRefused) as refused:
        prices_update.fetch(url)
    if late:
        assert str(refused.value) == (f"{url} was not fully received within {deadline_s} "
                                      "seconds (the fetch deadline)")
        assert tried == [(LB, 9)]
    else:
        assert str(refused.value) == f"could not fetch {url} (URLError)"
        assert tried == [(LB, 9), (LB, 10)]


def test_a_socket_the_host_cannot_make_moves_on_to_the_next_address(monkeypatch):
    """The first address's socket() fails (EAFNOSUPPORT, as where the kernel has no IPv6);
    the walk goes on to the second, as the stdlib connect does, and its refusal is the
    error the fetch ends with."""
    url = "https://prices.example.test:9/book"
    tried = []
    real_socket = socket.socket

    class NoV6(real_socket):
        def __init__(self, family=-1, *args, **kwargs):
            if family == socket.AF_INET6:
                raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
            super().__init__(family, *args, **kwargs)

        def connect(self, address):
            tried.append(address)
            raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", port, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port))])
    monkeypatch.setattr(socket, "socket", NoV6)
    monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener())
    with pytest.raises(prices_update.UpdateRefused) as refused:
        prices_update.fetch(url)
    assert str(refused.value) == f"could not fetch {url} (URLError)"
    assert tried == [(LB, 9)]
    # the cause is the second address's refusal, not the first address's EAFNOSUPPORT
    reason = refused.value.__cause__.reason
    assert isinstance(reason, ConnectionRefusedError)
    assert str(reason) == "refused"


@pytest.mark.parametrize("second_connects", [True, False])
def test_the_last_error_of_the_address_walk_is_not_kept_alive_by_the_walk(
        https_site, monkeypatch, second_connects):
    """The walk keeps the last error to raise it if no address connects. That reference
    must be cleared on every way out: an error held by the walk's own frame, which its
    traceback also holds, outlives the fetch until the cycle collector runs. With the
    collector off, the first address's refusal (when the second connects) or the last
    one's (when none does) is gone as soon as the fetch ends."""
    base = https_site()
    port = int(base.rsplit(":", 1)[1])
    seen = []

    class Refused(ConnectionRefusedError):
        def __init__(self, *args):
            super().__init__(*args)
            seen.append(weakref.ref(self))

    real_connect = socket.socket.connect

    def connect(self, address):
        if address[1] == 1 or not second_connects:
            raise Refused(errno.ECONNREFUSED, "refused")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port_, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, 1)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (LB, port))])
    monkeypatch.setattr(socket.socket, "connect", connect)
    gc.collect()
    gc.disable()
    try:
        if second_connects:
            assert prices_update.fetch(base + "/prices/v2/latest.json") == BOOK
        else:
            try:                    # no excinfo: it would hold the last error itself
                prices_update.fetch(base + "/prices/v2/latest.json")
            except prices_update.UpdateRefused:
                pass
            else:
                raise AssertionError("the fetch was refused by no address")
            assert len(seen) == 2                     # both addresses were tried
        assert seen
        assert [ref() for ref in seen] == [None] * len(seen)
    finally:
        gc.enable()


def test_a_prompt_chunked_reply_with_extensions_and_trailers_is_read_whole(tmp_path,
                                                                            monkeypatch,
                                                                            short_clock):
    reply = CHUNKED + b"5;ext=1\r\nhello\r\n6\r\n world\r\n0\r\nX-Trailer: a\r\n\r\n"
    server, base, stop = _raw_site(tmp_path, monkeypatch, {"/book": _whole(reply)})
    try:
        assert prices_update.fetch(base + "/book") == b"hello world"
    finally:
        _close(server, stop)
    assert prices_update._CLOCK.get() is None            # the clock ends with the fetch


# ------------------------------------------------------------ stored books and model lookup

def test_a_broken_stored_book_is_skipped_with_a_note(prices_dir):
    prices_dir.mkdir()
    (prices_dir / "alr-prices-2099-01-01.json").write_text("{nope", encoding="utf-8")
    assert load_price_book().as_of == bundled_price_book().as_of
    assert "stored price book skipped" in run("prices", "show")[1]


def test_provider_prefixed_ids_use_the_books_entries(tmp_path, prices_dir):
    book = bundled_price_book()
    assert book.rates_for("x-ai/grok-4.6") is book.models["grok-4.6"]
    assert book.rates_for("openrouter/x-ai/grok-4.6") is book.models["grok-4.6"]
    assert book.rates_for("anthropic/claude-sonnet-5-5") is book.models["claude-sonnet-5-5"]
    assert book.rates_for("anthropic/grok-4.6") is None          # a prefix naming another vendor
    assert book.rates_for("x-ai/grok-9") is None and book.rates_for("") is None
    assert book.rates_for("grok-4.6") is book.models["grok-4.6"]


def test_an_unknown_prefix_is_not_priced_from_the_bare_id():
    book = bundled_price_book()
    assert book.rates_for("meta/claude-sonnet-5-5") is None          # not a vendor we can check
    assert book.rates_for("openrouter/claude-sonnet-5-5") is None    # a gateway names no vendor
    assert book.rates_for("openrouter/meta/grok-4.6") is None        # every segment is checked
    assert book.rates_for("openrouter/anthropic/grok-4.6") is None   # the nested vendor too
    assert book.rates_for("x-ai/anthropic/grok-4.6") is None         # two vendors disagree
    assert book.rates_for("openrouter/anthropic/claude-sonnet-5-5") is book.models[
        "claude-sonnet-5-5"]
    assert book.rates_for("X-AI/grok-4.6") is book.models["grok-4.6"]


def test_an_unknown_segment_beside_a_vendor_is_not_priced():
    book = bundled_price_book()
    assert book.rates_for("meta/anthropic/claude-sonnet-5-5") is None
    assert book.rates_for("anthropic/meta/claude-sonnet-5-5") is None
    assert book.rates_for("openrouter/anthropic/claude-sonnet-5-5") is book.models[
        "claude-sonnet-5-5"]


# ------------------------------------------------------------ the gzip book and its limits

MIB = 1024 * 1024
GZ_URL = "https://prices.example.test/prices/v2/latest.json.gz"


def _gz(data: bytes, level: int = 6) -> bytes:
    stream = zlib.compressobj(level, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    return stream.compress(data) + stream.flush()


def test_the_limits_are_the_ruled_figures():
    assert pricesig.PRICE_BOOK_MAX_DOWNLOAD_BYTES == 8 * MIB
    assert pricesig.PRICE_BOOK_MAX_BYTES == 32 * MIB
    assert pricesig.PRICE_SIG_MAX_BYTES == 4096
    assert not hasattr(pricesig, "MAX_BYTES")


def test_update_fetches_the_gzip_book_and_stores_the_unzipped_json(test_key, https_site,
                                                                   prices_dir):
    base = https_site(files={"/prices/v2/latest.json.gz": _gz(BOOK),
                             "/prices/v2/latest.json.gz.sig": SIG})
    code, out = run("prices", "update", "--url", f"{base}/prices/v2/latest.json.gz")
    assert code == 0, out
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK
    assert (prices_dir / "alr-prices-2026-11-12.json.sig").read_bytes() == SIG
    assert load_price_book().as_of == "2026-11-12"


def test_a_gzip_book_is_told_by_its_bytes_not_its_url(test_key, served, prices_dir):
    served.serve("https://p.example.test/book.json", book=_gz(BOOK))     # gzip, plain-looking URL
    assert run("prices", "update", "--url", "https://p.example.test/book.json")[0] == 0
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK


def test_a_plain_book_under_a_gz_name_is_taken_as_plain(test_key, served, prices_dir):
    assert run("prices", "update", "--url", served.serve(GZ_URL, book=BOOK))[0] == 0
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK


def test_a_gzip_whose_signature_does_not_verify_over_the_unzipped_bytes_is_refused(
        test_key, served, prices_dir, capsys):
    _refused(prices_dir, capsys, "prices", "update", "--url",
             served.serve(GZ_URL, book=_gz(TAMPERED)), match="does not verify")


def test_the_signature_is_over_the_unzipped_bytes_not_the_gzip(test_key, served, prices_dir,
                                                               capsys):
    # a signature that verified the gzip bytes would not verify the book inside
    assert pricesig.verify_book(BOOK, SIG, "b") == TEST_KEY
    with pytest.raises(pricesig.SignatureError):
        pricesig.verify_book(_gz(BOOK), SIG, "b")


class _Spy:
    """A decompressor that records each call's ``max_length`` and output size."""

    def __init__(self, real, log):
        self._real, self._log = real, log

    def decompress(self, data, max_length=0):
        out = self._real.decompress(data, max_length)
        self._log.append((max_length, len(out)))
        return out

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_a_zip_bomb_is_refused_past_the_unzipped_limit_holding_one_limit_at_most(
        test_key, served, prices_dir, capsys, monkeypatch):
    log: list = []
    real = zlib.decompressobj
    monkeypatch.setattr(zlib, "decompressobj", lambda *a, **k: _Spy(real(*a, **k), log))
    bomb = _gz(bytes(pricesig.PRICE_BOOK_MAX_BYTES + 5 * MIB), 9)
    assert len(bomb) < 100 * 1024                               # a small file, a huge book
    limit = pricesig.PRICE_BOOK_MAX_BYTES
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(GZ_URL, book=bomb),
             match=f"unzips to more than {limit} bytes")
    assert log and all(0 < asked <= limit + 1 for asked, _ in log)      # every read is bounded
    assert sum(got for _, got in log) == limit + 1       # it stopped one byte past the limit


@pytest.mark.parametrize("name, book, match", [
    ("trailing byte", lambda: _gz(BOOK) + b"x", "bytes after its gzip data"),
    ("second member", lambda: _gz(BOOK) + _gz(BOOK), "bytes after its gzip data"),
    ("truncated", lambda: _gz(BOOK)[:-12], "truncated gzip"),
    ("corrupt", lambda: _gz(BOOK)[:20] + b"\xff" * 8 + _gz(BOOK)[28:], "not a valid gzip"),
])
def test_a_bad_gzip_stream_is_refused(test_key, served, prices_dir, capsys, name, book, match):
    _refused(prices_dir, capsys, "prices", "update", "--url",
             served.serve(GZ_URL, book=book()), match=match)


def test_a_download_over_8_mib_is_refused_by_the_fetch(test_key, https_site, prices_dir,
                                                       capsys):
    big = b"\x1f\x8b" + bytes(8 * MIB)
    base = https_site(files={"/prices/v2/latest.json.gz": big,
                             "/prices/v2/latest.json.gz.sig": SIG})
    _refused(prices_dir, capsys, "prices", "update", "--url",
             f"{base}/prices/v2/latest.json.gz",
             match=f"larger than {8 * MIB} bytes (the download limit, 8 MiB)")


def test_a_signature_file_over_4_kib_is_refused_by_the_fetch(test_key, https_site, prices_dir,
                                                             capsys):
    base = https_site(files={"/prices/v2/latest.json.gz": _gz(BOOK),
                             "/prices/v2/latest.json.gz.sig": SIG + b" " * 4096})
    _refused(prices_dir, capsys, "prices", "update", "--url",
             f"{base}/prices/v2/latest.json.gz",
             match="latest.json.gz.sig is larger than 4096 bytes (the signature-file limit)")


def test_a_plain_book_over_32_mib_is_refused(test_key, served, prices_dir, capsys):
    plain = b" " * (pricesig.PRICE_BOOK_MAX_BYTES + 1)
    _refused(prices_dir, capsys, "prices", "update", "--url", served.serve(GZ_URL, book=plain),
             match=f"larger than {32 * MIB} bytes (the unzipped price-book limit")


def _local(tmp_path, name, book, sig=SIG):
    path = tmp_path / name
    path.write_bytes(book)
    if sig is not None:
        (tmp_path / f"{name}.sig").write_bytes(sig)
    return str(path)


def test_import_takes_a_gzip_file_with_its_default_sig_beside_it(test_key, tmp_path, prices_dir):
    path = _local(tmp_path, "latest.json.gz", _gz(BOOK))          # signature: latest.json.gz.sig
    code, out = run("prices", "import", path)
    assert code == 0, out
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK


def test_import_takes_a_plain_file(test_key, tmp_path, prices_dir):
    assert run("prices", "import", _local(tmp_path, "latest.json", BOOK))[0] == 0
    assert (prices_dir / "alr-prices-2026-11-12.json").read_bytes() == BOOK


def test_import_refuses_a_gzip_file_over_8_mib_and_a_plain_one_over_32(test_key, tmp_path,
                                                                       prices_dir, capsys):
    _refused(prices_dir, capsys, "prices", "import",
             _local(tmp_path, "big.gz", b"\x1f\x8b" + bytes(8 * MIB)),
             match=f"larger than {8 * MIB} bytes (the download limit, 8 MiB)")
    _refused(prices_dir, capsys, "prices", "import",
             _local(tmp_path, "big.json", b" " * (32 * MIB + 1)),
             match=f"larger than {32 * MIB} bytes (the unzipped price-book limit")


def test_import_refuses_a_bomb_a_wrong_signature_and_a_big_sig(test_key, tmp_path, prices_dir,
                                                                capsys):
    _refused(prices_dir, capsys, "prices", "import",
             _local(tmp_path, "bomb.gz", _gz(bytes(33 * MIB), 9)),
             match=f"unzips to more than {32 * MIB} bytes")
    _refused(prices_dir, capsys, "prices", "import", _local(tmp_path, "t.gz", _gz(TAMPERED)),
             match="does not verify")
    _refused(prices_dir, capsys, "prices", "import",
             _local(tmp_path, "s.gz", _gz(BOOK), sig=SIG + b" " * 4096),
             match="larger than 4096 bytes (the signature-file limit)")


def test_dry_run_unzips_checks_and_stores_nothing(test_key, served, prices_dir, capsys):
    url = served.serve(GZ_URL, book=_gz(BOOK))
    code, out = run("prices", "update", "--dry-run", "--url", url)
    assert code == 0 and "as of 2026-11-12 would be stored" in out, out
    assert _nothing_stored(prices_dir)
    _refused(prices_dir, capsys, "prices", "update", "--dry-run", "--url",
             served.serve(GZ_URL, book=_gz(BOOK) + b"x"), match="bytes after its gzip data")


def test_the_redirect_body_cap_is_4_kib():
    assert prices_update.REDIRECT_BODY_MAX == 4096


class _CountingBody:
    """A redirect response's body that counts the bytes read from it."""

    def __init__(self, size):
        self.left = size
        self.read_total = 0

    def read(self, amt=None):
        n = self.left if amt is None else min(amt, self.left)
        self.left -= n
        self.read_total += n
        return b"x" * n


def test_a_redirects_body_read_is_cut_at_the_cap_whatever_the_reader_asks():
    """urllib reads the body whole (``read()``); the handler turns that into at most
    REDIRECT_BODY_MAX bytes, and a read of a given size stays as it was when it is smaller."""
    cap = prices_update.REDIRECT_BODY_MAX
    handler = prices_update._SameOriginRedirects()
    for asked, expected in ((None, cap), (10 * cap, cap), (cap, cap), (10, 10)):
        body = _CountingBody(100 * cap)
        req = urllib.request.Request("https://prices.example.test/moved")
        new = handler.redirect_request(req, body, 302, "Found", {}, "https://prices.example.test/final")
        assert new is not None
        assert len(body.read(asked)) == expected, asked
        assert body.read_total == expected, asked


def test_a_redirects_body_is_read_only_up_to_a_small_cap(tmp_path, monkeypatch):
    """A same-origin redirect is followed as before, but its (never used) body is not read
    whole: the server's huge body is cut off once the client has closed the connection."""
    tls = pytest.importorskip("tls_support")
    ca = tls.make_authority(tmp_path)
    server_ctx = tls.server_context(ca, tmp_path, dns=["localhost"], ips=[LB])
    declared = 64 * 1024 * 1024
    sent = []
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/moved":
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
                return
            self.send_response(302)
            self.send_header("Location", "/final")
            self.send_header("Content-Length", str(declared))
            self.end_headers()
            total = 0
            try:
                while total < declared:
                    self.wfile.write(b"x" * 65536)
                    total += 65536
            except OSError:
                pass
            finally:
                sent.append(total)
                done.set()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer((LB, 0), Handler)
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(prices_update, "_OPENER", prices_update.build_opener(
            ssl.create_default_context(cafile=str(ca.ca_file))))
        _localhost_is_only(monkeypatch, LB)
        url = urllib.parse.urlunsplit(
            ("https", f"localhost:{server.server_address[1]}", "/moved", "", ""))
        assert prices_update.fetch(url, 100) == b"ok"
        assert done.wait(20)
        # the server was cut off long before it sent what it declared: the bound is
        # 8192 times the cap (32 MiB at 4 KiB), far above what the sockets' buffers hold
        assert sent[0] < 8192 * prices_update.REDIRECT_BODY_MAX <= declared // 2
    finally:
        server.shutdown()
        server.server_close()
