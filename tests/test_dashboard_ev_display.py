"""The Earned value screen's display rules, read from the page's source (no node needed).

The page tests (test_dashboard_ev_screen.py) run the page on node and check what it
shows; these read dashboard.js as text, so the rules hold where node is missing too.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text("utf-8")


def _function(name: str) -> str:
    match = re.search(rf"(?ms)^  function {name}\((.*?)^  \}}", JS)
    assert match, f"dashboard.js has no {name}()"
    return match.group(1)


# ------------------------------------------------------------------ zero divisors

# Each ratio the screen shows, and the reason its divisor can be zero.
RATIOS = {"plan.cpi": "evCpiWhy(plan.ac)", "plan.spi": "EV_NOTHING_PLANNED",
          "first.cpi": "evCpiWhy(plan.ac)",
          "worth.leverage": "EV_NO_SPEND"}


def test_every_ratio_is_shown_as_n_a_with_its_reason_when_undefined():
    body = _function("evRatio")
    assert 'value === EV_UNDEFINED ? "n/a (" + why + ")"' in body
    assert 'var EV_UNDEFINED = "undefined";' in JS
    assert 'var EV_NO_SPEND = "no spend yet";' in JS
    assert 'var EV_SPEND_NOT_KNOWN = "spend not known";' in JS
    assert 'var EV_NOTHING_PLANNED = "nothing planned yet";' in JS
    for field, why in RATIOS.items():
        assert f"evRatio({field}, {why})" in JS, field
        assert f"evText({field})" not in JS, field
    assert "evRatio(plan.cpi, EV_NO_SPEND)" not in JS
    assert "evRatio(first.cpi, EV_NO_SPEND)" not in JS


def test_cpi_over_an_ac_of_0_that_is_only_a_lower_bound_says_the_spend_is_not_known():
    """CPI's reason follows the plan's AC: spend not known while the AC is a lower bound
    (a null or partial cost), no spend yet while every cost is known."""
    body = _function("evCpiWhy")
    assert body.startswith("ac) {\n"), body
    assert ("return plainObject(ac).lower_bound === true ? EV_SPEND_NOT_KNOWN : EV_NO_SPEND;"
            in body), body


# ------------------------------------------------------------------ two places

# Each money figure the screen shows outside a spend (a spend's cost goes through evSpend).
MONEY = ("plan.bac", "plan.ev", "plan.pv", "t.budget_usd", "t.pv", "x.budget_v1",
         "x.budget_in_force", "first.bac", "first.ev", "w.baseline_usd", "worth.baseline_usd")


def test_every_figure_goes_through_the_two_place_display():
    assert "var EV_PLACES = 2;" in JS
    for field in MONEY:
        assert f"evPlaces({field})" in JS, field
        assert f"evText({field})" not in JS, field
    assert "return [evPlaces(s.cost_usd)," in _function("evSpend")
    assert ": evPlaces(value);" in _function("evRatio")


def test_the_two_place_display_rounds_on_the_digits_never_through_a_float():
    body = _function("evPlaces")
    for banned in ("Number(", "parseFloat", "parseInt", "toFixed", "Math.", "+value", "* 1"):
        assert banned not in body, banned
    # half-even: a 5 with nothing after it rounds up only after an odd digit
    assert '"13579".indexOf(digits[digits.length - 1]) !== -1' in body
    assert 'first > "5" || (first === "5" && (/[1-9]/.test(rest.slice(1)) || odd))' in body


# ------------------------------------------------------------------ as-of and generated-at

def test_the_as_of_and_the_generated_at_say_their_zone():
    assert ('var INSTANT = /^(\\d{4}-\\d{2}-\\d{2})T(\\d{2}:\\d{2}:\\d{2})(?:\\.\\d+)?'
            '(Z|[+-]\\d{2}:\\d{2})$/;') in JS
    body = _function("zonedInstant")
    assert 'm[1] + " " + m[2] + " " + (m[3] === "Z" || m[3] === "+00:00" ? "UTC" : "UTC" + m[3])' \
        in body
    # the Earned value screen's as-of, and Generated at in the header (said once on the page)
    assert "var asOf = evText(zonedInstant(ev.as_of));" in JS
    assert 'pair("Generated At", zonedInstant(h.generated_at));' in JS
    assert JS.count("zonedInstant(h.generated_at)") == 1
    assert "h.generated_at)" not in JS.replace("zonedInstant(h.generated_at)", "")


# ------------------------------------------------------------------ small things

def test_a_stated_zero_baseline_reads_as_words():
    """A task's leverage over a stated-zero baseline is "no_human_effort" in the data and
    words on the page; any other leverage is a ratio (n/a with its reason when undefined)."""
    assert 'var EV_NO_HUMAN_EFFORT = "no_human_effort";' in JS
    assert ('return value === EV_NO_HUMAN_EFFORT ? "n/a (no human effort stated)" : '
            "evRatio(value, EV_NO_SPEND);") in _function("evLeverage")
    assert "evLeverage(w.leverage)" in JS and "evRatio(w.leverage" not in JS
    assert "evText(w.leverage)" not in JS


def test_an_empty_budget_moved_table_says_so():
    assert "var EV_NOTHING_MOVED = \"No task's budget moved since version 1.\";" in JS
    model = _function("evPlanModel")
    caption = model.index('caption: "Tasks Whose Budget Moved Since Version 1"')
    assert model.index('note: moved.length ? "" : EV_NOTHING_MOVED })', caption) > caption
    assert "notesBelow(host, [part.note ? el(\"p\", part.note, \"note\") : null," in _function("evPart")


def test_the_notes_never_say_the_bare_word():
    notes = re.search(r"(?ms)^  var EV_NOTES = \[\n(.*?)^  \];", JS).group(1)
    assert "'undefined'" not in notes and "'n/a' means it can't be \" +\n      \"worked out yet" in notes
