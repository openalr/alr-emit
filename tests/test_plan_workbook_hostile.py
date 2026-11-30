"""The workbook reader against hostile workbooks: bounded in memory, every failure a
named ``WorkbookError`` (never a traceback), no document type or entity ever parsed, and
each cell type read or refused by name."""

from __future__ import annotations

import io
import random
import tracemalloc
import zipfile
from urllib.parse import urlunsplit

import pytest

from alr_emit import plan_workbook as wb

OOXML = "schemas.openxmlformats.org"
MAIN = urlunsplit(("http", OOXML, "/spreadsheetml/2006/main", "", ""))
REL = urlunsplit(("http", OOXML, "/officeDocument/2006/relationships", "", ""))
PKG = urlunsplit(("http", OOXML, "/package/2006/relationships", "", ""))
A = "A"          # the first column's letter (a cell reference is built from it)
HEADER = f'<row r="1"><c r="{A}1" t="inlineStr"><is><t>task</t></is></c>' \
         '<c r="B1" t="inlineStr"><is><t>budget_usd</t></is></c></row>'


def book(sheet_rows: str = "", shared: str | None = None, *, sheet: bytes | None = None,
         shared_raw: bytes | None = None, extra: dict | None = None) -> bytes:
    files = {
        "xl/workbook.xml": (f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
                            '<sheet name="Plan" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            f'<Relationships xmlns="{PKG}">'
            f'<Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/s.xml"/>'
            f'<Relationship Id="rId2" Type="{REL}/sharedStrings" Target="sst.xml"/>'
            "</Relationships>"),
        "xl/worksheets/s.xml": sheet if sheet is not None else (
            f'<worksheet xmlns="{MAIN}"><sheetData>{HEADER}{sheet_rows}</sheetData>'
            "</worksheet>"),
    }
    if shared_raw is not None:
        files["xl/sst.xml"] = shared_raw
    elif shared is not None:
        files["xl/sst.xml"] = f'<sst xmlns="{MAIN}">{shared}</sst>'
    files.update(extra or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text if isinstance(text, bytes) else text.encode("utf-8"))
    return out.getvalue()


def refused(raw: bytes) -> str:
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(raw)
    return str(caught.value)


# ------------------------------------------------------------------ 1: bounded in memory

def test_a_small_hostile_workbook_stays_small_in_memory():
    # 2000 rows of one blank cell at column ZZZ: a dense reader built 144 KB a row
    rows = "".join(f'<row r="{n}"><c r="ZZZ{n}"/></row>' for n in range(2, 2002))
    raw = book(rows)
    assert len(raw) < 20000
    tracemalloc.start()
    try:
        assert wb.plan_rows(raw) == [(1, ["task", "budget_usd"])]
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024, peak


def test_a_value_past_the_last_column_and_past_the_header_are_refused():
    far = refused(book('<row r="2"><c r="ZZZ2" t="inlineStr"><is><t>x</t></is></c></row>'))
    assert far.startswith("Plan tab cell ZZZ2 holds a value past column AF")
    fourth = wb.column_letter(3) + "2"           # the fourth column, row 2
    past = refused(book(f'<row r="2"><c r="{fourth}" t="inlineStr"><is><t>x</t></is></c></row>'))
    assert past == f"Plan tab cell {fourth} holds a value past the header's last column (B)"


def test_the_row_count_is_capped(monkeypatch):
    monkeypatch.setattr(wb, "MAX_ROWS", 5)
    raw = book("".join(f'<row r="{n}"/>' for n in range(2, 8)))
    assert refused(raw) == "the Plan tab holds more than 5 rows; it is not read"


def test_the_shared_string_count_is_capped(monkeypatch):
    monkeypatch.setattr(wb, "MAX_SHARED_STRINGS", 3)
    raw = book("", "<si><t>a</t></si>" * 4)
    assert refused(raw) == "the workbook holds more than 3 shared strings; it is not read"


# ------------------------------------------------------------------ 2: only WorkbookError

@pytest.mark.parametrize("given", ["\u00b2", "1" * 4000, "0", "-1", "1048577", " 2"])
def test_a_row_attribute_is_ascii_digits_of_bounded_length(given):
    raw = book(f'<row r="{given}"><c t="inlineStr"><is><t>x</t></is></c></row>')
    assert refused(raw).startswith("the Plan tab names a row ")


def test_a_row_attribute_past_the_attribute_value_cap_is_refused_by_it():
    raw = book(f'<row r="{"1" * (wb.MAX_CELL_CHARS + 1)}"><c t="inlineStr"><is><t>x</t></is>'
               "</c></row>")
    assert refused(raw) == ("the workbook part xl/worksheets/s.xml holds an attribute value "
                            f"longer than {wb.MAX_CELL_CHARS} characters; it is not read")


def test_a_bad_cell_reference_is_refused():
    assert "which is no cell reference" in refused(book('<row r="2"><c r="A\u00b2"/></row>'))


def test_a_zip_feature_alr_cannot_read_is_a_workbook_error(monkeypatch):
    raw = book()

    def unsupported(*_args, **_kwargs):
        raise NotImplementedError("zip file version 10.6")
    monkeypatch.setattr(zipfile.ZipFile, "open", unsupported)
    assert refused(raw).startswith("the workbook part xl/workbook.xml cannot be read "
                                      "(NotImplementedError")


def test_a_value_error_from_a_part_read_is_a_workbook_error(monkeypatch):
    raw = book()

    def negative(*_args, **_kwargs):
        raise ValueError("negative seek value")
    monkeypatch.setattr(zipfile.ZipFile, "open", negative)
    assert "cannot be read (ValueError" in refused(raw)


def test_any_other_exception_inside_the_reader_is_a_workbook_error(monkeypatch):
    raw = book()

    def broken(*_args, **_kwargs):
        raise RuntimeError("anything")
    monkeypatch.setattr(wb, "_shared_strings", broken)
    monkeypatch.setattr(wb, "_Sheet", broken)
    assert refused(raw).startswith("the workbook cannot be read (RuntimeError")


def test_a_seeded_fuzz_lets_only_workbook_error_out():
    rng = random.Random(775)
    rows = (f'<row r="2"><c r="{A}2" t="s"><v>0</v></c><c r="B2"><v>6.00</v></c></row>'
            f'<row r="3"><c r="{A}3" t="inlineStr"><is><t>P-1:b</t></is></c>'
            '<c r="B3" t="str"><f>1+1</f><v>2</v></c></row>')
    base = book(rows, "<si><t>P-1:a</t></si>")
    stored = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base)) as src, \
            zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info))
    for seed_bytes in (base, stored.getvalue()):
        for _ in range(600):
            data = bytearray(seed_bytes)
            for _ in range(rng.randint(1, 6)):
                at = rng.randrange(len(data))
                choice = rng.random()
                if choice < 0.6:
                    data[at] = rng.randrange(256)
                elif choice < 0.8:
                    del data[at:at + rng.randint(1, 8)]
                else:
                    data[at:at] = bytes(rng.randrange(256) for _ in range(rng.randint(1, 8)))
            try:
                wb.plan_rows(bytes(data))
            except wb.WorkbookError:
                pass


# ------------------------------------------------------------------ 3: no document type

def test_a_utf16_part_with_an_entity_is_refused_and_never_expanded():
    text = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE sst [<!ENTITY e "acme">]>'
            f'<sst xmlns="{MAIN}"><si><t>&e;</t></si></sst>')
    raw = book(f'<row r="2"><c r="{A}2" t="s"><v>0</v></c></row>',
               shared_raw=b"\xff\xfe" + text.encode("utf-16-le"))
    assert refused(raw) == ("the workbook part xl/sst.xml is not UTF-8; a workbook alr reads "
                            "is written in UTF-8")


def test_an_encoding_declaration_other_than_utf8_is_refused():
    text = (f'<?xml version="1.0" encoding="ISO-8859-1"?><sst xmlns="{MAIN}">'
            "<si><t>a</t></si></sst>")
    assert refused(book("", shared_raw=text.encode("latin-1"))) == (
        "the workbook part xl/sst.xml declares the encoding ISO-8859-1; a workbook alr reads "
        "declares UTF-8")


def test_the_parser_itself_refuses_a_declaration_the_byte_search_misses(monkeypatch):
    # with the cheap byte search switched off, expat's own handlers still refuse it, so
    # no entity is ever expanded into a cell
    monkeypatch.setattr(wb, "_byte_guard", lambda name, data: None)
    text = (f'<!DOCTYPE sst [<!ENTITY e "acme">]><sst xmlns="{MAIN}"><si><t>&e;</t></si>'
            "</sst>")
    raw = book(f'<row r="2"><c r="{A}2" t="s"><v>0</v></c></row>',
               shared_raw=text.encode("utf-8"))
    assert refused(raw) == ("the workbook part xl/sst.xml holds a document type "
                            "declaration; a workbook alr reads holds none")


# ------------------------------------------------------------------ 5, 6, 7: cells

def cell_rows(cell: str) -> str:
    return f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c>{cell}</row>'


@pytest.mark.parametrize("index", ["-1", "-3", "5", "x", "1e2"])
def test_a_shared_string_index_out_of_range_or_negative_is_refused(index):
    raw = book(cell_rows(f'<c r="B2" t="s"><v>{index}</v></c>'), "<si><t>a</t></si>" * 3)
    assert refused(raw) == "Plan tab cell B2 names a shared string the workbook does not hold"


@pytest.mark.parametrize("cell,value", [
    ('<c r="B2" t="b"><v>1</v></c>', "true"),
    ('<c r="B2" t="b"><v>0</v></c>', "false"),
    ('<c r="B2" t="d"><v>2026-10-23</v></c>', "2026-10-23"),
    ('<c r="B2" t="str"><f>C1</f><v>6.00</v></c>', "6.00"),
    ('<c r="B2"><f>1+1</f><v>2</v></c>', "2"),
    ('<c r="B2" t="inlineStr"><is><r><t>6.</t></r><r><t>00</t></r></is></c>', "6.00"),
    ('<c r="B2" t="s"><v>1</v></c>', "b"),
    ('<c r="B2"><v>150.5</v></c>', "150.5"),
])
def test_each_cell_type_reads_as_its_text(cell, value):
    raw = book(cell_rows(cell), "<si><t>a</t></si><si><t>b</t></si>")
    assert wb.plan_rows(raw)[1] == (2, ["P-1:a", value])


@pytest.mark.parametrize("cell,why", [
    ('<c r="B2" t="e"><v>#N/A</v></c>', "Plan tab cell B2 holds a spreadsheet error value"),
    ('<c r="B2" t="b"><v>2</v></c>', "Plan tab cell B2 holds a boolean that is neither 0 nor 1"),
    ('<c r="B2" t="zz"><v>1</v></c>', "Plan tab cell B2 has a cell type 'zz' alr does not read"),
])
def test_an_odd_cell_type_is_refused_naming_the_cell(cell, why):
    assert refused(book(cell_rows(cell), "<si><t>a</t></si>")).startswith(why)


def test_a_formula_with_no_stored_value_is_refused_naming_the_cell():
    raw = book(cell_rows('<c r="B2"><f>SUM(C1:C9)</f></c>'))
    assert refused(raw) == ("Plan tab cell B2 holds a formula with no stored value; open and "
                            "save it in your spreadsheet app so the value is stored")


# ------------------------------------------------------------------ 6: each part guard alone

def test_the_declared_size_guard_alone(monkeypatch):
    monkeypatch.setattr(wb, "MAX_PART_BYTES", 50)
    assert refused(book()) == ("the workbook part xl/worksheets/s.xml declares more than 50 "
                               "bytes once decompressed; it is not read")
    monkeypatch.setattr(wb, "MAX_PART_BYTES", 32 * 1024 * 1024)
    monkeypatch.setattr(wb, "MAX_SMALL_PART_BYTES", 50)
    assert refused(book()) == ("the workbook part xl/workbook.xml declares more than 50 "
                               "bytes once decompressed; it is not read")


def test_the_real_size_guard_alone(monkeypatch):
    # an entry that understates its size: the read itself is capped and refused
    raw = book()
    real_open = zipfile.ZipFile.open

    class Endless:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        opened = False

        def read(self, n):
            # well-formed XML that never ends: only the size cap can stop it
            if not self.opened:
                self.opened = True
                return f'<workbook xmlns="{MAIN}">'.encode()
            return b"<a/>" * (n // 4)

    def opener(self, info, *args, **kwargs):
        return Endless() if getattr(info, "filename", info) == "xl/workbook.xml" else \
            real_open(self, info, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", opener)
    assert refused(raw) == (f"the workbook part xl/workbook.xml is larger than "
                            f"{wb.MAX_SMALL_PART_BYTES} bytes once decompressed; it is not "
                            "read")


def test_through_alr_plan_new_a_hostile_workbook_is_a_usage_error(tmp_path, monkeypatch):
    import contextlib
    import os

    from alr_emit.viewer import cli

    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path))
    path = tmp_path / "plan.xlsx"
    path.write_bytes(book('<row r="\u00b2"><c t="inlineStr"><is><t>x</t></is></c></row>'))
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(["plan", "new", "--project", "P-1", "--basis", "metered", "--from",
                         str(path), "--file", str(tmp_path / "s.jsonl"), "--by", "o"],
                        out=io.StringIO())
    assert code == 2 and "Traceback" not in err.getvalue()
    assert "plan.xlsx: the Plan tab names a row" in err.getvalue()
    assert not (tmp_path / "s.jsonl").exists()


def test_a_header_refusal_names_the_headers_own_row():
    from alr_emit import plans

    raw = book(sheet=(f'<worksheet xmlns="{MAIN}"><sheetData><row r="4">'
                      f'<c r="{A}4" t="inlineStr"><is><t>task</t></is></c>'
                      '<c r="B4" t="inlineStr"><is><t>bogus</t></is></c></row>'
                      "</sheetData></worksheet>").encode())
    with pytest.raises(plans.CsvPlanError) as caught:
        wb.read_plan(raw)
    assert str(caught.value).startswith('row 4, column "bogus": an unknown column')
    raw = book(sheet=(f'<worksheet xmlns="{MAIN}"><sheetData><row r="3">'
                      f'<c r="{A}3" t="inlineStr"><is><t>task</t></is></c>'
                      '<c r="B3" t="inlineStr"><is><t>budget_usd</t></is></c></row>'
                      "</sheetData></worksheet>").encode())
    with pytest.raises(plans.CsvPlanError) as caught:
        wb.read_plan(raw)
    assert str(caught.value).startswith("row 3: no task rows after the header")


def test_a_part_named_twice_is_refused_naming_it():
    import warnings

    out = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")              # zipfile warns of the duplicate name
        source = zipfile.ZipFile(io.BytesIO(book(TASK_ROW)))
        with zipfile.ZipFile(out, "w") as zf:
            for name in source.namelist():
                zf.writestr(name, source.read(name))
            zf.writestr("xl/worksheets/s.xml", f'<worksheet xmlns="{MAIN}"><sheetData>'
                        f"{HEADER}</sheetData></worksheet>")
    assert refused(out.getvalue()) == ("the workbook holds two parts named "
                                       "xl/worksheets/s.xml; a workbook holds each part once "
                                       "(it is damaged)")
    assert len(wb.plan_rows(book(TASK_ROW))) == 2    # each part once: read


def test_a_row_number_given_twice_is_refused_naming_it():
    twice = TASK_ROW + TASK_ROW
    assert refused(book(twice)) == ("the Plan tab holds row 2 twice; a spreadsheet app "
                                    "writes each row once (the workbook is damaged)")
    # a row with no number follows the one before it, so it can repeat a number too
    implicit = ('<row r="3"><c t="inlineStr"><is><t>P-1:b</t></is></c></row>'
                '<row r="2"><c t="inlineStr"><is><t>P-1:c</t></is></c></row>'
                '<row><c t="inlineStr"><is><t>P-1:d</t></is></c></row>')
    assert refused(book(implicit)) == ("the Plan tab holds row 3 twice; a spreadsheet app "
                                       "writes each row once (the workbook is damaged)")


TASK_ROW = f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c></row>'
