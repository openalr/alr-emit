"""``--redact`` on the Quality and About screens: no raw project, agent or tag value, no input name."""

from __future__ import annotations

import re

import pytest
from dashboard_page_support import (
    rec,
    require_node,
    run,
    run_page,
    text_of,
    walk,
    write_jsonl,
)
from dashboard_quality_support import (
    at,
    build_details_section,
    quality_page,
    quality_section,
    quality_tables,
)

from alr_emit.amendments import build_grade

SECRETS = ["qzx-alice", "qzx-bob", "qzx-proj-one", "qzx-proj-two", "qzx-team", "qzx-free", "qzx-private-dir",
           "qzx-notes", "qzx-session", "qzx-cred"]


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def docs():
    return [
        rec(request_id="r1", agent_id="agent-qzx-alice", model="model-a", session_id="qzx-session",
            credential={"label": "qzx-cred"}, tags=["project:qzx-proj-one", "team:qzx-team", "qzx-free"],
            cost_usd=1.0, cost_basis="metered", **at("10-01")),
        rec(request_id="r2", agent_id="agent-qzx-bob", model="model-b", tags=["project:qzx-proj-two"],
            cost_usd=2.0, cost_basis="api-equivalent", **at("10-02")),
        rec(request_id="r3", agent_id="agent-qzx-bob", model="model-a", tags=["project:qzx-proj-one"],
            cost_usd=0.5, cost_basis="metered", **at("10-03")),
        build_grade(request_id="r1", grade=4, grader="qzx-bob", graded_at="2026-10-20T00:00:00Z"),
    ]


@pytest.fixture
def builds(tmp_path):
    private = tmp_path / "qzx-private-dir"
    private.mkdir()
    files = [write_jsonl(private / "qzx-notes.jsonl", docs())]
    plain, red = tmp_path / "plain", tmp_path / "red"
    assert run("dashboard", "--out", plain, "--tz", "utc", *files)[0] == 0
    assert run("dashboard", "--out", red, "--tz", "utc", "--redact", *files)[0] == 0
    return plain, red


def everything(tree):
    """Every text and every attribute value of the page."""
    out = []
    for node in walk(tree):
        if "text" in node:
            out.append(node["text"])
        out.extend(node.get("attrs", {}).values())
    return "\n".join(out)


def test_the_plain_build_shows_the_values_so_the_search_below_proves_something(builds):
    plain, _ = builds
    shown = everything(quality_page(plain)["tree"]).lower()
    for secret in ("qzx-alice", "qzx-bob", "qzx-proj-one", "qzx-proj-two", "qzx-private-dir", "qzx-notes"):
        assert secret in shown, secret


def test_no_raw_project_agent_or_tag_value_appears_on_the_page_of_a_redacted_build(builds):
    _, red = builds
    page = quality_page(red)
    shown = everything(page["tree"]).lower()
    for secret in SECRETS:
        assert secret not in shown, secret
    assert "qzx" not in shown


def test_quality_and_build_details_show_tokens_for_names_and_the_same_figures(builds):
    plain, red = builds
    mine, theirs = quality_page(red), quality_page(plain)
    for dim, pattern in (("agent", r"agent_[0-9a-f]{12,}"), ("project", r"val_[0-9a-f]{12,}")):
        names = [r[0] for r in quality_tables(mine["tree"])[f"Quality by {dim}: summary"][1:-1]]
        assert len(names) == 2 and all(re.fullmatch(pattern, n) for n in names), names
    # the redacted page has the plain page's figures: only the names differ
    for name, rows in quality_tables(mine["tree"]).items():
        assert [r[1:] for r in rows] == [r[1:] for r in quality_tables(theirs["tree"])[name]], name
    assert quality_tables(mine["tree"])["Cost against grade, all records"] == \
        quality_tables(theirs["tree"])["Cost against grade, all records"]
    about = text_of(build_details_section(mine["tree"]))
    assert "qzx" not in about.lower()


def test_build_details_of_a_redacted_build_names_no_input_and_no_hash_of_one(builds):
    plain, red = builds
    sha = [n for n in walk(build_details_section(quality_page(plain)["tree"])) if n.get("tag") == "td"
           and re.fullmatch(r"[0-9a-f]{64}", text_of(n))]
    assert len(sha) == 1
    page = quality_page(red)
    assert sha[0]["children"][0]["text"] not in everything(page["tree"])
    inputs = [text_of(n) for n in walk(build_details_section(page["tree"])) if n.get("tag") in ("th", "td")]
    assert any(t.startswith("file_") for t in inputs)


def test_every_screen_of_the_redacted_page_still_runs(builds):
    _, red = builds
    page = run_page(red)
    assert page["error"] is None
    assert quality_section(page["tree"]) is not None
