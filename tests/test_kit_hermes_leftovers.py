"""The Hermes uninstall leaves nothing of alr-emit behind, and ``alr check`` says nothing
about a Hermes alr has not installed.

The reported shapes (Linux and Windows): the uninstall left the plugin folder holding only
``__pycache__``; ``plugins.disabled`` kept ``- alr-emit``; the uninstall printed the
install's gateway line; and ``alr check`` then reported Hermes problems (old errors.log
lines, a ``plugin.yaml`` the uninstall had deleted read as an old copy) with the install as
the recovery.
"""

from __future__ import annotations

import pytest
from fake_hermes import hermes_left, profile_layout
from test_kit_hermes import check, files_of, install, run, target_of

from alr_emit import kit


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def _uninstall(home_dir):
    return run("uninstall", "hermes", "--home", str(home_dir), "--yes")


def _leave_pycache(target):
    cache = target / "plugins" / "alr-emit" / "__pycache__"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "__init__.cpython-314.pyc").write_bytes(b"\x00compiled")


def test_the_uninstall_removes_pycache_and_the_empty_folder(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    target = target_of(home)
    _leave_pycache(target)    # Hermes imported the plugin: Python compiled it
    code, out = _uninstall(home)
    assert code == 0, out
    assert not (target / "plugins" / "alr-emit").exists()
    assert files_of(home) == hermes_left(home)


def test_the_uninstall_takes_alr_emit_out_of_plugins_disabled(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    target = target_of(home)
    config = target / "config.yaml"
    # As Hermes leaves it after `hermes plugins disable alr-emit`.
    config.write_text("model: x\nplugins:\n  enabled: []\n  disabled:\n  - alr-emit\n"
                      "  - other\nother: 1\n", encoding="utf-8")
    code, out = _uninstall(home)
    assert code == 0, out
    assert "removed alr-emit from plugins.disabled" in out and "kept a copy" in out
    text = config.read_text(encoding="utf-8")
    assert "alr-emit" not in text
    assert text == "model: x\nplugins:\n  enabled: []\n  disabled:\n  - other\nother: 1\n"
    assert kit.plugin_lists(text) == (set(), {"other"})


def test_the_disabled_edit_keeps_every_other_line():
    block = "plugins:\n  enabled: []\n  disabled:\n  - alr-emit\nmodel: m\n"
    assert kit.drop_disabled_text(block) == "plugins:\n  enabled: []\n  disabled: []\nmodel: m\n"
    flow = "plugins:\n  disabled: [a, alr-emit, b]\n"
    assert kit.drop_disabled_text(flow) == "plugins:\n  disabled: [a, b]\n"
    assert kit.drop_disabled_text("plugins:\n  enabled:\n  - alr-emit\n") is None
    crlf = "plugins:\r\n  disabled:\r\n    - alr-emit\r\n    - x\r\n"
    assert kit.drop_disabled_text(crlf) == "plugins:\r\n  disabled:\r\n    - x\r\n"


def test_the_uninstall_prints_its_own_gateway_line(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    code, out = _uninstall(home)
    assert code == 0, out
    assert "nothing has the plugin loaded" in out
    assert "loads the plugin" not in out
    assert install(home, "--yes")[0] == 0
    fake_hermes.set("gateway", "running")
    code, out = _uninstall(home)
    assert "no longer loads the plugin" in out and "new environment" not in out


def test_check_says_nothing_about_a_hermes_alr_has_not_installed(home, fake_hermes):
    target = target_of(home)
    (target / "logs").mkdir(parents=True)
    (target / "logs" / "errors.log").write_text(
        "Failed to load plugin 'alr-emit': No module named 'alr_emit'\n", encoding="utf-8")
    assert "hermes" not in check(home)[1].lower()
    _leave_pycache(target)    # a folder an uninstall left with only __pycache__ in it
    (target / "config.yaml").write_text("plugins:\n  enabled: []\n  disabled:\n  - alr-emit\n",
                                        encoding="utf-8")
    out = check(home)[1]
    assert "plugin.yaml" not in out and "plugins.disabled" not in out
    assert "Failed to load" not in out and "recover with" not in out


def test_check_after_an_uninstall_is_quiet(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    target = target_of(home)
    (target / "logs").mkdir(parents=True, exist_ok=True)
    with (target / "logs" / "errors.log").open("a", encoding="utf-8") as fh:
        fh.write("Failed to load plugin 'alr-emit': No module named 'alr_emit'\n")
    _leave_pycache(target)
    assert _uninstall(home)[0] == 0
    out = check(home)[1]
    assert "recover with" not in out and "Failed to load" not in out
