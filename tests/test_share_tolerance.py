"""A session whose turns' shares add up to its cost, to the rounding of a float, is not an overrun.

A harness writes a session's cost as a binary float (1.9589796999999995) while the shares of
its turns add up, as exact decimals, to the figure it meant (1.9589797): they differ by 6.7e-16.
``alr ev``, ``alr summary`` (by task and by tag) and the dashboard flag shares above a
session's cost only when they exceed it by more than one nano-dollar (``SHARE_TOLERANCE_USD``);
a figure is never rounded or clamped, so a remainder of -6.7e-16 is shown as computed.
All data is synthetic.
"""

from __future__ import annotations

import random
from decimal import Decimal
from pathlib import Path

import pytest
from dashboard_page_support import require_node, run_page
from taskshare_support import (
    ev_json,
    ev_text,
    plan,
    rows,
    session,
    summary_json,
    summary_text,
    turn,
    write,
)
from test_dashboard_conformance_suite import page_view
from test_dashboard_overview_conformance import flags_for
from test_dashboard_shares import site_for

from alr_emit.viewer import summary

SOURCE = Path(__file__).resolve().parent.parent / "alr_emit"

NOTE_EV = "turn shares exceed a session's cost"
NOTE_SUMMARY = "shares exceed the session's cost"

# (name, the session's cost as the harness wrote it, its two turns' shares, overrun expected)
CASES = [
    ("float-noise-1", 1.9589796999999995, (1.0, 0.9589797), False),
    ("float-noise-2", 0.7827093999999999, (0.5, 0.2827094), False),
    ("over-by-2e-9", 1.0, (0.5, 0.500000002), True),
    ("over-by-1e-9", 1.0, (0.5, 0.500000001), False),
    ("over-by-1.4e-9", 1.0, (0.5, 0.5000000014), True),
]
IDS = [c[0] for c in CASES]


def fixture(cost: float, shares: tuple[float, float], key: str = "task") -> list[dict]:
    tags = ["project:P1"]
    return [
        session("s-t", cost, tags + [f"{key}:build"]),
        turn("s-t", 1, shares[0], tags + [f"{key}:design"]),
        turn("s-t", 2, shares[1], tags + [f"{key}:review"]),
    ]


def test_the_predicate_and_its_boundary():
    assert summary.SHARE_TOLERANCE_USD == Decimal("1e-9")
    assert not summary.shares_exceed(Decimal("1.9589797"), Decimal("1.9589796999999995"))
    assert not summary.shares_exceed(Decimal("1.000000001"), Decimal(1))
    assert summary.shares_exceed(Decimal("1.000000002"), Decimal(1))
    assert not summary.shares_exceed(Decimal("0.5"), Decimal(1))
    assert not summary.remainder_exceeds(Decimal("-0.000000001"))
    assert summary.remainder_exceeds(Decimal("-0.000000002"))
    assert summary.shares_exceed(Decimal("1.000000001000000000002"), Decimal(1))


@pytest.mark.parametrize(("name", "cost", "shares", "over"), CASES, ids=IDS)
def test_alr_ev_flags_an_overrun_only_past_the_tolerance(tmp_path, name, cost, shares, over):
    path = write(tmp_path / "r.jsonl", fixture(cost, shares) + [plan()])
    assert (NOTE_EV in ev_text([path])) is over
    [entry] = ev_json([path])["plans"]
    tasks = {t["task"]: t["ac"] for t in entry["tasks"]}
    assert ("over_share_sessions" in tasks["build"]) is over
    assert ("over_share_sessions" in entry["ac"]) is over


@pytest.mark.parametrize("by", ("task", "tag"))
@pytest.mark.parametrize(("name", "cost", "shares", "over"), CASES, ids=IDS)
def test_alr_summary_flags_an_overrun_only_past_the_tolerance(tmp_path, by, name, cost,
                                                              shares, over):
    path = write(tmp_path / "r.jsonl", fixture(cost, shares))
    assert (NOTE_SUMMARY in summary_text([path], by)) is over
    flagged = [basis["negative"] for row in summary_json([path], by)["rows"]
               for basis in row.get("remainder", {}).values()]
    assert (True in flagged) is over


@pytest.mark.parametrize(("name", "cost", "shares", "over"), CASES, ids=IDS)
def test_the_dashboard_flags_an_overrun_only_past_the_tolerance(tmp_path, name, cost, shares,
                                                                over):
    require_node()
    path = write(tmp_path / "r.jsonl", fixture(cost, shares))
    site = site_for(tmp_path, [path], *flags_for("utc", False, None))
    doc = page_view([path], "utc", False, None)
    page = run_page(site, [{"mode": "all"}], pivots=[{"down": ["task"]}])
    assert page["error"] is None
    [shown] = page["pivots"]
    figures = {tuple(line["labels"]): line["figures"] for line in shown["result"]["lines"]}
    assert (figures[("build",)]["over_share"] == 1) is over
    assert figures[("design",)]["over_share"] == 0
    # the data the page reads holds the share and the cost as they are, and the engine's
    # decision as a boolean column the page only reads
    c = doc["columns"]
    taken = [v for v in c["sh_take_metered"] if v is not None]
    assert taken == [round(sum(shares) * 1e9)]
    assert (sum(c["sh_over"]) == 1) is over
    assert set(c["sh_over"]) <= {0, 1}


FLOAT_CASES = [(n, c, s) for n, c, s, _ in CASES if n.startswith("float")]


@pytest.mark.parametrize(("name", "cost", "shares"), FLOAT_CASES,
                         ids=[n for n, *_ in FLOAT_CASES])
def test_the_figures_are_as_they_were(tmp_path, name, cost, shares):
    """No figure is rounded or clamped: the session's task keeps its computed remainder."""
    path = write(tmp_path / "r.jsonl", fixture(cost, shares) + [plan()])
    [entry] = ev_json([path])["plans"]
    tasks = {t["task"]: t["ac"]["cost_usd"] for t in entry["tasks"]}
    assert tasks["design"] == repr(shares[0]) and tasks["review"] == repr(shares[1])
    # the remainder is the exact decimal difference, not clamped to zero
    assert Decimal(tasks["build"]) == (Decimal(str(cost)) - Decimal(str(shares[0]))
                                       - Decimal(str(shares[1])))
    assert float(entry["ac"]["cost_usd"]) == cost
    by_task = rows(summary_json([path], "task"))
    assert by_task["design"]["reported"]["metered"]["cost_usd"] == shares[0]
    assert by_task["review"]["reported"]["metered"]["cost_usd"] == shares[1]
    assert by_task["build"]["reported"]["metered"]["cost_usd"] == 0.0


# ---------------------------------------------------------------- many turns, and the other edges

COST_40 = 2.71828182
TURNS_40 = 40


def forty_shares() -> list[float]:
    """40 token-weighted shares of one cost, each with many decimals (a harness's allocation)."""
    r = random.Random(3)
    weights = [r.randint(1000, 90000) for _ in range(TURNS_40)]
    total = sum(weights)
    return [COST_40 * w / total for w in weights]


def forty_fixture(shares: list[float]) -> list[dict]:
    tags = ["project:P1"]
    return [session("s-t", COST_40, tags + ["task:build"])] + [
        turn("s-t", i + 1, share, tags + [f"task:t{i + 1}"]) for i, share in enumerate(shares)]


def test_forty_turns_within_the_tolerance_are_not_an_overrun_anywhere(tmp_path):
    """The exact sum of the shares is within 1e-9 of the cost, though their per-share nano-dollar
    roundings add up above it: no warning in the dashboard data, the page, ev or summary."""
    shares = forty_shares()
    exact = sum((Decimal(str(s)) for s in shares), Decimal(0))
    assert abs(exact - Decimal(str(COST_40))) <= Decimal("1e-9")
    assert sum(round(s * 1e9) for s in shares) - round(COST_40 * 1e9) >= 2
    path = write(tmp_path / "r.jsonl", forty_fixture(shares) + [plan(
        tasks=("build", *[f"t{i + 1}" for i in range(TURNS_40)]))])
    assert NOTE_EV not in ev_text([path])
    assert NOTE_SUMMARY not in summary_text([path], "task")
    assert NOTE_SUMMARY not in summary_text([path], "tag")
    assert "over_share_sessions" not in str(ev_json([path]))
    doc = page_view([path], "utc", False, None)
    assert sum(doc["columns"]["sh_over"]) == 0
    require_node()
    site = site_for(tmp_path, [path], *flags_for("utc", False, None))
    page = run_page(site, [{"mode": "all"}], pivots=[{"down": ["task"]}])
    assert page["error"] is None
    [shown] = page["pivots"]
    assert all(line["figures"]["over_share"] == 0 for line in shown["result"]["lines"])


def test_a_real_overrun_is_flagged_by_the_dashboard_data_ev_and_summary(tmp_path):
    path = write(tmp_path / "r.jsonl", fixture(1.0, (0.5, 0.5000000014)) + [plan()])
    assert NOTE_EV in ev_text([path])
    assert NOTE_SUMMARY in summary_text([path], "task")
    assert NOTE_SUMMARY in summary_text([path], "tag")
    assert sum(page_view([path], "utc", False, None)["columns"]["sh_over"]) == 1


def test_an_overrun_a_picodollar_past_the_tolerance_is_flagged_by_ev_and_summary(tmp_path):
    """1e-9 + 2e-13 over: one rule on the unrounded values, so both say so."""
    path = write(tmp_path / "r.jsonl", fixture(1.0, (0.5, 0.500000001000200)) + [plan()])
    assert NOTE_EV in ev_text([path])
    assert NOTE_SUMMARY in summary_text([path], "task")
    assert NOTE_SUMMARY in summary_text([path], "tag")
    assert sum(page_view([path], "utc", False, None)["columns"]["sh_over"]) == 1


def test_the_page_decides_nothing_about_the_warning_itself():
    """The page reads sh_over; no tolerance or amount comparison for the warning is in its source."""
    js = (SOURCE / "dashboard" / "static" / "dashboard.js").read_text(encoding="utf-8")
    assert "SHARE_TOLERANCE" not in js and "TOLERANCE" not in js.upper().replace("INTOLERANCE", "")
    assert "NANO_PER_USD) >" not in js and "NANO_PER_USD) >=" not in js
    assert "c.sh_over[i] === 1" in js
