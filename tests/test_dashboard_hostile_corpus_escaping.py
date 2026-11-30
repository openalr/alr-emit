"""The hostile corpus built plain (no ``--redact``): every screen renders every attack inert.

Checked by parsing what was written, not by string search alone: ``index.html`` is parsed
(the fixed page: two external classic scripts, a linked sheet, no inline code, no handler, no
style, nothing the data made); ``data.js`` is read token by token (one assignment of one
JSON string literal, which a JSON reader consumes to its last character, so nothing in it can
end the string or the script); and the page is run on the DOM harness, whose tree is walked
for every element and attribute: Overview, Breakdown (every dimension), Sessions, every
Session drill-down, Quality, Build Details and Data health. The attacks must reach the
page, as text, or the test proves nothing.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest
from dashboard_hostile_corpus import ATTACKS, FILE_NAMES, write_corpus
from dashboard_page_support import (
    heading_text,
    require_node,
    run,
    run_page,
    text_of,
    texts,
    unsafe_nodes,
    walk,
)

from alr_emit.dashboard import site

# The attacks a record carries to the page (a lone surrogate's line is refused by the loader).
SHOWN = {k: v for k, v in ATTACKS.items() if k != "surrogate"}
# Text that, as markup or an attribute, would run something.
ACTIVE = ("<", "javascript:", "onerror", "onload")
BAD_TAGS = ("script", "img", "iframe", "style", "object", "embed", "link", "base", "form",
            "meta")
SCREENS = ("Overview", "Breakdown", "Sessions", "Session Drill-Down", "Quality")
DIMENSIONS = ("project", "task", "client", "cost_center", "work_type", "credential", "agent", "model",
              "provider", "harness", "harness_version", "task_class", "outcome", "session", "tag",
              "day", "week", "month")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("hostile-escaping")
    corpus = write_corpus(tmp / "in")
    out = tmp / "site"
    code, text = run("dashboard", "--out", out, "--include-synthetic",
                     "--price-book", corpus["book"], *corpus["files"])
    assert code == 0, text
    return out


def doc_of(built):
    return site.read_data_js((built / "data.js").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ the written files, parsed


class _Parsed(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements, self.bodies, self.comments, self.decls = [], [], [], []
        self._open = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, attrs))
        self._open.append(tag)

    def handle_endtag(self, tag):
        if self._open and self._open[-1] == tag:
            self._open.pop()

    def handle_data(self, data):
        if self._open and self._open[-1] in ("script", "style") and data.strip():
            self.bodies.append((self._open[-1], data))

    def handle_comment(self, data):
        self.comments.append(data)

    def handle_decl(self, decl):
        self.decls.append(decl)


def test_index_html_parses_to_the_fixed_page_and_nothing_from_the_data(built):
    text = (built / "index.html").read_text(encoding="utf-8")
    assert text == site.INDEX_HTML
    page = _Parsed()
    page.feed(text)
    page.close()
    assert page.bodies == [] and page.comments == [] and page.decls == ["doctype html"]
    tags = [t for t, _ in page.elements]
    assert tags.count("script") == 2 and "style" not in tags and "base" not in tags
    assert [dict(a)["src"] for t, a in page.elements if t == "script"] == ["data.js", "dashboard.js"]
    assert [dict(a)["href"] for t, a in page.elements if t == "link"] == ["dashboard.css"]
    for tag, attrs in page.elements:
        for key, value in attrs:
            assert not key.startswith("on") and key != "style", (tag, key)
            assert not any(a in (value or "") for a in ACTIVE[1:]), (tag, key)


def test_data_js_is_one_assignment_of_one_string_literal_read_to_its_end(built):
    text = (built / "data.js").read_text(encoding="utf-8")
    assert text.isascii() and text.count("\n") == 1
    assert text.startswith(site.DATA_JS_PREFIX) and text.endswith(site.DATA_JS_SUFFIX)
    literal = text[len(site.DATA_JS_PREFIX):-len(site.DATA_JS_SUFFIX)]
    # one JSON string token, consumed to its last character: nothing after it, no second token
    value, end = json.JSONDecoder().raw_decode(literal)
    assert end == len(literal) and isinstance(value, str)
    # a JSON string literal of ASCII with no raw line terminator is the same string in JavaScript
    assert not re.search(r"[\x00-\x1f\x7f]", literal)
    for char in "<>&":
        assert char not in literal
    assert not re.search(r"</\s*script|<!--", text, re.IGNORECASE)
    # the second reading (JSON.parse) gives the document, every attack in it unchanged
    doc = json.loads(value)
    assert doc == doc_of(built)
    held = json.dumps(doc, ensure_ascii=False)
    for key, attack in SHOWN.items():
        assert json.dumps(attack, ensure_ascii=False)[1:-1] in held, key


def test_the_script_and_the_sheet_are_the_shipped_files(built):
    for name in ("dashboard.js", "dashboard.css"):
        assert (built / name).read_text(encoding="utf-8") == \
            (site.STATIC_DIR / name).read_text(encoding="utf-8"), name


# ------------------------------------------------------------------ every screen, run


@pytest.fixture(autouse=False)
def node():
    require_node()


def go(built, **kw):
    page = run_page(built, None, **kw)
    assert page["error"] is None, page["error"]
    return page


def inert(tree):
    """No element or attribute the data made; every attack, if shown, is text."""
    assert unsafe_nodes(tree) == []
    found = [n["tag"] for n in walk(tree) if n.get("tag") in BAD_TAGS and n.get("ns") is None]
    assert found == []
    for n in walk(tree):
        for name, value in n.get("attrs", {}).items():
            assert not any(a in value for a in ACTIVE), (n.get("tag"), name, value[:80])
            assert not any(a in value for a in SHOWN.values()), (n.get("tag"), name, value[:80])


def section(tree, name):
    return next(n for n in walk(tree) if n.get("tag") == "section" and n["children"]
                and heading_text(n["children"][0]) == name)


def health(tree):
    """Data health and the lists after it (each list has a heading of its own)."""
    nodes = list(walk(tree))
    start = next(i for i, n in enumerate(nodes) if n.get("attrs", {}).get("id") == "health")
    return nodes[start:]


def test_every_screen_draws_the_attacks_as_text_only(built, node):
    page = go(built, actions=[{"ctl": "sessions-synthetic", "check": True}])
    inert(page["tree"])
    for name in SCREENS[:3] + SCREENS[4:]:
        section(page["tree"], name)                      # each screen is drawn
    shown = "\n".join(texts(page["tree"]))
    for key in ("script", "img", "js_url", "script_close", "rlo", "line_sep", "nul", "withheld",
                "token_shaped"):
        assert ATTACKS[key] in shown, key                # the attack arrived, as text
    assert any(len(t) > 10 * 1024 for t in texts(page["tree"]))
    health_text = "\n".join(n["text"] for n in health(page["tree"]) if "text" in n)
    assert "x-hq<script>/1.0: 1" in health_text         # a schema name, in Data health
    assert FILE_NAMES[1] in health_text                  # a problem line names its file
    assert "not valid Unicode" in health_text
    assert "hq-corr-crossed" + ATTACKS["script_close"] in health_text
    assert "hq-alr-crossed: cross-request" in health_text
    (details,) = [n for n in walk(page["tree"]) if n.get("tag") == "details"]
    inputs = "\n".join(texts(details))                   # Build Details lists each input
    assert all(name in inputs for name in FILE_NAMES)


@pytest.mark.parametrize("dim", DIMENSIONS)
def test_every_breakdown_dimension_draws_the_attacks_as_text_only(built, node, dim):
    page = go(built, pivots=[{"down": [dim]}])
    inert(page["tree"])
    cells = "\n".join(texts(section(page["tree"], "Breakdown")))
    assert page["pivots"][0]["table"]["body"]
    if dim in ("agent", "session", "credential", "model", "provider", "harness",
               "harness_version"):
        assert ATTACKS["img"] in cells and ATTACKS["script_close"] in cells, dim


def test_every_session_drills_down_as_text_only(built, node):
    names = doc_of(built)["dicts"]["session"]
    assert len(names) >= len(SHOWN)
    for code, name in enumerate(names):
        page = go(built, fragment=f"#drill1;i={code};s=1")
        inert(page["tree"])
        assert page["drill"] is not None, name[:40]
        assert page["drill"]["drill"]["label"] in (name, json.dumps(name)), name[:40]
        assert name in "\n".join(texts(section(page["tree"], "Session Drill-Down")))


def test_the_quality_screen_draws_the_attacks_as_text_only(built, node):
    page = go(built)
    quality = "\n".join(texts(section(page["tree"], "Quality")))
    assert ATTACKS["img"] in quality and ATTACKS["script"] in quality
    inert(page["tree"])
