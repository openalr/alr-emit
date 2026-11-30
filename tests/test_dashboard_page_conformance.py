"""Conformance on the page: the totals the page computes and shows equal `alr summary --json`."""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from dashboard_conformance import engine_summary
from dashboard_page_support import (
    page_tables,
    pinned_local_zone,
    plain_records,
    rec,
    require_node,
    rows_of,
    run,
    run_page,
)


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(autouse=True)
def _local_zone_pinned():
    """``--tz local`` is the pinned zone here, so it differs from ``--tz utc`` on every host."""
    with pinned_local_zone():
        yield


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

BOOK = {
    "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
    "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
    "entries": [
        {"vendor": "t", "model": m, "input": 1.0, "output": 10.0, "cache_read": 0.1,
         "cache_write": 2.0, "higher_tier_above_prompt_tokens": None,
         "source_url": "https://example.invalid/p", "accessed": "2026-10-01",
         "verified_by": "maintainer"} for m in ("model-a", "model-b")],
}


def usd(value):
    """A total as the page writes it: to the cent, half away from zero; n/a for none."""
    if value is None:
        return "n/a"
    return "$" + str(Decimal(repr(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def assert_page_equals_summary(paths, tmp_path, *flags, book=None):
    out = tmp_path / "site"
    args = [*flags]
    if book:
        args += ["--price-book", book]
    code, text = run("dashboard", "--out", out, *args, *paths)
    assert code == 0, text
    page = run_page(out)
    assert page["error"] is None
    t = page["totals"]
    expect = engine_summary(paths, "day", tz=_tz(flags), include_synthetic="--include-synthetic" in flags,
                            price_book=book)["total"]
    assert t["records"] == expect["records"]
    assert t["requests"] == expect["requests"]
    assert t["tokens"] == expect["tokens"]
    names = {"metered": "metered", "api_equivalent": "api-equivalent", "unstated": "unstated"}
    cells = {}
    for key, name in names.items():
        want = expect["reported"].get(name)
        got = t["bases"][key]
        if want is None:
            assert got["records"] == 0 and got["cost"] is None, key
            cells[key] = usd(None)
            continue
        assert got["records"] == want["records"], key
        assert got["complete"] == want["complete"], key
        if want["cost_usd"] is None:
            assert got["cost"] is None, key
        else:
            assert got["cost"] == pytest.approx(want["cost_usd"], rel=1e-9, abs=1e-9), key
        cells[key] = usd(want["cost_usd"])
    est = expect["estimate"]
    assert t["estimate"]["cost"] == pytest.approx(est["cost_usd"] or 0.0, abs=1e-9) \
        or (t["estimate"]["cost"] is None and not est["cost_usd"])
    assert t["estimate"]["records"] == est["records"]
    assert t["estimate"]["lower_bound"] == est["lower_bound"]
    assert t["estimate"]["unpriced"] == est["unpriced_records"]
    assert t["unknown"] == expect["unknown_cost_records"]
    assert t["included"] == expect["included_in_parent_records"]
    # and the figures on the page are the ones the engine printed
    shown = rows_of(page_tables(page["tree"])[0])
    cost_row = shown[1]
    assert cost_row[1:4] == [cells["metered"], cells["api_equivalent"], cells["unstated"]]
    return page


def _tz(flags):
    return flags[flags.index("--tz") + 1] if "--tz" in flags else "local"


def test_plain_records_without_and_with_a_price_book(tmp_path):
    from dashboard_page_support import write_jsonl
    path = write_jsonl(tmp_path / "r.jsonl", plain_records())
    assert_page_equals_summary([path], tmp_path)
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK))
    other = tmp_path / "other"
    other.mkdir()
    assert_page_equals_summary([path], other, "--tz", "utc", book=book)


def test_a_partial_and_unknown_mix_with_an_estimate(tmp_path):
    from dashboard_page_support import write_jsonl
    docs = [rec(cost_usd=1.0, cost_basis="metered", cost_is_partial=True),
            rec(cost_usd=None, model="model-a"), rec(cost_usd=2.0), rec(synthetic=True)]
    path = write_jsonl(tmp_path / "r.jsonl", docs)
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK))
    page = assert_page_equals_summary([path], tmp_path, "--include-synthetic", book=book)
    assert page["totals"]["bases"]["metered"]["complete"] is False


def _fixture_files():
    return [p for p in sorted(FIXTURES.rglob("*.jsonl"))
            if '"alr_schema"' in p.read_text(encoding="utf-8", errors="replace")]


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: str(p.relative_to(FIXTURES)))
def test_every_record_fixture(path, tmp_path):
    assert_page_equals_summary([path], tmp_path, "--tz", "utc")


def test_all_record_fixtures_together(tmp_path):
    assert_page_equals_summary(_fixture_files(), tmp_path, "--tz", "utc")
