"""``tagmodel.add`` names a reserved-key tag it replaces, like the other paths."""

from __future__ import annotations

import pytest

from alr_emit import tagmodel as tm

NOTE = "alr-emit: {key}: holds one value; {new!r} replaces {old!r}\n"


@pytest.mark.parametrize("key", sorted(tm.RESERVED_KEYS))
def test_add_names_the_reserved_tag_it_replaces_once(key, capsys):
    old, new = f"{key}:a", f"{key}:b"
    layer = tm.add(tm.SessionLayer([old]), tm.Layers(), [new])
    assert list(layer.tags) == [new]
    assert capsys.readouterr().err == NOTE.format(key=key, new=new, old=old)


def test_add_of_an_identical_reserved_tag_names_nothing(capsys):
    layer = tm.add(tm.SessionLayer(["task:a"]), tm.Layers(), ["task:a"])
    assert list(layer.tags) == ["task:a"]
    assert capsys.readouterr().err == ""


def test_add_of_a_non_reserved_single_valued_key_is_unchanged(capsys):
    layer = tm.add(tm.SessionLayer(["effort:ACME-26-C-1202"]), tm.Layers(),
                   ["effort:ACME-26-C-1203"])
    assert list(layer.tags) == ["effort:ACME-26-C-1203"]
    assert capsys.readouterr().err == ""


def test_the_existing_later_wins_path_is_unchanged(capsys):
    assert tm.one_value_per_reserved_key(["project:a", "free", "project:b"]) == [
        "free", "project:b"]
    assert capsys.readouterr().err == NOTE.format(key="project", new="project:b",
                                                  old="project:a")
