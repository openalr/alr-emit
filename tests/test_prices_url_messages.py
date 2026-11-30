"""A refused or failed price-book URL is shown without its userinfo, query
and fragment; the signature's URL appends .sig to the path, not the query."""

from __future__ import annotations

import urllib.request

import pytest

from alr_emit.viewer import prices_update

# synthetic markers, built from parts so no line holds a credential-shaped URL whole
WHO = "zqxwho" + ":" + "zqxwhat"
ASK = "zqxask=zqxval"
HOST = "prices.example.test"


def _hidden(text: str) -> None:
    for marker in ("zqxwho", "zqxwhat", "zqxask", "zqxval", "zqxfrag"):
        assert marker not in text, text


def _url(scheme: str = "https", path: str = "/prices/latest.json") -> str:
    return f"{scheme}://{WHO}@{HOST}{path}?{ASK}#zqxfrag"


def test_shown_url_drops_userinfo_query_and_fragment():
    assert prices_update.shown_url(_url()) == f"https://{HOST}/prices/latest.json"


def test_a_refused_scheme_hides_userinfo_and_query():
    with pytest.raises(prices_update.UpdateRefused) as raised:
        prices_update.check_url(_url("http"))
    assert f"http://{HOST}/prices/latest.json" in str(raised.value)
    _hidden(str(raised.value))


def test_a_failed_fetch_hides_userinfo_and_query(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError(111, "Connection refused")

    monkeypatch.setattr(prices_update._OPENER, "open", refuse)
    with pytest.raises(prices_update.UpdateRefused) as raised:
        prices_update.fetch(_url())
    assert f"could not fetch https://{HOST}/prices/latest.json (" in str(raised.value)
    _hidden(str(raised.value))


def test_a_refused_redirect_hides_userinfo_and_query():
    handler = prices_update._SameOriginRedirects()
    req = urllib.request.Request(f"https://{HOST}/prices/latest.json?{ASK}")
    with pytest.raises(prices_update.UpdateRefused) as raised:
        handler.redirect_request(req, None, 302, "Found", {},
                                 f"https://{WHO}@elsewhere.example.test/x.json?{ASK}")
    assert "elsewhere.example.test/x.json" in str(raised.value)
    _hidden(str(raised.value))


@pytest.mark.parametrize("url,expected", [
    (f"https://{HOST}/p/latest.json", f"https://{HOST}/p/latest.json.sig"),
    (f"https://{HOST}/p/latest.json?v=2", f"https://{HOST}/p/latest.json.sig?v=2"),
    (f"https://{HOST}/p/latest.json?v=2#f", f"https://{HOST}/p/latest.json.sig?v=2#f"),
])
def test_the_sig_url_appends_to_the_path(url, expected):
    assert prices_update.sig_url(url) == expected


def test_update_fetches_the_path_sig_and_names_the_book_without_the_query(monkeypatch):
    fetched, seen = [], {}
    monkeypatch.setattr(prices_update, "fetch", lambda url, limit=None: fetched.append(url) or b"x")
    monkeypatch.setattr(prices_update, "accept",
                        lambda body, sig, origin, in_use: seen.setdefault("origin", origin))
    url = f"https://{HOST}/p/latest.json?{ASK}"
    prices_update.update(None, url)
    assert fetched == [url, f"https://{HOST}/p/latest.json.sig?{ASK}"]
    assert seen["origin"] == f"https://{HOST}/p/latest.json"
