"""SPEC §3.3.1 step 4: an add of a reserved-key tag replaces that key's value."""

from test_viewer import corpus_of, rec

from alr_emit.viewer.resolve import effective_tags


def ev(tag_id, tag, action, at, alr_id=None):
    e = {"alr_schema": "alr-tag/0.1", "tag_id": tag_id, "tag": tag, "action": action,
         "request_id": "r1", "tagged_by": "t", "tagged_at": at}
    if alr_id:
        e["alr_id"] = alr_id
    return e


def base():
    return rec(request_id="r1", alr_id="a1", tags=["project:A", "client:c", "free"])


def test_add_replaces_the_emitted_value():
    got = effective_tags([base()], [ev("e1", "project:B", "add", "2026-10-02T00:00:00Z")])
    assert got.tags["a1"] == {"project:B", "client:c", "free"}
    assert got.ambiguous == {}


def test_remove_of_the_new_value_never_restores_the_old_one():
    events = [ev("e1", "project:B", "add", "2026-10-02T00:00:00Z"),
              ev("e2", "project:B", "remove", "2026-10-03T00:00:00Z")]
    assert effective_tags([base()], events).tags["a1"] == {"client:c", "free"}


def test_adding_the_old_value_again_replaces_the_new_one():
    events = [ev("e1", "project:B", "add", "2026-10-02T00:00:00Z"),
              ev("e2", "project:A", "add", "2026-10-03T00:00:00Z")]
    assert effective_tags([base()], events).tags["a1"] == {"project:A", "client:c", "free"}


def test_a_record_emitted_with_two_values_stays_ambiguous():
    # as another producer wrote it: two values of project: (build_record keeps one)
    record = {**rec(request_id="r1", alr_id="a1"), "tags": ["project:A", "project:B"]}
    got = effective_tags([record], [])
    assert got.ambiguous == {"a1": ["project"]}
    fixed = effective_tags([record], [ev("e1", "project:C", "add", "2026-10-02T00:00:00Z")])
    assert fixed.tags["a1"] == {"project:C"} and fixed.ambiguous == {}


def test_a_non_reserved_key_is_not_replaced():
    record = rec(request_id="r1", alr_id="a1", tags=["owner:x"])
    got = effective_tags([record], [ev("e1", "owner:y", "add", "2026-10-02T00:00:00Z")])
    assert got.tags["a1"] == {"owner:x", "owner:y"}


def test_the_viewer_corpus_applies_it():
    corpus = corpus_of(base(), ev("e1", "project:B", "add", "2026-10-02T00:00:00Z"))
    assert "project:B" in corpus.tags["a1"] and "project:A" not in corpus.tags["a1"]
