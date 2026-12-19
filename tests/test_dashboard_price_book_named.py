"""The price book in use, named: its format, dates, origin, models, sha256 and signing key.

The data document names the book (``header.price_book``); the page shows it in a closed Build
Details section and in the headline "Estimate priced from" row. The checks on the data and on
the script's text run without node; the page runs are node's (they skip without it, and CI
runs them).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from importlib import resources
from pathlib import Path

import pytest
from dashboard_page_support import (
    build_site,
    plain_records,
    rec,
    rows_of,
    run_page,
    tables,
    texts,
    unsafe_nodes,
    walk,
    write_jsonl,
)

from alr_emit.dashboard import DATA_VERSION, build_data
from alr_emit.dashboard import builder as builder_mod
from alr_emit.dashboard import site as site_mod
from alr_emit.viewer import orgkeys, pricesig
from alr_emit.viewer.pricebook import BUNDLED

SCRIPT = Path(builder_mod.__file__).parent / "static" / "dashboard.js"
BUILT_IN_ID = pricesig.key_id(pricesig.PRODUCTION_KEY)
# A synthetic organization key: 32 bytes of base64, never a real key.
ORG_TEXT = base64.b64encode(bytes(range(32))).decode("ascii")
ORG = orgkeys.OrgKey("example-org", ORG_TEXT)


def bundled_bytes() -> bytes:
    return resources.files("alr_emit.viewer").joinpath(BUNDLED).read_bytes()


def records_file(tmp_path: Path) -> Path:
    return write_jsonl(tmp_path / "r.jsonl", [rec(cost_usd=1.0, cost_basis="metered")])


# ---------------------------------------------------------------- the data document


def test_the_bundled_book_is_named_by_format_sha256_and_the_built_in_key(tmp_path):
    book = build_data([records_file(tmp_path)], tz="utc")["header"]["price_book"]
    raw = bundled_bytes()
    assert DATA_VERSION == "10"
    assert book["format"] == json.loads(raw)["alr_schema"]
    assert book["sha256"] == hashlib.sha256(raw).hexdigest()
    assert book["signing_key_kind"] == "built_in"
    assert book["signing_key_id"] == BUILT_IN_ID
    assert "signing_key_name" not in book
    # never the key text itself
    assert pricesig.PRODUCTION_KEY not in json.dumps(book)


def test_a_price_book_file_is_named_by_its_own_sha256_and_is_unsigned(tmp_path):
    path = tmp_path / "book.json"
    path.write_bytes(bundled_bytes() + b"\n")          # the same book, other bytes
    book = build_data([records_file(tmp_path)], price_book=path, tz="utc")["header"]["price_book"]
    assert book["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert book["signing_key_kind"] == "unsigned" and book["signing_key_id"] is None


def test_an_organization_key_is_named_by_name_and_id_and_a_redacted_build_drops_the_name(
        tmp_path, monkeypatch):
    monkeypatch.setattr(builder_mod, "signing_key_id", lambda book: ORG.key_id)
    monkeypatch.setattr(orgkeys, "configured", lambda env=None: orgkeys.OrgKeys((ORG,)))
    path = records_file(tmp_path)
    plain = build_data([path], tz="utc")["header"]["price_book"]
    assert (plain["signing_key_kind"], plain["signing_key_id"], plain["signing_key_name"]) == \
        ("organization", ORG.key_id, "example-org")
    redacted = build_data([path], tz="utc", redact=True)
    book = redacted["header"]["price_book"]
    assert (book["signing_key_kind"], book["signing_key_id"]) == ("organization", ORG.key_id)
    assert "signing_key_name" not in book
    text = json.dumps(redacted)
    assert "example-org" not in text and ORG_TEXT not in text


def test_a_book_whose_signature_cannot_be_checked_is_not_verified(tmp_path, monkeypatch):
    monkeypatch.setattr(builder_mod, "signing_key_id", lambda book: None)
    book = build_data([records_file(tmp_path)], tz="utc")["header"]["price_book"]
    assert (book["signing_key_kind"], book["signing_key_id"]) == ("not_verified", None)


# ---------------------------------------------------------------- the script's text (no node)


def _function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    end = source.index("\n  }\n", start)
    return source[start:end]


def test_the_script_puts_the_book_in_a_closed_build_details_below_the_header():
    source = SCRIPT.read_text(encoding="utf-8")
    assert 'var KNOWN_VERSION = "10";' in source
    body = _function(source, "buildDetails")
    assert 'el("details")' in body and 'el("summary", "Build Details")' in body
    assert "open" not in body                      # closed by default
    model = _function(source, "buildDetailsModel")
    for label in ("Price Book Format", "Price Book As Of", "Price Book Published At",
                  "Price Book Origin", "Price Book Models", "Price Book SHA-256",
                  "Price Book Signing Key"):
        assert f'"{label}"' in model
    render = _function(source, "render")
    assert re.search(r"header\(app, doc\);\s*contentsNav\(app\);\s*detailsDoc = doc;\s*detailsShown = buildDetails\(app, doc\);", render)


def test_about_these_numbers_is_gone_and_what_only_it_said_is_in_build_details():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "About these numbers" not in source and "aboutScreen" not in source
    model = _function(source, "buildDetailsModel")
    for label in ("Data Version", "Engine Version", "Document Schemas Read", "Time Zone", "Redacted Build",
                  "Synthetic Records", "Price Book Label", "Price Book Version"):
        assert f'"{label}"' in model, label
    assert "counts: BUILD_COUNTS" in model and "inputs:" in model
    # the two-bases rule belongs to no table of Build Details: it is a note under Cost's table
    assert "BUILD_RULE" not in model and 'el("p", BUILD_RULE, "note")' in _function(source, "costPanel")
    body = _function(source, "buildDetails")
    assert 'tableWrap("Build Details: record counts"' in body and 'tableWrap("Build Details: inputs"' in body
    assert 'headers: ["Path", "SHA-256", "Bytes"]' in body and "model.rule" not in body


def test_the_headline_names_the_book_it_priced_from():
    source = SCRIPT.read_text(encoding="utf-8")
    assert 'rows.push(["Estimate priced from", pricedFromText(header)]);' in source
    body = _function(source, "pricedFromText")
    for part in ('" as of "', '", sha256 "', "shortSha(book.sha256)", '", signing key "',
                 '" (list price, not a bill)"'):
        assert part in body
    # every value is shown as text: no markup sink in the new functions
    for name in ("buildDetails", "pricedFromText", "signingKeyText", "shortSha"):
        assert "innerHTML" not in _function(source, name)


# ---------------------------------------------------------------- the page (node)


def _details(tree):
    return [n for n in walk(tree) if n.get("tag") == "details"]


def _pairs(box):
    """Build Details' list of facts, as label -> value."""
    dl = next(n for n in walk(box) if n.get("tag") == "dl")
    cells = ["".join(texts(c)) for c in dl["children"]]
    assert len(cells) % 2 == 0
    return {cells[i]: cells[i + 1] for i in range(0, len(cells), 2)}


def test_the_page_shows_the_book_in_a_closed_build_details_and_in_the_headline(tmp_path):
    site = build_site(tmp_path, plain_records())
    doc = site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))
    book = doc["header"]["price_book"]
    page = run_page(site)
    assert page["error"] is None and unsafe_nodes(page["tree"]) == []
    (box,) = _details(page["tree"])
    assert "open" not in box["attrs"]
    shown = texts(box)
    assert shown[0] == "Build Details"
    pairs = _pairs(box)
    assert pairs["Price Book Format"] == book["format"]
    assert pairs["Price Book SHA-256"] == book["sha256"]
    assert pairs["Price Book Signing Key"] == f"{BUILT_IN_ID}, the built-in key"
    assert pairs["Price Book Models"] == str(book["models"])
    headline = next(r for t in tables(page["tree"]) for r in rows_of(t)
                    if r and r[0] == "Estimate priced from")
    assert headline[1] == (f"{book['format']} as of {book['as_of']}, sha256 {book['sha256'][:12]}..., "
                           f"signing key {BUILT_IN_ID}, the built-in key (list price, not a bill)")


@pytest.mark.parametrize("name", ["<img src=x onerror=alert(1)>", "a" + chr(0x202E) + "b", "x" * 5000])
def test_a_hostile_key_name_in_the_document_is_shown_as_text(tmp_path, name):
    site = build_site(tmp_path, plain_records())
    doc = site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))
    doc["header"]["price_book"].update(signing_key_kind="organization", signing_key_id="0" * 16,
                                       signing_key_name=name, sha256=12)
    (site / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")
    page = run_page(site)
    assert page["error"] is None and unsafe_nodes(page["tree"]) == []
    pairs = _pairs(_details(page["tree"])[0])
    assert pairs["Price Book Signing Key"] == "0" * 16 + ", the organization key " + name
    assert pairs["Price Book SHA-256"] == "12"
