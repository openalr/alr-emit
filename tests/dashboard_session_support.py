"""Shared helpers for the session list and drill-down tests: records, sections, the oracle's reading."""

from __future__ import annotations

from dashboard_page_support import heading_text, rec, rows_of, run_page, tables, text_of, walk


def at(day, hour=12, minute=0):
    return {"finished_at": f"2026-{day}T{hour:02d}:{minute:02d}:00Z",
            "emitted_at": f"2026-{day}T{hour:02d}:{minute:02d}:01Z"}


def session_docs():
    """Sessions over three days: two bases, an unknown cost, a synthetic record, a record with no session."""
    return [
        rec(request_id="a1", session_id="sess-one", agent_id="agent-1", harness="cli-a", model="model-a",
            cost_usd=0.25, cost_basis="metered", turns=2, tags=["project:p1"], **at("10-01")),
        rec(request_id="a2", session_id="sess-one", agent_id="agent-2", harness="cli-b", model="model-b",
            cost_usd=1.5, cost_basis="api-equivalent", turns=3, tags=["project:p1", "docs"], **at("10-02")),
        rec(request_id="a3", session_id="sess-one", agent_id="agent-1", harness="cli-a", model="model-a",
            synthetic=True, cost_usd=9.0, cost_basis="metered", turns=1, **at("10-02", 13)),
        rec(request_id="b1", session_id="sess-two", agent_id="agent-3", harness="cli-a", model="model-b",
            turns=4, **at("10-03")),
        rec(request_id="b2", session_id="sess-two", agent_id="agent-3", harness="cli-a", model="model-b",
            cost_usd=0.5, **at("10-03", 14)),
        rec(request_id="c1", agent_id="agent-4", harness="cli-c", model=None, cost_usd=0.125,
            cost_basis="metered", **at("10-04")),
    ]


def section_named(tree, name):
    return next(n for n in walk(tree) if n.get("tag") == "section" and n["children"]
                and heading_text(n["children"][0]) == name)


def sessions_section(tree):
    return section_named(tree, "Sessions")


def drill_section(tree):
    return section_named(tree, "Session Drill-Down")


def section_table(section):
    return rows_of(tables(section)[0])


def links_in(section):
    # the drill-down links only, not the heading's way back to the top
    return [(text_of(n), n["attrs"]["href"]) for n in walk(section) if n.get("tag") == "a"
            and n["class"] != "totop"]


def sessions_page(site, *actions, fragment=""):
    page = run_page(site, None, actions=list(actions) or None, fragment=fragment)
    assert page["error"] is None, page["error"]
    return page


def epoch(day, hour=12, minute=0):
    import datetime
    return int(datetime.datetime(2026, int(day[:2]), int(day[3:]), hour, minute, tzinfo=datetime.timezone.utc).timestamp())


def row_at(doc, day, hour=12, minute=0):
    """The row of the one record finished at this minute, in the document's own order."""
    column = doc["columns"]["finished_s"]
    found = [i for i, s in enumerate(column) if s == epoch(day, hour, minute)]
    assert len(found) == 1, (day, hour, minute, found)
    return found[0]


def drill_docs():
    """A session record with turns that report their cost in it, subagents, and records with odd parents."""
    def mk(minute, rid, **kw):
        base = dict(request_id=rid, session_id="run-1", agent_id="agent-1", harness="cli-a",
                    model="model-a", tokens={"input": 100, "output": 20}, **at("10-01", 12, minute))
        base.update(kw)
        return rec(**base)
    return [
        mk(0, "p", turns=3, cost_usd=3.0, cost_basis="metered", tokens={}, tags=["project:p1"]),
        mk(10, "t2", turn_index=3, parent_request_id="p", parent_inclusion="cost_in_parent", outcome="interrupted",
           tags=["step:two", "project:p1"], tokens={"input": 200, "output": 40}),
        mk(11, "t1", turn_index=2, parent_request_id="p", parent_inclusion="cost_in_parent",
           tags=["step:one"], tokens={"input": 100, "output": 20, "cache_read": 50}),
        mk(12, "t0", turn_index=1, parent_request_id="p", parent_inclusion="cost_in_parent"),
        mk(13, "sub-a", parent_request_id="t1", parent_inclusion="included_in_parent", cost_usd=0.3,
           cost_basis="api-equivalent", agent_id="agent-sub"),
        mk(14, "sub-b", parent_request_id="t2", parent_inclusion="separate", cost_usd=0.5, cost_basis="metered",
           tokens={"input": 7, "output": 3, "reasoning": 2}, agent_id="agent-sub"),
        mk(15, "orphan", parent_request_id="not-in-the-input", cost_usd=0.0625, cost_basis="metered"),
        mk(16, "elsewhere", parent_request_id="y1", cost_usd=0.125, cost_basis="metered"),
        mk(20, "y1", session_id="run-2", cost_usd=1.0, cost_basis="metered"),
        mk(21, "y2", session_id="run-2", parent_request_id="p", cost_usd=0.5, cost_basis="api-equivalent"),
        mk(30, "l1", session_id="run-3", parent_request_id="l2", cost_usd=0.25, cost_basis="metered"),
        mk(31, "l2", session_id="run-3", parent_request_id="l1", cost_usd=0.25, cost_basis="metered"),
        mk(32, "selfish", session_id="run-3", parent_request_id="selfish", cost_usd=0.25, cost_basis="metered"),
    ]


def code_of_session(doc, name):
    return doc["dicts"]["session"].index(name)


def engine_session_rows(paths, include_synthetic, price_book=None):
    """The engine's own figures for each session: session id (None: no session) -> a ``summary --json`` row.

    The engine groups only by day, model, harness, agent and tag, so a session's row is made by
    folding the session's current records through the engine's own per-record rule.
    """
    from alr_emit.viewer.corpus import load
    from alr_emit.viewer.pricebook import load_price_book
    from alr_emit.viewer.summary import Row, _add, reported_sessions
    corpus = load(paths)
    book = load_price_book(price_book)
    records = corpus.current_records(include_synthetic=include_synthetic)
    covered = reported_sessions(corpus, records)
    rows: dict = {}
    for record in records:
        key = record.get("session_id") or None
        _add(rows.setdefault(key, Row(key or "")), record, corpus, book, covered)
    return {key: row.as_dict() for key, row in rows.items()}


def period_actions(spec):
    """Control operations that set the Sessions period to ``spec`` (a period spec of the Overview)."""
    out = [{"ctl": "sessions-mode", "set": spec["mode"]}]
    for key in ("anchor", "from", "to"):
        if key in spec:
            out.append({"ctl": f"sessions-{key}", "set": spec[key]})
    return out
