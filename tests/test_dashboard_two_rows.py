"""Tables drawn in two rows: the primary columns in the row, the other figures in a second row
a +/- button opens, and one Expand all / Collapse all button.

Every two-row table is drawn by ONE function (twoRowTable): no other code makes a row's +/-
button or sets its aria-expanded (the filter picker's own toggle is the one other control with
aria-expanded). The button's name is fixed words, never a record's value. The CSV is unchanged:
one row per group, every column.

The first tests read the script (no node); the rest run the page."""

from __future__ import annotations

import re
from pathlib import Path

from dashboard_page_support import (
    ROW_CONTROL_LABELS,
    build_site,
    detail_rows,
    plain_records,
    rows_of,
    run_page,
    walk,
)

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
CSS = (STATIC / "dashboard.css").read_text(encoding="utf-8")
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)
BREAKDOWN_PRIMARY = ("Records", "Metered (USD)", "Estimate (USD, List Price)", "Turns", "Grade Mean")


def _functions():
    return dict(FUNCTION.findall(JS))


# ---------------------------------------------------------------- the source (runs everywhere)

def test_one_function_sets_aria_expanded_on_a_row_control():
    setters = sorted(name for name, body in _functions().items() if 'setAttribute("aria-expanded"' in body)
    assert setters == ["makePicker", "twoRowTable"]
    assert JS.count('setAttribute("aria-expanded"') == 3
    assert JS.count('"expander"') == 1 and JS.count('"detailrow"') == 1 and JS.count('"expandall"') == 1


def test_the_row_control_s_name_is_fixed_words():
    body = _functions()["twoRowTable"]
    assert 'entry.button.setAttribute("aria-label", on ? ROW_FEWER : ROW_MORE);' in body
    assert body.count('"aria-label"') == 1
    assert f'var ROW_MORE = "{ROW_CONTROL_LABELS[0]}";' in JS
    assert f'var ROW_FEWER = "{ROW_CONTROL_LABELS[1]}";' in JS
    assert 'var EXPAND_ALL = "Expand all";' in JS and 'var COLLAPSE_ALL = "Collapse all";' in JS


def test_the_breakdown_is_two_rows_only_with_one_header_row():
    assert 'var BREAKDOWN_PRIMARY = ["records", "metered", "estimate", "turns", "grade_mean"];' in JS
    assert ('host.appendChild(tableWrap("Breakdown table", b.table, cfg.across === null\n'
            '        ? primaryColumns(b.table.numericFrom, MEASURES.map(function (m) { return m[0]; }), '
            'BREAKDOWN_PRIMARY)\n        : null));') in JS
    wrap = _functions()["tableWrap"]
    assert "var two = twoRowTable(model, primary, narrow === true);" in wrap


def test_the_other_cells_and_closed_rows_are_hidden_by_the_hidden_attribute():
    body = _functions()["twoRowTable"]
    assert "more.forEach(function (c) { c.hidden = on; });" in body
    assert "entry.detail.hidden = !on || !twoRows();" in body
    assert "data-more" not in CSS and "detailrow" not in CSS


# ---------------------------------------------------------------- the page (needs node)

def _breakdown_table(tree):
    """The Breakdown's table and the node holding its region (and, in two rows, Expand all)."""
    for holder in walk(tree):
        for node in holder.get("children", []):
            if node.get("attrs", {}).get("aria-label") == "Breakdown table":
                return [c for c in node["children"] if c.get("tag") == "table"][0], holder
    raise AssertionError("no Breakdown table")


def _buttons(node, cls):
    return [n for n in walk(node) if n.get("tag") == "button" and n.get("class") == cls]


def test_the_breakdown_draws_primary_columns_and_a_second_row(tmp_path):
    site = build_site(tmp_path, plain_records())
    page = run_page(site)
    table, wrap = _breakdown_table(page["tree"])
    assert table["class"] == "tworow"
    head = table["children"][0]["children"]
    kept = [c for c in head if "data-more" not in c["attrs"]]
    assert [rows_of({"children": [{"children": kept}]})[0][i] for i in range(1, len(kept))] == list(BREAKDOWN_PRIMARY)
    body = rows_of(table)[1:]
    pairs = detail_rows(table)
    assert len(pairs) == len(body) > 0
    names = [rows_of(table)[0][i] for i, c in enumerate(head) if "data-more" in c["attrs"]]
    for row, pair in zip(body, pairs):
        assert [n for n, v in pair] == names
        values = [row[i] for i, c in enumerate(head) if "data-more" in c["attrs"]]
        assert [v for n, v in pair] == values
    rows = _buttons(table, "expander")
    assert len(rows) == len(body)
    assert all(b["attrs"]["aria-expanded"] == "false" and b["attrs"]["aria-label"] == ROW_CONTROL_LABELS[0]
               and b["children"][0]["text"] == "+" for b in rows)
    assert all(tr["hidden"] for tr in table["children"] if tr.get("class") == "detailrow")
    more = [c for tr in table["children"] if tr.get("class") != "detailrow" for c in tr["children"]
            if "data-more" in c["attrs"]]
    assert more and all(c["hidden"] for c in more)
    assert [b["children"][0]["text"] for b in _buttons(wrap, "expandall")] == ["Expand all"]
    # the CSV: one row per group, every column
    view = page["view"]
    assert len(view["csvTable"]["body"]) == len(body)
    assert len(view["csvTable"]["headers"]) == len(head)


def test_a_row_and_expand_all_open_the_second_rows(tmp_path):
    site = build_site(tmp_path, plain_records())
    one = run_page(site, actions=[{"ctlPrefix": "row-more", "nth": 0, "click": True}])
    table, _ = _breakdown_table(one["tree"])
    first = _buttons(table, "expander")[0]
    assert first["attrs"]["aria-expanded"] == "true" and first["attrs"]["aria-label"] == ROW_CONTROL_LABELS[1]
    assert first["children"][0]["text"] == chr(0x2212)
    details = [tr for tr in table["children"] if tr.get("class") == "detailrow"]
    assert not details[0]["hidden"] and all(tr["hidden"] for tr in details[1:])
    every = run_page(site, actions=[{"ctl": "expand-all", "click": True}])
    table, wrap = _breakdown_table(every["tree"])
    assert all(not tr["hidden"] for tr in table["children"] if tr.get("class") == "detailrow")
    assert all(b["attrs"]["aria-expanded"] == "true" for b in _buttons(table, "expander"))
    assert [b["children"][0]["text"] for b in _buttons(wrap, "expandall")] == ["Collapse all"]


def test_with_a_column_dimension_the_grid_stays(tmp_path):
    site = build_site(tmp_path, plain_records())
    page = run_page(site, actions=[{"ctl": "columns", "set": "model"}])
    table, wrap = _breakdown_table(page["tree"])
    assert table["class"] == ""
    assert _buttons(wrap, "expander") == [] and _buttons(wrap, "expandall") == []


# ---------------------------------------------------------------- the session drill-down (D23)

DRILL_PRIMARY = ("Row", "Turn Index", "Outcome", "Tags", "Metered (USD)", "Estimate (USD, List Price)")


def test_the_drill_down_keeps_its_primary_columns_through_the_same_helper():
    assert "var DRILL_PRIMARY = [0, 1, 4, 5, 12, 15];" in JS
    assert JS.count('host.appendChild(tableWrap("Session drill-down table", model, DRILL_PRIMARY));') == 1
    headers = re.search(r"var DRILL_HEADERS = \[(.*?)\];", JS, re.DOTALL).group(1)
    names = re.findall(r'"([^"]*)"', headers)
    kept = [names[i] for i in (0, 1, 4, 5, 12, 15)]
    assert kept == ["Row", "Turn index", "Outcome", "Tags", "Metered (USD)", "Estimate (USD, list price)"]


def test_the_page_draws_the_drill_down_in_two_rows(tmp_path):
    from dashboard_session_support import code_of_session, drill_docs
    from dashboard_view_support import data_of

    site = build_site(tmp_path, drill_docs(), "site", "--tz", "utc")
    code = code_of_session(data_of(site), "run-1")
    page = run_page(site, fragment=f"#drill1;i={code}")
    found = None
    for holder in walk(page["tree"]):
        for node in holder.get("children", []):
            if node.get("attrs", {}).get("aria-label") == "Session drill-down table":
                found = ([c for c in node["children"] if c.get("tag") == "table"][0], holder)
    assert found is not None
    table, holder = found
    assert table["class"] == "tworow"
    head = table["children"][0]["children"]
    shown = [rows_of(table)[0][i] for i, c in enumerate(head) if "data-more" not in c["attrs"]]
    assert shown == list(DRILL_PRIMARY)
    body = rows_of(table)[1:]
    assert len(detail_rows(table)) == len(body) == len(_buttons(table, "expander")) > 0
    assert [b["children"][0]["text"] for b in _buttons(holder, "expandall")] == ["Expand all"]


# ---------------------------------------------------------------- Quality (D37)

QUALITY_SUMMARY_SHOWN = ("Records", "Graded Records", "Metered (USD)")
QUALITY_SPLIT_SHOWN = ("Grade", "Records", "Metered (USD)")


def test_quality_s_tables_are_drawn_through_the_same_helper():
    assert "var QUALITY_SUMMARY_PRIMARY = [0, 1, 2, 4];" in JS
    assert "var QUALITY_SPLIT_PRIMARY = [0, 1, 2, 3];" in JS
    body = _functions()["qualityScreen"]
    assert "host.appendChild(tableWrap(t.summary.label, t.summary, QUALITY_SUMMARY_PRIMARY));" in body
    assert "host.appendChild(tableWrap(t.split.label, t.split, QUALITY_SPLIT_PRIMARY));" in body
    # the overall table (five columns) stays whole
    assert "host.appendChild(tableWrap(tables.overall.label, tables.overall));" in body
    assert 'host.appendChild(el("h3", "All Records By Grade", "qsub"));' in body
    assert 'host.appendChild(el("h3", "By " + dim.label, "qsub"));' in body
    assert "h3.qsub {" in CSS


def _region(tree, label):
    """The table inside the region named ``label`` and the node holding that region."""
    for holder in walk(tree):
        for node in holder.get("children", []):
            if node.get("attrs", {}).get("aria-label") == label:
                return [c for c in node["children"] if c.get("tag") == "table"][0], holder
    raise AssertionError(f"no region {label!r}")


def _shown_names(table):
    head = table["children"][0]["children"]
    return [rows_of(table)[0][i] for i, c in enumerate(head) if "data-more" not in c["attrs"]]


def test_quality_draws_its_subheads_and_two_row_tables(tmp_path):
    from dashboard_quality_support import quality_docs, quality_section

    page = run_page(build_site(tmp_path, quality_docs(), "site", "--tz", "utc"))
    section = quality_section(page["tree"])
    subheads = [n for n in walk(section) if n.get("tag") == "h3"]
    assert len(subheads) == 4 and all(h["class"] == "qsub" for h in subheads)
    overall, _ = _region(section, "Cost against grade, all records")
    assert overall["class"] == "" and _buttons(overall, "expander") == []
    for dim in ("project", "agent", "model"):
        for part, shown in (("summary", QUALITY_SUMMARY_SHOWN), ("cost by grade", QUALITY_SPLIT_SHOWN)):
            table, holder = _region(section, f"Quality by {dim}: {part}")
            assert table["class"] == "tworow"
            assert _shown_names(table)[1:] == list(shown)
            body = rows_of(table)[1:]
            assert len(detail_rows(table)) == len(body) == len(_buttons(table, "expander")) > 0
            assert [b["children"][0]["text"] for b in _buttons(holder, "expandall")] == ["Expand all"]


# ---------------------------------------------------------------- phone width (D42)

SESSIONS_SHOWN = ("Session", "Records", "Metered (USD)")
EV_TASKS_SHOWN = ("Task", "Status", "Budget (USD)", "AC (USD)")
EV_WORTH_SHOWN = ("Task", "Baseline Value (USD)", "AC (USD)", "Leverage (Baseline / AC)")


def test_every_two_row_table_is_drawn_through_the_one_helper():
    callers = sorted(name for name, body in _functions().items() if "twoRowTable(" in body and name != "twoRowTable")
    assert callers == ["sessionTableNode", "tableWrap"]
    assert JS.count("twoRowTable(") == 3              # its definition and its two callers
    # the tables tableWrap draws in two rows: the Breakdown (pinned above), the drill-down, Quality's
    # two per dimension, and Earned Value's parts that name their phone-width columns (Tasks, Worth It)
    assert sorted(re.findall(r"tableWrap\(([^\n]*), (\w+_PRIMARY|part\.phone, true)\)", JS)) == [
        ("\"Session drill-down table\", model", "DRILL_PRIMARY"),
        ("part.table.label, part.table", "part.phone, true"),
        ("t.split.label, t.split", "QUALITY_SPLIT_PRIMARY"),
        ("t.summary.label, t.summary", "QUALITY_SUMMARY_PRIMARY"),
    ]


def test_sessions_tasks_and_worth_it_are_two_rows_only_at_phone_width():
    assert "var SESSIONS_PRIMARY = [0, 4, 6];" in JS
    assert "var EV_TASKS_PRIMARY = [0, 1, 2, 6];" in JS
    assert "var EV_WORTH_PRIMARY = [0, 1, 4, 6];" in JS
    assert "var two = twoRowTable(model, SESSIONS_PRIMARY, true, function (r, text) {" in _functions()["sessionTableNode"]
    assert JS.count("phone: EV_TASKS_PRIMARY") == 1 and JS.count("phone: EV_WORTH_PRIMARY") == 1
    assert 'var PHONE_WIDTH = "(max-width: 40rem)";' in JS and "@media (max-width: 40rem)" in CSS
    headers = re.search(r"var SESSION_HEADERS = \[(.*?)\];", JS, re.DOTALL).group(1)
    assert [re.findall(r'"([^"]*)"', headers)[i] for i in (0, 4, 6)] == list(SESSIONS_SHOWN)


def _sessions_table(tree):
    from dashboard_session_support import sessions_section

    (holder,) = [n for n in walk(sessions_section(tree)) if n.get("class") == "twotable"]
    (table,) = [c for c in holder["children"] if c.get("tag") == "table"]
    return table, holder


def _is_two_rows(table, holder, shown):
    """The table as drawn at phone width: its primary columns in the row, the rest hidden there and
    held in a second row its +/- button opens; Expand all shown."""
    assert table["class"] == "tworow-narrow"
    assert _shown_names(table) == list(shown)
    more = [c for tr in table["children"] if tr.get("class") != "detailrow" for c in tr["children"]
            if "data-more" in c["attrs"]]
    assert more and all(c["hidden"] for c in more)
    rows = _buttons(table, "expander")
    assert len(rows) == len(rows_of(table)[1:]) == len(detail_rows(table)) > 0
    assert all(not b["hidden"] and b["attrs"]["aria-label"] == ROW_CONTROL_LABELS[0] for b in rows)
    assert [(b["hidden"], b["children"][0]["text"]) for b in _buttons(holder, "expandall")] == [(False, "Expand all")]


def _is_whole(table, holder):
    """The table as drawn on a wider screen (or with no width to read): every column in the row,
    no +/- button or Expand all shown, no second row open."""
    assert table["class"] == "tworow-narrow"
    assert all(not c["hidden"] for tr in table["children"] if tr.get("class") != "detailrow"
               for c in tr["children"])
    assert all(b["hidden"] for b in _buttons(table, "expander"))
    assert all(tr["hidden"] for tr in table["children"] if tr.get("class") == "detailrow")
    assert [b["hidden"] for b in _buttons(holder, "expandall")] == [True]


def test_the_sessions_table_at_phone_width_and_on_a_wider_screen(tmp_path):
    from dashboard_session_support import session_docs

    site = build_site(tmp_path, session_docs(), "site", "--tz", "utc")
    phone = run_page(site, shims={"PHONE": "true"})
    table, holder = _sessions_table(phone["tree"])
    _is_two_rows(table, holder, SESSIONS_SHOWN)
    # the session's link still leads its row
    assert [c.get("tag") for c in table["children"][1]["children"][0]["children"]] == ["button", "a"]
    for width in ("false", "throw"):
        wide = run_page(site, shims={"PHONE": width})
        _is_whole(*_sessions_table(wide["tree"]))
    # no setting at all: the query is refused, and the table stays whole
    _is_whole(*_sessions_table(run_page(site)["tree"]))
    # the screen narrows after the page is drawn: the table follows
    turned = run_page(site, shims={"PHONE": "false"}, actions=[{"phone": True}])
    _is_two_rows(*_sessions_table(turned["tree"]), SESSIONS_SHOWN)
    # its own Expand all (the second on the page; the Breakdown's is the first)
    opened = run_page(site, shims={"PHONE": "true"}, actions=[{"ctlPrefix": "expand-all", "nth": 1, "click": True}])
    table, holder = _sessions_table(opened["tree"])
    assert all(not tr["hidden"] for tr in table["children"] if tr.get("class") == "detailrow")
    assert [b["children"][0]["text"] for b in _buttons(holder, "expandall")] == ["Collapse all"]


def _ev_parts(tree):
    from test_dashboard_ev_screen import ev_section

    # the plan whose Worth It table holds rows (the metered plan: its tasks carry a baseline)
    section = ev_section(tree)
    for n in (1, 2, 3):
        worth = _region(section, f"Earned value plan {n}: worth it")
        if rows_of(worth[0])[1:]:
            return {"tasks": _region(section, f"Earned value plan {n}: tasks"), "worth it": worth}
    raise AssertionError("no plan with a Worth It row")


def test_earned_value_s_tasks_and_worth_it_at_phone_width_and_on_a_wider_screen(tmp_path):
    from test_dashboard_ev_screen import corpus, site_of

    site, _ = site_of(tmp_path, corpus())
    phone = _ev_parts(run_page(site, shims={"PHONE": "true"})["tree"])
    _is_two_rows(*phone["tasks"], EV_TASKS_SHOWN)
    _is_two_rows(*phone["worth it"], EV_WORTH_SHOWN)
    for width in ("false", "throw"):
        wide = _ev_parts(run_page(site, shims={"PHONE": width})["tree"])
        _is_whole(*wide["tasks"])
        _is_whole(*wide["worth it"])
    # the other Earned Value tables stay plain at every width
    for n in (1, 2):
        figures, _ = _region(run_page(site, shims={"PHONE": "true"})["tree"], f"Earned value plan {n}: figures")
        assert figures["class"] == "" and _buttons(figures, "expander") == []
