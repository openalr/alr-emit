"""``alr send --help`` and ``alr export --help`` fit 80 columns."""

from __future__ import annotations

import pytest

from alr_emit.viewer import cli


@pytest.mark.parametrize("command", ["send", "export"])
def test_every_help_line_fits_80_columns(command, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit):
        cli.main([command, "--help"])
    text = capsys.readouterr().out
    assert text.startswith(f"usage: alr {command}")
    wide = [line for line in text.splitlines() if len(line) > 80]
    assert not wide, wide
