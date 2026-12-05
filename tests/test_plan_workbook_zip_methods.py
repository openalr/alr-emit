"""The zip methods and flags the workbook reader accepts. zipfile inflates a bzip2 or LZMA
entry's whole compressed read in one call, with no output limit, before any part cap is
checked (the sixth review: a 342-byte workbook peaked at 97.5 MB, and a sub-KB one can
reach gigabytes). So a part compressed by any method but stored or deflated, and an
encrypted part, is refused before it is opened, naming the part; each peak is measured
in a FRESH process, against a clean read's."""

from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlunsplit

import pytest
from capture_support import CURRENT_NOTES, doc_path

from alr_emit import plan_workbook as wb

OOXML = "schemas.openxmlformats.org"
MAIN = urlunsplit(("http", OOXML, "/spreadsheetml/2006/main", "", ""))
REL = urlunsplit(("http", OOXML, "/officeDocument/2006/relationships", "", ""))
PKG = urlunsplit(("http", OOXML, "/package/2006/relationships", "", ""))
A = "A"          # the first column's letter (a cell reference is built from it)
HEADER = (f'<row r="1"><c r="{A}1" t="inlineStr"><is><t>task</t></is></c>'
          '<c r="B1" t="inlineStr"><is><t>budget_usd</t></is></c></row>')
TASK = (f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>5</t></is></c></row>')
WORKBOOK = (f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
            '<sheet name="Plan" sheetId="1" r:id="rId1"/></sheets></workbook>')
SHEET = "xl/worksheets/sheet1.xml"
M = 30 * 1024 * 1024


def book(*, workbook: str = WORKBOOK, sheet_tail: str = "",
         methods: dict | None = None) -> bytes:
    """A small workbook; ``methods`` gives a part's compression method (deflate else)."""
    methods = methods or {}
    parts = {
        "xl/workbook.xml": workbook,
        "xl/_rels/workbook.xml.rels": (f'<Relationships xmlns="{PKG}"><Relationship '
                                       'Id="rId1" Type="x" Target="worksheets/sheet1.xml"/>'
                                       "</Relationships>"),
        SHEET: (f'<worksheet xmlns="{MAIN}"><sheetData>{HEADER}{TASK}</sheetData>'
                f"{sheet_tail}</worksheet>"),
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, text in parts.items():
            zf.writestr(name, text.encode("utf-8"),
                        compress_type=methods.get(name, zipfile.ZIP_DEFLATED))
    return out.getvalue()


def patch(raw: bytes, name: str, *, flags: int | None = None, method: int | None = None,
          size: int | None = None) -> bytes:
    """``raw`` with one entry's flag bits, method or uncompressed size rewritten in its
    local header and its central directory record alike."""
    data = bytearray(raw)
    wanted = name.encode()
    # (signature, offset of the flags, of the method, of the size, of the name length)
    for sig, f_at, m_at, s_at, n_at, name_at in ((b"PK\x03\x04", 6, 8, 22, 26, 30),
                                                 (b"PK\x01\x02", 8, 10, 24, 28, 46)):
        at = data.find(sig)
        found = False
        while at >= 0:
            length = struct.unpack_from("<H", data, at + n_at)[0]
            if bytes(data[at + name_at:at + name_at + length]) == wanted:
                if flags is not None:
                    struct.pack_into("<H", data, at + f_at, flags)
                if method is not None:
                    struct.pack_into("<H", data, at + m_at, method)
                if size is not None:
                    struct.pack_into("<I", data, at + s_at, size)
                found = True
            at = data.find(sig, at + 4)
        assert found, (sig, name)
    return bytes(data)


def refused(raw: bytes) -> str:
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(raw)
    return str(caught.value)


def method_refusal(name: str, method: str) -> str:
    return (f"the workbook part {name} is compressed with {method}; alr reads only stored "
            "or deflated parts (as spreadsheet apps save them); it is not read")


def test_stored_and_deflated_parts_are_read():
    assert wb.READ_METHODS == (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
    assert len(wb.plan_rows(book())) == 2
    stored = {n: zipfile.ZIP_STORED for n in ("xl/workbook.xml", SHEET)}
    assert len(wb.plan_rows(book(methods=stored))) == 2
    assert len(wb.plan_rows(wb.build())) == 1          # alr's own workbook: stored


@pytest.mark.parametrize("module, method, word", [("bz2", zipfile.ZIP_BZIP2, "bzip2"),
                                                   ("lzma", zipfile.ZIP_LZMA, "LZMA")])
@pytest.mark.parametrize("part", ["xl/workbook.xml", "xl/_rels/workbook.xml.rels", SHEET])
def test_a_bzip2_or_lzma_part_is_refused_naming_the_part_and_method(module, method, word,
                                                                    part):
    pytest.importorskip(module)
    assert refused(book(methods={part: method})) == method_refusal(part, word)


def test_a_shared_strings_part_of_another_method_is_refused_too():
    pytest.importorskip("bz2")
    out = io.BytesIO()
    source = zipfile.ZipFile(io.BytesIO(book()))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in source.namelist():
            zf.writestr(name, source.read(name))
        zf.writestr("xl/sharedStrings.xml", f'<sst xmlns="{MAIN}"/>',
                    compress_type=zipfile.ZIP_BZIP2)
    assert refused(out.getvalue()) == method_refusal("xl/sharedStrings.xml", "bzip2")


def test_a_part_the_reader_never_opens_is_never_checked():
    # styles, a theme or an image: never inflated, so its method costs nothing
    pytest.importorskip("bz2")
    out = io.BytesIO()
    source = zipfile.ZipFile(io.BytesIO(book()))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in source.namelist():
            zf.writestr(name, source.read(name))
        zf.writestr("xl/styles.xml", " " * 100000, compress_type=zipfile.ZIP_BZIP2)
    assert len(wb.plan_rows(out.getvalue())) == 2


@pytest.mark.parametrize("method, word", [(9, "deflate64"), (99, "method 99")])
def test_any_other_method_is_refused_by_name_or_number(method, word):
    assert refused(patch(book(), SHEET, method=method)) == method_refusal(SHEET, word)


@pytest.mark.parametrize("bit, what", [(0x1, "is encrypted"),
                                       (0x20, "holds compressed patch data"),
                                       (0x40, "is encrypted (strong encryption)")])
def test_an_encrypted_or_patch_entry_is_refused_before_it_is_opened(bit, what):
    assert refused(patch(book(), SHEET, flags=bit)) == (
        f"the workbook part {SHEET} {what}; alr reads no such part; it is not read")


def test_a_data_descriptor_entry_is_read_and_its_size_lie_fails_closed():
    # bit 3: sizes after the data. zipfile reads by the central directory's, and what a
    # part really decompresses to is counted, so a size that lies is a named refusal
    assert len(wb.plan_rows(patch(book(), SHEET, flags=0x8))) == 2
    understated = patch(book(), SHEET, flags=0x8, size=20)
    assert refused(understated).startswith(f"the workbook part {SHEET} cannot be read ")
    # an overstated size reads only what the data really holds (its CRC checked)
    assert len(wb.plan_rows(patch(book(), SHEET, flags=0x8, size=10 ** 6))) == 2
    past = patch(book(), SHEET, flags=0x8, size=wb.MAX_PART_BYTES + 1)
    assert refused(past) == (f"the workbook part {SHEET} declares more than "
                             f"{wb.MAX_PART_BYTES} bytes once decompressed; it is not read")


# ------------------------------------------------------------------ in a fresh process

CHILD = r"""
import json, sys
from alr_emit import plan_workbook as wb
raw = open(sys.argv[1], "rb").read()
try:
    wb.plan_rows(raw)
    got = "read"
except wb.WorkbookError as exc:
    got = str(exc)
print(json.dumps({"got": got}))
"""

# The measuring process is started by a small launcher, never by the test process
# itself: a fork child's peak starts at its parent's (Linux keeps it across exec).
LAUNCH = r"""
import json, resource, subprocess, sys
done = subprocess.run(sys.argv[1:], capture_output=True, text=True)
sys.stderr.write(done.stderr)
got = json.loads(done.stdout.strip().splitlines()[-1])
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
got["peak"] = peak if sys.platform == "darwin" else peak * 1024
print(json.dumps(got))
"""
# Over a clean read's peak (before the fix the bzip2 probe peaked about 68 MB over it,
# the LZMA one about 70 MB).
PEAK_BOUND = 16 * 1024 * 1024


def child_read(tmp_path, name: str, raw: bytes) -> dict:
    pytest.importorskip("resource")
    assert len(raw) <= 8 * 1024 * 1024
    path = tmp_path / name
    path.write_bytes(raw)
    done = subprocess.run([sys.executable, "-c", LAUNCH, sys.executable, "-c", CHILD,
                           str(path)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_tiny_bzip2_bomb_declared_small_is_refused_at_a_small_peak(tmp_path):
    # the review's bz_small: the workbook part (cap 1 MiB) declares 1000 bytes and
    # inflates to 30 MiB from a few hundred bytes
    pytest.importorskip("bz2")
    bomb = WORKBOOK.replace("<sheets>", " " * M + "<sheets>")
    raw = patch(book(workbook=bomb, methods={"xl/workbook.xml": zipfile.ZIP_BZIP2}),
                "xl/workbook.xml", size=1000)
    assert len(raw) < 4096
    clean = child_read(tmp_path, "clean.xlsx", book())
    assert clean["got"] == "read", clean
    got = child_read(tmp_path, "bz_small.xlsx", raw)
    assert got["got"] == method_refusal("xl/workbook.xml", "bzip2"), got
    assert got["peak"] - clean["peak"] < PEAK_BOUND, (got["peak"], clean["peak"])


@pytest.mark.parametrize("module, method, word", [("bz2", zipfile.ZIP_BZIP2, "bzip2"),
                                                   ("lzma", zipfile.ZIP_LZMA, "LZMA")])
def test_a_bzip2_or_lzma_sheet_of_30_mib_is_refused_at_a_small_peak(tmp_path, module,
                                                                    method, word):
    # the review's bz_32 and lz_32: accepted at 95 MB and 100 MB before
    pytest.importorskip(module)
    raw = book(sheet_tail="<extLst>" + "\n" * M + "</extLst>", methods={SHEET: method})
    clean = child_read(tmp_path, "clean.xlsx", book())
    got = child_read(tmp_path, f"{word}.xlsx", raw)
    assert got["got"] == method_refusal(SHEET, word), got
    assert got["peak"] - clean["peak"] < PEAK_BOUND, (got["peak"], clean["peak"])


def test_the_three_documents_name_the_two_methods_read():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    texts = {"docstring": wb.__doc__}
    for name in ("MANUAL.md", CURRENT_NOTES):
        with open(doc_path(name, Path(root)), encoding="utf-8") as fh:
            texts[name] = fh.read()
    for name, text in texts.items():
        words = " ".join(text.split())
        for phrase in ("stored or deflated" if name != CURRENT_NOTES
                       else "stored and deflated", "bzip2", "LZMA", "encrypted"):
            assert phrase in words, (name, phrase)


def test_the_readme_and_the_notes_name_the_compressed_patch_data_refusal():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("MANUAL.md", CURRENT_NOTES):
        with open(doc_path(name, Path(root)), encoding="utf-8") as fh:
            words = " ".join(fh.read().split()).replace("`", "")
        assert "compressed patch data (flag 0x20)" in words, name
