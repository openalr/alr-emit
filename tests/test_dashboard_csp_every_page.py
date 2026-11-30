"""The strict policy and the no-external-script rule, on every html file every build writes.

Every set the dashboard tests build, the hostile corpus and the grep corpus, each built plain and
with ``--redact``: every ``*.html`` file in the output is parsed, and ``page_faults`` must find
nothing. The rules: exactly one Content-Security-Policy meta element, before any script or
stylesheet, whose directives are exactly ``default-src 'none'; script-src 'self'; style-src
'self'; base-uri 'none'; form-action 'none'`` (no ``unsafe-*``, no host, no scheme, no
wildcard); every script external, classic and one of the directory's own files (a bare name,
no scheme, no ``//``, no path out of it), with no body; every stylesheet a linked file of the
directory; no inline style, no handler attribute, no ``javascript:`` value, no ``base``, no
``iframe``/``object``/``embed``/``form``.
"""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

import pytest
from dashboard_page_support import run
from test_dashboard_redact_grep_sets import GREP_SETS, input_of

from alr_emit.dashboard import site

STRICT = {"default-src": ["'none'"], "script-src": ["'self'"], "style-src": ["'self'"],
          "base-uri": ["'none'"], "form-action": ["'none'"]}
OWN_FILES = set(site.SITE_FILES)
FORBIDDEN_TAGS = {"base", "iframe", "object", "embed", "form", "frame", "frameset", "style"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, dict]] = []
        self.bodies: list[str] = []
        self._open: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, {k: v or "" for k, v in attrs}))
        self._open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.elements.append((tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        if tag in self._open:
            del self._open[len(self._open) - 1 - self._open[::-1].index(tag):]

    def handle_data(self, data):
        if self._open and self._open[-1] in ("script", "style") and data.strip():
            self.bodies.append(self._open[-1])


def _own_file(ref: str) -> bool:
    return ref in OWN_FILES and "/" not in ref and "\\" not in ref and ":" not in ref


def page_faults(text: str) -> list[str]:
    """Every way ``text`` breaks the strict policy or the no-external-script rule."""
    page = _Page()
    page.feed(text)
    page.close()
    faults = [f"inline {kind} body" for kind in page.bodies]
    metas = [(i, a) for i, (t, a) in enumerate(page.elements)
             if t == "meta" and a.get("http-equiv", "").lower() == "content-security-policy"]
    if len(metas) != 1:
        return [*faults, f"{len(metas)} policy meta elements"]
    at, meta = metas[0]
    directives = {}
    for part in meta.get("content", "").split(";"):
        words = part.split()
        if words:
            directives.setdefault(words[0].lower(), []).extend(words[1:])
    if directives != STRICT:
        faults.append(f"policy {meta.get('content')!r}")
    for i, (tag, attrs) in enumerate(page.elements):
        loads = tag == "script" or (tag == "link" and "stylesheet" in attrs.get("rel", "").split())
        if loads and i < at:
            faults.append(f"{tag} before the policy")
        if tag in FORBIDDEN_TAGS:
            faults.append(f"element {tag}")
        if tag == "script":
            if not _own_file(attrs.get("src", "")):
                faults.append(f"script src {attrs.get('src')!r}")
            if attrs.get("type", "").strip().lower() not in ("", "text/javascript"):
                faults.append(f"script type {attrs.get('type')!r}")
        if tag == "link" and not _own_file(attrs.get("href", "")):
            faults.append(f"link href {attrs.get('href')!r}")
        for name, value in attrs.items():
            if name.startswith("on") or name == "style" or name == "srcdoc":
                faults.append(f"attribute {name} on {tag}")
            if value.strip().lower().startswith(("javascript:", "data:", "vbscript:")):
                faults.append(f"attribute {name}={value!r} on {tag}")
    return faults


def html_files(out: Path) -> list[Path]:
    return sorted(p for p in out.rglob("*") if p.suffix.lower() in (".html", ".htm"))


@pytest.mark.parametrize("flags", [(), ("--redact",)], ids=["plain", "redact"])
@pytest.mark.parametrize("name,make", GREP_SETS, ids=[n for n, _ in GREP_SETS])
def test_every_html_file_of_every_build_has_the_strict_policy(tmp_path, name, make, flags):
    paths, extra, _ = input_of(tmp_path / "in", make)
    out = tmp_path / "site"
    code, text = run("dashboard", "--out", out, "--include-synthetic", *flags, *extra, *paths)
    assert code == 0, text
    pages = html_files(out)
    assert [p.name for p in pages] == ["index.html"]
    for page in pages:
        assert page_faults(page.read_text(encoding="utf-8")) == [], page.name


def test_the_template_itself_passes():
    assert page_faults(site.INDEX_HTML) == []


GOOD_HEAD = ('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
             'script-src \'self\'; style-src \'self\'; base-uri \'none\'; form-action \'none\'">')


@pytest.mark.parametrize("page,fault", [
    ("<html><head></head></html>", "0 policy meta elements"),
    (GOOD_HEAD + GOOD_HEAD, "2 policy meta elements"),
    (GOOD_HEAD.replace("'self'; style", "'self' 'unsafe-inline'; style"), "policy"),
    (GOOD_HEAD.replace("default-src 'none'", "default-src *"), "policy"),
    (GOOD_HEAD.replace("; form-action 'none'", ""), "policy"),
    (GOOD_HEAD.replace("'self'; style", "'self' https:; style"), "policy"),
    ('<script src="data.js"></script>' + GOOD_HEAD, "script before the policy"),
    (GOOD_HEAD + "<script>alert(1)</script>", "inline script body"),
    (GOOD_HEAD + '<script src="https://cdn.example.invalid/x.js"></script>', "script src"),
    (GOOD_HEAD + '<script src="//cdn.example.invalid/x.js"></script>', "script src"),
    (GOOD_HEAD + '<script src="../dashboard.js"></script>', "script src"),
    (GOOD_HEAD + '<script src="other.js"></script>', "script src"),
    (GOOD_HEAD + '<script type="module" src="dashboard.js"></script>', "script type"),
    (GOOD_HEAD + '<link rel="stylesheet" href="https://cdn.example.invalid/x.css">', "link href"),
    (GOOD_HEAD + "<style>body{}</style>", "inline style body"),
    (GOOD_HEAD + '<base href="https://cdn.example.invalid/">', "element base"),
    (GOOD_HEAD + '<main onclick="x()"></main>', "attribute onclick on main"),
    (GOOD_HEAD + '<main style="color:red"></main>', "attribute style on main"),
    (GOOD_HEAD + '<a href="javascript:alert(1)">x</a>', "attribute href="),
    (GOOD_HEAD + '<iframe srcdoc="x"></iframe>', "element iframe"),
])
def test_each_rule_finds_its_fault(page, fault):
    faults = page_faults(page)
    assert any(f.startswith(fault) for f in faults), faults
