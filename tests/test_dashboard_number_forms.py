"""The page's number forms: totals and headline figures to the cent, the per-record and per-turn
drill-down to four places, every count grouped by thousands, and "n/a" where there is no figure
(said once, in the Cost note). The CSVs are unchanged: four places, plain digits, "no figure".

The checks on the script's text run without node; the page runs are node's (they skip without
it, and CI runs them).
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import pytest
from dashboard_page_support import (
    AmbiguousCent,
    assert_shown_in_page_forms,
    build_site,
    page_form,
    pivot_exact,
    rec,
    rows_of,
    run_page,
    tables,
    texts,
    usd2_of_nano,
    usd4_of_nano,
)
from dashboard_session_support import at, code_of_session, drill_section, section_table
from dashboard_view_support import data_of

from alr_emit.dashboard import builder as builder_mod
from alr_emit.dashboard import site as site_mod

SCRIPT = Path(builder_mod.__file__).parent / "static" / "dashboard.js"
NO_FIGURE_NOTE = "n/a means no record in the period has that kind of cost; it is not $0.00."


def source() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def function(text: str, name: str) -> str:
    start = text.index(f"function {name}(")
    return text[start:text.index("\n  }\n", start)]


# ---------------------------------------------------------------- the script's text (no node)


def test_the_forms_are_declared_once_and_only_a_csv_writes_no_figure():
    js = source()
    assert 'var PAGE_FORM = { places: 2, raw: false };' in js
    assert 'var DETAIL_FORM = { places: 4, raw: false };' in js
    assert 'var RAW_FORM = { places: 4, raw: true };' in js
    assert 'var NO_FIGURE = "n/a";' in js
    # the CSV's own word, in the one place that writes it, and "N/A" nowhere (comments aside)
    code = re.sub(r"/\*.*?\*/", "", js, flags=re.DOTALL)
    assert code.count('"no figure"') == 1 and '"no figure"' in function(code, "noFigure")
    assert "N/A" not in code


def test_the_static_page_html_writes_no_n_a_either():
    # the page's own HTML (site.py) is text a reader sees too, so the same rule holds there
    assert "<main" in site_mod.INDEX_HTML
    assert "N/A" not in site_mod.INDEX_HTML


def test_a_total_is_written_to_the_cent_and_a_count_is_grouped():
    js = source()
    two = function(js, "nanoToUsd2")
    assert "BigInt(5000000)" in two and "BigInt(10000000)" in two and "BigInt(100)" in two
    assert "nanoToUsd2(BigInt(money.nano))" in function(js, "usd")
    assert "NO_FIGURE" in function(js, "usd")
    assert "return grouped(value);" in function(js, "count")
    assert "nanoToUsd2(" in function(js, "healthUsd")


def test_earned_value_counts_and_the_load_error_are_grouped_too():
    js = source()
    # the Records cells and "Acceptances naming it", a missing value as before (evText)
    spend = function(js, "evSpend")
    assert "s.records === null || s.records === undefined ? evText(s.records) : count(s.records)" in spend
    assert "evText(s.records)]" not in spend
    assert ("acceptances: e.acceptances === null || e.acceptances === undefined ? evText(e.acceptances)\n"
            "            : count(e.acceptances),") in js
    assert "acceptances: evText(e.acceptances)," not in js
    assert '"Acceptances naming it: " + entry.acceptances + "."' in js
    # the load error names the row count the way every count on the page is written
    assert 'refuse("column " + name + " does not have " + count(n) + " values");' in function(js, "expandDense")


def test_the_grouping_pattern_groups_thousands():
    pattern = re.search(r'digits\.replace\(/(.+?)/g, ","\)', function(source(), "grouped")).group(1)
    for digits, want in (("7", "7"), ("999", "999"), ("1000", "1,000"), ("1322992", "1,322,992"),
                         ("9007199254740991", "9,007,199,254,740,991")):
        assert re.sub(pattern, ",", digits) == want


_STR = r'"(?:[^"\\\n]|\\.)*"'
_OPERAND = (r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*|\[[^\]\n]*\])*"
            r"(?:\((?:[^()\n]|\((?:[^()\n]|\([^()\n]*\))*\))*\))?")
# A count beside a literal that names what was counted, or after "Showing", "first" or "of".
_NOUN_AFTER = re.compile(r'^"\s*\(?\s*(?:\w[\w -]*\(s\)|selected\b|groups?\b|records?\b|rows?\b|sessions?\b'
                         r'|matching\b|nano-dollars\b|of\s*"$|bytes\b)')
_NOUN_BEFORE = re.compile(r'(?:Showing|Showing the first|(?<![Aa]s )of)\s*"$')
# Calls whose text is already in the page's form: grouped counts, or money and shares.
_FORMATTED = ("count(", "countIn(", "grouped(", "plainCount(", "usd(", "moneyText(", "measureText(",
              "tokenText(", "nanoText(", "healthUsd(", "share(", "spendShare(")
# The ONLY numbers the page joins into text ungrouped: constants and identifiers, not counts.
# Each entry is (operand, a piece of the join it stands in) -> why it is not a count.
UNGROUPED = {
    ("String(HALF_SAFE)", "nano-dollars"):
        "a fixed threshold (2^52) named as the engine's limit, not a count of anything",
    ("String(x.value)", ""): "an unsafe integer's own value, listed raw so it can be found in the record",
    ("String(e.row)", ""): "a drill-down row number: an identifier other cells point at, not a count",
    ("String(e.turn_index)", ""): "a turn index as the record states it: an identifier, not a count",
    ("k", '" of "'): "a grade on the 1-5 scale ('4 of 5'), not a count",
    ("GRADE_SCALE", '" of "'): "the top of the grade scale (5), not a count",
}


def _allowed(hit) -> bool:
    _, operand, join = hit
    return any(operand == op and piece in join for op, piece in UNGROUPED)


def _ungrouped_joins(js: str) -> list[tuple[int, str, str]]:
    """Each raw number the script joins into page text, as (line, operand, the join): an operand
    beside a string literal (in either order) that is a `.length`, or that stands where a count
    stands, and is not a call that already writes the page's form."""
    code = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), js, flags=re.DOTALL)
    inside = set()
    for literal in re.finditer(_STR, code):
        inside.update(range(literal.start() + 1, literal.end()))
    hits = []
    for pattern, op_group in ((rf"({_OPERAND})\s*\+\s*({_STR})", 1), (rf"({_STR})\s*\+\s*({_OPERAND})", 2)):
        for found in re.finditer(rf"(?=({pattern}))", code):         # overlapping: every join
            whole = found.group(1)
            parts = re.fullmatch(pattern, whole)
            operand = parts.group(op_group)
            start = found.start() + (0 if op_group == 1 else whole.index(operand, len(parts.group(1))))
            if start in inside or (start > 0 and re.match(r"[\w$.]", code[start - 1])):
                continue
            if operand.startswith(_FORMATTED):
                continue
            literal = parts.group(2 if op_group == 1 else 1)
            if (operand.endswith(".length") or (op_group == 1 and _NOUN_AFTER.search(literal))
                    or (op_group == 2 and _NOUN_BEFORE.search(literal))):
                hits.append((code.count("\n", 0, found.start()) + 1, operand, whole))
    return sorted(set(hits))


def test_no_page_text_joins_a_count_without_its_thousands_grouped():
    js = source()
    code = re.sub(r"/\*.*?\*/", "", js, flags=re.DOTALL)
    hits = [h for h in _ungrouped_joins(js) if not _allowed(h)]
    assert hits == [], "ungrouped counts in page text:\n" + "\n".join(f"dashboard.js:{n}: {j}" for n, _, j in hits)
    # every other way to make a number into text, outside the allowlist: none
    assert "`" not in code                                   # no template literal
    assert ".toString(" not in code and "toLocaleString" not in code
    assert not re.search(r"\.map\(String\)|\.join\([^)]*\)\s*\+\s*\"\s*(?:record|value|row)", code)
    assert 'el("p", String(' not in code
    # the allowlist is live: each entry is still in the script, so it can never go stale
    for operand, _ in UNGROUPED:
        assert operand in code, operand
    assert '"Showing the first " + count(SESSIONS_SHOWN) + " of " + count(list.lines.length) +' in js


def test_the_guard_finds_each_form_of_an_ungrouped_count():
    for text in ('x(problems.length + " problem line(s) from loading.")',
                 'return s + ": " + y; z = "(" + n + " selected)"',
                 '"Showing " + shown + " of " + matching + " matching values"',
                 'q = d.label + " (" + cfg.filters[d.id].length + " value(s))"',
                 '"x " + String(view.records) + " record(s)."',
                 '"Showing the first " + dim.shown + " of " + dim.groups.length + " groups"'):
        assert _ungrouped_joins(text), text
    for text in ('count(problems.length) + " problem line(s)"', '"Showing " + count(shown) + " of "',
                 'usd(a) + " of " + usd(b)', '"Time zone: " + header.tz'):
        assert _ungrouped_joins(text) == [], text


def test_the_page_forms_helper_maps_a_csv_cell_to_the_page_text():
    """The hostile tests compare each drawn cell with its CSV cell through this helper."""
    assert page_form("no figure", 2) == page_form("no figure", 4) == "n/a"
    assert page_form("1322992", 2) == page_form("1322992", 4) == "1,322,992"
    assert page_form("$1.2346", 4) == "$1.2346"
    assert page_form("$1.2346 (incomplete)", 2) == "$1.23 (incomplete)"
    assert page_form("$0.3760", 2) == "$0.38" and page_form("$0.3740", 2) == "$0.37"
    assert page_form("$-0.0040", 2) == "$0.00"
    assert page_form("$-1.2360", 2) == "$-1.24"
    for text in ("cannot be added exactly", "2.250 s", "4.50", "50.0%", "(total)", ""):
        assert page_form(text, 2) == text
    # on a half cent the four-place text cannot say which cent: refused, never two answers
    with pytest.raises(AmbiguousCent):
        page_form("$0.1250", 2)
    assert_shown_in_page_forms([["H", "X"], ["a", "1,000"]], [["h", "x"], ["a", "1000"]], 1, 2)
    # a column dimension's values (data_columns) are the records' own: shown exactly as the CSV has them
    assert_shown_in_page_forms([["H", "x"], ["a", "1,000"]], [["h", "x"], ["a", "1000"]], 1, 2, data_columns=(1,))
    for bad in ([["H", "X"], ["b", "1,000"]], [["H", "X"], ["a", "1000"]], [["H", "Y"], ["a", "1,000"]],
                [["h", "x"], ["a", "1,000"]]):
        with pytest.raises(AssertionError):
            assert_shown_in_page_forms(bad, [["h", "x"], ["a", "1000"]], 1, 2)


def test_a_cent_is_pinned_from_the_exact_sum_not_from_the_csv_text():
    """Double rounding: an exact 0.12495 is "$0.1250" in the CSV (four places) and "$0.12" on the
    page (the exact sum to the cent), both by design. Only the exact sum names the page's cent."""
    assert usd4_of_nano("124950000") == "$0.1250" and usd2_of_nano("124950000") == "$0.12"
    assert usd2_of_nano("125000000") == "$0.13" and usd2_of_nano("-124950000") == "$-0.12"
    assert usd2_of_nano("-4000000") == "$0.00"
    figures = {"metered": "124950000", "api_equivalent": None, "unstated": "125000000", "estimate": None,
               "not_exact": {"metered": 0, "api_equivalent": 0, "unstated": 0, "estimate": 0},
               "complete": {"metered": True, "api_equivalent": True, "unstated": False},
               "estimate_lower_bound": False}
    result = {"lines": [{"figures": figures}], "total": figures}
    headers = ["Model", "Metered (USD)", "API-Equivalent (USD)", "Unstated Basis (USD)"]
    csv_headers = ["Model", "Metered (USD)", "API-equivalent (USD)", "Unstated basis (USD)"]
    raw = [csv_headers, ["m", "$0.1250", "no figure", "$0.1250 (incomplete)"],
           ["(total)", "$0.1250", "no figure", "$0.1250 (incomplete)"]]
    page = [headers, ["m", "$0.12", "n/a", "$0.13 (incomplete)"], ["(total)", "$0.12", "n/a", "$0.13 (incomplete)"]]
    exact = pivot_exact(result, headers)
    assert_shown_in_page_forms(page, raw, 1, 2, exact)
    for row, col, wrong in ((1, 1, "$0.13"), (2, 1, "$0.13"), (1, 3, "$0.12 (incomplete)"), (1, 2, "no figure")):
        bad = [list(r) for r in page]
        bad[row][col] = wrong
        with pytest.raises(AssertionError):
            assert_shown_in_page_forms(bad, raw, 1, 2, exact)
    wrong_csv = [list(r) for r in raw]
    wrong_csv[1][1] = "$0.1249"                        # the CSV is tied to the same exact sum
    with pytest.raises(AssertionError):
        assert_shown_in_page_forms(page, wrong_csv, 1, 2, exact)


def test_the_csvs_are_written_in_their_own_unchanged_form():
    js = source()
    body = function(js, "breakdown")
    assert "pivotTable(result, PAGE_FORM)" in body and "pivotTable(result, RAW_FORM)" in body
    assert "csv: toCsv(raw)" in body
    assert "b.viewCsv = toCsv({ headers: viewRow(b), body: [b.csvTable.headers].concat(b.csvTable.body) });" in js
    assert "var model = drillTable(d, DETAIL_FORM);" in js and "var raw = drillTable(d, RAW_FORM);" in js
    assert "drawn = { drill: d, table: model, csvTable: raw, csv: toCsv(raw) };" in js
    assert "drawn.viewCsv = toCsv({ headers: viewRow(d), body: [raw.headers].concat(raw.body) });" in js


def test_the_cost_note_says_once_what_n_a_means():
    js = source()
    assert f'var NO_FIGURE_NOTE = "{NO_FIGURE_NOTE}";' in js
    assert js.count("NO_FIGURE_NOTE") == 2
    assert ('var kinds = COST_KINDS.concat([NO_FIGURE_NOTE]).map(function (line) { return el("p", line, "note"); });'
            in function(js, "costPanel"))


# ---------------------------------------------------------------- the page (node)

BIG = {"input": 1322992, "output": 2500, "cache_read": 0, "cache_write": 0, "reasoning": 0}


def docs():
    return [rec(request_id="r1", session_id="s1", cost_usd=1.23456, cost_basis="metered", tokens=BIG,
                tags=["project:p1"], **at("10-01", 12, 0)),
            rec(request_id="r2", session_id="s1", cost_usd=None, tokens=BIG, tags=["project:p1"],
                **at("10-01", 12, 1))]


def parse(text):
    return list(csv.reader(io.StringIO(text, newline=""), strict=True))


def test_the_page_shows_cents_grouped_counts_and_n_a_and_the_csvs_keep_their_form(tmp_path):
    site = build_site(tmp_path, docs(), "site", "--tz", "utc")
    doc = data_of(site)
    page = run_page(site, None, fragment=f"#drill1;i={code_of_session(doc, 's1')}",
                    pivots=[{"down": ["project"]}])
    assert page["error"] is None, page["error"]
    shown = texts(page["tree"])
    assert shown.count(NO_FIGURE_NOTE) == 1
    assert not any("no figure" == t or "N/A" in t for t in shown)
    headline = dict(next(rows_of(t) for t in tables(page["tree"])
                         if rows_of(t)[0] == ["", "Figure"])[1:])
    assert headline["Metered cost"] == "$1.23"
    assert headline["API-Equivalent value"] == "n/a"
    assert headline["Tokens: input"] == "2,645,984" and headline["Tokens: output"] == "5,000"
    # the Breakdown: cents and grouped counts on the page; four places, plain digits in its CSV
    got = page["pivots"][0]
    table, raw = got["table"], got["csvTable"]
    metered, tokens = table["headers"].index("Metered (USD)"), table["headers"].index("Tokens: Input")
    api = table["headers"].index("API-Equivalent (USD)")
    assert raw["headers"][api] == "API-equivalent (USD)"     # the CSV keeps its column name
    total, raw_total = table["body"][-1], raw["body"][-1]
    assert (total[metered], total[tokens], total[api]) == ("$1.23", "2,645,984", "n/a")
    assert (raw_total[metered], raw_total[tokens], raw_total[api]) == ("$1.2346", "2645984", "no figure")
    assert parse(got["csv"])[-1] == raw_total
    # the drill-down: per record and per turn, so four places; counts grouped; its CSV unchanged
    drawn = section_table(drill_section(page["tree"]))
    head = drawn[0]
    cells = dict(zip(head, drawn[-1]))
    assert cells["Metered (USD)"] == "$1.2346"
    assert "2,645,984" in drawn[-1] and "n/a" in drawn[-1]
    csv_rows = parse(page["drill"]["csv"])
    assert "2645984" in csv_rows[-1] and "no figure" in csv_rows[-1] and "$1.2346" in csv_rows[-1]
