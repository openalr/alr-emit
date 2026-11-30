"""A rate saved through ``/alr-prices`` is a view, and strict for subscriptions.

Each rate here is saved the way the interview saves it: alr's preview
(``alr prices local add ... --dry-run``), then, on the developer's yes, the same
command. Then:

- it is shown beside the list-price figure (``alr summary``, ``alr turns --json``), and
  it changes no record and nothing ``alr journal`` posts;
- it prices only a ``metered`` figure: an ``api-equivalent`` figure (a
  subscription) is byte-identical with and without it, and a model the signed
  book does not list keeps an unknown cost there.

Every record and file is synthetic, under the test's own directory.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from alr_emit.viewer import cli
from journal_support import write_map
from test_local_rate_figures import _rec, _run, _views, _without_local, world  # noqa: F401


def _interview_saves(*argv: str) -> None:
    """Step 4's preview, then step 5's save after a yes, with the preview's digest."""
    out = io.StringIO()
    argv = (*argv, "--interview")
    assert cli.main(["prices", "local", "add", *argv, "--dry-run"], out=out) == 0, \
        out.getvalue()
    digest = re.search(r"^entry digest: ([0-9a-f]{64}) ", out.getvalue(), re.MULTILINE).group(1)
    out = io.StringIO()
    assert cli.main(["prices", "local", "add", *argv, "--confirm", digest], out=out) == 0, \
        out.getvalue()


RATE = ("model-a", "--vendor", "test", "--input", "0.5", "--output", "5", "--paid")
DISCOUNT = ("--provider", "test", "--discount", "50", "--paid")


def _journal(tmp_path: Path, records: Path, name: str) -> tuple[str, bytes]:
    mapping = write_map(tmp_path)
    target = tmp_path / name
    out = io.StringIO()
    assert cli.main(["journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping),
                     "--out", str(target), str(records)], out=out) == 0, out.getvalue()
    return out.getvalue().replace(name, "<out>"), target.read_bytes()


# ------------------------------------------------------------- a view: shown, never written

def test_a_saved_rate_is_shown_beside_the_list_price(world):  # noqa: F811
    records, book, local, _ = world
    _interview_saves(*RATE)
    assert local.is_file()
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    assert doc["total"]["local_rate"]["label"] == "local rate"
    assert doc["total"]["local_rate"]["cost_usd"] == 1.0
    turns = json.loads(_run("turns", "--json", "s1", "--price-book", str(book), str(records)))
    estimate = turns["turns"][0]["estimate"]
    assert estimate["cost_usd"] == 2.0 and estimate["local_rate"]["cost_usd"] == 1.0


def test_a_saved_rate_names_its_rates_file_by_its_name_alone(world, tmp_path):  # noqa: F811
    """The rates file the interview saved to is named in ``alr summary --json``
    (``price_book.local_rates[].path``) by its file name, never its directory: the default
    file, and one the user config names deep in a private folder."""
    records, book, local, user = world
    _interview_saves(*RATE)
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    (entry,) = doc["price_book"]["local_rates"]
    assert entry["path"] == local.name == "local-rates.json"
    assert entry["entries"] == 1 and doc["total"]["local_rate"]["cost_usd"] == 1.0
    deep = tmp_path / "home" / "nested" / "private" / "my rates.json"
    deep.parent.mkdir(parents=True)
    user.write_text(f"local_rates = '{deep}'\n", encoding="utf-8")
    _interview_saves(*RATE)
    assert deep.is_file()
    doc = json.loads(_run("summary", "--json", "--price-book", str(book), str(records)))
    (entry,) = doc["price_book"]["local_rates"]
    assert entry["path"] == "my rates.json"
    assert "/" not in entry["path"] and "\\" not in entry["path"]
    assert entry["pricing_version"].endswith(" (my rates.json)")
    shown = json.dumps(doc["price_book"]["local_rates"])
    assert "private" not in shown and str(tmp_path) not in shown


def test_a_saved_rate_changes_no_record(world):  # noqa: F811
    records, book, _, _ = world
    before = records.read_bytes()
    _interview_saves(*RATE)
    _interview_saves(*DISCOUNT)
    _run("summary", "--json", "--price-book", str(book), str(records))
    _run("turns", "--json", "s1", "--price-book", str(book), str(records))
    assert records.read_bytes() == before
    for line in records.read_text(encoding="utf-8").splitlines():
        assert "local" not in json.loads(line) and "local rate" not in line


def test_alr_journal_never_posts_a_saved_rate(world, tmp_path):  # noqa: F811
    records, _, _, _ = world
    # a metered record with a reported cost beside the priced-by-a-local-rate ones
    paid = _rec(6, "metered")
    paid.update(cost_usd=3.0, pricing_source="harness_reported")
    with records.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(paid) + "\n")
    before = _journal(tmp_path, records, "before.csv")
    _interview_saves(*RATE)
    _interview_saves(*DISCOUNT)
    after = _journal(tmp_path, records, "after.csv")
    assert after == before
    assert b"0.5" not in after[1] and b"local" not in after[1]


# ------------------------------------------------------------- strict for subscriptions

def test_a_subscription_figure_is_byte_identical_with_and_without_a_saved_rate(world,  # noqa: F811
                                                                               tmp_path):
    _, book, _, _ = world
    only = tmp_path / "subscription.jsonl"
    only.write_text(json.dumps(_rec(2, "api-equivalent")) + "\n", encoding="utf-8")
    before = _views(only, book)
    turns_before = json.loads(_run("turns", "--json", "s2", "--price-book", str(book),
                                   str(only)))
    _interview_saves(*RATE)
    _interview_saves(*DISCOUNT)
    _same_figures(before, _views(only, book))
    turns_after = json.loads(_run("turns", "--json", "s2", "--price-book", str(book),
                                  str(only)))
    assert [t["estimate"] for t in turns_after["turns"]] == \
        [t["estimate"] for t in turns_before["turns"]]
    assert "local_rate" not in turns_after["turns"][0]["estimate"]


def _same_figures(before: dict[str, str], after: dict[str, str]) -> None:
    """The text is byte-identical; each JSON document differs only by the
    description of the local rates file in use, and no figure carries a local rate."""
    assert after["summary"] == before["summary"]
    for name in ("summary-json", "by-model"):
        doc = json.loads(after[name])
        assert _without_local(doc) == json.loads(before[name]), name
        assert all("local_rate" not in row for row in [*doc["rows"], doc["total"]]), name


def test_an_unlisted_model_on_a_subscription_stays_unknown(world, tmp_path):  # noqa: F811
    _, book, _, _ = world
    path = tmp_path / "unlisted.jsonl"
    path.write_text(json.dumps(_rec(7, "api-equivalent", "own-model")) + "\n",
                    encoding="utf-8")
    before = _views(path, book)
    _interview_saves("own-model", "--vendor", "own", "--input", "1", "--output", "1", "--paid")
    after = _views(path, book)
    _same_figures(before, after)
    doc = json.loads(after["summary-json"])
    assert doc["total"]["estimate"]["records"] == 0
    assert doc["total"]["estimate"]["unpriced_records"] == 1
    assert doc["total"]["unknown_cost_records"] == 1
