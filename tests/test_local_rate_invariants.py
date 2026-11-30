"""The money rules of local rates across both files and hostile input.

Your own entry for a model wins over a trusted repository's; a repository
alone never supplies a rate without your trust record and your declaration;
a hostile name in a local rates file never reaches the terminal raw; and the
signed book's own figures and lines never move.

Every record and file here is synthetic, under the test's own directory."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit.viewer import cli
from alr_emit.viewer import local_rates as lr

from test_local_rate_figures import BOOK, PAID_RATE, _rec


@pytest.fixture(params=["this python", "stdlib-free reader"])
def reader(request, monkeypatch):
    """Each test twice: this interpreter's TOML reader, and the stdlib-free
    reader Python 3.10 uses (forced here on any Python)."""
    if request.param == "stdlib-free reader":
        monkeypatch.setattr(cf, "_tomllib", None)
    return request.param


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    records = tmp_path / "records.jsonl"
    records.write_text(json.dumps(_rec(1, "metered")) + "\n", encoding="utf-8")
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    rates = clone / "rates.json"
    rates.write_text(json.dumps({"alr_local_rates": 1, "entries": [
        {**PAID_RATE, "input": 0.25, "output": 2.5}]}), encoding="utf-8")
    proj = clone / ".alr" / "config.toml"
    proj.write_text(f"rates_file = 'rates.json'\nrates_sha256 = "
                    f"'{cf.file_sha256(rates.read_bytes())}'\n", encoding="utf-8")
    real = str(proj.resolve())
    user = tmp_path / "cfg" / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_text("project_rates_paid = true\n[trusted_projects]\n"
                    f"{cf.trust_key(real)} = ['{real}', '{cf.file_sha256(proj.read_bytes())}', "
                    "'2026-11-20T00:00:00Z']\n", encoding="utf-8")
    monkeypatch.chdir(clone)
    return records, book, tmp_path / "emit" / "local-rates.json"


def _total(records: Path, book: Path) -> dict:
    out = io.StringIO()
    assert cli.main(["summary", "--json", "--price-book", str(book), str(records)], out=out) == 0
    return json.loads(out.getvalue())["total"]


def test_the_repositorys_rate_applies_and_yours_wins_over_it(world, reader):
    records, book, local = world
    assert _total(records, book)["local_rate"]["cost_usd"] == pytest.approx(0.5)
    local.parent.mkdir(parents=True)
    local.write_text(json.dumps({"alr_local_rates": 1, "entries": [PAID_RATE]}),
                     encoding="utf-8")
    total = _total(records, book)
    assert total["local_rate"]["cost_usd"] == pytest.approx(1.0)
    assert total["local_rate"]["pricing_versions"] == [
        f"local-rates:{cf.file_sha256(local.read_bytes())} ({local.name})"]


def test_an_edited_repository_rates_file_stops_applying(world, reader):
    records, book, _ = world
    rates = Path.cwd() / "rates.json"
    rates.write_text(json.dumps({"alr_local_rates": 1, "entries": [
        {**PAID_RATE, "input": 0.0, "output": 0.0}]}), encoding="utf-8")
    assert "local_rate" not in _total(records, book)


def test_a_hostile_name_never_reaches_the_terminal_raw(world, tmp_path):
    _, book, local = world
    local.parent.mkdir(parents=True)
    hostile = "m" + chr(0x1B) + "]0;owned" + chr(7)
    local.write_text(json.dumps({"alr_local_rates": 1, "entries": [
        {**PAID_RATE, "model": hostile}, {"model": "x", "input": 1, "output": 1,
                                          chr(0x202E) + "key": 1}]}), encoding="utf-8")
    for argv in (["prices", "show", "--price-book", str(book)], ["prices", "local", "list"]):
        out = io.StringIO()
        cli.main(argv, out=out)
        text = out.getvalue()
        assert chr(0x1B) not in text and chr(7) not in text and chr(0x202E) not in text, argv
        assert "holds a space or a control character" in text


def test_the_signed_books_lines_never_move(world):
    _, book, local = world
    def show() -> list[str]:
        out = io.StringIO()
        cli.main(["prices", "show", "--price-book", str(book)], out=out)
        return [line for line in out.getvalue().splitlines() if not line.startswith(
            ("local rates", "  "))]
    os.chdir(local.parent.parent)            # away from the repository
    before = show()
    local.parent.mkdir(parents=True)
    local.write_text(json.dumps({"alr_local_rates": 1, "entries": [PAID_RATE]}),
                     encoding="utf-8")
    assert show() == before
    assert lr.load().files and before[0].startswith("in use: alr-prices/0.1 as of 2026-10-01")
