"""Every note goes below the table or chart it supports, as one bulleted list.

Under each table or chart, a list (ul.notes) holds all of its notes, one item each, the words as
they were. A note that belongs to no table moves under the one it supports: the header's note on
the kinds of cost and the one Build Details carried go under Cost's table. Help text in the
Breakdown's and Sessions' settings stays where it is, and a line shown in place of a table (no
records, no session chosen) stays a line. The first tests read the script and the stylesheet (no
node); the page tests run the page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_page_support import build_site, plain_records, run_page, text_of, unsafe_nodes, walk

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
CSS = (STATIC / "dashboard.css").read_text(encoding="utf-8")
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)
# A note drawn straight onto the page: appendChild(el("p", ... "note")); or the same behind a choice,
# appendChild(cond ? el("p", ...) : el("p", ... "note"));
DRAWN_NOTE = re.compile(r'appendChild\((?:[\w.]+ \? )?el\("p",(?:(?!\);\n).)*?"note"\)\);\n', re.DOTALL)

# Each function that draws a table or chart with notes, and how many note lines it may still draw
# straight onto the page: only a line shown in place of a table (For what's "No records in this
# period.", Earned value's "No plan" line, the drill-down's "No session is chosen"), the help
# text inside the Table Controls panel the Breakdown and Sessions share (controlsPanel), and Data
# health's problem count, the lead-in of its own list of problem lines (a choice between two lines).
NOTE_LINES_ALLOWED = {"header": 0, "buildDetails": 0, "costPanel": 0, "forWhatPanel": 1, "trendSection": 0,
                      "totalsSection": 0, "healthSection": 1, "qualityScreen": 0, "evPart": 0, "evScreen": 1,
                      "breakdownScreen": 0, "sessionsScreen": 0, "controlsPanel": 1, "drillScreen": 1}
# The helpers that make notes hand them back; they draw nothing themselves.
NOTE_MAKERS = ("shareFlagNotes", "breakdownNotes", "drillNotes")
BREAKDOWN_COST_NOTE = "Cost columns are never added together (see Cost). Reasoning tokens are already inside output tokens. "
# The header's note on the kinds of cost became Cost's kinds, one bullet each; the first of them.
FIRST_KIND = "Metered is what a pay-as-you-go API key was charged."
BUILD_RULE = "OpenALR keeps three kinds of cost apart: "


def _functions():
    return dict(FUNCTION.findall(JS))


# ---------------------------------------------------------------- the source (runs everywhere)

def test_each_note_list_is_drawn_after_its_table_by_one_helper():
    functions = _functions()
    helper = functions["notesBelow"]
    assert 'var list = el("ul", null, "notes");' in helper and 'var item = el("li");' in helper
    assert "host.appendChild(list);" in helper and "innerHTML" not in helper
    for name, allowed in NOTE_LINES_ALLOWED.items():
        assert len(DRAWN_NOTE.findall(functions[name])) == allowed, name
    for name in NOTE_MAKERS:
        body = functions[name]
        assert "appendChild(" not in body and body.rstrip().endswith("return notes;"), name


def test_the_breakdown_cost_note_is_below_the_breakdown_table():
    body = _functions()["breakdownScreen"]
    drawn = body.index('host.appendChild(tableWrap("Breakdown table", b.table, cfg.across === null')
    assert body.index("notesBelow(host, notes);") > drawn
    assert body.index("var notes = breakdownNotes(b);") < drawn       # made first, drawn after
    assert '"Cost columns are never added together (see Cost). Reasoning tokens are already inside output tokens. " +' \
        in _functions()["breakdownNotes"]


def test_the_notes_that_belong_to_no_table_go_under_cost():
    functions = _functions()
    assert '"note"' not in functions["header"] and "model.rule" not in functions["buildDetails"]
    assert "rule:" not in functions["buildDetailsModel"]
    cost = functions["costPanel"]
    assert cost.index("var kinds = COST_KINDS.concat([NO_FIGURE_NOTE])") < cost.index("notesBelow(section, kinds.concat([")
    assert cost.index('el("p", BUILD_RULE, "note")') > cost.index("notesBelow(section, kinds.concat([")
    assert JS.count("COST_KINDS") == 2 and JS.count("BUILD_RULE") == 2


def test_the_notes_list_has_its_own_style():
    assert "ul.notes { margin: 0.4rem 0 0.8rem; padding-left: 1.2rem; max-width: 55rem; }" in CSS
    assert "ul.notes p { margin: 0.15rem 0; }" in CSS


# ---------------------------------------------------------------- the page (node)

# a two-row table's holder (twotable: its Expand all button, then its region) is a table too
VISUAL = (("table", ""), ("div", "tablewrap"), ("div", "chart"), ("div", "twotable"))


def _visual(node):
    return (node.get("tag"), node.get("class")) in VISUAL


def _only_links(p):
    """A paragraph that is only a way back (its words are all links), or empty and hidden."""
    kids = p.get("children", [])
    return all(k.get("tag") == "a" for k in kids)


def _site(tmp_path):
    return build_site(tmp_path, [*plain_records(), "this is not json"])


def test_page_every_note_is_in_a_list_right_after_its_table_or_chart(tmp_path):
    page = run_page(_site(tmp_path))
    assert page["error"] is None
    tree = page["tree"]
    assert unsafe_nodes(tree) == []
    lists = 0
    for node in walk(tree):
        kids = node.get("children", [])
        if not any(_visual(k) for k in kids):
            continue
        for i, kid in enumerate(kids):
            if kid.get("tag") == "p" and kid.get("class") == "note":
                assert _only_links(kid), text_of(kid)          # a loose note beside a table
            if kid.get("tag") == "ul" and kid.get("class") == "notes":
                lists += 1
                assert i > 0 and _visual(kids[i - 1]), text_of(kid)
                assert kid["children"], "an empty list"
                for li in kid["children"]:
                    [p] = li["children"]
                    assert p["tag"] == "p" and p["class"] in ("note", "bad") and text_of(p)
    # each list sits right after a table or chart, wherever it is
    every = [n for n in walk(tree) if n.get("tag") == "ul" and n.get("class") == "notes"]
    assert len(every) == lists and lists >= 8, lists


def test_page_the_breakdown_cost_note_and_the_moved_notes_are_below_their_tables(tmp_path):
    tree = run_page(_site(tmp_path))["tree"]
    lists = [n for n in walk(tree) if n.get("tag") == "ul" and n.get("class") == "notes"]
    texts = [[text_of(li) for li in ul["children"]] for ul in lists]
    [breakdown] = [t for t in texts if any(BREAKDOWN_COST_NOTE in x for x in t)]
    assert breakdown[0].startswith("Grouped down by ")
    assert any(x.startswith("As of ") for t in texts for x in t)
    [cost] = [t for t in texts if any(x.startswith(FIRST_KIND) for x in t)]
    assert any(x.startswith(BUILD_RULE) for x in cost) and cost[0] == FIRST_KIND
    # nothing of the kind is left in the header or in Build Details
    [details] = [n for n in walk(tree) if n.get("tag") == "details"]
    assert [n for n in walk(details) if n.get("class") == "note"] == []
    loose = [n for n in tree["children"] if n.get("tag") == "p" and n.get("class") == "note" and not _only_links(n)]
    assert [text_of(n) for n in loose] == []


PROBLEM_COUNT = " problem line(s) from loading."
UNTAGGED_SESSIONS = "Sessions Contributing To Untagged Spend"


def _health_children(tree):
    """The children of the node that holds the problem count line, and that line's index. The page
    draws one count line: a second one anywhere (a duplicated draw) fails."""
    found = [(node.get("children", []), i) for node in walk(tree)
             for i, kid in enumerate(node.get("children", []))
             if kid.get("tag") == "p" and text_of(kid).endswith(PROBLEM_COUNT)]
    if not found:
        raise AssertionError("no problem count line")
    assert len(found) == 1, f"{len(found)} problem count lines"
    return found[0]


def test_page_the_problem_count_leads_its_list_of_problem_lines(tmp_path):
    tree = run_page(_site(tmp_path))["tree"]
    kids, at = _health_children(tree)
    count_line = kids[at]
    assert count_line["class"] == "bad" and text_of(count_line).startswith("1" + PROBLEM_COUNT)
    following = kids[at + 1]                                 # the list it labels comes right after it
    assert following.get("tag") == "ul" and following.get("class") == ""
    [item] = following["children"]
    assert item["tag"] == "li" and "not JSON" in text_of(item)
    # the count is no longer in any notes list
    for ul in walk(tree):
        if ul.get("tag") == "ul" and ul.get("class") == "notes":
            assert not any(text_of(li).endswith(PROBLEM_COUNT) for li in ul["children"]), text_of(ul)


def _header_row(table):
    return [text_of(c) for c in table["children"][0]["children"]]


def _problem_lines_placed(tree):
    """The count line and its list sit after the Check table and its notes, and before the
    untagged-sessions table."""
    kids, at = _health_children(tree)
    [check] = [i for i, k in enumerate(kids) if k.get("tag") == "table" and _header_row(k) == ["Check", "Count"]]
    [heading] = [i for i, k in enumerate(kids) if k.get("tag") == "h3" and text_of(k) == UNTAGGED_SESSIONS]
    assert kids[heading + 1].get("tag") == "table"
    assert at < heading and at + 1 < heading                 # the count line and its list come first
    # ... and after the Check table, with only that table's own notes list between them
    assert check < at, (check, at)
    between = kids[check + 1:at]
    assert all((k.get("tag"), k.get("class")) == ("ul", "notes") for k in between), between
    assert len(between) <= 1, between
    # the Check table's notes, when drawn, are not left behind below the count line
    assert not any((k.get("tag"), k.get("class")) == ("ul", "notes") for k in kids[at:heading]), at


def test_page_the_problem_lines_are_not_after_the_untagged_sessions_table(tmp_path):
    _problem_lines_placed(run_page(_site(tmp_path))["tree"])


# ---------------------------------------------------------------- the place pins, on a built tree (no node)

def _node(tag, text=None, cls="", children=()):
    return {"tag": tag, "class": cls, "attrs": {},
            "children": [*children, *([{"text": text}] if text is not None else [])]}


def _row(*cells):
    return _node("tr", children=[_node("th", c) for c in cells])


HEALTH_PARTS = {
    "items": _node("table", children=[_row("Item", "Count")]),
    "items-notes": _node("ul", cls="notes", children=[_node("li", children=[_node("p", "Biggest money first.", "note")])]),
    "check": _node("table", children=[_row("Check", "Count")]),
    "check-notes": _node("ul", cls="notes", children=[_node("li", children=[_node("p", "Synthetic.", "note")])]),
    "count": _node("p", "1" + PROBLEM_COUNT, "bad"),
    "problems": _node("ul", children=[_node("li", "x.jsonl:1: not JSON")]),
    "untagged-heading": _node("h3", UNTAGGED_SESSIONS),
    "untagged": _node("table", children=[_row("Session", "Records")]),
}
AS_DRAWN = ("items", "items-notes", "check", "check-notes", "count", "problems", "untagged-heading", "untagged")


def _health(order):
    return _node("main", children=[HEALTH_PARTS[part] for part in order])


def test_the_place_pin_holds_on_the_order_the_page_draws():
    _problem_lines_placed(_health(AS_DRAWN))
    _problem_lines_placed(_health([p for p in AS_DRAWN if p != "check-notes"]))


@pytest.mark.parametrize("order", [
    ("items", "items-notes", "count", "problems", "check", "check-notes", "untagged-heading", "untagged"),
    ("count", "problems", "items", "items-notes", "check", "check-notes", "untagged-heading", "untagged"),
    ("items", "items-notes", "check", "count", "problems", "check-notes", "untagged-heading", "untagged"),
    ("items", "items-notes", "check", "check-notes", "items-notes", "count", "problems", "untagged-heading",
     "untagged"),
], ids=["above-the-check-table", "at-the-top", "between-the-check-table-and-its-notes", "another-list-between"])
def test_problem_lines_above_the_check_table_or_its_notes_are_caught(order):
    with pytest.raises(AssertionError):
        _problem_lines_placed(_health(order))


@pytest.mark.parametrize("extra", [
    ("count",), ("count", "problems"),
], ids=["second-count-line", "second-count-line-and-list"])
def test_a_second_problem_count_line_is_caught(extra):
    assert _health_children(_health(AS_DRAWN))[1] == AS_DRAWN.index("count")
    with pytest.raises(AssertionError, match="2 problem count lines"):
        _health_children(_health((*AS_DRAWN, *extra)))
    nested = _health(AS_DRAWN)
    nested["children"].append(_node("section", children=[HEALTH_PARTS[p] for p in extra]))
    with pytest.raises(AssertionError, match="2 problem count lines"):
        _health_children(nested)
