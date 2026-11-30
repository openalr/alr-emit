"""Helpers shared by the journal tests: records, maps, and running the command."""

from __future__ import annotations

import csv
import io
import json
import uuid
from pathlib import Path

from alr_emit.config import load_toml
from alr_emit.record import build_record
from alr_emit.viewer import cli

MAP_TEXT = """\
version = "v1"
default_account = "6100 AI Compute"
offset_account = "2100 Accrued AI Spend"
ambiguous_account = "6199 AI Spend Ambiguous"
rounding_account = "6190 Rounding"

[acme]
key = "project"
value = "ACME-1"
account = "6110 Acme"

[eng]
key = "cost_center"
value = "engineering"
account = "6120 Engineering"

[vendor]
key = "provider"
value = "anthropic"
account = "6130 Anthropic"
"""


def rec(**kw):
    """A valid record with journal-test defaults (metered, one USD figure)."""
    late = {k: kw.pop(k) for k in ("turn_index", "parent_request_id", "parent_inclusion")
            if k in kw}
    defaults = {
        "request_id": kw.pop("request_id", str(uuid.uuid4())),
        "agent_id": "agent-1",
        "outcome": "ok",
        "finished_at": "2026-10-05T12:00:00Z",
        "emitted_at": "2026-10-05T12:00:01Z",
        "cost_usd": 1.0,
        "pricing_source": "harness_reported",
        "cost_basis": "metered",
        "harness": "test-cli",
        "model": "model-a",
    }
    defaults.update(kw)
    record = build_record(**defaults)
    record.update(late)
    return record


def write_jsonl(path: Path, docs) -> Path:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for doc in docs:
            fh.write(json.dumps(doc) + "\n")
    return path


def write_map(tmp_path, text=MAP_TEXT, name="map.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def map_from_text(tmp_path, text=MAP_TEXT, name="map.toml"):
    """A parsed GL map, read the way the command reads it (no tomllib needed)."""
    from alr_emit.viewer.glmap import parse_map

    return parse_map(load_toml(write_map(tmp_path, text, name)))


def run(*argv):
    """Run ``alr`` in-process; return (rc, stdout text)."""
    out = io.StringIO()
    rc = cli.main(list(argv), out)
    return rc, out.getvalue()


def run_journal(tmp_path, docs, *extra, period="2026-10-01..2026-10-31", map_text=MAP_TEXT,
                name="journal.csv"):
    """Write docs and a map under tmp_path, export, return (rc, report, rows, out path)."""
    records = write_jsonl(tmp_path / "records.jsonl", docs)
    mapping = write_map(tmp_path, map_text)
    target = tmp_path / name
    rc, report = run("journal", "--period", period, "--map", str(mapping),
                     "--out", str(target), *extra, str(records))
    rows = read_rows(target) if target.exists() else None
    return rc, report, rows, target


def read_rows(path: Path):
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))
