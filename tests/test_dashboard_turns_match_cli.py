"""The page's Turns is the number of turns ``alr turns`` lists, on a mixed set of sessions."""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import build_site, rec, require_node, run, run_page, write_jsonl

NUMBER_LESS = {"sub", "session", "aux", "-"}


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def stamp(hour):
    return {"finished_at": f"2026-10-01T{hour:02d}:00:00Z", "emitted_at": f"2026-10-01T{hour:02d}:00:01Z"}


def mixed_docs():
    """Three sessions, each shaped as a harness writes it."""
    docs = []
    # A: numbered turns, the session record stating its 3 turns, and a subagent child
    # that has no turn_index (its parent is the session record)
    docs.append(rec(request_id="a-sess", session_id="sa", turns=3, **stamp(8)))
    docs += [rec(request_id=f"a-t{n}", session_id="sa", turn_index=n, turns=1, **stamp(8 + n))
             for n in (1, 2, 3)]
    docs.append(rec(request_id="a-kid", session_id="sa", parent_request_id="a-sess", turns=5, **stamp(13)))
    # B: a legacy session, its session record only
    docs.append(rec(request_id="b-sess", session_id="sb", turns=2, **stamp(14)))
    # C: a Hermes-shaped session: turns 1 and 2, and a child turn of turn 1 that carries
    # its own turn_index in the child's numbering
    docs += [rec(request_id=f"c-t{n}", session_id="sc", turn_index=n, turns=1, **stamp(15 + n))
             for n in (1, 2)]
    docs.append(rec(request_id="c-kid", session_id="sc", turn_index=1, parent_request_id="c-t1",
                    turns=1, **stamp(19)))
    return docs


def cli_turn_count(path, session):
    code, text = run("turns", session, "--json", "--tz", "utc", str(path))
    assert code == 0, text
    labels = [row["label"] for row in json.loads(text)["turns"]]
    return len([label for label in labels if label not in NUMBER_LESS]), labels


def test_the_pages_turns_are_the_turns_alr_turns_lists(tmp_path):
    path = write_jsonl(tmp_path / "records.jsonl", mixed_docs())
    count_a, labels_a = cli_turn_count(path, "sa")
    count_c, labels_c = cli_turn_count(path, "sc")
    # the fixture is what it claims: the CLI numbers 3 and 2 turns, and calls the child turn of C sub
    assert (count_a, count_c) == (3, 2), (labels_a, labels_c)
    assert "sub" in labels_c and "sub" not in labels_a
    site = build_site(tmp_path, mixed_docs(), "site", "--tz", "utc")
    page = run_page(site, None, pivots=[{"down": ["day"]}])
    assert page["error"] is None, page["error"]
    shown = page["pivots"][0]["result"]["total"]["turns"]
    legacy = 2      # session B has no turn records: its own count is all there is
    assert shown == count_a + count_c + legacy == 7


def missing_parent_docs():
    """A Hermes-shaped session D: turns 1 and 2, and a child turn flushed while its parent turn
    (d-t3) is still open, so no record of the parent is in the file. Its request id carries the
    ``:sub:`` segment, by which ``alr turns`` calls it ``sub``."""
    docs = [rec(request_id=f"d-t{n}", session_id="sd", turn_index=n, turns=1, **stamp(8 + n))
            for n in (1, 2)]
    docs.append(rec(request_id="sd:sub:kid:t0001", session_id="sd", turn_index=1,
                    parent_request_id="d-t3", turns=1, **stamp(12)))
    return docs


def test_a_child_turn_whose_parent_is_not_yet_written_is_not_counted(tmp_path):
    path = write_jsonl(tmp_path / "records.jsonl", missing_parent_docs())
    count, labels = cli_turn_count(path, "sd")
    assert (count, labels.count("sub")) == (2, 1), labels
    site = build_site(tmp_path, missing_parent_docs(), "site", "--tz", "utc")
    page = run_page(site, None, pivots=[{"down": ["day"]}])
    assert page["error"] is None, page["error"]
    assert page["pivots"][0]["result"]["total"]["turns"] == count == 2


def test_the_sub_column_is_the_label_alr_turns_gives(tmp_path):
    """One rule: the builder's sub bit is 1 exactly where ``alr turns`` labels the row sub."""
    from dashboard_conformance import dense

    from alr_emit.dashboard import build_data

    docs = mixed_docs() + missing_parent_docs()
    path = write_jsonl(tmp_path / "records.jsonl", docs)
    doc = build_data([path], tz="utc")
    sub_ids = set()
    for session in ("sa", "sb", "sc", "sd"):
        code, text = run("turns", session, "--json", "--tz", "utc", str(path))
        assert code == 0, text
        sub_ids |= {row["alr_id"] for row in json.loads(text)["turns"] if row["label"] == "sub"}
    order = [r["alr_id"] for r in sorted(docs, key=lambda r: (r["finished_at"], r["alr_id"]))]
    assert len(sub_ids) == 2
    assert [order[i] for i, bit in enumerate(dense(doc)["sub"]) if bit == 1] == \
        [a for a in order if a in sub_ids]
