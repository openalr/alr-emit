import json
from pathlib import Path

import pytest
from alr_harness_test import results as rs

GOLDEN = Path(__file__).parent / "golden" / "results_table.md"
IDS = ["tag-command-replies", "control-command", "turns-command", "resend-safety"]


def run(machine, harness, version, statuses, notes=""):
    scenarios = [{"id": i, "title": "t", "status": s[0], "reason": s[1]} for i, s in zip(IDS, statuses)]
    return rs.build_result({"machine": machine, "harness": harness, "version": version}, scenarios, notes)


RUNS = [
    run("linux-host", "claude-code", "9.9.9",
        [("pass", ""), ("pass", ""), ("pass", ""), ("pass", "")]),
    run("linux-host", "grok", "1.2.3",
        [("fail", "step 4: replies: expected 3, found 2"), ("pass", ""),
         ("fail", "step 9: changes[0].x | y: expected 1,\nfound 2"), ("not_run", "not written yet")],
        "modal per command"),
    run("windows-host", "hermes", "0.0.1",
        [("not_run", ""), ("not_run", ""), ("not_run", ""), ("not_run", "")]),
]


def test_the_table_matches_the_golden_file():
    assert rs.render_table(RUNS) == GOLDEN.read_text(encoding="utf-8")


def test_a_cell_is_pass_the_reason_or_na():
    table = rs.render_table(RUNS).splitlines()
    assert table[0].startswith("| Machine | Harness (version) | tag-command-replies |")
    assert table[2].split(" | ")[2:6] == ["pass"] * 4
    assert "step 4: replies: expected 3, found 2" in table[3]
    assert " n/a |" in table[3] and "x \\| y" in table[3]  # a pipe cannot break the table
    assert table[4].count("n/a") == 4


def test_results_round_trip_through_json_files(tmp_path):
    paths = []
    for i, r in enumerate(RUNS):
        p = tmp_path / f"r{i}.json"
        rs.write_result(p, r)
        paths.append(p)
    assert rs.render_table(rs.load_results(paths)) == GOLDEN.read_text(encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema": "other"}), encoding="utf-8")
    with pytest.raises(ValueError, match="not a harness-test result"):
        rs.load_results([bad])


def test_a_header_needs_machine_harness_and_version():
    with pytest.raises(ValueError, match="lacks version"):
        rs.build_result({"machine": "m", "harness": "grok"}, [])


def test_a_long_reason_is_cut_and_a_fail_without_a_reason_says_fail():
    long = run("m", "grok", "1", [("fail", "x" * 200), ("fail", ""), ("pass", ""), ("pass", "")])
    row = rs.render_table([long]).splitlines()[2]
    assert "…" in row and "x" * 200 not in row and "| fail |" in row
