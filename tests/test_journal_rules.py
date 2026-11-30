"""The posting rules: what posts, what never posts, what is flagged and reported."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from journal_support import rec, run_journal

from alr_emit.amendments import build_cost_correction, build_tag

AMBIGUOUS = "6199 AI Spend Ambiguous"
DEFAULT = "6100 AI Compute"
OFFSET = "2100 Accrued AI Spend"


def debits(rows):
    return [r for r in rows if r["debit"]]


def by_account(rows):
    out = {}
    for r in rows:
        out.setdefault(r["account"], []).append(r)
    return out


def amount(rows, account, column="debit"):
    return sum((Decimal(r[column]) for r in rows if r["account"] == account and r[column]),
               Decimal(0))


def test_metered_cost_posts_and_api_equivalent_value_never_does(tmp_path):
    docs = [rec(request_id="m", alr_id="m1", cost_usd=2.0),
            rec(request_id="a", alr_id="a1", cost_usd=50.0, cost_basis="api-equivalent",
                billing_basis="subscription-cli-api-equivalent")]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    assert amount(rows, DEFAULT) == Decimal("2.00") == amount(rows, OFFSET, "credit")
    assert Decimal(50) not in {Decimal(r["debit"] or 0) for r in rows}
    assert "api-equivalent value not posted (memo): 50 USD over 1 record" in report
    offset = next(r for r in rows if r["account"] == OFFSET)
    assert "api-equivalent value not posted (memo): 50 USD over 1 record" in offset["memo"]


def test_an_unstated_basis_never_posts_and_is_reported(tmp_path):
    docs = [rec(request_id="m", cost_usd=1.0),
            rec(request_id="u", alr_id="u1", cost_usd=9.0, cost_basis=None)]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0 and amount(rows, DEFAULT) == Decimal("1.00")
    assert "unstated basis, not posted: 1 record, 9 USD" in report
    assert "u1" in report


def test_a_metered_record_with_an_unknown_cost_is_reported_not_posted(tmp_path):
    docs = [rec(request_id="m", cost_usd=1.0),
            rec(request_id="n", alr_id="n1", cost_usd=None, pricing_source="unknown")]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0 and amount(rows, DEFAULT) == Decimal("1.00")
    assert "unknown cost, not posted: 1 record" in report and "n1" in report


def test_a_correction_to_api_equivalent_stops_the_figure_posting(tmp_path):
    docs = [rec(request_id="r", alr_id="r1", cost_usd=4.0),
            rec(request_id="s", cost_usd=1.0),
            build_cost_correction(request_id="r", alr_id="r1", cost_usd=4.0, reason="was a subscription",
                                  cost_basis="api-equivalent", occurred_at="2026-10-06T00:00:00Z")]
    _rc, report, rows, _ = run_journal(tmp_path, docs)
    assert amount(rows, DEFAULT) == Decimal("1.00")
    assert "api-equivalent value not posted (memo): 4 USD" in report


def test_partial_cost_is_flagged_in_the_memo_line(tmp_path):
    docs = [rec(request_id="p", alr_id="p1", cost_usd=1.0, cost_is_partial=True),
            rec(request_id="q", alr_id="q1", cost_usd=2.0, cost_is_partial=True),
            rec(request_id="f", alr_id="f1", cost_usd=4.0, tags=["project:ACME-1"],
                cost_is_partial=False)]
    _rc, report, rows, _ = run_journal(tmp_path, docs)
    default = by_account(rows)[DEFAULT]
    assert len(default) == 1 and "PARTIAL cost on 2 of 2 records" in default[0]["memo"]
    acme = by_account(rows)["6110 Acme"][0]
    assert "PARTIAL" not in acme["memo"]
    assert "partial cost flagged: 2 records" in report


def test_a_correction_posts_its_figure_and_drops_the_replaced_partial_flag(tmp_path):
    docs = [rec(request_id="p", alr_id="p1", cost_usd=1.0, cost_is_partial=True),
            build_cost_correction(request_id="p", alr_id="p1", cost_usd=3.5, reason="invoice",
                                  occurred_at="2026-10-06T00:00:00Z")]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    line = by_account(rows)[DEFAULT]
    assert len(line) == 1 and line[0]["debit"] == "3.50"
    assert "PARTIAL" not in line[0]["memo"]
    assert "partial cost flagged" not in report
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    assert "A correction takes the corrected figure and drops the partial flag." in readme


def test_an_ambiguous_reserved_key_posts_whole_to_the_explicit_account(tmp_path):
    # A record FILE as an older producer wrote it: build_record keeps one value per
    # reserved key, so the two values are set on the document (SPEC 2.3: a reader
    # still reads such a record, ambiguous for that key).
    ambiguous = rec(request_id="x", alr_id="x1", cost_usd=3.0)
    ambiguous["tags"] = ["project:ACME-1", "project:OTHER"]
    docs = [ambiguous, rec(request_id="y", cost_usd=1.0, tags=["project:ACME-1"])]
    rc, report, rows, _ = run_journal(tmp_path, docs)
    assert rc == 0
    accounts = by_account(rows)
    assert amount(rows, AMBIGUOUS) == Decimal("3.00")        # one whole line, never split
    assert len(accounts[AMBIGUOUS]) == 1
    assert accounts[AMBIGUOUS][0]["project"] == "(ambiguous)"
    assert "ambiguous reserved key" in accounts[AMBIGUOUS][0]["memo"]
    assert amount(rows, "6110 Acme") == Decimal("1.00")
    assert f"ambiguous reserved key, posted to {AMBIGUOUS!r}: 1 record" in report and "x1" in report


def test_a_record_with_no_map_line_goes_to_the_default_account_and_is_reported(tmp_path):
    docs = [rec(request_id="a", alr_id="a1", cost_usd=1.0, tags=["project:NOT-MAPPED"]),
            rec(request_id="b", alr_id="b1", cost_usd=2.0, tags=["project:ACME-1"]),
            rec(request_id="c", alr_id="c1", cost_usd=4.0, provider="anthropic")]
    _rc, report, rows, _ = run_journal(tmp_path, docs)
    assert amount(rows, DEFAULT) == Decimal("1.00")
    assert amount(rows, "6110 Acme") == Decimal("2.00")
    assert amount(rows, "6130 Anthropic") == Decimal("4.00")
    assert f"no map line, posted to default account {DEFAULT!r}: 1 record" in report
    assert "a1" in report and "b1" not in report.split("no map line")[1]
    unmapped = by_account(rows)[DEFAULT][0]
    assert unmapped["project"] == "NOT-MAPPED" and "no map line" in unmapped["memo"]


def test_the_first_matching_line_in_file_order_decides(tmp_path):
    docs = [rec(request_id="a", cost_usd=1.0, tags=["project:ACME-1", "cost_center:engineering"],
                provider="anthropic")]
    _, _, rows, _ = run_journal(tmp_path, docs)
    assert amount(rows, "6110 Acme") == Decimal("1.00")       # [acme] is listed first
    assert amount(rows, "6120 Engineering") == Decimal(0)
    # the dimension columns still carry every value the record has
    row = by_account(rows)["6110 Acme"][0]
    assert (row["project"], row["cost_center"], row["provider"]) == ("ACME-1", "engineering", "anthropic")


def test_the_dimension_label_of_the_matching_line_is_carried(tmp_path):
    text = """\
version = "v1"
default_account = "6100 AI Compute"
offset_account = "2100 Accrued AI Spend"
ambiguous_account = "6199 AI Spend Ambiguous"
rounding_account = "6190 Rounding"

[acme]
key = "client"
value = "acme"
account = "6110 Acme"
dimension = "Delivery"
"""
    _, _, rows, _ = run_journal(tmp_path, [rec(request_id="a", tags=["client:acme"])], map_text=text)
    assert by_account(rows)["6110 Acme"][0]["dimension"] == "Delivery"


def test_a_re_tagged_record_posts_to_the_value_the_tag_event_put_in_place(tmp_path):
    # SPEC §3.3.1 step 4: a tag event with a reserved key REPLACES the value, and
    # the viewer's effective tags apply it (later wins), so the record carries one
    # value, the new one, and posts to its account; nothing is ambiguous.
    docs = [rec(request_id="r", alr_id="r1", cost_usd=1.0, tags=["project:OTHER"]),
            build_tag(request_id="r", tag="project:ACME-1", tagged_by="t", action="add",
                      tagged_at="2026-10-06T00:00:00Z")]
    _, report, rows, _ = run_journal(tmp_path, docs)
    assert amount(rows, AMBIGUOUS) == Decimal(0) and amount(rows, "6110 Acme") == Decimal("1.00")
    assert "ambiguous reserved key" not in report
