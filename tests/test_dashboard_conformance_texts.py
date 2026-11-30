"""A conformance failure names what is wrong: the group, the dimension and the basis."""

from __future__ import annotations

import pytest
from dashboard_conformance import assert_doc_conforms, view
from dashboard_page_support import rec, write_jsonl

from alr_emit.dashboard import build_data


def corpus(tmp_path):
    return [write_jsonl(tmp_path / "r.jsonl", [
        rec(cost_usd=1.0, cost_basis="metered", model="model-a"),
        rec(cost_usd=2.0, cost_basis="api-equivalent", model="model-b",
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z")])]


def test_a_document_that_lost_a_whole_basis_fails_naming_it(tmp_path):
    paths = corpus(tmp_path)
    doc = view(build_data(paths, tz="utc"))
    assert_doc_conforms(doc, paths, "whole", tz="utc")
    doc["columns"]["bk_metered"] = [0] * doc["rows"]
    with pytest.raises(AssertionError) as caught:
        assert_doc_conforms(doc, paths, "lost-metered", tz="utc")
    text = str(caught.value)
    assert "lost-metered" in text and "metered" in text
    assert "basis mismatch" in text and "no figure for basis ['metered']" in text


def test_a_document_with_a_basis_the_engine_lacks_fails_naming_it(tmp_path):
    paths = corpus(tmp_path)
    doc = view(build_data(paths, tz="utc"))
    doc["columns"]["bk_unstated"] = [1] * doc["rows"]
    with pytest.raises(AssertionError) as caught:
        assert_doc_conforms(doc, paths, "extra-unstated", tz="utc")
    assert "engine has none for basis ['unstated']" in str(caught.value)
