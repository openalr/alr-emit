"""A built dashboard opens from disk (file://) with no network.

Every built file is scanned for what a file:// page cannot use or would have to fetch: a
remote or root-relative address, an ES module (file:// gives a module script an opaque origin
and the browser blocks it), a CORS attribute, a font, an import, or a connection API. What is
allowed: the four sibling files by bare name, in-page "#" anchors, the SVG namespace string (an
identifier the browser compares, never fetched) and the CSV download, a blob: or data: address
made from the table's own text at click time.
"""

from __future__ import annotations

import re
import shutil

import pytest
from dashboard_page_support import build_site, module_syntax, plain_records

from alr_emit.dashboard import site as site_module

SVG_NAMESPACE = '"' + "http" + "://www.w3.org/2000/svg" + '"'
# The logo inlined in index.html names the same namespace in its start tag (its exact bytes): that
# one tag, at most once, is the only address the page may hold.
LOGO_SVG_OPEN = ('<svg xmlns="' + "http" + '://www.w3.org/2000/svg" viewBox="204 193 1004 1004" '
                 'width="1004" height="1004">')
HTML_REFUSED = {
    "module script": r"type\s*=\s*['\"]?module",
    "CORS attribute": r"\bcrossorigin\b",
    "integrity attribute": r"\bintegrity\s*=",
    "base element": r"<base\b",
    "embedded resource": r"<(?:iframe|object|embed|img|video|audio|source|track|frame)\b",
    "link other than the stylesheet": r"<link\b(?![^>]*rel=\"stylesheet\")",
}
JS_REFUSED = {
    "connection API": r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts|\bWorker\s*\(|serviceWorker",
    "dynamic import": r"\bimport\s*\(",
    "script or style written as HTML": r"document\.write|innerHTML|outerHTML|insertAdjacentHTML",
}
CSS_REFUSED = {
    "stylesheet import": r"@import",
    "font": r"@font-face",
    "url()": r"url\s*\(",
    "image-set": r"image-set\s*\(",
}
ADDRESS = re.compile(r"(?:https?|wss?|ftp):|file://|(?<![\w:/*])//[\w.\-\[]", re.IGNORECASE)


def offline_problems(site_dir) -> list[str]:
    """Each reason the built dashboard in ``site_dir`` would need a network or fail on file://."""
    found = []
    names = sorted(p.name for p in site_dir.iterdir())
    if names != sorted(site_module.SITE_FILES):
        found.append(f"files: {names}")
    html = (site_dir / "index.html").read_text(encoding="utf-8")
    js = (site_dir / "dashboard.js").read_text(encoding="utf-8")
    css = (site_dir / "dashboard.css").read_text(encoding="utf-8")
    data = (site_dir / "data.js").read_text(encoding="utf-8")
    for why, pattern in HTML_REFUSED.items():
        if re.search(pattern, html, re.IGNORECASE):
            found.append(f"index.html: {why}")
    refs = re.findall(r"(?:src|href)\s*=\s*\"([^\"]*)\"", html)
    if sorted(refs) != ["dashboard.css", "dashboard.js", "data.js"]:
        found.append(f"index.html: references {refs}")
    for name, source in (("dashboard.js", js), ("data.js", data)):
        for why, pattern in JS_REFUSED.items():
            if re.search(pattern, source):
                found.append(f"{name}: {why}")
        if module_syntax(source):
            found.append(f"{name}: module syntax {module_syntax(source)}")
    for why, pattern in CSS_REFUSED.items():
        if re.search(pattern, css, re.IGNORECASE):
            found.append(f"dashboard.css: {why}")
    if html.count(LOGO_SVG_OPEN) > 1:
        found.append("index.html: the logo's start tag is there more than once")
    for name, text in (("index.html", html.replace(LOGO_SVG_OPEN, "", 1)),
                       ("dashboard.js", js.replace(SVG_NAMESPACE, '""', 1)),
                       ("dashboard.css", css), ("data.js", data)):
        hit = ADDRESS.search(text)
        if hit:
            found.append(f"{name}: address {text[max(0, hit.start() - 20):hit.end() + 20]!r}")
    if js.count(SVG_NAMESPACE) != 1:
        found.append("dashboard.js: the SVG namespace is not named exactly once")
    try:
        site_module.read_data_js(data)
    except ValueError:
        found.append("data.js: not the data document the page parses")
    return found


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("offline"), plain_records())


def test_the_built_dashboard_needs_no_network_and_nothing_file_urls_block(site):
    assert offline_problems(site) == []
    # the data is a classic script the page reads into a global: no fetch, no module, no JSON file
    assert (site / "data.js").read_text(encoding="utf-8").startswith(site_module.DATA_JS_PREFIX)
    html = (site / "index.html").read_text(encoding="utf-8")
    assert html.index('src="data.js"') < html.index('src="dashboard.js"')
    assert "default-src 'none'" in html


PLANTS = [
    ("index.html", '<script src="dashboard.js"></script>', '<script type="module" src="dashboard.js"></script>',
     "module script"),
    ("index.html", '<script src="dashboard.js"></script>', '<script crossorigin src="dashboard.js"></script>',
     "CORS attribute"),
    ("index.html", '<link rel="stylesheet" href="dashboard.css">',
     '<link rel="stylesheet" href="dashboard.css"><link rel="preload" href="data.js">', "link other"),
    ("dashboard.js", '"use strict";', '"use strict"; fetch("data.json");', "connection API"),
    ("dashboard.js", '"use strict";', '"use strict"; import("./x.js");', "dynamic import"),
    ("dashboard.js", '"use strict";', '"use strict";\nexport {};', "module syntax"),
    ("dashboard.css", ":root", "@font-face { font-family: x; }\n:root", "font"),
    ("dashboard.css", ":root", "@import 'other.css';\n:root", "stylesheet import"),
    ("dashboard.css", ":root", "main { background: url(a.png); }\n:root", "url()"),
    ("dashboard.css", ":root", "/* " + "ht" + "tps://cdn.example/x.css */\n:root", "address"),
    # the logo's start tag is admitted once, exactly: another host, or a second copy, is refused
    ("index.html", '<main id="app">', LOGO_SVG_OPEN.replace("www.w3" + ".org", "cdn.example") + '<main id="app">',
     "address"),
    ("index.html", '<main id="app">', LOGO_SVG_OPEN * 2 + '<main id="app">', "more than once"),
    ("index.html", '<main id="app">', LOGO_SVG_OPEN.replace('width="1004"', 'width="64"') + '<main id="app">',
     "address"),
]


@pytest.mark.parametrize("name,anchor,planted,why", PLANTS, ids=[p[3] for p in PLANTS])
def test_the_scan_catches_each_thing_it_refuses(site, tmp_path, name, anchor, planted, why):
    copy = tmp_path / "planted"
    shutil.copytree(site, copy)
    text = (copy / name).read_text(encoding="utf-8")
    assert anchor in text, anchor
    (copy / name).write_text(text.replace(anchor, planted, 1), encoding="utf-8")
    problems = offline_problems(copy)
    assert any(why in p for p in problems), problems
