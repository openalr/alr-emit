"""Conformance for the required-tag items: the document agrees with ``alr check --json``.

For every fixture and seeded corpus, for each time zone, price book and synthetic flag, with
a ``required_tags`` config in force (and once with a config that repeats keys): each key's
count equals the records ``alr check --json`` lists under ``required_tags_missing`` for that
key, each record once, and each dollar figure equals the engine's per-basis fold
(``summary.contribution(...).reported``) over exactly those records.
"""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import ZONES, pinned_local_zone, run
from test_dashboard_conformance_suite import label, page_view, prepare
from test_dashboard_health_conformance import (
    CONFIGS,
    SETS,
    _fold,
    _money_equal,
    _reported_of,
)
from test_dashboard_required_tags import configure

from alr_emit.viewer.corpus import load
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import reported_sessions

KEYS = ["project", "task", "client", "cost_center", "work_type", "effort", "phase", "never-carried"]
# The same keys with repeats, two of them spelled with the colon: read as KEYS, once each.
REPEATED = KEYS + ["project:", "task", "never-carried:", "project"]
MATRIX = [pytest.param(c, KEYS, id=f"tz={c[0]}|book={c[1]}|synthetic={c[2]}")
          for c in CONFIGS] + [
    pytest.param(c, REPEATED, id=f"tz={c[0]}|book={c[1]}|synthetic={c[2]}|repeated")
    for c in CONFIGS[-1:]]


@pytest.mark.parametrize(("config", "spelled"), MATRIX)
def test_every_required_key_equals_alr_check_and_the_engines_dollars(config, spelled,
                                                                     tmp_path_factory,
                                                                     monkeypatch):
    tz, book, synth = config
    configure(monkeypatch, tmp_path_factory.mktemp("conf-cfg"),
              "required_tags = [" + ", ".join(f'"{k}"' for k in spelled) + "]\n")
    with pinned_local_zone(ZONES["west"][0]):
        keys_seen = 0
        for name, build in SETS:
            tmp = tmp_path_factory.mktemp("required-conformance")
            paths, book_file = prepare(tmp, build, book)
            where = label(name, tz, book, synth)
            doc = page_view(paths, tz, synth, book_file)
            health = doc["health"]
            assert health["required_tags"] == KEYS, where

            _, text = run("check", *paths, "--json")
            checked = json.loads(text)
            listed = {m["key"]: m["alr_ids"] for m in checked["required_tags_missing"]}
            assert len(listed) == len(checked["required_tags_missing"]), where
            # Each record once per key, however the config spells or repeats the key.
            assert all(len(ids) == len(set(ids)) for ids in listed.values()), where

            corpus = load(paths)
            records = corpus.current_records(include_synthetic=synth)
            # alr check lists every current record, synthetic ones included; the document
            # lists the rows it holds, so a document that left synthetic records out does too.
            held = {r["alr_id"] for r in records}
            want_ids = {k: [a for a in ids if a in held] for k, ids in listed.items()}
            want_ids = {k: ids for k, ids in want_ids.items() if ids}

            shown = {m["key"]: m for m in health["required_tags_missing"]}
            assert list(shown) == [k for k in KEYS if k in want_ids], where
            book_ = load_price_book(book_file)
            covered = reported_sessions(corpus, records)
            reported = {r["alr_id"]: _reported_of(r, corpus, book_, covered) for r in records}
            for key, ids in want_ids.items():
                assert shown[key]["records"] == len(ids), (where, key)
                mine = [r for r in records if r["alr_id"] in set(ids)]
                _money_equal(shown[key]["by_basis"], _fold(mine, reported), (where, key))
                keys_seen += 1
        assert keys_seen, "the corpora never exercised a missing required key"
