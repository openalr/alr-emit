"""Organization price-book keys: trusted beside the built-in key, from your own config only.

An organization that publishes its own price book signs it with its own
Ed25519 key. You may trust that key by naming it in your own user config
(the provisioned config, on a managed install):

    price_book_keys = ["acme:<the key: 44 characters of standard padded base64>"]

Each entry is ``NAME:KEY``. NAME (1 to 32 letters, digits, ``.``, ``_`` or
``-``, starting with a letter or digit) is how ``alr prices show`` names the
key; KEY is the raw 32-byte public key in standard padded base64, the form
of the built-in key (``pricesig``). A key is shown by its name and its id
(``pricesig.key_id``), never in full.

Only the user config is read for this key: never a repository's project
file (whatever ``repo_settings`` says, and with or without an ``alr trust``
record), never an ``ALR_*`` variable or a flag. ``config.load_config``
refuses and lists every such attempt.

The built-in key set never changes. A book is checked against the built-in
key first, exactly as before (``pricesig.verify_book``); only a book whose
signature does not verify with it is then checked against the organization
key. At most ``pricesig.MAX_KEYS`` price-book keys are trusted, the built-in
key counted, so with the one built-in key there is room for one
organization key. When more are configured, the entry is refused with one
line naming each of them, and none of them is trusted; the built-in key
still is. An entry that is not ``NAME:KEY``, a key that is not 44
characters of base64 for 32 bytes, a key or name given twice, and the
built-in key given again are each refused, entry by entry, with a line.
Any refusal leaves the built-in key as the only key that verifies: a check
that cannot run trusts nothing more.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from alr_emit.viewer import ed25519, pricesig

CONFIG_KEY = "price_book_keys"
ENTRY_FORM = "NAME:KEY"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", re.ASCII)
NAME_RULE = "1 to 32 letters, digits, '.', '_' or '-', starting with a letter or digit"
KEY_CHARS = 44
# The most entries read; a longer list is refused whole (none of it is trusted).
MAX_ENTRIES = 16
_BASE64_TEXT = re.compile(r"[A-Za-z0-9+/=]*", re.ASCII)


@dataclass(frozen=True)
class OrgKey:
    """One trusted organization key: its configured name and its base64 text."""

    name: str
    text: str

    @property
    def raw(self) -> bytes:
        key = pricesig.key_bytes(self.text)
        if key is None:                       # never built so (parse checks it)
            raise pricesig.SignatureError(f"organization key {self.name} is not a key")
        return key

    @property
    def key_id(self) -> str:
        return pricesig.key_id(self.text)

    def shown(self) -> str:
        """The key as alr shows it: its name and its id, never the key itself."""
        return f"{self.name} (key id {self.key_id})"


@dataclass
class OrgKeys:
    """The organization keys trusted, and a line for each entry refused."""

    keys: tuple[OrgKey, ...] = ()
    refusals: list[str] = field(default_factory=list)

    def by_id(self, key_id: str | None) -> OrgKey | None:
        return next((k for k in self.keys if k.key_id == key_id), None)


def _key_problem(text: str) -> str | None:
    """Why ``text`` is not a price-book key, else None. The key is never quoted."""
    if not _BASE64_TEXT.fullmatch(text):
        return "the key is not base64"
    if len(text) != KEY_CHARS:
        return (f"the key is {len(text)} characters; a key is {KEY_CHARS} characters "
                "of base64 (32 bytes)")
    if pricesig.key_bytes(text) is None:
        return "the key is not canonical padded base64 for 32 bytes"
    return None


def room() -> int:
    """How many organization keys may be trusted: ``MAX_KEYS`` less the built-in keys."""
    return max(0, pricesig.MAX_KEYS - len(pricesig.TRUSTED_KEYS))


def limit_line(keys: list[OrgKey] | tuple[OrgKey, ...]) -> str:
    """The one refusal line for more organization keys than ``room`` allows."""
    space = room()
    return (f"{CONFIG_KEY}: refused: {len(keys)} organization keys are configured "
            f"({', '.join(k.shown() for k in keys)}); alr trusts at most "
            f"{pricesig.MAX_KEYS} price-book keys, the built-in key included, so at most "
            f"{space} organization key{'' if space == 1 else 's'}; none of them is "
            "trusted (the built-in key still is)")


def parse(value: Any) -> OrgKeys:
    """The ``price_book_keys`` value from the user config: the keys trusted and the refusals."""
    if not isinstance(value, list):
        line = (f'{CONFIG_KEY}: refused: it must be a list of "{ENTRY_FORM}" strings; no '
                "organization key is trusted")
        return OrgKeys((), [line])
    if len(value) > MAX_ENTRIES:
        line = (f"{CONFIG_KEY}: refused: {len(value)} entries; at most {MAX_ENTRIES} are "
                "read, so no organization key is trusted")
        return OrgKeys((), [line])
    built_in = {pricesig.key_bytes(k) for k in pricesig.TRUSTED_KEYS} - {None}
    kept: list[OrgKey] = []
    by_key: dict[bytes, tuple[int, str]] = {}
    by_name: dict[str, int] = {}
    refusals: list[str] = []
    for n, entry in enumerate(value, 1):
        where = f"{CONFIG_KEY} entry {n}"
        if not isinstance(entry, str):
            refusals.append(f'{where}: refused: not a string; an entry is "{ENTRY_FORM}"')
            continue
        name, colon, text = entry.partition(":")
        if not colon:
            refusals.append(f"{where}: refused: not {ENTRY_FORM} (a name, a colon, then the "
                            "key)")
            continue
        if not NAME_RE.fullmatch(name):
            refusals.append(f"{where}: refused: the name must be {NAME_RULE}")
            continue
        where = f"{where} ({name})"
        problem = _key_problem(text)
        if problem is not None:
            refusals.append(f"{where}: refused: {problem}")
            continue
        raw = pricesig.key_bytes(text)
        assert raw is not None
        if raw in built_in:
            refusals.append(f"{where}: refused: it is the key built into this release, "
                            "which is always trusted")
            continue
        if raw in by_key:
            first, first_name = by_key[raw]
            refusals.append(f"{where}: refused: the same key as entry {first} ({first_name})")
            continue
        if name in by_name:
            refusals.append(f"{where}: refused: the name is already entry {by_name[name]}'s")
            continue
        by_key[raw], by_name[name] = (n, name), n
        kept.append(OrgKey(name, text))
    if len(kept) > room():
        return OrgKeys((), refusals + [limit_line(kept)])
    return OrgKeys(tuple(kept), refusals)


def configured(env: Mapping[str, str] | None = None) -> OrgKeys:
    """The organization keys in the user config alone (never a project file, ``ALR_*`` or
    a flag). A user config that cannot be read trusts none: it fails closed."""
    from alr_emit import config as cf

    env = os.environ if env is None else env
    try:
        user = cf.load_toml(cf.user_config_path(env))
    except cf.ConfigError:
        line = (f"{CONFIG_KEY} not read: the user config cannot be read, so no organization "
                "key is trusted")
        return OrgKeys((), [line])
    if CONFIG_KEY not in user:
        return OrgKeys()
    return parse(user[CONFIG_KEY])


def shown_value(value: Any) -> str:
    """A ``price_book_keys`` value (configured or attempted) as alr shows it: each
    well-formed entry by name and key id, never a key in full."""
    if not isinstance(value, list):
        return "<not a list; not shown>"
    parts = []
    for entry in value[:MAX_ENTRIES]:
        name, colon, text = entry.partition(":") if isinstance(entry, str) else ("", "", "")
        if colon and NAME_RE.fullmatch(name) and _key_problem(text) is None:
            parts.append(OrgKey(name, text).shown())
        else:
            parts.append("<malformed entry; not shown>")
    if len(value) > MAX_ENTRIES:
        parts.append(f"and {len(value) - MAX_ENTRIES} more")
    return "[" + ", ".join(parts) + "]"


def _built_in_check_ran(body: bytes, sig_file: bytes) -> bool:
    """Whether ``pricesig.verify_book`` got as far as trying its keys: the sizes and the
    built-in key set were usable, so its refusal means the signature did not verify."""
    keys = pricesig.TRUSTED_KEYS
    return (len(body) <= pricesig.PRICE_BOOK_MAX_BYTES
            and len(sig_file) <= pricesig.PRICE_SIG_MAX_BYTES
            and 1 <= len(keys) <= pricesig.MAX_KEYS
            and any(pricesig.key_bytes(k) is not None for k in keys))


def verify_book(body: bytes, sig_file: bytes, origin: str,
                org: OrgKeys | None = None) -> str:
    """``pricesig.verify_book``, then the organization key; raises ``SignatureError``.

    Returns the key (its base64 text) that verified the book. The built-in
    check runs first and unchanged: its refusals for a size, a malformed
    ``.sig`` or an unusable build stand as they are. Only a book whose
    signature does not verify with the built-in key is tried against the
    organization key (``org``, default: ``configured()``).
    """
    try:
        return pricesig.verify_book(body, sig_file, origin)
    except pricesig.SignatureError as built_in:
        if not _built_in_check_ran(body, sig_file):
            raise
        org = configured() if org is None else org
        if not org.keys:
            raise
        try:
            signature = pricesig.decode_signature(sig_file, f"{origin}.sig")
        except pricesig.SignatureError:
            raise built_in from None
        for key in org.keys:
            try:
                ed25519.verify(key.raw, body, signature)
            except ed25519.SignatureRefused:
                continue
            return key.text
        names = ", ".join(k.shown() for k in org.keys)
        raise pricesig.SignatureError(
            f"{origin}: the signature does not verify with the price-book key built into "
            f"this release, nor with the organization key in your config ({names})"
        ) from None
