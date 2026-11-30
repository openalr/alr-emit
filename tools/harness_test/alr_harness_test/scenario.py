"""A scenario is data: a list of steps, each a kind and its arguments.

Step kinds:

- ``send``: ``text`` typed as literal characters, then Enter (two sends).
- ``paste``: ``text`` pasted as one bracketed paste (no Enter).
- ``wait``: ``marker`` on screen and the screen unchanged for ``stable_for``
  seconds, within ``timeout``. The marker ``@prompt`` means the harness's own
  prompt marker.
- ``expect_file``: wait (up to ``timeout`` seconds) for ``check`` to hold on
  ``file`` (records, changes or replies). Where the emitter writes evidence, a
  scenario waits on the file, not the screen.
- ``expect_screen``: ``contains`` text is on the screen, or the screen shows
  the journalled reply (``matches_reply``: ``"last"`` or an index), within
  ``timeout`` seconds (default 10). alr journals a reply before the harness
  shows it, so the screen is read again until it shows it or time is up.

A scenario with ``pending`` set has no steps yet and is reported as not run.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import alr_assert

PROMPT_MARKER = "@prompt"
KINDS = {
    "send": {"text"},
    "paste": {"text"},
    "wait": {"marker", "stable_for", "timeout"},
    "expect_file": {"file", "check", "args", "timeout"},
    "expect_screen": {"contains", "matches_reply", "timeout"},
}
REQUIRED = {
    "send": {"text"},
    "paste": {"text"},
    "wait": {"marker"},
    "expect_file": {"file", "check"},
    "expect_screen": set(),
}


class ScenarioError(ValueError):
    """The scenario data is malformed."""


@dataclass(frozen=True)
class Step:
    kind: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    harness: str
    steps: tuple[Step, ...] = ()
    pending: bool = False
    # User-level config files a step changes (empty for every scenario today).
    touches_user_config: tuple[str, ...] = ()


def _step(where: str, raw: Mapping[str, Any]) -> Step:
    raw = dict(raw)
    kind = raw.pop("kind", None)
    if kind not in KINDS:
        raise ScenarioError(f"{where}: unknown step kind {kind!r}")
    extra = set(raw) - KINDS[kind]
    if extra:
        raise ScenarioError(f"{where}: {kind} takes no {', '.join(sorted(extra))}")
    missing = REQUIRED[kind] - set(raw)
    if missing:
        raise ScenarioError(f"{where}: {kind} needs {', '.join(sorted(missing))}")
    if kind in ("send",) and ("\n" in raw["text"] or "\r" in raw["text"]):
        raise ScenarioError(f"{where}: a send holds no newline (use paste)")
    if kind == "expect_file":
        if raw["file"] not in alr_assert.FILES:
            raise ScenarioError(f"{where}: unknown file {raw['file']!r}")
        if raw["check"] not in alr_assert.CHECKS:
            raise ScenarioError(f"{where}: unknown check {raw['check']!r}")
    if kind == "expect_screen" and not ({"contains", "matches_reply"} & set(raw)):
        raise ScenarioError(f"{where}: expect_screen needs contains or matches_reply")
    return Step(kind, raw)


def scenario_from_dict(raw: Mapping[str, Any]) -> Scenario:
    try:
        sid, title, harness = raw["id"], raw["title"], raw["harness"]
    except KeyError as exc:
        raise ScenarioError(f"scenario lacks {exc.args[0]}") from None
    steps = tuple(_step(f"{sid} step {i}", s) for i, s in enumerate(raw.get("steps", ()), 1))
    pending = bool(raw.get("pending", False))
    if pending == bool(steps):
        raise ScenarioError(f"{sid}: a scenario has steps or is pending, not both and not neither")
    return Scenario(sid, title, harness, steps, pending, tuple(raw.get("touches_user_config", ())))


def load(raws: Iterable[Mapping[str, Any]]) -> list[Scenario]:
    out = [scenario_from_dict(r) for r in raws]
    ids = [s.id for s in out]
    if len(set(ids)) != len(ids):
        raise ScenarioError("duplicate scenario ids")
    return out


def describe_step(step: Step) -> str:
    """One line for the dry-run plan: what the step would send or wait for."""
    a = step.args
    if step.kind == "send":
        return f"type {a['text']!r}, then Enter"
    if step.kind == "paste":
        return f"paste {a['text']!r} (bracketed, no Enter)"
    if step.kind == "wait":
        return f"wait until {a['marker']!r} is on screen and still for {a.get('stable_for', 1.0)}s"
    if step.kind == "expect_file":
        return f"expect {a['file']}: {a['check']} {a.get('args', {})}"
    if "matches_reply" in a:
        return f"expect the screen to show the {a['matches_reply']} journalled reply"
    return f"expect the screen to contain {a['contains']!r}"
