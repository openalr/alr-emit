"""A price book older than the bundled one, for the update, import and stored-book tests.

Those tests store the signed test vector (as of 2026-11-12) as a newer
book than the one in use, but the bundled book is as of 2026-11-20. So
they put this book in the bundled book's place: one entry per model (the
bundled book's latest), every price effective from 2026-10-12. The same
entries, without ``effective_from``, make the 0.1 books those tests store.
"""

from __future__ import annotations

import base64
import json
from importlib import resources
from pathlib import Path
from typing import Any

from alr_emit.viewer import pricebook

AS_OF = "2026-10-12"


def book_data(as_of: str = AS_OF, schema: str = pricebook.PRICES_SCHEMA_DATED) -> dict[str, Any]:
    """The older book as JSON data: 0.2 with every price from ``as_of``, or 0.1 (undated)."""
    real = json.loads(resources.files("alr_emit.viewer").joinpath(pricebook.BUNDLED)
                      .read_text(encoding="utf-8"))
    latest: dict[str, dict[str, Any]] = {}
    for entry in real["entries"]:
        known = latest.get(entry["model"])
        if known is None or entry["effective_from"] > known["effective_from"]:
            latest[entry["model"]] = entry
    entries = []
    for entry in latest.values():
        entry = dict(entry)
        if schema == pricebook.PRICES_SCHEMA_DATED:
            entry["effective_from"] = as_of
        else:
            entry.pop("effective_from")
        entries.append(entry)
    return {**real, "alr_schema": schema, "as_of": as_of,
            "published_at": f"{as_of}T00:00:00Z", "entries": entries}


def sign_with_test_key(body: bytes) -> bytes:
    """A ``.sig`` for ``body``, made with the RFC 8032 TEST 1 key (the format's test vectors).

    A stored book is used only when signed; the tests that need a stored
    book of their own in use sign it with this published test key, which
    they trust by replacing the built-in key tuple.
    """
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    vectors = (Path(__file__).resolve().parent / "pricebook_vectors" / "rfc8032-7.1.txt")
    text = vectors.read_text(encoding="ascii")
    seed = text.split("name: TEST 1\n")[1].split("secret_key: ")[1].split("\n")[0]
    signature = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed)).sign(body)
    return base64.b64encode(signature) + b"\n"


def older_book() -> pricebook.PriceBook:
    book = pricebook.read_price_book(json.dumps(book_data()), f"bundled {pricebook.BUNDLED}")
    book.source = pricebook.SOURCE_BUNDLED
    return book


def use_older_bundled_book(monkeypatch, namespace: dict[str, Any]) -> None:
    """Put the older book in the bundled book's place, for the package and for a test module.

    ``namespace`` is the test module's ``globals()``; its own ``bundled_price_book``, if it
    imported one, is replaced too.
    """
    monkeypatch.setattr(pricebook, "bundled_price_book", older_book)
    if "bundled_price_book" in namespace:
        monkeypatch.setitem(namespace, "bundled_price_book", older_book)
