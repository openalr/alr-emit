"""The README never calls a dollar figure "measured".

Only token counts are measured. A dollar figure is the harness's own figure, a share
of it (an allocated share), or alr's estimate, in the costing page's words.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# A dollar noun right after "measured", "measured" used as the name of a cost figure,
# or a verb "measure" whose object (in the same clause, a few words on) is a cost.
DOLLAR_MEASURED = re.compile(
    r"\bmeasured\s+(?:cost|costs|share|shares|session\s+total|figure|dollars?)\b"
    r"|\*Measured\*"
    r"|\bmeasured\s+against\b"
    r"|\bper-turn\s+measurements\b"
    r"|\bmeasur(?:e|es|ed|ing)\s+[^.;:(),]{0,40}?\bcosts?\b"
    r"|\b(?:figures?|costs?|dollars?)\s+(?:\w+\s+){0,2}measured\b",
    re.IGNORECASE)


def _flat(text):
    return " ".join(text.split())


def test_no_dollar_figure_is_called_measured():
    readme = _flat((ROOT / "MANUAL.md").read_text(encoding="utf-8"))
    found = [m.group(0) for m in DOLLAR_MEASURED.finditer(readme)]
    assert found == []


def test_the_costing_words_are_the_costing_pages():
    readme = _flat((ROOT / "MANUAL.md").read_text(encoding="utf-8"))
    assert "*Own figure*: the figure belongs to the unit itself" in readme
    assert "*Allocated share*: split from a session's own total" in readme
    assert ("the tokens are measured, the dollars are the harness's own figure "
            "(or a share of it) or a list-price estimate") in readme


def test_an_allocated_share_is_set_against_the_turns_own_figure():
    """No measurement exists to contrast an allocation with: the allocated share is a part
    of the session's own figure, and the other kind is the turn's own figure."""
    readme = _flat((ROOT / "MANUAL.md").read_text(encoding="utf-8"))
    assert "not a measurement" not in readme
    assert ("is an allocated part of the session's own figure, not the turn's own figure"
            in readme)


def test_the_pattern_catches_each_old_wording():
    for old in ("carries its measured cost at turn end", "its measured share at turn end",
                "*Measured*: the unit's own figure", "split from a measured session total",
                "the share was measured against", "not per-turn measurements",
                "A measured share carries no",
                "# measure Claude Code's per-turn cost (loopback only)",
                "`end(cost_usd=...)` maps a figure you measured yourself"):
        assert DOLLAR_MEASURED.search(old), old
    for kept in ("the tokens are measured", "(2.1.296, measured)", "`quote` or `measured`",
                 "maps a dollar figure you supply yourself"):
        assert not DOLLAR_MEASURED.search(kept), kept
