"""The shipped words say "managed": the old profile name appears in the package
only as the alias table, and in the docs only where the alias is explained."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from alr_emit import config as cf

ROOT = Path(cf.__file__).resolve().parents[1]
OLD = "fab" + "ric"
WORD = re.compile(OLD + "(?!at)", re.IGNORECASE)    # not the different word "fabricated"
TABLE_LINE = 'PROFILE_ALIASES = {"' + OLD + '": "managed"}'
LINE = ('alr: profile "' + OLD + '" is deprecated; use "managed" '
        "(accepted until the next release)")


def hits(path: Path) -> list[tuple[int, str]]:
    return [(n, line.strip())
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if WORD.search(line)]


def test_the_package_names_the_old_profile_only_in_the_alias_table():
    found = {p.relative_to(ROOT).as_posix(): hits(p) for p in sorted((ROOT / "alr_emit").rglob("*.py"))}
    found = {name: lines for name, lines in found.items() if lines}
    assert list(found) == ["alr_emit/config.py"]
    assert [text for _, text in found["alr_emit/config.py"]] == [TABLE_LINE]


def test_the_readme_names_it_only_where_the_alias_is_explained():
    readme = ROOT / "MANUAL.md"
    if not readme.exists():
        pytest.skip("no README in this tree")
    assert all("deprecated" in text for _, text in hits(readme))
    flat = " ".join(readme.read_text(encoding="utf-8").split())
    assert LINE in flat
    assert 'profile = "personal" | "managed"' in flat
    assert "`config_locked_managed`" in flat and "config_locked_" + OLD not in flat
    assert "(profile = \"" + OLD + "\")" not in flat


def test_the_try_guide_says_managed():
    guide = ROOT / "kit" / "TRY.md"
    if not guide.exists():
        pytest.skip("no kit guide in this tree")
    assert hits(guide) == []
    assert "managed" in guide.read_text(encoding="utf-8")


def test_the_data_contract_and_its_ledger_export_tests_do_not_use_the_word():
    # the shipped contract and the tests it names describe an exported multi-agent ledger
    # in plain words; the old profile name is not a word for it
    assert hits(ROOT / "alr_emit" / "dashboard" / "DATA_CONTRACT.md") == []
    here = Path(__file__).resolve().parent
    for name in ("dashboard_sets.py", "test_dashboard_ledger_export.py", "test_dashboard_redact.py",
                 "test_dashboard_shares.py"):
        assert hits(here / name) == [], name


RENAMED = ["test_session_commands", "test_config_toml", "test_claude_code_tui_replay", "test_grok_tui_blocked_tag_replay",
           "test_hermes_eager_index_and_commands", "test_reply_journal", "test_hermes_grok_sdk_adapters"]


@pytest.mark.parametrize("name", RENAMED)
def test_the_older_tests_say_managed(name):
    assert hits(Path(__file__).resolve().parent / (name + ".py")) == []
