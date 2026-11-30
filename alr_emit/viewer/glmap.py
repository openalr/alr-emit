"""The GL-mapping file read by ``alr journal``.

A TOML file that says which general-ledger account a cost posts to, and
nothing else. It holds codes and account names the organization owns; it
never holds a rate, an amount or a secret.

    version = "2026-10"                      # names this map in the entry reference
    default_account = "6100 AI Compute"      # records no line matches
    offset_account = "2100 Accrued AI Spend" # the credit side of the entry
    ambiguous_account = "6199 AI Spend Ambiguous"
    rounding_account = "6190 Rounding"

    [acme]                                   # one table per map line, any name
    key = "project"                          # project|task|cost_center|client|provider
    value = "ACME-2026-14"                   # the tag value (after the colon) or provider
    account = "6110 AI Compute: Acme"
    dimension = "Delivery"                   # optional label carried in the dimension column

    [payable]                                # optional: marks an account as A/P or A/R
    account = "2100 Accrued AI Spend"        # an account the journal uses
    account_type = "ap"                      # ap | ar
    name = "Example Vendor"                  # the vendor or customer, for the qbo profile

The first line, in file order, that a record matches decides its account.
Only flat ``key = value`` entries and ``[name]`` tables are used (names
without dots), so the Python 3.10 reader in ``alr_emit.config`` reads the
same file as ``tomllib`` does.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from alr_emit.config import ConfigError, load_toml
from alr_emit.display import clean, exception_detail

LINE_KEYS = ("project", "task", "cost_center", "client", "provider")
TOP_FIELDS = ("version", "default_account", "offset_account",
              "ambiguous_account", "rounding_account")
ACCOUNT_FIELDS = TOP_FIELDS[1:]
LINE_FIELDS = ("key", "value", "account", "dimension")
MARK_FIELDS = ("account", "account_type", "name")
ACCOUNT_TYPES = ("ap", "ar")
NUMBER_PREFIX_RE = re.compile(r"\d+\b")
VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_TEXT = 128


class MapError(Exception):
    """A map that cannot be used; nothing is written when one is raised."""


@dataclass(frozen=True)
class MapLine:
    name: str
    key: str
    value: str
    account: str
    dimension: str = ""


@dataclass(frozen=True)
class AccountMark:
    """An account that is Accounts Payable (``ap``) or Receivable (``ar``).

    ``name`` is the vendor or customer a journal line on that account
    carries in the QuickBooks Online profile; it may be empty here. QuickBooks
    Online requests a Name on such lines (it is not a required column), so
    the export then writes the line with an empty Name and warns.
    """

    table: str
    account: str
    account_type: str
    name: str = ""


@dataclass(frozen=True)
class GLMap:
    version: str
    default_account: str
    offset_account: str
    ambiguous_account: str
    rounding_account: str
    lines: tuple[MapLine, ...] = ()
    marks: tuple[AccountMark, ...] = ()

    def mark_of(self, account: str) -> AccountMark | None:
        for mark in self.marks:
            if mark.account == account:
                return mark
        return None

    def accounts(self) -> tuple[str, ...]:
        """Every account name the map writes, once each, in file order."""
        names = [self.default_account, self.offset_account, self.ambiguous_account,
                 self.rounding_account, *(line.account for line in self.lines),
                 *(mark.account for mark in self.marks)]
        return tuple(dict.fromkeys(names))

    def numbered_accounts(self) -> tuple[str, ...]:
        """The map's accounts with an account number in front of a name (``6110 Acme``).

        Each part of a ``Parent:Child`` name is checked.
        """
        return tuple(name for name in self.accounts()
                     if any(NUMBER_PREFIX_RE.match(part) for part in name.split(":")))

    @property
    def tag_keys_used(self) -> frozenset[str]:
        """The reserved tag keys some line matches on (provider is a field, not a tag)."""
        return frozenset(line.key for line in self.lines if line.key != "provider")


def _text(value: Any, where: str, *, label: str = "a text") -> str:
    if not isinstance(value, str) or not value:
        raise MapError(f"{where} must be {label} string, not empty")
    if value != value.strip():
        raise MapError(f"{where} must not start or end with a space")
    if len(value) > MAX_TEXT:
        raise MapError(f"{where} is longer than {MAX_TEXT} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise MapError(f"{where} must not contain control characters")
    return value


def _parse_mark(name: str, table: dict[str, Any], earlier: list[AccountMark]) -> AccountMark:
    where = f"[{clean(name)}]"
    for field in table:
        if field not in MARK_FIELDS:
            raise MapError(f"{where}: unknown field {field!r} in an account mark; allowed: "
                           + ", ".join(MARK_FIELDS))
    if "account" not in table:
        raise MapError(f"{where}: account is required")
    account = _text(table["account"], f"{where} account", label="an account name")
    kind = table["account_type"]
    if kind not in ACCOUNT_TYPES:
        raise MapError(f"{where}: account_type must be one of {', '.join(ACCOUNT_TYPES)} "
                       f"(ap = Accounts Payable, ar = Accounts Receivable), got {clean(repr(kind))}")
    party = _text(table["name"], f"{where} name") if "name" in table else ""
    for mark in earlier:
        if mark.account == account:
            raise MapError(f"{where}: account {account!r} is already marked by [{clean(mark.table)}]")
    return AccountMark(name, account, kind, party)


def parse_map(data: dict[str, Any]) -> GLMap:
    """Validate a parsed map; raise ``MapError`` naming the first problem."""
    for name, value in data.items():
        if isinstance(value, dict):
            continue
        if name not in TOP_FIELDS:
            if isinstance(value, list):
                raise MapError(f"{name!r}: arrays of tables are not used; write one "
                               f"[table-name] per map line")
            raise MapError(f"unknown top-level entry {name!r}; allowed: "
                           + ", ".join(TOP_FIELDS) + " and [tables] of map lines")
    for name in TOP_FIELDS:
        if name not in data or isinstance(data[name], dict):
            raise MapError(f"{name} is required")
    version = data["version"]
    if not isinstance(version, str) or not VERSION_RE.match(version):
        raise MapError("version must be a string of 1 to 64 letters, digits, '.', '_' or '-'")
    accounts = {name: _text(data[name], name, label="an account name")
                for name in ACCOUNT_FIELDS}

    lines: list[MapLine] = []
    marks: list[AccountMark] = []
    seen: dict[tuple[str, str], str] = {}
    for name, table in data.items():
        if not isinstance(table, dict):
            continue
        where = f"[{clean(name)}]"
        if "account_type" in table:
            marks.append(_parse_mark(name, table, marks))
            continue
        for field in table:
            if field not in LINE_FIELDS:
                raise MapError(f"{where}: unknown field {field!r}; allowed: "
                               + ", ".join(LINE_FIELDS))
        for field in ("key", "value", "account"):
            if field not in table:
                raise MapError(f"{where}: {field} is required")
        key = table["key"]
        if key not in LINE_KEYS:
            raise MapError(f"{where}: key must be one of {', '.join(LINE_KEYS)}, got {clean(repr(key))}")
        value = _text(table["value"], f"{where} value")
        account = _text(table["account"], f"{where} account", label="an account name")
        dimension = ""
        if "dimension" in table:
            dimension = _text(table["dimension"], f"{where} dimension")
        if (key, value) in seen:
            raise MapError(f"{where}: {key} {value!r} is already mapped by [{clean(seen[(key, value)])}]")
        seen[(key, value)] = name
        lines.append(MapLine(name, key, value, account, dimension))

    debit_accounts = {accounts["default_account"], accounts["ambiguous_account"],
                      accounts["rounding_account"], *(line.account for line in lines)}
    if accounts["offset_account"] in debit_accounts:
        raise MapError("offset_account must differ from every account the journal debits "
                       f"(it is {accounts['offset_account']!r})")
    return GLMap(version=version, lines=tuple(lines), marks=tuple(marks), **accounts)


def load_map(path: str | Path) -> GLMap:
    """Read and validate a map file; raise ``MapError`` if it cannot be used."""
    path = Path(path)
    if not path.is_file():
        raise MapError(f"{clean(path)}: no such map file")
    try:
        data = load_toml(path)
    except ConfigError as exc:
        raise MapError(f"{clean(path)}: not a readable map ({exception_detail(exc)})") from exc
    try:
        return parse_map(data)
    except MapError as exc:
        raise MapError(f"{clean(path)}: {exc}") from exc
