"""Shared builders for the Claude Code hook tests."""

from __future__ import annotations

import io
import json
from pathlib import Path

from alr_emit.adapters.claude_code import main

S = "5e551011-0000-4000-8000-0000000000c1"
M = "claude-sonnet-5-5"


def user(n: int, pid: str, text: str, **extra) -> dict:
    entry = {"type": "user", "timestamp": f"2026-10-27T10:00:{n:02d}.000Z", "sessionId": S,
             "promptId": pid, "message": {"role": "user", "content": text}}
    entry.update(extra)
    return entry


def assistant(n: int, mid: str, text: str, out: int, inp: int = 10, tool: bool = False) -> dict:
    content = [{"type": "text", "text": text}]
    if tool:
        content.append({"type": "tool_use", "id": f"t-{mid}", "name": "Bash", "input": {}})
    return {"type": "assistant", "timestamp": f"2026-10-27T10:00:{n:02d}.500Z", "sessionId": S,
            "message": {"id": mid, "model": M, "content": content,
                        "usage": {"input_tokens": inp, "output_tokens": out}}}


def write(path: Path, *entries: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


def append(path: Path, *entries: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")


def records(sink: Path) -> list[dict]:
    if not sink.exists():
        return []
    return [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines() if x.strip()]


def hook(monkeypatch, tmp_path: Path, transcript: Path, name: str, **extra) -> int:
    event = {"hook_event_name": name, "session_id": S, "transcript_path": str(transcript),
             "cwd": str(tmp_path)}
    event.update(extra)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    return main(["--sink", str(tmp_path / "sink" / "r.jsonl"), "--agent-id", "a1",
                 "--event", name])


def renumber_capture(recs: list[dict]) -> list[dict]:
    """The 2.1.296 capture was taken before a prompt that makes no model call stopped
    taking a turn number: its resume turn is t0009 there, and t0005 for a session
    first numbered now (a session already in the sink keeps t0009)."""
    from alr_emit.adapters.claude_code import _deterministic_alr_id

    out = []
    for r in recs:
        if r["request_id"].endswith(":t0009"):
            rid = r["request_id"][:-5] + "t0005"
            r = dict(r, request_id=rid, turn_index=5,
                     alr_id=_deterministic_alr_id(rid, r["attempt"]))
        out.append(r)
    return out
