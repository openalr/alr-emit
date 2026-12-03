"""The tag grammar's <PREFIX> rule is stated in plain words, and the examples are synthetic.

The rule is documented in the README and in the ``alr_emit.tagmodel`` docstring;
both must say what the pattern accepts. The example effort ids are the grammar's
own synthetic ones (prefix ACME, numbers from 1201), not ids that read as real.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from alr_emit import tagmodel

ROOT = Path(__file__).resolve().parent.parent
RULE = ("2 to 16 characters long: an upper-case letter first, then upper-case letters "
        "or digits only")
# the numbers an example id may use: 0001 (the spec's examples) and 1201-1204
EXAMPLE_NUMBERS = {"0001", "1201", "1202", "1203", "1204"}


@pytest.mark.parametrize("name", ["README", "tagmodel"])
def test_the_prefix_rule_is_stated_in_plain_words(name):
    text = (ROOT / "MANUAL.md").read_text(encoding="utf-8") if name == "README" else tagmodel.__doc__
    assert RULE in re.sub(r"\s+", " ", text)


def test_the_stated_rule_is_the_pattern():
    tail = "-26-C-" + "1202"          # a synthetic id; only the prefix varies below
    ok = ["AB", "A" + "B" * 15, "A" + "1", "ACME"]
    bad = ["A", "A" + "B" * 16, "1A", "Ab", "A_B", "A-B", ""]
    pattern = tagmodel._EFFORT
    assert [p for p in ok if not pattern.fullmatch("effort:" + p + tail)] == []
    assert [p for p in bad if pattern.fullmatch("effort:" + p + tail)] == []


def test_every_example_id_in_the_readme_tests_and_package_uses_an_example_number():
    pattern = re.compile(r"-26-[A-Z]-(\d{4})\b")
    hits = []
    for base in (ROOT / "MANUAL.md", ROOT / "alr_emit", ROOT / "tests"):
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            hits += [f"{path.relative_to(ROOT)}: {m.group(0)}" for m in pattern.finditer(text)
                     if m.group(1) not in EXAMPLE_NUMBERS]
    assert hits == []


def test_the_new_synthetic_examples_are_in_use():
    text = (ROOT / "tests" / "test_tag_model.py").read_text(encoding="utf-8")
    for serial in ("ACME-26-C-1202", "ACME-26-C-1203", "ACME-26-H-1204"):
        assert serial in text
    assert "ACME-26-C-1201" in (ROOT / "MANUAL.md").read_text(encoding="utf-8")


def test_the_readme_says_which_reserved_keys_tag_checks_governs_in_alr_tag():
    """The /alr-tag section names every key this release checks and every refusal code."""
    text = re.sub(r"\s+", " ", (ROOT / "MANUAL.md").read_text(encoding="utf-8"))
    assert "Four reserved keys have their values checked" in text
    assert "Two reserved keys have their values checked" not in text
    for code in ("task_not_in_plan", "work_type_unlisted", "client_unlisted",
                 "cost_center_unlisted", "client_list_problem", "cost_center_list_problem"):
        assert f"`{code}`" in text, code
    assert "`tag_checks`, `work_types`, `clients`, and `cost_centers` are set by the provisioned" in text
