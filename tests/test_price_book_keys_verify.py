"""An organization key is ADDED to what verifies a price book; the built-in key never changes.

``orgkeys.verify_book`` runs the built-in check (``pricesig.verify_book``)
first and unchanged, then the one organization key from the user config.
The built-in key set (``pricesig.TRUSTED_KEYS``) is never touched, the
bundled book still verifies with the built-in key, and a book signed by
any key that is neither is refused. Every key here is generated at run
time, and every book is synthetic (the format's test vector).
"""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path

import pytest
from alr_emit import config as cf
from alr_emit.viewer import orgkeys, pricebook, pricesig
from org_signer import Signer

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
ALPHABET = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _configure(*entries: str) -> Path:
    user = cf.user_config_path(os.environ)
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("price_book_keys = [" + ", ".join(f'"{e}"' for e in entries) + "]\n",
                    encoding="utf-8")
    return user


def _bundled() -> tuple[bytes, bytes]:
    here = resources.files("alr_emit.viewer")
    return (here.joinpath(pricebook.BUNDLED).read_bytes(),
            here.joinpath(pricebook.BUNDLED + ".sig").read_bytes())


@pytest.fixture
def org():
    signer = Signer()
    _configure(f"acme:{signer.public}")
    return signer


def test_the_built_in_key_set_never_changes(org):
    assert pricesig.TRUSTED_KEYS == (pricesig.PRODUCTION_KEY,)
    assert pricesig.MAX_KEYS == 2
    orgkeys.verify_book(BOOK, org.sig(BOOK), "b")
    assert pricesig.TRUSTED_KEYS == (pricesig.PRODUCTION_KEY,)
    # the built-in check alone still refuses the organization's book
    with pytest.raises(pricesig.SignatureError, match="built into this release"):
        pricesig.verify_book(BOOK, org.sig(BOOK), "b")


@pytest.mark.parametrize("configured", [False, True])
def test_the_bundled_book_still_verifies_with_the_built_in_key(configured):
    if configured:
        _configure(f"acme:{Signer().public}")
    body, sig = _bundled()
    assert orgkeys.verify_book(body, sig, "bundled") == pricesig.PRODUCTION_KEY
    assert pricesig.verify_book(body, sig, "bundled") == pricesig.PRODUCTION_KEY


def test_a_book_signed_by_the_configured_organization_key_verifies(org):
    assert orgkeys.verify_book(BOOK, org.sig(BOOK), "b") == org.public


def test_a_forged_signature_is_refused_naming_the_keys_not_their_text(org):
    forger = Signer()
    with pytest.raises(pricesig.SignatureError) as caught:
        orgkeys.verify_book(BOOK, forger.sig(BOOK), "b")
    assert str(caught.value) == (
        "b: the signature does not verify with the price-book key built into this release, "
        f"nor with the organization key in your config (acme (key id "
        f"{pricesig.key_id(org.public)}))")
    assert org.public not in str(caught.value) and forger.public not in str(caught.value)


def test_a_tampered_book_is_refused(org):
    sig = org.sig(BOOK)
    with pytest.raises(pricesig.SignatureError, match="does not verify"):
        orgkeys.verify_book(BOOK + b"\n", sig, "b")


def test_with_no_organization_key_the_refusal_is_the_built_in_one():
    signer = Signer()
    with pytest.raises(pricesig.SignatureError) as caught:
        orgkeys.verify_book(BOOK, signer.sig(BOOK), "b")
    assert str(caught.value) == ("b: the signature does not verify with the price-book key "
                                 "built into this release")


def test_two_configured_keys_trust_neither(org):
    other = Signer()
    _configure(f"acme:{org.public}", f"beta:{other.public}")
    for signer in (org, other):
        with pytest.raises(pricesig.SignatureError, match="built into this release$"):
            orgkeys.verify_book(BOOK, signer.sig(BOOK), "b")
    body, sig = _bundled()
    assert orgkeys.verify_book(body, sig, "bundled") == pricesig.PRODUCTION_KEY


def test_a_repository_key_never_verifies(tmp_path, monkeypatch, org):
    """A key in a project file, trusted or not, is not read: only the user config is."""
    repo_signer = Signer()
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    (clone / ".alr" / "config.toml").write_text(
        f'price_book_keys = ["repo:{repo_signer.public}"]\n', encoding="utf-8")
    user = cf.user_config_path(os.environ)
    user.write_text(user.read_text(encoding="utf-8") + 'repo_settings = "trusted"\n',
                    encoding="utf-8")
    monkeypatch.chdir(clone)
    with pytest.raises(pricesig.SignatureError, match="does not verify"):
        orgkeys.verify_book(BOOK, repo_signer.sig(BOOK), "b")
    assert orgkeys.verify_book(BOOK, org.sig(BOOK), "b") == org.public


@pytest.mark.parametrize("case", ["book too large", "sig too large", "sig malformed",
                                  "sig not canonical", "no usable built-in key",
                                  "too many built-in keys"])
def test_the_built_in_refusals_stand_unchanged(org, monkeypatch, case):
    """A refusal before the signature is tried is the built-in one, whatever key is configured."""
    body, sig = BOOK, org.sig(BOOK)
    if case == "book too large":
        monkeypatch.setattr(pricesig, "PRICE_BOOK_MAX_BYTES", len(BOOK) - 1)
    elif case == "sig too large":
        sig = sig + b" " * len(BOOK)
        monkeypatch.setattr(pricesig, "PRICE_SIG_MAX_BYTES", len(BOOK))
    elif case == "sig malformed":
        sig = sig.rstrip(b"\n").rstrip(b"=") + b"\n"
    elif case == "sig not canonical":
        # the last character before "==" carries 4 unused bits; setting one is not canonical
        text = bytearray(sig.rstrip(b"\n"))
        text[85] = ALPHABET[ALPHABET.index(text[85]) | 1]
        sig = bytes(text)
    elif case == "no usable built-in key":
        monkeypatch.setattr(pricesig, "TRUSTED_KEYS", ("not-a-key",))
    else:
        monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (pricesig.PRODUCTION_KEY,) * 3)
    with pytest.raises(pricesig.SignatureError) as built_in:
        pricesig.verify_book(body, sig, "b")
    with pytest.raises(pricesig.SignatureError) as ours:
        orgkeys.verify_book(body, sig, "b")
    assert str(ours.value) == str(built_in.value)


def test_an_organization_key_is_tried_only_after_the_built_in_key(org, monkeypatch):
    order = []
    real = pricesig.verify_book
    monkeypatch.setattr(pricesig, "verify_book",
                        lambda *a: (order.append("built-in"), real(*a))[1])
    real_ed = orgkeys.ed25519.verify
    monkeypatch.setattr(orgkeys.ed25519, "verify",
                        lambda *a: (order.append("organization"), real_ed(*a))[1])
    orgkeys.verify_book(BOOK, org.sig(BOOK), "b")
    assert order[0] == "built-in" and order[-1] == "organization"
