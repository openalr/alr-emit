"""The page's plain wording, read from its source (no node needed).

The page tests run the page on node and check what it shows; these read dashboard.js as text,
so each wording holds (and its loss is caught) where node is missing too.
"""

from __future__ import annotations

import re
from pathlib import Path

from dashboard_page_support import PAGE_IDS

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text("utf-8")


def _function(name: str) -> str:
    match = re.search(rf"(?ms)^  function {name}\((.*?)^  \}}", JS)
    assert match, f"dashboard.js has no {name}()"
    return match.group(1)


# ------------------------------------------------------------------ Worth it: reply grades

def test_worth_it_counts_replies_graded_and_says_grading_is_optional():
    worth = _function("worthItPanel")
    assert ('count(o.graded.records) + " of " + count(o.graded.of) + " replies graded (grading is optional)"'
            in worth)
    assert '"Graded: "' not in JS


def test_worth_it_says_what_a_reply_grade_is():
    assert ('var REPLY_GRADES_NOTE = "Grades run from 1 to 5 and are given by a person, one reply at a time; " +\n'
            '    "most replies are never graded, and that is normal.";') in JS
    assert 'section.appendChild(el("p", REPLY_GRADES_NOTE, "note"));' in _function("worthItPanel")
    assert JS.count("REPLY_GRADES_NOTE") == 2


def test_worth_it_links_task_acceptance_grades_to_earned_value_by_a_fixed_id():
    worth = _function("worthItPanel")
    line = 'anchor("Task acceptance grades: see Earned Value", "earned-value")'
    assert worth.count(line) == 1 and JS.count(line) == 1
    assert "earned-value" in PAGE_IDS
    # the target is the Earned value group heading, a literal id
    assert 'var EV_ID = "earned-value";' in JS
    assert 'sectionHeading("Earned Value", EV_ID, true)' in JS
    # nothing new is computed for the period: the panel reads only the Overview's graded count
    assert re.findall(r"\bo\.(\w+)", worth) == ["graded", "graded"]


# ------------------------------------------------------------------ the period line and the Overview group

PERIOD_LINE = "This period applies to Cost, For What, Worth It, Headline Figures, Cost Per Day and Trust"
OVERVIEW_IDS = ["cost", "for-what", "worth-it", "headline-figures", "cost-per-day", "trust"]


def test_one_line_under_the_period_dropdown_names_the_sections_it_applies_to():
    assert f'var PERIOD_APPLIES_NOTE = "{PERIOD_LINE}";' in JS
    screen = _function("overviewScreen")
    # straight after the period controls, before the line that says which days are shown
    assert ('}, header.tz, latestDay(table), function () { show(); });\n'
            '    root.appendChild(el("p", PERIOD_APPLIES_NOTE, "note"));\n') in screen
    assert JS.count("PERIOD_APPLIES_NOTE") == 2


def test_the_sections_the_line_names_are_the_overview_groups_on_the_page_and_in_the_contents():
    assert f"var OVERVIEW_SECTIONS = {json_list(OVERVIEW_IDS)};" in JS
    group = re.search(r'\["overview", "Overview", \[(.*?)\]\],\n', JS, re.DOTALL)
    assert group is not None
    contents = re.findall(r'\["([a-z-]+)", "([^"]+)"\]', group.group(1))
    assert [c[0] for c in contents] == OVERVIEW_IDS
    named = PERIOD_LINE.removeprefix("This period applies to ").replace(" and ", ", ").split(", ")
    assert [n.lower() for n in named] == [c[1].lower() for c in contents]
    # every one of them is drawn inside the Overview's own section, under its period line
    results = _function("overviewResults")
    drawn = re.findall(r"(?:panels|host)\.appendChild\((\w+)\(", results)
    assert drawn == ["costPanel", "forWhatPanel", "worthItPanel", "headlineFigures", "trendSection", "trustStrip"]
    assert "overviewResults(host, last, header);" in _function("overviewScreen")


def json_list(items):
    return "[" + ", ".join(f'"{i}"' for i in items) + "]"


# ------------------------------------------------------------------ Cost: the four kinds, as bullets

COST_KINDS = [
    "Metered is what a pay-as-you-go API key was charged.",
    "API-Equivalent is what subscription use would have cost at API list prices; nobody was billed it.",
    "Unstated Basis is a cost whose record did not say which.",
    "Estimate is OpenALR's own figure from the price book, for records with no cost.",
    "The four are never added together.",
]


def test_cost_names_each_kind_on_its_own_bullet_then_never_added_and_n_a():
    block = re.search(r"(?ms)^  var COST_KINDS = \[\n(.*?)\n  \];", JS)
    assert block is not None
    assert re.findall(r'^    "(.*)",?$', block.group(1), re.MULTILINE) == COST_KINDS
    cost = _function("costPanel")
    assert ('    var kinds = COST_KINDS.concat([NO_FIGURE_NOTE]).map(function (line) { return el("p", line, "note"); });\n'
            '    notesBelow(section, kinds.concat([\n') in cost
    assert JS.count("COST_KINDS") == 2


def test_the_header_note_moved_into_cost():
    header = _function("header")
    assert "never added" not in header and '"note"' not in header
    assert "separate figures and are never added" not in JS


# ------------------------------------------------------------------ Trust, stated positively

def test_trust_says_what_holds():
    strip = _function("trustStrip")
    for words in ('"Records with a complete cost: " + count(complete) + " of " + count(r.records) + " (" + '
                  'share(complete, r.records) + ")"',
                  '"Records tagged with a project: " + count(tagged) + " of " + count(r.records) + " (" + '
                  'share(tagged, r.records) + ")"',
                  '"Metered cost tagged with a project: " + taggedSpendShare(r.untagged_spend.metered)',
                  '"API-Equivalent value tagged with a project: " + taggedSpendShare(r.untagged_spend.api_equivalent)',
                  'r.problems === 0 ? "Records file: every line read"',
                  'item(document.createTextNode("Usage gaps: this version does not check for them yet"));'):
        assert words in strip, words
    assert "var complete = r.records - r.incomplete_records;" in strip
    assert "var tagged = r.records - r.untagged_records;" in strip
    for old in ("Partial-cost share", "Untagged share of", '"Problems: "', '"Gaps: '):
        assert old not in strip, old
    share = _function("taggedSpendShare")
    assert 'return usd(taggedMoney) + " of " + usd(s.of_money) + " (" + (100 * (s.of - part) / s.of).toFixed(1) + "%)";' \
        in share
    assert "BigInt(s.of_money.nano) - partNano" in share
    assert JS.count("taggedSpendShare(") == 3          # defined once, called by the two Trust lines only


def test_the_untagged_and_ungraded_share_figure_is_unchanged():
    """Quality's ungraded share reads spendShare: a wording change must not move its figure."""
    share = _function("spendShare")
    assert ('return (100 * part / s.of).toFixed(1) + "% (" + usd(partMoney) + " of " + usd(s.of_money) + ")";'
            in share)
    assert "var partMoney = s.untagged === null ? ZERO_MONEY : s.untagged_money;" in share
    assert "return spendShare({" in _function("qualityShare")


# ------------------------------------------------------------------ the plain-language pass

NEW_WORDS = (
    '"Showing all records. Days follow the " + String(header.tz) + " time zone."',
    '"A record whose cost is unknown still counts in Records Booked."',
    '"Records with a project tag: " + count(o.trust.records - o.trust.untagged_records) + " of " +',
    "var PROJECT_SHARES_NOTE = \"When turns in one session were tagged for different projects, each turn's share",
    '"See Earned Value for each plan\'s worth-it figures"',
    '"Nothing to chart: no record in this period has this kind of cost."',
    '"Only days with activity are shown. Each kind of cost has its own chart."',
    '"Pick values to keep only matching records. Several values in one filter keep records matching any of " +',
    '"Cost columns are never added together (see Cost). Reasoning tokens are already inside output tokens. " +',
    'var PROJECT_NOTE = "Projects are shown by the code in their project tag. " +',
    '" sessions, " + count(list.records) + " records. Pick a " +',
    '"A figure marked (incomplete) is a minimum: part of its cost is missing. The drill-down shows every " +',
    '"Choose a session in the Sessions table above to see its turns here."',
    '"Each plan covers one project and one kind of cost."',
    '"CPI (cost performance) is earned value \\u00f7 actual cost: above 1 means under budget. SPI (schedule " +',
    '"When some costs are unknown or partial, actual cost (AC) is a minimum, and CPI is then a maximum."',
    '"Task status: accepted (delivered and signed off), in progress (has spend, not yet accepted), planned " +',
    "var EV_ALLOCATED_NOTE = \"Part of the actual cost was split across a session's turns",
    '"This is one snapshot. To see a trend, build the dashboard on several dates."',
    '"The human baseline is what the work would have cost done by people. It is shown for " +',
    '"Biggest money at stake first. A figure marked (incomplete) is a minimum."',
    '"Every line of the records file was read."',
    '"Metering gaps: not available yet; this version can\'t tell whether any usage went unrecorded."',
    '"Ungraded share: the part of each kind of cost spent on replies nobody graded."',
    '"Cost columns are never added together. A project\'s cost follows each turn\'s project tag; agents and models " +',
    'var BUILD_RULE ="OpenALR keeps three kinds of cost apart: Metered (what an API key was charged), API-Equivalent " +',
)
OLD_WORDS = ("Every record in the input", "Each basis is its own figure", '"No project: "', "Days are cut in the",
             "the Earned value screen\"", "No figure for this basis", "Days with at least one record",
             "A filter keeps the records", "separate columns and are never added. \" +\n      \"The estimate",
             "Projects are the value of each", "session group(s)", "No session is chosen",
             "Each plan is one project in one cost basis", "Money is in US dollars", "AC is a lower bound when",
             "Task status: accepted, withdrawn", "AC includes price-weighted", "This build holds one as-of point",
             "The baseline is a value in its own right", "Ordered by spend at stake",
             '" problem line(s) from loading.", problems.length ? "bad" : "note"',
             "does not carry session events, so no gap is shown",
             "A record with no grade counts as ungraded", "three separate figures",
             "Includes allocated turn shares")


def test_every_rewritten_note_reads_in_its_new_words_and_the_old_ones_are_gone():
    for words in NEW_WORDS:
        assert JS.count(words) >= 1, words
    for words in OLD_WORDS:
        assert words not in JS, words


def test_the_first_quality_note_is_the_plain_wording_without_a_ranking_word():
    notes = re.search(r"(?ms)^  var QUALITY_NOTES = \[\n(.*?)^  \];", JS).group(1)
    assert notes.startswith(
        '    "Grades run from 1 to 5 and are given by a person, one reply at a time; most replies are never graded, " +\n'
        '      "and that is normal. Groups are listed by cost, not by grade.",\n')
    assert "Each record carries the latest grade" not in JS
    assert not re.search(r"\brank", notes)


def test_the_not_exact_line_is_said_only_when_there_is_one():
    health = _function("healthSection")
    assert '    notExact ? el("p", count(notExact) + " record(s) with a cost that " + NOT_EXACT +' in health
    assert 'app.appendChild(problems.length ? el("p", count(problems.length) + " problem line(s) from loading.", "bad")' \
        in health
