"""README, kit/TRY.md and the Hermes plugin README say what the code does:
the Grok hook events, the Hermes install, the Claude Code command files, the
config precedence and where a project log_dir stands."""

from __future__ import annotations

from pathlib import Path

from alr_emit import config as cf
from alr_emit import kit

ROOT = Path(__file__).resolve().parents[1]
NUMBER_WORDS = {5: "five", 6: "six", 7: "seven", 8: "eight"}


def _text(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _install_row(harness: str) -> str:
    table = _text("README.md").split("| harness | what `alr install` does |", 1)[1]
    return next(line for line in table.splitlines()
                if line.startswith(f"| `{harness}` | "))


def test_the_grok_row_names_every_hook_event_the_kit_writes():
    row = _install_row("grok")
    listed = row.split("alr-emit.json` (", 1)[1].split(")", 1)[0]
    assert [e.strip(" `") for e in listed.split(",")] == list(kit.GROK_EVENTS)


def test_the_hermes_row_says_the_install_runs_not_that_it_prints_steps():
    row = _install_row("hermes")
    assert "prints the steps" not in row
    assert "`hermes plugins enable alr-emit`" in row
    assert "restarts a running gateway, and proves the load" in row


def test_try_names_every_claude_code_command_file_and_their_count():
    files = [f"{name}.md" for name in kit.CLAUDE_COMMAND_FILES]
    text = " ".join(_text("kit", "TRY.md").split())
    count = NUMBER_WORDS[len(files)]
    assert f"and {count} command files to `~/.claude/commands/`" in text
    listed = text.split(f"It also adds {count} command files, ", 1)[1].split(", to ", 1)[0]
    assert sorted(part.strip(" `") for part in listed.replace(", and ", ", ").replace(" and ", ", ").split(",")) == \
        sorted(files)


def test_the_precedence_line_names_every_layer_in_order():
    text = " ".join(_text("README.md").split())
    line = text.split("Precedence: ", 1)[1].split(", where", 1)[0]
    order = [part.split(" (", 1)[0].strip() for part in line.split(" > ")]
    assert order == ["session", "flag", "env", "user", "project", "default"]
    # the order above is checked against the README text only; this part checks
    # only that load_config takes a flag's value over the default
    resolved = cf.load_config(None, {"HOME": str(ROOT / "no-such-home")},
                              flags={"task_class": "batch"})
    assert resolved.sources["task_class"] == "flag"


def test_the_hermes_plugin_readme_does_not_offer_a_project_log_dir():
    text = " ".join(_text("plugins", "hermes", "README.md").split())
    assert "a project `.alr/config.toml` from the gateway's working directory" not in text
    assert "a `log_dir` in a project `.alr/config.toml` is refused" in text
    assert "log_dir" in cf.NEVER_FROM_PROJECT


def test_try_says_both_hermes_wheel_paths():
    """With a wheel the install keeps it and alr-emit comes from it; with none (a PyPI install)
    Hermes's package manager installs the exact pin from PyPI. No line may say a missing
    wheel stops the install."""
    from alr_emit import __version__
    text = " ".join(_text("kit", "TRY.md").split())
    para = text.split("With a wheel at hand (", 1)[1].split("Then open a new `hermes chat`", 1)[0]
    assert "the install keeps it and alr-emit comes from that wheel, not from PyPI" in para
    assert "offline" not in para
    assert "With none (you installed with `uv tool install alr-emit`)" in para
    assert f"installs `alr-emit=={__version__}` from PyPI" in para
    assert "if the install cannot find it, it says so" not in text
    assert "alr-emit comes from the wheel." not in text
