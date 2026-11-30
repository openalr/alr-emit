"""The qbo row limit: a warning past 998 rows, and --split into balanced numbered files."""

from __future__ import annotations

import random
from decimal import Decimal
from pathlib import Path

import pytest
from journal_support import (
    MAP_TEXT,
    map_from_text,
    read_rows,
    rec,
    run,
    write_jsonl,
    write_map,
)

from alr_emit.viewer.corpus import build
from alr_emit.viewer.journal import (
    QBO_MAX_ROWS,
    JournalError,
    build_journal,
    render_qbo_files,
    split_entries,
)

DEBIT, CREDIT = "Debits", "Credits"


def corpus_docs(seed: int, count: int):
    """``count`` records, each with a task of its own, so each posts a line of its own."""
    rng = random.Random(seed)
    return [rec(request_id=f"r{i}", alr_id=f"a{i}", tags=[f"task:T{i}"],
                cost_usd=float(Decimal(rng.randrange(1, 90000)) / Decimal(10000)))
            for i in range(count)]


def export(tmp_path, docs, *extra, name="october.csv"):
    records = write_jsonl(tmp_path / "records.jsonl", docs)
    mapping = write_map(tmp_path)
    return run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(mapping),
               "--profile", "qbo", "--out", str(tmp_path / name), *extra, str(records))


def sums(rows):
    debit = sum((Decimal(r[DEBIT]) for r in rows if r[DEBIT]), Decimal(0))
    credit = sum((Decimal(r[CREDIT]) for r in rows if r[CREDIT]), Decimal(0))
    return debit, credit


def parts(tmp_path, stem="october"):
    return sorted(tmp_path.glob(f"{stem}-[0-9][0-9][0-9].csv"))


def test_a_file_past_the_row_limit_is_written_with_a_warning(tmp_path, capsys):
    rc, _ = export(tmp_path, corpus_docs(1, 1200))
    err = capsys.readouterr().err
    rows = read_rows(tmp_path / "october.csv")
    assert rc == 0 and len(rows) > QBO_MAX_ROWS
    assert f"{len(rows)} data rows" in err and "--split" in err and "1,000" in err


def test_a_file_within_the_limit_draws_no_row_warning(tmp_path, capsys):
    rc, _ = export(tmp_path, corpus_docs(1, 50))
    assert rc == 0 and "data rows" not in capsys.readouterr().err


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_split_files_each_hold_whole_balanced_entries_within_the_limit(tmp_path, seed):
    docs = corpus_docs(seed, 2500)
    rc, report = export(tmp_path, docs, "--split")
    assert rc == 0
    files = parts(tmp_path)
    assert len(files) >= 3 and not (tmp_path / "october.csv").exists()
    assert [p.name for p in files] == [f"october-{n:03d}.csv" for n in range(1, len(files) + 1)]
    seen = {}
    all_rows = []
    for path in files:
        rows = read_rows(path)
        assert 0 < len(rows) <= QBO_MAX_ROWS
        debit, credit = sums(rows)
        assert debit == credit and debit > 0                    # the file balances on its own
        by_entry = {}
        for row in rows:
            by_entry.setdefault(row["Journal No."], []).append(row)
        for number, entry_rows in by_entry.items():
            assert number not in seen, "an entry spans two files"
            seen[number] = path.name
            d, c = sums(entry_rows)
            assert d == c                                         # and so does every entry
        all_rows += rows
    # nothing is lost or invented: the totals equal the single-file export of the same records
    single = tmp_path / "single"
    single.mkdir()
    export(single, docs)
    assert sums(all_rows) == sums(read_rows(single / "october.csv"))
    assert f"wrote {len(files)} files" in report


def test_split_gives_one_numbered_file_when_everything_fits(tmp_path):
    rc, report = export(tmp_path, corpus_docs(4, 20), "--split")
    assert rc == 0 and [p.name for p in parts(tmp_path)] == ["october-001.csv"]
    assert "wrote 1 file:" in report


def test_split_is_byte_identical_on_a_second_export(tmp_path):
    docs = corpus_docs(5, 1500)
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    export(a, docs, "--split")
    export(b, docs, "--split")
    first, second = parts(a), parts(b)
    assert [p.name for p in first] == [p.name for p in second] and len(first) >= 2
    assert [p.read_bytes() for p in first] == [p.read_bytes() for p in second]


def test_split_applies_to_qbo_and_needs_an_out_file(tmp_path, capsys):
    records = write_jsonl(tmp_path / "r.jsonl", corpus_docs(1, 5))
    mapping = str(write_map(tmp_path))
    base = ["journal", "--period", "2026-10-01..2026-10-31", "--map", mapping]
    rc, _ = run(*base, "--profile", "generic", "--out", str(tmp_path / "g.csv"), "--split", str(records))
    assert rc == 1 and "--split applies to --profile qbo" in capsys.readouterr().err
    rc, _ = run(*base, "--profile", "qbo", "--split", str(records))
    assert rc == 1 and "needs --out" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.csv"))


def test_an_older_numbered_file_in_the_way_is_named_and_nothing_is_written(tmp_path, capsys):
    old = tmp_path / "october-009.csv"
    old.write_text("stale\n", encoding="utf-8")
    rc, _ = export(tmp_path, corpus_docs(1, 20), "--split")
    assert rc == 1 and "october-009.csv" in capsys.readouterr().err
    assert parts(tmp_path) == [old] and old.read_text(encoding="utf-8") == "stale\n"


def test_small_limit_packs_whole_entries_into_files_and_each_balances(tmp_path):
    journal = build_journal(build([(f"m:{i}", d) for i, d in enumerate(corpus_docs(6, 30), 1)]), map_from_text(tmp_path, MAP_TEXT),
                            *_period(), "utc")
    files = split_entries(journal, max_rows=7)
    assert len(files) > 1
    refs = [e.ref for entries in files for e in entries]
    assert len(refs) == len(set(refs))
    for entries in files:
        assert sum(len(e.lines) for e in entries) <= 7
        for entry in entries:
            assert sum((line.amount for line in entry.lines), Decimal(0)) == 0
    net = {}
    for entries in files:
        for entry in entries:
            for line in entry.lines:
                net[line.account] = net.get(line.account, Decimal(0)) + line.amount
    whole = {}
    for line in journal.lines:
        whole[line.account] = whole.get(line.account, Decimal(0)) + line.amount
    assert net == whole                 # every account nets the same as in the single entry
    with pytest.raises(JournalError):
        render_qbo_files(journal, max_rows=1)


def _period():
    from datetime import date
    return date(2026, 10, 1), date(2026, 10, 31)


def _qbo_section() -> str:
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    return readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]


def test_the_readme_describes_the_row_limit_and_split():
    qbo = _qbo_section()
    assert "998" in qbo and "--split" in qbo
    text = " ".join(qbo.split())
    assert "imports fewer than 1,000 rows per spreadsheet" in text
    assert "`--split` (needs `--out`) writes numbered files" in text
    assert "each of at most 998 data rows" in text
    assert "https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/"\
        "common-questions-importing-data-quickbooks-online/L4OYJRFdj_US_en_US" in qbo


@pytest.mark.parametrize("seed", [1, 2])
def test_journal_numbers_are_unique_and_at_most_21_characters_across_a_split(tmp_path, seed):
    export(tmp_path, corpus_docs(seed, 2600), "--split")
    files = parts(tmp_path)
    assert len(files) >= 3
    per_file = [{r["Journal No."] for r in read_rows(path)} for path in files]
    numbers = [n for group in per_file for n in group]
    assert len(numbers) == len(set(numbers)) >= len(files)
    assert all(0 < len(n) <= 21 for n in numbers)
    assert len({n.rsplit("-", 1)[0] for n in numbers}) == 1     # one digest, a number per entry
    again = tmp_path / "again"
    again.mkdir()
    export(again, corpus_docs(seed, 2600), "--split")
    assert [{r["Journal No."] for r in read_rows(p)} for p in parts(again)] == per_file


def test_a_split_export_warns_never_to_import_both_forms_of_a_period(tmp_path, capsys):
    docs = corpus_docs(7, 1500)
    single = tmp_path / "single"
    single.mkdir()
    export(single, docs)
    number = read_rows(single / "october.csv")[0]["Journal No."]
    capsys.readouterr()
    rc, _ = export(tmp_path, docs, "--split")
    err = capsys.readouterr().err
    first = read_rows(parts(tmp_path)[0])[0]["Journal No."]
    assert rc == 0 and first == f"{number}-1"
    assert f"{number}-1 onward" in err and "never both" in err and "assumption" in err


def test_a_split_file_and_its_header_stay_under_1000_lines(tmp_path):
    export(tmp_path, corpus_docs(8, 2600), "--split")
    files = parts(tmp_path)
    assert len(files) >= 3
    for path in files:
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) < 1000
    assert QBO_MAX_ROWS + 1 < 1000


def test_the_readme_says_the_header_row_is_an_assumption():
    qbo = _qbo_section()
    assert "header row counts" in " ".join(qbo.split()) and "assumption" in qbo


def test_the_readme_says_account_nets_match_and_gross_columns_can_differ():
    text = " ".join(_qbo_section().split())
    assert "same net amount to every account" in text
    assert "gross Debits and Credits columns can be larger" in text


def test_the_readme_map_rules_do_not_call_every_table_a_map_line():
    readme = " ".join((Path(__file__).resolve().parent.parent / "README.md")
                      .read_text(encoding="utf-8").split())
    assert "every table is a map line" not in readme
    assert "every table is either a map line or an account mark" in readme


def test_the_readme_warns_never_to_import_both_forms_of_one_period():
    text = " ".join(_qbo_section().split())
    assert "**Never import both forms of one period.**" in text
    assert "so they are different numbers" in text
    assert "the period would post twice" in text


def test_the_readme_never_import_both_warning_is_its_own_paragraph():
    lines = _qbo_section().splitlines()
    starts = [i for i, line in enumerate(lines)
              if line.startswith("**Never import both forms of one period.**")]
    assert len(starts) == 1
    assert starts[0] > 0 and lines[starts[0] - 1].strip() == ""


def test_every_cited_intuit_page_is_named_before_its_url():
    text = " ".join(_qbo_section().split())
    assert "the same Intuit article" not in text
    assert text.count('Intuit\'s help article "Import journal entries"') >= 3
    assert "UK help page on importing journal entries" in text
    assert "Canadian one" in text and "page titles are not recorded" in text


def nets(rows):
    """Each account's net amount (debits less credits) over the rows."""
    totals = {}
    for row in rows:
        amount = Decimal(row[DEBIT] or 0) - Decimal(row[CREDIT] or 0)
        totals[row["Account Name"]] = totals.get(row["Account Name"], Decimal(0)) + amount
    return totals


def test_the_cli_split_keeps_every_account_net_on_mixed_signs(tmp_path):
    docs = corpus_docs(9, 2400)
    for index, doc in enumerate(docs):              # early runs net negative, late ones positive
        if index < 1200:
            doc["cost_usd"] = -doc["cost_usd"]
    rc, _ = export(tmp_path, docs, "--split")
    assert rc == 0
    files = parts(tmp_path)
    assert len(files) >= 3
    split_rows = [row for path in files for row in read_rows(path)]
    offsets = [r for r in split_rows if r["Account Name"] == "2100 Accrued AI Spend"]
    assert {bool(r[DEBIT]) for r in offsets} == {True, False}   # both a debit and a credit offset
    single = tmp_path / "single"
    single.mkdir()
    export(single, docs)
    assert nets(split_rows) == nets(read_rows(single / "october.csv"))
