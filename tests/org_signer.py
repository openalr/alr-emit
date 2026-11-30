"""A synthetic organization signing key for the organization price-book key tests.

Each ``Signer`` generates a fresh Ed25519 key pair when the test runs; the
private half lives only in memory and is never written anywhere. ``public``
is the public key in the form ``price_book_keys`` takes (44 characters of
standard padded base64) and ``sig`` makes a ``.sig`` file's content.
"""

from __future__ import annotations

import base64

from alr_emit.viewer import pricesig
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


class Signer:
    """A synthetic organization signing key, made for one test run only."""

    def __init__(self) -> None:
        self._private = Ed25519PrivateKey.generate()
        raw = self._private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.public = base64.b64encode(raw).decode("ascii")
        self.key_id = pricesig.key_id(self.public)

    def sig(self, body: bytes) -> bytes:
        """The ``.sig`` content for ``body``: padded base64 of the signature and a newline."""
        return base64.b64encode(self._private.sign(body)) + b"\n"
