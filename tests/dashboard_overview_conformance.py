"""Conformance for the Overview: its figures for a period equal ``alr summary --json`` for the same files.

The engine has no period option, so the expected figures for a period are the engine's own
per-day rows (``summary --by day``) added over the period's days; a day row is the engine's
figure for that day, in the same time zone as the document. Two readers are compared with it:
the Python decode here (``py_overview``: sums over the dense columns, no engine code) and the
page's own code (the overview object the node harness reports).
"""

from __future__ import annotations

import calendar
import datetime

import pytest
from dashboard_conformance import _add, _new, engine_summary

from alr_emit.dashboard.builder import NULL
from alr_emit.record import TOKEN_KEYS

BASES = (("metered", "metered"), ("api_equivalent", "api-equivalent"), ("unstated", "unstated"))


def period_days(day_rows, frm, to):
    return [r for r in day_rows if frm is None or frm <= r["key"] <= to]


def engine_period(day_summary, frm, to) -> dict:
    """The engine's figures for the days from ``frm`` to ``to`` (None: every day), added."""
    rows = period_days(day_summary["rows"], frm, to)
    out = {"records": 0, "tokens": {k: 0 for k in TOKEN_KEYS}, "reported": {}, "unknown": 0,
           "included": 0, "est": 0.0, "est_n": 0, "lower": False, "unpriced": 0}
    for row in rows:
        out["records"] += row["records"]
        for k in TOKEN_KEYS:
            out["tokens"][k] += row["tokens"][k]
        for name, fig in row["reported"].items():
            got = out["reported"].setdefault(name, {"cost": None, "records": 0, "complete": True})
            got["records"] += fig["records"]
            got["complete"] = got["complete"] and fig["complete"]
            if fig["cost_usd"] is not None:
                got["cost"] = (got["cost"] or 0.0) + fig["cost_usd"]
        out["unknown"] += row["unknown_cost_records"]
        out["included"] += row["included_in_parent_records"]
        est = row["estimate"]
        out["est"] += est["cost_usd"] or 0.0
        out["est_n"] += est["records"]
        out["lower"] = out["lower"] or est["lower_bound"]
        out["unpriced"] += est["unpriced_records"]
    return out


def assert_totals_equal(shown, want, where):
    """``shown`` has the page's ``totals`` shape; ``want`` is ``engine_period``'s result."""
    assert shown["records"] == want["records"], (where, "records")
    assert shown["tokens"] == want["tokens"], (where, "tokens")
    for key, name in BASES:
        got = shown["bases"][key]
        fig = want["reported"].get(name)
        if fig is None:
            assert got["records"] == 0 and got["cost"] is None, (where, name)
            continue
        assert got["records"] == fig["records"], (where, name, "records")
        assert got["complete"] == fig["complete"], (where, name, "complete")
        if fig["cost"] is None:
            assert got["cost"] is None, (where, name)
        else:
            assert got["cost"] == pytest.approx(fig["cost"], rel=1e-9, abs=1e-9), (where, name)
    assert shown["unknown"] == want["unknown"], (where, "unknown")
    assert shown["included"] == want["included"], (where, "included")
    est = shown["estimate"]
    assert (est["cost"] or 0.0) == pytest.approx(want["est"], rel=1e-9, abs=1e-9), (where, "estimate")
    assert est["records"] == want["est_n"], (where, "estimate records")
    assert est["lower_bound"] == want["lower"], (where, "lower bound")
    assert est["unpriced"] == want["unpriced"], (where, "unpriced")


def assert_trend_equal(shown, day_summary, frm, to, where):
    rows = period_days(day_summary["rows"], frm, to)
    assert shown["days"] == [r["key"] for r in rows], (where, "trend days")
    for series, name in (("metered", "metered"), ("api_equivalent", "api-equivalent")):
        for day, value, row in zip(shown["days"], shown[series], rows, strict=True):
            fig = row["reported"].get(name)
            want = None if fig is None else fig["cost_usd"]
            if want is None:
                assert value is None, (where, series, day)
            else:
                assert value == pytest.approx(want, rel=1e-9, abs=1e-9), (where, series, day)


# ---- the Python decode: sums over dense columns

def rows_in(doc, frm, to):
    days = doc["dicts"]["day"]
    col = doc["columns"]["day"]
    return [i for i in range(doc["rows"]) if frm is None or frm <= days[col[i]] <= to]


def py_overview(doc, frm, to) -> dict:
    """The Overview's figures for a period, from the dense columns, in the page's shape."""
    rows = rows_in(doc, frm, to)
    acc = _new()
    for i in rows:
        _add(acc, doc, i)
    names = {"metered": "metered", "api_equivalent": "api-equivalent", "unstated": "unstated"}
    bases = {}
    for key, name in names.items():
        fig = None
        for basis, f in acc["reported"].items():
            if {None: "unstated"}.get(basis, basis) == name:
                fig = f
        bases[key] = ({"cost": None, "records": 0, "complete": True} if fig is None else
                      {"cost": fig["cost"] if fig["known"] else None, "records": fig["records"],
                       "complete": fig["complete"]})
    c = doc["columns"]
    est_known = any(c["est_cost"][i] is not None for i in rows)
    totals = {
        "records": acc["records"], "tokens": acc["tokens"], "bases": bases,
        "unknown": acc["unknown"], "included": acc["included"],
        "estimate": {"cost": acc["est"] if est_known else None, "records": acc["est_n"],
                     "lower_bound": acc["lower"], "unpriced": acc["unpriced"]},
    }
    projects = {}
    for i in rows:
        code = c["rk_project"][i]
        key = (doc["reserved_dicts"]["project"][code] if code >= 0 else
               ("(ambiguous)" if code == -2 else "(none)"))
        entry = projects.setdefault(key, {"records": 0, "metered": None, "api_equivalent": None,
                                          "unstated": None})
        entry["records"] += 1
        for name in ("metered", "api_equivalent", "unstated"):
            value = c["cost_" + name][i]
            if value is not None:
                entry[name] = (entry[name] or 0.0) + value
            # a project reads the shares, as alr summary --by project does: a share added is a
            # known figure, a share taken comes off the sum
            added, taken = c["sh_add_" + name][i], c["sh_take_" + name][i]
            if added is not None:
                entry[name] = (entry[name] or 0.0) + added / 1e9
            if taken is not None:
                entry[name] = (entry[name] or 0.0) - taken / 1e9
    days = {}
    for i in rows:
        day = doc["dicts"]["day"][c["day"][i]]
        entry = days.setdefault(day, {"metered": None, "api_equivalent": None})
        for name in ("metered", "api_equivalent"):
            value = c["cost_" + name][i]
            if value is not None:
                entry[name] = (entry[name] or 0.0) + value
    untagged = projects.get("(none)", {})
    untagged_spend = {name: {"untagged": untagged.get(name), "of": bases[name]["cost"]}
                      for name in ("metered", "api_equivalent")}
    return {
        "totals": totals, "projects": projects,
        "trust": {"records": len(rows), "partial_records": sum(c["partial"][i] for i in rows),
                  "untagged_records": sum(1 for i in rows if c["rk_project"][i] == NULL),
                  "ambiguous_records": sum(1 for i in rows if c["rk_project"][i] == -2),
                  "untagged_spend": untagged_spend},
        "graded": {"records": sum(1 for i in rows if c["grade"][i] is not None), "of": len(rows)},
        "trend": {"days": sorted(days), "metered": [days[d]["metered"] for d in sorted(days)],
                  "api_equivalent": [days[d]["api_equivalent"] for d in sorted(days)]},
    }


def assert_untagged_spend_equal(got, want, where):
    """Each basis's untagged spend and its denominator; a basis never stands in for another."""
    assert set(got) == set(want) == {"metered", "api_equivalent"}, (where, "untagged spend bases")
    for name, fig in want.items():
        for part in ("untagged", "of"):
            a, b = got[name][part], fig[part]
            if b is None:
                assert a is None, (where, "untagged spend", name, part)
            else:
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (where, "untagged spend", name, part)


def page_projects(shown) -> dict:
    out = {}
    for g in shown:
        key = g["key"] if g["kind"] == "project" else ("(ambiguous)" if g["kind"] == "ambiguous" else "(none)")
        out[key] = {k: g[k] for k in ("records", "metered", "api_equivalent", "unstated")}
    return out


def assert_projects_equal(got, want, where):
    assert set(got) == set(want), (where, "project groups")
    for key, fig in want.items():
        assert got[key]["records"] == fig["records"], (where, key, "records")
        for name in ("metered", "api_equivalent", "unstated"):
            a, b = got[key][name], fig[name]
            if b is None:
                assert a is None, (where, key, name)
            else:
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (where, key, name)


def assert_projects_equal_the_engine(projects, project_summary, where):
    """Whole input: the projects (keyed as ``py_overview`` and ``page_projects`` key them: a
    value, ``(ambiguous)``, ``(none)``) EQUAL ``alr summary --by project --json``, row for row,
    records and each basis's cost; a basis the engine has no known figure of is ``None``."""
    want = {r["key"]: r for r in project_summary["rows"]}
    assert set(projects) == set(want), (where, "project groups against --by project")
    for key, row in want.items():
        got = projects[key]
        assert got["records"] == row["records"], (where, key, "records")
        for name, basis in (("metered", "metered"), ("api_equivalent", "api-equivalent"),
                            ("unstated", "unstated")):
            cost = row["reported"].get(basis, {}).get("cost_usd")
            if cost is None:
                assert got[name] is None, (where, key, name)
            else:
                assert got[name] == pytest.approx(cost, rel=1e-9, abs=1e-9), (where, key, name)


def assert_projects_match_the_engine(shown, tag_summary, where):
    """Whole input: a project's rows are the engine's tag row ``project:<value>``, and the
    ambiguous ones its ``project:(ambiguous)`` row (the engine books them there, once)."""
    by_tag = {r["key"]: r for r in tag_summary["rows"]}
    for g in shown:
        if g["kind"] == "none":
            continue
        key = "project:" + (g["key"] if g["kind"] == "project" else "(ambiguous)")
        row = by_tag.get(key)
        assert row is not None, (where, key)
        assert g["records"] == row["records"], (where, key)


# ---- periods

def dates_of(day_summary):
    return sorted(r["key"] for r in day_summary["rows"])


def periods_for(days):
    """A day, the week and the month holding other days, a custom span and the whole input.

    Each is ``(spec for the page, (first, last) worked out here with datetime)``.
    """
    if not days:
        return [({"mode": "all"}, (None, None))]
    mid = datetime.date.fromisoformat(days[len(days) // 2])
    last = datetime.date.fromisoformat(days[-1])
    monday = mid - datetime.timedelta(days=mid.weekday())
    month_end = calendar.monthrange(last.year, last.month)[1]
    return [
        ({"mode": "all"}, (None, None)),
        ({"mode": "day", "anchor": days[0]}, (days[0], days[0])),
        ({"mode": "week", "anchor": mid.isoformat()},
         (monday.isoformat(), (monday + datetime.timedelta(days=6)).isoformat())),
        ({"mode": "month", "anchor": last.isoformat()},
         (last.replace(day=1).isoformat(), last.replace(day=month_end).isoformat())),
        ({"mode": "custom", "from": days[0], "to": mid.isoformat()}, (days[0], mid.isoformat())),
    ]


def day_summary_of(paths, tz, include_synthetic, price_book):
    return engine_summary(paths, "day", tz, include_synthetic, price_book)
