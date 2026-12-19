"""Every harness version the README, the release notes and TRY cite is one the
stated minimums support: Claude Code 2.1.296 (transcripts from 2.1.251 are
read), Grok Build interactive 1.0.53, the headless Grok Build adapter 1.0.41."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from capture_support import CURRENT_NOTES, doc_path, release_notes

ROOT = Path(__file__).resolve().parents[1]
FILES = ("MANUAL.md", CURRENT_NOTES, "kit/TRY.md")
CLAUDE = re.compile(r"\b2\.1\.(\d+)\b")
GROK = re.compile(r"\b1\.0\.(\d+)\b")


def _paragraphs(text: str) -> list[str]:
    """Paragraphs and list items, each on one line."""
    out: list[str] = []
    for block in re.split(r"\n\s*\n|\n(?=- )", text):
        out.append(" ".join(block.split()))
    return out


@pytest.mark.parametrize("name", FILES)
def test_no_claude_code_version_below_the_minimum(name):
    for para in _paragraphs(doc_path(name).read_text(encoding="utf-8")):
        for m in CLAUDE.finditer(para):
            if int(m.group(1)) >= 296:
                continue
            assert m.group(0) == "2.1.251" and "transcripts written by 2.1.251 or later" in para, para


@pytest.mark.parametrize("name", FILES)
def test_no_grok_build_version_below_the_minimum_it_is_cited_for(name):
    for para in _paragraphs(doc_path(name).read_text(encoding="utf-8")):
        for m in GROK.finditer(para):
            if int(m.group(1)) >= 53:
                continue
            # below the interactive minimum: only the headless adapter's results
            assert int(m.group(1)) >= 41 and ("headless" in para or "alr-emit-grok`" in para), para


def test_the_release_notes_point_only_to_what_they_hold():
    notes = release_notes().read_text(encoding="utf-8")
    assert "this README" not in notes
    assert '"Library use" above' not in notes
    assert "and is not among the documented library functions." in notes
    for name in ("README.md", "MANUAL.md"):
        text = doc_path(name).read_text(encoding="utf-8")
        assert "in the README" not in " ".join(text.split())


def test_the_otel_sink_help_says_whose_cost_it_is():
    from alr_emit.viewer import cli

    parser = cli.build_parser()
    choices = parser._subparsers._group_actions[0]
    [line] = [a.help for a in choices._choices_actions if a.dest == "otel-sink"]
    flat = " ".join(line.split())
    assert "the cost Claude Code itself reports" in flat and "measured" not in flat


def test_the_claude_sdk_target_is_named_the_anthropic_sdk_to_the_user():
    from alr_emit import kit

    harness = kit.HARNESSES["claude-sdk"]
    assert harness.name == "claude-sdk" and harness.title == "Anthropic SDK"
    assert kit.SDK_GUIDE[0].startswith("The Anthropic SDK ")
    assert not [line for line in kit.SDK_GUIDE if "Claude SDK" in line]


@pytest.mark.parametrize("verb", ["install", "uninstall"])
def test_the_install_harness_argument_lists_its_choices(verb):
    from alr_emit import kit
    from alr_emit.viewer import cli

    parser = cli.build_parser()._subparsers._group_actions[0].choices[verb]
    [harness] = [a for a in parser._actions if a.dest == "harness"]
    assert harness.help
    named = {w.strip(",()") for w in harness.help.split()}
    assert set(kit.HARNESSES) <= named


def test_list_file_help_names_the_openalr_home():
    from alr_emit.viewer import cli

    text = " ".join(cli.build_parser()._subparsers._group_actions[0].choices["summary"]
                    .format_help().split())
    assert "state directory" not in text
    assert "else the OpenALR home's)" in text


def test_projects_check_help_names_the_openalr_home():
    from alr_emit.viewer import cli

    projects = cli.build_parser()._subparsers._group_actions[0].choices["projects"]
    check = projects._subparsers._group_actions[0].choices["check"]
    text = " ".join(check.format_help().split())
    assert "state directory" not in text
    assert "else alr-projects.csv in the OpenALR home)" in text


def _flat(name: str) -> str:
    return " ".join(doc_path(name).read_text(encoding="utf-8").split())


def test_the_network_paragraphs_count_the_commands_they_name():
    for name in ("MANUAL.md", "kit/TRY.md"):
        text = _flat(name)
        assert "Two commands open a network connection" not in text, name
        assert "Three commands can open a network connection" not in text, name
        assert "Four commands can open a network connection" in text, name
        assert "`alr send` posts records to the ingest endpoint you configure" in text, name
        assert "`alr install hermes --yes` runs Hermes's own package manager" in text, name


def test_the_readme_links_the_walkthrough_by_url():
    text = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    assert "kit/TRY.md" not in text
    assert text.count("[https://openalr.org/](https://openalr.org/)") >= 2


def test_the_readme_has_no_relative_link():
    """README.md is the PyPI page, where a link to a path in the repository
    leads nowhere: every link is a web address or an anchor on the page."""
    for name in ("README.md", "MANUAL.md"):
        text = doc_path(name).read_text(encoding="utf-8")
        targets = [*re.findall(r"\]\(([^)\s]+)", text),
                   *re.findall(r"^\[[^\]]+\]:\s*(\S+)", text, re.M),
                   *re.findall(r"(?:href|src)=\"([^\"]+)\"", text)]
        assert targets, name
        assert [t for t in targets if not t.startswith(("https://", "http://", "#", "mailto:"))] == [], name


def test_the_demo_counts_the_dashboard_filter_toggles():
    js = (ROOT / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text(encoding="utf-8")
    block = js.split("var DIMENSIONS = [", 1)[1].split("];", 1)[0]
    count = len(re.findall(r"\{ id: \"", block))
    assert f"the {count} filter toggles, Expand all," in _flat("examples/demo/README.md")


def test_try_shows_otel_start_and_no_offline_claim():
    text = _flat("kit/TRY.md")
    assert "Run `alr otel start` once" in text
    assert "offline" not in text
