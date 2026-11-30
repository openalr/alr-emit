"""The README's summary section names every ``alr summary --by`` and says how the reserved keys
split a session by its turns' shares."""

from __future__ import annotations

import re
from pathlib import Path

from alr_emit.viewer.summary import DIMENSIONS, RESERVED_DIMENSIONS

README = Path(__file__).resolve().parents[1] / "README.md"


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index("## Viewing records: `alr`")
    return text[start:text.index("\n## ", start + 1)]


def test_every_dimension_is_named_in_the_summary_section():
    section = _section()
    named = set(re.findall(r"--by ([a-z_|]+)", section))
    words = {w for group in named for w in group.split("|")}
    assert set(DIMENSIONS) - {"day"} <= words, sorted(set(DIMENSIONS) - words)
    for key in RESERVED_DIMENSIONS:
        assert f"`--by {key}`" in section or f"--by {key}" in section, key


def test_the_reserved_keys_say_how_turn_shares_split_a_session():
    section = re.sub(r"\s+", " ", _section())
    assert "Turn shares then split a session across the values its turns carry" in section
    assert "They carry no turn shares" not in section
    assert "`(ambiguous)`, never split or guessed" in section
    assert "key is in `(none)`" in section and "The rows add up to the total" in section
