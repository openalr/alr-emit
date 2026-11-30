"""Every fixed accessible name the dashboard script writes is one the page tests allow.

The page tests (``dashboard_page_support.unsafe_nodes``) refuse any ``aria-label``
whose value does not match ``SAFE_ATTRS["aria-label"]``; they need node to run
the page. This check needs no node: it reads ``dashboard.js`` as text and
matches every label written as a string literal, the ``tableWrap("<label>", ...)``
keyboard stops and every literal ``aria-label`` value, against that same
pattern. A label the script computes (a variable, a property such as
``t.summary.label``, or a concatenation) is not a literal: it is left to the
page tests, which see the value the script really writes.
"""

from __future__ import annotations

import re
from pathlib import Path

from dashboard_page_support import SAFE_ATTRS

SCRIPT = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.js"
# one quoted JS string: double, single, or a backtick template with no ${...} in it
_STRING = (r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'"
           r"|`(?:[^`\\$]|\\.|\$(?!\{))*`")
# where the label argument starts: the first argument of each tableWrap call, and the
# value of setAttribute("aria-label", <value>) or of an "aria-label": <value> member
_TABLE_WRAP = re.compile(r"(?<![\w$.])tableWrap\(\s*")
_ARIA = re.compile(r"""(?:setAttribute\(\s*["']aria-label["']\s*,|["']aria-label["']\s*:)\s*""")
_QUOTED = re.compile(_STRING)
# what ends the argument: tableWrap's label is followed by its second argument
_END = {"tableWrap": re.compile(r"\s*,"), "aria-label": re.compile(r"\s*(?:[,)}\n]|$)")}
# a computed argument (not one whole literal), read up to what ends it; a quoted part
# inside it (a template with ${...} included) is skipped whole
_ANY_STRING = r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`"
_COMPUTED = {
    "tableWrap": re.compile(rf"(?:{_ANY_STRING}|[^,()\"'`]|\((?:{_ANY_STRING}|[^()\"'`])*\))*(?=,)"),
    "aria-label": re.compile(rf"(?:{_ANY_STRING}|[^,)}}\n\"'`])*"),
}
_LITERAL = re.compile(rf"\s*(?P<lit>{_STRING})\s*")


def _literal(arg: str) -> str | None:
    """The string ``arg`` is, when it is one string literal and nothing more; else None."""
    m = _LITERAL.fullmatch(arg)
    if m is None:
        return None
    return re.sub(r"\\(.)", r"\1", m.group("lit")[1:-1])


def _argument(text: str, at: int, kind: str) -> str | None:
    """The label argument's source starting at ``at``: one whole string literal when it is
    one (so a comma, ")" or "}" inside the quotes is part of it), else the computed
    expression up to what ends it; None when there is no argument there."""
    quoted = _QUOTED.match(text, at)
    if quoted is not None and _END[kind].match(text, quoted.end()):
        return quoted.group(0)
    computed = _COMPUTED[kind].match(text, at)
    return None if computed is None else computed.group(0)


def _labels(text: str | None = None) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(literal labels, computed label expressions), each by where it was written."""
    if text is None:
        text = SCRIPT.read_text(encoding="utf-8")
    literal: dict[str, list[str]] = {}
    computed: dict[str, list[str]] = {}
    for kind, pattern in (("tableWrap", _TABLE_WRAP), ("aria-label", _ARIA)):
        for m in pattern.finditer(text):
            arg = _argument(text, m.end(), kind)
            if arg is None:
                continue
            line = text.count("\n", 0, m.start()) + 1
            value = _literal(arg)
            if value is None:
                computed.setdefault(arg.strip(), []).append(f"{kind} at dashboard.js:{line}")
            else:
                literal.setdefault(value, []).append(f"{kind} at dashboard.js:{line}")
    return literal, computed


def test_every_literal_label_in_the_script_is_allowed_by_the_page_tests():
    literal, _ = _labels()
    allowed = SAFE_ATTRS["aria-label"]
    refused = {label: where for label, where in literal.items()
               if re.fullmatch(allowed, label) is None}
    assert refused == {}, "labels the page tests would refuse: " + "; ".join(
        f"{label!r} ({', '.join(where)})" for label, where in sorted(refused.items()))


def test_the_check_reads_the_keyboard_stops_and_the_fixed_labels():
    # not vacuous: the two table keyboard stops and the fixed control labels are read
    literal, computed = _labels()
    for label in ("Breakdown table", "Session drill-down table",
                  "Build Details: record counts", "Build Details: inputs",
                  "Include synthetic records", "Include synthetic records in the sessions"):
        assert label in literal, label
    assert any(where.startswith("tableWrap") for where in literal["Breakdown table"])
    assert any(where.startswith("tableWrap") for where in literal["Session drill-down table"])
    # a computed label is seen, and left to the page tests
    assert "t.summary.label" in computed
    assert all(_literal(expr) is None for expr in computed)


def test_a_literal_holding_a_comma_or_a_closing_bracket_is_read_whole():
    # synthetic script text: each quoted label is one literal, whatever it holds
    text = "\n".join([
        'a.setAttribute("aria-label", "Unlisted, with a comma");',
        "b.setAttribute('aria-label', 'closes ) early');",
        'c = { "aria-label": "closes } early", role: "img" };',
        'host.appendChild(tableWrap("Rows (by day), all", model));',
        "d.setAttribute(\"aria-label\", `a backtick, plain`);",
        'e.setAttribute("aria-label", "Search, " + dim.label);',
        "f.setAttribute(\"aria-label\", `Search ${dim.label}`);",
        'g.setAttribute("aria-label", "say \\"hi\\", then go");',
    ])
    literal, computed = _labels(text)
    assert literal == {
        "Unlisted, with a comma": ["aria-label at dashboard.js:1"],
        "closes ) early": ["aria-label at dashboard.js:2"],
        "closes } early": ["aria-label at dashboard.js:3"],
        "Rows (by day), all": ["tableWrap at dashboard.js:4"],
        "a backtick, plain": ["aria-label at dashboard.js:5"],
        'say "hi", then go': ["aria-label at dashboard.js:8"],
    }
    # a concatenation and a template with ${...} are computed, not literals
    assert computed == {'"Search, " + dim.label': ["aria-label at dashboard.js:6"],
                        "`Search ${dim.label}`": ["aria-label at dashboard.js:7"]}
    # and the pin refuses such a literal when it is not allowlisted
    assert re.fullmatch(SAFE_ATTRS["aria-label"], "Unlisted, with a comma") is None
