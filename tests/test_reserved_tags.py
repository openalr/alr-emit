"""SPEC §2.3: the engine's one reading of reserved tag keys."""

import pytest

from alr_emit import build_record
from alr_emit.validate import readable_record, validate_record
from alr_emit.viewer.resolve import AMBIGUOUS, reserved_tags


def test_values_free_tags_and_other_keys():
    got = reserved_tags(["project:P1", "task:P1:design", "draft", "owner:x", "Project:Y"])
    assert got.reserved == {"project": "P1", "task": "P1:design"}
    assert got.free == ["draft", "owner:x", "Project:Y"]   # byte-wise: Project is not reserved
    assert got.ambiguous == []


def test_two_values_are_ambiguous_and_never_split():
    got = reserved_tags(["project:A", "project:B", "client:acme", "project:A"])
    assert got.reserved["project"] is AMBIGUOUS
    assert got.reserved["client"] == "acme"
    assert got.values["project"] == ["A", "B"]
    assert got.ambiguous == ["project"]
    assert "project:A" not in got.free


def test_a_repeated_identical_tag_is_one_value():
    assert reserved_tags(["client:c", "client:c"]).reserved == {"client": "c"}


@pytest.mark.parametrize("tags,key", [
    (["project:alpha", "project:beta"], "project"), (["task:a", "free", "task:b"], "task"),
    (["client:c", "client:c"], "client"), (["cost_center:", "cost_center:x"], "cost_center"),
    (["project:a", "client:x", "client:y"], "client"),
])
def test_two_tags_with_one_reserved_key_make_an_invalid_record_that_is_still_read(tags, key):
    # SPEC 2.3: a record MUST NOT carry two tags with the same reserved key (the
    # schema's maxContains 1), and a consumer that finds them treats the key as
    # ambiguous, so the reading check passes the record the validator refuses.
    record = build_record(request_id="r", agent_id="a", outcome="ok",
                          finished_at="2026-10-23T10:20:00Z", cost_usd=None,
                          pricing_source="unknown")
    record["tags"] = list(tags)        # as another producer wrote it (build_record keeps one)
    assert validate_record(record) == (False, f"tags carry two tags with the reserved key {key}:")
    assert readable_record(record) == (True, "")


@pytest.mark.parametrize("tags,kept,named", [
    (["project:alpha", "review", "project:beta"], ["review", "project:beta"],
     ["'project:beta' replaces 'project:alpha'"]),
    (["task:a", "task:b", "task:c", "effort:ACME-26-C-1201", "effort:ACME-26-C-1202"],
     ["task:c", "effort:ACME-26-C-1201", "effort:ACME-26-C-1202"],
     ["'task:b' replaces 'task:a'", "'task:c' replaces 'task:b'"]),
    (["client:c", "free", "client:c"], ["free", "client:c"], []),
    (["cost_center:x", "Project:a", "Project:b"], ["cost_center:x", "Project:a", "Project:b"], []),
])
def test_build_record_keeps_the_later_value_of_a_reserved_key_and_names_the_earlier(
        tags, kept, named, capsys):
    # SPEC 2.3 / 3.3.1 step 4: the later tag replaces the earlier; build_record never
    # raises and never emits two. effort: (not a reserved key) is passed as given.
    record = build_record(request_id="r", agent_id="a", outcome="ok",
                          finished_at="2026-10-23T10:20:00Z", cost_usd=None,
                          pricing_source="unknown", tags=tags)
    assert record["tags"] == kept
    assert validate_record(record) == (True, "")
    err = capsys.readouterr().err
    for text in named:
        assert f"holds one value; {text}" in err
    assert err.count("holds one value") == len(named)


@pytest.mark.parametrize("tags", [
    ["project:a", "task:a", "client:a", "cost_center:a"], ["Project:a", "Project:b"],
    ["projectx:a", "projectx:b"], ["project", "project:a"], ["a:project:b", "a:project:c"],
])
def test_one_tag_per_reserved_key_is_valid(tags):
    record = build_record(request_id="r", agent_id="a", outcome="ok",
                          finished_at="2026-10-23T10:20:00Z", cost_usd=None,
                          pricing_source="unknown", tags=tags)
    assert validate_record(record) == (True, "")
