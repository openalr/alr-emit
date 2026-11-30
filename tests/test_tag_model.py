"""The keyed tag model."""

from __future__ import annotations

import pytest
from alr_emit import tagmodel as tm

E89 = "effort:ACME-26-C-1202"
E90 = "effort:ACME-26-C-1203"
P89 = "phase:ACME-26-C-1202:T8"
P89B = "phase:ACME-26-C-1202:T8b"
P90 = "phase:ACME-26-C-1203:b1"


@pytest.mark.parametrize("tag,key", [
    (E89, "effort"), (P89, "phase"), ("team:alpha", "team"), ("review", None),
    ("phase:", "phase"),
])
def test_key_of(tag, key):
    assert tm.key_of(tag) == key


def test_single_valued_keys_are_effort_and_the_reserved_keys():
    # effort: and task_class (a field) are single-valued; so is each of the
    # spec's reserved keys (SPEC 2.3: a record MUST NOT carry two tags with the
    # same reserved key). phase: is an ordinary tag.
    assert tm.RESERVED_KEYS == frozenset({"project", "task", "client", "cost_center", "work_type"})
    assert tm.ONE_VALUE_KEYS == frozenset({"effort"}) | tm.RESERVED_KEYS


def test_the_reserved_keys_are_the_viewers_and_the_validators():
    from alr_emit.validate import RESERVED_TAG_KEYS as VALIDATED
    from alr_emit.viewer.resolve import RESERVED_TAG_KEYS as READ

    assert tm.RESERVED_KEYS == frozenset(VALIDATED) == frozenset(READ)


RESERVED_PAIRS = [("project:alpha", "project:beta"), ("task:alpha:design", "task:alpha:build"),
                  ("client:acme", "client:other"), ("cost_center:eng", "cost_center:ops"),
                  ("work_type:build", "work_type:review")]


@pytest.mark.parametrize("first,second", RESERVED_PAIRS)
def test_add_of_two_values_of_a_reserved_key_keeps_the_later(first, second):
    # SPEC 2.3 / 3.3.1 step 4: an add of a reserved-key tag REPLACES the key's
    # value, so adding two in one command leaves the second.
    s = tm.add(tm.SessionLayer(), L(), [first, "review", second])
    assert tm.effective(s, L()) == ["review", second]
    s = tm.add(s, L(), [first])
    assert tm.effective(s, L()) == ["review", first]


@pytest.mark.parametrize("first,second", RESERVED_PAIRS)
def test_set_refuses_two_values_of_a_reserved_key(first, second):
    with pytest.raises(tm.TagRefused) as exc:
        tm.set_(tm.SessionLayer(), L(), [first, second])
    assert exc.value.code == "single_valued_conflict"


def test_a_reserved_key_resolves_top_down_over_the_layers():
    lower = L(user=["project:u"], project=["project:p", "client:c"], env=["project:e"])
    assert tm.effective(tm.SessionLayer(), lower) == ["client:c", "project:e"]
    s = tm.add(tm.SessionLayer(), lower, ["project:s"])
    assert tm.effective(s, lower) == ["client:c", "project:s"]
    # one layer that lists two values keeps its later one
    assert tm.effective(tm.SessionLayer(), L(user=["project:a", "project:b"])) == ["project:b"]


def test_a_session_layer_holding_two_values_of_a_reserved_key_is_in_force_as_one():
    # A layer adopted from elsewhere (a host's answer, an older state file) may
    # hold two; the tags in force never do: the later wins.
    s = tm.SessionLayer(["project:a", "x", "project:b"])
    assert tm.effective(s, L(user=["project:u"])) == ["x", "project:b"]


def test_every_reserved_key_collapse_names_the_replaced_tag_once(capsys):
    # The hook and session path reports a replaced reserved-key tag exactly as the
    # headless resolver and build_record do (one shared rule), once per process.
    lower = L(user=["project:u", "effort:ACME-26-C-1201"], env=["project:e", "effort:ACME-26-C-1202"])
    assert tm.effective(tm.SessionLayer(["client:a", "client:b"]), lower) == [
        "project:e", "effort:ACME-26-C-1202", "client:b"]
    err = capsys.readouterr().err.splitlines()
    assert err == ["alr-emit: project: holds one value; 'project:e' replaces 'project:u'",
                   "alr-emit: client: holds one value; 'client:b' replaces 'client:a'"]
    tm.effective(tm.SessionLayer(["client:a", "client:b"]), lower)
    assert capsys.readouterr().err == ""                  # already named by this process
    tm.effective(tm.SessionLayer(["project:s"]), lower)
    assert capsys.readouterr().err.splitlines() == [
        "alr-emit: project: holds one value; 'project:s' replaces 'project:e'"]
    assert tm.one_value_per_reserved_key(["task:a", "task:a", "x"]) == ["task:a", "x"]
    assert capsys.readouterr().err == ""                  # an identical repeat replaces nothing


def test_no_reserved_key_is_ever_in_force_twice():
    import itertools

    values = ["project:a", "project:b", "task:t", "task:u", "free"]
    for tags in itertools.permutations(values, 4):
        s = tm.add(tm.SessionLayer(), L(user=["project:z"], env=["task:z"]), list(tags))
        held = [tm.key_of(t) for t in tm.effective(s, L(user=["project:z"], env=["task:z"]))]
        assert all(held.count(k) <= 1 for k in tm.RESERVED_KEYS), tags


@pytest.mark.parametrize("tag", [
    E89, "effort:ACME-26-H-1204",
    "effort:ABCDEFGHIJKLMNOP-26-C-1202",  # 16-character prefix: the maximum
    "effort:overhead:ops", P89,
    "phase:ACME-26-H-1204:b0", "team:alpha", "review", "caf.e",
    # phase: is an ordinary tag: any value the tag pattern allows
    "phase:T8", "phase:ACME-26-C-1202:", "phase:ACME-26-C-1202", "phase:",
])
def test_valid(tag):
    assert tm.check_tag(tag) is None


@pytest.mark.parametrize("tag,code", [
    ("café", "invalid_tag"),
    ("a" * 129, "invalid_tag"),
    (E89.replace("ACME-", ""), "invalid_effort"),  # the serial with no prefix
    (E89.replace("ACME-26-", ""), "invalid_effort"),  # no prefix and no year
    ("effort:overhead:", "invalid_effort"),
    ("task_class:batch", "task_class_is_a_field"),
])
def test_invalid(tag, code):
    assert tm.check_tag(tag)[0] == code


@pytest.mark.parametrize("tag", [
    "effort:ACME-26-C-1202", "effort:ACME-26-H-1204", "phase:ACME-26-C-1202:T8",
])
def test_any_prefix_serial_is_valid(tag):
    assert tm.check_tag(tag) is None


@pytest.mark.parametrize("tag", [
    # Mutations of the valid E89; written as edits so no prefix-less serial
    # fragment appears literally in the source.
    E89.replace("ACME-", "acme-"),          # lower-case prefix
    E89.replace("ACME-", "A-"),             # one-character prefix
    "effort:ACME-26-X-1202",
    E89.replace("-26-", "-2026-"),          # four-digit year
    "effort:ABCDEFGHIJKLMNOPQ-26-C-1202",   # 17-character prefix: one too long
    "effort:1ACME-26-C-1202",               # digit-leading prefix
])
def test_bad_prefix_serial_is_refused(tag):
    assert tm.check_tag(tag)[0] == "invalid_effort"


def L(**kw):
    return tm.Layers(**kw)


def test_add_multivalued_accumulates():
    s = tm.SessionLayer()
    s2 = tm.add(s, L(), ["team:alpha", "team:beta", "review"])
    assert tm.effective(s2, L()) == ["team:alpha", "team:beta", "review"]


def test_add_single_valued_replaces():
    s = tm.add(tm.SessionLayer(), L(), [E89])
    s = tm.add(s, L(), [E90])
    assert tm.effective(s, L()) == [E90]


def test_add_phase_without_effort_sets_no_effort():
    s = tm.add(tm.SessionLayer(), L(), [P89])
    assert tm.effective(s, L()) == [P89]


def test_a_phase_of_another_effort_is_added():
    s = tm.add(tm.SessionLayer(), L(), [E89])
    s = tm.add(s, L(), [P90])
    assert tm.effective(s, L()) == [E89, P90]


def test_effort_change_keeps_phase():
    s = tm.add(tm.SessionLayer(), L(), [E89, P89])
    s = tm.add(s, L(), [E90])
    assert tm.effective(s, L()) == [P89, E90]


def test_same_effort_keeps_phase():
    s = tm.add(tm.SessionLayer(), L(), [E89, P89])
    s = tm.add(s, L(), [E89])
    assert sorted(tm.effective(s, L())) == sorted([E89, P89])


def test_phase_holds_many_values():
    s = tm.add(tm.SessionLayer(), L(), [P89])
    s = tm.add(s, L(), [P89B])
    assert tm.effective(s, L()) == [P89, P89B]
    s = tm.set_(tm.SessionLayer(), L(), [P89, P90])     # no single_valued_conflict
    assert tm.effective(s, L()) == [P89, P90]
    lower = L(user=[P89], env=[P90])
    assert tm.effective(tm.SessionLayer(), lower) == [P89, P90]


def test_set_replaces_whole_session_layer():
    s = tm.add(tm.SessionLayer(), L(), ["a", "b"])
    s = tm.set_(s, L(), ["c", E89])
    assert tm.effective(s, L()) == ["c", E89]


def test_set_refuses_two_values_of_a_single_key():
    with pytest.raises(tm.TagRefused) as exc:
        tm.set_(tm.SessionLayer(), L(), [E89, E90])
    assert exc.value.code == "single_valued_conflict"


def test_rm_tag_and_key():
    s = tm.add(tm.SessionLayer(), L(), [E89, P89, "team:a", "team:b"])
    s1 = tm.rm(s, L(), ["team:a"])
    assert "team:a" not in tm.effective(s1, L())
    s2 = tm.rm(s, L(), ["team:"])
    assert sorted(tm.effective(s2, L())) == sorted([E89, P89])
    s3 = tm.rm(s, L(), ["phase:"])
    assert sorted(tm.effective(s3, L())) == sorted([E89, "team:a", "team:b"])


def test_rm_effort_keeps_phase():
    s = tm.add(tm.SessionLayer(), L(), [E89, P89])
    s = tm.rm(s, L(), ["effort:"])
    assert tm.effective(s, L()) == [P89]


def test_rm_lower_layer_writes_tombstone():
    lower = L(user=["team:alpha", "x"])
    s = tm.rm(tm.SessionLayer(), lower, ["team:alpha"])
    assert s.tombstones == ("team:alpha",)
    assert tm.effective(s, lower) == ["x"]
    # re-adding lifts the tombstone
    s = tm.add(s, lower, ["team:alpha"])
    assert "team:alpha" in tm.effective(s, lower)


def test_clear_empties_session_layer_only():
    lower = L(project=["team:alpha"])
    s = tm.add(tm.SessionLayer(), lower, ["a"])
    s = tm.rm(s, lower, ["team:alpha"])
    s = tm.clear(s)
    assert tm.effective(s, lower) == ["team:alpha"]


def test_single_valued_resolves_top_down():
    # Lowest first: defaults, project, user, env, session. The user's value
    # sits above the repository's, so it wins a single-valued key.
    lower = L(user=["client:from-user"], project=["client:from-repo"], env=["z"])
    assert tm.effective(tm.SessionLayer(), lower) == ["client:from-user", "z"]
    lower = L(project=["client:from-repo"], env=["client:from-env"])
    assert tm.effective(tm.SessionLayer(), lower) == ["client:from-env"]
    s = tm.add(tm.SessionLayer(), lower, ["client:from-session"])
    assert tm.effective(s, lower) == ["client:from-session"]
    assert [name for name, _ in L().ordered()] == ["default", "project", "user", "env"]


def test_add_phase_ignores_lower_layer_effort():
    lower = L(user=[E90])
    s = tm.add(tm.SessionLayer(), lower, [P89])
    assert tm.effective(s, lower) == [E90, P89]


def test_invalid_add_refused_whole():
    with pytest.raises(tm.TagRefused) as exc:
        tm.add(tm.SessionLayer(), L(), ["ok", "café"])
    assert exc.value.code == "invalid_tag"


def test_split_tokens_commas_and_spaces():
    assert tm.split_tokens("a, b  c,d") == ["a", "b", "c", "d"]
