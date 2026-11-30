"""rc-0.1i re-cut B2: the emitters' ``backfill`` summaries on a console that cannot show a character.

``alr-emit-claude backfill`` and ``alr-emit-grok-tui backfill`` print a summary that names the
root (a path, which can hold any character). On a non-UTF-8 console with no terminal
(Windows cp1252 over ssh) that print raised UnicodeEncodeError after the work was done.
Hook mode is untouched: its stdout is a protocol.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alr_emit import streams
from alr_emit.adapters import claude_code, grok_tui

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ODD = "odd" + chr(0x2713) + "dir"


def _env(tmp_path):
    keep = ("PATH", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA")
    return {**{k: os.environ[k] for k in keep if k in os.environ},
            "HOME": str(tmp_path), "ALR_EMIT_HOME": str(tmp_path), "ALR_EMIT_SINK": str(tmp_path / "records.jsonl"),
            "PYTHONIOENCODING": "cp1252", "PYTHONPATH": str(PACKAGE_ROOT)}


def _run(tmp_path, module, *args):
    proc = subprocess.run(
        [sys.executable, "-m", module, *args], cwd=PACKAGE_ROOT, env=_env(tmp_path),
        capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    return proc, proc.stdout.decode("cp1252", errors="replace"), proc.stderr.decode("cp1252", errors="replace")


@pytest.mark.parametrize("grain", [[], ["--grain", "session"]])
def test_claude_backfill_summary_shows_the_character_as_a_question_mark(tmp_path, grain):
    root = tmp_path / ODD
    root.mkdir()
    proc, out, err = _run(tmp_path, "alr_emit.adapters.claude_code", *grain, "backfill", str(root))
    assert "Traceback" not in err + out and "UnicodeEncodeError" not in err + out, err
    assert proc.returncode == 0, out + err
    assert "emitted 0 record(s) from 0 transcript(s) under " in out and "odd?dir" in out


def test_grok_tui_backfill_summary_shows_the_character_as_a_question_mark(tmp_path):
    home = tmp_path / ODD
    (home / "sessions").mkdir(parents=True)
    proc, out, err = _run(tmp_path, "alr_emit.adapters.grok_tui", "backfill", str(home))
    assert "Traceback" not in err + out and "UnicodeEncodeError" not in err + out, err
    assert proc.returncode == 0, out + err
    assert "emitted 0 record(s) from 0 of 0 session(s) under " in out and "odd?dir" in out


@pytest.mark.parametrize("module, backfill", [
    (claude_code, ["backfill"]), (grok_tui, ["backfill"])])
def test_backfill_makes_the_streams_safe_and_hook_mode_never_does(
        module, backfill, tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(module, "own_streams", lambda: calls.append("own"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    sink = ["--sink", str(tmp_path / "records.jsonl")]
    (tmp_path / "home" / "sessions").mkdir(parents=True)
    assert module.main([*sink, *backfill, str(tmp_path / "home")]) == 0
    assert calls == ["own"]
    calls.clear()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    module.main(sink)   # hook mode (no subcommand), nothing on stdin
    assert calls == []


def test_own_streams_is_the_one_helper_alr_uses_too():
    from alr_emit.viewer import cli
    assert cli.own_streams is streams.own_streams
