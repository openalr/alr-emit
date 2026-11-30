"""The Breakdown reads only a saved-view address (the script's text, read without node).

An in-page link (#health, the contents, a back-to-top link) is not a saved view: the Breakdown
must leave it alone. Only an address that starts with the version word is read, and one that
cannot be read gets the plain sentence below. The page tests (node) drive the same behaviour.
"""

from __future__ import annotations

import re
from pathlib import Path

import alr_emit.dashboard.site as site

SCRIPT = (Path(site.STATIC_DIR) / "dashboard.js").read_text(encoding="utf-8")
SENTENCE = ("This page's address holds a saved table view that could not be read, "
            "so the default view is shown.")


def function_body(name: str) -> str:
    start = SCRIPT.index(f"function {name}(")
    depth = 0
    for at in range(SCRIPT.index("{", start), len(SCRIPT)):
        depth += {"{": 1, "}": -1}.get(SCRIPT[at], 0)
        if depth == 0:
            return SCRIPT[start:at + 1]
    raise AssertionError(name)


def test_the_breakdown_note_is_the_plain_sentence():
    assert f'var FRAGMENT_NOTE = "{SENTENCE}";' in SCRIPT
    breakdown = function_body("breakdownScreen")
    assert "The address fragment could not be read" not in breakdown


def test_only_the_version_word_makes_an_address_a_view():
    test = function_body("isViewFragment")
    assert 'text === FRAGMENT_VERSION || text.indexOf(FRAGMENT_VERSION + ";") === 0' in test
    assert 'var FRAGMENT_VERSION = "v1";' in SCRIPT


def test_from_address_leaves_every_other_address_alone():
    body = function_body("fromAddress")       # the Breakdown's (the first one in the script)
    first_branch = re.search(r"var raw = currentFragment\(\);\s*if \(!isViewFragment\(raw\)\) \{"
                             r"\s*if \(initial\) \{ present\(normalize\(DEFAULT_BREAKDOWN\)\); \}\s*return;", body)
    assert first_branch is not None, body
    # the note is set only after the address is known to be a view, never before
    assert body.index("isViewFragment(raw)") < body.index("fragmentNote")
    assert "#health" not in body and "OWN_ANCHOR" not in SCRIPT


def test_a_view_that_cannot_be_read_shows_the_default_view_the_note_names():
    body = function_body("fromAddress")
    refused = body[body.index("if (cfg === null)"):]
    refused = refused[:refused.index("return;")]
    assert "FRAGMENT_NOTE" in refused
    assert "present(normalize(DEFAULT_BREAKDOWN));" in refused and "if (initial)" not in refused
