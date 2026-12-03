"""The date format and the delimiter of a journal file: defaults, choices, and what never changes."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from journal_support import rec, run, run_journal, write_jsonl, write_map

from alr_emit.viewer.journal import DATE_FORMATS, DELIMITERS, JournalError, Layout


def docs():
    return [rec(request_id="a", alr_id="a1", cost_usd=1.25, tags=["project:ACME-1"]),
            rec(request_id="b", alr_id="b1", cost_usd=0.5)]


def date_column(profile):
    return "Journal Date" if profile == "qbo" else "date"


@pytest.mark.parametrize("profile", ["generic", "qbo"])
@pytest.mark.parametrize("flag, expected", [
    (None, "2026-10-31"), ("YYYY-MM-DD", "2026-10-31"),
    ("MM/DD/YYYY", "10/31/2026"), ("DD/MM/YYYY", "31/10/2026")])
def test_the_entry_date_is_written_in_the_chosen_format(tmp_path, profile, flag, expected):
    extra = ("--date-format", flag) if flag else ()
    rc, _, rows, _ = run_journal(tmp_path, docs(), "--profile", profile, *extra)
    assert rc == 0
    assert {r[date_column(profile)] for r in rows} == {expected}


def test_the_default_layout_is_iso_and_comma_and_the_flags_change_only_the_spelling(tmp_path):
    base = tmp_path / "base"
    other = tmp_path / "other"
    base.mkdir(), other.mkdir()
    _, _, plain, tplain = run_journal(base, docs(), "--profile", "qbo")
    _, _, _, tsame = run_journal(other, docs(), "--profile", "qbo", "--date-format", "YYYY-MM-DD",
                                    "--delimiter", "comma")
    assert tplain.read_bytes() == tsame.read_bytes()
    third = tmp_path / "third"
    third.mkdir()
    _, _, _, tthird = run_journal(third, docs(), "--profile", "qbo", "--date-format", "DD/MM/YYYY",
                                  "--delimiter", "semicolon")
    with tthird.open(encoding="utf-8", newline="") as fh:
        changed = list(csv.DictReader(fh, delimiter=";"))
    assert len(changed) == len(plain) and changed[0]["Journal Date"] == "31/10/2026"
    for a, b in zip(plain, changed):
        assert {k: v for k, v in a.items() if k != "Journal Date"} == \
               {k: v for k, v in b.items() if k != "Journal Date"}


@pytest.mark.parametrize("profile", ["generic", "qbo"])
def test_a_semicolon_file_has_semicolon_separated_cells(tmp_path, profile):
    rc, _, _, target = run_journal(tmp_path, docs(), "--profile", profile, "--delimiter", "semicolon")
    assert rc == 0
    text = target.read_text(encoding="utf-8")
    header = text.split("\n", 1)[0]
    assert ";" in header and "," not in header
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    assert len({len(r) for r in rows}) == 1


def test_a_memo_with_a_comma_stays_one_cell_under_either_delimiter(tmp_path):
    for delimiter in ("comma", "semicolon"):
        sub = tmp_path / delimiter
        sub.mkdir()
        _, _, _, target = run_journal(sub, docs(), "--profile", "qbo", "--delimiter", delimiter)
        sep = DELIMITERS[delimiter]
        rows = list(csv.reader(io.StringIO(target.read_text(encoding="utf-8")), delimiter=sep))
        assert {len(r) for r in rows} == {7}


def test_other_choices_are_refused(tmp_path, capsys):
    records = write_jsonl(tmp_path / "r.jsonl", docs())
    for flag, value in (("--date-format", "YY-MM-DD"), ("--delimiter", "tab")):
        with pytest.raises(SystemExit):
            run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(write_map(tmp_path)),
                flag, value, str(records))
        assert value in capsys.readouterr().err
    with pytest.raises(JournalError):
        Layout(date_format="YY-MM-DD")
    with pytest.raises(JournalError):
        Layout(delimiter="tab")
    assert set(DATE_FORMATS) == {"YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"}


def test_the_readme_lists_both_flags_as_uncited_assumptions():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    qbo = readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]
    for needle in ("--date-format", "--delimiter", "MM/DD/YYYY", "DD/MM/YYYY", "semicolon",
                   "assumption", "not cited"):
        assert needle in qbo, needle
    assert "https://quickbooks.intuit.com/learn-support/en-uk/help-articles/"\
        "import-journal-entries-in-quickbooks-online/00/507742" in qbo
    assert "https://quickbooks.intuit.com/learn-support/en-ca/help-article/import-export-data-files/"\
        "import-journal-entries-quickbooks-online/L4tQBwbs7_CA_en_CA" in qbo
