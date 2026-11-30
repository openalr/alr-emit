"""A record with two or more ``work_type:`` values is non-conforming.

``alr check`` reports such records (their count and the first five ids; ``--json``
lists them all), and ``alr summary --by work_type`` and the dashboard book each one in
the ``(ambiguous)`` row, never under either type, so the rows still add up to the total.
"""

from __future__ import annotations

import io
import json

from alr_emit.dashboard import build_data
from alr_emit.dashboard.builder import AMBIGUOUS, RESERVED_PREFIX
from alr_emit.record import build_record
from alr_emit.viewer import cli


def _record(i, tags):
    """A record whose tags are exactly ``tags``, as a record file written elsewhere may hold
    them (alr's own builder keeps one value per reserved key, so they are set after it)."""
    rec = build_record(request_id=f"wt-{i}", agent_id="agent-1", outcome="ok",
                       finished_at=f"2026-10-01T12:00:{i:02d}Z", emitted_at="2026-10-01T13:00:00Z",
                       cost_usd=1.0, pricing_source="harness_reported", harness="test-cli",
                       model="model-a", tokens={"input": 10, "output": 2})
    rec["tags"] = list(tags)
    return rec


def _write(tmp_path, records):
    path = tmp_path / "records.jsonl"
    path.write_bytes(("".join(json.dumps(r) + "\n" for r in records)).encode("utf-8"))
    return path


def _run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def _corpus(tmp_path, ambiguous=1):
    records = [_record(i, ["work_type:build", "work_type:review"]) for i in range(ambiguous)]
    records += [_record(50, ["work_type:build"]), _record(51, ["project:p1"])]
    return records, _write(tmp_path, records)


def test_check_reports_the_count_and_the_first_ids(tmp_path):
    records, path = _corpus(tmp_path, ambiguous=7)
    code, text = _run("check", path)
    ids = [r["alr_id"] for r in records[:7]]
    line = next(x for x in text.splitlines() if "work_type: values" in x)
    assert line.startswith("warning: 7 records hold two or more work_type: values "
                           "(non-conforming; shown in the (ambiguous) row, never under either type): ")
    shown = sorted(ids)[:5]
    assert all(a in line for a in shown) and line.endswith(", ...")
    assert not any(a in line for a in sorted(ids)[5:])
    code, out = _run("check", path, "--json")
    assert json.loads(out)["nonconforming_work_type"] == sorted(ids)


def test_one_record_is_named_in_the_singular_and_none_says_nothing(tmp_path):
    records, path = _corpus(tmp_path)
    _, text = _run("check", path)
    line = next(x for x in text.splitlines() if "work_type: values" in x)
    assert line.startswith("warning: 1 record holds two or more work_type: values")
    assert line.endswith(records[0]["alr_id"])
    clean = _write(tmp_path, [_record(60, ["work_type:build"])])
    _, text = _run("check", clean)
    assert "work_type: values" not in text
    _, out = _run("check", clean, "--json")
    assert json.loads(out)["nonconforming_work_type"] == []


def test_another_reserved_key_with_two_values_is_not_counted_as_work_type(tmp_path):
    path = _write(tmp_path, [_record(70, ["project:a", "project:b", "work_type:build"])])
    _, out = _run("check", path, "--json")
    assert json.loads(out)["nonconforming_work_type"] == []


def test_summary_books_it_in_the_ambiguous_row_only(tmp_path):
    _records, path = _corpus(tmp_path)
    _, out = _run("summary", "--by", "work_type", "--json", path)
    doc = json.loads(out)
    rows = {r["key"]: r["records"] for r in doc["rows"]}
    assert rows == {"build": 1, "(ambiguous)": 1, "(none)": 1}
    assert "review" not in rows
    assert sum(rows.values()) == doc["total"]["records"] == 3


def test_the_dashboard_books_it_in_the_ambiguous_row_only(tmp_path):
    _records, path = _corpus(tmp_path)
    doc = build_data([path])
    column = doc["columns"].get(RESERVED_PREFIX + "work_type")
    if column is None:                                   # stored sparse
        spec = doc["sparse"][RESERVED_PREFIX + "work_type"]
        column = [spec["default"]] * doc["rows"]
        for at, value in zip(spec["at"], spec["values"]):
            column[at] = value
    assert column.count(AMBIGUOUS) == 1
    assert doc["health"]["counts"]["rows_ambiguous_work_type"] == 1
    assert doc["reserved_dicts"]["work_type"] == ["build"]
