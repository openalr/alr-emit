"""The journal CSV's formula guard uses the dashboard's rule, with "|" too:
leading white space (JavaScript's \\s) before = + - @ |, the full-width
forms of = + - @, and a leading tab, carriage return or line feed."""

from __future__ import annotations

import pytest

from alr_emit.viewer import journal

# characters past ASCII, built from their code points (no raw invisible character)
NBSP, EM_SPACE, IDEO_SPACE, BOM = chr(0x00A0), chr(0x2003), chr(0x3000), chr(0xFEFF)
FW_EQ, FW_PLUS, FW_MINUS, FW_AT = chr(0xFF1D), chr(0xFF0B), chr(0xFF0D), chr(0xFF20)

GUARDED = [
    "=SUM(B2)", "+1", "-1", "@cmd", "|cmd", "\tx", "\rx", "\nx",
    " =SUM(B2)", "  +1", NBSP + "-1", IDEO_SPACE + "@x", BOM + "=1", EM_SPACE + "|x",
    "\v=1", "\f+1",
    FW_EQ + "SUM(B2)", FW_PLUS + "1", FW_MINUS + "1", FW_AT + "x", " " + FW_EQ + "1",
]
PLAIN = ["acct-5000", "Expenses: AI", "a=b", "x | y", "", " plain", NBSP + "text", "1-2"]


@pytest.mark.parametrize("text", GUARDED)
def test_a_formula_start_is_quoted(text):
    assert journal._safe(text) == "'" + text


@pytest.mark.parametrize("text", PLAIN)
def test_plain_text_is_left_alone(text):
    assert journal._safe(text) == text
