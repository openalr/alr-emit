"""The README's dashboard passage agrees with the page: the named price book in Build Details,
the number forms, n/a, the CSV's own forms, the synthetic switch and the saved-view address."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "MANUAL.md").read_text(encoding="utf-8")


def _section() -> str:
    text = README[README.index("## The dashboard's breakdown and its CSV export"):]
    return " ".join(text[:text.index("\n## ", 5)].split())


def _limits() -> str:
    return " ".join(README.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0].split())


def test_the_passage_names_the_price_book_in_build_details():
    flat = _section()
    for needle in ("**Build Details** section (closed until you open it)", "format, as-of date",
                   "model count, sha256, and signing key", "as `alr prices show` names it",
                   "never the key itself", "\"Estimate priced from\"", "a list price and not a bill",
                   "leaves out an organization key's name"):
        assert needle in flat, needle


def test_the_passage_says_the_header_holds_three_facts_and_build_details_the_rest():
    flat = _section()
    assert ("The header shows three facts: the project tags the records use, each input's path, and when "
            "the page was generated. Below it come the **contents**") in flat
    assert ("The Overview's Cost names the four kinds of cost, one bullet each "
            "(Metered, API-Equivalent, Unstated Basis, and Estimate), and says they are never added together. "
            "Under the Overview's period dropdown one line says the period applies to Cost, For What, Worth It, "
            "Headline Figures, Cost Per Day, and Trust, the six sections of the Overview group.") in flat
    assert "A note may follow them" not in flat
    assert "The header shows only" not in flat
    assert "holds everything else about the build, once" in flat and "each input with its sha256 and size" in flat
    assert "the versions, the time zone, the price book's label and each input" not in flat


def test_the_passage_states_the_number_forms_and_n_a():
    flat = _section()
    for needle in ("Totals and headline figures are in dollars to the cent (`$1.29`)",
                   "keeps four decimals (`$1.2887`)", "thousands grouped (`1,322,992`)",
                   "the page writes `n/a`", "which is not `$0.00`", "The Cost panel says so once",
                   "counts as plain digits (`1322992`)", "`no figure` where there is none"):
        assert needle in flat, needle
    assert "A table shows four decimals" not in flat
    assert "The CSV is the table you see" not in flat


def test_the_passage_says_what_the_controls_and_the_address_do():
    flat = _section()
    assert "measure, period and synthetic records" not in flat
    assert "A switch to include synthetic records is shown only when the loaded records hold some." in flat
    assert "A fragment that does not decode is ignored" not in flat
    assert "An address that starts `#v1` but cannot be read is ignored" in flat
    assert "any other address (an in-page link such as `#health`) is left alone" in flat


def test_the_passage_names_both_tables_drawn_in_two_rows():
    flat = _section()
    assert ("With no column dimension the Breakdown shows its primary columns (the group, Records, Metered, "
            "Estimate, Turns, Grade Mean); a +/- button on each row opens a second row with the other figures, "
            "and \"Expand all\" opens every one. The CSV still holds every column.") in flat
    assert ("The Session Drill-Down does the same with its primary columns (Row, Turn Index, Outcome, Tags, "
            "Metered, Estimate), and its CSV also holds every column.") in flat


def test_the_passage_names_quality_and_the_phone_width_tables_drawn_in_two_rows():
    flat = _section()
    assert ("Quality draws each dimension's two tables in two rows too, at every width: its summary keeps "
            "the group, Records, Graded Records, and Metered (USD) in the row, and its cost-by-grade table "
            "the group, Grade, Records, and Metered (USD). The summary's second row holds Ungraded Records, "
            "Metered Ungraded Share, API-Equivalent (USD), API-Equivalent Ungraded Share, Unstated Basis "
            "(USD), and Unstated Ungraded Share; the cost-by-grade table's holds API-Equivalent (USD) and "
            "Unstated Basis (USD).") in flat
    assert ("At phone width (40rem or narrower) three more tables are drawn in two rows, and a wider "
            "screen keeps them whole: Sessions (Session, Records, and Metered (USD) stay in the row)") in flat
    assert ("Tasks table (Task, Status, Budget (USD), and AC (USD)) and Worth It table (Task, Baseline "
            "Value (USD), AC (USD), and Leverage (Baseline / AC)).") in flat


def test_the_passage_names_every_figure_in_the_quality_summarys_second_row():
    """Every summary header the page keeps out of the row (QUALITY_SUMMARY_PRIMARY) is named
    as a second-row figure, Ungraded Records included."""
    import re
    js = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text(encoding="utf-8")
    block = re.search(r'": summary",\s*headers: \[dim\.label, (.*?)\],', js, re.S).group(1)
    headers = ["(group)"] + re.findall(r'"([^"]+)"', block)
    primary = [int(n) for n in re.search(r"QUALITY_SUMMARY_PRIMARY = \[([\d, ]+)\]", js).group(1).split(",")]
    second = [h for i, h in enumerate(headers) if i not in primary]
    assert "Ungraded Records" in second
    flat = _section()
    start = flat.index("The summary's second row holds ")
    sentence = flat[start:flat.index(";", start)]
    missing = [h for h in second if h not in sentence]
    assert missing == []


def test_the_passage_spells_api_equivalent_as_the_page_does_and_the_csv_keeps_its_name():
    flat = _section()
    assert "Metered, API-Equivalent, and unstated-basis cost" in flat
    assert 'The page spells the basis one way, "API-Equivalent", in its headings, tables, notes, and Build Details.' in flat
    assert "Its column names keep the data's spelling (`API-equivalent (USD)`" in flat
    assert "always had" not in flat
    assert "API-equivalent and" not in flat


def test_the_passage_names_the_glossary_and_the_ways_back():
    flat = _section()
    for needle in ("The Overview's Worth It panel links down to the Earned Value screen",
                   '("Back to Worth It", with an up arrow, under its heading)',
                   '("2 of 15 replies graded (grading is optional)")',
                   'its line "Task acceptance grades: see Earned Value" links to the Earned Value screen',
                   "Under each plan's Figures table, \"What these mean\" links to the **Glossary**",
                   "which is part of the page, so it works offline",
                   "(BAC, PV, EV, AC, CPI, and SPI) with its formula",
                   "When a plan in force draws its Figures table, the Glossary links back to the first "
                   'such table ("Back to Earned Value Figures"); with no plan in force there is no such link.',
                   "following one leaves the Breakdown as it is"):
        assert needle in flat, needle


def test_the_passage_says_what_the_complete_cost_line_counts_beyond_its_row():
    flat = _section()
    assert ('the complete-cost line to "Incomplete cost", the three project-tag lines to "Untagged spend (no '
            'project)"') in flat
    assert ("The complete-cost line leaves out more than the \"Partial cost\" row counts: a record is left "
            "out when its cost is partial, unknown, estimated for a parent the input does not price, or "
            "unpriced (a record of more than one kind once).") in flat
    assert ("\"Incomplete cost\", first in Data Health, counts every kind the line leaves out, in the chosen "
            "period and in all records, with the period's per-kind counts under it.") in flat
    # the old words, no longer true, are gone
    assert 'the complete-cost line to "Partial cost"' not in flat
    assert "no Data Health row counts the other two kinds" not in flat
    assert "can show fewer records than the line leaves out" not in flat


def test_the_passage_spells_the_page_headings_as_the_page_does():
    """Where the passage names a page heading it uses the page's title case (Earned Value, Worth
    It, For What, Data Health, Session Drill-Down, Headline Figures)."""
    flat = _section()
    for old in ("Earned value screen", "Worth it panel", "Worth it counts", "For what and",
                "Data health", "Session drill-down", "Headline figures'", "Sessions, Earned value"):
        assert old not in flat, old
    assert "numbered (Overview, Breakdown, Sessions, Earned Value, and Reference)" in flat
    assert "the Glossary, the totals, the counts, Data Health, and Quality" in flat


def test_the_passage_says_when_the_earned_value_screen_links_back_to_worth_it():
    flat = _section()
    assert ('("Back to Worth It", with an up arrow, under its heading) while the Overview draws Worth It; '
            "while the Overview's period is refused (the page says why under the period dropdown), "
            "Worth It is not drawn and the link is hidden.") in flat


def test_the_known_limit_on_thousands_names_counts_and_money():
    limits = _limits()
    assert "The dashboard groups no thousands" not in limits
    assert "The dashboard groups thousands in counts (1,322,992) but not in money (1200.00)" in limits
