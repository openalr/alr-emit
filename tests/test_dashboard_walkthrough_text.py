"""The dashboard's walkthrough fixes, read from the page's source (no node needed).

The page tests run the page on node and check what it shows; these read dashboard.js as
text, so each fix holds (and its loss is caught) where node is missing too.
"""

from __future__ import annotations

import re
from pathlib import Path

from dashboard_page_support import unsafe_nodes

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text("utf-8")


def _function(name: str) -> str:
    match = re.search(rf"(?ms)^  function {name}\((.*?)^  \}}", JS)
    assert match, f"dashboard.js has no {name}()"
    return match.group(1)


def _render() -> str:
    return _function("render")


# ------------------------------------------------------------------ the Glossary

GLOSSARY_TERMS = ("BAC", "PV", "EV", "AC", "CPI", "SPI")


def test_the_glossary_is_in_the_page_with_a_formula_for_every_term():
    block = re.search(r"(?ms)^  var GLOSSARY = \[\n(.*?)^  \];", JS)
    assert block, "dashboard.js has no GLOSSARY"
    terms = re.findall(r'^    \["([A-Z]+)", "([^"]+)", "([^"]+)",', block.group(1), re.M)
    assert tuple(t[0] for t in terms) == GLOSSARY_TERMS
    for term, _name, formula in terms:
        assert formula.startswith(f"{term} = "), (term, formula)
    assert 'var GLOSSARY_ID = "glossary";' in JS
    body = _function("glossarySection")
    assert 'var heading = sectionHeading("Glossary", GLOSSARY_ID);' in body
    assert "el(\"li\", glossaryLine(term))" in body


def test_the_glossary_sits_after_earned_value_before_the_totals():
    render = _render()
    assert render.index("evScreen(app, doc);") < render.index("glossarySection(app);") \
        < render.index("totalsSection(app, t);")


def test_the_figures_table_links_to_the_glossary():
    model = _function("evPlanModel")
    figures = model.index('caption: "Figures"')
    assert model.index("glossary: true", figures) > figures
    body = _function("evPart")
    assert "part.glossary === true ? glossaryLink() : null].concat(more || []));" in body
    assert 'p.appendChild(anchor("What these mean", "glossary"));' in _function("glossaryLink")


def test_the_quality_and_earned_value_screen_code_makes_no_link_itself():
    """The screen code test_dashboard_quality.py scans (from the Quality screen's banner to the
    page's state) holds the Earned value screen too and may not call anchor(): the Glossary link
    is made before it, with the page's other links."""
    code = JS[JS.index("/* ---- the Quality screen"):JS.index("  var screen = null;")]
    assert "anchor(" not in code
    assert JS.index("  function glossaryLink() {") < JS.index("/* ---- the Quality screen")


# ------------------------------------------------------------------ Figures: the bound on the value

def test_the_figures_table_has_no_bound_column_and_marks_the_value():
    model = _function("evPlanModel")
    start = model.index('caption: "Figures"')
    figures = model[start:model.index("m.parts.push", start)]
    assert '["Figure", "Value"]' in figures and '"Bound"' not in figures
    assert "evBound(" not in figures
    assert "evMarked(ac[0], plainObject(plan.ac).lower_bound, EV_AT_LEAST)" in model
    assert "evMarked(evRatio(plan.cpi, evCpiWhy(plan.ac)), plan.cpi_upper_bound, EV_AT_MOST)" in model
    assert 'var EV_AT_LEAST = " (at least)";' in JS and 'var EV_AT_MOST = " (at most)";' in JS
    assert "note: marked ? EV_MARKED_NOTE" in figures
    assert "return flag === true && /^-?\\d/.test(text) ? text + mark : text;" in _function("evMarked")


# ------------------------------------------------------------------ turn shares: By grade, booked

def test_the_overall_by_grade_table_reads_the_turn_shares_and_says_so():
    view = _function("qualityView")
    assert "add(byGrade, r, true);" in view and "add(overall, r, false);" in view
    assert "by_grade: qualityShape(byGrade)" in view
    tables = _function("qualityTables")
    assert "gradeCells(view.by_grade, k)" in tables and "gradeCells(view.total, k)" not in tables
    assert "el(\"p\", BY_GRADE_SHARES_NOTE, \"note\")]));" in _function("qualityScreen")
    assert ('var BY_GRADE_SHARES_NOTE = "When the turns of one session carry different tags, each turn\'s share of '
            'the " +\n    "session\'s cost goes to that turn\'s own group; whatever is left stays with the session\'s '
            'group.";') in JS


def test_cost_records_booked_reads_the_turn_shares_and_says_so():
    body = _function("bookedWithShares")
    assert "if (booked[i] || added[i] !== null) { n += 1; }" in body
    assert "booked: bookedWithShares(sub)," in _function("overview")
    cost = _function("costPanel")
    assert '["Records booked on this basis", count(o.booked.metered), count(o.booked.api_equivalent),' in cost
    assert "el(\"p\", BOOKED_SHARES_NOTE, \"note\")," in cost


def test_the_totals_records_booked_row_keeps_its_own_count_and_says_why_it_differs():
    totals = _function("totalsSection")
    # the count is each record's own booking (bk_<basis>), unchanged; the note follows the table
    assert '["Records booked on this basis", count(b.metered.records), count(b.api_equivalent.records),' in totals
    assert 'records: sum(column(table, "bk_" + key)),' in _function("totals")
    assert ('app.appendChild(table(headers, rows, 1));\n    notesBelow(app, [el("p", TOTALS_BOOKED_NOTE, "note")]);'
            in totals)
    assert ('var TOTALS_BOOKED_NOTE = "Records booked on this basis counts each record once, on its own booking '
            'only, " +\n    "not by turn shares, so it can differ from the same row under Cost') in JS


# ------------------------------------------------------------------ the page's ids stay a fixed set

def _node(tag, **attrs):
    return {"tag": tag, "ns": None, "class": "", "attrs": attrs, "children": []}


def _page(*nodes):
    return {"tag": "main", "ns": None, "class": "", "attrs": {}, "children": list(nodes)}


def test_the_glossary_id_and_link_are_allowed_and_nothing_like_them_is():
    """The Glossary's id and its link pass the page guard; any other id or in-page address,
    one shaped like it included, is still refused."""
    assert unsafe_nodes(_page(_node("h2", id="glossary"), _node("a", href="#glossary"))) == []
    for bad in ("glossary-x", "xglossary", "Glossary", "x", ""):
        assert unsafe_nodes(_page(_node("h2", id=bad))) == [f"attribute id={bad!r} on h2"], bad
    for bad in ("#glossary-x", "#x", "glossary", "#glossary#x", "#GLOSSARY"):
        assert unsafe_nodes(_page(_node("a", href=bad))) == [f"attribute href={bad!r} on a"], bad
    # both are literals in the page: never built from a value of the records
    assert 'var GLOSSARY_ID = "glossary";' in JS and 'var heading = sectionHeading("Glossary", GLOSSARY_ID);' in JS
    assert JS.count("GLOSSARY_ID") == 2
    assert 'p.appendChild(anchor("What these mean", "glossary"));' in _function("glossaryLink")


def test_the_worth_it_id_and_link_are_allowed_and_nothing_like_them_is():
    """Worth it's id and the link back to it pass the page guard; any id or in-page address
    shaped like it is still refused."""
    assert unsafe_nodes(_page(_node("h2", id="worth-it"), _node("a", href="#worth-it"))) == []
    for bad in ("worth-it-x", "xworth-it", "Worth-It", "worth_it", ""):
        assert unsafe_nodes(_page(_node("h2", id=bad))) == [f"attribute id={bad!r} on h2"], bad
    for bad in ("#worth-it-x", "#xworth-it", "worth-it", "##worth-it", "#worth-it#x", "#WORTH-IT"):
        assert unsafe_nodes(_page(_node("a", href=bad))) == [f"attribute href={bad!r} on a"], bad
    # both are literals in the page: never built from a value of the records
    assert 'var WORTH_IT_ID = "worth-it";' in JS and JS.count("WORTH_IT_ID") == 2
    assert 'worthItBack.link = anchor(BACK_TO + "Worth It", "worth-it");' in _function("worthItBackLink")


def test_the_way_back_to_worth_it_is_linked_only_while_worth_it_is_drawn():
    shown = _function("worthItBackShown")
    assert "if (drawn && !worthItBack.linked) { p.appendChild(worthItBack.link); }" in shown
    assert "if (!drawn && worthItBack.linked) { p.removeChild(worthItBack.link); }" in shown
    assert "p.hidden = !drawn;" in shown
    assert "worthItBackShown(worthItBack.drawn);" in _function("worthItBackLink")
    overview = _function("overviewScreen")
    # (Data Health's "Incomplete cost" row is told the period's figures in the same places)
    assert "last = null;\n        incompleteShown(null);\n        worthItBackShown(false);\n        return;" in overview
    assert ("overviewResults(host, last, header);\n      incompleteShown(last.trust);\n"
            "      worthItBackShown(true);") in overview


# ------------------------------------------------------------------ the ways back up the page

def test_earned_value_has_a_way_back_to_worth_it_under_its_heading():
    # the arrow is written as its escape in the script, never as the raw character
    assert 'var BACK_TO = "\\u2191 Back to ";' in JS
    assert chr(0x2191) not in JS
    assert 'var section = panel("Worth It", WORTH_IT_ID);' in _function("worthItPanel")
    assert "section.appendChild(sectionHeading(title, id));" in _function("panel")
    assert 'heading.setAttribute("id", id);' in _function("sectionHeading")
    screen = _function("evScreen")
    assert ('var heading = sectionHeading("Earned Value", EV_ID, true);\n    root.appendChild(heading);\n'
            '    root.appendChild(worthItBackLink());') in screen
    # made with the page's other links, before the screen code that may make none
    assert JS.index("  function worthItBackLink(") < JS.index("/* ---- the Quality screen")


def test_the_ev_figures_id_and_link_are_allowed_and_nothing_like_them_is():
    """The Figures heading's id and the Glossary's link back to it pass the page guard; any id or
    in-page address shaped like it is still refused."""
    assert unsafe_nodes(_page(_node("h3", id="ev-figures"), _node("a", href="#ev-figures"))) == []
    for bad in ("ev-figures-x", "xev-figures", "EV-figures", "ev_figures", ""):
        assert unsafe_nodes(_page(_node("h3", id=bad))) == [f"attribute id={bad!r} on h3"], bad
    for bad in ("#ev-figures-x", "#xev-figures", "ev-figures", "##ev-figures", "#ev-figures#x", "#EV-FIGURES"):
        assert unsafe_nodes(_page(_node("a", href=bad))) == [f"attribute href={bad!r} on a"], bad
    # both are literals in the page: never built from a value of the records
    assert 'var EV_FIGURES_ID = "ev-figures";' in JS and JS.count("EV_FIGURES_ID") == 2
    assert 'p.appendChild(anchor(BACK_TO + "Earned Value Figures", "ev-figures"));' in _function("figuresBackLink")


def test_the_glossary_has_a_way_back_to_the_first_figures_heading_drawn():
    part = _function("evPart")
    assert "var took = takeId === true && part.glossary === true;" in part
    assert 'if (took) { caption.setAttribute("id", EV_FIGURES_ID); }' in part
    assert part.rstrip().endswith("return took;")
    screen = _function("evScreen")
    assert "model.figuresId = false;" in screen
    assert "if (evPart(block, part, !model.figuresId, more)) { model.figuresId = true; }" in screen
    assert "evPart(root, part, false, outside ? general : []);" in screen   # outside any plan: no id
    glossary = _function("glossarySection")
    assert ('var heading = sectionHeading("Glossary", GLOSSARY_ID);\n    root.appendChild(heading);\n'
            '    /* The way back only when a Figures heading on the page carries the id it goes back to. */\n'
            '    if (evShown !== null && evShown.figuresId === true) { root.appendChild(figuresBackLink()); }'
            ) in glossary
    assert JS.index("  function figuresBackLink(") < JS.index("/* ---- the Quality screen")


# ------------------------------------------------------------------ the Glossary is true of the engine

EV_PY = (ROOT / "alr_emit" / "viewer" / "ev.py").read_text("utf-8")


def _glossary_line(term: str) -> str:
    block = re.search(r"(?ms)^  var GLOSSARY = \[\n(.*?)^  \];", JS).group(1)
    match = re.search(rf'(?ms)^    \["{term}", (.*?)\](?:,\n|\n)', block)
    assert match, term
    return match.group(1)


def test_the_glossary_ac_is_the_engines_plan_ac_spend_on_no_planned_task_included():
    """The engine adds every cost of the plan's project in its basis to AC before it looks at
    the task; spend on no task, an unplanned or an ambiguous one is split out of it, not left out."""
    loop = EV_PY[EV_PY.index("    # 3. AC in the plan's basis"):EV_PY.index("    # 4. PV")]
    assert "if reading.project != project:" in loop
    for split in ("unassigned.add(figure)", "ambiguous.add(figure)", "unplanned.setdefault(reading.task"):
        assert loop.index("ac.add(figure)") < loop.index(split), split
    line = _glossary_line("AC")
    assert ("AC = sum of the costs booked under the plan's project, in its cost basis, on a planned task or not"
            in line)
    assert "including spend on no planned task" in line and "booked to the plan's tasks" not in line
    assert 'caption: "AC In No Planned Task"' in JS


def test_the_marked_note_names_a_partial_cost_and_a_straddling_correction():
    """A Figures value is marked from the spend's lower_bound, which the engine sets for a null
    or partial cost and for a correction straddling the as-of time: _readings sets
    ``complete = False`` on every record such a correction holds, so the sum is a lower bound
    and the value is marked. The note names both causes."""
    assert '"lower_bound": self.lower_bound' in EV_PY
    assert "return self.incomplete > 0" in EV_PY
    assert "self.incomplete += 0 if figure.complete else 1" in EV_PY
    start = EV_PY.index("def _readings(")
    readings = EV_PY[start:EV_PY.index("\n\n\n", start)]
    assert "held = straddling.get(record[\"alr_id\"], [])" in readings
    assert re.search(r"(?m)^        for basis, _, _ in held:\n(?:^ {12}#.*\n)?"
                     r"^ {12}figure = reported\.setdefault\(basis, _Figure\(\)\)\n"
                     r"^ {12}figure\.complete = False$", readings), "_readings no longer marks a straddle"
    note = re.search(r'(?ms)^  var EV_MARKED_NOTE = (.*?);\n', JS).group(1)
    assert "some of its costs are unknown or partial," in note
    assert ("or a correction issued after the as-of time covers records on both sides of it."
            in "".join(re.findall(r'"([^"]*)"', note)))
    model = _function("evPlanModel")
    assert "evMarked(ac[0], plainObject(plan.ac).lower_bound, EV_AT_LEAST)" in model


def test_the_glossary_pv_says_an_undated_task_leaves_the_plan_with_no_pv():
    """The engine gives the plan no PV when any task's PV is None (a task with no planned dates)."""
    assert "pv: Any = UNAVAILABLE if any(v is None for v in pvs.values()) else" in EV_PY
    assert "# 4. PV: linear over each task's planned span; none for the plan if a task has no dates." in EV_PY
    line = _glossary_line("PV")
    assert 'should be used by now; a task with no planned dates leaves " +\n      "the plan with no PV."' in line


# ------------------------------------------------------------------ one spelling: API-Equivalent

_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def test_every_page_string_spells_api_equivalent_one_way_and_only_a_csv_keeps_its_name():
    """The page writes "API-Equivalent" in every string it shows; the only "API-equivalent"
    left is the CSV's own column name, which a CSV keeps."""
    old = [s for s in _STRING.findall(JS) if "API-equivalent" in s]
    assert old == ['"API-equivalent (USD)"'], old
    assert 'var CSV_NAMES = { "API-Equivalent (USD)": "API-equivalent (USD)" };' in JS
    for shown in ('["api_equivalent", "API-Equivalent"]', '["api_equivalent", "API-Equivalent (USD)"]',
                  '"API-Equivalent Value Per Day"', '["API-Equivalent value", usd(t.bases.api_equivalent.money)]',
                  '"API-Equivalent value tagged with a project: "'):
        assert shown in JS, shown


def test_earned_value_shows_the_basis_in_the_one_spelling_and_keys_keep_the_data_value():
    assert 'var BASIS_SHOWN = { "api-equivalent": "API-Equivalent" };' in JS
    assert "return Object.prototype.hasOwnProperty.call(BASIS_SHOWN, text) ? BASIS_SHOWN[text] : text;" \
        in _function("basisShown")
    assert ('title: "Project " + evText(plan.project) + ", " + titleCase(basisShown(plan.cost_basis) + " basis"),'
            in _function("evPlanModel"))
    rows = _function("evSpendRows")
    assert "return [basisShown(b)].concat(evSpend(spend[b]));" in rows
    assert 'return ["metered", "api-equivalent", "unstated"].filter(function (b) {' in rows
    # the command keeps the data's value
    assert '" --basis " + basis + " --from plan.json";' in _function("evPlanCommands")


def test_a_csv_names_its_columns_as_it_always_did():
    name = _function("columnName")
    assert "return Object.prototype.hasOwnProperty.call(CSV_NAMES, text) ? CSV_NAMES[text] : text;" in name
    assert "if (form && form.raw) {" in name and "return titleCase(text);" in name      # the page's own form
    assert "MEASURES.map(function (m) { return columnName(m[1], form); })" in _function("pivotTable")
    assert "DRILL_HEADERS.map(function (h) { return columnName(h, form); })" in _function("drillTable")
    assert '"Measure: " + columnName(measure(cfg.measure)[1], RAW_FORM),' in JS
