"""Title case on the page: every h1, h2 and h3 and every table's header row the page draws has the
first letter of each word in capitals (a word starts after a space, "(", "-" or "/"; "API" and
"USD" stay as they are). A record's value is never changed (a project code, a session, a check key,
a column dimension's values), and a CSV keeps its column names as they always were.

The first tests read the script (no node): they find every heading and header row the source
draws, not a hand list, so a heading or header added later is held to the same rule. The last test
runs the page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_page_support import (
    HEADING_TITLES,
    PANEL_LABELS,
    build_site,
    heading_text,
    plain_records,
    run_page,
    tables,
    text_of,
    title_case,
    walk,
)

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)
STRING = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
LOWER_WORD = re.compile(r"(^|[\s(/-])[a-z]")
TITLE_CASED = re.compile(r"titleCase\((?:[^()]|\([^()]*\))*\)")      # put in title case as it is drawn

# A heading or header cell drawn from something other than fixed text: the expression, and where
# its fixed words are held to the rule (each of those places is read below).
DRAWN_FROM = {
    "title": "a parameter: the callers' fixed titles (sectionHeading, panel, scrollPanel, barChart, listing)",
    "part.caption": "the caption: fixed text in the Earned Value model",
    "plan.title": "the plan's title: fixed words, the project code (a record's value) as it is",
    "entry.title": "the no-plan entry's title: fixed words, the project code as it is",
    '"Session: " + d.label': "fixed words, the session (a record's value) as it is",
    '"By " + dim.label': "fixed words, the Quality dimension's fixed name (QUALITY_DIMS)",
    "h": "a header row's names, each list read below",
    "dim.label": "the Quality dimension's fixed name (QUALITY_DIMS)",
    'titleCase(dimension("project").label)': "the dimension's name in title case",
}


def _function(name):
    return dict(FUNCTION.findall(JS))[name]


def _args(start: int) -> str:
    """The call's arguments from ``start`` (just inside its opening parenthesis) to its close."""
    depth, i = 0, start
    while True:
        c = JS[i]
        if c == '"':
            i = STRING.match(JS, i).end()
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return JS[start:i]
            depth -= 1
        i += 1


def _first(args: str) -> str:
    """The first argument of an argument list."""
    depth = 0
    i = 0
    while i < len(args):
        c = args[i]
        if c == '"':
            i = STRING.match(args, i).end()
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            return args[:i].strip()
        i += 1
    return args.strip()


def _literal(expr: str):
    m = STRING.fullmatch(expr)
    return m.group(1) if m else None


# The two headings that keep a word in lower case: Earned Value's no-plan captions, whose tag key
# "project:" is data (a record's tag, as it is written), not a label. Admitted as these two exact
# texts only: the word "project:" anywhere else is held to the rule.
NO_PLAN_CAPTIONS = ("In No Plan: Records With Two project: Values", "In No Plan: Records With No project: Tag")


def _ruled(text: str) -> bool:
    return text in NO_PLAN_CAPTIONS or LOWER_WORD.search(text) is None


def _check(expr: str, where: str, bad: list) -> None:
    """A heading's or header cell's expression: fixed text in title case, or a drawn-from
    expression whose fixed words are in title case."""
    text = _literal(expr)
    if text is not None:
        if not _ruled(text):
            bad.append(f"{where}: {text!r}")
        return
    if expr not in DRAWN_FROM:
        bad.append(f"{where}: drawn from {expr!r}, not a known source")
        return
    for piece in STRING.findall(TITLE_CASED.sub("", expr)):
        if not _ruled(piece):
            bad.append(f"{where}: {piece!r}")


def _calls(pattern: str):
    """Every call matching ``pattern`` (which ends at the opening parenthesis): its arguments."""
    return [_args(m.end()) for m in re.finditer(pattern, JS)]


def _array_cells(array_text: str) -> list:
    """The elements of an array literal's inside, top level only."""
    cells, depth, start, i = [], 0, 0, 0
    while i < len(array_text):
        c = array_text[i]
        if c == '"':
            i = STRING.match(array_text, i).end()
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            cells.append(array_text[start:i].strip())
            start = i + 1
        i += 1
    cells.append(array_text[start:].strip())
    return [c for c in cells if c]


def _header_rows() -> list:
    """Every header row the source spells out: (where, its cells)."""
    rows = []
    for pattern, where in ((r'(?<![\w.])table\(\[', "table"), (r'headers: \[', "headers"),
                           (r'var headers = \[', "headers"), (r'var SESSION_HEADERS = \[', "SESSION_HEADERS"),
                           (r'\n\s+\[(?="[^\n]*\]\.forEach\(function \(h, i\))', "header loop")):
        for m in re.finditer(pattern, JS):
            rows.append((where, _array_cells(_args(m.end()))))
    for args in _calls(r'(?<![\w.])evTable\('):
        second = _array_cells(args)[1]
        if second.startswith("["):
            rows.append(("evTable", _array_cells(second[1:-1])))
    return rows


def _named_table_rows(bad: list) -> list:
    """Every table(<name>, ...) call: the arrays that name is given (``var <name> = [`` or
    ``<name>: [``), each read as a header row. A name given no array literal is not read, so it
    is reported."""
    rows = []
    for args in _calls(r'(?<![\w.])(?<!function )table\('):
        first = _first(args)
        if first.startswith("["):
            continue                     # an array literal, read by _header_rows
        name = re.fullmatch(r"(?:\w+\.)*(\w+)", first)
        if name is None:
            bad.append(f"table: header row drawn from {first!r}, not read")
            continue
        found = list(re.finditer(rf'(?:\bvar {name.group(1)} = |(?<![\w.]){name.group(1)}: )\[', JS))
        if not found:
            bad.append(f"table: header row {first!r} is given no array literal that is read")
        for m in found:
            rows.append((f"table({first})", _array_cells(_args(m.end()))))
    return rows


# A header cell's text set after the cell is made, where the reader cannot hold it to the rule: each
# such statement is named here, exactly, with why it is not a header name. Any other is refused.
TEXT_SET_LATER = {
    "name.textContent = shown;": "the untagged-sessions table's row label: the session (a record's value), "
                                 "in a body row",
}
# The arrays a header row is drawn from (read by _header_rows and _named_table_rows), besides the
# names table() is called with.
HEADER_ARRAYS = ("headers", "SESSION_HEADERS", "DRILL_HEADERS")


def _unread_header_forms(js: str) -> list:
    """The header forms the source reader cannot read, each refused, not skipped:
    - a header cell made with single quotes, or with a space before its tag (el('th', ...), el( "th"));
    - a header cell's text set after it is made (``x = el("th"); x.textContent = ...``);
    - a header array grown, cut or written to after its literal (push, unshift, splice, ``a[i] =``)."""
    bad = [f"header cell not read: {m.group(0)!r}"
           for m in re.finditer(r"""(?<![\w.])(?:el|cell)\(\s*'|(?<![\w.])(?:el|cell)\(\s+["']""", js)]
    cells = set(re.findall(r"""(?<![\w.])(\w+)\s*=\s*(?:el|cell)\(\s*["']th["']""", js))
    for name in sorted(cells):
        for m in re.finditer(rf"(?<![\w.]){name}\s*\.\s*(?:textContent|innerText|innerHTML|nodeValue)\s*=[^=][^;\n]*;?", js):
            if m.group(0) not in TEXT_SET_LATER:
                bad.append(f"header cell text set later: {m.group(0)!r}")
    arrays = set(HEADER_ARRAYS)
    for args in _calls(r'(?<![\w.])(?<!function )table\('):
        found = re.fullmatch(r"(?:\w+\.)*(\w+)", _first(args))
        if found:
            arrays.add(found.group(1))
    for name in sorted(arrays):
        for m in re.finditer(rf"(?<![\w])(?:\w+\.)*{name}\s*(?:\.\s*(?:push|unshift|splice)\s*\(|\[[^\]]*\]\s*=[^=])", js):
            bad.append(f"header row {name} changed after its literal: {m.group(0)!r}")
    return bad


# ---------------------------------------------------------------- the source (runs everywhere)

def test_the_script_and_the_tests_spell_title_case_the_same_way():
    body = _function("titleCase")
    assert 'return String(text).replace(/(^|[\\s(\\/-])([a-z])/g, function (m, before, letter) {' in body
    assert "return before + letter.toUpperCase();" in body
    assert title_case("totals by basis (whole input, no period)") == "Totals By Basis (Whole Input, No Period)"
    assert title_case("session drill-down") == "Session Drill-Down"
    assert title_case("API-equivalent (USD)") == "API-Equivalent (USD)"
    assert title_case("of which reasoning (part of output, not added)") == \
        "Of Which Reasoning (Part Of Output, Not Added)"


# The one heading kept out of title case: the Table Controls panel's second step, worded as a step
# (as the mock words it), an h3 marked data-tc="1". Admitted by this exact call and marker only.
STEP_TWO_TEXT = "2. Narrow it with filters (optional)"
STEP_TWO = (f'var narrow = el("h3", "{STEP_TWO_TEXT}", "settings-sub");\n'
            '    narrow.setAttribute("data-tc", "1");\n')
# Every el("h1"|"h2"|"h3") call the script makes: exactly this many.
HEADS = 14


def test_every_heading_the_script_draws_is_in_title_case():
    bad = []
    heads = 0
    assert JS.count(STEP_TWO) == 1 and JS.count('"data-tc"') == 1
    exempt = JS.index(STEP_TWO) + len("var narrow = ")
    for m in re.finditer(r'el\("h([123])"', JS):
        heads += 1
        if m.start() == exempt:
            continue                     # the marked step heading (STEP_TWO)
        args = _array_cells(_args(m.start() + len("el(")))
        if m.group(1) == "1" and len(args) == 1:
            continue                     # the page title, read below
        _check(args[1], f"h{m.group(1)}", bad)
    for name in ("sectionHeading", "panel", "scrollPanel", "barChart", "listing"):
        for args in _calls(rf'(?<![\w.]){name}\('):
            if _first(args) == "title":
                continue                 # a wrapper passing its own title on
            _check(_first(args), name, bad)
    # the Earned Value model's captions and titles (part.caption, plan.title, entry.title)
    for m in re.finditer(r"\b(caption|title): ", JS):
        expr = _first(_args(m.end()))
        for piece in STRING.findall(TITLE_CASED.sub("", expr)):
            if not _ruled(piece):
                bad.append(f"{m.group(1)}: {piece!r}")
    block = JS[JS.index("var CONTENTS = ["):JS.index("var contentsEntries")]
    for title in re.findall(r'\["[a-z-]+", "([^"]+)"', block):
        if not _ruled(title):
            bad.append(f"contents: {title!r}")
    header = _function("header")
    assert 'title.appendChild(el("span", "Agent Labor Record - ", "title-prefix"));' in header
    assert 'title.appendChild(document.createTextNode("Dashboard"));' in header
    assert heads == HEADS
    assert bad == []


def test_the_tag_key_project_is_kept_as_written_in_the_no_plan_captions():
    for caption in NO_PLAN_CAPTIONS:
        assert JS.count(f'{{ caption: "{caption}",') == 1 and _ruled(caption), caption
    assert "Project: Values" not in JS and "Project: Tag" not in JS
    assert not _ruled("Records With No project Tag") and not _ruled("Records With No projects: Tag")
    assert not _ruled("Records With No task: Tag")
    # the exception is the two captions, not the word: "project:" in any other heading is refused
    assert not _ruled("Records With No project: Tag") and not _ruled("Spend Per project: Code")
    assert not _ruled(NO_PLAN_CAPTIONS[0] + " ") and not _ruled("In No Plan: Records With Two project: values")


def test_a_heading_with_the_tag_key_outside_the_two_captions_is_caught(monkeypatch):
    old = 'el("h3", "Sessions Contributing To Untagged Spend")'
    assert JS.count(old) == 1
    monkeypatch.setitem(globals(), "JS", JS.replace(old, 'el("h3", "Sessions Contributing To Untagged project: Spend")'))
    with pytest.raises(AssertionError, match="project: Spend"):
        test_every_heading_the_script_draws_is_in_title_case()


# The Inputs table names the hash "SHA-256", spelled as the Build Details row "Price Book SHA-256"
# spells it. The title-case rule needs no list of acronyms: a word in capitals has no lower-case
# start, so "API", "USD" and "SHA-256" pass it as they are. The exact spelling is pinned here.
def test_the_inputs_table_names_the_hash_sha_256():
    assert 'headers: ["Path", "SHA-256", "Bytes"]' in JS
    assert "Sha256" not in JS


def test_the_fixed_heading_lists_are_the_script_s_own_titles_in_title_case():
    made = set()
    for name in ("sectionHeading", "panel", "scrollPanel", "listing"):
        for args in _calls(rf'(?<![\w.]){name}\('):
            text = _literal(_first(args))
            if text is not None:
                made.add(text)
    assert made and made <= set(HEADING_TITLES)
    assert set(HEADING_TITLES) - made == set()
    assert set(PANEL_LABELS) <= made
    assert all(_ruled(t) for t in (*HEADING_TITLES, *PANEL_LABELS))


def test_every_header_row_the_script_draws_is_in_title_case():
    rows = _header_rows()
    bad = []
    named = _named_table_rows(bad)
    for where, cells in (*rows, *named):
        for c in cells:
            _check(c, where, bad)
    assert len(rows) >= 20 and len(named) >= 2
    # a header cell made with el("th", text) is held to the same rule as a header row's names
    for args in _calls(r'(?<![\w.])el\((?="th")'):
        cells = _array_cells(args)
        if len(cells) > 1:
            _check(cells[1], 'el("th")', bad)
    # every header cell drawn is from one of those lists or from a column name (columnName); a Data
    # Health row's label is a row label, not a header row's name, written as the item labels are
    # ("Incomplete cost", the one row not drawn from healthItems, is this exact text only)
    for args in _calls(r'cell\("th", '):
        expr = _first(args)
        assert expr in ("h", "item.label", '"Incomplete cost"', "text", '""',
                        'i === 0 && r < model.codes.length ? "" : text'), expr
    # and no header is drawn in a form the reader above cannot see
    bad.extend(_unread_header_forms(JS))
    assert bad == []


def test_the_reader_sees_every_named_text_set_later_once():
    for statement in TEXT_SET_LATER:
        assert JS.count(statement) == 1, statement


@pytest.mark.parametrize("planted", [
    'var hdr9 = ["Name"]; hdr9.push("lower cell"); table(hdr9, [], 1);',
    'var o = { hdr9: ["Name"] }; o.hdr9.unshift("lower cell"); table(o.hdr9, [], 1);',
    'headers[1] = "lower cell";',
    "el('th', \"lower cell\");",
    'cell( "th", "lower cell");',
    'var t9 = el("th"); t9.textContent = "lower cell";',
    'var t9 = cell("th", ""); t9.innerText = "lower cell";',
], ids=["push", "unshift-on-a-property", "index-write", "single-quoted-th", "space-before-th",
        "textContent-after-th", "innerText-after-cell"])
def test_a_header_form_the_reader_cannot_see_is_refused(planted, monkeypatch):
    assert _unread_header_forms(JS) == []
    monkeypatch.setitem(globals(), "JS", JS + "\n" + planted + "\n")
    assert _unread_header_forms(JS) != [], planted
    with pytest.raises(AssertionError):
        test_every_header_row_the_script_draws_is_in_title_case()


def test_a_column_name_is_in_title_case_on_the_page_and_as_it_always_was_in_a_csv():
    name = _function("columnName")
    assert "if (form && form.raw) {" in name and "return titleCase(text);" in name
    assert 'var CSV_NAMES = { "API-Equivalent (USD)": "API-equivalent (USD)" };' in JS
    pivot = _function("pivotTable")
    assert "var lead = cfg.down.map(function (id) { return columnName(dimension(id).label, form); });" in pivot
    assert "[columnName(TOTAL_LABEL, form)]" in pivot
    assert "result.cols.map(function (c) { return c.label; })" in pivot     # the records' own values
    assert "DRILL_HEADERS.map(function (h) { return columnName(h, form); })" in _function("drillTable")
    # the names a CSV writes, unchanged
    measures = JS[JS.index("var MEASURES = ["):JS.index("];", JS.index("var MEASURES = ["))]
    assert re.findall(r'\["\w+", "([^"]+)"\]', measures) == [
        "Records", "Metered (USD)", "API-Equivalent (USD)", "Unstated basis (USD)", "Estimate (USD, list price)",
        "Tokens: input", "Tokens: output", "Tokens: cache read", "Tokens: cache write",
        "of which reasoning (part of output, not added)", "Records with unknown cost", "Turns", "Wall time",
        "Grade mean", "Graded share"]
    drill = JS[JS.index("var DRILL_HEADERS = ["):JS.index("];", JS.index("var DRILL_HEADERS = ["))]
    assert STRING.findall(drill) == [
        "Row", "Turn index", "Under row", "Parent inclusion", "Outcome", "Tags", "Note", "Tokens: input",
        "Tokens: output", "Tokens: cache read", "Tokens: cache write",
        "of which reasoning (part of output, not added)", "Metered (USD)", "API-Equivalent (USD)",
        "Unstated basis (USD)", "Estimate (USD, list price)"]
    dims = JS[JS.index("var DIMENSIONS = ["):JS.index("];", JS.index("var DIMENSIONS = ["))]
    assert re.findall(r'label: "([^"]+)"', dims) == [
        "Project (split by turn shares)", "Task (split by turn shares)", "Client (split by turn shares)",
        "Cost center (split by turn shares)", "Work type (split by turn shares)", "Credential", "Agent",
        "Model", "Provider", "Harness", "Harness version", "Task class", "Outcome", "Session", "Tag", "Day",
        "Week (Monday)", "Month"]
    assert 'var TOTAL_LABEL = "(total)";' in JS


# ---------------------------------------------------------------- the page (needs node)

def test_the_drawn_page_s_headings_and_header_rows_are_in_title_case(tmp_path):
    page = run_page(build_site(tmp_path, plain_records()))
    tree = page["tree"]
    # the marked step heading, once in the Breakdown's panel and once in Sessions', and nothing else marked
    marked = [n for n in walk(tree) if "data-tc" in n.get("attrs", {})]
    assert [(n["tag"], n["class"], n["attrs"]["data-tc"], heading_text(n)) for n in marked] == \
        [("h3", "settings-sub", "1", STEP_TWO_TEXT)] * 2
    headings = [heading_text(n) for n in walk(tree) if n.get("tag") in ("h1", "h2", "h3")
                and "data-tc" not in n.get("attrs", {})]
    assert "Totals By Basis (Whole Input, No Period)" in headings and "Session Drill-Down" in headings
    assert any(h.startswith("Project ") for h in headings)
    for h in headings:
        if h.startswith("Session: "):
            continue                     # the session is a record's value
        # an Earned Value block's title names its project by the record's code, as it is
        assert _ruled(re.sub(r"^Project [^,]+", "Project", h)), h
    rows = 0
    for t in tables(tree):
        first = t["children"][0]
        if all(c.get("tag") == "th" for c in first["children"]):
            rows += 1
            for c in first["children"]:
                assert _ruled(text_of(c)), text_of(c)
    assert rows >= 5
