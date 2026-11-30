"""Re-exporting a period over the same records gives the same bytes and the same reference."""

from __future__ import annotations

import hashlib
import json
import re

from journal_support import (
    MAP_TEXT,
    rec,
    run,
    run_journal,
    write_jsonl,
    write_map,
)

from alr_emit.amendments import build_cost_correction, build_tag

REF_RE = re.compile(r"^ALR-20261001-20261031-[0-9a-f]{12}$")


def docs():
    return [rec(request_id="a", alr_id="a1", cost_usd=1.25, tags=["project:ACME-1"]),
            rec(request_id="b", alr_id="b1", cost_usd=0.0333333, provider="anthropic",
                cost_is_partial=True),
            rec(request_id="c", alr_id="c1", cost_usd=9.0, cost_basis="api-equivalent"),
            rec(request_id="d", alr_id="d1", cost_usd=0.5, finished_at="2026-10-20T10:00:00Z")]


def ref_of(tmp_path, documents, name, **kw):
    sub = tmp_path / name
    sub.mkdir()
    rc, _, rows, target = run_journal(sub, documents, **kw)
    assert rc == 0
    return rows[0]["entry_ref"], target.read_bytes()


def test_a_re_export_is_byte_identical(tmp_path):
    first = ref_of(tmp_path, docs(), "one")
    second = ref_of(tmp_path, docs(), "two")
    assert first == second
    assert REF_RE.match(first[0])


def test_file_order_and_splitting_the_records_over_files_change_nothing(tmp_path):
    base = ref_of(tmp_path, docs(), "one")
    shuffled = ref_of(tmp_path, list(reversed(docs())), "two")
    assert shuffled == base
    sub = tmp_path / "three"
    sub.mkdir()
    a = write_jsonl(sub / "a.jsonl", docs()[:2])
    b = write_jsonl(sub / "b.jsonl", docs()[2:])
    m = write_map(sub)
    out = sub / "j.csv"
    rc, _ = run("journal", "--period", "2026-10-01..2026-10-31", "--map", str(m), "--out", str(out),
                str(b), str(a))
    assert rc == 0 and out.read_bytes() == base[1]


def test_the_reference_follows_the_documented_hash(tmp_path):
    ref, _ = ref_of(tmp_path, docs(), "one")
    def fp(alr_id, day, bookings, partial, tags, provider):
        return json.dumps([alr_id, day, bookings, partial, sorted(tags), provider],
                          separators=(",", ":"), ensure_ascii=True)
    prints = sorted([
        fp("a1", "2026-10-05", [["metered", "1.25", None]], False, ["project:ACME-1"], ""),
        fp("b1", "2026-10-05", [["metered", "0.0333333", None]], True, [], "anthropic"),
        fp("c1", "2026-10-05", [["api-equivalent", "9", None]], False, [], ""),
        fp("d1", "2026-10-20", [["metered", "0.5", None]], False, [], ""),
    ])
    set_hash = hashlib.sha256("\n".join(prints).encode("utf-8")).hexdigest()
    ref_hash = hashlib.sha256(f"2026-10-01|2026-10-31|v1|{set_hash}".encode()).hexdigest()
    assert ref == f"ALR-20261001-20261031-{ref_hash[:12]}"


def test_a_changed_record_period_or_map_version_changes_the_reference(tmp_path):
    base, _ = ref_of(tmp_path, docs(), "base")
    changed_cost = docs()
    changed_cost[0] = rec(request_id="a", alr_id="a1", cost_usd=1.26, tags=["project:ACME-1"])
    assert ref_of(tmp_path, changed_cost, "cost")[0] != base
    assert ref_of(tmp_path, docs() + [rec(request_id="e", cost_usd=1.0)], "added")[0] != base
    assert ref_of(tmp_path, docs() + [build_tag(request_id="d", tag="client:x", tagged_by="t",
                                                tagged_at="2026-10-21T00:00:00Z")], "tagged")[0] != base
    assert ref_of(tmp_path, docs(), "ver", map_text=MAP_TEXT.replace('"v1"', '"v2"'))[0] != base
    other_period = ref_of(tmp_path, docs(), "period", period="2026-10-01..2026-10-30")[0]
    assert other_period != base and other_period.startswith("ALR-20261001-20261030-")


def test_a_correction_changes_the_reference_so_it_cannot_pass_for_the_original(tmp_path):
    base, _ = ref_of(tmp_path, docs(), "base")
    fixed = docs() + [build_cost_correction(request_id="a", alr_id="a1", cost_usd=2.0, reason="invoice",
                                            occurred_at="2026-11-02T00:00:00Z")]
    assert ref_of(tmp_path, fixed, "fixed")[0] != base


def test_what_is_not_in_the_period_or_not_current_or_synthetic_changes_nothing(tmp_path):
    base = ref_of(tmp_path, docs(), "base")
    noise = docs() + [
        rec(request_id="old", alr_id="o1", cost_usd=5.0, finished_at="2026-09-01T00:00:00Z"),
        rec(request_id="syn", alr_id="s1", cost_usd=5.0, synthetic=True),
        rec(request_id="a", alr_id="a0", cost_usd=7.0, emitted_at="2026-10-04T00:00:00Z"),
    ]
    noise[0] = rec(request_id="a", alr_id="a1", cost_usd=1.25, tags=["project:ACME-1"],
                   supersedes="a0")
    assert ref_of(tmp_path, noise, "noise") == base


def test_the_file_does_not_depend_on_the_clock_the_zone_database_or_the_path(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    first = ref_of(tmp_path, docs(), "one")
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    assert ref_of(tmp_path, docs(), "two") == first
