"""The planning workbook: ``alr plan workbook`` writes it, ``alr plan new|revise --from
plan.xlsx`` reads its Plan tab, standard library only, with a bounded read."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import zipfile
from pathlib import Path
from urllib.parse import urlunsplit
from xml.etree import ElementTree

import pytest

from alr_emit import plan_workbook as wb
from alr_emit import plans
from alr_emit.reserved import WORK_TYPE_STARTER
from alr_emit.viewer import cli, plan_cli

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "kit" / "plan-template.xlsx"
OOXML = "schemas.openxmlformats.org"
NS = {"m": urlunsplit(("http", OOXML, "/spreadsheetml/2006/main", "", ""))}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    emit = tmp_path / "emit"
    emit.mkdir()
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(emit))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan_cli, "now", lambda: "2026-10-22T09:00:00Z")
    return emit


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue(), err.getvalue()


def part(raw, name):
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return ElementTree.fromstring(zf.read(name))


def lists_tab(raw):
    sheet = part(raw, "xl/worksheets/sheet2.xml")
    columns: dict[str, list[str]] = {}
    rows = sheet.findall(".//m:row", NS)
    header = [c.find(".//m:t", NS).text for c in rows[0].findall("m:c", NS)]
    for row in rows[1:]:
        for c in row.findall("m:c", NS):
            letter = "".join(ch for ch in c.get("r") if ch.isalpha())
            columns.setdefault(header[ord(letter) - 65], []).append(c.find(".//m:t", NS).text)
    return header, columns


# ------------------------------------------------------------------ the workbook written

def test_the_plan_tabs_columns_are_the_csv_columns_exactly():
    [(number, header)] = wb.plan_rows(wb.build())
    assert number == 1 and tuple(header) == plans.CSV_COLUMNS
    assert set(plans.CSV_COLUMNS) == set(header) and len(header) == len(plans.CSV_COLUMNS)


def test_the_header_is_bold_and_frozen_and_every_column_is_text():
    raw = wb.build()
    sheet = part(raw, "xl/worksheets/sheet1.xml")
    pane = sheet.find(".//m:pane", NS)
    assert (pane.get("ySplit"), pane.get("state"), pane.get("topLeftCell")) == ("1", "frozen", wb.column_letter(0) + "2")
    assert {c.get("s") for c in sheet.find(".//m:row", NS)} == {"1"}
    styles = part(raw, "xl/styles.xml")
    xfs = styles.find("m:cellXfs", NS).findall("m:xf", NS)
    bold = styles.find("m:fonts", NS).findall("m:font", NS)[int(xfs[1].get("fontId"))]
    assert bold.find("m:b", NS) is not None and xfs[1].get("numFmtId") == "49"
    [col] = sheet.findall(".//m:col", NS)
    assert col.get("style") == "2" and xfs[2].get("numFmtId") == "49"
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert not [n for n in zf.namelist() if "vba" in n.lower() or n.endswith(".bin")]


def test_the_drop_downs_are_warning_style_whole_column_lists():
    raw = wb.build()
    sheet = part(raw, "xl/worksheets/sheet1.xml")
    found = {}
    for dv in sheet.findall(".//m:dataValidation", NS):
        assert (dv.get("type"), dv.get("errorStyle"), dv.get("allowBlank")) == \
            ("list", "warning", "1")
        found[dv.find("m:formula1", NS).text] = dv.get("sqref")
    expected = {}
    for name in wb.DROP_DOWNS:
        letter = wb.column_letter(plans.CSV_COLUMNS.index(name))
        expected[f"list_{name}"] = f"{letter}2:{letter}{wb.MAX_ROW}"
    assert found == expected
    names = {d.get("name"): d.text for d in part(raw, "xl/workbook.xml").findall(".//m:definedName", NS)}
    header = [h for h, _ in wb.LIST_COLUMNS]
    assert names == {f"list_{n}": f"Lists!${wb.column_letter(header.index(n))}$2:"
                     f"${wb.column_letter(header.index(n))}${wb.MAX_ROW}" for n in wb.DROP_DOWNS}


def test_the_kit_template_is_generated_and_carries_the_starter_lists_only():
    spec = importlib.util.spec_from_file_location("gen_plan_workbook",
                                                  ROOT / "tools" / "gen_plan_workbook.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert KIT.read_bytes() == gen.template()
    assert gen.main(["--check"]) == 0
    header, columns = lists_tab(KIT.read_bytes())
    assert header == [h for h, _ in wb.LIST_COLUMNS]
    assert columns == {"work_type": list(WORK_TYPE_STARTER),
                       "baseline_method": list(plans.BASELINE_METHODS),
                       "change": list(plans.CHANGES), "dropped": ["true", "false"]}
    assert wb.build(work_types=WORK_TYPE_STARTER) == wb.build(work_types=WORK_TYPE_STARTER)


def test_alr_plan_workbook_fills_lists_from_the_files_and_config(tmp_path, home):
    (home / "alr-clients.csv").write_text("client,name\nacme,Acme Corp\n", encoding="utf-8")
    (home / "alr-cost-centers.csv").write_text("cost_center\nCC-1\n", encoding="utf-8")
    cfg = tmp_path / "config" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text('clients = ["globex"]\nwork_types = ["pairing"]\n',
                                     encoding="utf-8")
    code, out, err = run("plan", "workbook")
    assert code == 0, err
    assert out.startswith("wrote plan.xlsx: ")
    _, columns = lists_tab((tmp_path / "plan.xlsx").read_bytes())
    assert columns["client"] == ["acme", "globex"]
    assert columns["client_name"] == ["Acme Corp"]
    assert columns["cost_center"] == ["CC-1"]
    assert columns["work_type"] == [*WORK_TYPE_STARTER, "pairing"]
    before = (tmp_path / "plan.xlsx").read_bytes()
    code, _, err = run("plan", "workbook")
    assert code == 1 and "plan.xlsx exists; name another file with --out" in err
    assert (tmp_path / "plan.xlsx").read_bytes() == before
    assert run("plan", "workbook", "--out", tmp_path / "other.xlsx")[0] == 0


# ------------------------------------------------------------------ reading a workbook

def sheet_xml(rows):
    """A Plan sheet: each row a list of (kind, text) cells, kind s (shared), inline, n, b,
    or None for a gap; returns (sheet xml, shared strings)."""
    shared: list[str] = []
    out = []
    for number, cells in rows:
        parts = []
        for i, cell in enumerate(cells):
            if cell is None:
                continue
            kind, text = cell
            ref = f"{wb.column_letter(i)}{number}"
            if kind == "s":
                shared.append(text)
                parts.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
            elif kind == "inline":
                parts.append(f'<c r="{ref}" t="inlineStr"><is><r><t>{text[:2]}</t></r>'
                             f'<r><t>{text[2:]}</t></r></is></c>')
            elif kind == "b":
                parts.append(f'<c r="{ref}" t="b"><v>{text}</v></c>')
            else:
                parts.append(f'<c r="{ref}"><v>{text}</v></c>')
        out.append(f'<row r="{number}">{"".join(parts)}</row>')
    sheet = (f'<worksheet xmlns="{NS["m"]}"><sheetData>{"".join(out)}</sheetData></worksheet>')
    sst = (f'<sst xmlns="{NS["m"]}">'
           + "".join(f"<si><t>{t}</t></si>" for t in shared) + "</sst>")
    return sheet, sst


def workbook(rows, *, tab="Plan", extra=None):
    sheet, sst = sheet_xml(rows)
    rel = urlunsplit(("http", OOXML, "/officeDocument/2006/relationships", "", ""))
    package = urlunsplit(("http", OOXML, "/package/2006/relationships", "", ""))
    files = {
        "[Content_Types].xml": "<Types/>",
        "xl/workbook.xml": (f'<workbook xmlns="{NS["m"]}" xmlns:r="{rel}"><sheets>'
                            f'<sheet name="Notes" sheetId="1" r:id="rId9"/>'
                            f'<sheet name="{tab}" sheetId="2" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            f'<Relationships xmlns="{package}">'
            f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/plan.xml"/>'
            f'<Relationship Id="rId2" Type="{rel}/sharedStrings" Target="sharedStrings.xml"/>'
            "</Relationships>"),
        "xl/worksheets/plan.xml": sheet, "xl/sharedStrings.xml": sst, **(extra or {})}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return out.getvalue()


HEADER = ["task", "budget_usd", "baseline_method", "baseline_note", "client", "role", "hours",
          "rate_usd"]
ROWS = [
    (1, [("s", h) for h in HEADER]),
    (2, [("s", "P-1:design"), ("s", "6.00"), ("s", "estimate"), ("inline", "a note"),
         ("s", "acme"), ("s", "engineer"), ("n", "8"), ("n", "150.5")]),
    (3, []),                                     # an empty row, as a spreadsheet leaves
    (5, [("s", "P-1:design"), None, None, None, None, ("s", "reviewer"), ("n", "1.5"),
         ("n", "95")]),
    (6, [("s", "P-1:build"), ("n", "2"), ("s", "estimate"), ("s", "none here"), None, None,
         None, None, None, None]),
]
CSV_TWIN = (",".join(HEADER) + "\n"
            "P-1:design,6.00,estimate,a note,acme,engineer,8,150.5\n"
            "P-1:design,,,,,reviewer,1.5,95\n"
            "P-1:build,2,estimate,none here,,,,\n")


def new(tmp_path, path, sink):
    return run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
               "--file", tmp_path / sink, "--by", "owner-1")


def test_a_workbook_plan_and_its_csv_twin_issue_identical_records(tmp_path):
    book = tmp_path / "plan.xlsx"
    book.write_bytes(workbook(ROWS))
    csv = tmp_path / "plan.csv"
    csv.write_text(CSV_TWIN, encoding="utf-8")
    assert new(tmp_path, book, "a.jsonl")[0] == 0
    assert new(tmp_path, csv, "b.jsonl")[0] == 0
    assert (tmp_path / "a.jsonl").read_bytes() == (tmp_path / "b.jsonl").read_bytes()
    line = (tmp_path / "a.jsonl").read_text(encoding="utf-8")
    assert '"budget_usd":6.00,' in line          # a text cell keeps the digits typed
    assert json.loads(line)["tasks"][0]["client"] == "acme"


def test_cells_are_read_as_the_text_they_hold():
    rows = wb.plan_rows(workbook([(1, [("s", "task"), ("s", "dropped"), ("s", "x")]),
                                  (2, [("inline", "P-1:a"), ("b", "1"), ("n", "0.1")])]))
    assert rows == [(1, ["task", "dropped", "x"]), (2, ["P-1:a", "true", "0.1"])]


def test_a_refusal_names_the_tab_row_and_column(tmp_path):
    rows = [ROWS[0], (4, [("s", "P-1:a"), ("n", "1.005"), ("s", "estimate"), ("s", "n"),
                          None, None, None, None])]
    book = tmp_path / "plan.xlsx"
    book.write_bytes(workbook(rows))
    code, _, err = new(tmp_path, book, "s.jsonl")
    assert code == 2 and not (tmp_path / "s.jsonl").exists()
    assert "plan.xlsx Plan tab row 4, column budget_usd: " in err
    assert "more than 2 decimal places" in err


def test_a_workbook_with_no_plan_tab_is_refused_naming_it(tmp_path):
    book = tmp_path / "plan.xlsx"
    book.write_bytes(workbook(ROWS, tab="Sheet1"))
    code, _, err = new(tmp_path, book, "s.jsonl")
    assert code == 2 and "the workbook has no tab named Plan" in err


def test_not_a_zip_and_a_document_type_are_refused(tmp_path):
    with pytest.raises(wb.WorkbookError, match="not a zip archive"):
        wb.plan_rows(b"name,budget\n")
    bomb = workbook(ROWS, extra={"xl/sharedStrings.xml": '<!DOCTYPE x [<!ENTITY a "aaaa">]>'
                                                         '<sst><si><t>&a;</t></si></sst>'})
    with pytest.raises(wb.WorkbookError, match="holds a document type declaration"):
        wb.plan_rows(bomb)


def test_the_read_is_bounded_each_limit_with_its_own_message(tmp_path, monkeypatch):
    raw = workbook(ROWS)
    monkeypatch.setattr(wb, "MAX_WORKBOOK_BYTES", len(raw) - 1)
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(raw)
    assert str(caught.value) == f"the workbook is larger than {len(raw) - 1} bytes; it is not read"
    book = tmp_path / "big.xlsx"
    book.write_bytes(raw)
    code, _, err = new(tmp_path, book, "s.jsonl")
    assert code == 2 and "the workbook is larger than" in err
    monkeypatch.setattr(wb, "MAX_WORKBOOK_BYTES", 8 * 1024 * 1024)
    # a part that decompresses past its limit (a zip bomb): refused, never read whole
    bomb = workbook(ROWS, extra={"xl/worksheets/plan.xml": "<x>" + " " * 200000 + "</x>"})
    assert len(bomb) < 20000
    monkeypatch.setattr(wb, "MAX_PART_BYTES", 100000)
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(bomb)
    assert str(caught.value) == ("the workbook part xl/worksheets/plan.xml declares more "
                                 "than 100000 bytes once decompressed; it is not read")


def test_the_named_constants_are_the_documented_limits():
    assert wb.MAX_WORKBOOK_BYTES == 8 * 1024 * 1024
    assert wb.MAX_PART_BYTES == 32 * 1024 * 1024
    assert plans.plan_file_form("Plan.XLSX") == "xlsx"
