"""Spool file names: two session ids longer than the cap that share their
first 128 safe characters get two files; an id at or under the cap keeps
exactly the name it had before; the writer and the readers agree through
one function (``otel.spool_name``)."""

from __future__ import annotations

import hashlib

import pytest

from alr_emit import otel

PREFIX = "s" * otel.SPOOL_ID_MAX       # synthetic ids
LONG_A = PREFIX + "-first"
LONG_B = PREFIX + "-second"


def _doc(session, prompt, cost, seq):
    attrs = [{"key": k, "value": {"stringValue": str(v)}} for k, v in (
        ("event.name", "claude_code.api_request"), ("session.id", session),
        ("prompt.id", prompt), ("cost_usd", cost), ("event.sequence", seq))]
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": attrs}]}]}]}


@pytest.mark.parametrize("session", [
    "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",       # Claude Code's shape
    "20261012_123849_b68d71",                     # Hermes's shape
    "x/y", "a b", "", "b" * otel.SPOOL_ID_MAX,
    "caf" + chr(0xE9), "z" * (otel.SPOOL_ID_MAX - 1) + chr(0x1B),
])
def test_an_id_at_or_under_the_cap_keeps_exactly_its_old_name(session):
    old = "".join(c if c.isalnum() or c in "-_." else "_" for c in session)
    old = old[:otel.SPOOL_ID_MAX] or "unknown"     # the rc7 name, written out
    assert otel.spool_name(session) == old
    assert otel.Spool("d")._path(session).name == old + ".jsonl"


def test_two_long_ids_sharing_the_first_128_characters_get_two_files(tmp_path):
    spool = otel.Spool(tmp_path)
    assert spool._path(LONG_A) != spool._path(LONG_B)
    spool.append(otel.parse_otlp_logs(_doc(LONG_A, "pa", "0.25", 1)))
    spool.append(otel.parse_otlp_logs(_doc(LONG_B, "pb", "0.50", 1)))
    assert set(otel.turn_costs(LONG_A, spool)) == {"pa"}
    assert set(otel.turn_costs(LONG_B, spool)) == {"pb"}
    assert otel.turn_costs(LONG_A, spool)["pa"]["cost_usd"] == pytest.approx(0.25)
    assert len(list(tmp_path.glob("*.jsonl"))) == 2


def test_the_long_name_is_the_cut_prefix_and_a_hash_of_the_whole_id():
    name = otel.spool_name(LONG_A)
    digest = hashlib.sha256(LONG_A.encode("utf-8")).hexdigest()[:otel.SPOOL_HASH_CHARS]
    assert name == f"{PREFIX}-{digest}"
    # longer than any id at or under the cap: the two kinds never share a name
    assert len(name) > otel.SPOOL_ID_MAX
    assert otel.spool_name("x" * 100_000).startswith("x" * otel.SPOOL_ID_MAX + "-")
    assert len(otel.spool_name("x" * 100_000)) == otel.SPOOL_ID_MAX + 1 + otel.SPOOL_HASH_CHARS


def test_an_id_that_is_not_valid_unicode_text_still_has_a_name():
    lone = PREFIX + chr(0xD800)       # a lone surrogate, as a JSON body may carry
    assert otel.spool_name(lone) != otel.spool_name(PREFIX + "_")


def test_the_problem_file_follows_the_same_name(tmp_path):
    spool = otel.Spool(tmp_path, max_bytes=1)
    spool.append(otel.parse_otlp_logs(_doc(LONG_A, "pa", "0.25", 1)))
    assert spool.problem(LONG_A)["problem"] == otel.PROBLEM_SPOOL_FULL
    assert spool.problem(LONG_B) is None
    assert spool._problem_path(LONG_A).name == otel.spool_name(LONG_A) + ".problem.json"
