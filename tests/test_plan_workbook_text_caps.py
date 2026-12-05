"""The workbook reader caps the text it hands back: one cell's text at
``MAX_CELL_CHARS`` and the Plan tab's whole text at ``MAX_TEXT_TOTAL_BYTES``, a shared
string counted in full at every cell that names it. The third review's probe (one 1 MiB
shared string named by every row's baseline_note: a 4.5 KB workbook that wrote 105 MB)
is refused, writes nothing and peaks small, measured in a fresh process."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlunsplit

import pytest
from capture_support import CURRENT_NOTES, doc_path, release_notes

from alr_emit import plan_workbook as wb

OOXML = "schemas.openxmlformats.org"
MAIN = urlunsplit(("http", OOXML, "/spreadsheetml/2006/main", "", ""))
REL = urlunsplit(("http", OOXML, "/officeDocument/2006/relationships", "", ""))
PKG = urlunsplit(("http", OOXML, "/package/2006/relationships", "", ""))
COLUMNS = ("task", "budget_usd", "baseline_method", "baseline_note")
A, D = "A", "D"   # column letters (a cell reference is built from them)


def istr(ref: str, text: str) -> str:
    return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


def row(number: int, cells: list) -> str:
    out = []
    for i, value in enumerate(cells):
        ref = f"{wb.column_letter(i)}{number}"
        if isinstance(value, int):
            out.append(f'<c r="{ref}" t="s"><v>{value}</v></c>')
        elif value:
            out.append(istr(ref, value))
    return f'<row r="{number}">' + "".join(out) + "</row>"


def book(rows: str, shared: list[str] | None = None) -> bytes:
    rels = (f'<Relationships xmlns="{PKG}">'
            '<Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="x/sharedStrings" Target="sharedStrings.xml"/>'
            "</Relationships>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
                    '<sheet name="Plan" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{MAIN}"><sheetData>'
                    + row(1, list(COLUMNS)) + rows + "</sheetData></worksheet>")
        if shared is not None:
            zf.writestr("xl/sharedStrings.xml", f'<sst xmlns="{MAIN}">'
                        + "".join(f"<si><t>{t}</t></si>" for t in shared) + "</sst>")
    return out.getvalue()


def refused(raw: bytes) -> str:
    with pytest.raises(wb.WorkbookError) as caught:
        wb.plan_rows(raw)
    return str(caught.value)


def test_the_caps_are_the_named_constants():
    assert wb.MAX_CELL_CHARS == 4096
    assert wb.MAX_TEXT_TOTAL_BYTES == 2000000


@pytest.mark.parametrize("cell", ["inline", "value", "runs"])
def test_one_cell_past_the_cap_is_refused_naming_it(cell):
    over = "y" * (wb.MAX_CELL_CHARS + 1)
    xml = {"inline": istr(f"{D}2", over),
           "value": f'<c r="{D}2" t="str"><v>{over}</v></c>',
           "runs": f'<c r="{D}2" t="inlineStr"><is><r><t>' + over[:3000] + "</t></r><r><t>"
                   + over[3000:] + "</t></r></is></c>"}[cell]
    raw = book('<row r="2">' + istr(f"{A}2", "P-1:a") + xml + "</row>")
    assert refused(raw) == (f"Plan tab cell {D}2 holds text longer than {wb.MAX_CELL_CHARS} "
                            "characters; it is not read")


def test_a_cell_at_the_cap_is_read():
    exact = "y" * wb.MAX_CELL_CHARS
    rows = wb.plan_rows(book(row(2, ["P-1:a", "5", "estimate", exact])))
    assert rows[1][1][3] == exact
    rows = wb.plan_rows(book(row(2, ["P-1:a", "5", "estimate", 0]), [exact]))
    assert rows[1][1][3] == exact


def test_a_long_shared_string_is_refused_only_where_a_cell_names_it():
    long = "y" * (wb.MAX_CELL_CHARS + 1)
    # held but named by no Plan cell (another tab may hold a long text): read
    rows = wb.plan_rows(book(row(2, ["P-1:a", "5", "estimate", 1]), [long, "note"]))
    assert rows[1][1][3] == "note"
    raw = book(row(2, ["P-1:a", "5", "estimate", 0]), [long])
    assert refused(raw) == (f"Plan tab cell {D}2 holds text longer than {wb.MAX_CELL_CHARS} "
                            "characters; it is not read")


def test_the_total_counts_a_shared_string_at_every_reference():
    text = "y" * wb.MAX_CELL_CHARS
    header = sum(len(c) for c in COLUMNS)
    per_row = len("P-1:t") + 1 + len(text)
    fits = (wb.MAX_TEXT_TOTAL_BYTES - header) // (per_row + 4)
    rows = "".join(row(n, [f"P-1:t{n % 10}", "5", "", 0]) for n in range(2, fits))
    assert len(wb.plan_rows(book(rows, [text]))) == fits - 1
    rows = "".join(row(n, [f"P-1:t{n % 10}", "5", "", 0]) for n in range(2, fits + 600))
    assert refused(book(rows, [text])) == (
        f"the Plan tab holds more than {wb.MAX_TEXT_TOTAL_BYTES} bytes of text as the plan "
        "record would hold it (a shared string counted at every cell that names it); it is "
        "not read")


# ------------------------------------------------------------------ in a fresh process

CHILD = r"""
import contextlib, io, json, sys
from alr_emit.viewer import cli
err = io.StringIO()
with contextlib.redirect_stderr(err):
    code = cli.main(sys.argv[1:], out=io.StringIO())
print(json.dumps({"code": code, "err": err.getvalue()[-400:]}))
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


def child_plan_new(tmp_path, path):
    """``alr plan new --from path`` in a fresh process: (its result, the sink)."""
    pytest.importorskip("resource")
    sink = tmp_path / f"{path.stem}.jsonl"
    env = {k: v for k, v in os.environ.items() if not k.startswith("ALR_")}
    env.update(ALR_EMIT_HOME=str(tmp_path / "emit"), HOME=str(tmp_path / "home"),
               ALR_EMIT_SINK=str(sink), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_STATE_HOME=str(tmp_path / "state"), PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run([sys.executable, "-c", LAUNCH, sys.executable, "-c", CHILD,
                           "plan", "new", "--project", "P-1",
                           "--basis", "metered", "--from", str(path), "--by", "o",
                           "--file", str(sink)], capture_output=True, text=True, env=env,
                          cwd=str(tmp_path), timeout=300)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1]), sink


# The amplification probe's peak over a clean run's (it measured 69 MB and 329 MB peaks).
AMPLIFIED_BOUND = 16 * 1024 * 1024


@pytest.mark.parametrize("n", [10, 100])
def test_the_amplification_probe_is_refused_writes_nothing_and_peaks_small(tmp_path, n):
    good = tmp_path / "good.xlsx"
    good.write_bytes(book(row(2, ["P-1:a", "5", "estimate", "n"])))
    clean, clean_sink = child_plan_new(tmp_path, good)
    assert clean["code"] == 0 and clean_sink.exists(), clean
    probe = tmp_path / "amp.xlsx"
    rows = "".join(row(r, [f"P-1:t{r}", "1", "estimate", 0]) for r in range(2, n + 2))
    probe.write_bytes(book(rows, ["a" * (1024 * 1024)]))
    assert probe.stat().st_size < 8192
    got, sink = child_plan_new(tmp_path, probe)
    assert got["code"] == 2 and not sink.exists(), got
    assert (f"Plan tab cell {D}2 holds text longer than {wb.MAX_CELL_CHARS} characters"
            in got["err"]), got
    assert got["peak"] - clean["peak"] < AMPLIFIED_BOUND, (got["peak"], clean["peak"])


# ------------------------------------------------------------------ shared strings in memory

def test_the_shared_strings_kept_are_budgeted_in_bytes_of_memory():
    assert wb.MAX_SHARED_BYTES == 16 * 1024 * 1024
    astral = "a" * 4095 + "\U0001F600"           # 4 bytes a character once kept
    count = wb.MAX_SHARED_BYTES // (4 * 4096) + 2
    assert refused(book(row(2, ["P-1:a", "5", "estimate", 0]), [astral] * count)) == (
        f"the workbook's shared strings take more than {wb.MAX_SHARED_BYTES} bytes of "
        "memory once read; it is not read")
    # the same count of ASCII strings takes a quarter of it: read
    rows = wb.plan_rows(book(row(2, ["P-1:a", "5", "estimate", 0]), ["a" * 4096] * count))
    assert rows[1][1][3] == "a" * 4096


def test_astral_widened_shared_strings_peak_small_in_a_fresh_process(tmp_path):
    # the fourth review's sst-astral probe: 32 MiB of 4095 ASCII + 1 astral (160 MB before)
    good = tmp_path / "good.xlsx"
    good.write_bytes(book(row(2, ["P-1:a", "5", "estimate", "n"])))
    clean, _ = child_plan_new(tmp_path, good)
    one = "a" * 4095 + "\U0001F600"
    probe = tmp_path / "astral.xlsx"
    probe.write_bytes(book(row(2, ["P-1:a", "5", "estimate", "n"]),
                           [one] * ((wb.MAX_PART_BYTES - 4096) // 4120)))
    got, sink = child_plan_new(tmp_path, probe)
    assert got["code"] == 2 and not sink.exists(), got
    assert "shared strings take more than" in got["err"], got
    assert got["peak"] - clean["peak"] < 3 * AMPLIFIED_BOUND, (got["peak"], clean["peak"])


def test_the_total_is_counted_in_the_bytes_the_record_holds():
    # one 1000-character astral string named by every row: 12 record bytes a character
    # (the fourth review's probe wrote a 23.7 MB record line from a 35 KB workbook)
    text = "\U0001F600" * 1000
    per_row = 12 * 1000
    fits = wb.MAX_TEXT_TOTAL_BYTES // (per_row + 16) - 1
    rows = "".join(row(n, [f"P-1:t{n % 10}", "5", "", 0]) for n in range(2, fits))
    assert len(wb.plan_rows(book(rows, [text]))) == fits - 1
    rows = "".join(row(n, [f"P-1:t{n % 10}", "5", "", 0]) for n in range(2, fits + 20))
    assert refused(book(rows, [text])) == (
        f"the Plan tab holds more than {wb.MAX_TEXT_TOTAL_BYTES} bytes of text as the plan "
        "record would hold it (a shared string counted at every cell that names it); it is "
        "not read")


def test_the_json_a_record_writes_for_one_task_besides_its_text_is_the_named_constant():
    # MAX_TEXT_TOTAL_BYTES counts a task's text, never its keys: the docs state the record
    # line's bound as that text plus RECORD_TASK_KEY_BYTES a task (the fifth review's
    # probe of every column filled wrote 5.9 MB, past the 3.7 MB then stated)
    from alr_emit import plans

    old = {"task": "P-1:old", "budget_usd": "1"}
    first = plans.build_plan({"tasks": [old]}, project="P-1", cost_basis="metered",
                             plan_version=1, issued_at="2026-01-01T00:00:00Z", issued_by="o")
    task = {"task": "P-1:a", "budget_usd": "1", "planned_start": "2026-01-01",
            "planned_finish": "2026-01-02", "baseline_method": "estimate",
            "baseline_note": "n", "change": "re_estimate", "client": "c",
            "cost_center": "cc", "work_type": "w",
            "human_baseline": [{"role": "r", "hours": "1", "rate_usd": "1"}]}
    doc = plans.build_plan({"tasks": [task],
                            "dropped_tasks": [{"task": "P-1:old", "change": "scope"}]},
                           project="P-1", cost_basis="metered", plan_version=2,
                           issued_at="2026-01-01T00:00:00Z", issued_by="o", reason="r",
                           previous=first)
    written = doc["tasks"][0]
    assert set(written) == set(plans.TASK_KEYS)          # every member, so the most keys

    def text(value) -> int:
        if isinstance(value, dict):
            return sum(text(v) for v in value.values())
        if isinstance(value, list):
            return sum(text(v) for v in value)
        out = plans.dumps(value)
        return len(out) - 2 if out.startswith('"') else len(out)

    # its JSON, less its text, plus the comma between tasks
    assert len(plans.dumps(written)) - text(written) + 1 == wb.RECORD_TASK_KEY_BYTES
    assert wb.MAX_TEXT_TOTAL_BYTES + (wb.MAX_ROWS - 1) * wb.RECORD_TASK_KEY_BYTES == 6259787
    # and the docs state that bound from these constants
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("MANUAL.md", CURRENT_NOTES):
        with open(doc_path(name, Path(root)), encoding="utf-8") as fh:
            words = " ".join(fh.read().split())
        assert f"{wb.RECORD_TASK_KEY_BYTES} bytes of JSON keys" in words, name
        assert "6,259,787 bytes at 19999 tasks" in words, name
    assert "``RECORD_TASK_KEY_BYTES``" in wb.__doc__


def test_a_kept_string_is_counted_by_a_fixed_rule_the_same_on_every_python():
    # never sys.getsizeof, which differs between versions (49 or 41 bytes for "")
    assert wb.STRING_OVERHEAD_BYTES == 64 and wb.NONE_BYTES == 16
    assert wb._kept_bytes(None) == 16
    assert wb._kept_bytes("") == 64
    assert wb._kept_bytes("abc") == 67
    assert wb._kept_bytes("ab\u00e9") == 67
    assert wb._kept_bytes("ab\u4e00") == 70
    assert wb._kept_bytes("ab\U0001F600") == 76
    assert wb._kept_bytes("a" * 4095 + "\U0001F600") == 64 + 4 * 4096


def test_the_reader_counts_kept_strings_by_that_rule_at_the_cap():
    text = "a" * wb.MAX_CELL_CHARS
    fit = wb.MAX_SHARED_BYTES // wb._kept_bytes(text)
    first = row(2, ["P-1:a", "5", "estimate", 0])
    assert len(wb.plan_rows(book(first, [text] * fit))) == 2
    assert refused(book(first, [text] * (fit + 1))) == (
        f"the workbook's shared strings take more than {wb.MAX_SHARED_BYTES} bytes of "
        "memory once read; it is not read")
    # one more is still under the cap by sys.getsizeof on every version alr runs on, so
    # only the fixed rule refuses it
    assert (fit + 1) * sys.getsizeof(text) <= wb.MAX_SHARED_BYTES


def test_the_three_documents_state_the_same_measured_worst_case():
    # The fifth review found the stated worst case (79 MB, a 3.7 MB record line) false:
    # the README, RELEASE and the reader's docstring now state the figures re-measured
    # with the instruction targets counted, and all three the same ones.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    texts = {"docstring": wb.__doc__}
    for name in ("MANUAL.md", CURRENT_NOTES):
        with open(doc_path(name, Path(root)), encoding="utf-8") as fh:
            texts[name] = fh.read()
    for name, text in texts.items():
        words = " ".join(text.split())
        # the last review: the larger figures its probes reached, and the zip
        # central directory held whole for the whole read
        for figure in ("158.0 MB", "156.3 MB", "133.0 MB", "131.3 MB", "132.6 MB", "131.2 MB",
                       "13.41 s", "central directory", "about 90 MB", "6,180,485", "6,259,787", "34 MB"):
            assert figure in words, (name, figure)
        # one neutral wording in all three: no review label, nothing time-relative, and the
        # combination probe defined in a clause
        assert "measured before release with the largest hostile workbooks we could build" in words, name
        assert "a workbook that hits every cap at once at 133.0 MB" in words, name
        assert "last review" not in words, name
        assert "review R" not in words, name
        assert "the combination probe" not in words, name
        # the figures that review superseded: the worst accepted 91/94 MB, the largest accepted peak
        # 96 MB, the slowest 13.2 s and the worst refused 63 MB
        for old in ("91 MB", "94 MB", "13.2 s", "63 MB", "83 MB", "of any run is 96 MB"):
            assert old not in words, (name, old)
        # the sixth review: 109 MB was not the largest 3.10 run (122.5 MB); every figure
        # was re-measured once bzip2 and LZMA parts were refused
        for stale in ("79 MB", "3.7 MB record line", "55 MB", "111 MB", "123 MB", "109 MB",
                      "53 MB", "196 KB"):
            assert stale not in words, (name, stale)


def test_the_release_notes_say_which_python_each_bracketed_figure_is_for():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(release_notes(root=Path(root)), encoding="utf-8") as fh:
        words = " ".join(fh.read().split())
    assert "Python 3.14, then 3.11 and 3.10 in brackets where measured" in words
    for figure in ("34 MB [34 MB, 31 MB]", "28 MB [29 MB, 25 MB]", "29 MB [29 MB, 26 MB]"):
        assert figure in words, figure
