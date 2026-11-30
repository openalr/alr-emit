"""The hostile corpus (``dashboard_hostile_corpus``) really carries its attacks into a build.

A corpus whose attacks the loader quietly dropped would make every test built on it pass for
nothing, so this pins where each attack lands in a plain build: in the dictionaries, the tags,
the health lists and the header, at full length and unchanged.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_hostile_corpus import (
    ATTACKS,
    BOOK_NAME,
    DIR_NAME,
    FILE_NAMES,
    LONE_SURROGATE,
    TAG_LEGAL,
    TEN_KB,
    write_corpus,
)
from dashboard_page_support import run

from alr_emit.dashboard import site

ON_RECORDS = [k for k in ATTACKS if k != "surrogate"]   # the loader refuses a lone surrogate


@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("hostile-corpus")
    corpus = write_corpus(tmp / "in")
    out = tmp / "plain"
    code, text = run("dashboard", "--out", out, "--include-synthetic",
                     "--price-book", corpus["book"], *corpus["files"])
    assert code == 0, text
    return corpus, site.read_data_js((out / "data.js").read_text(encoding="utf-8"))


def test_the_corpus_source_is_plain_ascii_and_its_files_spell_the_surrogate_as_an_escape(plain):
    import dashboard_hostile_corpus

    assert Path(dashboard_hostile_corpus.__file__).read_bytes().isascii()
    corpus, _ = plain
    escape = "\\" + "ud800"
    held = "".join(p.read_text(encoding="utf-8") for p in corpus["files"][:3])
    assert held.isascii() and escape in held and LONE_SURROGATE not in held
    assert ATTACKS["surrogate"].count(LONE_SURROGATE) == 1
    assert len(ATTACKS["ten_kb"]) > TEN_KB
    for char in (chr(0x202E), chr(0x2028), chr(0)):
        assert any(char in a for a in ATTACKS.values()), hex(ord(char))


def test_every_attack_on_a_record_reaches_every_free_string_column(plain):
    _, doc = plain
    for column in ("agent", "session", "credential", "model", "provider", "harness",
                   "harness_version"):
        values = doc["dicts"][column]
        for key in ON_RECORDS:
            assert any(ATTACKS[key] in v for v in values), (column, key)
    assert any(len(v) > TEN_KB for v in doc["dicts"]["agent"])
    assert ATTACKS["token_shaped"] in doc["dicts"]["session"]          # a whole value shaped like a token
    assert ATTACKS["withheld"] in doc["dicts"]["agent"]         # the redactor's own wording


def test_the_tag_legal_attacks_are_tags_and_reserved_values(plain):
    _, doc = plain
    for tag in TAG_LEGAL:
        assert tag in doc["tag_dict"], tag
    assert "javascript:alert.1" in doc["reserved_dicts"]["project"]
    assert "val_0123456789abcdef" in doc["reserved_dicts"]["client"]
    assert "javascript:alert.1" in doc["dicts"]["task_class"]


def test_every_health_list_holds_a_hostile_item(plain):
    _, doc = plain
    health = doc["health"]
    for name in ("problems", "other_schemas", "ignored_supersedes_links",
                 "ignored_cost_corrections", "unmatched_tag_events", "unsafe_integers",
                 "untagged_sessions"):
        assert health[name], name
    reasons = [p["reason"] for p in health["problems"]]
    # the schema's tag and task class patterns: an attack they allow is read, the rest refused
    bad_tag = [k for k in ON_RECORDS if not re.fullmatch(r"[A-Za-z0-9:_.-]{1,128}", "project:" + ATTACKS[k])]
    bad_class = [k for k in ON_RECORDS if not re.fullmatch(r"[a-z0-9][a-z0-9._:-]{0,63}", ATTACKS[k])]
    assert len(bad_tag) >= 8 and len(bad_class) >= 8
    assert reasons.count("invalid alr/0.1: a tag does not match the schema pattern") == len(bad_tag)
    assert reasons.count("invalid alr/0.1: task_class does not match the schema pattern") == len(bad_class)
    assert reasons.count("holds text that is not valid Unicode") == 4     # every surrogate line
    assert any("not JSON" in r for r in reasons) and any("cannot read" in r for r in reasons)
    assert any(r.startswith("repeated 2 times") for r in reasons)
    assert list(health["other_schemas"]) == ["x-hq<script>/1.0"]
    assert ATTACKS["script_close"] in health["ignored_cost_corrections"][0]["correction_id"]
    assert ATTACKS["nul"] in health["unmatched_tag_events"][0]["tag_id"]
    assert ATTACKS["rlo"] in health["unmatched_tag_events"][0]["request_id"]
    assert ATTACKS["js_url"] in health["unsafe_integers"][0]["request_id"]
    assert any(ATTACKS["img"] == s["session"] for s in health["untagged_sessions"])


def test_the_file_and_directory_names_reach_the_header(plain):
    _, doc = plain
    paths = [i["path"] for i in doc["header"]["inputs"]]
    assert len(paths) == len(FILE_NAMES) + 1
    assert all(DIR_NAME in p for p in paths)
    for name in FILE_NAMES:
        assert any(p.endswith(name) for p in paths), name
    assert doc["header"]["price_book"]["origin"].endswith(BOOK_NAME)
