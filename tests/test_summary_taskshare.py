"""``alr summary --by project|task|client|cost_center`` splits a session by its turns' shares.

A ``cost_in_parent`` turn's ``cost_share_usd`` is booked under the turn's own value of the
key; the session record books its effective cost minus its turns' shares under its own value,
``(none)`` when it has none (SPEC 2.2, 2.3). It is the arithmetic ``--by tag`` already uses.
Totals never change. All data is synthetic (``taskshare_support``); nothing is spawned.
"""

from __future__ import annotations

import pytest

from alr_emit.viewer.summary import RESERVED_DIMENSIONS

from taskshare_support import (
    FIXTURES,
    TOTALS,
    ambiguous_turn,
    metered,
    older_emitters,
    over_share,
    partial_share,
    remainder_none,
    rows,
    summary_json,
    summary_text,
    two_bases,
    two_tasks,
    write,
)


def _summary(tmp_path, docs, by="task"):
    return summary_json([write(tmp_path / "r.jsonl", docs)], by)


def test_a_one_session_two_tasks_each_task_gets_its_turns_shares(tmp_path):
    got = rows(_summary(tmp_path, two_tasks()))
    assert metered(got["design"]) == pytest.approx(6.0)      # turn 1's share
    assert metered(got["build"]) == pytest.approx(3.0 + 1.0)  # turn 2's share + the remainder
    assert got["design"]["share_records"] == 1 and got["build"]["share_records"] == 1
    assert got["build"]["remainder"] == {"metered": {"cost_usd": 1.0, "negative": False}}
    assert "remainder" not in got["design"]


def test_a_the_text_names_the_split_and_the_remainder(tmp_path):
    text = summary_text([write(tmp_path / "r.jsonl", two_tasks())], "task")
    assert "Split by turn shares" in text
    assert "build: $1.00 metered remains on the session after its turns' shares." in text
    assert "By record, before shares" not in text


def test_b_shares_above_the_session_cost_leave_a_flagged_negative_remainder(tmp_path):
    got = rows(_summary(tmp_path, over_share()))
    assert metered(got["design"]) == pytest.approx(4.0)
    assert metered(got["review"]) == pytest.approx(3.0)
    assert metered(got["build"]) == pytest.approx(-2.0)       # never clamped to zero
    assert got["build"]["remainder"] == {"metered": {"cost_usd": -2.0, "negative": True}}
    text = summary_text([tmp_path / "r.jsonl"], "task")
    assert ("build: $-2.00 metered remains on the session after its turns' shares "
            "(shares exceed the session's cost).") in text


def test_c_a_remainder_with_no_session_value_goes_to_none(tmp_path):
    got = rows(_summary(tmp_path, remainder_none()))
    assert metered(got["design"]) == pytest.approx(5.0)
    assert metered(got["(none)"]) == pytest.approx(3.0)
    assert got["(none)"]["remainder"]["metered"]["cost_usd"] == pytest.approx(3.0)


def test_d_a_turn_with_two_values_goes_to_ambiguous(tmp_path):
    got = rows(_summary(tmp_path, ambiguous_turn()))
    assert metered(got["(ambiguous)"]) == pytest.approx(1.0)
    assert metered(got["build"]) == pytest.approx(3.0)
    assert "design" not in got and "review" not in got


def test_e_older_emitters_sessions_are_booked_whole(tmp_path):
    got = rows(_summary(tmp_path, older_emitters()))
    assert metered(got["build"]) == pytest.approx(9.0)        # 7.00 (no turns) + 2.00 (no share)
    assert got["design"]["records"] == 1 and got["design"]["reported"] == {}
    for row in got.values():
        assert "share_records" not in row and "remainder" not in row, row["key"]


@pytest.mark.parametrize("name", sorted(FIXTURES))
@pytest.mark.parametrize("by", RESERVED_DIMENSIONS)
def test_f_totals_are_unchanged_and_the_rows_add_up_to_them(tmp_path, name, by):
    doc = _summary(tmp_path, FIXTURES[name](by), by)
    total = {b: f["cost_usd"] for b, f in doc["total"]["reported"].items()}
    assert total == pytest.approx(TOTALS[name])
    assert doc["total"] == summary_json([tmp_path / "r.jsonl"], "day")["total"]
    for basis, want in TOTALS[name].items():
        got = sum(r["reported"][basis]["cost_usd"] or 0.0 for r in doc["rows"]
                  if basis in r["reported"])
        assert got == pytest.approx(want, abs=1e-12), basis
    assert sum(r["records"] for r in doc["rows"]) == doc["total"]["records"]


@pytest.mark.parametrize("by", RESERVED_DIMENSIONS)
def test_g_one_arithmetic_for_every_reserved_key(tmp_path, by):
    got = rows(summary_json([write(tmp_path / "a.jsonl", two_tasks(by))], by))
    assert metered(got["design"]) == pytest.approx(6.0)
    assert metered(got["build"]) == pytest.approx(4.0)
    over = rows(summary_json([write(tmp_path / "b.jsonl", over_share(by))], by))
    assert over["build"]["remainder"]["metered"]["negative"] is True
    none = rows(summary_json([write(tmp_path / "c.jsonl", remainder_none(by))], by))
    assert metered(none["(none)"]) == pytest.approx(3.0)
    amb = rows(summary_json([write(tmp_path / "d.jsonl", ambiguous_turn(by))], by))
    assert metered(amb["(ambiguous)"]) == pytest.approx(1.0)
    # the same figures as the matching tag rows of --by tag
    tag = rows(summary_json([tmp_path / "a.jsonl"], "tag"))
    assert metered(tag[f"{by}:design"]) == pytest.approx(metered(got["design"]))
    assert metered(tag[f"{by}:build"]) == pytest.approx(metered(got["build"]))


def test_h_an_allocated_share_is_named_and_a_measured_one_is_not(tmp_path):
    allocated = _summary(tmp_path, two_tasks())
    got = rows(allocated)
    assert got["design"]["share_allocation"] == {"token-weighted": 1}
    assert got["build"]["share_allocation"] == {"token-weighted": 1}
    text = summary_text([tmp_path / "r.jsonl"], "task")
    assert "design: includes token-weighted allocation (1 turn share allocated" in text
    measured = summary_json([write(tmp_path / "m.jsonl", two_tasks(allocation=None))], "task")
    for row in measured["rows"]:
        assert "share_allocation" not in row, row["key"]
    assert "allocation" not in summary_text([tmp_path / "m.jsonl"], "task")


def test_i_shares_stay_in_their_parents_basis(tmp_path):
    got = rows(_summary(tmp_path, two_bases()))
    design, build = got["design"]["reported"], got["build"]["reported"]
    assert design["metered"]["cost_usd"] == pytest.approx(6.0)
    assert design["api-equivalent"]["cost_usd"] == pytest.approx(1.0)
    # the metered sessions keep 10 - 6 and 2 (the api-equivalent share of a metered session
    # moves nothing); the api-equivalent session keeps 4 - 1
    assert build["metered"]["cost_usd"] == pytest.approx(4.0 + 2.0)
    assert build["api-equivalent"]["cost_usd"] == pytest.approx(3.0)


@pytest.mark.parametrize("by", RESERVED_DIMENSIONS)
def test_a_partial_share_makes_its_reserved_row_a_lower_bound(tmp_path, by):
    """A share whose turn is cost_is_partial is a lower bound (SPEC 2.1, 2.2): the row it lands
    in is incomplete (--json complete false, '+' in the text), as alr ev marks the same AC. The
    control, a whole measured share plus the remainder, stays complete."""
    path = write(tmp_path / "p.jsonl", partial_share(by))
    got = rows(summary_json([path], by))
    assert metered(got["design"]) == pytest.approx(3.0)
    assert got["design"]["reported"]["metered"]["complete"] is False
    assert metered(got["build"]) == pytest.approx(2.0 + 5.0)
    assert got["build"]["reported"]["metered"]["complete"] is True
    lines = {line.split()[0]: line for line in summary_text([path], by).splitlines()
             if line.startswith(("design ", "build "))}
    assert "$3.00+" in lines["design"] and "+" not in lines["build"]


def test_a_partial_share_leaves_by_tag_as_it_was(tmp_path):
    """--by tag reads a partial share as it always has (its rows are byte-identical to the
    release before this split): the tag row is not marked."""
    path = write(tmp_path / "p.jsonl", partial_share())
    tag = rows(summary_json([path], "tag"))
    assert metered(tag["task:design"]) == pytest.approx(3.0)
    assert tag["task:design"]["reported"]["metered"]["complete"] is True
