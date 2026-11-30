"""The keyed tag model.

A tag matches ``^[A-Za-z0-9:_.-]{1,128}$`` (rc-0.1a). Its KEY is the text
before the first ``:``; a tag without ``:`` is a free tag.

Single-valued keys: ``effort:``, and the spec's five
reserved keys ``project:``, ``task:``, ``client:``, ``cost_center:`` and
``work_type:`` (``alr_emit.reserved``; SPEC 2.3: a record MUST NOT carry
two tags with the same reserved key,
and an add of a reserved-key tag REPLACES the key's value, SPEC 3.3.1
step 4). ``task_class`` is a single-valued item too but it is a FIELD, not
a tag: a ``task_class:`` tag is refused and the value is set with
``/alr-ctl config task_class``. Every other key, and every free tag, is
multi-valued.

- ``effort:`` takes ``<PREFIX>-YY-C-NNNN`` / ``<PREFIX>-YY-H-NNNN`` or
  ``overhead:<class>``.
  ``<PREFIX>`` is a short name the user chooses, 2 to 16 characters long: an
  upper-case letter first, then upper-case letters or digits only (no lower
  case, hyphen or underscore). The grammar checks that shape and nothing more;
  it does not look the prefix up. ``YY`` is a two-digit year and ``NNNN`` a
  four-digit number.

``phase:`` is an ordinary tag: any value the tag pattern allows, as many
values as the operator adds, and no coupling to ``effort:``.

Layers, lowest first: built-in defaults < project config < user config <
``ALR_TAGS`` env < session layer. A single-valued key resolves top-down
(the highest layer that sets it wins). The session layer removes a lower
tag with a TOMBSTONE (an exact tag, or ``key:`` for every tag of a key).

Every operation here is pure: it returns a new ``SessionLayer`` or raises
``TagRefused`` and leaves its input untouched. The one side effect is the
stderr note ``one_value_per_reserved_key`` writes, once per process, for each
reserved-key tag a later one replaced; it is the one place that rule lives,
and every path that hands tags to a record uses it.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from alr_emit.reserved import RESERVED_TAG_KEYS

TAG_MAX_CHARS = 128
TAG_PATTERN = re.compile(rf"[A-Za-z0-9:_.-]{{1,{TAG_MAX_CHARS}}}")
SERIAL = r"[A-Z][A-Z0-9]{1,15}-[0-9]{2}-[CH]-[0-9]{4}"   # ASCII digits only
_EFFORT = re.compile(rf"effort:(?:{SERIAL}|overhead:[A-Za-z0-9_.-]+)")
_SPLIT = re.compile(r"[,\s]+")
RESERVED_KEYS = frozenset(RESERVED_TAG_KEYS)   # SPEC 2.3
ONE_VALUE_KEYS = frozenset({"effort"}) | RESERVED_KEYS   # the keys that hold one value
# The tag keys the dashboard's redaction keeps readable (the one-value keys and
# ``phase``). It is a list of key NAMES, not a rule: ``phase:`` holds many values.
REDACTION_READABLE_KEYS = ONE_VALUE_KEYS | frozenset({"phase"})
FIELD_KEYS = frozenset({"task_class"})


class TagRefused(ValueError):
    """A tag operation refused; ``code`` is the stable refusal name."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SessionLayer:
    """The session's own tags and its tombstones over the lower layers."""

    tags: tuple[str, ...] = ()
    tombstones: tuple[str, ...] = ()

    def __init__(self, tags: Iterable[str] = (), tombstones: Iterable[str] = ()) -> None:
        object.__setattr__(self, "tags", tuple(dict.fromkeys(tags)))
        object.__setattr__(self, "tombstones", tuple(dict.fromkeys(tombstones)))


@dataclass(frozen=True)
class Layers:
    """The lower (non-session) layers, each a tag list, lowest first."""

    defaults: Sequence[str] = field(default_factory=tuple)
    user: Sequence[str] = field(default_factory=tuple)
    project: Sequence[str] = field(default_factory=tuple)
    env: Sequence[str] = field(default_factory=tuple)

    def ordered(self) -> list[tuple[str, Sequence[str]]]:
        return [("default", self.defaults), ("project", self.project),
                ("user", self.user), ("env", self.env)]


def split_tokens(text: str) -> list[str]:
    """Comma- or whitespace-separated tokens (the rc-0.1a separators)."""
    return [t for t in _SPLIT.split(text.strip()) if t]


def key_of(tag: str) -> str | None:
    """The key (text before the first ``:``), or None for a free tag."""
    return tag.split(":", 1)[0] if ":" in tag else None


def check_tag(tag: object) -> tuple[str, str] | None:
    """None if ``tag`` is a valid tag, else ``(code, detail)``."""
    if not isinstance(tag, str) or TAG_PATTERN.fullmatch(tag) is None:
        return ("invalid_tag", f"{tag!r} (allowed: A-Z a-z 0-9 : _ . -, 1 to 128 characters)")
    key = key_of(tag)
    if key in FIELD_KEYS:
        return ("task_class_is_a_field", f"{tag!r}: use '/alr-ctl config task_class <value>'")
    if key == "effort" and not _EFFORT.fullmatch(tag):
        return ("invalid_effort", (f"{tag!r} (effort:<PREFIX>-YY-C-NNNN, effort:<PREFIX>-YY-H-NNNN "
                                   "or effort:overhead:<class>)"))
    return None


def _require_valid(tags: Iterable[str]) -> None:
    for tag in tags:
        bad = check_tag(tag)
        if bad:
            raise TagRefused(*bad)


def _tombstoned(tag: str, tombstones: Iterable[str]) -> bool:
    key = key_of(tag)
    return any(t == tag or (t.endswith(":") and key == t[:-1]) for t in tombstones)


_NOTED: set[tuple[str, str]] = set()   # (replaced, replacing) already named by this process


def one_value_per_reserved_key(tags: Iterable[str]) -> list[str]:
    """SPEC 2.3: a record never carries two tags with the same reserved key.

    The later tag replaces the earlier (the spec's rule for an add of a
    reserved-key tag, SPEC 3.3.1 step 4): a higher layer over a lower one,
    a later line over an earlier one. Each tag replaced is named once per
    process on stderr; an identical repeat is one tag, kept at its later
    place, and names nothing. Other tags keep their order; ``effort:`` is
    not touched here. Never raises.
    """
    out: list[str] = []
    for tag in tags:
        key = key_of(tag) if isinstance(tag, str) else None
        if key in RESERVED_KEYS:
            for old in [t for t in out if isinstance(t, str) and key_of(t) == key]:
                if old != tag and (old, tag) not in _NOTED:
                    _NOTED.add((old, tag))
                    print(f"alr-emit: {key}: holds one value; {tag!r} replaces {old!r}",
                          file=sys.stderr)
                out.remove(old)
        out.append(tag)
    return out


def lower_resolved(lower: Layers) -> list[str]:
    """The lower layers merged: dedupe, single-valued keys top-down."""
    merged: list[str] = []
    for _, tags in lower.ordered():
        for tag in tags:
            key = key_of(tag)
            if key in RESERVED_KEYS:
                merged.append(tag)          # one_value_per_reserved_key decides below
                continue
            if key in ONE_VALUE_KEYS:
                merged = [t for t in merged if key_of(t) != key]
            if tag not in merged:
                merged.append(tag)
    return one_value_per_reserved_key(merged)


def effective(session: SessionLayer, lower: Layers) -> list[str]:
    """The tags in force: lower layers, minus tombstones, then the session.

    A single-valued key holds one value however the layers were written (a
    session layer adopted from elsewhere may hold two): the later tag wins,
    and a replaced reserved-key tag is named (``one_value_per_reserved_key``).
    """
    kept = [t for t in lower_resolved(lower) if not _tombstoned(t, session.tombstones)]
    return session_over(kept, session.tags)


def session_over(lower_tags: Sequence[str], session_tags: Sequence[str]) -> list[str]:
    """A session's own tags over the lower tags already resolved (tombstones
    applied): the one rule for a single-valued key on every tag path. A
    session tag of a single-valued key replaces the lower value, and a later
    session tag the earlier one."""
    own_keys = {key_of(t) for t in session_tags} & (ONE_VALUE_KEYS - RESERVED_KEYS)
    out = [t for t in lower_tags if key_of(t) not in own_keys]
    for tag in dict.fromkeys(session_tags):
        key = key_of(tag)
        if key in RESERVED_KEYS:
            out.append(tag)
            continue
        if key in ONE_VALUE_KEYS:
            out = [t for t in out if key_of(t) != key]
        if tag not in out:
            out.append(tag)
    return one_value_per_reserved_key(out)


def _drop(session: SessionLayer, lower: Layers, pred) -> SessionLayer:
    """Remove every effective tag matching ``pred``: session tags go, lower
    tags get a tombstone."""
    tags = [t for t in session.tags if not pred(t)]
    stones = list(session.tombstones)
    for tag in lower_resolved(lower):
        if pred(tag) and not _tombstoned(tag, stones):
            stones.append(tag)
    return SessionLayer(tags, stones)


def _lift(session: SessionLayer, tag: str) -> SessionLayer:
    return SessionLayer(session.tags, [t for t in session.tombstones if t != tag])


def _add_one(session: SessionLayer, lower: Layers, tag: str) -> SessionLayer:
    key = key_of(tag)
    session = _lift(session, tag)
    tags = list(session.tags)
    if key in RESERVED_KEYS:
        tags = [t for t in one_value_per_reserved_key([*tags, tag]) if t != tag]
    elif key in ONE_VALUE_KEYS:
        tags = [t for t in tags if key_of(t) != key]
    if tag not in tags and tag not in effective(SessionLayer(tags, session.tombstones), lower):
        tags.append(tag)
    return SessionLayer(tags, session.tombstones)


def add(session: SessionLayer, lower: Layers, tags: Sequence[str]) -> SessionLayer:
    """``/alr-tag add``: add each tag in order; a single-valued key's add
    replaces its value."""
    _require_valid(tags)
    for tag in tags:
        session = _add_one(session, lower, tag)
    return session


def set_(session: SessionLayer, lower: Layers, tags: Sequence[str]) -> SessionLayer:
    """``/alr-tag set``: replace the WHOLE session layer (tombstones too)."""
    _require_valid(tags)
    for key in ONE_VALUE_KEYS:
        values = {t for t in tags if key_of(t) == key}
        if len(values) > 1:
            raise TagRefused("single_valued_conflict",
                             f"{key}: is single-valued; got {' '.join(sorted(values))}")
    fresh = add(SessionLayer(), lower, tags)
    # keep the operator's order for the session layer
    return SessionLayer([t for t in tags if t in fresh.tags]
                        + [t for t in fresh.tags if t not in tags], fresh.tombstones)


def rm(session: SessionLayer, lower: Layers, items: Sequence[str]) -> SessionLayer:
    """``/alr-tag rm``: remove a tag, or every tag of a key (``team:``)."""
    for item in items:
        if item.endswith(":") and TAG_PATTERN.fullmatch(item):
            continue
        bad = check_tag(item)
        if bad and bad[0] == "invalid_tag":
            raise TagRefused(*bad)
    for item in items:
        if item.endswith(":"):
            key = item[:-1]
            session = _drop(session, lower, lambda t, k=key: key_of(t) == k)
        else:
            session = _drop(session, lower, lambda t, i=item: t == i)
    return session


def clear(session: SessionLayer) -> SessionLayer:
    """``/alr-tag clear``: empty the session layer; lower layers apply again."""
    return SessionLayer()
