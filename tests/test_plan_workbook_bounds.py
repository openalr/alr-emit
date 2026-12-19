"""The workbook read is bounded in memory in every part, not only the Plan sheet: the
probes of the second review (a workbook of a few KB that cost gigabytes), each held to a
stated tracemalloc peak; the element and depth caps; rows read only where the format
puts them; and the encoding refusals."""

from __future__ import annotations

import io
import tracemalloc
import zipfile
from urllib.parse import urlunsplit

import pytest

from alr_emit import plan_workbook as wb
from alr_emit import plans

OOXML = "schemas.openxmlformats.org"
MAIN = urlunsplit(("http", OOXML, "/spreadsheetml/2006/main", "", ""))
REL = urlunsplit(("http", OOXML, "/officeDocument/2006/relationships", "", ""))
PKG = urlunsplit(("http", OOXML, "/package/2006/relationships", "", ""))
A = "A"          # the first column's letter (a cell reference is built from it)
WB = (f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
      '<sheet name="Plan" sheetId="1" r:id="rId1"/></sheets></workbook>')
RELS = (f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="x" '
        'Target="worksheets/sheet1.xml"/></Relationships>')
HEADER = (f'<row r="1"><c r="{A}1" t="inlineStr"><is><t>task</t></is></c>'
          '<c r="B1" t="inlineStr"><is><t>budget_usd</t></is></c></row>')
TASK = (f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>5</t></is></c></row>')
M = 30 * 1024 * 1024        # the review probe size: a 30 MiB part, the zip a small fraction of it (deflate-build dependent)
# The stated bound: every probe below peaks under this (it measured 552 MB to 1816 MB).
PEAK_BOUND = 16 * 1024 * 1024


def sheet(rows: str) -> str:
    return f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData></worksheet>'


def book(wbx: str = WB, rels: str = RELS, sh: str | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wbx)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet(HEADER + TASK) if sh is None else sh)
    return out.getvalue()


def peak_of(raw: bytes):
    """(what reading ``raw`` gave or the refusal, the tracemalloc peak in bytes)."""
    tracemalloc.start()
    try:
        try:
            got = wb.plan_rows(raw)
        except wb.WorkbookError as exc:
            got = str(exc)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return got, peak


def deep(n: int) -> str:
    return "<x>" * n + "</x>" * n


# ------------------------------------------------------------------ 1: memory, every part

def test_deep_nesting_in_the_workbook_part_stays_small():
    raw = book(wbx=WB.replace("</sheets>", "</sheets>" + deep(M // 7)))
    got, peak = peak_of(raw)
    assert got == (f"the workbook part xl/workbook.xml declares more than "
                   f"{wb.MAX_SMALL_PART_BYTES} bytes once decompressed; it is not read")
    assert peak < PEAK_BOUND, peak
    # under the small-part cap, the depth cap refuses it
    got, peak = peak_of(book(wbx=WB.replace("</sheets>", "</sheets>" + deep(100000))))
    assert got == (f"the workbook part xl/workbook.xml nests its elements more than "
                   f"{wb.MAX_DEPTH} deep; it is not read")
    assert peak < PEAK_BOUND, peak


def test_many_elements_in_the_workbook_part_stay_small():
    got, peak = peak_of(book(wbx=WB.replace("</sheets>", "</sheets>" + "<a/>" * (M // 4))))
    assert "xl/workbook.xml declares more than" in got and peak < PEAK_BOUND, peak
    # under the cap it is streamed, never a tree: read, and small
    filler = "<a/>" * ((wb.MAX_SMALL_PART_BYTES - 400) // 4)
    got, peak = peak_of(book(wbx=WB.replace("</sheets>", "</sheets>" + filler)))
    assert got[1] == (2, ["P-1:a", "5"]) and peak < PEAK_BOUND, peak


def test_many_elements_in_the_relationships_part_stay_small():
    got, peak = peak_of(book(rels=RELS.replace("</Relationships>",
                                               "<a/>" * (M // 4) + "</Relationships>")))
    assert "xl/_rels/workbook.xml.rels declares more than" in got and peak < PEAK_BOUND, peak
    filler = "<a/>" * ((wb.MAX_SMALL_PART_BYTES - 400) // 4)
    got, peak = peak_of(book(rels=RELS.replace("</Relationships>",
                                               filler + "</Relationships>")))
    assert got[1] == (2, ["P-1:a", "5"]) and peak < PEAK_BOUND, peak


def test_deep_nesting_in_the_sheet_stays_small():
    sheet_xml = (f'<worksheet xmlns="{MAIN}"><sheetData>' + deep(M // 7)
                 + "</sheetData></worksheet>")
    raw = book(sh=sheet_xml)
    part_len = len(sheet_xml.encode())
    assert len(raw) * 100 < part_len, (len(raw), part_len)
    got, peak = peak_of(raw)
    assert got == (f"the workbook part xl/worksheets/sheet1.xml nests its elements more "
                   f"than {wb.MAX_DEPTH} deep; it is not read")
    assert peak < PEAK_BOUND, peak


def test_all_three_parts_at_once_stay_small():
    raw = book(wbx=WB.replace("</sheets>", "</sheets>" + "<a/>" * (M // 4)),
               rels=RELS.replace("</Relationships>", "<a/>" * (M // 4) + "</Relationships>"),
               sh=f'<worksheet xmlns="{MAIN}"><sheetData>' + deep(M // 7)
               + "</sheetData></worksheet>")
    got, peak = peak_of(raw)
    assert "declares more than" in got and peak < PEAK_BOUND, peak


def test_the_caps_are_the_documented_named_constants():
    assert wb.MAX_SMALL_PART_BYTES == 1024 * 1024
    assert wb.MAX_DEPTH == 64
    assert wb.MAX_ELEMENTS == 1000000
    assert wb.CHUNK_BYTES == 64 * 1024


# ------------------------------------------------------------------ 2: elements per part

def test_millions_of_empty_cells_are_refused_at_the_element_cap():
    raw = book(sh=sheet(HEADER + "<row>" + "<c/>" * (M // 4) + "</row>"))
    got, peak = peak_of(raw)
    assert got == (f"the workbook part xl/worksheets/sheet1.xml holds more than "
                   f"{wb.MAX_ELEMENTS} elements; it is not read")
    assert peak < PEAK_BOUND, peak


def test_the_element_cap_counts_every_element(monkeypatch):
    # a count, not a time: the part is refused at the first element past the cap
    counted = []
    real = wb._expat

    def counting(name, chunks, start=None, end=None, text=None):
        def start_counted(tag, attrs, stack):
            counted.append(name)
            if start is not None:
                start(tag, attrs, stack)
        return real(name, chunks, start_counted, end, text)

    monkeypatch.setattr(wb, "_expat", counting)
    monkeypatch.setattr(wb, "MAX_ELEMENTS", 1000)
    got, _ = peak_of(book(sh=sheet(HEADER + "<row>" + "<c/>" * 5000 + "</row>")))
    assert got == ("the workbook part xl/worksheets/sheet1.xml holds more than 1000 "
                   "elements; it is not read")
    assert counted.count("xl/worksheets/sheet1.xml") == 1000


# ------------------------------------------------------------------ 3: where a row may be

def test_a_row_outside_sheet_data_or_the_main_namespace_is_never_read():
    # an r that is no row number, too: a row out of place is not read at all
    hidden = ('<row r="bad"><c r="{A}9" t="inlineStr"><is><t>ACME:hidden</t></is></c>'
              "</row>")
    ext = (f'<worksheet xmlns="{MAIN}"><sheetData>{HEADER}{TASK}</sheetData>'
           f"<extLst><ext>{hidden.format(A=A)}</ext></extLst></worksheet>")
    assert wb.plan_rows(book(sh=ext)) == [(1, ["task", "budget_usd"]), (2, ["P-1:a", "5"])]
    other = (f'<worksheet xmlns="{MAIN}"><sheetData>{HEADER}{TASK}'
             f'<row xmlns="urn:other" r="bad"><c r="{A}9" t="inlineStr"><is><t>ACME:hidden'
             "</t></is></c></row></sheetData></worksheet>")
    assert wb.plan_rows(book(sh=other)) == [(1, ["task", "budget_usd"]), (2, ["P-1:a", "5"])]
    cell_elsewhere = (f'<worksheet xmlns="{MAIN}"><sheetData>{HEADER}<row r="2">'
                      f'<c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c>'
                      '<x><c r="B2" t="inlineStr"><is><t>9</t></is></c></x></row>'
                      "</sheetData></worksheet>")
    assert wb.plan_rows(book(sh=cell_elsewhere))[1] == (2, ["P-1:a", ""])


# ------------------------------------------------------------------ 4: inlineStr formula

def test_an_inline_string_formula_with_no_text_is_refused():
    row = (f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c>'
           '<c r="B2" t="inlineStr"><f>C9</f></c></row>')
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(book(sh=sheet(HEADER + row)))
    assert str(caught.value) == ("Plan tab cell B2 holds a formula with no stored value; "
                                 "open and save it in your spreadsheet app so the value is "
                                 "stored")


# ------------------------------------------------------------------ 5: UTF-16 with no BOM

def test_a_utf16_part_with_no_byte_order_mark_is_refused():
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as zf:
        zf.writestr("xl/workbook.xml", WB)
        zf.writestr("xl/_rels/workbook.xml.rels", RELS)
        zf.writestr("xl/worksheets/sheet1.xml", sheet(HEADER + TASK).encode("utf-16-le"))
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(raw.getvalue())
    assert str(caught.value) == ("the workbook part xl/worksheets/sheet1.xml is not UTF-8; "
                                 "a workbook alr reads is written in UTF-8")


# ------------------------------------------------------------------ 6: positions, encodings

def test_a_part_that_is_not_xml_names_its_line_and_column():
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(book(sh=f'<worksheet xmlns="{MAIN}">\n  <sheetData><row></sheetData>'))
    assert str(caught.value) == ("the workbook part xl/worksheets/sheet1.xml is not XML "
                                 "(line 2, column 21)")


@pytest.mark.parametrize("encoding", ["UTF8", "utf_8", "U_T_F-8", "us-ascii"])
def test_an_encoding_name_other_than_utf8_is_refused_by_name(encoding):
    text = f'<?xml version="1.0" encoding="{encoding}"?>' + sheet(HEADER + TASK)
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(book(sh=text))
    assert str(caught.value) == (f"the workbook part xl/worksheets/sheet1.xml declares the "
                                 f"encoding {encoding}; a workbook alr reads declares UTF-8")
    for fine in ("UTF-8", "utf-8"):
        text = f'<?xml version="1.0" encoding="{fine}"?>' + sheet(HEADER + TASK)
        assert wb.plan_rows(book(sh=text))[1] == (2, ["P-1:a", "5"])


def test_a_header_only_plan_tab_still_reads_through_plans():
    with pytest.raises(plans.CsvPlanError):
        wb.read_plan(book(sh=sheet(HEADER)))
