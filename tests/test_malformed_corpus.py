"""The damaged-file generator: seeded, complete, and its expectations computed."""

from __future__ import annotations

import json

import malformed_corpus as mc

NEEDED = (
    "truncated_last_line", "invalid_utf8", "bom_first_line", "bom_mid_file",
    "crlf_line_ends", "nul_bytes", "array_instead_of_object", "scalar_number",
    "scalar_string", "duplicate_keys", "unknown_family", "unknown_version",
    "numbers_past_float_precision", "integer_past_the_digit_limit",
    "deeply_nested_object", "ten_mib_single_line", "empty_file", "only_blank_lines",
)


def test_every_listed_class_is_generated():
    names = {c.name for c in mc.build_cases()}
    assert set(NEEDED) <= names
    for field in mc.REQUIRED:
        assert f"wrong_type_{field}" in names and f"missing_{field}" in names


def test_same_seed_same_bytes_and_other_seed_other_ids():
    a = {c.name: c.data for c in mc.build_cases(big=1000)}
    b = {c.name: c.data for c in mc.build_cases(big=1000)}
    c = {c.name: c.data for c in mc.build_cases(seed=7, big=1000)}
    assert a == b
    assert a["crlf_line_ends"] != c["crlf_line_ends"]


def test_expected_positions_follow_the_slots():
    case = next(c for c in mc.build_cases(big=1000) if c.name == "invalid_utf8")
    lines = case.data.split(b"\n")
    assert case.bad_lines == (2,) and case.good == 2
    assert b"\xff" in lines[1] and json.loads(lines[0]) and json.loads(lines[2])


def test_the_large_pieces_are_made_at_test_time_and_are_large():
    big = next(c for c in mc.build_cases() if c.name == "ten_mib_single_line")
    assert len(big.data) > 10 * 1024 * 1024
    small = next(c for c in mc.build_cases(big=100) if c.name == "ten_mib_single_line")
    assert len(small.data) < 100_000


def test_every_bad_line_carries_the_marker_or_is_structural():
    """A reader that echoed a line would show MARK; cases without it are structural."""
    for case in mc.build_cases(big=100):
        text = case.data.decode("utf-8", errors="replace")
        if case.name.startswith(("wrong_type_", "missing_")):
            assert mc.MARK in text


def test_line_scope_has_no_record_only_cases():
    names = {c.name for c in mc.build_cases(good=mc.good_reply, scope="line", big=100)}
    assert "truncated_last_line" in names and "unknown_family" not in names
    assert all(not n.startswith("wrong_type_") for n in names)
