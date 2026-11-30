"""The reserved-key views say they are split by turn shares (the rendered page).

Project, Task, Client, Cost center and Work type move the cost shares as the tag dimension does: a turn's
share is under the turn's own value and its session's value keeps the remainder, so a reserved
value's figure equals its ``key:value`` tag row. Wherever the page shows one of these dimensions
(a breakdown's rows or columns, its notes and export, the pickers, the Overview's projects) the
label says "split by turn shares", and one fixed note says how a session's cost is split.

Run on the cost-shares set, in a zone west of UTC and one east of it. The label and the note are
the script's own words; the plants show the checks fail when either is missing.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import pytest
from dashboard_page_support import (
    heading_text,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    title_case,
    unsafe_nodes,
    walk,
    ZONES,
)
from dashboard_sets import cost_shares_docs, write_jsonl

from alr_emit.dashboard import site as site_mod
from alr_emit.viewer.cli import main as cli_main

LABEL = " (split by turn shares)"
RESERVED = {"project": "Project", "task": "Task", "client": "Client", "cost_center": "Cost center",
            "work_type": "Work type"}
NOTE = ("When the turns of one session carry different tags, each turn's share of the session's cost goes to "
        "that turn's own group; whatever is left stays with the session's group.")
# For what's own words for the same split (projects only).
PROJECT_SHARES_NOTE = ("When turns in one session were tagged for different projects, each turn's share of the "
                       "session's cost goes to its own project; whatever is left stays with the session's project.")


@pytest.fixture(params=list(ZONES))
def zone(request):
    return ZONES[request.param][0]


@pytest.fixture
def site(tmp_path):
    require_node()
    records = write_jsonl(tmp_path / "cs.jsonl", cost_shares_docs())
    out = tmp_path / "site"
    assert cli_main(["dashboard", "--out", str(out), "--tz", "utc", str(records)], out=io.StringIO()) == 0
    return out


def plant(site, old, new):
    script = site / "dashboard.js"
    source = script.read_text(encoding="utf-8")
    assert source.count(old) == 1, old
    script.write_text(source.replace(old, new), encoding="utf-8")


def section(tree, heading, tag="section"):
    for node in walk(tree):
        if node.get("tag") == tag and node["children"] and heading_text(node["children"][0]) == heading:
            return node
    raise AssertionError(f"no {tag} headed {heading!r}")


def notes(node):
    return [text_of(n) for n in walk(node) if n.get("tag") == "p" and n.get("class") == "note"]


def breakdown(site, zone, config):
    page = run_page(site, None, zone, pivots=[config])
    assert page["error"] is None, page["error"]
    return page, section(page["tree"], "Breakdown")


def assert_breakdown_labelled(site, zone, dim):
    """One reserved dimension down, then across: its label, the note, the export and its picker."""
    want = RESERVED[dim] + LABEL
    page, shown = breakdown(site, zone, {"down": [dim], "measure": "metered"})
    rows = rows_of(tables(shown)[0])
    assert rows[0][0] == title_case(want), (dim, rows[0][0])       # a column header: title case
    said = notes(shown)
    assert NOTE in said, (dim, "the note")
    assert f"Grouped down by {want}." in " ".join(said), (dim, "the table's own note")
    exported = list(csv.reader(io.StringIO(page["view"]["viewCsv"], newline=""), strict=True))
    assert exported[0][0] == "Row dimensions: " + want, (dim, "the export")
    options = {text_of(n) for n in walk(shown) if n.get("tag") == "option"}
    assert want in options and RESERVED[dim] not in options, (dim, "the picker")
    toggles = [text_of(n) for n in walk(shown) if n.get("attrs", {}).get("data-ctl") == f"filter-toggle:{dim}"]
    assert toggles and all(t.startswith(want) for t in toggles), (dim, "the filter")
    _, across = breakdown(site, zone, {"down": ["model"], "across": dim, "measure": "metered"})
    said = " ".join(notes(across))
    assert f"Across: {want}," in said and NOTE in notes(across), (dim, "across")
    return rows


def assert_overview_labelled(site, zone):
    page = run_page(site, None, zone)
    assert page["error"] is None, page["error"]
    panel = section(page["tree"], "For What")
    heads = [rows_of(t)[0] for t in tables(panel)]
    assert ["Project (Split By Turn Shares)", "Records", "Metered", "API-Equivalent", "Unstated Basis"] in heads, heads
    assert PROJECT_SHARES_NOTE in notes(panel), "the Overview's projects carry the note"


def test_every_reserved_view_is_labelled_split_by_turn_shares(site, zone):
    for dim in RESERVED:
        rows = assert_breakdown_labelled(site, zone, dim)
        if dim == "client":     # a value whose records state only a share holds that share
            by = {r[0]: r for r in rows[1:]}
            assert by["c-c"][2] == "$1.50", by["c-c"]
    assert_overview_labelled(site, zone)
    _, tag = breakdown(site, zone, {"down": ["tag"], "measure": "metered"})
    by = {r[0]: r for r in rows_of(tables(tag)[0])[1:]}
    assert by["client:c-c"][2] == "$1.50", by["client:c-c"]      # the tag row holds the share
    assert rows_of(tables(tag)[0])[0][0] == "Tag" and NOTE not in notes(tag)


# Hostile reserved values, built from code points so no raw one is in this file: a right-to-left
# override, a bell, an HTML-looking value and a value of 3000 characters.
HOSTILE_VALUES = {
    "client": "c" + chr(0x202E) + "lient-rtl",
    "task": "t" + chr(7) + "ask-bell",
    "cost_center": "<img src=x onerror=alert(1)>",
    "project": "p" * 3000,
}


def test_a_hostile_reserved_value_under_the_label_is_text_and_leaves_the_label_alone(site, zone):
    """The record loader refuses such tags, so the values are written into the data document's
    reserved dictionaries directly. The label and the note stay the script's words; each value is
    the text of its own row cell, never markup or an attribute."""
    doc = site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))
    for dim, value in HOSTILE_VALUES.items():
        doc["reserved_dicts"][dim] = [f"{value}#{i}" for i in range(len(doc["reserved_dicts"][dim]))]
    (site / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")
    for dim, value in HOSTILE_VALUES.items():
        page, shown = breakdown(site, zone, {"down": [dim], "measure": "metered"})
        assert unsafe_nodes(page["tree"]) == [], dim
        rows = rows_of(tables(shown)[0])
        assert rows[0][0] == title_case(RESERVED[dim] + LABEL) and NOTE in notes(shown), dim
        assert f"{value}#0" in [r[0] for r in rows[1:]], (dim, "its own row, as text")
        assert all(value not in v for n in walk(page["tree"]) for v in n.get("attrs", {}).values()), dim
        assert not any(n.get("tag") in ("img", "script") for n in walk(page["tree"])), dim
        grouped = [t for t in notes(shown) if t.startswith("Grouped down by")]
        assert len(grouped) == 1 and re.fullmatch(re.escape(f"Grouped down by {RESERVED[dim]}{LABEL}.") + r" \d+ record\(s\)\.", grouped[0]), (dim, grouped)
        assert all(value not in t for t in notes(shown)), (dim, "no note holds it")


def test_the_label_and_the_note_are_fixed_words_of_the_script(site):
    """Each label is one string literal of the script, and so is the note: neither is built from
    the data the page reads."""
    source = (site / "dashboard.js").read_text(encoding="utf-8")
    for dim, word in RESERVED.items():
        assert source.count(f'{{ id: "{dim}", label: "{word}{LABEL}", kind: "reserved"') == 1, word
        assert source.count(f'"{word}{LABEL}"') == 1, word
    assert fixed_literal_problems(source, "SHARES_NOTE") == []


JS_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def fixed_literal_problems(source, name):
    """Why ``var <name> = ...;`` is not fixed words: the whole statement is read, token by token, to
    its own ";" (a ";" inside a string is the note's words), and it must be two or more string
    literals joined by "+" and nothing else; and <name> is assigned nowhere else in the script."""
    decl = f"var {name} = "
    if source.count(decl) != 1:
        return [f"{decl!r} is declared {source.count(decl)} times"]
    at, parts = source.index(decl) + len(decl), 0
    while True:
        string = JS_STRING.match(source, at)
        if string is None:
            return [f"not a string literal at {source[at:at + 40]!r}"]
        parts += 1
        at = re.compile(r"\s*").match(source, string.end()).end()
        if source.startswith("+", at):
            at = re.compile(r"\+\s*").match(source, at).end()
            continue
        if source.startswith(";", at):
            break
        return [f"not a + or the statement's end at {source[at:at + 40]!r}"]
    problems = [] if parts >= 2 else [f"{name} is one literal, not a concatenation"]
    assigned = re.findall(rf"(?<![\w.$]){name}\s*(?:[-+*/%|&^]?=(?!=)|\+\+|--)", source)
    if len(assigned) != 1:
        problems.append(f"{name} is assigned {len(assigned)} times")
    return problems


@pytest.mark.parametrize(("old", "new"), [
    ('" +\n    "cost goes', '"+x+"cost goes'),
    ('" +\n    "cost goes', '" + x +\n    "cost goes'),
    ('" +\n    "cost goes', '" - x +\n    "cost goes'),
    ('" +\n    "cost goes', '" || x +\n    "cost goes'),
    ("group.\";\n", "group.\"; SHARES_NOTE = \"c\"+x+\"d\";\n"),
    ("group.\";\n", "group.\"; SHARES_NOTE += x;\n"),
    ("group.\";\n", "group.\" + x; // a comment\n"),
], ids=["no-space-concatenation", "spaced-variable", "minus-chain", "or-chain", "same-line-reassignment",
        "later-append", "trailing-comment"])
def test_a_shares_note_built_from_data_is_refused(old, new):
    source = (Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.js") \
        .read_text(encoding="utf-8")
    assert fixed_literal_problems(source, "SHARES_NOTE") == []
    start = source.index("var SHARES_NOTE = ")
    assert source.count(old, start, start + 400) == 1, old
    planted = source[:start] + source[start:start + 400].replace(old, new) + source[start + 400:]
    assert fixed_literal_problems(planted, "SHARES_NOTE") != [], new


@pytest.mark.parametrize("dim", list(RESERVED))
def test_a_dimension_planted_without_the_label_is_caught(site, zone, dim):
    plant(site, f'"{RESERVED[dim]}{LABEL}"', f'"{RESERVED[dim]}"')
    with pytest.raises(AssertionError):
        assert_breakdown_labelled(site, zone, dim)


def test_an_overview_planted_without_the_label_is_caught(site, zone):
    plant(site, 'table([titleCase(dimension("project").label), "Records"', 'table(["Project", "Records"')
    with pytest.raises(AssertionError):
        assert_overview_labelled(site, zone)


def test_a_page_planted_without_the_note_is_caught(site, zone):
    plant(site, 'notes.push(el("p", SHARES_NOTE, "note"));', "")
    with pytest.raises(AssertionError):
        assert_breakdown_labelled(site, zone, "task")
    plant(site, 'el("p", PROJECT_SHARES_NOTE, "note")].concat(', "].concat(")
    with pytest.raises(AssertionError):
        assert_overview_labelled(site, zone)
