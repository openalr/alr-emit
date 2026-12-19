"""Conformance for the breakdown: its groups equal ``alr summary --json``, and the totals agree.

Two readers of the same data document are compared. ``py_groups`` is the oracle: plain
Python over the dense columns, with money added as exact integers (no engine code, no
page code). The page's own pivot is compared with it exactly. The oracle is itself compared
with the engine where the viewer groups the same way (``summary --by`` day, model, harness,
agent, tag and the reserved keys, which also hold against the tag row ``key:value``, the
shares read on both; week and month against the engine's day rows added), so the page is tied to the
engine through it, and directly where the engine groups the dimension.
"""

from __future__ import annotations

import datetime
import json
import math
from fractions import Fraction

import pytest

from alr_emit.record import TOKEN_KEYS

# every dimension of the page, with how a row's group labels are read from the dense document
DICT_DIMS = {"credential": "credential", "agent": "agent", "model": "model", "provider": "provider",
             "harness": "harness", "harness_version": "harness_version", "task_class": "task_class",
             "outcome": "outcome", "session": "session"}
RESERVED_DIMS = ("project", "task", "client", "cost_center", "work_type")
TIME_DIMS = ("day", "week", "month")
ALL_DIMS = (*RESERVED_DIMS, *DICT_DIMS, "tag", *TIME_DIMS)
# the dimensions ``alr summary --by`` groups under the page's own labels (the reserved keys are
# compared through ``reserved_label``; the rest are named in the report, not compared with it)
ENGINE_DIMS = ("day", "model", "harness", "agent", "tag")
SPECIAL = ("(none)", "(untagged)", "(ambiguous)", "(total)")
BASES = ("metered", "api_equivalent", "unstated")
ENGINE_BASIS = {"metered": "metered", "api_equivalent": "api-equivalent", "unstated": "unstated"}
MONEY = (*BASES, "estimate")


def nano(usd: float) -> int:
    """A cost as whole nano-dollars: the double ``usd * 1e9`` rounded half toward +infinity."""
    return math.floor(Fraction(usd * 1e9) + Fraction(1, 2))


def text(value) -> str:
    """A value from the records as the page names it: quoted when it reads like an explicit row."""
    value = str(value)
    return json.dumps(value) if value == "" or value in SPECIAL else value


def monday(day: str) -> str:
    d = datetime.date.fromisoformat(day)
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def labels_of(doc, dim, i) -> list[str]:
    """The group labels row ``i`` is in for ``dim``."""
    c = doc["columns"]
    if dim in DICT_DIMS:
        code = c[DICT_DIMS[dim]][i]
        return ["(none)"] if code == -1 else [text(doc["dicts"][DICT_DIMS[dim]][code])]
    if dim in RESERVED_DIMS:
        code = c["rk_" + dim][i]
        if code == -1:
            return ["(untagged)"]
        return ["(ambiguous)"] if code == -2 else [text(doc["reserved_dicts"][dim][code])]
    if dim == "tag":
        tags = doc["tags"]
        held = [doc["tag_dict"][t] for t in tags["values"][tags["offsets"][i]:tags["offsets"][i + 1]]]
        return [text(t) for t in dict.fromkeys(held)] or ["(untagged)"]
    day = doc["dicts"]["day"][c["day"][i]]
    return [day if dim == "day" else (monday(day) if dim == "week" else day[:7])]


def rows_in(doc, frm, to, include_synthetic, filters=None) -> list[int]:
    """The rows in the period (and not synthetic unless asked) whose labels meet every filter.

    ``filters`` maps a dimension to the labels wanted; a row meets one when any of its labels
    in that dimension is among them.
    """
    days, col, synthetic = doc["dicts"]["day"], doc["columns"]["day"], doc["columns"]["synthetic"]
    wanted = {dim: set(labels) for dim, labels in (filters or {}).items()}
    return [i for i in range(doc["rows"])
            if (frm is None or frm <= days[col[i]] <= to) and (include_synthetic or not synthetic[i])
            and all(set(labels_of(doc, dim, i)) & labels for dim, labels in wanted.items())]


def figures_of(doc, rows, shares=False, reserved=False) -> dict:
    """The page's figures for ``rows``, summed in Python; money as exact integers (strings).

    ``shares``: the group is a tag row or a reserved key's row, so it reads the shares as the
    engine's rows do (``sh_add_<basis>`` is a known figure added, ``sh_take_<basis>`` comes off
    the sum). No other group, and no total, reads them. ``reserved``: the group's key holds a
    reserved key, so an added share that is a lower bound (``sh_partial``) makes its basis
    incomplete, as ``alr summary --by <key>`` marks it.
    """
    c = doc["columns"]
    out = {"records": len(rows), "tokens": {k: sum(c["tok_" + k][i] for i in rows) for k in TOKEN_KEYS}}
    for basis in BASES:
        known = [nano(c["cost_" + basis][i]) for i in rows if c["cost_" + basis][i] is not None]
        taken = 0
        if shares:
            known += [c["sh_add_" + basis][i] for i in rows if c["sh_add_" + basis][i] is not None]
            taken = sum(c["sh_take_" + basis][i] for i in rows if c["sh_take_" + basis][i] is not None)
        out[basis] = str(sum(known) - taken) if known else None
    # the rows the page names in its share notes: an added share that is an allocation, and a
    # carrier whose shares taken exceed its own cost past the tolerance (a negative remainder;
    # the engine decides it, and the page reads the sh_over column)
    out["allocated_shares"] = sum(
        1 for i in rows if shares and c["sh_alloc"][i] == 1
        and any(c["sh_add_" + b][i] is not None for b in BASES))
    out["over_share"] = sum(1 for i in rows if shares and c["sh_over"][i] == 1)
    est = [c["est_cost"][i] for i in rows if c["est_cost"][i] is not None]
    out["estimate"] = str(sum(nano(x) for x in est)) if est else None
    out["complete"] = {b: not any(c["inc_" + b][i] or (
        shares and reserved and c["sh_partial"][i] and c["sh_add_" + b][i] is not None)
        for i in rows) for b in BASES}
    out["estimate_lower_bound"] = any(c["est_lower"][i] for i in rows)
    out["unknown"] = sum(c["unknown"][i] for i in rows)
    # turns come from turn records (a turn_index); a row without one counts only when its
    # session holds no numbered turn at all (read over the whole document, not the period)
    numbered = {c["session"][i] for i in range(len(c["session"]))
                if c["turn_index"][i] is not None and c["session"][i] >= 0}
    # a row `alr turns` lists as ``sub`` (a child turn: the sub column, the engine's verdict) is not
    # counted
    turns = [c["turns"][i] for i in rows if c["turns"][i] is not None
             and c["sub"][i] != 1 and (
        c["turn_index"][i] is not None or c["session"][i] < 0 or c["session"][i] not in numbered)]
    wall = [c["wall_ms"][i] for i in rows if c["wall_ms"][i] is not None]
    grades = [c["grade"][i] for i in rows if c["grade"][i] is not None]
    out["turns"], out["wall_ms"] = (sum(turns) if turns else None), (sum(wall) if wall else None)
    out["graded"], out["grade_sum"] = len(grades), (sum(grades) if grades else None)
    return out


def py_groups(doc, dims, frm=None, to=None, include_synthetic=False, filters=None) -> dict:
    """Row labels (a tuple, one per dimension) -> figures; a record is in every combination.

    A group of the tag dimension or of a reserved key (alone or with another) reads the shares;
    no other group does.
    """
    members: dict[tuple, list[int]] = {}
    for i in rows_in(doc, frm, to, include_synthetic, filters):
        combos: list[tuple] = [()]
        for dim in dims:
            combos = [(*prefix, label) for prefix in combos for label in labels_of(doc, dim, i)]
        for combo in combos:
            members.setdefault(combo, []).append(i)
    shares = reads_shares(dims)
    reserved = any(dim in RESERVED_DIMS for dim in dims)
    return {key: figures_of(doc, rows, shares, reserved) for key, rows in members.items()}


# the dimensions whose groups read the shares: the tag rows and the reserved keys
SHARE_DIMS = ("tag", *RESERVED_DIMS)


def reads_shares(dims) -> bool:
    """Whether a group of ``dims`` (one dimension or several) reads the shares."""
    return any(dim in SHARE_DIMS for dim in dims)


def assert_figures_equal(got, want, where):
    """The page's figures equal the oracle's, exactly (money is an integer string)."""
    for key in ("records", "tokens", "estimate_lower_bound", "complete", "unknown", "turns", "wall_ms",
                "graded", "grade_sum", "allocated_shares", "over_share", *MONEY):
        assert got[key] == want[key], (where, key, got[key], want[key])
    assert got["tokens_unsafe"] == [], (where, "tokens_unsafe")


def tolerance(rows_known: int) -> float:
    """Each row's cost is rounded once to a nano-dollar (at most half a nano-dollar off)."""
    return 1e-9 + 0.5e-9 * rows_known


def money_usd(value) -> float | None:
    return None if value is None else int(value) / 1e9


def assert_close(got_usd, want_usd, where, rows):
    if want_usd is None:
        assert got_usd is None, where
    else:
        assert got_usd is not None, where
        assert got_usd == pytest.approx(want_usd, rel=1e-9, abs=tolerance(rows)), where


def assert_matches_engine_row(got, row, where):
    """A group's figures (page or oracle shape) equal one row of ``alr summary --json``."""
    assert got["records"] == row["records"], (where, "records")
    assert got["tokens"] == row["tokens"], (where, "tokens")
    for basis in BASES:
        fig = row["reported"].get(ENGINE_BASIS[basis])
        want = None if fig is None else fig["cost_usd"]
        assert_close(money_usd(got[basis]), want, (where, basis), got["records"])
        assert got["complete"][basis] == (True if fig is None else fig["complete"]), (where, basis, "complete")
    assert got["unknown"] == row["unknown_cost_records"], (where, "unknown")
    est = row["estimate"]
    assert_close(money_usd(got["estimate"]) or 0.0, est["cost_usd"] or 0.0, (where, "estimate"), got["records"])
    assert got["estimate_lower_bound"] == est["lower_bound"], (where, "lower bound")


def week_month_rows(day_summary, dim):
    """The engine's day rows added into weeks (Monday) or months: label -> a summary-row-shaped dict."""
    out: dict[str, dict] = {}
    for row in day_summary["rows"]:
        label = monday(row["key"]) if dim == "week" else row["key"][:7]
        acc = out.setdefault(label, {"records": 0, "tokens": {k: 0 for k in TOKEN_KEYS}, "reported": {},
                                     "unknown_cost_records": 0,
                                     "estimate": {"cost_usd": 0.0, "lower_bound": False}})
        acc["records"] += row["records"]
        for k in TOKEN_KEYS:
            acc["tokens"][k] += row["tokens"][k]
        for name, fig in row["reported"].items():
            got = acc["reported"].setdefault(name, {"cost_usd": None, "complete": True})
            got["complete"] = got["complete"] and fig["complete"]
            if fig["cost_usd"] is not None:
                got["cost_usd"] = (got["cost_usd"] or 0.0) + fig["cost_usd"]
        acc["unknown_cost_records"] += row["unknown_cost_records"]
        acc["estimate"]["cost_usd"] += row["estimate"]["cost_usd"] or 0.0
        acc["estimate"]["lower_bound"] = acc["estimate"]["lower_bound"] or row["estimate"]["lower_bound"]
    return out


def reserved_label(key: str) -> str:
    """The page's label of a row of ``alr summary --by <reserved key>``: the engine's ``(none)``
    is the page's ``(untagged)``, ``(ambiguous)`` is itself, and a value is named as the page
    names it (``text``: the empty value is ``""``)."""
    if key == "(none)":
        return "(untagged)"
    return key if key == "(ambiguous)" else text(key)


def reserved_engine_equality(doc, dim, groups, summary, where):
    """A reserved key's groups EQUAL ``alr summary --by <dim> --json`` (``summary``), row for row:
    every value row, the ``(ambiguous)`` row and the no-value row, per basis, with the shares
    read on both sides. Returns the number of rows compared."""
    want = {reserved_label(r["key"]): r for r in summary["rows"]}
    assert len(want) == len(summary["rows"]), (where, dim, "two engine rows, one label")
    assert {k[0] for k in groups} == set(want), (where, dim, "groups")
    for label, row in want.items():
        assert_matches_engine_row(groups[(label,)], row, (where, dim, label))
    return len(want)


def reserved_engine_relation(doc, dim, groups, tag_summary, where):
    """The second check (the tag-row relation; the first is ``reserved_engine_equality``).

    A reserved key's value row equals the engine's tag row ``key:value``, and its ``(ambiguous)``
    row equals the engine's ``key:(ambiguous)``: the engine books an ambiguous record there, once,
    and never in the row of either value it holds. A reserved key moves the shares as the tag
    rows do, so ``tag_summary`` is the engine's tag rows as they are, shares read.
    """
    by_tag = {r["key"]: r for r in tag_summary["rows"]}
    values = doc["reserved_dicts"][dim]
    engine_keys = {k for k in by_tag if k.startswith(dim + ":")}
    seen = set()
    for (label,) in groups:
        if label == "(untagged)":
            continue
        if label == "(ambiguous)":
            key, code = f"{dim}:(ambiguous)", -2
        else:
            code = next(j for j, v in enumerate(values) if text(v) == label)
            key = f"{dim}:{values[code]}"
        row = by_tag.get(key)
        assert row is not None, (where, dim, label)
        seen.add(key)
        assert_matches_engine_row(figures_of(doc, list(groups_members(doc, dim, code)), shares=True),
                                  row, (where, dim, label))
    assert seen == engine_keys, (where, dim, "engine rows")


def groups_members(doc, dim, code):
    """The rows whose ``rk_<dim>`` holds ``code`` (a value's index, or -2 for ambiguous)."""
    column = doc["columns"]["rk_" + dim]
    return (i for i in range(doc["rows"]) if column[i] == code)
