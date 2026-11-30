"""What a local rate prices, and what it never touches.

A local rate prices ONLY a metered figure (money charged for the work), from
an entry the user declared paid; that figure carries pricing_source computed,
a pricing_version naming the local file and its SHA-256, and the label
"local rate", shown beside the list-price estimate. Every list-price figure,
and every figure of an api-equivalent record, is byte-identical with and
without a local rates file.

Every record and file here is synthetic, under the test's own directory."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit.record import build_record
from alr_emit.viewer import cli

ENTRY = {"vendor": "test", "source_url": "https://example.invalid/prices",
         "accessed": "2026-10-01", "verified_by": "maintainer",
         "higher_tier_above_prompt_tokens": None}
BOOK = {"alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
        "entries": [{**ENTRY, "model": "model-a", "input": 1.0, "output": 10.0,
                     "cache_read": 0.1, "cache_write": 2.0},
                    {**ENTRY, "model": "model-b", "input": 2.0, "output": 20.0,
                     "cache_read": None, "cache_write": None}]}
TOKENS = {"input": 1_000_000, "output": 100_000}     # model-a list: 1.00 + 1.00 = 2.00


def _rec(n: int, basis: str | None, model: str = "model-a") -> dict:
    return build_record(request_id=f"00000000-0000-4000-8000-00000000000{n}",
                        alr_id=f"00000000-0000-4000-8000-0000000001{n:02d}",
                        agent_id="agent-1", outcome="ok", finished_at="2026-10-01T12:00:00Z",
                        emitted_at="2026-10-01T12:00:01Z", cost_usd=None,
                        pricing_source="unknown", harness="test-cli", model=model,
                        tokens=TOKENS, cost_basis=basis, session_id=f"s{n}")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """(records file, price book file, the local rates path, the user config)."""
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    monkeypatch.chdir(tmp_path)
    records = tmp_path / "records.jsonl"
    records.write_text("".join(json.dumps(r) + "\n" for r in (
        _rec(1, "metered"), _rec(2, "api-equivalent"), _rec(3, None),
        _rec(4, "metered", "model-b"))), encoding="utf-8")
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    user = tmp_path / "cfg" / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_text("", encoding="utf-8")
    return records, book, tmp_path / "emit" / "local-rates.json", user


def _local(path: Path, *entries) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"alr_local_rates": 1, "entries": list(entries)}),
                    encoding="utf-8")


def _run(*argv) -> str:
    out = io.StringIO()
    assert cli.main(list(argv), out=out) == 0
    return out.getvalue()


def _views(records: Path, book: Path) -> dict[str, str]:
    return {name: _run(*argv, "--price-book", str(book), str(records)) for name, argv in {
        "summary": ("summary",), "summary-json": ("summary", "--json"),
        "by-model": ("summary", "--by", "model", "--json")}.items()}


def _without_local(doc: dict) -> dict:
    """The document with only the local-rate additions taken out."""
    doc = json.loads(json.dumps(doc))
    doc["price_book"].pop("local_rates", None)
    for row in [*doc["rows"], doc["total"]]:
        row.pop("local_rate", None)
    return doc


PAID_RATE = {"model": "model-a", "input": 0.5, "output": 5.0, "cache_read": None,
             "cache_write": None, "paid": True}


def test_a_local_rate_never_changes_a_list_price_figure(world):
    records, book, local, _ = world
    before = _views(records, book)
    _local(local, PAID_RATE, {"vendor": "test", "discount_percent": 50, "paid": True})
    after = _views(records, book)
    for name in ("summary-json", "by-model"):
        assert _without_local(json.loads(after[name])) == json.loads(before[name]), name
        assert json.loads(after[name])["total"]["estimate"] == \
            json.loads(before[name])["total"]["estimate"]
    # The text keeps every line it had, byte for byte; it only gains the local-rate line.
    added = [line for line in after["summary"].splitlines()
             if line not in before["summary"].splitlines()]
    assert len(added) == 1 and added[0].startswith("local rate: "), added
    assert before["summary"].splitlines() == [line for line in after["summary"].splitlines()
                                              if line not in added]


def test_an_api_equivalent_figure_is_byte_identical_with_a_local_file(world, tmp_path):
    _, book, local, _ = world
    only = tmp_path / "api.jsonl"
    only.write_text(json.dumps(_rec(2, "api-equivalent")) + "\n"
                    + json.dumps(_rec(3, None)) + "\n", encoding="utf-8")
    before = _views(only, book)
    _local(local, PAID_RATE, {"vendor": "test", "discount_percent": 50, "paid": True})
    after = _views(only, book)
    assert after["summary"] == before["summary"]
    for name in ("summary-json", "by-model"):
        assert _without_local(json.loads(after[name])) == json.loads(before[name])
        assert "local_rate" not in json.loads(after[name])["total"]


def test_a_metered_figure_carries_computed_the_files_version_and_the_label(world):
    records, book, local, _ = world
    _local(local, PAID_RATE)
    sha = cf.file_sha256(local.read_bytes())
    version = f"local-rates:{sha} (local-rates.json)"
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    assert doc["total"]["local_rate"] == {
        "cost_usd": 1.0, "records": 1, "lower_bound": False, "pricing_source": "computed",
        "pricing_versions": [version], "label": "local rate"}
    assert doc["price_book"]["local_rates"] == [{
        "path": local.name, "sha256": sha, "source": "user",
        "pricing_version": version, "entries": 1}]
    text = _run("summary", "--price-book", str(book), str(records))
    assert (f"local rate: $1.00 for 1 metered records (money charged) with no reported cost, "
            f"at the local rates you declared you pay ({version}); "
            "shown beside est., never added to it or to reported cost.") in text


def test_a_local_rate_version_names_no_directory(world, tmp_path):
    records, book, _, user = world
    deep = tmp_path / "home" / "private" / "my rates.json"
    _local(deep, PAID_RATE)
    user.write_text(f"local_rates = '{deep}'\n", encoding="utf-8")
    sha = cf.file_sha256(deep.read_bytes())
    summary = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    turns = json.loads(_run("turns", "--json", "s1", "--price-book", str(book), str(records)))
    versions = [*summary["total"]["local_rate"]["pricing_versions"],
                turns["turns"][0]["estimate"]["local_rate"]["pricing_version"]]
    assert versions == [f"local-rates:{sha} (my rates.json)"] * 2
    for version in versions:
        assert "private" not in version and str(tmp_path) not in version
        assert "/" not in version and "\\" not in version


def test_the_summary_document_names_the_local_rates_file_by_its_name_alone(world, tmp_path):
    records, book, _, user = world
    deep = tmp_path / "home" / "nested" / "private" / "my rates.json"
    _local(deep, PAID_RATE)
    user.write_text(f"local_rates = '{deep}'\n", encoding="utf-8")
    sha = cf.file_sha256(deep.read_bytes())
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    (entry,) = doc["price_book"]["local_rates"]
    assert entry["path"] == "my rates.json"
    assert "/" not in entry["path"] and "\\" not in entry["path"]
    # the same name the pricing_version carries
    assert entry["pricing_version"] == f"local-rates:{sha} ({entry['path']})"


def test_the_turns_document_labels_the_metered_figure_only(world):
    records, book, local, _ = world
    _local(local, PAID_RATE)
    doc = json.loads(_run("turns", "--json", "s1", "--price-book", str(book), str(records)))
    assert doc["turns"][0]["estimate"]["local_rate"]["label"] == "local rate"
    assert doc["turns"][0]["estimate"]["local_rate"]["pricing_source"] == "computed"
    assert doc["turns"][0]["estimate"]["cost_usd"] == 2.0          # the list price, unchanged
    doc = json.loads(_run("turns", "--json", "s2", "--price-book", str(book), str(records)))
    assert "local_rate" not in doc["turns"][0]["estimate"]


def test_an_undeclared_local_entry_prices_nothing(world):
    records, book, local, _ = world
    before = _run("summary", "--json", "--price-book", str(book), str(records))
    _local(local, {**PAID_RATE, "paid": False},
           {"vendor": "test", "discount_percent": 50})
    after = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    assert "local_rate" not in after["total"]
    assert _without_local(after) == json.loads(before)


def test_a_discount_applies_exactly_once(world):
    records, book, local, _ = world
    # A model discount and a provider discount: the model's wins, and only it applies.
    _local(local, {"model": "model-a", "discount_percent": 25, "paid": True},
           {"vendor": "test", "discount_percent": 50, "paid": True})
    doc = json.loads(_run("summary", "--json", "--by", "model", "--price-book", str(book),
                          str(records)))
    rows = {r["key"]: r for r in doc["rows"]}
    assert rows["model-a"]["local_rate"]["cost_usd"] == pytest.approx(1.5)   # 2.00 less 25%
    assert rows["model-b"]["local_rate"]["cost_usd"] == pytest.approx(2.0)   # 4.00 less 50%


def test_a_rate_is_never_discounted_and_wins_over_a_discount(world):
    records, book, local, _ = world
    _local(local, PAID_RATE, {"model": "model-a", "discount_percent": 90, "paid": True})
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    assert doc["total"]["local_rate"]["cost_usd"] == pytest.approx(1.0)


def test_local_wins_over_signed_only_where_an_entry_exists(world):
    records, book, local, _ = world
    _local(local, PAID_RATE)          # model-a only; model-b has no local entry
    doc = json.loads(_run("summary", "--json", "--by", "model", "--price-book", str(book),
                          str(records)))
    rows = {r["key"]: r for r in doc["rows"]}
    assert "local_rate" in rows["model-a"] and "local_rate" not in rows["model-b"]
    assert rows["model-b"]["estimate"]["cost_usd"] == pytest.approx(4.0)


def test_a_model_the_book_does_not_list_is_priced_locally(world, tmp_path):
    _, book, local, _ = world
    path = tmp_path / "own.jsonl"
    path.write_text(json.dumps(_rec(5, "metered", "own-model")) + "\n", encoding="utf-8")
    _local(local, {**PAID_RATE, "model": "own-model"})
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(path)))
    # No list price exists, so the list-price estimate stays empty; the local rate the
    # user declared prices the metered record beside it.
    assert doc["total"]["estimate"]["records"] == 0
    assert doc["total"]["estimate"]["unpriced_records"] == 1
    assert doc["total"]["local_rate"]["cost_usd"] == pytest.approx(1.0)


def _trusted_repo(tmp_path: Path, user: Path, *, record: bool, blanket: bool, paid: bool):
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    rates = clone / "rates.json"
    rates.write_text(json.dumps({"alr_local_rates": 1, "entries": [PAID_RATE]}),
                     encoding="utf-8")
    proj = clone / ".alr" / "config.toml"
    proj.write_text(f"rates_file = 'rates.json'\nrates_sha256 = "
                    f"'{cf.file_sha256(rates.read_bytes())}'\n", encoding="utf-8")
    lines = ['repo_settings = "trusted"'] if blanket else []
    if paid:
        lines.append("project_rates_paid = true")
    if record:
        real = str(proj.resolve())
        lines += ["[trusted_projects]", f"{cf.trust_key(real)} = ['{real}', "
                  f"'{cf.file_sha256(proj.read_bytes())}', '2026-11-20T00:00:00Z']"]
    user.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return clone


@pytest.mark.parametrize("record, blanket, paid, priced", [
    (True, False, True, True),        # the user's own trust record, and declared paid
    (True, False, False, False),      # trusted, but the user never declared it is paid
    (False, True, True, False),       # a blanket "trusted" never applies a repository's rates
    (False, False, True, False),      # untrusted
])
def test_a_repository_rate_applies_only_with_the_trust_record(world, tmp_path, monkeypatch,
                                                              record, blanket, paid, priced):
    records, book, _, user = world
    clone = _trusted_repo(tmp_path, user, record=record, blanket=blanket, paid=paid)
    monkeypatch.chdir(clone)
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    assert ("local_rate" in doc["total"]) is priced


def test_prices_show_lists_the_local_entries_and_their_file(world):
    _, book, local, _ = world
    _local(local, PAID_RATE, {"model": "bad", "input": -1, "output": 1})
    text = _run("prices", "show", "--price-book", str(book))
    sha = cf.file_sha256(local.read_bytes())
    assert (f"local rates: {local} (user; sha256 {sha[:16]}; unsigned, prices only metered "
            "figures)\n  model model-a: rate input 0.5, output 5, cache_read none, cache_write "
            "none USD per million tokens; paid: you pay this rate\n") in text
    assert (f"local rates refused {local}: entries[1]: input must not be negative\n") in text


def test_check_names_the_file_and_each_refusal(world):
    records, _, local, _ = world
    _local(local, PAID_RATE, {"model": "bad", "input": -1, "output": 1})
    out = io.StringIO()
    cli.main(["check", str(records)], out=out)
    out2 = io.StringIO()
    cli.main(["check"], out=out2)
    sha = cf.file_sha256(local.read_bytes())
    assert (f"prices: local rates file {local} (user; 1 entries; sha256 {sha[:16]}); a local "
            "rate prices only metered figures") in out2.getvalue()
    assert f"warning: local rates refused {local}: entries[1]: input must not be negative" \
        in out2.getvalue()


def test_a_file_planted_behind_a_relative_local_rates_prices_nothing(world, tmp_path):
    records, book, _, user = world
    user.write_text("local_rates = 'planted.json'\n", encoding="utf-8")
    before = _run("summary", "--json", "--price-book", str(book), str(records))
    _local(tmp_path / "planted.json", PAID_RATE)       # in the directory alr runs in
    after = _run("summary", "--json", "--price-book", str(book), str(records))
    assert after == before and "local_rate" not in json.loads(after)["total"]
    out = io.StringIO()
    cli.main(["check"], out=out)
    assert ("warning: local rates refused, not in use: local_rates = 'planted.json' in the "
            "user config must be an absolute path") in out.getvalue()


def _count_loads(monkeypatch) -> list:
    calls: list = []
    real = cf.load_config

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(cf, "load_config", counting)
    monkeypatch.setattr(cli, "load_config", counting)
    return calls


def test_summary_reads_its_local_rates_from_the_config_it_already_loaded(world, tmp_path,
                                                                         monkeypatch):
    records, book, _, user = world
    clone = _trusted_repo(tmp_path, user, record=True, blanket=False, paid=True)
    monkeypatch.chdir(clone)
    calls = _count_loads(monkeypatch)
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    # The trusted repository's rate applies, from the one load the command made.
    assert "local_rate" in doc["total"]
    assert len(calls) == 1


def test_a_given_config_is_used_and_not_loaded_again(world, tmp_path, monkeypatch):
    from alr_emit.viewer import local_rates

    _, _, _, user = world
    clone = _trusted_repo(tmp_path, user, record=True, blanket=False, paid=True)
    cfg = cf.load_config(clone)
    calls = _count_loads(monkeypatch)
    loaded = local_rates.load(cfg=cfg)          # run in another directory: cfg decides
    assert [f.origin for f in loaded.files] == ["repo"]
    assert calls == []
