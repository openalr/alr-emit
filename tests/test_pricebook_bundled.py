"""The bundled price book: the second signed book, with its ``.sig``, verified by the built-in key.

The book ships byte for byte as it was signed, so its signature verifies
with the production key built into this release. Every price carries its
own ``effective_from``; a record that finished before a model's earliest
period gets no rate.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from importlib import resources
from pathlib import Path

from alr_emit.viewer import pricesig
from alr_emit.viewer.pricebook import BUNDLED, bundled_price_book


def _bundled_bytes(name: str) -> bytes:
    return resources.files("alr_emit.viewer").joinpath(name).read_bytes()


def test_the_bundled_book_verifies_with_the_built_in_key():
    body, sig = _bundled_bytes(BUNDLED), _bundled_bytes(BUNDLED + ".sig")
    assert len(body) == 23365 and len(sig) == 88
    assert hashlib.sha256(body).hexdigest() == (
        "5deb1ee46f4d8ce8ad08451e19cea6827f374ea2e0ffd3fb82b9897d6f23abfa")
    assert hashlib.sha256(sig).hexdigest() == (
        "018298f4dcf0c69e7be357bf2d76f7fc84de97316f2d94e35dcb86a60a16a683")
    pricesig.verify_book(body, sig, f"bundled {BUNDLED}")     # raises if it does not verify


def test_the_bundled_book_is_the_dated_book_as_of_2026_11_20():
    book = bundled_price_book()
    data = json.loads(_bundled_bytes(BUNDLED))
    assert book.schema == "alr-prices/0.3" and book.as_of == "2026-11-20"
    assert len(data["entries"]) == 52 and len(book.periods) == 33
    starts = {e["effective_from"] for e in data["entries"]}
    assert "2026-10-12" not in starts and len(starts) > 1


def test_xais_build_model_is_priced_under_its_published_id_grok_build_0_1():
    """xAI's build model is listed as ``grok-build-0.1``: $1.00 input, $2.00 output, $0.20
    cache read per million tokens, no cache write, from 2026-11-20, with a higher tier above
    200000 prompt tokens (so an estimate is a lower bound)."""
    book = bundled_price_book()
    entry = book.models["grok-build-0.1"]
    assert (entry["vendor"], entry["input"], entry["output"], entry["cache_read"],
            entry["cache_write"]) == ("xai", 1.0, 2.0, 0.2, None)
    assert [start for start, _ in book.periods["grok-build-0.1"]] == ["2026-11-20"]
    assert book.rates_on("grok-build-0.1", "2026-11-19") is None
    est = book.estimate({"model": "grok-build-0.1", "finished_at": "2026-11-20T12:00:00Z",
                         "tokens": {"input": 1_000_000, "output": 1_000_000}})
    assert est.cost_usd == 3.0 and est.lower_bound


def test_a_record_before_a_models_earliest_period_gets_no_rate():
    book = bundled_price_book()
    for model, periods in book.periods.items():
        first = periods[0][0]
        before = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
        assert book.rates_on(model, before) is None, model
        assert book.rates_on(model, first) is periods[0][1], model
    record = {"model": "grok-4.7", "tokens": {"input": 1_000_000},
              "finished_at": "2026-09-20T23:59:59Z"}
    assert book.estimate(record) is None
    record["finished_at"] = "2026-09-21T00:00:00Z"
    assert book.estimate(record).cost_usd == 2.0


def test_the_gateway_id_x_ai_grok_4_7_is_priced_from_the_xai_grok_4_7_entry():
    """A gateway (Hermes, OpenRouter) records ``x-ai/grok-4.7``; it is priced from the xAI entry:
    $2.00 input, $6.00 output, $0.50 cache read per million tokens, no cache write, from
    2026-09-21, with a higher tier above 200000 prompt tokens (so an estimate is a lower bound)."""
    book = bundled_price_book()
    entry = book.models["grok-4.7"]
    assert book.rates_for("x-ai/grok-4.7") is entry
    assert book.rates_for("openrouter/x-ai/grok-4.7") is entry
    assert (entry["vendor"], entry["input"], entry["output"], entry["cache_read"],
            entry["cache_write"]) == ("xai", 2.0, 6.0, 0.5, None)
    assert entry["effective_from"] == "2026-09-21"
    assert entry["higher_tier_above_prompt_tokens"] == 200000
    assert [start for start, _ in book.periods["grok-4.7"]] == ["2026-09-21"]
    assert book.rates_on("x-ai/grok-4.7", "2026-09-20") is None
    assert book.rates_on("x-ai/grok-4.7", "2026-11-14") is entry
    est = book.estimate({"model": "x-ai/grok-4.7", "finished_at": "2026-11-14T12:00:00Z",
                         "tokens": {"input": 1_000_000, "output": 1_000_000,
                                    "cache_read": 1_000_000}})
    assert est.cost_usd == 8.5 and est.lower_bound


def test_the_readme_and_the_data_contract_name_the_bundled_books_schema():
    """Where the README and the dashboard's data contract name the bundled book's schema,
    they name the schema the bundled book has."""
    schema = bundled_price_book().schema
    assert schema == "alr-prices/0.3"
    root = Path(__file__).resolve().parents[1]
    readme = (root / "MANUAL.md").read_text(encoding="utf-8")
    contract = (root / "alr_emit" / "dashboard" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
    assert f"from the signed price book (the bundled book is `{schema}`)" in readme
    assert "from the signed price book (`alr-prices/0.2`)" not in readme
    assert f"`format` (the book's schema; the bundled book's is `{schema}`)" in contract
    assert "the book's schema, `alr-prices/0.2`" not in contract
