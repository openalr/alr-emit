"""Shared helpers for the Quality and Build Details tests: graded records, the engine's reading, sections."""

from __future__ import annotations

from dashboard_page_support import (
    heading_text,
    rec,
    rows_of,
    run_page,
    tables,
    text_of,
    walk,
    write_jsonl,
)
from dashboard_pivot_conformance import text

from alr_emit.amendments import build_grade
from alr_emit.viewer.corpus import load
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.resolve import AMBIGUOUS, reserved_tags
from alr_emit.viewer.summary import Row, _add, reported_sessions, share_plan

DIMS = ("project", "agent", "model")
BUCKETS = ("1", "2", "3", "4", "5", "u")
NONE = "(none)"


def at(day, hour=12):
    return {"finished_at": f"2026-{day}T{hour:02d}:00:00Z", "emitted_at": f"2026-{day}T{hour:02d}:00:01Z"}


def quality_docs():
    """Graded and ungraded records of two projects, three agents and two models, in every basis.

    Holds a regrade (the later grade wins), an unknown cost, a partial cost, an unstated basis, a
    record with two projects (ambiguous), one with none, one with no model, and a synthetic record.
    """
    def grade(request_id, value, hour, **kw):
        return build_grade(request_id=request_id, grade=value, grader="grader-a",
                           graded_at=f"2026-10-20T{hour:02d}:00:00Z", **kw)
    return [
        rec(request_id="q1", agent_id="agent-1", model="model-a", tags=["project:p1"], cost_usd=0.25,
            cost_basis="metered", **at("10-01")),
        rec(request_id="q2", agent_id="agent-1", model="model-b", tags=["project:p1"], cost_usd=1.5,
            cost_basis="api-equivalent", **at("10-02")),
        rec(request_id="q3", agent_id="agent-2", model="model-a", tags=["project:p2"], cost_usd=0.5,
            **at("10-02", 13)),
        rec(request_id="q4", agent_id="agent-2", model="model-b", tags=["project:p2"], **at("10-03")),
        rec(request_id="q5", agent_id="agent-3", model="model-a", tags=["project:p1", "project:p2"],
            cost_usd=0.75, cost_basis="metered", **at("10-03", 13)),
        rec(request_id="q6", agent_id="agent-3", model=None, cost_usd=0.125, cost_basis="api-equivalent",
            **at("10-04")),
        rec(request_id="q7", agent_id="agent-1", model="model-a", tags=["project:p1"], cost_usd=0.0625,
            cost_basis="metered", cost_is_partial=True, **at("10-04", 13)),
        rec(request_id="q8", agent_id="agent-1", model="model-b", tags=["project:p2"], cost_usd=2.0,
            cost_basis="metered", **at("10-05")),
        rec(request_id="q9", agent_id="agent-9", model="model-z", tags=["project:p3"], synthetic=True,
            cost_usd=9.0, cost_basis="metered", **at("10-05", 13)),
        grade("q1", 5, 1),
        grade("q2", 2, 1), grade("q2", 4, 2),
        grade("q4", 3, 1),
        grade("q5", 1, 1),
        grade("q7", 5, 1),
        grade("q9", 1, 1),
    ]


def quality_files(tmp_path, docs=None, name="quality"):
    return [write_jsonl(tmp_path / f"{name}.jsonl", docs if docs is not None else quality_docs())]


def label_of(value):
    """The label the page gives a value of the records (an empty or missing one is ``(none)``)."""
    return NONE if value is None or value == "" else text(value)


def engine_quality(paths, include_synthetic, price_book=None):
    """The engine's own figures: dimension -> label -> bucket (a grade 1..5, ``u`` ungraded, ``all``) -> row.

    Each record is folded through the engine's per-record rule (``summary._add``, the function
    ``alr summary`` folds every row with) into the row of its project, agent and model and of its
    grade (a project row moves the turns' shares, as ``alr summary --by project`` does); the grade
    is the engine's latest grade for the request. Rows are the engine's
    ``as_dict`` shape, so ``assert_matches_engine_row`` reads them.
    """
    corpus = load(list(paths))
    book = load_price_book(price_book)
    records = corpus.current_records(include_synthetic=include_synthetic)
    covered = reported_sessions(corpus, records)
    plan = share_plan(corpus, records)
    folded: dict = {d: {} for d in DIMS}
    everything: dict = {}
    for record in records:
        held = corpus.latest_grade.get(record["request_id"])
        bucket = "u" if held is None else str(held["grade"])
        project = reserved_tags(corpus.tags.get(record["alr_id"]) or []).reserved.get("project")
        names = {
            "project": "(ambiguous)" if project is AMBIGUOUS else ("(untagged)" if project is None else text(project)),
            "agent": label_of(record.get("agent_id")),
            "model": label_of(record.get("model")),
        }
        for dim in DIMS:
            slot = folded[dim].setdefault(names[dim], {})
            for part in ("all", bucket):
                # a project (a reserved key) moves the turns' shares, as ``alr summary --by
                # project`` does; agent and model read none
                _add(slot.setdefault(part, Row(names[dim])), record, corpus, book, covered,
                     plan if dim == "project" else None, reserved_row=dim == "project")
        for part in ("all", bucket):
            _add(everything.setdefault(part, Row("")), record, corpus, book, covered)
    out = {d: {label: {part: row.as_dict() for part, row in slot.items()} for label, slot in groups.items()}
           for d, groups in folded.items()}
    out["total"] = {part: row.as_dict() for part, row in everything.items()}
    return out


# ---------------------------------------------------------------- the screens on the fake page

def section_named(tree, name):
    return next(n for n in walk(tree) if n.get("tag") == "section" and n["children"]
                and heading_text(n["children"][0]) == name)


def quality_section(tree):
    return section_named(tree, "Quality")


def build_details_section(tree):
    """The page's one Build Details disclosure (it holds what the About screen used to)."""
    (box,) = [n for n in walk(tree) if n.get("tag") == "details" and n["children"]
              and heading_text(n["children"][0]) == "Build Details"]
    return box


def quality_tables(tree):
    """The tables of the Quality section by their fixed names (the label of the wrapper that holds them)."""
    section = quality_section(tree)
    out = {}
    for node in walk(section):
        if node.get("tag") == "div" and node["attrs"].get("role") == "region":
            out[node["attrs"]["aria-label"]] = rows_of(tables(node)[0])
    return out


def quality_page(site, **kw):
    page = run_page(site, **kw)
    assert page["error"] is None, page["error"]
    return page


def called(site, fn, **kw):
    """What the page's ``ALR_DASH.<fn>`` returns, from a run of the page."""
    page = run_page(site, calls=[{"fn": fn, "arg": None}], **kw)
    assert page["error"] is None, page["error"]
    return page["calls"][0]
