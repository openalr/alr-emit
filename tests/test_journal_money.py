"""Journal money: exact cents, one rounding per line, a rounding line, and balance."""

from __future__ import annotations

import ast
import csv
import io
import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from journal_support import map_from_text, rec, run_journal

from alr_emit.viewer import journal as journal_module
from alr_emit.viewer.corpus import build
from alr_emit.viewer.journal import build_journal, render_generic, to_decimal

OFFSET = "2100 Accrued AI Spend"
ROUNDING = "6190 Rounding"


def amounts(rows, account):
    debit = sum((Decimal(r["debit"]) for r in rows if r["account"] == account and r["debit"]), Decimal(0))
    credit = sum((Decimal(r["credit"]) for r in rows if r["account"] == account and r["credit"]), Decimal(0))
    return debit, credit


def test_each_line_rounds_once_half_to_even(tmp_path):
    # ACME-1: 0.125 -> 0.12 (half-even; half-up would say 0.13).  default: 0.135 -> 0.14.
    docs = [rec(request_id="a", cost_usd=0.125, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=0.135)]
    rc, _, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    assert amounts(rows, "6110 Acme") == (Decimal("0.12"), 0)
    assert amounts(rows, "6100 AI Compute") == (Decimal("0.14"), 0)
    assert amounts(rows, OFFSET) == (0, Decimal("0.26"))          # 0.260 exact
    assert amounts(rows, ROUNDING) == (0, 0)                      # nothing left over


def test_a_line_sums_the_exact_figures_before_it_rounds(tmp_path):
    # 100 records of 0.004 are 0.40 on one line; rounding each record first would give 0.00
    docs = [rec(request_id=f"r{i}", cost_usd=0.004) for i in range(100)]
    _, _, rows, _ = run_journal(tmp_path, docs)
    assert amounts(rows, "6100 AI Compute") == (Decimal("0.40"), 0)
    assert amounts(rows, OFFSET) == (0, Decimal("0.40"))


def test_a_short_remainder_is_posted_to_the_rounding_line_as_a_debit(tmp_path):
    # two lines of 0.125 each round to 0.12; the total 0.250 is 0.25; 0.01 is left over
    docs = [rec(request_id="a", cost_usd=0.125, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=0.125)]
    _, report, rows, _ = run_journal(tmp_path, docs)
    assert amounts(rows, "6110 Acme") == (Decimal("0.12"), 0)
    assert amounts(rows, "6100 AI Compute") == (Decimal("0.12"), 0)
    assert amounts(rows, OFFSET) == (0, Decimal("0.25"))
    assert amounts(rows, ROUNDING) == (Decimal("0.01"), 0)
    line = next(r for r in rows if r["account"] == ROUNDING)
    assert "rounding remainder" in line["memo"]
    assert f"rounding remainder posted to {ROUNDING!r}: 0.01 USD" in report


def test_an_over_rounded_total_is_posted_to_the_rounding_line_as_a_credit(tmp_path):
    # 0.135 -> 0.14 twice is 0.28 but the total 0.270 is 0.27
    docs = [rec(request_id="a", cost_usd=0.135, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=0.135)]
    _, _, rows, _ = run_journal(tmp_path, docs)
    assert amounts(rows, OFFSET) == (0, Decimal("0.27"))
    assert amounts(rows, ROUNDING) == (0, Decimal("0.01"))


def test_a_line_that_rounds_to_zero_is_not_dropped_from_the_total(tmp_path):
    docs = [rec(request_id="a", cost_usd=1.0, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=0.004)]
    _, _, rows, _ = run_journal(tmp_path, docs)
    assert amounts(rows, "6100 AI Compute") == (0, 0)          # 0.004 is 0.00: no line
    assert amounts(rows, OFFSET) == (0, Decimal("1.00"))       # 1.004 exact
    assert amounts(rows, ROUNDING) == (0, 0)


def test_a_float_half_cent_rounds_on_its_exact_value_not_its_binary_one(tmp_path):
    # 0.005 read exactly is half a cent and rounds half-even to 0.00; read
    # through its binary value it is 0.005000000000000000104... and gives 0.01.
    docs = [rec(request_id="a", cost_usd=1.0, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=0.005)]
    rc, _, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    assert amounts(rows, "6110 Acme") == (Decimal("1.00"), 0)
    assert amounts(rows, "6100 AI Compute") == (0, 0)          # 0.005 -> 0.00: no line
    assert amounts(rows, OFFSET) == (0, Decimal("1.00"))       # 1.005 -> 1.00
    assert amounts(rows, ROUNDING) == (0, 0)


def test_lines_that_all_round_to_zero_still_post_the_exact_total(tmp_path):
    # three lines of 0.004 each round to 0.00, but the exact 0.012 is 0.01:
    # the rounding line carries the cent and the offset balances it
    docs = [rec(request_id="a", cost_usd=0.004, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=0.004, tags=["cost_center:engineering"]),
            rec(request_id="c", cost_usd=0.004)]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    assert [(r["account"], r["debit"], r["credit"]) for r in rows] == [
        (ROUNDING, "0.01", ""), (OFFSET, "", "0.01")]
    assert f"rounding remainder posted to {ROUNDING!r}: 0.01 USD" in report
    assert "0.01 posted from 3 records" in report


@pytest.mark.parametrize("figures", [[0.004, 0.001], [0.005], [0.002, 0.002]])
def test_only_an_exact_total_that_rounds_to_zero_is_refused(tmp_path, figures, capsys):
    # 0.005 exact is half a cent and rounds half-even to 0.00
    docs = [rec(request_id=f"r{i}", cost_usd=f) for i, f in enumerate(figures)]
    rc, _, rows, target = run_journal(tmp_path, docs)
    assert rc == 1 and rows is None and not target.exists()
    assert "nothing to post" in capsys.readouterr().err


def test_amounts_are_always_plain_two_place_decimals(tmp_path):
    docs = [rec(request_id="a", cost_usd=300.0, tags=["project:ACME-1"]),
            rec(request_id="b", cost_usd=12345678.9),
            rec(request_id="c", cost_usd=1e-07)]            # text form 1e-07
    _, _, rows, _target = run_journal(tmp_path, docs)
    for r in rows:
        assert "e" not in (r["debit"] + r["credit"]).lower()
    for r in rows:
        for column in ("debit", "credit"):
            if r[column]:
                assert Decimal(r[column]).as_tuple().exponent == -2, r[column]
    assert amounts(rows, "6110 Acme") == (Decimal("300.00"), 0)
    assert amounts(rows, "6100 AI Compute") == (Decimal("12345678.90"), 0)


# ------------------------------------------------------------------ Decimal only

def test_a_float_is_read_through_its_shortest_text_never_its_binary_value():
    assert to_decimal(0.1) == Decimal("0.1")
    assert to_decimal(0.1) + to_decimal(0.2) == Decimal("0.3")
    assert to_decimal(1e-07) == Decimal("1E-7")
    assert to_decimal(12) == Decimal(12) and to_decimal("1.50") == Decimal("1.50")
    assert isinstance(to_decimal(0.1), Decimal)


@pytest.mark.parametrize("bad", [True, None, float("nan"), float("inf"), [1], {"a": 1}])
def test_a_non_amount_is_refused(bad):
    with pytest.raises((TypeError, ValueError)):
        to_decimal(bad)


def test_every_amount_in_a_built_journal_is_a_decimal(tmp_path):
    docs = [rec(request_id="a", cost_usd=0.1, tags=["project:ACME-1"]), rec(request_id="b", cost_usd=0.2)]
    corpus = build([(f"m:{i}", d) for i, d in enumerate(docs, 1)])
    j = build_journal(corpus, map_from_text(tmp_path), date(2026, 10, 1), date(2026, 10, 31), "utc")
    assert j.lines and all(isinstance(line.amount, Decimal) for line in j.lines)
    assert isinstance(j.posted, Decimal)
    assert sum((line.amount for line in j.lines), Decimal(0)) == 0


def test_the_journal_module_has_no_float_arithmetic():
    tree = ast.parse(Path(journal_module.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        assert not (isinstance(node, ast.Constant) and isinstance(node.value, float)), node.lineno
        assert not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "float"), node.lineno
        assert not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)), node.lineno
        assert not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("fromhex", "from_float")), node.lineno


def test_every_decimal_in_the_journal_module_is_built_from_text_or_a_literal():
    # Decimal(<float>) takes the binary value; only a literal or str(...) may go in.
    tree = ast.parse(Path(journal_module.__file__).read_text(encoding="utf-8"))
    built = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Decimal":
            built += 1
            assert len(node.args) == 1 and not node.keywords, node.lineno
            arg = node.args[0]
            literal = isinstance(arg, ast.Constant) and type(arg.value) in (int, str)
            text = (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name)
                    and arg.func.id == "str")
            assert literal or text, (node.lineno, ast.unparse(node))
    assert built


# ------------------------------------------------------------------ balance

def _random_docs(rng):
    projects = ["ACME-1", "OTHER", None]
    centers = ["engineering", "ops", None]
    providers = ["anthropic", "x_ai", None]
    docs = []
    for i in range(rng.randint(1, 40)):
        tags = []
        if (p := rng.choice(projects)):
            tags.append(f"project:{p}")
        if rng.random() < 0.1:
            tags.append("project:AMBIG")
        if (c := rng.choice(centers)):
            tags.append(f"cost_center:{c}")
        basis = rng.choice(["metered", "metered", "metered", "api-equivalent", None])
        cost = None if rng.random() < 0.05 else rng.randint(0, 10**10) / 10**7
        docs.append(rec(request_id=f"q{i}", alr_id=f"id{i}", cost_usd=cost, cost_basis=basis,
                        pricing_source="harness_reported" if cost is not None else "unknown",
                        tags=tags, provider=rng.choice(providers),
                        cost_is_partial=rng.random() < 0.2,
                        finished_at=f"2026-10-{rng.randint(1, 31):02d}T{rng.randint(0, 23):02d}:00:00Z"))
    return docs


def test_every_random_journal_balances_exactly_per_entry_and_per_file(tmp_path):
    gl = map_from_text(tmp_path)
    start, end = date(2026, 10, 1), date(2026, 10, 31)
    built = 0
    for seed in range(300):
        docs = _random_docs(random.Random(seed))
        corpus = build([(f"m:{i}", d) for i, d in enumerate(docs, 1)])
        j = build_journal(corpus, gl, start, end, "utc")
        if not j.lines:
            continue
        built += 1
        assert sum((line.amount for line in j.lines), Decimal(0)) == 0, seed
        rows = list(csv.DictReader(io.StringIO(render_generic(j))))
        debit = sum((Decimal(r["debit"]) for r in rows if r["debit"]), Decimal(0))
        credit = sum((Decimal(r["credit"]) for r in rows if r["credit"]), Decimal(0))
        assert debit == credit, seed
        for entry in {r["entry_ref"] for r in rows}:
            part = [r for r in rows if r["entry_ref"] == entry]
            assert (sum((Decimal(r["debit"]) for r in part if r["debit"]), Decimal(0))
                    == sum((Decimal(r["credit"]) for r in part if r["credit"]), Decimal(0))), seed
        assert all((r["debit"] == "") != (r["credit"] == "") for r in rows), seed
    assert built > 250


def test_an_exact_total_of_zero_is_refused_even_when_lines_survive(tmp_path, capsys):
    # +0.006 and -0.006 each round to a cent on their own lines; the exact total is 0.
    docs = [rec(request_id="a", cost_usd=0.006),
            rec(request_id="b", cost_usd=-0.006, tags=["project:ACME-1"])]
    rc, _, rows, target = run_journal(tmp_path, docs)
    assert rc == 1 and rows is None and not target.exists()
    assert "nothing to post" in capsys.readouterr().err


def test_a_journal_of_both_signs_with_a_nonzero_total_has_no_blank_amount_row(tmp_path):
    docs = [rec(request_id="a", cost_usd=0.5), rec(request_id="b", cost_usd=-0.2, tags=["project:ACME-1"])]
    rc, _, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    assert all(r["debit"] or r["credit"] for r in rows)
    assert amounts(rows, OFFSET) == (0, Decimal("0.30"))
