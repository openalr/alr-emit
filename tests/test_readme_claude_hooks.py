"""The README's manual Claude Code hook configuration is what ``alr install claude-code``
writes: the emit hooks under "Claude Code hook" and the tag hooks under "Tagging at emit"
together are exactly the install's ``settings.json`` hooks."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from alr_emit import kit
from alr_emit.viewer import cli

README = Path(__file__).resolve().parents[1] / "README.md"


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    nxt = re.search(r"^#{2,3} ", text[start + len(heading):], re.MULTILINE)
    return text[start:start + len(heading) + (nxt.start() if nxt else len(text))]


def _hooks_block(section: str) -> dict:
    block = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert block, "no json block"
    return json.loads(block.group(1))["hooks"]


def test_the_readme_hooks_are_the_install_s(tmp_path):
    text = README.read_text(encoding="utf-8")
    documented = {**_hooks_block(_section(text, "## Claude Code hook")),
                  **_hooks_block(_section(text, "### Claude Code\n"))}
    home = tmp_path / "home"
    home.mkdir()
    out = io.StringIO()
    assert cli.main(["install", "claude-code", "--home", str(home), "--yes"], out=out) == 0
    written = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert documented == written["hooks"]
    assert documented == {event: [kit.kit_group(spec)] for event, spec in kit.CLAUDE_EVENTS.items()}
