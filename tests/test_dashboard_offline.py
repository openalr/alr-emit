"""No network at view time: nothing in the emitted files names another place."""

from __future__ import annotations

import re

import pytest
from dashboard_page_support import build_site, plain_records

EXTERNAL = re.compile(
    r"https?:|wss?:|ftp:|(?<![\w:/])//[\w.\-\[]|@import|url\s*\(|//\s*[\w-]+\.[a-z]{2,}",
    re.IGNORECASE)
# The one place the script names an address: the namespace SVG elements are created in. It is an
# identifier the browser compares, not a place it fetches from.
SVG_NAMESPACE = '"' + "http" + "://www.w3.org/2000/svg" + '"'
# The one place the page names an address: the same namespace, in the start tag of the logo inlined
# in index.html (its exact bytes). At most once; nothing else in the page may.
LOGO_SVG_OPEN = ('<svg xmlns="' + "http" + '://www.w3.org/2000/svg" viewBox="204 193 1004 1004" '
                 'width="1004" height="1004">')
# The one link the script sets: an in-page anchor, its target a fixed id the script passes.
ANCHOR_LINE = 'a.setAttribute("href", "#" + id);'
# The one other link, made when the reader clicks "Download CSV": a link to a blob or a data URL
# built from the table's own text, with a download name. It never names a place to fetch from.
BLOB_LINE = 'url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));'
DATA_LINE = 'url = "data:text/csv;charset=utf-8," + encodeURIComponent(text);'
DOWNLOAD_LINK_LINE = 'link.setAttribute("href", url);'
# The download's name: the one the caller passed, which the line before it has checked is one of
# the script's fixed file names.
DOWNLOAD_NAME_LINE = 'link.setAttribute("download", name);'
DOWNLOAD_GUARD_LINE = ('if (name !== CSV_FILE && name !== SESSION_CSV_FILE) '
                       '{ refuse("a download is named only by this script"); }')
DOWNLOAD_SETTER = re.compile(r"""setAttribute\s*\(\s*(['"`])\s*download\s*\1""", re.IGNORECASE)
# A call that sets an href, whatever quote it is written with, with any spacing, in any case.
HREF_SETTER = re.compile(r"""setAttribute\s*\(\s*(['"`])\s*href\s*\1""", re.IGNORECASE)
LINKING_JS = [r"\.src\b", r"\.href\b", r"\bsrc\s*=", r"\bhref\s*=", r"setAttribute\s*\(\s*['\"](src|action)",
              r"navigator\.sendBeacon", r"\bfetch\b", r"XMLHttpRequest", r"EventSource", r"importScripts",
              r"window\.open", r"\bWorker\b"]


@pytest.fixture
def site(tmp_path):
    return build_site(tmp_path, plain_records())


@pytest.mark.parametrize("name", ["index.html", "dashboard.js", "dashboard.css", "data.js"])
def test_no_emitted_file_names_a_remote_place(site, name):
    text = (site / name).read_text()
    if name == "dashboard.js":
        assert text.count(SVG_NAMESPACE) == 1
        text = text.replace(SVG_NAMESPACE, '""').replace(BLOB_LINE, "")
    if name == "index.html":
        assert text.count(LOGO_SVG_OPEN) <= 1
        text = text.replace(LOGO_SVG_OPEN, "")
    found = EXTERNAL.search(text)
    assert found is None, (name, text[max(0, found.start() - 40):found.end() + 40])


def test_the_scan_catches_what_it_is_for():
    scheme = "ht" + "tp"
    for sample in (scheme + "://host/a", scheme + "s://host/x.js", "/" + "/host/x.js",
                   "@import 'a.css'", "background:url(a.png)", 'src="/' + '/host/x"', "/" + "/ host.example"):
        assert EXTERNAL.search(sample), sample
    for sample in ('window.ALR_DASHBOARD_DATA=JSON.parse("{}");', "default-src 'none'; img-src 'self' data:",
                   '<script src="data.js"></script>', "a / b", "/* note */"):
        assert not EXTERNAL.search(sample), sample


def test_the_page_only_references_its_own_sibling_files(site):
    html = (site / "index.html").read_text()
    refs = re.findall(r'(?:src|href)="([^"]*)"', html)
    assert set(refs) == {"dashboard.css", "data.js", "dashboard.js"}
    assert all("/" not in r and ":" not in r for r in refs)


@pytest.mark.parametrize("pattern", LINKING_JS)
def test_the_script_opens_no_connection_and_sets_no_link(site, pattern):
    assert re.search(pattern, (site / "dashboard.js").read_text()) is None, pattern


def test_the_href_count_sees_every_quote_style_and_spacing():
    for planted in ("other.setAttribute('href', String(data.dicts.model[0]));",
                    'other.setAttribute( "href" , x);', "other.setAttribute(`href`, x);",
                    "other.setAttribute(\n  'HREF', x);", 'other.setAttribute ("Href", x);'):
        assert len(HREF_SETTER.findall(planted)) == 1, planted
    for other in ('a.setAttribute("download", CSV_FILE);', "a.setAttribute('hreflang', x);",
                  "a.setAttribute('href\", x);"):
        assert HREF_SETTER.findall(other) == [], other


def test_the_only_links_the_script_sets_are_an_in_page_anchor_and_a_download_built_from_text(site):
    source = (site / "dashboard.js").read_text()
    assert len(HREF_SETTER.findall(source)) == 2
    assert source.count(ANCHOR_LINE) == 1
    assert source.count(DOWNLOAD_LINK_LINE) == 1
    # the download's address is one of two forms, each made from the CSV text and nothing else
    assert re.findall(r"^\s*url = .*;$", source, re.MULTILINE) == [f"      {BLOB_LINE}", f"      {DATA_LINE}"]
    assert source.count("createObjectURL(") == 1
    # the download's name is one of the script's two fixed file names, passed by name, never set
    # from anything a record holds, and never swapped in a shared variable
    assert len(DOWNLOAD_SETTER.findall(source)) == 1
    assert source.count(DOWNLOAD_NAME_LINE) == 1 and source.count(DOWNLOAD_GUARD_LINE) == 1
    assert re.findall(r"\bvar (\w*CSV_FILE) = (.*);", source) == [("CSV_FILE", '"breakdown.csv"'),
                                                                   ("SESSION_CSV_FILE", '"session.csv"')]
    assert len(re.findall(r"\b\w*CSV_FILE\s*=(?!=)", source)) == 2
    assert re.findall(r"\bdownloadCsv\(([^)]*)\)", source) == [
        "host, text, name", "host, b.viewCsv, CSV_FILE", "host, drawn.viewCsv, SESSION_CSV_FILE"]
    # every anchor() call passes a string literal naming an id, never a variable
    calls = re.findall(r"\banchor\(([^)]*)\)", source)
    # the one exception: the contents' entry maker, called once, whose ids come from the CONTENTS
    # table of literals (test_dashboard_page_map pins that table to the page's own ids)
    entries = [c for c in calls if c.strip() == "title, id"]
    assert len(entries) == source.count("link: anchor(title, id), plain:") <= 1
    # and the entry maker is named only where it is defined and at the contents' two calls, each
    # passing a CONTENTS row's own id and title; the contents walk CONTENTS and nothing else
    assert re.findall(r"\bcontentsEntry\b(?:\(([^)]*)\))?", source) == [
        "id, title", "group[0], group[1]", "section[0], section[1]"]
    nav = re.search(r"^  function contentsNav\(app\) \{\n(.*?)^  \}$", source, re.MULTILINE | re.DOTALL)
    assert nav is not None
    assert re.findall(r"([\w.\[\]]+)\.forEach\(function \((\w+)\)", nav.group(1)) == [
        ("CONTENTS", "group"), ("group[2]", "section")]
    assert len(re.findall(r"\bcontentsNav\b", source)) == 2
    targets = [c for c in calls if c.strip() not in ("text, id", "title, id")]
    assert targets and all(re.fullmatch(r'.*, "[a-z-]+"', c, re.DOTALL) for c in targets), targets
