"""The README describes organization price-book keys as the code behaves.

The ``alr prices show`` line it prints for an organization key is real
output (for the format's published test key, configured as ``acme``, and
its signed test vector), and the passage states the rules the code keeps:
user config only, one organization key beside the built-in one, a key shown
by name and id.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import older_price_book
from alr_emit import config as cf
from alr_emit.viewer import cli

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "MANUAL.md").read_text(encoding="utf-8")
FLAT = " ".join(README.split())
VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
RFC_TEST_1_PUBLIC = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # published test key


def _blocks() -> list[str]:
    blocks, current = [], None
    for line in README.splitlines(keepends=True):
        if line.startswith("```"):
            if current is None:
                current = []
            else:
                blocks.append("".join(current))
                current = None
        elif current is not None:
            current.append(line)
    return blocks


def test_the_readme_organization_show_lines_are_real_output(tmp_path, monkeypatch):
    stored = tmp_path / "stored-prices"
    stored.mkdir()
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(stored))
    older_price_book.use_older_bundled_book(monkeypatch, {})
    for name in ("test-book.json", "test-book.json.sig"):
        (stored / name.replace("test-book", "alr-prices-2026-11-12")).write_bytes(
            (VECTORS / name).read_bytes())
    user = cf.user_config_path(os.environ)
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text(f'price_book_keys = ["acme:{RFC_TEST_1_PUBLIC}"]\n', encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["prices", "show"], out=out) == 0
    block = next(b for b in _blocks() if b.startswith("source: stored"))
    assert "the organization key acme" in block
    for line in block.splitlines():
        assert line + "\n" in out.getvalue(), line


def test_the_readme_states_the_rules_the_code_keeps():
    for phrase in (
            "**Organization price books.**",
            ("price_book_keys = [\"acme:<the public key: 44 characters of standard padded "
             "base64>\"]"),
            "The key is added beside the key built into this release, never in its place",
            ("OpenALR trusts at most two price-book keys, the built-in key included, so one "
             "organization key fits"),
            "trusts none of them; the built-in key still verifies",
            ("a repository's `.alr/config.toml` (whatever `repo_settings` says, with or "
             "without `alr trust`), an `ALR_*` variable, or a flag never adds a key"),
            "A key is shown by its name and its key id, never in full",
            "`price_book_keys` is read from your user config only"):
        assert phrase in FLAT, phrase


def test_the_readme_example_key_is_no_key():
    """The example entries carry a placeholder, never a key alr would trust."""
    from alr_emit.viewer import orgkeys

    for line in README.splitlines():
        if line.startswith("price_book_keys = "):
            entry = line.split('"')[1]
            assert orgkeys.parse([entry]).keys == ()
