"""The dashboard's CSV export neutralizes a cell that starts with ``|``, as the journal
export does. Read from the page's source, so it runs where node is not; the page's own
csvField is run under node in test_dashboard_pivot_csv.py."""

from __future__ import annotations

import re
from pathlib import Path

from alr_emit.viewer import journal

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.js"


def _page_start_chars() -> set[str]:
    source = STATIC.read_text(encoding="utf-8")
    [rule] = re.findall(r"var FORMULA_START = /\^\(\?:\[\\t\\r\\n\]\|\\s\*\[([^\]]*)\]\)/;", source)
    chars = re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), rule)
    return set(chars.replace("\\-", "-"))


def test_the_page_neutralizes_a_cell_that_starts_with_a_pipe():
    assert "|" in _page_start_chars()


def test_the_page_and_the_journal_export_start_on_the_same_characters():
    journal_chars = set(re.findall(r"\[([^\]]*)\]\)$", journal.FORMULA_START.pattern)[0]
                        .replace("\\-", "-"))
    assert _page_start_chars() == journal_chars
    assert {"=", "+", "-", "@", "|"} <= journal_chars
    for text in ("|x", " |x", chr(0x3000) + "|x"):
        assert journal.FORMULA_START.match(text), repr(text)


def test_the_journal_exports_rule_names_the_paragraph_it_follows():
    readme = " ".join((Path(__file__).resolve().parents[1] / "README.md")
                      .read_text(encoding="utf-8").split())
    rule = readme.split("Text cells get a leading `'` in both profiles", 1)[1].split(" ### ", 1)[0]
    assert ('"Formula neutralization" paragraph under "The dashboard\'s breakdown and its '
            'CSV export" says which characters count as white space') in rule
    assert "as defined there" not in rule
    section = readme.split("## The dashboard's breakdown and its CSV export", 1)[1]
    assert "**Formula neutralization.**" in section.split(" ## ", 1)[0]
    assert "White space here is" in section.split(" ## ", 1)[0]
