"""The page reads the data document's verdict column by the builder's own list of verdict kinds.

The column holds an index into the builder's ``VERDICT_KINDS``; the page names each index from its
own copy of that list, so the two must be the same list in the same order.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from alr_emit.dashboard import builder

SCRIPT = Path(builder.__file__).resolve().parent / "static" / "dashboard.js"


def page_list(name):
    found = re.findall(rf"^\s*var {name} = (\[[^\]\n]*\]);$", SCRIPT.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(found) == 1, (name, found)
    return json.loads(found[0])


def test_the_pages_verdict_kinds_are_the_builders_in_the_same_order():
    assert page_list("VERDICT_KINDS") == list(builder.VERDICT_KINDS)


def test_every_verdict_kind_has_a_note_on_the_page():
    source = SCRIPT.read_text(encoding="utf-8")
    block = re.search(r"var VERDICT_NOTES = \{(.*?)\n  \};", source, re.DOTALL)
    assert block is not None
    assert re.findall(r'^\s*"([a-z-]+)":', block.group(1), re.MULTILINE) == list(builder.VERDICT_KINDS)
