"""rc-0.1i re-cut B1: ``alr`` writing to a stream that cannot show a character.

Found on Windows over ssh (no terminal, Python writing stdout in cp1252):
``alr install hermes --yes`` raised UnicodeEncodeError while echoing Hermes's
output, after it had disabled the plugin and before it enabled it again.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alr_emit import kit
from alr_emit.viewer import cli
from fake_hermes import hermes_home_of, profile_layout

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SAYS = "done \u2713 \u2192 \u2298"


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def _installed(home, fake_hermes):
    """The plugin installed and enabled (so a second install disables it first)."""
    assert cli.main(["install", "hermes", "--home", str(home), "--yes"], out=io.StringIO()) == 0


def test_a_real_run_with_a_cp1252_pipe_shows_the_character_as_a_question_mark(
        home, fake_hermes, tmp_path):
    _installed(home, fake_hermes)
    fake_hermes.set("disable-says", SAYS)
    env = {**{k: os.environ[k] for k in ("HOME", "ALR_EMIT_HOME", "ALR_EMIT_SINK",
                                          "PATH", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA")
              if k in os.environ},
           "PYTHONIOENCODING": "cp1252", "PYTHONPATH": str(PACKAGE_ROOT)}
    proc = subprocess.run(
        [sys.executable, "-m", "alr_emit.viewer.cli", "install", "hermes", "--home", str(home),
         "--wheel", str(fake_hermes.wheel), "--yes"],
        cwd=PACKAGE_ROOT, env=env, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    out = proc.stdout.decode("cp1252", errors="replace")
    err = proc.stderr.decode("cp1252", errors="replace")
    assert "UnicodeEncodeError" not in err + out and "Traceback" not in err + out, err
    assert proc.returncode == 0, out + err
    assert "  hermes| done ? ? ?\n" in out.replace("\r\n", "\n")
    assert "hermes: enabled alr-emit" in out
    assert "alr-emit" in (hermes_home_of(home) / "config.yaml").read_text(encoding="utf-8")


def test_the_alr_entry_makes_its_own_streams_replace_and_line_buffer(monkeypatch):
    raw_out, raw_err = io.BytesIO(), io.BytesIO()
    fake_out = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
    fake_err = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
    assert not fake_out.line_buffering
    monkeypatch.setattr(sys, "stdout", fake_out)
    monkeypatch.setattr(sys, "stderr", fake_err)
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert fake_out.line_buffering is True
    assert fake_out.errors == "replace" and fake_err.errors == "replace"
    assert fake_out.encoding == "cp1252" and fake_err.encoding == "cp1252"
    fake_out.write("a \u2713\n")          # one line: shown at once, "?" for the character
    # the wrapper writes its newline as os.linesep ("\r\n" on Windows)
    assert raw_out.getvalue().endswith(b"a ?" + os.linesep.encode("ascii"))


def test_a_caller_supplied_out_leaves_the_process_streams_alone(monkeypatch):
    fake_out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", fake_out)
    with pytest.raises(SystemExit):
        cli.main(["--version"], out=io.StringIO())
    assert fake_out.errors == "strict" and not fake_out.line_buffering


def test_a_failure_after_the_disable_says_the_plugin_is_disabled(home, fake_hermes, capsys):
    _installed(home, fake_hermes)
    fake_hermes.set("fail-enable", "no wheel")
    code = cli.main(["install", "hermes", "--home", str(home), "--yes"], out=io.StringIO())
    err = capsys.readouterr().err
    assert code == 1
    assert kit.HERMES_DISABLED_NOTE in err and f"run again: {kit.HERMES_RECOVERY}" in err
    assert "alr-emit" not in (hermes_home_of(home) / "config.yaml").read_text(encoding="utf-8")


def test_an_exception_after_the_disable_says_the_plugin_is_disabled(
        home, fake_hermes, capsys, monkeypatch):
    _installed(home, fake_hermes)
    calls = []

    def boom(out, text):
        calls.append(text)
        raise OSError("console gone")

    monkeypatch.setattr(kit, "_echo", boom)
    code = cli.main(["install", "hermes", "--home", str(home), "--yes"], out=io.StringIO())
    err = capsys.readouterr().err
    assert calls and code == 1
    assert kit.HERMES_DISABLED_NOTE in err and "OSError" in err
    assert f"run again: {kit.HERMES_RECOVERY}" in err



def test_the_notes_carry_the_stream_fix_under_fixed():
    notes = (PACKAGE_ROOT / "RELEASE-rc-0.1i.md")
    if not notes.exists():
        pytest.skip("the published source carries no release notes")
    text = notes.read_text(encoding="utf-8")
    fixed = text.split("\n## If you installed a pre-release build\n", 1)[1].split("\n## ", 1)[0]
    assert "\n## Fixed\n" not in text
    assert "no longer crashes when its output is not a terminal" in fixed
    assert "lines are shown as they are written" in fixed
    assert kit.HERMES_RECOVERY in fixed
    assert "`alr-emit-claude backfill`" in fixed and "`alr-emit-grok-tui backfill`" in fixed
