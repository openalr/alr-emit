"""The README's Grok Build interactive setup is the file ``alr install grok`` writes."""

from __future__ import annotations

import json
import re
from pathlib import Path

from alr_emit import kit

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")


def _section() -> str:
    return README.split("\n## Grok Build interactive (TUI)\n", 1)[1].split("\n## ", 1)[0]


def test_the_readme_shows_the_hook_file_the_installer_writes():
    section = _section()
    blocks = re.findall(r"```json\n(.*?)\n```", section, re.S)
    assert len(blocks) == 1
    written = json.loads(kit.grok_hook_file()[kit.GROK_HOOK_FILE])
    assert json.loads(blocks[0]) == written
    assert len(written["hooks"]) == 5
    flat = " ".join(section.split())
    assert "Install its hooks with `alr install grok`" in flat
    assert "`~/.grok/hooks/alr-emit.json`" in flat
    assert "```toml" not in section and "alr-emit-grok-tui --agent-id" not in section


def test_grok_turn_numbers_are_described_only_as_a_pre_release_numbering():
    section = _section()
    flat = " ".join(section.split())
    assert "grok-turn-number" not in section
    assert ("the session's real turns (the turns with a model call, tokens, or a cost; a "
            "prompt the tag hook answered is not one)") in flat
    assert "real-turn" not in section
    pre = README.split("\n## If you installed a pre-release build\n", 1)[1].split("\n## ", 1)[0]
    assert '`turn_index_space: "grok-turn-number"`' in pre and "real-turn" not in pre


def _items(text: str) -> list[str]:
    """Paragraphs and list items, each on one line."""
    return [" ".join(b.split()) for b in re.split(r"\n\s*\n|\n(?=- )", text)]


def test_every_other_mention_of_grok_turn_numbers_says_a_pre_release_build_wrote_them():
    """Outside the pre-release section, a paragraph that names the
    ``grok-turn-number`` space says only a pre-release build writes it: the
    Known limitations item and the release notes' copy of it."""
    rest = re.sub(r"\n## If you installed a pre-release build\n.*?(?=\n## )", "\n", README,
                  count=1, flags=re.S)
    release = (Path(__file__).resolve().parents[1] / "RELEASE-rc-0.1i.md").read_text(
        encoding="utf-8")
    found = [p for text in (rest, release) for p in _items(text) if "grok-turn-number" in p]
    assert len(found) >= 2
    assert [p for p in found if "comes only from a pre-release build" not in p] == []
    assert [p for p in found if "downgrade" in p] == []
