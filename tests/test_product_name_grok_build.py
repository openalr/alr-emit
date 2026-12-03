"""The product is called Grok Build: no package source string and no README line says the old name."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLD = re.compile(r"grok\s+cli", re.IGNORECASE)


def _hits(paths):
    """Each place the old name stands, even where a line wrap splits it."""
    found = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for match in OLD.finditer(text):
            found.append(f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, match.start()) + 1}")
    return found


def test_no_package_source_says_the_old_product_name():
    assert _hits(sorted((ROOT / "alr_emit").rglob("*.py"))) == []


def test_no_readme_line_says_the_old_product_name():
    assert _hits([ROOT / "README.md", ROOT / "MANUAL.md"]) == []


def test_the_readme_and_the_try_kit_say_the_product_name():
    assert "Grok Build" in (ROOT / "MANUAL.md").read_text(encoding="utf-8")
    assert "Grok Build" in (ROOT / "kit" / "TRY.md").read_text(encoding="utf-8")


_TEXT_SUFFIXES = {".py", ".md", ".js", ".css", ".yaml", ".yml", ".json", ".toml", ".txt"}


def _text_files(directory):
    """The text files under a directory, bytecode and caches left out."""
    return sorted(p for p in directory.rglob("*")
                  if p.is_file() and p.suffix in _TEXT_SUFFIXES and "__pycache__" not in p.parts)


def test_no_dashboard_asset_or_contract_says_the_old_product_name():
    dashboard = ROOT / "alr_emit" / "dashboard"
    paths = [dashboard / "static" / "dashboard.js", dashboard / "DATA_CONTRACT.md"]
    assert all(p.is_file() for p in paths)
    assert _hits(paths) == []


def test_the_try_kit_and_the_plugins_do_not_say_the_old_product_name():
    paths = [ROOT / "kit" / "TRY.md", *_text_files(ROOT / "plugins")]
    assert len(paths) > 1
    assert _hits(paths) == []
