"""``alr prices local add|list|rm``: the user's local rates file, written
atomically, 0600, never through a link and never over another user's file.
A value that cannot be a rate is refused and says why.

Everything runs in-process on synthetic files under the test's own directory."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from alr_emit.viewer import cli as viewer_cli
from alr_emit.viewer import local_rates as lr


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The alr home, where the local rates file goes by default."""
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.chdir(tmp_path)
    return tmp_path / "emit"


def _alr(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return viewer_cli.main(list(argv), out=out), out.getvalue()


def test_add_list_rm_round_trip(home):
    code, text = _alr("prices", "local", "add", "acme-large", "--vendor", "acme",
                      "--input", "1", "--output", "4", "--paid")
    path = home / "local-rates.json"
    assert code == 0
    assert text == ("added 1. model acme-large (acme): rate input 1, output 4, cache_read "
                    "none, cache_write none USD per million tokens; paid: you pay this rate\n"
                    f"wrote {path}\n")
    code, text = _alr("prices", "local", "add", "--provider", "xai", "--discount", "12.5")
    assert code == 0 and text.endswith(
        "note: not declared paid, so this entry prices nothing; add it with --paid if this "
        "is the rate you pay\n")
    code, text = _alr("prices", "local", "list")
    assert code == 0
    assert text.splitlines()[:3] == [
        f"local rates file: {path} (yours)",
        "  1. model acme-large (acme): rate input 1, output 4, cache_read none, cache_write "
        "none USD per million tokens; paid: you pay this rate",
        "  2. provider xai: discount 12.5% off the signed book; not declared paid: prices "
        "nothing"]
    code, text = _alr("prices", "local", "rm", "1")
    assert code == 0 and text.startswith("removed 1. model acme-large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc == {"alr_local_rates": 1,
                   "entries": [{"vendor": "xai", "discount_percent": 12.5, "paid": False}]}


def test_list_with_no_file(home):
    code, text = _alr("prices", "local", "list")
    assert code == 0
    assert text == (f"no local rates ({home / 'local-rates.json'} has none); add one with "
                    "alr prices local add\n")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_file_is_written_0600_and_its_directory_0700(home):
    _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid")
    path = home / "local-rates.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(home.stat().st_mode) == 0o700
    assert [p.name for p in home.iterdir()] == ["local-rates.json"]   # no temp file left


@pytest.mark.parametrize("argv, why", [
    (["m", "--input", "-1", "--output", "1"], "input must not be negative"),
    (["m", "--input", "nan", "--output", "1"], "input must be a finite number"),
    (["m", "--input", "inf", "--output", "1"], "input must be a finite number"),
    (["m", "--input", "1e9", "--output", "1"], "input is too large"),
    (["m", "--input", "1"], "give --input and --output"),
    (["m", "--discount", "0"], "more than 0 and at most 100"),
    (["m", "--discount", "150"], "more than 0 and at most 100"),
    (["m", "--discount", "5", "--input", "1"], "a rate or a discount, not both"),
    (["--input", "1", "--output", "1"], "name a MODEL or --provider"),
    (["m", "--provider", "v", "--discount", "5"], "name a MODEL or --provider"),
    (["a" + chr(27) + "]0;x", "--input", "1", "--output", "1"], "holds a space or a control"),
    (["m", "--input", "1", "--output", "1", "--effective-from", "soon"],
     "effective_from must be a date"),
])
def test_a_value_that_cannot_be_a_rate_is_refused_and_says_why(home, capsys, argv, why):
    code, text = _alr("prices", "local", "add", *argv)
    err = capsys.readouterr().err
    assert code != 0 and text == ""
    assert why in err and "nothing changed" in err, err
    assert chr(27) not in err
    assert not (home / "local-rates.json").exists()


def test_an_entry_already_there_is_refused(home, capsys):
    _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid")
    code, _ = _alr("prices", "local", "add", "m", "--input", "2", "--output", "2")
    assert code != 0
    assert "already has this entry (number 1); remove it first with alr prices local rm 1" \
        in capsys.readouterr().err


def test_rm_of_a_number_not_there_is_refused(home, capsys):
    code, _ = _alr("prices", "local", "rm", "3")
    assert code != 0 and "has no entry 3 (it has 0); nothing changed" in capsys.readouterr().err


def test_an_unreadable_file_is_never_overwritten(home, capsys):
    home.mkdir()
    path = home / "local-rates.json"
    path.write_bytes(b"{broken")
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1")
    assert code != 0 and "fix or remove it first, nothing changed" in capsys.readouterr().err
    assert path.read_bytes() == b"{broken"


def test_a_refused_entry_is_kept_and_shown_in_its_place(home):
    home.mkdir()
    path = home / "local-rates.json"
    path.write_text(json.dumps({"alr_local_rates": 1, "entries": [
        {"model": "m", "input": -5, "output": 1}]}), encoding="utf-8")
    _alr("prices", "local", "add", "n", "--input", "1", "--output", "1", "--paid")
    assert len(json.loads(path.read_text(encoding="utf-8"))["entries"]) == 2
    _, text = _alr("prices", "local", "list")
    assert "  1. refused: this entry: input must not be negative" in text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")
def test_the_file_is_never_written_through_a_link(home, tmp_path, capsys):
    home.mkdir()
    target = tmp_path / "victim.json"
    target.write_bytes(b"keep")
    (home / "local-rates.json").symlink_to(target)
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1")
    assert code != 0 and "a link is never followed" in capsys.readouterr().err
    assert target.read_bytes() == b"keep"
    with pytest.raises(lr.LocalRatesError, match="never written through a link"):
        lr.save(home / "local-rates.json", [])
    assert target.read_bytes() == b"keep"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")
def test_the_directory_is_never_a_link(home, tmp_path, capsys):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    home.symlink_to(elsewhere)
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1")
    assert code != 0 and "is a link" in capsys.readouterr().err
    assert list(elsewhere.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX owners")
def test_another_users_file_is_never_replaced(home, monkeypatch):
    home.mkdir()
    path = home / "local-rates.json"
    path.write_text(json.dumps({"alr_local_rates": 1, "entries": []}), encoding="utf-8")
    monkeypatch.setattr(os, "geteuid", lambda: path.stat().st_uid + 1)
    with pytest.raises(lr.LocalRatesError, match="belongs to another user"):
        lr.save(path, [])


def test_the_config_names_the_file(home, tmp_path):
    cfg = tmp_path / "cfg" / "openalr"
    cfg.mkdir(parents=True)
    mine = tmp_path / "mine.json"
    (cfg / "config.toml").write_text(f"local_rates = '{mine}'\n", encoding="utf-8")
    _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid")
    assert mine.is_file() and not (home / "local-rates.json").exists()
    assert Path(lr.user_rates_path()) == mine


def test_a_relative_local_rates_is_refused_and_nothing_is_written(home, tmp_path, capsys):
    cfg = tmp_path / "cfg" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text("local_rates = 'my-rates.json'\n", encoding="utf-8")
    code, _ = _alr("prices", "local", "add", "m", "--input", "1", "--output", "1", "--paid")
    assert code == 1
    assert ("local_rates = 'my-rates.json' in the user config must be an absolute path"
            in capsys.readouterr().err)
    assert not (tmp_path / "my-rates.json").exists() and not (home / "local-rates.json").exists()
    code, text = _alr("prices", "local", "list")
    assert code == 0
    assert text.splitlines() == [
        "refused, not in use: local_rates = 'my-rates.json' in the user config must be "
        "an absolute path, or one that starts with ~/ (your HOME), never relative to the "
        "directory alr runs in; no local rates file is read for it"]
