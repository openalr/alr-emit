"""The breakdown's table and its CSV: text only, RFC 4180, formulas neutralized."""

from __future__ import annotations

import csv
import io
import json
import re
import subprocess
import urllib.parse
from pathlib import Path

import pytest
from dashboard_page_support import (
    build_site,
    page_column_names,
    heading_text,
    NODE,
    node_env,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    unsafe_nodes,
    walk,
)
from test_dashboard_overview import at, corpus

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.js"
README = Path(__file__).resolve().parents[1] / "README.md"
# The rule, written out here independently of the page. A cell is a formula start when it
# begins with a tab, CR or LF, or when its first character after leading white space is one of
# FORMULA_CHARS. White space is JavaScript's \s, spelled out (Python's \s is a different set).
FORMULA_CHARS = "=+-@|\uff1d\uff0b\uff0d\uff20"
JS_SPACE = ("\t\n\v\f\r \u00a0\u1680" + "".join(chr(c) for c in range(0x2000, 0x200B))
            + "\u2028\u2029\u202f\u205f\u3000\ufeff")


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def formula_start(cell: str) -> bool:
    rest = cell.lstrip(JS_SPACE)
    return cell[:1] in ("\t", "\r", "\n") or (rest[:1] != "" and rest[0] in FORMULA_CHARS)


def neutralized(cell: str) -> str:
    """A quote in front of a formula start; nothing else changed."""
    return "'" + cell if formula_start(cell) else cell


def written(cell: str) -> str:
    """One CSV field as the rule writes it: neutralized, then quoted by RFC 4180 where needed."""
    value = neutralized(cell)
    return '"' + value.replace('"', '""') + '"' if any(ch in value for ch in ',"\r\n') else value


def parse(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline=""), strict=True))


def page_csv_fields(values: list[str]) -> list[str]:
    """The page's own csvField for each value, run under node with no DOM."""
    script = (
        "const vm=require('vm'),fs=require('fs');const sb={};sb.window=sb;vm.createContext(sb);"
        "vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),sb);"
        "process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(v=>sb.ALR_DASH.csvField(v))));")
    done = subprocess.run([NODE, "-e", script, str(STATIC), json.dumps(values)], capture_output=True, text=True, encoding="utf-8",
                          timeout=60, check=True, stdin=subprocess.DEVNULL, env=node_env())
    return json.loads(done.stdout)


PAYLOADS = ["=1+1", "+1+1", "-2+3", "@SUM(1+1)", "\t=1", "\r=1", "\n=1", "=HYPERLINK(\"a\",\"b\")",
            "=1,2", "-", "+", "=", "@", "|calc", "|", " |x"]


@pytest.mark.parametrize(("value", "written"), [
    ("plain", "plain"), ("", ""), ("a=b", "a=b"), ("a-b", "a-b"), ("'=1", "'=1"), (" x", " x"),
    ("\u00a0", "\u00a0"), ("\u3000x", "\u3000x"), ("a\uff1d1", "a\uff1d1"), ("\u200b=1", "\u200b=1"),
    ("$-0.5000", "$-0.5000"), ("0.0%", "0.0%"),
    ("a,b", '"a,b"'), ('say "hi"', '"say ""hi"""'), ("two\nlines", '"two\nlines"'),
    ("two\r\nlines", '"two\r\nlines"'), ("<b>&amp;</b>", "<b>&amp;</b>"),
    ("=1+1", "'=1+1"), ("+1", "'+1"), ("-1", "'-1"), ("@x", "'@x"), ("\tx", "'\tx"),
    ("|calc", "'|calc"), (" |x", "' |x"), ("a|b", "a|b"),
    ("\rx", '"\'\rx"'), ("\nx", '"\'\nx"'), ("=1,2", '"\'=1,2"'), ('="a"', '"\'=""a"""'),
])
def test_a_csv_field_is_quoted_by_rfc_4180_and_a_formula_start_gets_a_quote(value, written):
    assert page_csv_fields([value]) == [written]


@pytest.mark.parametrize(("value", "written_as"), [
    (" =1", "' =1"), ("   +1", "'   +1"), ("\u00a0=1+1", "'\u00a0=1+1"), ("\u3000=1+1", "'\u3000=1+1"),
    ("\u2003@SUM(1)", "'\u2003@SUM(1)"), ("\ufeff-1", "'\ufeff-1"), ("\v=1", "'\v=1"), ("\f=1", "'\f=1"),
    ("\u2028=1", "'\u2028=1"), (" \t=1", "' \t=1"),
    ("\uff1d1+1", "'\uff1d1+1"), ("\uff0b1", "'\uff0b1"), ("\uff0d1", "'\uff0d1"), ("\uff20SUM(1)", "'\uff20SUM(1)"),
    ("\u3000\uff1d1", "'\u3000\uff1d1"), (" \uff20x", "' \uff20x"),
    (" =1,2", '"\' =1,2"'), ("\u00a0=\"a\"", '"\'\u00a0=""a"""'),
])
def test_white_space_before_a_formula_start_and_the_full_width_forms_are_neutralized(value, written_as):
    assert page_csv_fields([value]) == [written_as]
    assert written(value) == written_as


def test_the_page_and_this_rule_agree_on_every_white_space_before_every_start():
    """Python and the page agree, including on characters only one language calls white space."""
    others = ["\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\u200b", "\u180e", "x"]
    values = [ws + start + "1" for ws in [*JS_SPACE, *others] for start in [*FORMULA_CHARS, "x", "'"]]
    values += [ws * 2 + "=1" for ws in JS_SPACE]
    assert page_csv_fields(values) == [written(v) for v in values]
    assert [v for v in values if v[0] in others[:5] and formula_start(v)] == []      # not JS white space


def test_the_white_space_spelled_out_here_is_exactly_what_the_page_skips():
    script = ("const out=[];for(let c=0;c<=0xFFFF;c++){if(/\\s/.test(String.fromCharCode(c))){out.push(c);}}"
              "process.stdout.write(JSON.stringify(out));")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
                          stdin=subprocess.DEVNULL, env=node_env())
    assert json.loads(done.stdout) == sorted(ord(ch) for ch in JS_SPACE)
    assert "\\s*[=+\\-@|\\uFF1D\\uFF0B\\uFF0D\\uFF20]" in STATIC.read_text(encoding="utf-8")


def test_every_formula_start_is_neutralized_and_read_back_as_the_text_with_a_quote():
    written = page_csv_fields(PAYLOADS)
    for value, field in zip(PAYLOADS, written, strict=True):
        assert parse(field + "\r\n") == [[neutralized(value)]], repr(value)
        assert neutralized(value) != value


# ---- the table on the page

def hostile_docs():
    """Records whose names are formulas, quotes, commas and markup: they reach rows and headings."""
    names = ["=1+1", "+cmd", "-2", "@SUM(B1)", "\ttab", 'q"uote', "co,mma", "<b>x</b>", "plain"]
    return [rec(request_id=f"h{i}", model=name, agent_id=f"agent-{i}", cost_usd=0.5 + i, cost_basis="metered",
                **at(f"10-{i + 1:02d}")) for i, name in enumerate(names)]


def site_of(tmp_path, docs=None):
    return build_site(tmp_path, docs if docs is not None else hostile_docs(), "site", "--tz", "utc")


def breakdown_section(tree):
    return next(n for n in walk(tree)
                if n.get("tag") == "section" and n["children"] and heading_text(n["children"][0]) == "Breakdown")


def test_the_default_table_is_drawn_from_text_with_a_download_button(tmp_path):
    page = run_page(site_of(tmp_path, corpus()))
    assert page["error"] is None and unsafe_nodes(page["tree"]) == []
    section = breakdown_section(page["tree"])
    buttons = [n for n in walk(section) if n.get("tag") == "button" and n["attrs"].get("data-ctl") == "download-csv"]
    assert [(text_of(b), b["attrs"]) for b in buttons] == [("Download CSV", {"type": "button", "data-ctl": "download-csv"})]
    table = rows_of(tables(section)[0])
    assert table[0][:3] == ["Project (Split By Turn Shares)", "Records", "Metered (USD)"]
    assert table[-1][0] == "(total)"
    assert page["downloads"] == []                    # nothing is downloaded until the button is pressed


def test_hostile_names_reach_the_table_as_text_only(tmp_path):
    config = {"down": ["model"]}
    page = run_page(site_of(tmp_path), None, pivots=[config])
    assert unsafe_nodes(page["tree"]) == []
    shown = {r[0] for r in rows_of(tables(breakdown_section(page["tree"]))[0])}
    assert {"=1+1", "+cmd", "-2", "@SUM(B1)", "\ttab", 'q"uote', "co,mma", "<b>x</b>"} <= shown


@pytest.mark.parametrize("config", [
    {"down": ["model"]},
    {"down": ["model"], "across": "day", "measure": "metered"},
    {"down": ["agent", "model"], "across": "month", "measure": "records"},
    {"down": ["day"], "across": "model", "measure": "metered"},
    {"down": ["tag"]},
])
def test_the_csv_reads_back_as_the_table_with_every_formula_start_neutralized(tmp_path, config):
    page = run_page(site_of(tmp_path), None, pivots=[config])
    got = page["pivots"][0]
    cells = parse(got["csv"])
    model = [got["csvTable"]["headers"], *got["csvTable"]["body"]]     # the CSV's own forms
    assert cells == [[neutralized(c) for c in row] for row in model]
    shown = [got["table"]["headers"], *got["table"]["body"]]           # the same rows and columns as shown
    across = range(len(config["down"]), len(model[0]) - 1) if "across" in config else ()   # the records' own values
    assert [len(r) for r in model] == [len(r) for r in shown] and shown[0] == page_column_names(model[0], across)
    assert len({len(r) for r in cells}) == 1


def test_a_heading_made_from_a_record_is_neutralized_too(tmp_path):
    page = run_page(site_of(tmp_path), None, pivots=[{"down": ["day"], "across": "model", "measure": "metered"}])
    header = parse(page["pivots"][0]["csv"])[0]
    assert "'=1+1" in header and "'+cmd" in header and "'-2" in header and "'@SUM(B1)" in header
    assert not any(formula_start(c) for c in header)


def test_lines_end_in_crlf_and_the_file_ends_with_one(tmp_path):
    csv_text = run_page(site_of(tmp_path), None, pivots=[{"down": ["model"]}])["pivots"][0]["csv"]
    assert csv_text.endswith("\r\n")
    bare = re.sub(r'"(?:[^"]|"")*"', "", csv_text)               # outside quoted fields
    assert "\n" not in bare.replace("\r\n", "")
    assert re.search(r"(?<!\r)\n", bare) is None


# ---- the download

def test_pressing_the_button_downloads_the_csv_as_a_data_url_built_from_its_text(tmp_path):
    config = {"down": ["model"]}
    page = run_page(site_of(tmp_path), None, pivots=[config])
    [link] = page["downloads"]
    assert link["attrs"]["download"] == "breakdown.csv"
    prefix = "data:text/csv;charset=utf-8,"
    href = link["attrs"]["href"]
    assert href.startswith(prefix) and "<" not in href and " " not in href
    assert urllib.parse.unquote(href[len(prefix):]) == page["pivots"][0]["viewCsv"]


def test_pressing_the_button_downloads_a_blob_where_the_browser_has_one(tmp_path):
    page = run_page(site_of(tmp_path), None, pivots=[{"down": ["model"]}], blob=True)
    [link] = page["downloads"]
    assert link["attrs"]["download"] == "breakdown.csv" and link["attrs"]["href"].startswith("blob:")
    made = page["blobs"][link["attrs"]["href"]]
    assert made == {"text": page["pivots"][0]["viewCsv"], "type": "text/csv;charset=utf-8"}


def test_the_download_is_the_table_last_shown(tmp_path):
    page = run_page(site_of(tmp_path), None, pivots=[{"down": ["model"]}, {"down": ["day"]}])
    [link] = page["downloads"]
    href = link["attrs"]["href"]
    assert urllib.parse.unquote(href.split(",", 1)[1]) == page["pivots"][1]["viewCsv"] != page["pivots"][0]["viewCsv"]


def test_the_export_does_not_html_escape_what_it_writes(tmp_path):
    page = run_page(site_of(tmp_path), None, pivots=[{"down": ["model"]}])
    assert "<b>x</b>" in page["pivots"][0]["csv"] and "&lt;" not in page["pivots"][0]["csv"]


# ---- the rule is stated

def test_the_readme_states_the_csv_rules():
    text = README.read_text(encoding="utf-8")
    section = text[text.index("## The dashboard's breakdown and its CSV export"):]
    section = section[:section.index("\n## ", 5)]
    flat = " ".join(section.split())
    for needle in ("RFC 4180", "begins with `=`, `+`, `-`, `@`, `|`, a tab, a carriage return, or a line feed",
                   "single quote in front", "`=1+1` becomes `'=1+1`", "Math.round(usd * 1e9)", "BigInt",
                   "leading white space", "NBSP", "U+3000", "full-width", "defense in depth",
                   "value of the record's `project` tag", "`[projects]` table"):
        assert needle in flat, needle
