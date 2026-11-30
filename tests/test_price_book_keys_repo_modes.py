"""``price_book_keys`` in a repository's project file under ``repo_settings``
"off" and "ask" with no ``alr trust`` record: no organization key is trusted,
and no organization key verifies a book, under both TOML readers.

The keys and the book are generated here at run time (synthetic); nothing is
signed with a committed key. Skipped where the organization keys are not on
this base."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest

orgkeys = pytest.importorskip("alr_emit.viewer.orgkeys",
                              reason="price_book_keys not on this base")

from alr_emit import config as cf
from alr_emit.viewer import pricesig

BOOK = b'{"synthetic": "price book", "entries": []}\n'


def _key_pair() -> tuple[str, bytes]:
    """(a fresh public key as 44 characters of base64, a ``.sig`` for BOOK made
    with its private half, which is then discarded)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return (base64.b64encode(raw).decode("ascii"),
            base64.b64encode(private.sign(BOOK)) + b"\n")


@pytest.fixture(params=["this python", "stdlib-free reader"])
def reader(request, monkeypatch):
    """Each test twice: with this interpreter's TOML reader, and with the
    stdlib-free reader Python 3.10 uses (forced here on any Python)."""
    if request.param == "stdlib-free reader":
        monkeypatch.setattr(cf, "_tomllib", None)
    return request.param


@pytest.fixture
def where(tmp_path, monkeypatch):
    """(env, clone, user config path, project file path)."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    monkeypatch.chdir(clone)
    return env, clone, user, clone / ".alr" / "config.toml"


@pytest.mark.parametrize("mode, state", [("off", cf.TRUST_OFF), ("ask", cf.TRUST_UNTRUSTED)])
def test_a_repository_key_is_never_trusted_without_a_trust_record(where, reader, mode, state):
    env, clone, user, proj = where
    key, sig = _key_pair()
    user.write_text(f'repo_settings = "{mode}"\n', encoding="utf-8")
    proj.write_text(f'price_book_keys = ["repo:{key}"]\nproject = "repo-proj"\n',
                    encoding="utf-8")
    c = cf.load_config(clone, env)
    assert c.project_trust == state
    assert c.values["project"] == ""                          # the file is not applied
    assert (c.values["price_book_keys"], c.sources["price_book_keys"]) == ([], "default")
    org = orgkeys.configured(env)
    assert org.keys == ()
    for given in (org, None):
        with pytest.raises(pricesig.SignatureError):
            orgkeys.verify_book(BOOK, sig, "synthetic-book.json", given)


def test_the_same_key_from_the_user_config_does_verify_the_book(where, reader):
    """The control: the signature is good, so the refusals above are the mode's."""
    env, _clone, user, _proj = where
    key, sig = _key_pair()
    user.write_text(f'price_book_keys = ["acme:{key}"]\n', encoding="utf-8")
    assert orgkeys.verify_book(BOOK, sig, "synthetic-book.json",
                               orgkeys.configured(env)) == key
