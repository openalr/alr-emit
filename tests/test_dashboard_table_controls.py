"""The Table Controls panel and the Showing bar of the Breakdown and Sessions.

Each screen's controls and filters sit in one panel captioned "Table Controls", its two steps
lines of text (not headings); directly above the table a "Showing: ..." bar, rebuilt on every
draw, holds one chip per filter (its dimension and the values picked) or "No filters". The two
screens build the panel and the bar through the same two functions.

The first tests read the script (no node); the last run the page."""

from __future__ import annotations

import re
from pathlib import Path

from dashboard_page_support import build_site, plain_records, run_page, text_of, walk

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)


def _function(name):
    return dict(FUNCTION.findall(JS))[name]


def test_the_panel_holds_the_caption_and_the_two_steps():
    panel = _function("controlsPanel")
    assert 'el("p", "Table Controls", "settings-cap")' in panel
    # the second step is a heading (h3), marked as the one heading kept out of title case
    assert ('var narrow = el("h3", "2. Narrow it with filters (optional)", "settings-sub");\n'
            '    narrow.setAttribute("data-tc", "1");\n    filters.appendChild(narrow);') in panel
    assert 'el("p", "2. Narrow it with filters (optional)"' not in JS
    assert 'el("h3", "Filters")' not in JS


def test_both_screens_use_the_one_panel_and_the_one_bar():
    breakdown = _function("breakdownScreen")
    sessions = _function("sessionsScreen")
    assert 'controlsPanel("1. Choose what the table shows")' in breakdown
    assert 'controlsPanel("1. Choose the period")' in sessions
    assert "showingBar(" in breakdown and "showingBar(" in sessions
    assert JS.count('"Table Controls"') == 1
    assert JS.count('"No filters", "chip"') == 1


def test_the_bar_says_no_filters_or_one_chip_per_filter():
    bar = _function("showingBar")
    assert '"Showing: " + lead' in bar
    assert 'el("span", "No filters", "chip")' in bar
    assert 'dim.label + ": "' in bar


def _by_class(tree, name):
    return [n for n in walk(tree) if n.get("class") == name]


def test_the_page_draws_the_panels_and_the_bars(tmp_path):
    site = build_site(tmp_path, plain_records())
    page = run_page(site)
    tree = page["tree"]
    caps = [text_of(n) for n in _by_class(tree, "settings-cap")]
    assert caps == ["Table Controls", "Table Controls"]
    steps = [text_of(n) for n in _by_class(tree, "settings-sub")]
    assert steps == ["1. Choose what the table shows", "2. Narrow it with filters (optional)",
                     "1. Choose the period", "2. Narrow it with filters (optional)"]
    assert [(n["tag"], n["attrs"].get("data-tc")) for n in _by_class(tree, "settings-sub")] == \
        [("p", None), ("h3", "1"), ("p", None), ("h3", "1")]
    bars = _by_class(tree, "showing")
    assert len(bars) == 2
    for bar in bars:
        assert text_of(bar).startswith("Showing: ")
        assert [text_of(c) for c in _by_class(bar, "chip")] == ["No filters"]


def test_a_filter_becomes_a_chip_on_the_next_draw(tmp_path):
    site = build_site(tmp_path, plain_records())
    page = run_page(site, actions=[{"ctl": "filter-toggle:model", "click": True},
                                   {"ctlPrefix": "filter-opt:model:", "nth": 0, "click": True},
                                   {"ctl": "sessions-filter-toggle:model", "click": True},
                                   {"ctlPrefix": "sessions-filter-opt:model:", "nth": 0, "click": True}])
    bars = _by_class(page["tree"], "showing")
    assert len(bars) == 2
    for bar in bars:
        chips = [text_of(c) for c in _by_class(bar, "chip")]
        assert len(chips) == 1 and chips[0].startswith("Model: "), chips
