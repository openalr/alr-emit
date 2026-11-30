"""``alr summary --help`` fits 80 columns and still names every ``--by`` choice."""

from __future__ import annotations

import pytest

from alr_emit.viewer import cli
from alr_emit.viewer.summary import DIMENSIONS


def _help(capsys, monkeypatch) -> str:
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit):
        cli.main(["summary", "--help"])
    return capsys.readouterr().out


def test_the_usage_line_fits_80_columns(capsys, monkeypatch):
    text = _help(capsys, monkeypatch)
    usage = text.split("\n\n", 1)[0]
    assert usage.startswith("usage: alr summary")
    assert max(len(line) for line in usage.splitlines()) <= 80, usage
    assert "[--by KEY]" in usage


def test_the_help_still_names_every_choice(capsys, monkeypatch):
    text = " ".join(_help(capsys, monkeypatch).split())
    assert f"what to group by: {', '.join(DIMENSIONS)} (default: day)" in text


def test_a_bad_choice_is_still_refused(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit):
        cli.main(["summary", "--by", "nonsense"])
    assert "invalid choice" in capsys.readouterr().err
