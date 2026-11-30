"""The smoke subset: a push to main runs only the tests marked ``smoke`` on its Windows
leg; every other job, and every tag or manual run, runs the whole suite."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"
SMOKE_RUN = "        run: python -m pytest tests ${{ runner.os == 'Windows' && '-m smoke' || '' }}\n"


def _job(name: str) -> str:
    text = CI.read_text(encoding="utf-8")
    start = text.index(f"\n  {name}:\n")
    nxt = [text.index(f"\n  {other}:\n") for other in ("messages", "quick", "full", "smoke")
           if other != name and text.index(f"\n  {other}:\n") > start]
    return text[start:min(nxt)] if nxt else text[start:]


def test_only_the_main_push_windows_leg_runs_the_marked_subset():
    smoke = _job("smoke")
    assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in smoke
    assert SMOKE_RUN in smoke
    for other in ("messages", "quick", "full"):
        assert "-m smoke" not in _job(other), other


def test_the_marker_is_registered():
    assert '"smoke: the small subset a push to main runs on its Windows leg' in (
        ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_the_subset_is_small_and_covers_kit_home_guard_sink_and_cli():
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-m", "smoke",
                           "-p", "no:cacheprovider", "tests"], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300,
                          check=False, stdin=subprocess.DEVNULL,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert done.returncode == 0, done.stdout + done.stderr
    ids = [line for line in done.stdout.splitlines() if "::" in line]
    files = {line.split("::", 1)[0].replace(os.sep, "/") for line in ids}
    assert 10 <= len(ids) <= 40, ids
    assert {"tests/test_kit.py", "tests/test_kit_hermes.py", "tests/test_home_guard_windows.py",
            "tests/test_alr_emit.py", "tests/test_malformed_readers.py"} == files, files
