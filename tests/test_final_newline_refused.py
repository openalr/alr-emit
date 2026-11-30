"""A value with a final line feed is refused at every pattern check that guards input.

``$`` matches before a final line feed, so a ``^...$`` pattern used with
``.match`` takes ``value + "\\n"``. Each check compares the whole string
(``fullmatch``); one pin per site. The tag sites are pinned in
``test_tag_pattern_fullmatch.py``.
"""

from __future__ import annotations

import copy
import json
from importlib import resources

import pytest

from alr_emit import validate
from alr_emit.record import build_record
from alr_emit.viewer import pricebook, resolve

NL = chr(0x0A)
STAMP = "2026-10-23T10:20:00Z"


def _record(**fields):
    record = build_record(
        request_id="r1", agent_id="agent-t", outcome="ok", finished_at=STAMP,
        emitted_at=STAMP, cost_usd=1.0, pricing_source="harness_reported",
        harness="acme-cli", cost_basis="metered", tokens={"input": 1, "output": 1})
    record.update(fields)
    return record


def _book() -> dict:
    text = resources.files("alr_emit.viewer").joinpath(pricebook.BUNDLED).read_text(
        encoding="utf-8")
    return json.loads(text)


def test_the_control_values_are_valid():
    assert validate.validate_record(_record(task_class="batch")) == (True, "")
    assert resolve.is_rfc3339(STAMP)
    pricebook.parse_price_book(_book(), "test")


@pytest.mark.parametrize("bad", ["batch" + NL, "batch" + NL + NL])
def test_a_record_task_class_with_a_final_newline_is_invalid(bad):
    ok, reason = validate.validate_record(_record(task_class=bad))
    assert not ok and "task_class" in reason


@pytest.mark.parametrize("bad", [STAMP + NL, STAMP + NL + NL])
def test_a_record_timestamp_with_a_final_newline_is_invalid(bad):
    ok, reason = validate.validate_record(_record(finished_at=bad))
    assert not ok and "finished_at" in reason


@pytest.mark.parametrize("bad", [STAMP + NL, STAMP + NL + NL])
def test_the_viewer_reads_no_timestamp_with_a_final_newline(bad):
    assert not resolve.is_rfc3339(bad)
    with pytest.raises(ValueError):
        resolve.instant(bad)


class _AnyDate:
    """A ``datetime`` whose ``strptime`` takes any string: with it the date
    pattern is the only check, so the pin below proves the ``fullmatch``
    itself (the real ``strptime`` also refuses a final newline)."""

    @staticmethod
    def strptime(text, fmt):
        return None


@pytest.mark.parametrize("bad", ["2026-10-12" + NL, "2026-10-12" + NL + NL])
def test_a_price_book_date_with_a_final_newline_is_refused(bad, monkeypatch):
    book = copy.deepcopy(_book())
    book["as_of"] = bad
    with pytest.raises(pricebook.PriceBookError) as caught:
        pricebook.parse_price_book(book, "test")
    assert "as_of" in str(caught.value)
    monkeypatch.setattr(pricebook, "datetime", _AnyDate)
    book["as_of"] = "2026-10-12"
    pricebook.parse_price_book(copy.deepcopy(book), "test")   # the control is taken
    book["as_of"] = bad
    with pytest.raises(pricebook.PriceBookError) as caught:
        pricebook.parse_price_book(book, "test")
    assert "as_of" in str(caught.value)
