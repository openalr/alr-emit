"""The journal profiles: generic and the QuickBooks Online journal-entry import."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest
from journal_support import (
    MAP_TEXT,
    rec,
    run,
    run_journal,
    write_jsonl,
    write_map,
)

QBO_HEADER = ["Journal No.", "Journal Date", "Account Name", "Journal/Description", "Debits", "Credits",
              "Name"]


def docs():
    return [rec(request_id="a", alr_id="a1", cost_usd=1.25, tags=["project:ACME-1", "task:ACME-1:design"],
                provider="anthropic"),
            rec(request_id="b", alr_id="b1", cost_usd=0.5, cost_is_partial=True)]


def test_qbo_has_exactly_the_cited_columns_in_order(tmp_path):
    rc, _, _rows, target = run_journal(tmp_path, docs(), "--profile", "qbo")
    assert rc == 0
    with target.open(encoding="utf-8", newline="") as fh:
        assert next(csv.reader(fh)) == QBO_HEADER


def test_qbo_rows_carry_the_same_entry_as_generic(tmp_path):
    g = tmp_path / "g"
    q = tmp_path / "q"
    g.mkdir(), q.mkdir()
    _, _, generic, _ = run_journal(g, docs(), "--profile", "generic")
    rc, _, qbo, _ = run_journal(q, docs(), "--profile", "qbo")
    assert rc == 0 and len(qbo) == len(generic)
    for gr, qr in zip(generic, qbo):
        assert qr["Journal No."] == "ALR-" + gr["entry_ref"][-12:]
        assert qr["Journal Date"] == gr["date"] == "2026-10-31"
        assert qr["Account Name"] == gr["account"]
        assert qr["Debits"] == gr["debit"] and qr["Credits"] == gr["credit"]
        assert gr["memo"] in qr["Journal/Description"]
    debit = sum((Decimal(r["Debits"]) for r in qbo if r["Debits"]), Decimal(0))
    credit = sum((Decimal(r["Credits"]) for r in qbo if r["Credits"]), Decimal(0))
    assert debit == credit == Decimal("1.75")


def test_qbo_description_carries_the_dimensions_it_has_no_column_for(tmp_path):
    _, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo")
    acme = next(r for r in rows if r["Account Name"] == "6110 Acme")
    assert "project=ACME-1" in acme["Journal/Description"]
    assert "task=ACME-1:design" in acme["Journal/Description"]
    assert "provider=anthropic" in acme["Journal/Description"]
    assert "client=" not in acme["Journal/Description"]
    default = next(r for r in rows if r["Account Name"] == "6100 AI Compute")
    assert "PARTIAL" in default["Journal/Description"]


def test_the_readme_says_the_headers_are_mapped_on_import_and_cites_the_page():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    qbo = readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]
    assert "Journal/Description" in qbo
    text = " ".join(qbo.split())
    assert "maps the headers of the file to its fields on import" in text
    assert "a renamed column can be mapped by hand" in text
    assert "https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/import-journal-entries-quickbooks-online/L4tQBwbs7_US_en_US" in qbo


def test_the_readme_names_dimensions_in_description_as_a_known_limit():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    qbo = readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]
    assert "Known limit: the dimensions are text in `Journal/Description`." in qbo
    assert "will not read them as\nClass, Location" in qbo


def test_qbo_is_idempotent_too(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir(), b.mkdir()
    _, _, _, ta = run_journal(a, docs(), "--profile", "qbo")
    _, _, _, tb = run_journal(b, docs(), "--profile", "qbo")
    assert ta.read_bytes() == tb.read_bytes()


def test_an_unknown_profile_is_refused(tmp_path, capsys):
    records = write_jsonl(tmp_path / "r.jsonl", docs())
    with pytest.raises(SystemExit):
        run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(write_map(tmp_path)),
            "--profile", "xero", str(records))
    assert "xero" in capsys.readouterr().err


def test_a_dimension_cell_that_a_spreadsheet_would_run_as_a_formula_is_neutralised(tmp_path):
    text = MAP_TEXT.replace('account = "6110 Acme"', 'account = "6110 Acme"\ndimension = "=1+1"')
    _, _, rows, _ = run_journal(tmp_path, [rec(request_id="a", tags=["project:ACME-1"])],
                                "--profile", "generic", map_text=text)
    assert "'=1+1" in {r["dimension"] for r in rows}
    assert "=1+1" not in {r["dimension"] for r in rows}


@pytest.mark.parametrize("profile, column", [("generic", "account"), ("qbo", "Account Name")])
def test_an_account_cell_that_starts_like_a_formula_is_neutralised(tmp_path, profile, column):
    text = MAP_TEXT.replace('account = "6110 Acme"', 'account = "-6110 Acme"')
    _, _, rows, _ = run_journal(tmp_path, [rec(request_id="a", tags=["project:ACME-1"])],
                                "--profile", profile, map_text=text)
    assert "'-6110 Acme" in {r[column] for r in rows}


AP_MARK = """
[payable]
account = "2100 Accrued AI Spend"
account_type = "ap"
name = "Acme Cloud Ltd"
"""


def test_a_payable_line_carries_its_name_and_other_lines_have_none(tmp_path):
    rc, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo", map_text=MAP_TEXT + AP_MARK)
    assert rc == 0
    by_account = {r["Account Name"]: r["Name"] for r in rows}
    assert by_account["2100 Accrued AI Spend"] == "Acme Cloud Ltd"
    assert {name for account, name in by_account.items() if account != "2100 Accrued AI Spend"} == {""}


def test_a_receivable_mark_names_a_customer_on_the_lines_it_marks(tmp_path):
    text = MAP_TEXT + """
[receivable]
account = "6110 Acme"
account_type = "ar"
name = "Acme Corp"
"""
    _, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo", map_text=text)
    assert {r["Account Name"]: r["Name"] for r in rows}["6110 Acme"] == "Acme Corp"


def _name_warning(account: str, kind: str, table: str) -> str:
    return (f"warning: account '{account}' is marked {kind} in the map and its lines have no "
            "Name; QuickBooks Online requests a Name (a vendor or customer) on such lines, "
            f"though it is not a required column: add name = \"...\" to [{table}]")


@pytest.mark.parametrize("account, kind_code, kind, table", [
    ("2100 Accrued AI Spend", "ap", "Accounts Payable", "payable"),
    ("6110 Acme", "ar", "Accounts Receivable", "receivable"),
])
def test_a_marked_line_without_a_name_warns_and_the_export_completes(
        tmp_path, capsys, account, kind_code, kind, table):
    text = MAP_TEXT + f'\n[{table}]\naccount = "{account}"\naccount_type = "{kind_code}"\n'
    rc, _, rows, target = run_journal(tmp_path, docs(), "--profile", "qbo", map_text=text)
    err = capsys.readouterr().err
    assert rc == 0 and rows and target.exists()
    assert {r["Account Name"]: r["Name"] for r in rows}[account] == ""
    assert _name_warning(account, kind, table) in err.splitlines(), err
    assert "nothing was written" not in err


def test_a_marked_account_with_a_name_or_no_lines_does_not_warn(tmp_path, capsys):
    unused = '\n[unused]\naccount = "2999 Not Posted"\naccount_type = "ap"\n'
    rc, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo",
                                 map_text=MAP_TEXT + AP_MARK + unused)
    assert rc == 0 and rows
    assert "requests a Name" not in capsys.readouterr().err


def test_the_generic_profile_does_not_need_the_name(tmp_path, capsys):
    text = MAP_TEXT + '\n[payable]\naccount = "2100 Accrued AI Spend"\naccount_type = "ap"\n'
    rc, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "generic", map_text=text)
    assert rc == 0 and rows
    assert "requests a Name" not in capsys.readouterr().err


def test_the_readme_says_name_is_requested_and_the_duplicate_setting_per_country():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    qbo = " ".join(readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0].split())
    assert ("QuickBooks Online requests a Name (a vendor or customer) on those lines; Name "
            "is not in the page's list of required columns") in qbo
    assert "the export writes the line with an empty Name and warns on standard error" in qbo
    assert "it is required there" not in qbo and "the export is refused" not in qbo
    assert "some entries will not upload" in qbo
    assert "\"Warn if duplicate journal number is used\"" in qbo
    assert "\"Warn me if duplicate journal number is used\"" in qbo


def test_a_name_that_starts_like_a_formula_is_neutralised(tmp_path):
    text = MAP_TEXT + AP_MARK.replace("Acme Cloud Ltd", "=Acme")
    _, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo", map_text=text)
    assert "'=Acme" in {r["Name"] for r in rows}


def test_a_sub_account_name_is_written_as_it_is(tmp_path):
    text = MAP_TEXT.replace('"6110 Acme"', '"AI Compute:Acme"')
    _, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo", map_text=text)
    assert "AI Compute:Acme" in {r["Account Name"] for r in rows}


def test_a_map_account_with_a_number_prefix_is_warned_about_for_qbo_only(tmp_path, capsys):
    rc, _, rows, _ = run_journal(tmp_path, docs(), "--profile", "qbo")
    err = capsys.readouterr().err
    assert rc == 0 and rows
    for account in ("6100 AI Compute", "6110 Acme", "2100 Accrued AI Spend"):
        assert f"warning: map account '{account}' starts with an account number" in err
    assert "account numbers turned off" in err
    run_journal(tmp_path, docs(), "--profile", "generic", name="g.csv")
    assert "warning" not in capsys.readouterr().err


def test_plain_account_names_draw_no_warning(tmp_path, capsys):
    text = (MAP_TEXT.replace("6100 ", "").replace("2100 ", "").replace("6199 ", "")
            .replace("6190 ", "").replace("6110 ", "").replace("6120 ", "").replace("6130 ", ""))
    rc, _, _, _ = run_journal(tmp_path, docs(), "--profile", "qbo", map_text=text)
    assert rc == 0 and "warning" not in capsys.readouterr().err


def test_the_readme_says_accounts_go_by_name_with_account_numbers_off():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    qbo = readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]
    assert "account numbers" in qbo and "turned off" in qbo
    assert "Parent:Child" in qbo and "warn" in qbo
    assert "https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/"\
        "import-journal-entries-quickbooks-online/L4tQBwbs7_US_en_US" in qbo


def test_the_qbo_journal_number_is_at_most_21_characters_and_stable(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    _, _, rows, ta = run_journal(a, docs(), "--profile", "qbo")
    _, _, _, tb = run_journal(b, docs(), "--profile", "qbo")
    numbers = {r["Journal No."] for r in rows}
    assert len(numbers) == 1 and all(0 < len(n) <= 21 for n in numbers)
    assert ta.read_bytes() == tb.read_bytes()
    c = tmp_path / "c"
    c.mkdir()
    _, _, generic, _ = run_journal(c, docs(), "--profile", "generic")
    assert numbers == {"ALR-" + generic[0]["entry_ref"][-12:]}


def test_the_qbo_journal_number_changes_when_the_records_change(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    _, _, one, _ = run_journal(a, docs(), "--profile", "qbo")
    _, _, two, _ = run_journal(b, docs() + [rec(request_id="c", alr_id="c1", cost_usd=2.0)],
                               "--profile", "qbo")
    assert one[0]["Journal No."] != two[0]["Journal No."]


def test_the_readme_states_the_21_character_journal_number_as_an_inference():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    qbo = readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]
    assert "21 characters" in qbo and "inference" in qbo and "DocNumber" in qbo


def _qbo_section():
    readme = (Path(__file__).resolve().parent.parent / "MANUAL.md").read_text(encoding="utf-8")
    return readme.split("#### QuickBooks Online", 1)[1].split("\n### ", 1)[0]


def test_the_cited_and_not_cited_lists_agree_about_account_numbers():
    qbo = _qbo_section()
    assert "turned off" in qbo                               # stated as cited above
    uncited = qbo.split("**not cited, and not\nwritten**", 1)[1].split("\n\n", 1)[0]
    assert "account number" not in uncited
    for item in ("Class", "Location"):
        assert item in uncited


def test_the_dimensions_limit_is_worded_as_an_inference():
    qbo = _qbo_section()
    limit = qbo.split("**Known limit", 1)[1].split("\n\n", 1)[0]
    assert "inference" in limit and "not a statement by Intuit" in limit
    assert "will not read them as\nClass, Location" in limit
