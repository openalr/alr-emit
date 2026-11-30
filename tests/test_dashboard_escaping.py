"""Output escaping: the data cannot close its script, the page has no inline code,
the policy is strict, and the script never uses an HTML-parsing sink."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest
from dashboard_page_support import module_syntax, plain_records, run, write_jsonl

from alr_emit.dashboard import site

HOSTILE_STRINGS = [
    "</script>", "</SCRIPT >", "<!--", "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>", '"><svg/onload=alert(1)>', "javascript:alert(1)",
    "a\u2028b", "a\u2029b", "&lt;&amp;", "\\", "\\</script>", "'; alert(1); //", "\u00e9\U0001f600",
]

FORBIDDEN_JS = [
    r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\s*\.\s*write",
    r"\beval\b", r"new\s+Function", r"\bFunction\s*\(", r"\bon[a-z]+\s*=",
    r"setAttribute\s*\(\s*['\"]\s*on", r"setAttribute\s*\(\s*['\"]style", r"\.style\b",
    r"createContextualFragment", r"DOMParser", r"srcdoc", r"setTimeout\s*\(\s*['\"]",
    r"setInterval\s*\(\s*['\"]", r"\bimport\s*\(", r"\bfetch\s*\(", r"XMLHttpRequest",
    r"WebSocket", r"sendBeacon", r"location\s*=", r"location\.href\s*=",
]


@pytest.fixture
def built(tmp_path):
    records = write_jsonl(tmp_path / "r.jsonl", plain_records())
    out = tmp_path / "site"
    assert run("dashboard", "--out", out, records)[0] == 0
    return out


def test_script_safe_json_has_no_character_that_can_leave_a_string_context():
    text = site.script_safe_json({"k": HOSTILE_STRINGS, "<key>": "</script>"})
    for char in "<>&\u2028\u2029":
        assert char not in text
    assert text.isascii()
    assert "</" not in text and "<!--" not in text


def test_script_safe_json_reads_back_as_the_same_document():
    doc = {"k": HOSTILE_STRINGS, "</script>": [1, 2.5, None, True]}
    assert json.loads(site.script_safe_json(doc)) == doc


def test_data_js_is_one_assignment_and_cannot_hold_a_closing_tag():
    text = site.data_js({"x": HOSTILE_STRINGS})
    assert text.startswith("window.ALR_DASHBOARD_DATA=JSON.parse(\"")
    assert text.count("\n") == 1 and text.endswith("\");\n")
    assert not re.search(r"</\s*script", text, re.IGNORECASE)


PROTOTYPE_KEYS = {"__proto__": 1, "constructor": 2, "hasOwnProperty": 3, "toString": 4}


def test_data_js_holds_the_json_text_as_one_string_literal_that_reads_back_exactly():
    doc = {"other_schemas": PROTOTYPE_KEYS, "k": HOSTILE_STRINGS, "</script>": "\u2028"}
    text = site.data_js(doc)
    literal = text[len("window.ALR_DASHBOARD_DATA=JSON.parse("):-len(");\n")]
    assert literal.isascii()
    for char in "<>&\u2028\u2029":
        assert char not in literal
    assert literal[0] == literal[-1] == '"'
    decoded = json.loads(literal)               # one JSON string token, as JavaScript reads it
    assert isinstance(decoded, str)
    assert json.loads(decoded) == doc           # what JSON.parse gets is the document's JSON
    assert list(json.loads(decoded)["other_schemas"]) == list(PROTOTYPE_KEYS)
    assert site.read_data_js(text) == doc


def test_non_finite_numbers_are_refused_rather_than_emitted():
    with pytest.raises(ValueError):
        site.script_safe_json({"x": float("nan")})


class _Audit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts, self.attrs, self.tags, self.metas, self.text = [], [], [], [], []
        self.links = []
        self._in = None

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, k, v) for k, v in attrs]
        if tag == "script":
            self.scripts.append(dict(attrs))
        if tag == "meta":
            self.metas.append(dict(attrs))
        if tag == "link":
            self.links.append(dict(attrs))
        self._in = tag

    def handle_endtag(self, tag):
        self._in = None

    def handle_data(self, data):
        if self._in in ("script", "style"):
            self.text.append((self._in, data))


def test_the_page_has_no_inline_script_style_or_handler(built):
    audit = _Audit()
    audit.feed((built / "index.html").read_text())
    assert audit.text == []                     # no script or style body
    assert "style" not in audit.tags
    assert all(s.get("src") for s in audit.scripts) and len(audit.scripts) == 2
    for tag, key, value in audit.attrs:
        assert not key.startswith("on"), (tag, key)
        assert key != "style", tag
        assert not (value or "").lower().lstrip().startswith("javascript:"), (tag, key)


CLASSIC_SCRIPT_TYPES = {"", "text/javascript"}
LINE_START_ONLY = re.compile(r"^\s*(?:import|export)\b|\bimport\s*\.\s*meta\b", re.MULTILINE)


def test_every_script_is_a_classic_external_script_and_every_style_a_linked_sheet(built):
    """A module script is blocked on file:// (CORS), so the page must stay classic-only."""
    audit = _Audit()
    audit.feed((built / "index.html").read_text())
    assert [s.get("src") for s in audit.scripts] == ["data.js", "dashboard.js"]
    for attrs in audit.scripts:
        assert (attrs.get("type") or "").strip().lower() in CLASSIC_SCRIPT_TYPES, attrs
        assert "nomodule" not in attrs, attrs
    assert [body for kind, body in audit.text if kind == "script"] == []
    assert "style" not in audit.tags
    sheets = [link for link in audit.links if "stylesheet" in (link.get("rel") or "").lower().split()]
    assert [link.get("href") for link in sheets] == ["dashboard.css"]
    assert all(link.get("href") for link in audit.links)
    for name in ("dashboard.js", "data.js"):
        source = (built / name).read_text()
        assert module_syntax(source) == [], name


def test_the_policy_is_strict(built):
    audit = _Audit()
    audit.feed((built / "index.html").read_text())
    csp = [m["content"] for m in audit.metas
           if m.get("http-equiv", "").lower() == "content-security-policy"]
    assert len(csp) == 1
    directives = {d.split()[0]: d.split()[1:] for d in csp[0].split(";") if d.strip()}
    assert directives["default-src"] == ["'none'"]
    assert directives["script-src"] == ["'self'"]
    assert directives["style-src"] == ["'self'"]
    assert set(directives) == {"default-src", "script-src", "style-src", "base-uri", "form-action"}
    for unused in ("img-src", "font-src", "connect-src", "media-src", "object-src", "frame-src"):
        assert unused not in directives, unused             # falls back to default-src 'none'
    assert "unsafe-inline" not in csp[0] and "unsafe-eval" not in csp[0]
    assert "*" not in csp[0] and "http" not in csp[0]


def test_the_policy_precedes_every_script_and_stylesheet(built):
    html = (built / "index.html").read_text()
    policy = html.index("Content-Security-Policy")
    assert policy < html.index("<script") and policy < html.index("<link")


@pytest.mark.parametrize("pattern", FORBIDDEN_JS)
def test_the_page_script_never_uses_a_parsing_or_executing_sink(built, pattern):
    source = (built / "dashboard.js").read_text()
    assert re.search(pattern, source) is None, pattern


def test_the_stylesheet_fetches_nothing_and_runs_nothing(built):
    css = (built / "dashboard.css").read_text()
    assert not re.search(r"url\s*\(|@import|expression\s*\(|javascript:", css, re.IGNORECASE)


def ci_branch_fails(call):
    """``call`` must FAIL ("CI is set"): a skip, or a return, is a failure of this check.

    A bare ``pytest.raises(fail.Exception)`` would let a skip out of ``call`` end the test as
    SKIPPED, which is how a disabled CI branch would have gone unnoticed.
    """
    try:
        call()
    except pytest.skip.Exception:
        pytest.fail("CI is set and node is missing, and the page test SKIPPED: the CI branch "
                    "of require_node is disabled", pytrace=False)
    except pytest.fail.Exception as failed:
        assert "CI is set" in str(failed)
        return
    pytest.fail("CI is set and node is missing, and the page test went on: the CI branch "
                "of require_node is disabled", pytrace=False)


def test_the_page_tests_skip_without_node_locally_and_fail_without_it_in_ci(monkeypatch):
    """The DOM-sink guard runs only on node: CI must never lose it to a silent skip."""
    import dashboard_page_support as support

    monkeypatch.setattr(support, "NODE", None)
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception):
        support.require_node()
    monkeypatch.setenv("CI", "true")
    ci_branch_fails(support.require_node)
    ci_branch_fails(lambda: support.run_page("unused"))
    monkeypatch.setattr(support, "NODE", "/usr/bin/node")
    support.require_node()                      # node present: no skip, no failure


def test_the_ci_check_fails_when_the_ci_branch_is_disabled(monkeypatch):
    """The check above is itself checked: a require_node with no CI branch makes it fail."""
    import dashboard_page_support as support

    def without_ci_branch():
        if support.NODE is None:
            pytest.skip("node is not installed; the page is not run")

    def returns_quietly():
        return None

    monkeypatch.setattr(support, "NODE", None)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="CI branch of require_node is disabled"):
        ci_branch_fails(without_ci_branch)
    with pytest.raises(pytest.fail.Exception, match="went on"):
        ci_branch_fails(returns_quietly)


def test_no_page_test_gates_on_node_with_a_plain_skip():
    from pathlib import Path

    plain_gate = re.compile(r"skipif\(\s*NODE\s+is\s+None")
    here = Path(__file__).resolve().parent
    gated = [p.name for p in sorted(here.glob("*.py")) if plain_gate.search(p.read_text())]
    assert gated == [], gated


MODULE_STATEMENTS = [
    "})();export {};",
    "var a = 1; import b from 'c';",
    "export default 1;",
    "if (a) { export const b = 1; }",
    "f();\nimport {x} from \"y\";",
    "a = 1; import.meta.url;",
    "x();/* c */export const k = 2;",
    "const t = `${1}`;export {};",
]
NOT_MODULE_SYNTAX = [
    "var s = 'export default';",
    'var s = "a; import b from \'c\'";',
    "// import x from 'y'\nvar a = 1;",
    "/* export const a = 1; */ var b = 2;",
    "var t = `export {}; import x`;",
    "a.export = 1; a.import(2); var importer = 1; var exported = 2;",
    "var o = {export: 1, import: 2};",
    "var q = \"say \\\"export\\\" twice\"; var r = 1;",
]


@pytest.mark.parametrize("source", MODULE_STATEMENTS)
def test_a_module_statement_is_found_anywhere_on_a_line(source):
    assert module_syntax(source), source


@pytest.mark.parametrize("source", NOT_MODULE_SYNTAX)
def test_import_and_export_in_strings_comments_and_names_are_not_module_syntax(source):
    assert module_syntax(source) == [], source


def test_the_old_line_start_pin_missed_a_statement_after_other_code():
    source = "(function () { return 1; })();export {};"
    assert LINE_START_ONLY.search(source) is None      # the old pin: green on module syntax
    assert module_syntax(source) != []                 # the new one: red
