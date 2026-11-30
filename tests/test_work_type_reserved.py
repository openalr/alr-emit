"""``work_type`` is a reserved tag key (SPEC 2.3), and the reserved keys are one list.

``alr_emit.reserved.RESERVED_TAG_KEYS`` is the package's only list of the reserved
keys: the validator, the tag model, the viewer's resolver and the journal import it.
A later ``work_type:`` tag replaces the earlier one, as ``task:`` does. The journal
(the accounting export) keeps exactly its four dimension columns and the GL map
never maps ``work_type``: on records that carry it, the journal files are byte for
byte what they were before ``work_type`` was reserved.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import pytest
from journal_support import MAP_TEXT, map_from_text, rec, run_journal

from alr_emit import reserved, tagmodel as tm
from alr_emit import validate
from alr_emit.record import build_record
from alr_emit.viewer import journal, resolve
from alr_emit.viewer.glmap import MapError

TOOL_ROOT = Path(reserved.__file__).resolve().parent
IMPORTERS = {"validate.py": validate, "tagmodel.py": tm, "viewer/resolve.py": resolve,
             "viewer/journal.py": journal}


def test_the_reserved_keys_are_one_list_and_hold_work_type():
    keys = reserved.RESERVED_TAG_KEYS
    assert keys == ("project", "task", "client", "cost_center", "work_type")
    assert validate.RESERVED_TAG_KEYS is keys
    assert resolve.RESERVED_TAG_KEYS is keys
    assert journal.RESERVED_TAG_KEYS is keys
    assert tm.RESERVED_KEYS == frozenset(keys)
    assert tm.ONE_VALUE_KEYS == frozenset({"effort"}) | frozenset(keys)


@pytest.mark.parametrize("rel", ["validate.py", "tagmodel.py", "viewer/resolve.py"])
def test_no_importer_spells_its_own_copy_of_the_list(rel):
    tree = ast.parse((TOOL_ROOT / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            words = {e.value for e in node.elts if isinstance(e, ast.Constant)}
            assert not {"project", "client", "cost_center"} <= words, (rel, node.lineno)
    imported = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                and n.module == "alr_emit.reserved"]
    assert imported, rel


def test_the_journal_keeps_its_four_dimension_columns():
    assert journal.RESERVED_KEYS == ("project", "task", "cost_center", "client")
    assert "work_type" not in journal.GENERIC_COLUMNS


def test_a_later_work_type_tag_replaces_the_earlier(capsys):
    s = tm.add(tm.SessionLayer(), tm.Layers(), ["work_type:build", "task:p:one"])
    s = tm.add(s, tm.Layers(), ["work_type:review"])
    assert tm.effective(s, tm.Layers()) == ["task:p:one", "work_type:review"]
    assert tm.one_value_per_reserved_key(["work_type:plan", "x", "work_type:build"]) == [
        "x", "work_type:build"]
    assert "work_type: holds one value; 'work_type:build' replaces 'work_type:plan'" in (
        capsys.readouterr().err)
    with pytest.raises(tm.TagRefused) as exc:
        tm.set_(tm.SessionLayer(), tm.Layers(), ["work_type:build", "work_type:review"])
    assert exc.value.code == "single_valued_conflict"


def test_a_record_holds_one_work_type():
    record = build_record(request_id="r1", agent_id="a", outcome="ok",
                          finished_at="2026-10-05T12:00:00Z", emitted_at="2026-10-05T12:00:01Z",
                          cost_usd=1.0, pricing_source="harness_reported",
                          tags=["work_type:build", "work_type:review"])
    assert record["tags"] == ["work_type:review"]
    two = {**record, "tags": ["work_type:build", "work_type:review"]}
    ok, reason = validate.validate_record(two)
    assert not ok and "work_type" in reason
    assert validate.readable_record(two)[0]          # a reader reads it, ambiguous for the key
    assert resolve.reserved_tags(two["tags"]).ambiguous == ["work_type"]


def test_a_work_type_add_event_replaces_the_records_value():
    record = {"alr_id": "a1", "request_id": "r1", "emitted_at": "2026-10-05T12:00:01Z",
              "tags": ["project:p", "work_type:build"]}
    event = {"alr_schema": "alr-tag/0.1", "tag_id": "t1", "request_id": "r1", "alr_id": "a1",
             "tag": "work_type:review", "action": "add", "tagged_at": "2026-10-06T00:00:00Z",
             "tagged_by": "someone"}
    got = resolve.effective_tags([record], [event])
    assert got.tags["a1"] == {"project:p", "work_type:review"} and got.ambiguous == {}


# --- the journal and the GL map: unchanged by work_type ------------------------------

def _work_type_records():
    """Records that carry work_type: one value each, and one written with two."""
    docs = []
    for n, (tags, cost) in enumerate([
            (["project:ACME-1", "task:ACME-1:design", "work_type:plan"], 1.25),
            (["project:ACME-1", "cost_center:engineering", "work_type:build"], 2.5),
            (["work_type:review", "client:acme"], 0.75),
            (["project:ACME-1", "work_type:build", "work_type:test"], 0.5),
    ]):
        record = rec(request_id=f"wt-r{n}", alr_id=f"wt-a{n}", cost_usd=cost)
        record["tags"] = list(tags)
        docs.append(record)
    return docs


# sha256 of the journal files on the records above; the same before work_type was reserved.
JOURNAL_SHA256 = {
    "generic": "6e9d57d5e20f59203296de347eda4428f1eb99244cbd53e6ebec38c7f8360789",
    "qbo": "c019cd6d7b342c606e82d0f58adcf0ef48158dc48e3096f15e0d44db04556336",
}


@pytest.mark.parametrize("profile", sorted(JOURNAL_SHA256))
def test_the_journal_on_work_type_records_is_byte_identical_to_before(tmp_path, profile):
    rc, report, rows, target = run_journal(tmp_path, _work_type_records(), "--profile", profile)
    assert rc == 0, report
    assert "work_type" not in target.read_text(encoding="utf-8")
    assert hashlib.sha256(target.read_bytes()).hexdigest() == JOURNAL_SHA256[profile]


def test_two_work_type_values_do_not_send_a_record_to_the_ambiguous_account(tmp_path):
    record = rec(request_id="wt-two", alr_id="wt-two", cost_usd=0.4)
    record["tags"] = ["project:ACME-1", "work_type:build", "work_type:review"]
    rc, report, rows, _ = run_journal(tmp_path, [record])
    assert rc == 0, report
    assert [(r["account"], r["debit"]) for r in rows if r["debit"]] == [("6110 Acme", "0.40")]
    assert "ambiguous reserved key" not in report


def test_the_gl_map_does_not_map_work_type(tmp_path):
    with pytest.raises(MapError):
        map_from_text(tmp_path, MAP_TEXT + '\n[kind]\nkey = "work_type"\nvalue = "build"\n'
                                           'account = "6140 Build"\n', name="wt.toml")
