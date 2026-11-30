"""``alr install|uninstall`` without --yes show a preview, never "the plan"
("plan" in alr means a cost plan): a heading line, the help words."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest

from alr_emit import kit
from alr_emit.viewer import cli

EVENTS = {"Stop": kit.hook_command("sample", "--event Stop")}
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A harness of its own (one hook in .sample/settings.json) and a scratch home."""
    install, uninstall = kit.json_hook_plans("sample", ".sample/settings.json", EVENTS)
    monkeypatch.setitem(kit.HARNESSES, "sample",
                        kit.Harness("sample", "Sample", install, uninstall))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "home" / ".alr-emit" / "records.jsonl"))
    path = tmp_path / "scratch-home"
    path.mkdir()
    return path


def _run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


INSTALL_HEADING = ("Install preview: alr install sample would make these changes. "
                   "Nothing is written until you run it with --yes.")
UNINSTALL_HEADING = ("Uninstall preview: alr uninstall sample would make these changes. "
                     "Nothing is written until you run it with --yes.")


def test_the_install_preview_opens_with_its_heading_and_writes_nothing(home):
    code, out = _run("install", "sample", "--home", str(home))
    assert code == 0
    assert out.splitlines()[0] == INSTALL_HEADING, out
    assert out.splitlines()[-1] == "nothing changed; run again with --yes to apply these changes"
    assert not (home / ".sample" / "settings.json").exists()
    assert "plan" not in out


def test_with_yes_there_is_no_preview_heading(home):
    code, out = _run("install", "sample", "--home", str(home), "--yes")
    assert code == 0 and "installed for sample" in out
    assert "preview" not in out


def test_an_install_with_nothing_left_says_it_would_change_nothing(home):
    assert _run("install", "sample", "--home", str(home), "--yes")[0] == 0
    code, out = _run("install", "sample", "--home", str(home))
    assert code == 0
    assert out.splitlines()[0] == "Install preview: alr install sample would change nothing."


def test_the_uninstall_preview_opens_with_its_heading(home):
    assert _run("install", "sample", "--home", str(home), "--yes")[0] == 0
    code, out = _run("uninstall", "sample", "--home", str(home))
    assert code == 0
    assert out.splitlines()[0] == UNINSTALL_HEADING, out
    assert out.splitlines()[-1] == "nothing changed; run again with --yes to apply these changes"
    assert (home / ".sample" / "settings.json").exists()


def _help(*argv: str, monkeypatch) -> str:
    monkeypatch.setenv("COLUMNS", "80")
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        cli.build_parser().parse_args([*argv, "--help"])
    return out.getvalue()


def test_the_help_says_preview_and_apply_these_changes(monkeypatch):
    top = " ".join(_help(monkeypatch=monkeypatch).split())
    assert "wire the emitters into a harness (shows a preview first)" in top
    assert "remove what install added (shows a preview first; records are kept)" in top
    assert "the plan" not in top
    for verb in ("install", "uninstall"):
        text = _help(verb, monkeypatch=monkeypatch)
        assert "apply these changes" in " ".join(text.split())
        assert "the plan" not in text
        assert len(text.splitlines()) <= 24, (verb, len(text.splitlines()))


def test_the_readme_and_try_call_it_a_preview():
    readme = ROOT.joinpath("README.md").read_text(encoding="utf-8")
    assert "alr install <harness>            # shows a preview: each file it would change" in readme
    assert "shows the plan" not in readme
    try_md = ROOT.joinpath("kit", "TRY.md").read_text(encoding="utf-8")
    assert "Every install shows you a preview first" in try_md
    for old in ("its plan first", "the plan shows", "the plan says", "and the plan\n"):
        assert old not in try_md, old


def test_the_wheel_help_names_the_pypi_fallback(monkeypatch):
    text = " ".join(_help("install", monkeypatch=monkeypatch).split())
    assert ("--wheel FILE hermes only: the alr-emit wheel Hermes's package manager installs "
            "(default: the one a former install kept, else the one this alr was installed "
            "from; with none, Hermes's package manager installs alr-emit==<this version> "
            "from PyPI)") in text
