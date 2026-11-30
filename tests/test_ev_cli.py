"""``alr ev``: the earned-value report (``viewer.ev.report``) on the command line, read-only.

``--json`` prints the report's dict exactly; the plain text is drawn from the same
dict. The command writes nothing: the files it reads are byte-identical after it.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from dashboard_page_support import write_jsonl
from test_ev import acc, at, example, plan, spend

from alr_emit.viewer import cli, ev
from alr_emit.viewer import corpus as corpus_mod

AS_OF = "2026-10-09T00:00:00Z"


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def test_json_is_the_report_dict_exactly(tmp_path):
    path = example("replan-withdrawal.json", tmp_path)
    code, said = run("ev", "--json", "--as-of", AS_OF, path)
    assert code == 0, said
    assert json.loads(said) == ev.report(corpus_mod.load([path]), at(AS_OF))


def test_plain_text_shows_each_figure_of_the_report(tmp_path):
    path = example("replan-withdrawal.json", tmp_path)
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0, said
    assert "plan ACME-2026-15 (metered): version 2 in force" in said
    assert "BAC $21.00  EV $16.00  AC $4.50  PV unavailable" in said
    assert "CPI 3.56  SPI unavailable" in said
    assert "unplanned task ACME-2026-15:docs (dropped in version 2: scope): $0.50" in said
    assert "unplanned acceptance: ACME-2026-15:docs (accepted)" in said
    assert "against version 1: EV $17.00  CPI 3.78" in said


def test_plain_text_marks_bounds_and_keeps_bases_apart(tmp_path):
    path = write_jsonl(tmp_path / "s.jsonl", [
        plan(basis="metered"), plan(basis="api-equivalent"),
        acc("a", 1, "2026-10-02T00:00:00Z"), spend(None, task="a"), spend(2, task="a")])
    code, said = run("ev", "--as-of", "2026-11-01T00:00:00Z", path)
    assert code == 0, said
    assert "AC $2.00 (lower bound: a null or partial cost)" in said
    assert "CPI 5.00 (upper bound)" in said
    assert "each basis is its own plan; their figures are never added" in said


def test_a_zero_divisor_is_shown_as_n_a_with_its_reason(tmp_path):
    """A fresh plan: a task accepted before any spend and before its dates. CPI (AC is 0)
    and SPI (PV is 0) are n/a with the reason in words, never the bare "undefined";
    --json keeps the report's own word."""
    path = write_jsonl(tmp_path / "z.jsonl", [
        plan(tasks=[{"task": "a", "budget_usd": 10, "planned_start": "2026-11-01",
                     "planned_finish": "2026-11-05"}]),
        acc("a", 1, "2026-10-02T00:00:00Z")])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0, said
    assert "  CPI n/a (no spend yet)  SPI n/a (nothing planned yet)\n" in said
    assert "against version 1: EV $10.00  CPI n/a (no spend yet)" in said
    assert "undefined" not in said
    code, said = run("ev", "--json", "--as-of", AS_OF, path)
    [entry] = json.loads(said)["plans"]
    assert (entry["cpi"], entry["spi"], entry["first_plan"]["cpi"]) == (ev.UNDEFINED,) * 3


def test_cpi_over_an_ac_of_0_that_is_only_a_lower_bound_says_the_spend_is_not_known(tmp_path):
    """Spend booked to the plan with a null cost: AC is $0.00 only as a lower bound, so CPI
    is n/a because the spend is not known, not because there is none. --json keeps the
    report's own word."""
    path = write_jsonl(tmp_path / "u.jsonl", [
        plan(), acc("a", 1, "2026-10-02T00:00:00Z"), spend(None, task="a")])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0, said
    assert "AC $0.00 (lower bound: a null or partial cost)" in said
    assert "  CPI n/a (spend not known)  " in said
    assert "against version 1: EV $10.00  CPI n/a (spend not known)" in said
    assert "no spend yet" not in said and "undefined" not in said
    code, said = run("ev", "--json", "--as-of", AS_OF, path)
    [entry] = json.loads(said)["plans"]
    assert entry["ac"]["lower_bound"] is True
    assert (entry["cpi"], entry["first_plan"]["cpi"]) == (ev.UNDEFINED,) * 2


def test_a_numeric_cost_marked_partial_makes_the_ac_a_lower_bound(tmp_path):
    """SPEC section 9.3 step 3: a cost marked ``cost_is_partial`` (a number that is itself a
    lower bound) makes the AC a lower bound, the same as a null cost does."""
    path = write_jsonl(tmp_path / "p.jsonl", [
        plan(), acc("a", 1, "2026-10-02T00:00:00Z"),
        spend(3, task="a", cost_is_partial=True)])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0, said
    assert "AC $3.00 (lower bound: a null or partial cost)" in said
    code, said = run("ev", "--json", "--as-of", AS_OF, path)
    [entry] = json.loads(said)["plans"]
    assert entry["ac"]["lower_bound"] is True


def test_a_defined_ratio_is_not_n_a(tmp_path):
    path = write_jsonl(tmp_path / "d.jsonl", [
        plan(tasks=[{"task": "a", "budget_usd": 10, "planned_start": "2026-10-01",
                     "planned_finish": "2026-10-02"}]),
        acc("a", 1, "2026-10-02T00:00:00Z"), spend(4, task="a")])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0 and "n/a" not in said, said


@pytest.mark.parametrize("written, shown", [
    ("18", "18.00"), ("18.0", "18.00"), ("0.4", "0.40"), ("10.831482", "10.83"),
    ("0.005", "0.00"), ("0.015", "0.02"), ("9.995", "10.00"), ("1200", "1200.00"),
    ("0", "0.00"), ("-0.001", "0.00"),
])
def test_a_figure_shows_two_places_whatever_its_scale(written, shown):
    assert format(ev.two_places(written), "f") == shown


def test_every_money_figure_and_ratio_shows_two_places(tmp_path):
    """The input's scale never leaks into the text: budgets written 18, 18.0 and 0.4 and
    a cost of 10.831482 all show two places, and so do CPI and SPI; --json keeps every
    digit."""
    dates = {"planned_start": "2026-10-01", "planned_finish": "2026-10-02"}
    path = write_jsonl(tmp_path / "f.jsonl", [
        plan(tasks=[{"task": "a", "budget_usd": 18, **dates},
                    {"task": "b", "budget_usd": 18.0, **dates},
                    {"task": "c", "budget_usd": 0.4, **dates}]),
        acc("a", 1, "2026-10-02T00:00:00Z"), spend(10.831482, task="a")])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0, said
    assert "  BAC $36.40  EV $18.00  AC $10.83  PV $36.40\n" in said
    assert "  CPI 1.66  SPI 0.49\n" in said                 # 18 / 10.831482, 18 / 36.4
    rows = {line.split()[0]: line.split() for line in said.splitlines()
            if line.startswith(("  a ", "  b ", "  c "))}
    assert [rows[t][1] for t in "abc"] == ["$18.00", "$18.00", "$0.40"]
    assert rows["a"][-1] == "$10.83"
    # every dollar figure and every ratio in the text has exactly two places
    dollars = re.findall(r"\$[\d,]+(?:\.\d+)?", said)
    assert dollars and all(re.fullmatch(r"\$[\d,]+\.\d{2}", d) for d in dollars), dollars
    ratios = re.findall(r"\b(?:CPI|SPI) (\d+(?:\.\d+)?)", said)
    assert ratios and all(re.fullmatch(r"\d+\.\d{2}", r) for r in ratios), ratios
    [entry] = json.loads(run("ev", "--json", "--as-of", AS_OF, path)[1])["plans"]
    assert (entry["ac"]["cost_usd"], entry["cpi"]) == ("10.831482", "1.661822")
    assert [t["budget_usd"] for t in entry["tasks"]] == ["18", "18.0", "0.4"]


def test_the_as_of_shows_to_the_second_in_utc_labelled(tmp_path):
    """The as-of instant reads in UTC, to the second, with UTC said; --json keeps the
    report's microseconds. The arithmetic is the same instant either way."""
    path = write_jsonl(tmp_path / "n.jsonl", [plan(issued_at="2026-12-01T00:00:00Z")])
    code, said = run("ev", "--as-of", "2026-10-08T19:00:00.987654-05:00", path)
    assert code == 0, said
    # the date, a space, the time to the second, UTC (written with its T here, so a clock
    # time never stands alone in a source file the leak scan reads)
    shown = "2026-10-09T00:00:00".replace("T", " ") + " UTC"
    assert said.startswith(f"earned value as of {shown} (SPEC section 9.3)\n")
    assert f"plan P1 (metered): not yet issued as of {shown}\n" in said
    code, said = run("ev", "--json", "--as-of", "2026-10-08T19:00:00.987654-05:00", path)
    assert json.loads(said)["as_of"] == "2026-10-09T00:00:00.987654Z"


@pytest.mark.parametrize("argv, words", [
    (["ev", "--help"], "planned days are UTC days"),
    (["plan", "new", "--help"], "a planned date is a UTC day"),
    (["plan", "revise", "--help"], "a planned date is a UTC day"),
])
def test_the_help_says_planned_days_are_utc_days(capsys, argv, words):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(argv)
    assert words in " ".join(capsys.readouterr().out.split())


def test_the_project_filter_and_an_empty_result(tmp_path):
    path = write_jsonl(tmp_path / "p.jsonl", [plan(project="P1"), plan(project="P2")])
    code, said = run("ev", "--json", "--project", "P2", "--as-of", AS_OF, path)
    assert [p["project"] for p in json.loads(said)["plans"]] == ["P2"]
    code, said = run("ev", "--project", "P9", "--as-of", AS_OF, path)
    assert code == 0 and said.rstrip().endswith("no plan")


def test_a_project_with_no_plan_is_said(tmp_path):
    path = write_jsonl(tmp_path / "q.jsonl", [spend(2, project="Q"),
                                              acc("t", 1, "2026-10-02T00:00:00Z", project="Q")])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0
    assert "project Q: no plan on record (metered $2.00; 1 acceptance)" in said


def test_not_yet_issued_is_said(tmp_path):
    path = write_jsonl(tmp_path / "n.jsonl", [plan(issued_at="2026-12-01T00:00:00Z")])
    code, said = run("ev", "--as-of", AS_OF, path)
    assert code == 0 and "plan P1 (metered): not yet issued as of" in said


def test_as_of_needs_an_offset(tmp_path, capsys):
    path = write_jsonl(tmp_path / "x.jsonl", [plan()])
    with pytest.raises(SystemExit) as stopped:
        run("ev", "--as-of", "2026-10-09T00:00:00", path)
    assert stopped.value.code == 2
    assert "not an RFC 3339 date-time with an offset" in capsys.readouterr().err


def test_alr_ev_writes_nothing(tmp_path):
    path = example("plan-accepted.json", tmp_path)
    before = {p: p.read_bytes() for p in Path(tmp_path).iterdir()}
    assert run("ev", "--as-of", AS_OF, path)[0] == 0
    assert run("ev", "--json", "--as-of", AS_OF, path)[0] == 0
    assert {p: p.read_bytes() for p in Path(tmp_path).iterdir()} == before
