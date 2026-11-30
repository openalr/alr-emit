"""``alr prices import`` and ``alr prices update`` with an organization key.

A book signed by the organization key in the user config is imported,
shown with that key's name and id, and updated by a newer book the same
key signed. A book signed by any other key (a forged signature) is refused
as today, and nothing is stored. Two configured keys, a key from a
repository or from the environment trust nothing beyond the built-in key.
The fetch is a table of served files (no network); every key is generated
at run time and every book is synthetic.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import older_price_book
import pytest
from alr_emit import config as cf
from alr_emit.viewer import cli, prices_update
from org_signer import Signer

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()                 # as of 2026-11-12
NEWER = json.dumps(older_price_book.book_data("2026-11-20")).encode("utf-8")
URL = "https://prices.example.invalid/prices/v2/latest.json"
NOT_VERIFIED = "the signature does not verify with the price-book key built into this release"


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def configure(*entries: str, extra: str = "") -> None:
    user = cf.user_config_path(os.environ)
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("price_book_keys = [" + ", ".join(f'"{e}"' for e in entries) + "]\n"
                    + extra, encoding="utf-8")


@pytest.fixture
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    monkeypatch.delenv("ALR_EMIT_PRICES_URL", raising=False)
    older_price_book.use_older_bundled_book(monkeypatch, {})
    return path


@pytest.fixture
def served(monkeypatch):
    table: dict[str, bytes] = {}

    def fake_fetch(url, limit=None):
        prices_update.check_url(url)
        if url not in table:
            raise prices_update.UpdateRefused(f"could not fetch {url} (HTTP Error 404)")
        return table[url]

    monkeypatch.setattr(prices_update, "fetch", fake_fetch)
    return table


@pytest.fixture
def org():
    signer = Signer()
    configure(f"acme:{signer.public}")
    return signer


def _files(tmp_path, body: bytes, sig: bytes) -> Path:
    path = tmp_path / "book.json"
    path.write_bytes(body)
    Path(f"{path}.sig").write_bytes(sig)
    return path


def _stored(prices_dir) -> list[str]:
    return sorted(p.name for p in prices_dir.iterdir()) if prices_dir.exists() else []


def _org_line(signer) -> str:
    return (f"signing key: {signer.key_id}, the organization key acme from your config "
            "(key id: the first 16 hex digits of the SHA-256 of its public key's 32 raw bytes)")


# ------------------------------------------------------------ accepted, shown, updated

def test_an_organization_signed_book_imports_shows_its_key_and_updates(
        org, prices_dir, served, tmp_path):
    path = _files(tmp_path, BOOK, org.sig(BOOK))
    code, out = run("prices", "import", str(path))
    assert code == 0, out
    assert "stored the price book as of 2026-11-12" in out
    assert _stored(prices_dir) == ["alr-prices-2026-11-12.json", "alr-prices-2026-11-12.json.sig"]
    lines = run("prices", "show")[1].splitlines()
    assert lines[0].startswith("in use: alr-prices/0.2 as of 2026-11-12, ")
    assert lines[2] == _org_line(org)
    # a newer book the same key signed, fetched by update
    served[URL], served[URL + ".sig"] = NEWER, org.sig(NEWER)
    code, out = run("prices", "update", "--dry-run", "--url", URL)
    assert code == 0 and "would be stored" in out
    code, out = run("prices", "update", "--url", URL)
    assert code == 0 and "stored the price book as of 2026-11-20" in out, out
    lines = run("prices", "show")[1].splitlines()
    assert lines[0].startswith("in use: alr-prices/0.2 as of 2026-11-20, ")
    assert lines[2] == _org_line(org)
    assert org.public not in out


# ------------------------------------------------------------ refused as today

def test_a_forged_signature_is_refused_by_import_and_nothing_is_stored(
        org, prices_dir, tmp_path, capsys):
    forger = Signer()
    path = _files(tmp_path, BOOK, forger.sig(BOOK))
    code, _ = run("prices", "import", str(path))
    err = capsys.readouterr().err
    assert code != 0 and _stored(prices_dir) == []
    assert (f"{NOT_VERIFIED}, nor with the organization key in your config (acme (key id "
            f"{org.key_id}))") in err
    assert "nothing stored" in err and forger.public not in err and org.public not in err


def test_a_forged_signature_is_refused_by_update_and_nothing_is_stored(
        org, prices_dir, served, capsys):
    served[URL], served[URL + ".sig"] = NEWER, Signer().sig(NEWER)
    code, _ = run("prices", "update", "--url", URL)
    err = capsys.readouterr().err
    assert code != 0 and _stored(prices_dir) == []
    assert NOT_VERIFIED in err and "nor with the organization key" in err


def test_without_an_organization_key_the_refusal_is_today_s(prices_dir, tmp_path, capsys):
    signer = Signer()
    path = _files(tmp_path, BOOK, signer.sig(BOOK))
    code, _ = run("prices", "import", str(path))
    err = capsys.readouterr().err
    assert code != 0 and _stored(prices_dir) == []
    assert f"{NOT_VERIFIED}; " in err and "the organization key" not in err


def test_two_configured_keys_trust_neither_for_import(prices_dir, tmp_path, capsys):
    first, second = Signer(), Signer()
    configure(f"acme:{first.public}", f"beta:{second.public}")
    for signer in (first, second):
        path = _files(tmp_path, BOOK, signer.sig(BOOK))
        code, _ = run("prices", "import", str(path))
        err = capsys.readouterr().err
        assert code != 0 and f"{NOT_VERIFIED}; " in err
    assert _stored(prices_dir) == []


def test_a_repository_key_never_lets_a_book_in(prices_dir, tmp_path, monkeypatch, capsys):
    repo_signer = Signer()
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    (clone / ".alr" / "config.toml").write_text(
        f'price_book_keys = ["repo:{repo_signer.public}"]\n', encoding="utf-8")
    configure(extra='repo_settings = "trusted"\n')
    monkeypatch.chdir(clone)
    path = _files(tmp_path, BOOK, repo_signer.sig(BOOK))
    code, _ = run("prices", "import", str(path))
    assert code != 0 and _stored(prices_dir) == []
    assert NOT_VERIFIED in capsys.readouterr().err


def test_an_environment_key_never_lets_a_book_in(prices_dir, tmp_path, monkeypatch, capsys):
    signer = Signer()
    monkeypatch.setenv("ALR_PRICE_BOOK_KEYS", f"acme:{signer.public}")
    path = _files(tmp_path, BOOK, signer.sig(BOOK))
    code, _ = run("prices", "import", str(path))
    assert code != 0 and _stored(prices_dir) == []
    assert NOT_VERIFIED in capsys.readouterr().err


def test_a_stored_organization_book_is_dropped_when_its_key_leaves_the_config(
        org, prices_dir, tmp_path):
    assert run("prices", "import", str(_files(tmp_path, BOOK, org.sig(BOOK))))[0] == 0
    configure()
    lines = run("prices", "show")[1].splitlines()
    assert "(bundled pricebook.json)" in lines[0]
    assert any(line.startswith("refused, not in use: stored price book skipped, its "
                               "signature is not valid") for line in lines)


def test_the_help_names_the_organization_key(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["prices", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert ("verifies with the key built into this release (or the one organization key "
            "your own user config trusts, price_book_keys)") in text
