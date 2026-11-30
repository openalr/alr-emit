"""Redaction for a dashboard that is going to be published (``--redact``).

A redacted document is the same document with every string that could name a
person, a project, a machine or a file replaced by a *token*: a keyed hash, so the
same input gives the same token inside one build (a reader can still group, count
and filter), and nobody can read the value back. Numbers, row order and the
dictionary indexes are untouched, so every figure and every count is the plain
document's figure.

What is replaced (DATA_CONTRACT.md, Redaction):

* the dictionaries ``agent``, ``session``, ``task_class`` and ``credential``;
* every tag value, every reserved-key value, every free tag, and every tag key
  except the engine's own (the reserved keys, ``effort``, ``phase``);
* in ``model``, ``provider``, ``harness``, ``harness_version`` and ``outcome``,
  a value that does not look like a plain public name (letters, digits and
  ``._+:-``, at most 64 characters), so a path or an address in one is not shown;
* the input file paths and their sha256, the price book's origin when it is a
  file (an organization key's name is left out; the book's sha256 and its key's id stay),
  every request, record, correction and tag-event id in the health lists,
  and the source and wording of each problem line (a wording that is not one of
  the engine's own fixed ones is withheld);
* in ``ev`` (earned value), each plan's and each ``no_plan`` entry's project and
  every task name, and each planned client, cost_center and work_type value
  (``by_tag``), as the same reserved-key tokens ``reserved_dicts`` holds, and
  every principal (``issued_by``, ``accepted_by``). ``ev`` carries no free text (no reason, evidence, note or role).

What stays readable: the days, the tag keys named above, the engine's fixed
wording, and the plain model, provider, harness and outcome names, because the
page is meaningless without them and they name public products, not people.

Keys. By default the key is random per build and is thrown away, so tokens do not
match between two builds and a short value (a project code, a first name) cannot
be recovered by hashing a list of guesses. A key the caller supplies makes tokens
stable across builds that use the same key; whoever holds the key can test guesses,
so it is opt-in and the key is never written to the output.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable
from typing import Any

from alr_emit.tagmodel import REDACTION_READABLE_KEYS
from alr_emit.viewer.resolve import RESERVED_TAG_KEYS
from alr_emit.viewer.summary import AMBIGUOUS_VALUE

# Tag keys that are the engine's own vocabulary and read as keys, not as values.
READABLE_TAG_KEYS = frozenset(RESERVED_TAG_KEYS) | REDACTION_READABLE_KEYS

# Columns whose plain public names stay readable (see the module text).
READABLE_NAME_COLUMNS = frozenset({"model", "provider", "harness", "harness_version",
                                   "outcome"})

# Lengths of the hex part of a token; it grows only to keep two values apart.
TOKEN_HEX = 12
# A supplied key shorter than this is refused: a short or chosen key can itself be
# guessed by anyone who knows one plain value. Use random bytes.
MIN_KEY_BYTES = 16

# Every kind of token the redactor writes, ``<kind>_<hex>``: the dictionary columns it hashes and
# the kinds of its other strings. ``token`` refuses any other kind, so this is the whole list.
TOKEN_KINDS = frozenset({"agent", "session", "task_class", "credential", *READABLE_NAME_COLUMNS,
                         "val", "tag", "key", "schema", "file", "sha", "alr", "corr", "tagid",
                         "req", "principal"})

_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+:-]{0,63}")
# Shaped like a token of any listed kind (an underscore in the kind included) or of any one-word
# kind: a readable value that holds such a run ANYWHERE (searched, not matched whole) is hashed,
# so it can neither pose as a token nor carry one inside a longer name.
_LOOKS_LIKE_TOKEN = re.compile(
    "(?:" + "|".join(sorted(TOKEN_KINDS, key=lambda k: (-len(k), k))) + r"|[a-z]+)_[0-9a-f]{12,}")
_TOKEN = r"[a-z]+_[0-9a-f]{12,}"
_OPEN_SCHEMA = re.compile(r"alr-[a-z]+/\d+\.\d+", re.ASCII)   # shown as is, so ASCII only

WITHHELD = "withheld by --redact"

# The wordings of a problem the engine itself writes, with no record data in them.
_FIXED_REASONS = (
    re.compile(r"cannot read: [^\n]*"),
    re.compile(r"not JSON \(a partly written line\?\)"),
    re.compile(r"not a JSON object"),
    re.compile(r"no alr_schema"),
    # A reason that carries record data does so through a repr, so it has a quote in it. The
    # ones that do and are fixed are listed; the rest must have no quote at all.
    re.compile(r"invalid [\w./-]+: (?:[^'\"\n]*"
               r"|missing required field '\w+'"
               r"|alr_schema must be '[\w./-]+'"
               r"|[\w.]+ must be one of \(['\w, -]*\)(?: or null)?"
               r"|tag <redacted> does not match the schema pattern)"),
    re.compile(rf"repeated \d+ times \({_TOKEN}:\d+(?:, {_TOKEN}:\d+)*\); every copy left out"),
)
_TAG_QUOTED = re.compile(r"^(?P<head>.*?\btag )(?P<value>.+)(?P<tail> does not match the "
                         r"schema pattern)$", re.DOTALL)


def _by_token(items: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    """``items`` in the order of their (already redacted) ``field``, not the plain one."""
    return sorted(items, key=lambda x: (type(x[field]).__name__, str(x[field])))


class Redactor:
    """Maps strings to tokens for one build; holds the key, so keep it for that build only."""

    def __init__(self, key: bytes | None = None, input_paths: Iterable[str] = ()):
        self.supplied_key = key is not None
        self._key = key if key is not None else secrets.token_bytes(32)
        self._paths = sorted({str(p) for p in input_paths}, key=len, reverse=True)
        self._tokens: dict[tuple[str, str], str] = {}
        self._owner: dict[str, tuple[str, str]] = {}

    # ------------------------------------------------------------ tokens

    def token(self, kind: str, text: str) -> str:
        """``kind_<hex>``: the same ``(kind, text)`` always gives the same token in a build."""
        if kind not in TOKEN_KINDS:
            raise ValueError(f"{kind!r} is not a token kind the redactor lists (TOKEN_KINDS)")
        ident = (kind, text)
        found = self._tokens.get(ident)
        if found is not None:
            return found
        digest = hmac.new(self._key, f"{kind}\0{text}".encode("utf-8", "surrogatepass"),
                          hashlib.sha256).hexdigest()
        width = TOKEN_HEX
        while True:
            candidate = f"{kind}_{digest[:width]}"
            if self._owner.setdefault(candidate, ident) == ident:
                break
            width += 4   # two values met on one token: lengthen this one, keep them apart
        self._tokens[ident] = candidate
        return candidate

    # ------------------------------------------------------------ dictionaries

    def dict_value(self, column: str, value: str) -> str:
        """A dictionary entry of a string column, redacted."""
        if column == "day":
            return value
        if (column in READABLE_NAME_COLUMNS and _SAFE_NAME.fullmatch(value)
                and not _LOOKS_LIKE_TOKEN.search(value)):
            return value
        return self.token(column, value)

    def reserved_value(self, key: str, value: str) -> str:
        if not value:
            return value   # the empty value, as ``tag`` shows it in ``key:``
        return self.token("val", f"{key}\0{value}")

    def tag(self, tag: str) -> str:
        """A whole tag: a readable key keeps its key, every value is a token.

        The engine's ``<reserved key>:(ambiguous)`` row is its own wording, not a
        value (no tag can spell it), and stays readable.
        """
        key, sep, value = tag.partition(":")
        if not sep:
            return self.token("tag", tag)
        if key in RESERVED_TAG_KEYS and value == AMBIGUOUS_VALUE:
            return tag
        shown = key if key in READABLE_TAG_KEYS else self.token("key", key)
        if not value:
            return f"{shown}:"
        return f"{shown}:{self.reserved_value(key, value)}"

    def summary_key(self, by: str, key: str) -> str:
        """The redacted form of a plain ``alr summary --by`` group key (for tests and readers)."""
        if by == "tag":
            return key if key.startswith("(") else self.tag(key)
        if by in RESERVED_TAG_KEYS:   # a reserved key's value, as ``reserved_dicts`` holds it
            return key if key.startswith("(") else self.reserved_value(by, key)
        if by == "schema":
            return key if _OPEN_SCHEMA.fullmatch(key) else self.token("schema", key)
        if by == "day" or key.startswith("("):
            return key
        return self.dict_value({"agent": "agent"}.get(by, by), key)

    # ------------------------------------------------------------ the health lists

    def _scrub_paths(self, text: str) -> str:
        for path in self._paths:
            if path:
                text = text.replace(path, self.token("file", path))
        return text

    def _source(self, source: str) -> str:
        for path in self._paths:
            if source == path or source.startswith(path + ":"):
                return self._scrub_paths(source)
        if source.startswith("alr_id "):
            return "alr_id " + self.token("alr", source[len("alr_id "):])
        return WITHHELD

    def _reason(self, reason: str) -> str:
        text = self._scrub_paths(reason)
        match = _TAG_QUOTED.match(text)
        if match:
            text = f"{match['head']}<redacted>{match['tail']}"
        if any(p.fullmatch(text) for p in _FIXED_REASONS):
            return text
        return WITHHELD

    def _id(self, kind: str, value: Any) -> Any:
        return self.token(kind, value) if isinstance(value, str) and value else value

    def health(self, health: dict[str, Any]) -> dict[str, Any]:
        out = dict(health)
        out["problems"] = [{"source": self._source(p["source"]), "reason": self._reason(p["reason"])}
                           for p in health["problems"]]
        # The plain lists are sorted by the raw id or schema name; keeping that order
        # would show how the hidden values sort. These are re-sorted by their tokens.
        out["other_schemas"] = dict(sorted(
            (self.summary_key("schema", s), n) for s, n in health["other_schemas"].items()))
        out["ignored_supersedes_links"] = _by_token([
            {**x, "alr_id": self._id("alr", x["alr_id"])}
            for x in health["ignored_supersedes_links"]], "alr_id")
        for name in ("ambiguous_cost_corrections", "ignored_cost_corrections"):
            out[name] = _by_token([{**x, "correction_id": self._id("corr", x["correction_id"])}
                                   for x in health[name]], "correction_id")
        out["unmatched_tag_events"] = [
            {**x, "tag_id": self._id("tagid", x["tag_id"]),
             "request_id": self._id("req", x["request_id"]),
             "alr_id": self._id("alr", x["alr_id"]),
             "tag": self.tag(x["tag"]) if isinstance(x["tag"], str) else x["tag"]}
            for x in health["unmatched_tag_events"]]
        out["unsafe_integers"] = [
            {**x, "alr_id": self._id("alr", x["alr_id"]),
             "request_id": self._id("req", x["request_id"])}
            for x in health["unsafe_integers"]]
        # A session id is the same string the session dictionary holds, so it
        # takes the same token. The index, the count and the dollars stay.
        if "untagged_sessions" in health:
            out["untagged_sessions"] = [
                {**x, "session": self._id("session", x["session"])}
                for x in health["untagged_sessions"]]
        return out

    # ------------------------------------------------------------ earned value

    def _task(self, value: Any) -> Any:
        return self.reserved_value("task", value) if isinstance(value, str) else value

    def _acceptance(self, acc: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if acc is None else {**acc, "accepted_by": self._id("principal",
                                                                          acc["accepted_by"])}

    def _ev_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        """One plan of ``ev``: the project and every task as their reserved-key tokens (the
        ones ``reserved_dicts`` holds), each principal a token; every figure, date and fixed
        word as it was. Lists keyed by a task name are re-sorted by token."""
        out = {**plan, "project": self.reserved_value("project", plan["project"]),
               "issued_by": self._id("principal", plan["issued_by"])}
        if plan["status"] != "in_force":
            return out
        out["tasks"] = [{**t, "task": self._task(t["task"]),
                         "acceptance": self._acceptance(t["acceptance"])} for t in plan["tasks"]]
        straddle = plan["ac_straddling_corrections"]
        # A request id takes the token every other request id in the document takes.
        out["ac_straddling_corrections"] = {**straddle, "request_ids": sorted(
            self._id("req", r) for r in straddle["request_ids"])}
        split = plan["ac_split"]
        out["ac_split"] = {**split, "unplanned": _by_token(
            [{**x, "task": self._task(x["task"])} for x in split["unplanned"]], "task")}
        out["unplanned_acceptances"] = _by_token(
            [{**x, "task": self._task(x["task"]), "acceptance": self._acceptance(x["acceptance"])}
             for x in plan["unplanned_acceptances"]], "task")
        first = plan["first_plan"]
        out["first_plan"] = {**first, "moved": [{**x, "task": self._task(x["task"])}
                                                for x in first["moved"]]}
        worth = plan["worth"]
        out["worth"] = {**worth, "tasks": [{**x, "task": self._task(x["task"])}
                                           for x in worth["tasks"]]}
        # A planned client, cost_center or work_type is a reserved-key value: its token, the
        # rows re-sorted by token (the row of no planned value, null, stays last).
        out["by_tag"] = {key: sorted(
            ({**x, "value": None if x["value"] is None else self.reserved_value(key, x["value"])}
             for x in rows), key=lambda x: (x["value"] is None, x["value"] or ""))
            for key, rows in plan["by_tag"].items()}
        return out

    def ev(self, ev: dict[str, Any]) -> dict[str, Any]:
        """``ev`` redacted; the plans re-sorted by their project token, then basis."""
        plans = [self._ev_plan(p) for p in ev["plans"]]
        plans.sort(key=lambda p: (p["project"], p["cost_basis"]))
        no_plan = _by_token([{**x, "project": self.reserved_value("project", x["project"])}
                             for x in ev.get("no_plan", [])], "project")
        return {**ev, "plans": plans, "no_plan": no_plan}

    # ------------------------------------------------------------ the document

    def document(self, doc: dict[str, Any], bundled_origin: str = "") -> dict[str, Any]:
        """``doc`` with every string redacted; every number and every index is as it was."""
        out = dict(doc)
        out["dicts"] = {name: [self.dict_value(name, v) for v in values]
                        for name, values in doc["dicts"].items()}
        out["reserved_dicts"] = {key: [self.reserved_value(key, v) for v in values]
                                 for key, values in doc["reserved_dicts"].items()}
        out["tag_dict"] = [self.tag(t) for t in doc["tag_dict"]]
        out["health"] = self.health(doc["health"])
        if "ev" in doc:
            out["ev"] = self.ev(doc["ev"])
        header = dict(doc["header"])
        header["inputs"] = [
            {**x, "path": self.token("file", x["path"]),
             "sha256": None if x["sha256"] is None else self.token("sha", x["sha256"])}
            for x in header["inputs"]]
        book = dict(header["price_book"])
        if book["origin"] != bundled_origin:
            book["origin"] = self.token("file", book["origin"])
        # An organization key's configured name can name an organization: never carried. The
        # book's sha256 and its key's id (a hash of a public key) name no person, project or file.
        book.pop("signing_key_name", None)
        header["price_book"] = book
        header["redact_key"] = "supplied" if self.supplied_key else "per-build"
        out["header"] = header
        for name, values in out["dicts"].items():
            if len(set(values)) != len(values):
                raise ValueError(f"redaction merged two values of {name}")
        return out
