"""``alr ev``: a task's AC reads the turns' shares of a session (SPEC 9.3 item 3, 2.2, 2.3).

A ``cost_in_parent`` turn's ``cost_share_usd`` is AC of the turn's own project and task; the
session record's figure is its effective cost minus its turns' shares, so the session's own
task keeps the remainder. The same arithmetic as ``alr summary --by task``. All data is
synthetic (``taskshare_support``); the CLI runs in-process and nothing is spawned.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from alr_emit.dashboard import build_data
from alr_emit.viewer import corpus as corpus_mod
from alr_emit.viewer import ev

from taskshare_support import (
    FIXTURES,
    TOTALS,
    ambiguous_turn,
    ev_json,
    ev_text,
    older_emitters,
    over_share,
    plan,
    remainder_none,
    session,
    turn,
    two_bases,
    two_tasks,
    write,
)

AS_OF = "2026-11-01T00:00:00Z"


def _plan_entry(tmp_path, docs, basis="metered", name="r.jsonl"):
    doc = ev_json([write(tmp_path / name, docs + [plan(basis=basis)])])
    [entry] = [p for p in doc["plans"] if p["cost_basis"] == basis]
    return entry


def _tasks(entry):
    return {t["task"]: t["ac"] for t in entry["tasks"]}


def test_a_one_session_two_tasks_each_task_gets_its_turns_shares(tmp_path):
    entry = _plan_entry(tmp_path, two_tasks())
    tasks = _tasks(entry)
    assert tasks["design"]["cost_usd"] == "6.0"          # turn 1's share
    assert tasks["build"]["cost_usd"] == "4.0"           # turn 2's 3.0 + the remainder 1.0
    assert tasks["review"]["cost_usd"] == "0"
    assert entry["ac"]["cost_usd"] == "10.0"             # the plan's AC: the session's cost
    assert tasks["design"]["lower_bound"] is False and tasks["build"]["lower_bound"] is False


def test_a_the_text_shows_each_tasks_part(tmp_path):
    text = ev_text([write(tmp_path / "r.jsonl", two_tasks() + [plan()])])
    rows = {line.split()[0]: line for line in text.splitlines()
            if line.strip().startswith(("design ", "build "))}
    assert "$6.00" in rows["design"] and "$4.00" in rows["build"]


def test_b_shares_above_the_session_cost_flag_the_negative_remainder(tmp_path):
    entry = _plan_entry(tmp_path, over_share())
    tasks = _tasks(entry)
    assert (tasks["design"]["cost_usd"], tasks["review"]["cost_usd"]) == ("4.0", "3.0")
    assert tasks["build"]["cost_usd"] == "-2.0"          # never clamped
    assert tasks["build"]["over_share_sessions"] == 1
    assert "over_share_sessions" not in tasks["design"]
    assert entry["ac"]["cost_usd"] == "5.0" and entry["ac"]["over_share_sessions"] == 1
    text = ev_text([tmp_path / "r.jsonl"])
    assert "$-2.00 (turn shares exceed a session's cost)" in text


def test_c_a_remainder_with_no_session_task_is_unassigned(tmp_path):
    entry = _plan_entry(tmp_path, remainder_none())
    assert _tasks(entry)["design"]["cost_usd"] == "5.0"
    assert entry["ac_split"]["unassigned"]["cost_usd"] == "3.0"


def test_d_a_turn_with_two_task_values_is_ambiguous(tmp_path):
    entry = _plan_entry(tmp_path, ambiguous_turn())
    assert entry["ac_split"]["ambiguous"]["cost_usd"] == "1.0"
    assert _tasks(entry)["build"]["cost_usd"] == "3.0"
    assert _tasks(entry)["design"]["cost_usd"] == "0"


def test_e_older_emitters_sessions_are_booked_whole(tmp_path):
    entry = _plan_entry(tmp_path, older_emitters())
    tasks = _tasks(entry)
    assert tasks["build"]["cost_usd"] == "9.0"           # 7.0 (no turns) + 2.0 (no share)
    assert tasks["design"]["cost_usd"] == "0"
    for spend in tasks.values():
        assert "share_allocation" not in spend and "over_share_sessions" not in spend


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_f_the_plans_ac_is_unchanged(tmp_path, name):
    docs = FIXTURES[name]()
    for basis, want in TOTALS[name].items():
        entry = _plan_entry(tmp_path, docs, basis=basis, name=f"{basis}.jsonl")
        assert float(entry["ac"]["cost_usd"]) == pytest.approx(want), basis
        split = entry["ac_split"]
        parts = [t["ac"]["cost_usd"] for t in entry["tasks"]]
        parts += [split["unassigned"]["cost_usd"], split["ambiguous"]["cost_usd"]]
        parts += [u["cost_usd"] for u in split["unplanned"]]
        assert sum(float(p) for p in parts) == pytest.approx(want), basis


def test_g_a_turn_of_another_project_moves_its_share_to_that_plan(tmp_path):
    """The plan's AC follows the same rule: a turn tagged with another project books its share
    there, and the session's project keeps the remainder."""
    docs = [session("s-p", 10.0, ["project:P1", "task:build"]),
            turn("s-p", 1, 4.0, ["project:P2", "task:build"]),
            plan()]
    doc = ev_json([write(tmp_path / "r.jsonl", docs)])
    [entry] = doc["plans"]
    assert entry["ac"]["cost_usd"] == "6.0"
    assert [n["project"] for n in doc["no_plan"]] == ["P2"]
    assert doc["no_plan"][0]["spend"]["metered"]["cost_usd"] == "4.0"


def test_h_an_allocated_share_is_named_and_a_measured_one_is_not(tmp_path):
    tasks = _tasks(_plan_entry(tmp_path, two_tasks()))
    assert tasks["design"]["share_allocation"] == {"token-weighted": 1}
    text = ev_text([tmp_path / "r.jsonl"])
    assert "$6.00 (includes token-weighted allocation)" in text
    measured = _tasks(_plan_entry(tmp_path, two_tasks(allocation=None), name="m.jsonl"))
    for spend in measured.values():
        assert "share_allocation" not in spend
    assert "allocation" not in ev_text([tmp_path / "m.jsonl"])


def test_i_shares_stay_in_their_parents_basis(tmp_path):
    docs = two_bases()
    metered = _tasks(_plan_entry(tmp_path, docs, basis="metered", name="m.jsonl"))
    assert metered["design"]["cost_usd"] == "6.0"
    assert metered["build"]["cost_usd"] == "6.0"         # 10 - 6, and 2.0 whole
    api = _tasks(_plan_entry(tmp_path, docs, basis="api-equivalent", name="a.jsonl"))
    assert (api["design"]["cost_usd"], api["build"]["cost_usd"]) == ("1.0", "3.0")


def test_a_share_moves_only_once_its_session_is_held_as_of_t(tmp_path):
    """Before the session record is written (it comes after its turns), the turns' shares are
    not AC: nothing is held to break down."""
    path = write(tmp_path / "r.jsonl", two_tasks() + [plan()])
    before = ev.report(corpus_mod.load([path]), datetime(2026, 10, 2, 10, 30, tzinfo=timezone.utc))
    tasks = {t["task"]: t["ac"] for t in before["plans"][0]["tasks"]}
    assert tasks["design"]["cost_usd"] == "0" and tasks["build"]["cost_usd"] == "0"


def test_a_partial_turns_share_is_a_lower_bound(tmp_path):
    docs = two_tasks()
    docs[1]["cost_is_partial"] = True
    tasks = _tasks(_plan_entry(tmp_path, docs))
    assert tasks["design"]["lower_bound"] is True and tasks["build"]["lower_bound"] is False


def test_the_dashboard_ev_document_is_the_same_report(tmp_path):
    path = write(tmp_path / "r.jsonl", over_share() + [plan()])
    doc = build_data([path], tz="utc", required_tags=[],
                     as_of=datetime.fromisoformat(AS_OF.replace("Z", "+00:00")))
    assert json.loads(json.dumps(doc["ev"]["plans"])) == ev_json([path])["plans"]
    tasks = {t["task"]: t["ac"] for t in doc["ev"]["plans"][0]["tasks"]}
    assert tasks["build"]["over_share_sessions"] == 1
    assert tasks["design"]["share_allocation"] == {"token-weighted": 1}
