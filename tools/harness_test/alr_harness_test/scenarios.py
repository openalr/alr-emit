"""The scenarios, as data. Claude Code first; the other harnesses are stubs."""

from __future__ import annotations

from typing import Any

from .scenario import Scenario, load

P = "@prompt"


def _send(text: str) -> list[dict[str, Any]]:
    return [{"kind": "send", "text": text}, {"kind": "wait", "marker": P, "stable_for": 0.5}]


def _file(which: str, check: str, **args: Any) -> dict[str, Any]:
    return {"kind": "expect_file", "file": which, "check": check, "args": args, "timeout": 10}


def _reply(index: int, prefix: str | None = None, contains: str | None = None) -> list[dict[str, Any]]:
    steps = [_file("replies", "count", n=index)]
    if prefix is not None:
        steps.append(_file("replies", "field_startswith", index=-1, field="reply", prefix=prefix))
    if contains is not None:
        steps.append(_file("replies", "field_contains", index=-1, field="reply", text=contains))
    steps.append({"kind": "expect_screen", "matches_reply": "last"})
    return steps


CLAUDE_CODE_DATA: list[dict[str, Any]] = [
    {
        "id": "tag-command-replies",
        "title": "the tag command answers each of its six forms and writes a change only when tags change",
        "harness": "claude-code",
        "steps": [
            *_send("/alr-tag add team:alpha review"),
            *_reply(1, prefix="alr tags: (none) →"),
            _file("changes", "count", n=1),
            _file("changes", "field_equals", index=-1, field="effective_from_turn", value=1),
            *_send("/alr-tag list"),
            *_reply(2, prefix="alr tags (from turn 1): team:alpha review"),
            _file("changes", "count", n=1),
            *_send("/alr-tag add review"),
            *_reply(3, prefix="alr tags: unchanged"),
            _file("changes", "count", n=1),
            *_send("/alr-tag rm review"),
            *_reply(4, contains="→"),
            _file("changes", "count", n=2),
            *_send("/alr-tag add café"),
            *_reply(5, prefix="alr tags: refused (invalid_tag)"),
            _file("changes", "count", n=2),
            *_send("/alr-tag clear"),
            *_reply(6, contains="→"),
            _file("changes", "count", n=3),
            _file("records", "count", n=0),
        ],
    },
    {
        "id": "control-command",
        "title": "the control command reports status, stops and restarts metering, each change one journal line",
        "harness": "claude-code",
        "steps": [
            *_send("/alr-ctl status"),
            *_reply(1, prefix="alr: emitting"),
            _file("changes", "count", n=0),
            *_send("/alr-ctl stop checking"),
            *_reply(2, prefix="alr: stopped"),
            _file("changes", "count", n=1),
            *_send("/alr-ctl status"),
            *_reply(3, contains="stopped"),
            _file("changes", "count", n=1),
            *_send("/alr-ctl start"),
            *_reply(4, prefix="alr: emitting from turn 1"),
            _file("changes", "count", n=2),
            *_send("/alr-ctl status"),
            *_reply(5, prefix="alr: emitting"),
            _file("records", "count", n=0),
        ],
    },
    {
        "id": "turns-command",
        "title": "the turns command lists the session's turns and writes nothing",
        "harness": "claude-code",
        "steps": [
            *_send("Reply with the single word ok."),
            {"kind": "expect_file", "file": "records", "check": "count_at_least", "args": {"n": 1},
             "timeout": 120},
            {"kind": "wait", "marker": P, "stable_for": 3.0, "timeout": 120},
            *_send("/alr-turns"),
            *_reply(1, prefix="#"),
            _file("changes", "count", n=0),
            _file("records", "field_equals", index=0, field="turn_index", value=1),
        ],
    },
    {
        "id": "resend-safety",
        "title": "sending the same tag command twice changes tags once and reaches no model",
        "harness": "claude-code",
        "steps": [
            *_send("/alr-tag add review"),
            *_reply(1, prefix="alr tags: (none) →"),
            *_send("/alr-tag add review"),
            *_reply(2, prefix="alr tags: unchanged"),
            _file("changes", "count", n=1),
            _file("records", "count", n=0),
        ],
    },
]

# Stubs: named so the results table has their columns, not written yet.
GROK_DATA: list[dict[str, Any]] = [
    {"id": s["id"], "title": s["title"], "harness": "grok", "pending": True} for s in CLAUDE_CODE_DATA
]
HERMES_DATA: list[dict[str, Any]] = [
    {"id": s["id"], "title": s["title"], "harness": "hermes", "pending": True} for s in CLAUDE_CODE_DATA
]

HARNESS_NAMES = ("claude-code", "grok", "hermes")


def scenarios_for(harness: str) -> list[Scenario]:
    data = {"claude-code": CLAUDE_CODE_DATA, "grok": GROK_DATA, "hermes": HERMES_DATA}
    if harness not in data:
        raise ValueError(f"unknown harness {harness!r}; one of {', '.join(HARNESS_NAMES)}")
    return load(data[harness])
