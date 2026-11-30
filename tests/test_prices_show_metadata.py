"""``alr prices show`` shows an ``alr-prices/0.3`` book's per-model metadata.

A model whose entry in use carries ``deprecated``, ``redirects_to`` or ``note`` gets one
line, each value cleaned for display (no control, format or line-separator character)
and cut when long. The books are synthetic: the 0.2 test vector renamed to 0.3.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

from alr_emit.viewer import cli

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"


def _doc(schema="alr-prices/0.3"):
    doc = json.loads((VECTORS / "test-book.json").read_bytes())
    doc["alr_schema"] = schema
    return doc


def _show(tmp_path, doc):
    path = tmp_path / "book.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["prices", "show", "--price-book", str(path)], out=out) == 0
    return out.getvalue().splitlines()


def _model_lines(lines):
    return [line for line in lines if line.startswith("model ")]


def test_the_three_keys_are_shown_per_model(tmp_path):
    doc = _doc()
    newest_a = doc["entries"][1]                 # test-model-a's entry in use
    newest_a.update(deprecated="2026-11-15", redirects_to="test-model-b",
                    note="superseded by test-model-b")
    doc["entries"][2].update(note="list price as of the book")
    assert _model_lines(_show(tmp_path, doc)) == [
        "model test-model-a: deprecated 2026-11-15; redirects to test-model-b; "
        "note: superseded by test-model-b",
        "model test-model-b: note: list price as of the book",
    ]


def test_a_model_with_no_metadata_and_an_empty_redirect_show_no_line(tmp_path):
    doc = _doc()
    doc["entries"][1].update(deprecated=None, redirects_to="", note=None)
    assert _model_lines(_show(tmp_path, doc)) == []


def test_an_older_period_s_metadata_is_not_the_model_s(tmp_path):
    doc = _doc()
    doc["entries"][0].update(deprecated="2026-02-01")   # the period no longer in use
    assert _model_lines(_show(tmp_path, doc)) == []


def test_a_0_2_book_s_same_keys_are_unknown_keys_and_not_shown(tmp_path):
    doc = _doc("alr-prices/0.2")
    doc["entries"][1].update(deprecated="2026-11-15", note="ignored in 0.2")
    assert _model_lines(_show(tmp_path, doc)) == []


def test_hostile_text_is_cleaned_and_cut(tmp_path):
    doc = _doc()
    esc, bidi, sep = chr(0x1B), chr(0x202E), chr(0x2028)
    doc["entries"][1].update(redirects_to=f"evil{esc}[2Jmodel",
                             note=f"line one{sep}line two {bidi}txt" + "x" * 500)
    [line] = _model_lines(_show(tmp_path, doc))
    assert esc not in line and bidi not in line and sep not in line
    assert "redirects to evil?[2Jmodel" in line
    assert "note: line one?line two ?txt" in line
    note = line.split("note: ", 1)[1]
    assert len(note) == cli.METADATA_SHOWN_MAX_CHARS and note.endswith("...")


def test_the_metadata_never_changes_the_rest_of_the_output(tmp_path):
    plain = _show(tmp_path, _doc())
    doc = _doc()
    doc["entries"][1].update(deprecated="2026-11-15")
    shown = _show(tmp_path, doc)
    assert [line for line in shown if not line.startswith("model ")] == plain
