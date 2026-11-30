"""The Data health screen's required-tag items: "Spend missing <key>:" beside the other items."""

from __future__ import annotations

import pytest
from dashboard_page_support import (
    build_site,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    texts,
    unsafe_nodes,
    walk,
)
from test_dashboard_required_tags import configure


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def health_table(tree):
    for table in tables(tree):
        rows = rows_of(table)
        if rows and rows[0][0] == "Item":
            return rows
    raise AssertionError("no Data health item table")


def lines():
    """Big tagged spend with no task, small untagged spend, one record with both keys."""
    return [
        rec(cost_usd=9.0, cost_basis="metered", tags=["project:p"]),
        rec(cost_usd=1.0, cost_basis="api-equivalent", tags=["project:p"],
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z"),
        rec(cost_usd=0.5, cost_basis="metered",
            finished_at="2026-10-03T12:00:00Z", emitted_at="2026-10-03T12:00:01Z"),
        rec(cost_usd=2.0, cost_basis="metered", tags=["project:p", "task:t"],
            finished_at="2026-10-04T12:00:00Z", emitted_at="2026-10-04T12:00:01Z"),
    ]


def test_each_missing_key_is_an_item_placed_by_spend_with_its_count_and_dollars(
        tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["task", "client"]\n')
    page = run_page(build_site(tmp_path, lines()),
                    calls=[{"fn": "healthItems", "arg": None}])
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    rows = health_table(page["tree"])[1:]
    by_label = {row[0]: row for row in rows}
    # task is missed by three records (9.5 metered, 1.0 api-equivalent); client by all four.
    assert by_label["Spend missing task:"][1:] == ["3", "$9.50", "$1.00", "n/a"]
    assert by_label["Spend missing client:"][1:] == ["4", "$11.50", "$1.00", "n/a"]
    labels = [row[0] for row in rows]
    # Spend at stake orders them with the other items: client (12.5) > task (10.5) > untagged (0.5).
    assert labels.index("Spend missing client:") < labels.index("Spend missing task:") \
        < labels.index("Untagged spend (no project)")
    # "Incomplete cost" comes first, before the items healthItems orders by spend at stake
    assert labels[0] == "Incomplete cost"
    assert [item["label"] for item in page["calls"][0]] == labels[1:]


def test_a_key_no_record_misses_shows_nothing(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["project", "task"]\n')
    docs = [rec(cost_usd=1.0, cost_basis="metered", tags=["project:p"])]
    page = run_page(build_site(tmp_path, docs))
    labels = [row[0] for row in health_table(page["tree"])[1:]]
    assert "Spend missing task:" in labels
    assert "Spend missing project:" not in labels


def test_no_configured_keys_means_nothing_at_all(tmp_path):
    page = run_page(build_site(tmp_path, lines()))
    shown = " ".join(texts(page["tree"])).lower()
    assert "spend missing" not in shown
    assert "required" not in shown


def test_an_unreadable_config_is_a_stderr_note_and_nothing_on_the_screen(
        tmp_path, monkeypatch, capsys):
    configure(monkeypatch, tmp_path, "required_tags = [\n")
    page = run_page(build_site(tmp_path, lines()))
    assert "required_tags not checked" in capsys.readouterr().err
    assert "spend missing" not in " ".join(texts(page["tree"])).lower()


def test_a_hostile_key_is_text_only(tmp_path, monkeypatch):
    hostile = "<img src=x onerror=alert(1)>"
    configure(monkeypatch, tmp_path, f'required_tags = ["{hostile}"]\n')
    page = run_page(build_site(tmp_path, lines()))
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    assert f"Spend missing {hostile}:" in texts(page["tree"])
    assert not any(n.get("tag") in ("img", "script") for n in walk(page["tree"]))


def test_redaction_shows_the_key_names_and_the_same_figures(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, 'required_tags = ["task"]\n')
    plain = run_page(build_site(tmp_path, lines(), "plain"))
    red = run_page(build_site(tmp_path, lines(), "red", "--redact"))
    row = [r for r in health_table(red["tree"])[1:] if r[0] == "Spend missing task:"]
    assert row == [r for r in health_table(plain["tree"])[1:] if r[0] == "Spend missing task:"]
    assert row and row[0][1] == "3"
