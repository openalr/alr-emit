"""Data Health's "Incomplete cost" row: the records the Trust complete-cost line leaves out.

The row is first among Data Health's items. Its Count cell gives the records without a complete
cost (partial, unknown, estimated for a parent the input does not price, or unpriced; a record of
more than one kind once) in the Overview's period and in all records, and under it each kind's own
count in the period. Its count in the period is the Trust line's left-out count. The page tests
run the page (node)."""

from __future__ import annotations

import pytest
from dashboard_conformance import dense
from dashboard_page_support import rec, require_node, rows_of, run_page, tables, text_of, unsafe_nodes, walk
from test_dashboard_overview import at, price_book, site_for

from alr_emit.dashboard import site as site_mod

DOT = chr(0x00B7)
KINDS = (("partial", "partial cost"), ("unknown", "unknown cost"), ("for_parent", "charged to a parent"),
         ("unpriced", "no price"))
DAY = {"mode": "day", "anchor": "2026-10-03"}
LABEL = "Incomplete cost"


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def _docs():
    """Records of each kind on four days, one record of two kinds (unpriced and partial), and
    complete records before and after."""
    child = dict(parent_request_id="req-missing", parent_inclusion="cost_in_parent", turn_index=1,
                 tags=["project:p1"])
    return [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(cost_usd=0.5, cost_basis="metered", cost_is_partial=True, tags=["project:p1"], **at("10-02")),
            rec(request_id="req-c1", model="model-a", **child, **at("10-03")),
            rec(request_id="req-c2", model="unpriced-model", cost_is_partial=True, **child, **at("10-03", 13)),
            rec(cost_usd=2.0, cost_basis="metered", tags=["project:p1"], **at("10-03", 14)),
            rec(cost_usd=None, model="model-a", tags=["project:p1"], **at("10-04")),
            rec(cost_usd=3.0, cost_basis="metered", tags=["project:p1"], **at("10-05"))]


def _site(tmp_path, docs):
    return site_for(tmp_path, docs, "--price-book", price_book(tmp_path))


def _expected(site, day=None):
    """From the data document in Python: (records of any kind, each kind's records), over every
    record or the records of one day."""
    doc = site_mod.read_data_js((site / "data.js").read_text())
    c = dense(doc)
    rows = [i for i in range(doc["rows"]) if day is None or doc["dicts"]["day"][c["day"][i]] == day]
    kinds = [sum(1 for i in rows if c[name][i]) for name, _ in KINDS]
    return sum(1 for i in rows if any(c[name][i] for name, _ in KINDS)), kinds


def _item_rows(tree):
    for table in tables(tree):
        rows = rows_of(table)
        if rows and rows[0][0] == "Item":
            return table["children"][1:]
    raise AssertionError("no Data Health item table")


def _row_label(tr):
    return "".join(text_of(c) for c in tr["children"][0]["children"] if c.get("class") != "backlinks")


def _count_and_note(tr):
    """The Count cell's own line and the note line under it (None when it has none)."""
    td = tr["children"][1]
    own = "".join(text_of(c) for c in td["children"] if c.get("class") != "note")
    notes = [c for c in td["children"] if c.get("class") == "note"]
    assert len(notes) <= 1
    return own, (notes[0] if notes else None)


def _note_text(counts):
    return f" {DOT} ".join(f"{words} {n}" for (_, words), n in zip(KINDS, counts)) + " (each record counted once)"


def test_page_the_row_is_first_and_counts_the_period_and_all_records(tmp_path):
    site = _site(tmp_path, _docs())
    page = run_page(site, DAY)
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    rows = _item_rows(page["tree"])
    first = rows[0]
    assert _row_label(first) == LABEL
    labels = [_row_label(tr) for tr in rows]
    assert labels.count(LABEL) == 1 and labels.index("Partial cost") > 0 and labels.index("Unknown cost") > 0
    n, period_kinds = _expected(site, "2026-10-03")
    m, all_kinds = _expected(site)
    # the input holds each kind, one record of two kinds, and incomplete records outside the day
    assert all(k > 0 for k in all_kinds) and sum(all_kinds) > m and m > n > 0
    assert sum(period_kinds) > n                 # the day's record of two kinds counts once in n
    own, note = _count_and_note(first)
    assert own == f"{n} in this period {DOT} {m} in all records"
    assert note is not None and note["tag"] == "div" and not note["hidden"]
    assert text_of(note) == _note_text(period_kinds)
    # the period's count is the Trust complete-cost line's left-out count (records less complete ones)
    records = page["overview"]["trust"]["records"]
    assert page["overview"]["trust"]["incomplete_records"] == n
    trust_line = next(text_of(li) for li in walk(page["tree"])
                      if li.get("tag") == "li" and text_of(li).startswith("Records with a complete cost:"))
    assert trust_line.startswith(f"Records with a complete cost: {records - n} of {records} ")
    # the money cells are empty
    assert [text_of(c) for c in first["children"][2:]] == ["", "", ""]


def test_page_with_every_record_the_period_and_all_records_agree(tmp_path):
    site = _site(tmp_path, _docs())
    page = run_page(site, {"mode": "all"})
    assert page["error"] is None
    m, kinds = _expected(site)
    own, note = _count_and_note(_item_rows(page["tree"])[0])
    assert own == f"{m} in this period {DOT} {m} in all records"
    assert text_of(note) == _note_text(kinds)
    assert page["overview"]["trust"]["incomplete_records"] == m


def test_page_the_row_follows_the_period_when_it_changes(tmp_path):
    site = _site(tmp_path, _docs())
    page = run_page(site, [{"mode": "all"}, DAY])
    n, kinds = _expected(site, "2026-10-03")
    m, _ = _expected(site)
    own, note = _count_and_note(_item_rows(page["tree"])[0])
    assert own == f"{n} in this period {DOT} {m} in all records"
    assert text_of(note) == _note_text(kinds)


def test_page_no_incomplete_record_shows_zero_and_zero(tmp_path):
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p1"], **at("10-01")),
            rec(cost_usd=2.0, cost_basis="api-equivalent", **at("10-02"))]
    page = run_page(site_for(tmp_path, docs))
    assert page["error"] is None
    first = _item_rows(page["tree"])[0]
    assert _row_label(first) == LABEL
    own, note = _count_and_note(first)
    assert own == f"0 in this period {DOT} 0 in all records"
    assert text_of(note) == _note_text([0, 0, 0, 0])


def test_page_a_refused_period_still_counts_all_records(tmp_path):
    site = _site(tmp_path, _docs())
    page = run_page(site, {"mode": "custom", "from": "2026-10-10", "to": "2026-10-01"})
    assert page["error"] is None
    m, _ = _expected(site)
    own, note = _count_and_note(_item_rows(page["tree"])[0])
    assert own == f"no valid period {DOT} {m} in all records"
    assert note is None or (note["hidden"] and text_of(note) == "")


# ---------------------------------------------------------------- the Trust link and the ways back

UP = chr(0x2191)
ROW_ID = "health-incomplete"


def _backlinks(tr):
    [back] = [c for c in tr["children"][0]["children"] if c.get("class") == "backlinks"]
    return back


def test_page_the_trust_complete_cost_line_links_to_the_row_and_the_row_links_back(tmp_path):
    page = run_page(_site(tmp_path, _docs()))
    assert page["error"] is None
    tree = page["tree"]
    assert unsafe_nodes(tree) == []
    [link] = [a for a in walk(tree) if a.get("tag") == "a"
              and text_of(a).startswith("Records with a complete cost:")]
    assert link["attrs"] == {"href": "#" + ROW_ID}
    [row] = [n for n in walk(tree) if "tag" in n and n["attrs"].get("id") == ROW_ID]
    assert row["tag"] == "tr" and row is _item_rows(tree)[0] and _row_label(row) == LABEL
    back = _backlinks(row)
    assert text_of(back) == UP + " Trust " + DOT + " " + UP + " Top"
    assert [a["attrs"] for a in walk(back) if a.get("tag") == "a"] == [
        {"href": "#trust", "aria-label": "Back to Trust"}, {"href": "#top", "aria-label": "Back to Top"}]
    # the other Trust lines keep their rows
    hrefs = [a["attrs"]["href"] for a in walk(tree) if a.get("tag") == "a"
             and text_of(a).startswith(("Records tagged", "Metered cost tagged", "API-Equivalent value tagged",
                                        "Records file:"))]
    assert hrefs == ["#health-untagged"] * 3 + ["#health-problems"]


def test_page_with_a_refused_period_the_row_keeps_only_its_way_to_the_top(tmp_path):
    page = run_page(_site(tmp_path, _docs()), {"mode": "custom", "from": "2026-10-10", "to": "2026-10-01"})
    assert page["error"] is None
    [row] = [n for n in walk(page["tree"]) if "tag" in n and n["attrs"].get("id") == ROW_ID]
    assert text_of(_backlinks(row)) == UP + " Top"
