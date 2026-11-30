"""Grok TUI: ``is_subagent`` is public, exported, and the old private name stays an alias."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alr_emit.adapters import grok_tui
from alr_emit.adapters.grok_tui import is_subagent


def _session(tmp_path: Path, summary: object | None) -> Path:
    sess = tmp_path / "sess"
    sess.mkdir()
    if summary is not None:
        (sess / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return sess


@pytest.mark.parametrize(("summary", "want"), [
    ({"session_kind": "subagent"}, True),
    ({"session_kind": "main"}, False),
    ({}, False),
    (["session_kind", "subagent"], False),
    (None, False),
], ids=["subagent", "other-kind", "no-kind", "not-an-object", "no-summary"])
def test_is_subagent_reads_the_session_kind(tmp_path, summary, want):
    assert is_subagent(_session(tmp_path, summary)) is want


def test_an_unreadable_summary_is_not_a_subagent(tmp_path):
    sess = _session(tmp_path, None)
    (sess / "summary.json").write_text("{not json", encoding="utf-8")
    assert is_subagent(sess) is False


def test_the_public_name_is_exported_and_the_private_one_is_an_alias():
    assert "is_subagent" in grok_tui.__all__
    assert grok_tui._is_subagent is is_subagent
    assert is_subagent.__doc__
