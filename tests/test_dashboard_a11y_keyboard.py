"""Keyboard reach and focus order over the whole dashboard (WCAG 2.2 SC 2.1.1, 2.1.2, 2.4.3, 2.4.7).

The source tests read the script and the stylesheet and run without a JavaScript runtime. The
page tests run the built page on the fake DOM (tests/dashboard_dom_harness.js) and skip where no
runtime is installed, like every other page test.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_page_support import build_site, heading_text, plain_records, require_node, run_page, text_of, walk
from dashboard_session_support import code_of_session, drill_docs, sessions_page
from dashboard_view_support import data_of

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
CSS = (STATIC / "dashboard.css").read_text(encoding="utf-8")
NATIVE = {"button", "input", "select", "a"}
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)
MAKES_PANEL = re.compile(r'\b(?:scrollPanel|panel)\("|el\("section", null, "panel"\)')
MAKES_CONTROL = re.compile(r'el\("(?:button|input|select|a)"[,)]|\banchor\(|\bdrillLink\(|\bmakePicker\(|\bperiodControls\(')


def functions():
    return {name: body for name, body in FUNCTION.findall(JS)}


# ---------------------------------------------------------------- the source (runs everywhere)

def test_a_panel_with_a_table_and_no_control_is_its_own_keyboard_stop():
    """A .panel scrolls sideways (overflow-x: auto). A keyboard reaches that scroll only through a
    control inside it, so a panel whose table has none must itself be in the tab order."""
    assert re.search(r"\.panel \{[^}]*overflow-x: auto", CSS)
    checked = []
    for name, body in functions().items():
        if not MAKES_PANEL.search(body) or not re.search(r"\btable\(", body):
            continue
        if MAKES_CONTROL.search(body):
            continue
        checked.append(name)
        assert "scrollPanel(" in body, f"{name} draws a table in a scrolling panel with no keyboard stop"
    assert sorted(checked) == ["costPanel", "forWhatPanel", "headlineFigures"]
    stop = functions()["scrollPanel"]
    for attr in ('setAttribute("tabindex", "0")', 'setAttribute("role", "region")', 'setAttribute("aria-label", title)'):
        assert attr in stop


def test_every_table_in_a_scrolling_panel_has_a_keyboard_stop_of_its_own():
    """A table drawn into a .panel next to controls (the Breakdown, the Session drill-down) is
    still wider than the panel on a narrow screen, so it goes in tableWrap(): its own focusable,
    named region. table() is called directly only by tableWrap, by the three scrollPanel panels
    and by the Totals and Data health sections, which sit in the page itself (page scroll)."""
    direct = sorted(name for name, body in functions().items()
                    if re.search(r"(?<![\w.])table\(", body))
    assert direct == ["costPanel", "forWhatPanel", "headlineFigures", "healthSection",
                      "tableWrap", "totalsSection"]
    assert JS.count('host.appendChild(tableWrap("Breakdown table", b.table, cfg.across === null') == 1
    assert JS.count('host.appendChild(tableWrap("Session drill-down table", model, DRILL_PRIMARY));') == 1
    wrap = functions()["tableWrap"]
    for attr in ('setAttribute("tabindex", "0")', 'setAttribute("role", "region")',
                 'setAttribute("aria-label", label)'):
        assert attr in wrap


def test_no_tab_stop_is_positive_and_every_listener_is_on_a_native_control():
    assert not re.search(r'setAttribute\("tabindex", "[1-9]', JS)
    assert re.findall(r'setAttribute\("tabindex", "(-?\d+)"\)', JS) == ["0", "-1", "0"]
    # every element the script listens on is made by el() with a native tag, never a div or span
    listened = set(re.findall(r"\b(\w+)\.addEventListener\(", JS)) - {"window", "c", "select"}
    made = dict(re.findall(r"\bvar (\w+) = el\(\"(\w+)\"", JS))
    assert listened and all(made.get(name) in NATIVE for name in listened), {n: made.get(n) for n in listened}


def test_the_layout_never_reorders_the_reading_order():
    """Tab order is DOM order; nothing in the stylesheet moves a box away from its DOM place."""
    for pattern in (r"\border\s*:", r"flex-direction\s*:\s*\w+-reverse", r"grid-auto-flow\s*:\s*dense",
                    r"\bfloat\s*:", r"position\s*:\s*(absolute|fixed)", r"grid-(row|column|area)\s*:"):
        assert not re.search(pattern, CSS), pattern


def test_opening_a_session_moves_focus_to_the_drill_down_heading():
    body = functions()["drillScreen"]
    assert 'var heading = sectionHeading("Session Drill-Down", "session-drill-down");' in body
    assert 'heading.setAttribute("tabindex", "-1");' in body
    after = body[body.index("present(cfg.code, cfg.includeSynthetic);"):]
    assert 'if (!initial && typeof heading.focus === "function") { heading.focus(); }' in after.split("\n    }\n")[0]


TITLE_HIDE = ".title-prefix { display: none; }"
NARROW_TITLE_HIDE = "@media (max-width: 40rem) {\n  " + TITLE_HIDE + "\n}"
# The page's two hidden-attribute rules, each taken out by its exact text, once.
HIDDEN_ATTRIBUTE_RULES = (".periodbar [hidden] { display: none; }", ".pickerbody[hidden] { display: none; }")
# A hide, read after comments are taken out and the text is lower-cased (CSS names and keywords
# are case-insensitive).
HIDES = re.compile(r"display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)")
# A rule; the last one may be left unclosed at the end of the sheet (a browser closes it there).
RULE = re.compile(r"([^{}]*)\{([^{}]*)(?:\}|\Z)")
# A CSS escape: a backslash and one to six hex digits (with one optional whitespace after), or a
# backslash and any other character, which stands for itself.
ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|\\(.)", re.DOTALL)


def _unescaped(css):
    """The text with each CSS escape read as the character it stands for, as a browser reads it."""
    def one(m):
        if m.group(1) is None:
            return m.group(2)
        code = int(m.group(1), 16)
        return chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else chr(0xFFFD)
    return ESCAPE.sub(one, css)


def hidden_rule_problems(css):
    """What hides a box other than the hidden attribute and the one narrow-screen title rule.

    The title's prefix may be hidden by exactly one rule, inside the 40rem query; the same rule at
    top level, or inside any other width query, hides the wide title too and is refused. Every
    other rule that hides is refused, each selector of its selector list named on its own."""
    problems = []
    if css.count(NARROW_TITLE_HIDE) != 1:
        problems.append("the 40rem title rule is not there exactly once")
    if css.count(TITLE_HIDE) != 1:
        problems.append("the title prefix is hidden outside the 40rem query")
    rest = css.replace(NARROW_TITLE_HIDE, "", 1)
    for rule in HIDDEN_ATTRIBUTE_RULES:
        rest = rest.replace(rule, "", 1)
    rest = _unescaped(re.sub(r"/\*.*?\*/", "", rest, flags=re.DOTALL)).lower()
    for selectors, body in RULE.findall(rest):
        if HIDES.search(body):
            for selector in selectors.split(","):
                problems.append(f"{selector.strip()!r} is hidden by a rule other than the hidden attribute")
    return problems


def test_hidden_parts_are_hidden_by_the_hidden_attribute_and_leave_the_tab_order():
    assert ".periodbar [hidden] { display: none; }" in CSS and ".pickerbody[hidden] { display: none; }" in CSS
    # the one other hidden box is the title's prefix on a narrow screen: plain text, never a stop
    assert hidden_rule_problems(CSS) == []


@pytest.mark.parametrize("mutated", [
    CSS + "\n@media (max-width: 90rem) {\n  " + TITLE_HIDE + "\n}\n",
    CSS + "\n" + TITLE_HIDE + "\n",
    CSS.replace(NARROW_TITLE_HIDE, NARROW_TITLE_HIDE.replace("40rem", "90rem")),
    CSS.replace(NARROW_TITLE_HIDE, TITLE_HIDE),
], ids=["second-wider-query", "top-level", "other-width-only", "top-level-only"])
def test_the_title_prefix_is_hidden_only_inside_the_40rem_query(mutated):
    assert mutated != CSS
    assert hidden_rule_problems(mutated)


@pytest.mark.parametrize("rule", [
    ".title-prefix, [hidden] { display: none; }",
    ".title-prefix { DISPLAY: NONE; }",
    ".title-prefix { display:/**/none; }",
    ".title-prefix { visibility: collapse; }",
    ".title-prefix { display: n\\6f ne; }",
    ".title-prefix { displa\\79 : none; }",
    ".title-prefix { display: \\none; }",
    ".title-prefix { display: none",
], ids=["in-a-selector-list-with-hidden", "upper-case", "comment-in-the-value", "visibility-collapse",
        "escape-in-the-value", "escape-in-the-name", "escaped-letter", "unclosed-final-rule"])
def test_an_every_width_hide_of_the_title_prefix_is_refused_however_it_is_spelled(rule):
    mutated = CSS + "\n" + rule + "\n"
    assert hidden_rule_problems(CSS) == []
    assert "'.title-prefix' is hidden by a rule other than the hidden attribute" in hidden_rule_problems(mutated)


# ---------------------------------------------------------------- the page (needs a JS runtime)

@pytest.fixture(scope="module")
def overview_site(tmp_path_factory):
    require_node()
    return build_site(tmp_path_factory.mktemp("a11y-keys"), plain_records())


@pytest.fixture(scope="module")
def drill_site(tmp_path_factory):
    require_node()
    return build_site(tmp_path_factory.mktemp("a11y-drill"), drill_docs(), "site", "--tz", "utc")


def test_page_every_listener_is_native_and_every_stop_is_named(overview_site):
    page = run_page(overview_site)
    assert page["error"] is None, page["error"]
    for node in walk(page["tree"]):
        if "tag" not in node:
            continue
        if {"click", "keydown", "change", "input"} & set(node.get("listens", [])):
            assert node["tag"] in NATIVE, node["tag"]
        stop = node["attrs"].get("tabindex")
        if stop == "0":
            assert node["attrs"].get("role") == "region" and node["attrs"].get("aria-label"), node["attrs"]
        assert stop in (None, "0", "-1"), stop


def test_page_overview_panels_with_tables_are_keyboard_regions(overview_site):
    page = run_page(overview_site)
    regions = [n["attrs"]["aria-label"] for n in walk(page["tree"])
               if n.get("tag") == "section" and n.get("attrs", {}).get("tabindex") == "0"]
    assert regions == ["Cost", "For What", "Headline Figures"]
    for n in walk(page["tree"]):
        if n.get("tag") == "section" and n.get("attrs", {}).get("tabindex") == "0":
            assert heading_text(n["children"][0]) == n["attrs"]["aria-label"]


def test_page_opening_a_session_moves_focus_to_its_drill_down(drill_site):
    doc = data_of(drill_site)
    code = code_of_session(doc, "run-2")
    page = sessions_page(drill_site, {"hash": f"#drill1;i={code}"})
    step = page["steps"][-1]
    # the heading's text ends with its way back to the top (the harness reads all its text)
    assert step["focusTag"] == "h2" and step["focusText"] == "Session Drill-Down" + chr(0x2191) + " Back to Top"
    assert step["drill"]["drill"]["label"] == "run-2"


def test_page_a_session_named_by_the_address_at_load_takes_no_focus(drill_site):
    doc = data_of(drill_site)
    code = code_of_session(doc, "run-1")
    page = sessions_page(drill_site, {"hash": "#health"}, fragment=f"#drill1;i={code}")
    assert page["steps"][-1]["focusTag"] is None
