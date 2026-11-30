"""The help text and the README describe signed, https-only price books."""

from __future__ import annotations

import io
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

from alr_emit.viewer import cli, pricebook

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")


def _help(capsys, *argv):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([*argv, "--help"])
    return " ".join(capsys.readouterr().out.split())


def test_prices_help_describes_update_import_and_price_book(capsys):
    text = _help(capsys, "prices")
    for phrase in ("over https only", "detached signature (URL.sig)", "'import' stores one",
                   "(FILE.sig)", "signature verifies with the key built into this release",
                   "--price-book FILE", "never stored"):
        assert phrase in text, phrase
    assert "{show,update,import,reset,local}" in text


def test_prices_help_and_readme_say_newer_than_and_name_the_redirect_rule(capsys):
    """An equal book is already current and is not stored, so the rule is "newer than"."""
    text = _help(capsys, "prices")
    flat = " ".join(README.split())
    for where in (text, flat):
        assert "newer than the one in use (an equal book is already current and is not " \
               "stored)" in where
        assert "not older than" not in where
    assert ("A redirect is followed only to the same host and port over `https`; a redirect "
            "to another host is refused before it is followed.") in flat


def test_prices_update_and_import_help(capsys):
    text = _help(capsys, "prices", "update")
    assert "https URL of the book; its signature is URL.sig" in text
    text = _help(capsys, "prices", "import")
    assert "FILE" in text and "--sig SIGFILE" in text and "(default: FILE.sig)" in text


def test_the_module_usage_lists_import():
    assert "alr prices import FILE [--sig SIGFILE]" in cli.__doc__
    assert "https only, signed books" in cli.__doc__


def test_readme_names_every_price_book_version_read():
    flat = " ".join(README.split())
    assert ("from an `alr-prices/0.3` or `alr-prices/0.2` price book (or an older "
            "`alr-prices/0.1` one;") in flat
    assert pricebook.PRICES_SCHEMA_META == "alr-prices/0.3"


def test_readme_describes_the_signed_https_update_and_import():
    flat = " ".join(README.split())
    assert "https://prices.openalr.org/prices/v2/latest.json.gz" in flat
    assert "prices/v1/latest.json" not in flat
    assert "Only `https` is fetched" in flat
    assert "signed (Ed25519) by the key built into this release" in flat
    assert "`alr prices import FILE [--sig SIGFILE]`" in flat
    assert "An unsigned or wrongly signed file is refused." in flat
    assert "need not be signed and is never stored" in flat
    assert "alr prices import FILE " in README                  # the command list
    section = flat[flat.index("`alr prices update` fetches from a URL"):]
    section = section[:section.index("`alr grade` and `alr tag` refuse")]
    assert not re.search(r"\.sha256", section)


def test_readme_and_notes_name_the_fetch_deadline_the_code_has():
    from alr_emit.viewer import prices_update
    flat = " ".join(README.split())
    assert (f"deadline of {prices_update.FETCH_DEADLINE_S} seconds (`FETCH_DEADLINE_S`)") in flat
    notes = " ".join((Path(__file__).resolve().parents[1] / "RELEASE-rc-0.1i.md").read_text(encoding="utf-8").split())
    assert (f"{prices_update.FETCH_DEADLINE_S}-second wall-clock deadline "
            "(`FETCH_DEADLINE_S`)") in notes
    # the deadline bounds the whole exchange, not only the reads of the body
    for text in (flat, notes):
        assert "(`FETCH_DEADLINE_S`) over the whole exchange" in text
        assert f"{prices_update.TIMEOUT_S}-second timeout (`TIMEOUT_S`)" in text
        assert "chunk-size lines and trailers" in text
        assert "checked between" not in text


API_EQUIVALENT_RULE = ("An `api-equivalent` figure is valued at API list prices, so a local "
                       "rate never changes it.")


def test_readme_and_help_say_the_api_equivalent_rule_once(capsys):
    flat = " ".join(README.split())
    assert flat.count(API_EQUIVALENT_RULE) == 1
    # argparse wraps at a hyphen ("api-" then "equivalent"), so the help is compared
    # with its spaces taken out.
    plain = "".join(API_EQUIVALENT_RULE.replace("`", "").split())
    assert plain in "".join(_help(capsys, "prices").split())
    assert plain in "".join(_help(capsys, "prices", "local").split())
    assert ("an api-equivalent figure is valued at API list prices, so a local rate never "
            "changes it") in " ".join(cli.__doc__.split())


def test_readme_names_dry_run_reset_local_and_the_two_show_lines(capsys):
    flat = " ".join(README.split())
    for phrase in ("alr prices update --dry-run", "alr prices reset ",
                   "alr prices local add MODEL", "alr prices local list ",
                   "`alr prices update --dry-run` fetches and checks a book exactly as "
                   "`update` does", "`alr prices reset` removes the stored books",
                   "`source:`", "`signing key:`", "`alr prices local rm N`",
                   "a relative path is refused",
                   "`local-rates:<the file's SHA-256> (<its file name>)`",
                   "`alr check` names the rates file in use"):
        assert phrase in flat, phrase
    text = "".join(_help(capsys, "prices").split())      # wrapped at hyphens too
    for phrase in ("'update --dry-run'", "'reset' removes the stored books",
                   "'show' names the book in use, its source and its signing key",
                   "'local' keeps your own rates"):
        assert "".join(phrase.split()) in text, phrase


def _blocks() -> list[str]:
    """The README's fenced blocks, each as its lines between the fences."""
    blocks: list[str] = []
    current: list[str] | None = None
    for line in README.splitlines(keepends=True):
        if line.startswith("```"):
            if current is None:
                current = []
            else:
                blocks.append("".join(current))
                current = None
        elif current is not None:
            current.append(line)
    return blocks


@pytest.fixture
def synthetic_home(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("ALR_", "XDG_")):
            monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    return home


def _alr(home: Path, *argv: str) -> str:
    out = io.StringIO()
    assert cli.main(list(argv), out=out) == 0
    return out.getvalue().replace(str(home), "~")


def test_the_readme_show_lines_are_real_output(synthetic_home):
    text = _alr(synthetic_home, "prices", "show")
    block = next(b for b in _blocks() if b.startswith("source: bundled"))
    for line in block.splitlines():
        assert line + "\n" in text, line


@pytest.mark.skipif(sys.platform == "win32", reason="the README shows POSIX paths")
def test_the_readme_local_rates_example_is_real_output(synthetic_home):
    block = next(b for b in _blocks() if b.startswith("$ alr prices local add"))
    expected, got = [], []
    for chunk in block.split("$ alr ")[1:]:
        command, _, output = chunk.partition("\n")
        expected.append(output)
        got.append(_alr(synthetic_home, *shlex.split(command)))
    assert got == expected


def test_readme_and_the_release_notes_name_the_three_price_book_limits_and_the_gzip_book():
    from alr_emit.viewer import pricesig

    flat = " ".join(README.split())
    notes = " ".join((Path(__file__).resolve().parents[1] / "RELEASE-rc-0.1i.md")
                     .read_text(encoding="utf-8").split())
    for name in ("PRICE_BOOK_MAX_DOWNLOAD_BYTES", "PRICE_BOOK_MAX_BYTES", "PRICE_SIG_MAX_BYTES"):
        assert f"`{name}`" in flat and f"`{name}`" in notes, name
        assert hasattr(pricesig, name)
    for figure in (pricesig.PRICE_BOOK_MAX_DOWNLOAD_BYTES, pricesig.PRICE_BOOK_MAX_BYTES,
                   pricesig.PRICE_SIG_MAX_BYTES):
        assert f"{figure} bytes" in flat, figure
    assert "1 MiB. The book must be signed" not in flat
    assert "told from a plain one by its first bytes" in flat
    assert "`alr prices update` fetches the gzip book" in notes
    assert "now fetches" not in notes


def test_known_limits_name_the_lookup_gap_and_not_a_multi_address_one_in_readme_and_notes():
    """The deadline can be passed by the host-name lookup (no time limit) only: each connect
    attempt to a host with several addresses gets the time left as it starts; both say so, 1:1."""
    root = Path(__file__).resolve().parents[1]
    notes = (root / "RELEASE-rc-0.1i.md").read_text(encoding="utf-8")
    pieces = ("can be passed in one case: the host-name lookup has no time limit",
              "a slow lookup can run past `FETCH_DEADLINE_S`",
              "A host with several addresses does not pass it: each connect attempt gets the "
              "20-second timeout (`TIMEOUT_S`) or the time left as it starts")
    gone = ("gives each connect attempt the same 20-second timeout", "Either can run past",
            "the figure the first did")
    readme_limits = " ".join(README.split("\n## Known limitations\n", 1)[1].split("\n## ", 1)[0].split())
    notes_limits = " ".join(notes.split("\n## Known limits\n", 1)[1].split("\n## ", 1)[0].split())
    for text in (readme_limits, notes_limits):
        for piece in pieces:
            assert piece in text, piece
    for name in ("README.md", "RELEASE-rc-0.1i.md"):
        whole = " ".join((root / name).read_text(encoding="utf-8").split())
        for piece in gone:
            assert piece not in whole, (name, piece)


def test_the_module_docstring_does_not_promise_an_exact_deadline():
    from alr_emit.viewer import prices_update
    doc = " ".join(prices_update.__doc__.split())
    assert "the host-name lookup has no time limit" in doc
    assert "can run past the deadline" in doc
    assert "connect to last byte" not in doc
