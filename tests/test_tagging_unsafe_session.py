"""A record whose session id is not a safe file name is stamped with the
lower layers only, as a record with no session id is: no failure note, and
no session state opened or made for it."""

from __future__ import annotations

import pytest

from alr_emit import taghook

UNSAFE = ["x\r\ny", "C:x", "a" * 129, "sess-café"]


@pytest.fixture
def lower_tags(monkeypatch, tmp_path):
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ALR_TAGS", "from-env")
    return tmp_path


@pytest.mark.parametrize("sid", UNSAFE)
def test_tags_now_takes_the_lower_layers_without_a_note(lower_tags, capsys, sid):
    assert taghook.tags_now("claude-code", sid) == ["from-env"]
    assert "tagging failed" not in capsys.readouterr().err
    assert not (lower_tags / "state").exists() or not any((lower_tags / "state").rglob("state.json"))


@pytest.mark.parametrize("sid", UNSAFE)
def test_a_turn_stamp_takes_the_lower_layers_without_a_note(lower_tags, capsys, sid):
    stamp = taghook.turn_stamp("claude-code", sid, 1)
    assert stamp.tags == ["from-env"] and stamp.basis == "emit"
    assert "tagging failed" not in capsys.readouterr().err


@pytest.mark.parametrize("sid", UNSAFE)
def test_tags_at_takes_the_lower_layers_without_a_note(lower_tags, capsys, sid):
    assert taghook.tags_at("claude-code", sid, "2026-01-01T00:00:00Z") == ["from-env"]
    assert "tagging failed" not in capsys.readouterr().err
