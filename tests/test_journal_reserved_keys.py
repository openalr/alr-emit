"""The journal reads reserved keys through the engine's one resolver, ``resolve.reserved_tags``.

So a record ``alr summary``, ``alr check`` and the dashboard call ambiguous is
posted whole to the ambiguous account, never to one value's account (SPEC 2.3),
an empty reserved value (``project:``) included.
"""

from __future__ import annotations

import ast
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from journal_support import map_from_text, rec, run_journal

from alr_emit.viewer import journal as journal_module
from alr_emit.viewer.corpus import build
from alr_emit.viewer.journal import AMBIGUOUS_LABEL, RESERVED_KEYS, build_journal
from alr_emit.viewer.resolve import AMBIGUOUS, reserved_tags

TESTS = Path(__file__).resolve().parent
ACME, DEFAULT, AMBIGUOUS_ACCOUNT = "6110 Acme", "6100 AI Compute", "6199 AI Spend Ambiguous"


def _record(tags, cost=1.0, n=0):
    # Set on the document as another producer wrote it: build_record keeps one
    # value per reserved key, and a reader still reads two (SPEC 2.3).
    record = rec(request_id=f"r{n}", alr_id=f"a{n}", cost_usd=cost)
    record["tags"] = list(tags)
    return record


def _engine(tags):
    """The engine's reading: (ambiguous for a journal column?, each column's cell).

    ``work_type`` is reserved but is not a journal column, so two values of it
    leave the record unambiguous for the journal."""
    got = reserved_tags(tags)
    cells = {k: (AMBIGUOUS_LABEL if got.reserved.get(k) is AMBIGUOUS else got.reserved.get(k, ""))
             for k in RESERVED_KEYS}
    return any(k in RESERVED_KEYS for k in got.ambiguous), cells


def test_the_journal_reads_reserved_keys_only_through_the_engines_resolver():
    source = Path(journal_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert not hasattr(journal_module, "provisional_reserved_split")
    assert journal_module.reserved_tags is reserved_tags
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "reserved_tags"]
    assert len(calls) == 1
    for node in ast.walk(tree):
        # no code of the journal's own splits a tag on its colon
        assert not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("partition", "split", "startswith")
                    and any(isinstance(a, ast.Constant) and a.value == ":" for a in node.args)), \
            node.lineno
    assert "partition(" not in source


# The fixture lists on which the journal's earlier split and the engine disagreed:
# each holds an EMPTY reserved value, which the engine counts as a value.
DISAGREED = [
    (["project:ACME-1", "task:ACME-1:design", "client:acme", "cost_center:engineering",
      "free-tag", "Project:Upper", "model:x", "project:ACME-1", "client:"], AMBIGUOUS_ACCOUNT),
    (["cost_center:", "cost_center:x"], AMBIGUOUS_ACCOUNT),
    (["project:a", "project:b", "task:x", "client:"], AMBIGUOUS_ACCOUNT),
    (["project:"], DEFAULT),
    (["project:ACME-1", "project:"], AMBIGUOUS_ACCOUNT),
]


@pytest.mark.parametrize(("tags", "account"), DISAGREED)
def test_alr_journal_posts_an_empty_reserved_value_as_the_engine_reads_it(tmp_path, tags, account):
    rc, report, rows, _ = run_journal(tmp_path, [_record(tags, cost=0.11)])
    assert rc == 0, report
    debits = [r for r in rows if r["debit"]]
    assert [(r["account"], r["debit"]) for r in debits] == [(account, "0.11")]
    ambiguous, cells = _engine(tags)
    assert ambiguous == (account == AMBIGUOUS_ACCOUNT)
    assert {k: debits[0][k] for k in RESERVED_KEYS} == cells
    assert ("ambiguous reserved key" in report) == ambiguous
    assert not any(r["account"] == ACME and r["debit"] for r in rows)


def _fixture_tag_lists():
    """Every string-list literal holding a reserved-key tag in the reserved-key tests,
    and every tag list of the vendored re-tag example."""
    names = ["test_journal_rules.py", "test_projects_check.py", "test_journal_reserved_keys.py",
             "test_reserved_tags.py", "test_summary_reserved_keys.py",
             "test_summary_reserved_keys_sets.py", "journal_support.py",
             "reserved_key_support.py", "test_dashboard_reserved_label.py"]
    found = []
    for name in names:
        tree = ast.parse((TESTS / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.List) and node.elts and all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
                values = [e.value for e in node.elts]
                if any(v.partition(":")[0] in RESERVED_KEYS and ":" in v for v in values):
                    found.append(values)
    example = json.loads((TESTS / "fixtures" / "openalr_examples" / "reserved-key-retag.json")
                         .read_text(encoding="utf-8"))
    found += [d["tags"] for d in example if isinstance(d, dict) and isinstance(d.get("tags"), list)]
    return found


def test_the_journal_and_the_engine_agree_on_every_reserved_key_fixture(tmp_path):
    lists = _fixture_tag_lists()
    assert len(lists) >= 80 and all(tags in lists for tags, _ in DISAGREED[:3])
    gl = map_from_text(tmp_path)
    for tags in lists:
        corpus = build([("m:1", _record(tags))])
        journal = build_journal(corpus, gl, date(2026, 10, 1), date(2026, 10, 31), "utc")
        debits = [line for line in journal.lines if line.amount > 0]
        ambiguous, cells = _engine(sorted(corpus.tags["a0"]))
        assert len(debits) == 1 and debits[0].amount == Decimal("1.00"), tags
        assert (debits[0].account == AMBIGUOUS_ACCOUNT) == ambiguous, tags
        assert {k: debits[0].dims[k] for k in RESERVED_KEYS} == cells, tags
