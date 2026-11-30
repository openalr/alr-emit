"""The words for the emit path's tag layers name every layer it reads.

A record the headless Grok Build or the Anthropic SDK adapter builds takes
config ``default_tags``, ``.alr-tags``, ``ALR_TAGS`` and the session's tag
file (``tags.resolve_tags``); a backfill reads no project layer. The
``alr install claude-sdk`` text and the README say so.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from alr_emit import kit

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("default_tags", ".alr-tags", "ALR_TAGS", "tag file")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(start: str, end: str) -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    return _flat(text[text.index(start):text.index(end)])


def test_the_claude_sdk_install_text_names_every_layer():
    guide = _flat(" ".join(kit.SDK_GUIDE))
    assert [w for w in LAYERS if w not in guide] == []
    assert "project config" in guide and "user config" in guide


def test_the_readme_names_every_layer_for_the_headless_adapters():
    other = _section("### Other harnesses", "### Privacy")
    assert [w for w in LAYERS if w not in other] == []
    hooks = _section("### The commands in a session", "### Claude Code")
    assert [w for w in LAYERS if w not in hooks] == []


def test_the_readme_backfill_line_names_its_layers():
    other = _section("### Other harnesses", "### Privacy")
    backfill = other[other.index("backfill` replay"):]
    assert "user config's `default_tags`" in backfill and "`ALR_TAGS`" in backfill
    assert "never read a project config or `.alr-tags`" in backfill


def test_the_readme_says_an_unreadable_config_leaves_the_record_untagged():
    text = _section("## Tagging at emit", "### The commands in a session")
    assert "cannot be read when a record's tags are resolved" in text
    assert "the record is left untagged" in text and "The record is still written." in text
    assert "This holds on both paths" in text


def test_an_unreadable_config_leaves_both_paths_untagged(tmp_path, monkeypatch, capsys):
    from alr_emit import taghook, tags

    (tmp_path / "xdg" / "openalr").mkdir(parents=True)
    (tmp_path / "xdg" / "openalr" / "config.toml").write_text('default_tags = ["a"\n',
                                                             encoding="utf-8")
    (tmp_path / "home").mkdir()
    (tmp_path / "cwd").mkdir()
    for name, value in {"HOME": tmp_path / "home", "XDG_CONFIG_HOME": tmp_path / "xdg",
                        "XDG_STATE_HOME": tmp_path / "state",
                        "ALR_EMIT_HOME": tmp_path / "emit"}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setenv("ALR_TAGS", "project:x")
    assert tags.stamp("anthropic-sdk", "s-1", str(tmp_path / "cwd")) is None
    assert taghook.tags_now("claude-code", "s-1", str(tmp_path / "cwd")) is None
    assert capsys.readouterr().err.count("record left untagged") == 2


def test_the_readme_says_an_unreadable_project_config_contributes_nothing():
    text = _section("## Tagging at emit", "### The commands in a session")
    assert "your user config" in text and "user or project config" not in text
    assert "A project config never leaves a record untagged." in text
    assert "One that cannot be read, or is not valid TOML, contributes nothing" in text
    assert "a bad value in one drops that key only" in text
    assert "the other layers still apply, with no note, on both paths" in text


@pytest.mark.parametrize("body, own", [
    ('default_tags = ["p"\n', []), ("transmit = 5\n", []), ("default_tags = 5\n", []),
    ("required_tags = 7\n", []), ('default_tags = ["p"]\nrequired_tags = 7\n', ["p"]),
    (b"\xff\xfe not utf-8\n", [])])
def test_an_unreadable_project_config_leaves_the_other_layers(tmp_path, monkeypatch,
                                                              capsys, body, own):
    """Both paths: an unreadable project file adds nothing, a bad value drops
    that key only, and the user config and ALR_TAGS still tag the record."""
    from alr_emit import taghook, tags

    (tmp_path / "xdg" / "openalr").mkdir(parents=True)
    (tmp_path / "xdg" / "openalr" / "config.toml").write_text(
        'repo_settings = "trusted"\ndefault_tags = ["u"]\n', encoding="utf-8")
    (tmp_path / "home").mkdir()
    (tmp_path / "cwd" / ".alr").mkdir(parents=True)
    (tmp_path / "cwd" / ".git").mkdir()
    proj = tmp_path / "cwd" / ".alr" / "config.toml"
    if isinstance(body, bytes):
        proj.write_bytes(body)
    else:
        proj.write_text(body, encoding="utf-8")
    for name, value in {"HOME": tmp_path / "home", "XDG_CONFIG_HOME": tmp_path / "xdg",
                        "XDG_STATE_HOME": tmp_path / "state",
                        "ALR_EMIT_HOME": tmp_path / "emit"}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setenv("ALR_TAGS", "project:x")
    cwd = str(tmp_path / "cwd")
    want = [*own, "u", "project:x"]
    assert tags.stamp("anthropic-sdk", "s-1", cwd) == want
    assert taghook.tags_now("claude-code", "s-1", cwd) == want
    assert capsys.readouterr().err == ""
