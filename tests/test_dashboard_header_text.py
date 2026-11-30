"""The header's text, read without node: the title, then only Projects, Input and Generated At,
in that order and in Title Case; every other fact about the build is in Build Details, once.
The page runs of the same header are in test_dashboard_header_inputs.py (node).
"""

from __future__ import annotations

import re
from pathlib import Path

from alr_emit.dashboard import builder as builder_mod

STATIC = Path(builder_mod.__file__).parent / "static"


def _function(name: str) -> str:
    source = (STATIC / "dashboard.js").read_text(encoding="utf-8")
    start = source.index(f"function {name}(")
    return source[start:source.index("\n  }\n", start)]


def test_the_header_names_projects_input_and_generated_at_and_nothing_else():
    body = _function("header")
    labels = re.findall(r'pair\("([^"]+)"', body)
    assert labels == ["Projects", "Input", "Input", "Generated At"]   # an input that is not an object, then one that is
    assert 'pair("Projects", plainList(plainObject(doc.reserved_dicts).project));' in body
    assert 'pair("Input", plainValue(input.path));' in body
    for gone in ("Data version", "Engine version", "Time zone", "Price book", "Rows", "sha256", "bytes"):
        assert gone not in body, gone


def test_every_header_and_build_details_label_is_in_title_case():
    labels = re.findall(r'pair\("([^"]+)"', _function("header"))
    labels += re.findall(r'^\s+\["([^"]+)", ', _function("buildDetailsModel"), flags=re.MULTILINE)
    labels += re.findall(r'el\("h3", "([^"]+)"\)', _function("buildDetails"))
    assert len(labels) >= 20 and "Generated At" in labels and "Price Book As Of" in labels
    for label in labels:
        for word in label.split():
            assert word[0].isupper() or not word[0].isalpha(), (label, word)


def test_the_title_reads_the_long_form_wide_and_dashboard_under_40rem():
    body = _function("header")
    assert 'el("span", "Agent Labor Record - ", "title-prefix")' in body
    assert 'document.createTextNode("Dashboard")' in body
    css = (STATIC / "dashboard.css").read_text(encoding="utf-8")
    assert "@media (max-width: 40rem) {\n  .title-prefix { display: none; }\n}" in css
