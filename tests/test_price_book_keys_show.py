"""``alr prices show`` names the key that signed the book in use.

The built-in key's line is as before; a book signed by the organization key
in the user config is named by that key's configured name and its key id,
never the key text. A stored book is checked again when it is read, so
once the key leaves the config, its book is refused and named. Every key
is generated at run time; every book is synthetic.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import older_price_book
import pytest
from alr_emit import config as cf
from alr_emit.viewer import cli
from org_signer import Signer

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
STORED = "alr-prices-2026-11-12.json"
PRODUCTION_ID = "ef70aea38947ec91"
BUILT_IN_LINE = (f"signing key: {PRODUCTION_ID} (key id: the first 16 hex digits of the "
                 "SHA-256 of the built-in public key's 32 raw bytes)")
STORED_LINE = "source: stored (by alr prices update or alr prices import)"


def org_line(name: str, key_id: str) -> str:
    return (f"signing key: {key_id}, the organization key {name} from your config (key id: "
            "the first 16 hex digits of the SHA-256 of its public key's 32 raw bytes)")


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def configure(*entries: str) -> None:
    user = cf.user_config_path(os.environ)
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("price_book_keys = [" + ", ".join(f'"{e}"' for e in entries) + "]\n",
                    encoding="utf-8")


@pytest.fixture
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    older_price_book.use_older_bundled_book(monkeypatch, {})
    return path


@pytest.fixture
def stored(prices_dir):
    """A stored book signed by a fresh organization key, and that key."""
    signer = Signer()
    (prices_dir / STORED).write_bytes(BOOK)
    (prices_dir / f"{STORED}.sig").write_bytes(signer.sig(BOOK))
    return signer


def test_the_built_in_line_is_unchanged_with_an_organization_key_configured():
    configure(f"acme:{Signer().public}")
    code, out = run("prices", "show")
    assert code == 0, out
    assert out.splitlines()[1:3] == ["source: bundled (shipped with this release)",
                                     BUILT_IN_LINE]


def test_a_stored_book_signed_by_the_organization_key_names_it(stored, prices_dir):
    configure(f"acme:{stored.public}")
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    assert lines[0].startswith("in use: alr-prices/0.2 as of 2026-11-12, ")
    assert lines[0].endswith(f"({prices_dir / STORED})")
    assert lines[1:3] == [STORED_LINE, org_line("acme", stored.key_id)]
    assert stored.public not in out and stored.public[:12] not in out
    assert not [line for line in lines if line.startswith("refused")]


def test_without_the_key_in_the_config_the_stored_book_is_refused(stored, prices_dir):
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    assert "(bundled pricebook.json)" in lines[0]
    assert lines[2] == BUILT_IN_LINE
    refused = [line for line in lines if line.startswith("refused, not in use: ")]
    assert len(refused) == 1 and "its signature is not valid" in refused[0]
    assert refused[0].endswith(f"{STORED})")


def test_another_organization_key_does_not_verify_the_stored_book(stored):
    other = Signer()
    configure(f"beta:{other.public}")
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    assert "(bundled pricebook.json)" in lines[0] and lines[2] == BUILT_IN_LINE
    refused = [line for line in lines if line.startswith("refused, not in use: ")]
    assert len(refused) == 1 and "its signature is not valid" in refused[0]
    assert other.public not in out and stored.public not in out


def test_two_configured_keys_are_refused_and_named_and_neither_verifies(stored):
    other = Signer()
    configure(f"acme:{stored.public}", f"beta:{other.public}")
    code, out = run("prices", "show")
    assert code == 0, out
    lines = out.splitlines()
    assert "(bundled pricebook.json)" in lines[0] and lines[2] == BUILT_IN_LINE
    limit = ("refused, not in use: price_book_keys: refused: 2 organization keys are "
             f"configured (acme (key id {stored.key_id}), beta (key id {other.key_id})); alr "
             "trusts at most 2 price-book keys, the built-in key included, so at most 1 "
             "organization key; none of them is trusted (the built-in key still is)")
    assert limit in lines
    assert stored.public not in out and other.public not in out


def test_a_malformed_entry_is_named_by_show():
    configure("acme:not-a-key")
    lines = run("prices", "show")[1].splitlines()
    assert ("refused, not in use: price_book_keys entry 1 (acme): refused: the key is not "
            "base64") in lines


def test_show_help_names_the_organization_key(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["prices", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert ("its signing key's id (the built-in key, or your organization key by its name)"
            in text)
