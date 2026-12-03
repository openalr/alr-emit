"""``phase:`` is an ordinary tag on every profile, the managed one included: no phase
check, no grammar of its own, no single-value rule and no ``effort:`` coupling, and every
harness's hook applies it as it applies any other tag."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from alr_emit import commands, taghook

S = "5e551011-0000-4000-8000-0000000000f6"
PHASE = "phase:ACME-26-C-1202:T8"


@pytest.fixture
def managed(tmp_path, monkeypatch):
    cfg = Path(os.environ["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_bytes(b'profile = "managed"\n')
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "records.jsonl"))
    return tmp_path


def test_the_core_takes_no_phase_check():
    assert "phase_verifier" not in commands.Context.__dataclass_fields__


def test_the_words_about_phase_say_it_is_an_ordinary_tag(managed):
    root = Path(commands.__file__).resolve().parents[1]
    readme = (root / "MANUAL.md").read_text(encoding="utf-8")
    row = next(line for line in readme.splitlines() if line.startswith("| a new `phase:` tag"))
    assert "an ordinary tag" in row and "effort:" not in row and "phase_unverified" not in row
    assert "phase_not_in_effort" not in readme and "invalid_phase" not in readme
    assert "is an ordinary tag on every profile" in " ".join((taghook.__doc__ or "").split())


def test_no_phase_rule_refuses_on_the_managed_profile(managed):
    # any value, a phase of another effort, and a second phase: each is applied
    text = taghook.answer("hermes", S, ("alr-tag", "add phase:p1"), cwd=str(managed))
    assert "refused" not in text and "phase:p1" in text
    taghook.answer("hermes", S, ("alr-tag", "add effort:ACME-26-C-1203"), cwd=str(managed))
    text = taghook.answer("hermes", S, ("alr-tag", f"add {PHASE}"), cwd=str(managed))
    assert "refused" not in text
    assert "phase:p1" in text and PHASE in text and "effort:ACME-26-C-1203" in text


def test_claude_code_applies_a_managed_phase_tag(managed):
    transcript = managed / "t.jsonl"
    transcript.write_bytes(b"")
    out = json.loads(taghook.claude_response({
        "hook_event_name": "UserPromptSubmit", "session_id": S, "cwd": str(managed),
        "transcript_path": str(transcript), "prompt": f"/alr-tag add {PHASE}"}))
    assert out["decision"] == "block" and "refused" not in out["reason"]
    assert PHASE in out["reason"]


def test_grok_applies_a_managed_phase_tag(managed):
    out = json.loads(taghook.grok_response({
        "hook_event_name": "UserPromptSubmit", "sessionId": S, "cwd": str(managed),
        "prompt": f"/alr-tag set {PHASE}"}))
    assert "refused" not in out["reason"] and PHASE in out["reason"]


def test_hermes_applies_a_managed_phase_tag(managed):
    text = taghook.answer("hermes", S, ("alr-tag", f"add {PHASE}"), cwd=str(managed))
    assert "refused" not in text and PHASE in text
    assert "profile managed" in taghook.answer("hermes", S, ("alr-ctl", "status"),
                                               cwd=str(managed))
