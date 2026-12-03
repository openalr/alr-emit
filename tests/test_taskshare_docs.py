"""The README and the demo kit's README describe the per-key split by turn shares.

A session's cost is split across the reserved-key values its turns carry (SPEC 2.2, 2.3): the
docs say where each part goes, what the remainder is, that a negative one is flagged, and what
the allocation note means; and they no longer say the reserved keys carry no shares.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _flat(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_readme_describes_the_split_the_remainder_and_the_notes():
    text = _flat(ROOT / "MANUAL.md")
    assert "Turn shares then split a session across the values its turns carry" in text
    assert "keeps its cost minus its turns' shares (the remainder)" in text
    assert "a negative one (shares above the session's cost) is flagged, never clamped" in text
    assert "includes token-weighted allocation" in text
    assert "A task's AC is split by turn shares, as `alr summary --by task` splits it" in text
    assert "Project, Task, Client, Cost center, and Work type are split by turn shares." in text
    assert "They carry no turn shares" not in text


def test_the_known_limitations_name_the_unmarked_partial_share_on_tag_rows():
    text = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    section = text.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0]
    assert ("- `alr summary --by tag` (and the dashboard's Tag view) does not mark a tag row as a "
            "lower bound when the row holds a partial turn share (`cost_is_partial`); "
            "the reserved-key views and `alr ev` do.") in section


def test_the_demo_kit_readme_describes_the_split():
    text = _flat(ROOT / "examples" / "demo" / "README.md")
    assert "A session that works on more than one task is split by its turns' shares" in text
    assert "keeps the remainder" in text and "negative remainder" in text
    assert "includes token-weighted allocation" in text
