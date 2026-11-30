"""One huge token inside a part under its byte cap: the third review's probes (2.4M
attributes on one element, 1.15M namespace declarations, a 30 MiB element name, a 30 MiB
attribute value, a 30 MiB text cell) peaked at 87 MB to 632 MB. Each is now refused with
its own message, and each peak is measured in a FRESH process (building the input in
the measuring process under-reports it), against a clean read's peak."""

from __future__ import annotations

import gc
import io
import json
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from urllib.parse import urlunsplit

import pytest

from alr_emit import plan_workbook as wb

OOXML = "schemas.openxmlformats.org"
MAIN = urlunsplit(("http", OOXML, "/spreadsheetml/2006/main", "", ""))
REL = urlunsplit(("http", OOXML, "/officeDocument/2006/relationships", "", ""))
PKG = urlunsplit(("http", OOXML, "/package/2006/relationships", "", ""))
A = "A"
HEADER = (f'<row r="1"><c r="{A}1" t="inlineStr"><is><t>task</t></is></c>'
          '<c r="B1" t="inlineStr"><is><t>budget_usd</t></is></c></row>')
TASK = (f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>P-1:a</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>5</t></is></c></row>')
M = 30 * 1024 * 1024


def book(rows: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
                    '<sheet name="Plan" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels",
                    f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="x" '
                    'Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml",
                    f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData></worksheet>')
    return out.getvalue()


def refused(raw: bytes) -> str:
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(raw)
    return str(caught.value)


PART = "the workbook part xl/worksheets/sheet1.xml"
TOKEN = (f"{PART} holds more than {wb.MAX_TOKEN_BYTES} bytes of markup the XML parser "
         "reports nothing for (one long tag, comment or other markup, or several in a "
         "row); it is not read")
ATTRS = f"{PART} holds an element with more than {wb.MAX_ATTRIBUTES} attributes; it is not read"


def test_the_caps_are_the_named_constants():
    assert wb.MAX_ATTRIBUTES == 64
    assert wb.MAX_NAME_CHARS == 256
    assert wb.MAX_TOKEN_BYTES == 1024 * 1024


def test_attributes_are_capped_per_element_namespace_declarations_included():
    at = " ".join(f'a{i}="1"' for i in range(wb.MAX_ATTRIBUTES - 1))
    assert len(wb.plan_rows(book(HEADER + f'<row r="2" {at}/>' + TASK.replace(
        'r="2"', 'r="3"', 1)))) == 2
    over = " ".join(f'a{i}="1"' for i in range(wb.MAX_ATTRIBUTES))      # with r: one past
    assert refused(book(HEADER + f'<row r="2" {over}/>')) == ATTRS
    ns = " ".join(f'xmlns:p{i}="u{i}"' for i in range(wb.MAX_ATTRIBUTES))
    assert refused(book(HEADER + f'<row r="2" {ns}/>')) == ATTRS


def test_a_long_name_is_refused():
    ok = "q" * wb.MAX_NAME_CHARS
    assert len(wb.plan_rows(book(HEADER + f"<{ok}/>" + TASK))) == 2
    assert refused(book(HEADER + f"<{ok}q/>")) == (
        f"{PART} holds an element name longer than {wb.MAX_NAME_CHARS} characters; it is "
        "not read")
    assert refused(book(HEADER + f'<row r="2" {ok}q="1"/>')) == (
        f"{PART} holds an attribute name longer than {wb.MAX_NAME_CHARS} characters; it is "
        "not read")


def test_a_long_attribute_value_is_refused():
    ok = "z" * wb.MAX_CELL_CHARS
    assert len(wb.plan_rows(book(HEADER + f'<row r="2" a="{ok}"/>' + TASK.replace(
        'r="2"', 'r="3"', 1)))) == 2
    assert refused(book(HEADER + f'<row r="2" a="{ok}z"/>')) == (
        f"{PART} holds an attribute value longer than {wb.MAX_CELL_CHARS} characters; it is "
        "not read")


def test_a_token_past_the_byte_cap_is_refused_before_expat_holds_it_whole():
    assert refused(book(HEADER + "<" + "q" * M + "/>")) == TOKEN
    assert refused(book(HEADER + "<!--" + "c" * M + "-->")) == TOKEN
    # text is reported in pieces as expat reads it, so it never counts as one token
    assert "text longer than" in refused(book(
        HEADER + f'<row r="2"><c r="{A}2" t="str"><v>' + "y" * M + "</v></c></row>"))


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
# itself: a fork child's peak starts at its parent's (Linux keeps it across exec), so a
# child of the test process, which built the input, would report the test's own peak.
LAUNCH = r"""
import json, resource, subprocess, sys
done = subprocess.run(sys.argv[1:], capture_output=True, text=True)
sys.stderr.write(done.stderr)
got = json.loads(done.stdout.strip().splitlines()[-1])
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
got["peak"] = peak if sys.platform == "darwin" else peak * 1024
print(json.dumps(got))
"""


def child_read(tmp_path, name: str, raw: bytes) -> dict:
    pytest.importorskip("resource")
    path = tmp_path / name
    path.write_bytes(raw)
    done = subprocess.run([sys.executable, "-c", LAUNCH, sys.executable, "-c", CHILD,
                           str(path)], capture_output=True,
                          text=True, timeout=300)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# Over a clean read's peak, in the fresh process (the probes measured 87 MB to 632 MB).
PEAK_BOUND = 16 * 1024 * 1024
PROBES = {
    "attributes": (HEADER + '<row r="2" ' + " ".join(f'a{i}="1"' for i in range(2400000))
                   + "/>", TOKEN),
    "namespaces": (HEADER + '<row r="2" ' + " ".join(f'xmlns:p{i}="u{i}"'
                                                     for i in range(1150000)) + "/>", TOKEN),
    "name": (HEADER + "<" + "q" * M + "/>", TOKEN),
    "value": (HEADER + '<row r="2" a="' + "z" * M + '"/>', TOKEN),
    "text": (HEADER + f'<row r="2"><c r="{A}2" t="inlineStr"><is><t>' + "y" * M
             + "</t></is></c></row>", f"Plan tab cell {A}2 holds text longer than"),
    "cdata": (HEADER + f'<row r="2"><c r="{A}2" t="inlineStr"><is><t><![CDATA[' + "y" * M
              + "]]></t></is></c></row>", f"Plan tab cell {A}2 holds text longer than"),
}


@pytest.mark.parametrize("probe", sorted(PROBES))
def test_a_huge_token_peaks_small_in_a_fresh_process(tmp_path, probe):
    clean = child_read(tmp_path, "clean.xlsx", book(HEADER + TASK))
    assert clean["got"] == "read", clean
    rows, why = PROBES[probe]
    got = child_read(tmp_path, f"{probe}.xlsx", book(rows))
    assert got["got"].startswith(why) if why != TOKEN else got["got"] == TOKEN, got
    assert got["peak"] - clean["peak"] < PEAK_BOUND, (got["peak"], clean["peak"])


# ------------------------------------------------------------------ distinct names

NAMES = (f"{PART} uses more than {wb.MAX_DISTINCT_NAMES} distinct element, attribute and "
         "processing-instruction names; it is not read")


def distinct_names(count: int, per_element: int = 1) -> str:
    """Elements in the sheet's extension block using ``count`` distinct attribute names."""
    out = []
    for first in range(0, count, per_element):
        attrs = " ".join(f'n{i}=""' for i in range(first, min(first + per_element, count)))
        out.append(f"<x {attrs}/>")
    return "".join(out)


def sheet_with(rows: str, extension: str) -> bytes:
    out = io.BytesIO()
    raw = book(rows)
    source = zipfile.ZipFile(io.BytesIO(raw))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                data = data.replace(b"</sheetData>", b"</sheetData><extLst>"
                                    + extension.encode() + b"</extLst>")
            zf.writestr(name, data)
    return out.getvalue()


def test_the_distinct_name_cap_is_the_named_constant_and_a_real_workbook_is_far_under():
    assert wb.MAX_DISTINCT_NAMES == 512
    # alr's own workbook, filled, reads (its parts use at most 44 distinct names)
    assert wb.plan_rows(wb.build([("acme", "Acme")], [("CC-1", None)], ["plan"]))[0][1][0] \
        == "project"


def test_distinct_names_past_the_cap_are_refused():
    assert len(wb.plan_rows(sheet_with(HEADER + TASK, distinct_names(400)))) == 2
    assert refused(sheet_with(HEADER + TASK, distinct_names(600))) == NAMES
    assert refused(sheet_with(HEADER + TASK, distinct_names(600, 60))) == NAMES


def test_millions_of_distinct_names_peak_small_in_a_fresh_process(tmp_path):
    # the fourth review's probe: about 4.1M distinct names, 64 per element (669 MB before)
    letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
    more = letters + "0123456789.-"

    def name(n: int) -> str:
        s = letters[n % len(letters)]
        n //= len(letters)
        for _ in range(3):
            s += more[n % len(more)]
            n //= len(more)
        return s

    parts, size, n = [], 0, 0
    while size < wb.MAX_PART_BYTES - 64 * 1024:
        piece = "<x " + " ".join(f'{name(n + k)}=""' for k in range(64)) + "/>"
        n += 64
        parts.append(piece)
        size += len(piece)
    clean = child_read(tmp_path, "clean.xlsx", book(HEADER + TASK))
    got = child_read(tmp_path, "names.xlsx", sheet_with(HEADER + TASK, "".join(parts)))
    assert got["got"] == NAMES, got
    assert got["peak"] - clean["peak"] < PEAK_BOUND, (got["peak"], clean["peak"])


# ------------------------------------------------------------------ instruction targets

LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
MORE = LETTERS + "0123456789.-"


def targets(count: int, width: int = 4) -> Iterator[str]:
    """``count`` distinct processing-instruction targets of ``width`` characters (never
    one starting ``xml``, which XML reserves)."""
    n = 0
    while count:
        k, t = n // len(LETTERS), LETTERS[n % len(LETTERS)]
        for _ in range(width - 1):
            t += MORE[k % len(MORE)]
            k //= len(MORE)
        n += 1
        if not t.lower().startswith("xml"):
            yield t
            count -= 1


def instructions(count: int, width: int = 4) -> str:
    return "".join(f"<?{t}?>" for t in targets(count, width))


def with_shared_strings(raw: bytes, sst: str, after: str = "") -> bytes:
    """``raw`` with a shared-strings part (read from its default name), holding ``sst``
    inside its root element and ``after`` after it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in source.namelist():
            zf.writestr(name, source.read(name))
        zf.writestr("xl/sharedStrings.xml", f'<sst xmlns="{MAIN}"><si><t>x</t></si>{sst}</sst>{after}')
    return out.getvalue()


SST = "the workbook part xl/sharedStrings.xml"


def test_distinct_instruction_targets_count_toward_the_distinct_name_cap():
    # pyexpat interns each target into the reader's names, as it does an element's name
    assert len(wb.plan_rows(sheet_with(HEADER + TASK, instructions(400)))) == 2
    assert refused(sheet_with(HEADER + TASK, instructions(600))) == NAMES
    raw = with_shared_strings(book(HEADER + TASK), instructions(600))
    assert refused(raw) == NAMES.replace(PART, SST)
    # after the root element no element follows, so only the instructions are counted
    raw = with_shared_strings(book(HEADER + TASK), "", instructions(600))
    assert refused(raw) == NAMES.replace(PART, SST)
    # one target used many times is one name
    assert len(wb.plan_rows(sheet_with(HEADER + TASK, "<?a?>" * 5000))) == 2


def test_a_long_instruction_target_is_refused():
    raw = sheet_with(HEADER + TASK, "<?" + "t" * (wb.MAX_NAME_CHARS + 1) + "?>")
    assert refused(raw) == (f"{PART} holds an instruction name longer than "
                            f"{wb.MAX_NAME_CHARS} characters; it is not read")
    assert len(wb.plan_rows(sheet_with(HEADER + TASK,
                                       "<?" + "t" * wb.MAX_NAME_CHARS + "?>"))) == 2


def test_each_parts_parser_and_names_are_freed_when_its_parse_ends():
    # The parser and its handlers refer to each other; without the reader breaking that
    # cycle, a part's parser (and every name it interned) lives until the garbage
    # collector runs, so two parts' names could be held at once.
    from xml.parsers import expat

    raw = with_shared_strings(book(HEADER + TASK), instructions(10))
    gc.collect()
    gc.disable()
    try:
        assert len(wb.plan_rows(raw)) == 2
        live = [o for o in gc.get_objects() if type(o) is expat.XMLParserType]
        assert refused(sheet_with(HEADER + TASK, instructions(600))) == NAMES
        live += [o for o in gc.get_objects() if type(o) is expat.XMLParserType]
    finally:
        gc.enable()
    assert live == []


def test_millions_of_distinct_instruction_targets_peak_small_in_a_fresh_process(tmp_path):
    # the fifth review's probe: about 3.5M to 4M distinct targets in the shared strings
    # and in the sheet, accepted at an 899 MB peak before; here a smaller one in both
    # parts (1M each, a few MB on disk), refused at the first part read
    raw = with_shared_strings(sheet_with(HEADER + TASK, instructions(1000000, 5)),
                              instructions(1000000))
    assert len(raw) <= 8 * 1024 * 1024
    clean = child_read(tmp_path, "clean.xlsx", book(HEADER + TASK))
    got = child_read(tmp_path, "targets.xlsx", raw)
    assert got["got"] in (NAMES, NAMES.replace(PART, SST)), got
    assert got["peak"] - clean["peak"] < PEAK_BOUND, (got["peak"], clean["peak"])


# ------------------------------------------------------------------ events per part

def test_adjacent_text_is_one_event_so_a_newline_flood_is_a_few_runs():
    # the fourth review's flood: newlines outside any cell (66 KB zip, 20 s before)
    calls = []
    part = (f'<worksheet xmlns="{MAIN}"><sheetData/><extLst>' + "\n" * (1024 * 1024)
            + "&#9;&lt;" * 1000 + "</extLst></worksheet>").encode()
    wb._expat("p", [part[i:i + wb.CHUNK_BYTES] for i in range(0, len(part), wb.CHUNK_BYTES)],
              text=calls.append)
    assert sum(len(c) for c in calls) == 1024 * 1024 + 2000
    assert len(calls) < 1024 * 1024 // 1000, len(calls)    # merged runs, not one per line


@pytest.mark.parametrize("unit", ["<?a?>", "<!---->", "<![CDATA[]]>", "<x/>"])
def test_every_event_counts_toward_the_event_cap(monkeypatch, unit):
    assert wb.MAX_EVENTS == 4000000
    monkeypatch.setattr(wb, "MAX_EVENTS", 1000)
    raw = book(HEADER + TASK + "</sheetData><extLst>" + unit * 1000 + "</extLst><sheetData>")
    assert refused(raw) == (f"{PART} holds more than 1000 elements, runs of text, comments "
                            "and other events; it is not read")
    assert len(wb.plan_rows(book(HEADER + TASK + "</sheetData><extLst>" + unit * 900
                                 + "</extLst><sheetData>"))) == 2


def test_the_documents_credit_the_part_cap_for_expats_raw_name_tables():
    # the sixth review: the name cap bounds the intern dict, not expat's own tables,
    # which are keyed by raw prefix:local names; the part cap bounds those
    import inspect
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "README.md"), encoding="utf-8") as fh:
        readme = " ".join(fh.read().split())
    doc = " ".join(wb.__doc__.split())
    source = " ".join(inspect.getsource(wb).replace("#", " ").split())
    assert "raw `prefix:local` names are bounded by the part's 32 MiB" in readme
    assert "raw ``prefix:local`` names are bounded by ``MAX_PART_BYTES``" in doc
    assert "This cap bounds that dict, NOT expat's own element-type and attribute-id " \
           "tables" in source
    assert "in its own tables and in the parser's intern dict" not in source


def test_the_token_refusal_counts_bytes_since_the_last_event_and_says_so():
    # the sixth review: two adjacent tags of about 0.6 MiB each, or over 1 MiB of
    # whitespace after the root, are refused by this cap; the message says what it counts
    value = "\U0001F600" * 4000            # 16000 bytes, under MAX_CELL_CHARS characters
    tag = "<x " + " ".join(f'a{i}="{value}"' for i in range(40)) + ">"
    assert wb.MAX_TOKEN_BYTES // 2 < len(tag.encode()) < wb.MAX_TOKEN_BYTES
    one = HEADER + TASK + "</sheetData><extLst>" + tag + "</x></extLst><sheetData>"
    assert len(wb.plan_rows(book(one))) == 2            # one such tag reads
    two = HEADER + TASK + "</sheetData><extLst>" + tag + tag + "</x></x></extLst><sheetData>"
    assert refused(book(two)) == TOKEN
    tail = book(HEADER + TASK)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(tail)) as source, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                data += b"\n" * (wb.MAX_TOKEN_BYTES + wb.CHUNK_BYTES)
            zf.writestr(name, data)
    assert refused(out.getvalue()) == TOKEN
