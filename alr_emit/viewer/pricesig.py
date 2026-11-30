"""A price book's detached signature: the built-in keys and the check.

A signed book comes with a ``.sig`` file: the RFC 4648 standard base64
of the 64-byte Ed25519 signature over the book's exact bytes, padded (88
characters), optionally followed by one newline. Anything else in it is
refused. The signature is checked against each key built into the
package (at most two, so a key can be rotated across two releases); the
book is accepted if any of them verifies it. No flag, variable or file
adds a trusted key: an unsigned book is used per run with
``--price-book FILE``.

A key's id (``key_id``, shown by ``alr prices show``) is the first 16
lowercase hex digits of the SHA-256 of the key's 32 raw bytes (the
base64 text decoded), so two releases that carry the same key show the
same id.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re

from alr_emit.viewer import ed25519

# The production public key: the raw 32-byte Ed25519 key in standard base64 (44 characters).
# Only the public key is here; the book is signed where it is published.
PRODUCTION_KEY = "ezrKVhSePOyyCp9slkN+P8HHk03hAebP4+GfM0eJqpU="
TRUSTED_KEYS: tuple[str, ...] = (PRODUCTION_KEY,)
MAX_KEYS = 2
# The size limits of a price book. Never raised once released: a book publisher can warn
# against them (25% warn, 75% refuse), and the README names them.
PRICE_BOOK_MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024    # the gzip file as downloaded or read
PRICE_BOOK_MAX_BYTES = 32 * 1024 * 1024            # the book unzipped (or a plain book)
PRICE_SIG_MAX_BYTES = 4 * 1024                     # the detached .sig file
_SIG_TEXT = re.compile(rb"[A-Za-z0-9+/]{86}==\n?")


class SignatureError(ValueError):
    """A book whose signature is missing, malformed or does not verify."""


def decode_signature(raw: bytes, where: str) -> bytes:
    """The 64 signature bytes of a ``.sig`` file's content; raises ``SignatureError``."""
    if not isinstance(raw, bytes) or _SIG_TEXT.fullmatch(raw) is None:
        raise SignatureError(f"{where} is not a signature: it must be 88 characters of padded "
                             "standard base64, optionally followed by one newline")
    text = raw[:88]
    signature = base64.b64decode(text, validate=True)
    if base64.b64encode(signature) != text:
        raise SignatureError(f"{where} is not a signature: its base64 is not canonical")
    return signature


def key_bytes(text: str) -> bytes | None:
    """A trusted key's 32 bytes, or None when the text is not a 44-character base64 key."""
    try:
        raw = text.encode("ascii")
        key = base64.b64decode(raw, validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError, AttributeError):
        return None
    if len(raw) != 44 or len(key) != 32 or base64.b64encode(key) != raw:
        return None
    return key


KEY_ID_HEX_DIGITS = 16


def key_id(text: str) -> str:
    """A built-in key's id: the first 16 hex digits of the SHA-256 of its 32 raw bytes."""
    key = key_bytes(text)
    if key is None:
        raise SignatureError("not a price-book key: it must be 44 characters of base64")
    return hashlib.sha256(key).hexdigest()[:KEY_ID_HEX_DIGITS]


def verify_book(body: bytes, sig_file: bytes, origin: str) -> str:
    """Check ``body`` against its ``.sig`` content with the built-in keys; raises ``SignatureError``.

    Returns the built-in key (its base64 text) that verified it.
    """
    if len(body) > PRICE_BOOK_MAX_BYTES:
        raise SignatureError(f"{origin} is larger than {PRICE_BOOK_MAX_BYTES} bytes "
                             "(the unzipped price-book limit)")
    if len(sig_file) > PRICE_SIG_MAX_BYTES:
        raise SignatureError(f"{origin}.sig is larger than {PRICE_SIG_MAX_BYTES} bytes "
                             "(the signature-file limit)")
    signature = decode_signature(sig_file, f"{origin}.sig")
    keys = TRUSTED_KEYS
    if not keys or len(keys) > MAX_KEYS:
        raise SignatureError(f"this build carries {len(keys)} price-book keys; "
                             f"it must carry 1 to {MAX_KEYS}")
    usable = [(text, key) for text, key in zip(keys, map(key_bytes, keys)) if key is not None]
    if not usable:
        raise SignatureError("this build has no usable price-book key, so no signed book "
                             f"can be checked; {origin} was not checked")
    for text, key in usable:
        try:
            ed25519.verify(key, body, signature)
        except ed25519.SignatureRefused:
            continue
        return text
    raise SignatureError(f"{origin}: the signature does not verify with the price-book key "
                         "built into this release")
