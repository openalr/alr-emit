"""RELEASE-0.2.0.md is the released notes: no draft wording, the privacy line, the exit table."""

from __future__ import annotations

import re
from pathlib import Path

from alr_emit import send_plan

NOTES = Path(__file__).resolve().parent.parent / "RELEASE-0.2.0.md"

PRIVACY_LINE = "`alr send` connects only to the destination you configure, and only when you run it."

# The exit codes as the send bullet words them, each paired with its send_plan constant.
EXIT_WORDS = {
    "EXIT_DONE": "sent or nothing new",
    "EXIT_REFUSED": "refused here",
    "EXIT_USAGE": "usage",
    "EXIT_AUTH": "the token was refused",
    "EXIT_PROTOCOL": "a reply that breaks the protocol",
    "EXIT_SERVICE": "the service refused a batch",
    "EXIT_GAVE_UP": "gave up after the retries, or a certificate that does not verify",
}


def _text() -> str:
    return NOTES.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_notes_are_the_released_notes():
    text = _text()
    assert "Unreleased" not in text
    assert "not yet released" not in text
    assert re.search(r"released \d{4}-\d{2}-\d{2}", text)


def test_the_privacy_line_stands_on_its_own_line():
    assert PRIVACY_LINE in _text().splitlines()


def test_the_exit_table_matches_send_plan():
    flat = _flat(_text())
    m = re.search(r"Exit status: (.*?)\. `--dry-run`", flat)
    assert m, "the send bullet has no exit table"
    entries = {}
    for part in m.group(1).split("; "):
        code, _, words = part.partition(" ")
        entries[int(code)] = words
    expected = {getattr(send_plan, name): words for name, words in EXIT_WORDS.items()}
    assert entries == expected


def test_the_notes_have_a_known_limits_section():
    assert re.search(r"^## Known limits$", _text(), re.M)
