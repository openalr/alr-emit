"""Earned value (SPEC §9.3), computed from the viewer engine's corpus: one report.

``report(corpus, as_of)`` is the one computation. ``alr ev`` prints it and the
dashboard data document carries it under ``ev`` as it is; nothing else computes
earned value. It reads only what the engine already resolved:

- plans and acceptances from ``Corpus.plans`` and ``Corpus.acceptances`` (the
  invalid ones are in ``Corpus.plan_problems`` and are never read here), held by
  key with ``plans.index`` (a resend is one document, a conflict is missing);
- the current records, synthetic ones left out, from ``Corpus.current_records``;
- each record's figures per basis from ``summary.contribution`` (the effective
  cost of SPEC §3.2.1, as ``alr summary`` books it: corrections applied, a child
  whose cost sits inside its parent books none);
- each record's project and task from ``resolve.reserved_tags`` of its effective
  tags (SPEC §3.3.1), as ``alr summary --by project`` reads them;
- the turn shares of each session from ``summary.share_plan`` over the same records
  (SPEC §2.2, §2.3 consumer reporting, §9.3 item 3): a ``cost_in_parent`` turn's
  share is AC of the turn's own project and task, and the session record's figure
  is its effective cost minus its turns' shares, so the AC of the session's own
  task holds the remainder; a share counts only in the basis its session holds,
  and only when the session record is held as of T. A session from an older
  emitter (no turn records, or turns with no share) is booked whole;
- the targets of each applied correction from ``Corpus.correction_targets``.

One entry per plan, that is per (project, cost_basis): the two bases of a
project are two entries, and no figure adds them (SPEC §9.1 Identity).

Numbers. Money is an exact decimal string: plan figures are summed with
``plans.figure_sum``; record figures are the decimal of each double as written
(``str``) summed exactly. A ratio (CPI, SPI, leverage) and a planned value
inside a task's span are not exact; each is rounded half-even to ``PLACES``
decimal places. The fraction of a span elapsed is computed in Decimal from
integer microseconds.

Words. A ratio whose divisor is zero is ``"undefined"`` (never infinite, never
0); a plan-level PV or SPI that SPEC §9.3 item 4 withholds is
``"unavailable"``; a stated-zero baseline's leverage is ``"no_human_effort"``.
These words are the report's (``--json``, the dashboard data); the text ``alr ev``
prints says ``n/a`` with the reason in place of ``"undefined"``.

A figure built over a null cost, or over a partial one (``cost_is_partial``, a
lower bound by SPEC §2.1), is marked: ``lower_bound`` on a spend, and
``cpi_upper_bound`` / ``leverage_upper_bound`` on a ratio over it. A partial
turn's share makes the spend it lands in a lower bound the same way.

A spend that holds turn shares says how they were obtained and what they did:
``share_allocation`` (``{method: shares}``, present only when an allocated share,
``cost_allocation`` such as ``token-weighted``, is in it: an allocation, not a
measurement) and ``over_share_sessions`` (present only when a session whose
turns' shares exceed its cost left its negative remainder in it, never clamped).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import (
    MAX_EMAX,
    MIN_EMIN,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import Any

from alr_emit import plans
from alr_emit.viewer import summary
from alr_emit.viewer.corpus import Corpus
from alr_emit.viewer.plan_cli import baseline_value, budget_total
from alr_emit.viewer.pricebook import PriceBook
from alr_emit.viewer.resolve import AMBIGUOUS, instant, reserved_tags

EV_VERSION = 1
# Decimal places of every figure that is not exact: a ratio, and a planned value inside a span.
PLACES = 6
UNDEFINED = "undefined"
UNAVAILABLE = "unavailable"
NO_HUMAN_EFFORT = "no_human_effort"
IN_FORCE = "in_force"
NOT_ISSUED = "not_issued"
# Basis labels, as alr summary names them; None is the unstated basis.
BASIS_LABELS = {"metered": "metered", "api-equivalent": "api-equivalent", None: "unstated"}

_QUANTUM = Decimal(1).scaleb(-PLACES)
# A record's figure is a double of any size: the exact decimal sum of doubles from
# 5e-324 to 1.8e308 needs about 650 digits, so 800 leave room for the carries of
# very many of them. Inexact is a trap: a spend is never rounded silently.
_RECORD_CONTEXT = Context(prec=800, Emax=MAX_EMAX, Emin=MIN_EMIN,
                          traps=[InvalidOperation, DivisionByZero, Overflow, Inexact])
# A quotient is rounded to PLACES; enough digits for any quotient of two such figures.
_QUOTIENT_CONTEXT = Context(prec=2000, Emax=MAX_EMAX, Emin=MIN_EMIN,
                            traps=[InvalidOperation, DivisionByZero, Overflow])
_MICROSECOND = timedelta(microseconds=1)
# summary.contribution estimates a record whose cost is unknown; an estimate is never
# actual cost, so ev hands it a book with no rates and reads only the booked figures.
_NO_RATES = PriceBook(as_of="", published_at="", models={})


# ------------------------------------------------------------------ numbers

def money(value: Decimal) -> str:
    """An exact figure as a decimal string, never through a float."""
    return format(value, "f")


def _figure(value: Any) -> Decimal:
    """A record's figure (a double, as written) or a plan's (an int or exact Decimal)."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def ratio(numerator: Decimal, divisor: Decimal) -> str:
    """``numerator / divisor`` to ``PLACES`` places, or ``"undefined"`` for a zero divisor."""
    if divisor == 0:
        return UNDEFINED
    with localcontext(_QUOTIENT_CONTEXT):
        return money((numerator / divisor).quantize(_QUANTUM, rounding=ROUND_HALF_EVEN))


def _as_of(as_of: datetime | None) -> datetime:
    if as_of is None:
        return datetime.now(timezone.utc)
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be an aware datetime (a UTC offset)")
    return as_of.astimezone(timezone.utc)


def stamp(moment: datetime) -> str:
    """An instant as RFC 3339 in UTC, to the microsecond."""
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z")


# ------------------------------------------------------------------ spend

@dataclass
class Spend:
    """Booked figures of one basis: the known ones, and how many records are incomplete.

    A record's figure is incomplete when the engine says so
    (``summary.RecordFigure.complete``): a null cost (SPEC §3.2.1), or an
    uncorrected ``cost_is_partial`` figure, which is itself a lower bound (SPEC §2.1).
    It is incomplete too when a cost correction to it straddles the as-of time
    (booked after it): ``_readings`` marks that figure not complete, as its
    cost is unknown as of T.
    """

    records: int = 0
    known: list[Decimal] = field(default_factory=list)
    incomplete: int = 0
    allocated: dict = field(default_factory=dict)   # allocation method -> shares in it
    over_share: int = 0     # sessions whose negative remainder (shares above cost) is in it

    def add(self, figure: _Figure) -> None:
        self.records += 1
        self.known.extend(_figure(c) for c in figure.costs)
        self.incomplete += 0 if figure.complete else 1
        for method, count in figure.allocated.items():
            self.allocated[method] = self.allocated.get(method, 0) + count
        self.over_share += 1 if figure.over else 0

    def merge(self, other: Spend) -> None:
        self.records += other.records
        self.known.extend(other.known)
        self.incomplete += other.incomplete
        for method, count in other.allocated.items():
            self.allocated[method] = self.allocated.get(method, 0) + count
        self.over_share += other.over_share

    @property
    def total(self) -> Decimal:
        with localcontext(_RECORD_CONTEXT):
            out = Decimal(0)
            for value in self.known:
                out += value
            return out

    @property
    def lower_bound(self) -> bool:
        """A null or a partial cost (SPEC §9.3 item 3, §2.1), or a cost correction that
        straddles the as-of time, makes the sum a lower bound."""
        return self.incomplete > 0

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"cost_usd": money(self.total), "lower_bound": self.lower_bound,
                               "records": self.records}
        if self.allocated:
            out["share_allocation"] = dict(sorted(self.allocated.items()))
        if self.over_share:
            out["over_share_sessions"] = self.over_share
        return out


def _by_basis(spends: dict[str | None, Spend]) -> dict[str, Any]:
    """Per basis, never summed; a basis with no booking is absent."""
    return {BASIS_LABELS[b]: spends[b].as_dict() for b in BASIS_LABELS if b in spends}


@dataclass
class _Figure:
    """One basis's figures on one record, as AC reads them: the engine's bookings
    (``summary.RecordFigure``), a turn's share added, or its session's turns' shares
    taken off (each a negative figure)."""

    costs: list = field(default_factory=list)   # known figures; a share taken is negative
    complete: bool = True
    allocated: dict = field(default_factory=dict)   # allocation method -> shares added here
    over: bool = False          # the shares taken exceed the session's own cost

    @classmethod
    def of(cls, figure: summary.RecordFigure) -> _Figure:
        return cls(costs=list(figure.costs), complete=figure.complete)


@dataclass
class _Reading:
    """One current record as earned value reads it."""

    project: Any                  # a value, AMBIGUOUS, or None (no project: tag)
    task: Any                     # a value, AMBIGUOUS, or None (no task: tag)
    reported: dict                # basis -> _Figure
    # (basis, request_id, correction_id) of each correction that straddles T over this record
    straddling: list[tuple[str | None, str, str]] = field(default_factory=list)


def _straddling(corpus: Corpus, moment: datetime) -> dict[str, list[tuple[str | None, str, str]]]:
    """The records at or before ``moment`` whose correction takes a record after it too.

    A request-scoped correction is one figure that cannot be split (SPEC §3.2.1
    step 4); the engine books it on its latest target. When its targets straddle
    T, that target is after T, so as of T the request's spend at or before T is
    in no figure: each such record adds an unknown figure in the correction's
    basis, which makes every sum it lands in a lower bound (this engine's rule).
    """
    out: dict[str, list[tuple[str | None, str, str]]] = {}
    for cid, targets in sorted(corpus.correction_targets.items()):
        before = sorted(a for a in targets if instant(corpus.records[a]["emitted_at"]) <= moment)
        if not before or len(before) == len(targets):
            continue
        basis = next(b.basis for a in sorted(targets) for b in corpus.bookings.get(a, [])
                     if b.correction_id == cid)
        request_id = corpus.records[before[0]]["request_id"]
        for alr_id in before:
            out.setdefault(alr_id, []).append((basis, request_id, cid))
    return out


def _sum(values: list) -> Decimal:
    with localcontext(_RECORD_CONTEXT):
        out = Decimal(0)
        for value in values:
            out += _figure(value)
        return out


def _shares_moved(plan: summary.SharePlan, record: dict[str, Any], mine: summary.Contribution,
                  reported: dict[str | None, _Figure]) -> None:
    """The turn shares on one record, as ``alr summary --by <reserved key>`` moves them.

    A turn (a ``cost_in_parent`` child whose share counts) gets its share as a known
    figure of its basis; a partial turn's share is a lower bound (SPEC §2.2: its
    ``cost_is_partial`` describes the share). The session record that carries the cost
    gets each of its turns' shares as a negative figure, so what is left on it is the
    remainder; shares above its own cost leave a negative remainder, flagged ``over``.
    """
    shares = summary.tag_shares(plan, record, mine)
    for basis, amount in shares.added.items():
        figure = reported.setdefault(basis, _Figure())
        figure.costs.append(amount)
        if record.get("cost_is_partial"):
            figure.complete = False
        method = summary.share_allocation(record)
        if method is not None:
            figure.allocated[method] = figure.allocated.get(method, 0) + 1
    for basis, parts in shares.taken.items():
        figure = reported.setdefault(basis, _Figure())
        own = _sum(figure.costs)
        figure.costs.extend(-p for p in parts)
        if summary.shares_exceed(_sum(parts), own):
            figure.over = True


def shares_over(plan: summary.SharePlan, record: dict[str, Any],
                mine: summary.Contribution) -> bool:
    """Whether the turn shares taken off ``record`` exceed its own cost in any basis.

    The decision ``alr ev`` makes for its ``over`` flag (``_shares_moved``), on the exact
    decimal sums and with ``summary.shares_exceed``; the dashboard's builder asks it, so the
    page reads the answer and decides nothing itself."""
    reported = {basis: _Figure.of(figure) for basis, figure in mine.reported.items()}
    _shares_moved(plan, record, mine, reported)
    return any(figure.over for figure in reported.values())


def _readings(corpus: Corpus, moment: datetime) -> list[_Reading]:
    """The current records emitted at or before ``moment``, synthetic ones left out (SPEC §2.1).

    Turn shares are planned over exactly those records: a turn's share moves only while
    its session record is held as of T (a session is written after its turns).
    """
    straddling = _straddling(corpus, moment)
    records = [r for r in corpus.current_records(include_synthetic=False)
               if instant(r["emitted_at"]) <= moment]
    plan = summary.share_plan(corpus, records)
    out = []
    for record in records:
        mine = summary.contribution(corpus, record, _NO_RATES, set())
        reported = {basis: _Figure.of(figure) for basis, figure in mine.reported.items()}
        _shares_moved(plan, record, mine, reported)
        split = reserved_tags(corpus.tags.get(record["alr_id"], [])).reserved
        value = split.get("project")
        held = straddling.get(record["alr_id"], [])
        for basis, _, _ in held:
            # Its figure is in a correction booked after T: unknown as of T.
            figure = reported.setdefault(basis, _Figure())
            figure.complete = False
        # An empty project: value names no project: the record is no-project spend.
        out.append(_Reading(None if value == "" else value, split.get("task"), reported, held))
    return out


# ------------------------------------------------------------------ acceptances

def _acceptance(held: plans.Held | None) -> dict[str, Any] | None:
    if held is None:
        return None
    doc = held.doc
    return {"seq": held.key[2], "accepted_at": doc["accepted_at"],
            "accepted_by": doc["accepted_by"], "withdrawn": doc["withdrawn"],
            "grade": plans.as_int(doc.get("grade"))}


def _held_as_of(acceptances: dict[tuple, plans.Held], moment: datetime) -> dict[tuple, plans.Held]:
    """The acceptances held without a conflict whose ``accepted_at`` is at or before ``moment``.

    A key in conflict is missing (SPEC §9.2 Order), so it never decides.
    """
    return {k: h for k, h in acceptances.items()
            if not h.conflict and instant(h.doc["accepted_at"]) <= moment}


# ------------------------------------------------------------------ planned value

def task_pv(task: dict[str, Any], moment: datetime) -> Decimal | None:
    """SPEC §9.3 item 4: a dated task's PV at ``moment``; None when it has no dates.

    A full-date start begins at the start of its UTC day and a full-date finish
    ends at the end of its UTC day (``plans.date_bound``); a timestamp is its own
    instant. When the start equals the finish (the same full-date) or the two
    bounds are the same instant (two timestamps, or a full-date start and a
    timestamp finish at 00:00Z of that day), the whole budget is planned at the
    finish. A finish before the start never reaches here: ``plans.validate``
    refuses that plan (``plans.finish_before_start``).
    """
    start, finish = task.get("planned_start"), task.get("planned_finish")
    if start is None or finish is None:
        return None
    budget = plans.figure_sum([task["budget_usd"]])
    begins = plans.date_bound(start, finish=False)
    ends = plans.date_bound(finish, finish=True)
    same = begins == ends or (plans.is_full_date(start) and plans.is_full_date(finish)
                              and start == finish)
    if same:
        return budget if moment >= ends else Decimal(0)
    if ends < begins:                     # never reached: plans.validate refuses it
        return None
    if moment <= begins:
        return Decimal(0)
    if moment >= ends:
        return budget
    elapsed = (moment - begins) // _MICROSECOND
    span = (ends - begins) // _MICROSECOND
    with localcontext(_QUOTIENT_CONTEXT):
        value = budget * Decimal(elapsed) / Decimal(span)
        return value.quantize(_QUANTUM, rounding=ROUND_HALF_EVEN)


# ------------------------------------------------------------------ one plan

def _version_in_force(versions: list[plans.Held], moment: datetime) -> plans.Held | None:
    """SPEC §9.1: the greatest version held without a conflict issued at or before ``moment``."""
    found = None
    for held in versions:                 # ordered by plan_version, never by issued_at
        if not held.conflict and instant(held.doc["issued_at"]) <= moment:
            found = held
    return found


def _drop_of(task: str, versions: list[plans.Held], number: int) -> dict[str, Any] | None:
    """The drop of ``task`` at or below version ``number``: its version and change.

    Read down from ``number``; a version that holds the task ends the search
    (the task was not dropped since).
    """
    for held in reversed(versions):
        if held.key[2] > number or held.doc is None:
            continue
        doc = held.doc
        if any(t["task"] == task for t in doc["tasks"]):
            return None
        for drop in doc.get("dropped_tasks") or []:
            if drop["task"] == task:
                return {"plan_version": held.key[2], "change": drop["change"]}
    return None


def _changes_of(task: str, versions: list[plans.Held], number: int) -> list[dict[str, Any]]:
    """Each version from 2 to ``number`` that states a change for ``task`` (SPEC §9.1.2).

    A ``change`` on a task that does not differ from the version before it means
    nothing and is left out; when that version is not held the change is kept.
    """
    by_number = {h.key[2]: h.doc for h in versions if h.doc is not None}
    out = []
    for n in sorted(by_number):
        if n < 2 or n > number:
            continue
        doc, before = by_number[n], by_number.get(n - 1)
        old = None if before is None else next(
            (t for t in before["tasks"] if t["task"] == task), None)
        for entry in doc["tasks"]:
            if entry["task"] == task and entry.get("change") is not None and (
                    before is None or plans.differs(entry, old)):
                out.append({"plan_version": n, "change": entry["change"], "dropped": False})
        for drop in doc.get("dropped_tasks") or []:
            if drop["task"] == task:
                out.append({"plan_version": n, "change": drop["change"], "dropped": True})
    return out


def _first_plan(project: str, versions: list[plans.Held], in_force: dict[str, Any],
                number: int, accepted_now: dict[tuple, plans.Held], ac: Spend) -> dict[str, Any]:
    """SPEC §9.3 item 6: EV and CPI with version 1's budgets, and each task that moved."""
    first = next((h for h in versions if h.key[2] == 1), None)
    if first is None or first.doc is None:
        return {"available": False, "bac": None, "ev": None, "cpi": None,
                "cpi_upper_bound": False, "moved": []}
    doc = first.doc
    earned = plans.figure_sum(t["budget_usd"] for t in doc["tasks"]
                              if plans.acceptance_state(accepted_now, project, t["task"])[0])
    cpi = ratio(earned, ac.total)
    before = {t["task"]: plans.figure_sum([t["budget_usd"]]) for t in doc["tasks"]}
    now = {t["task"]: plans.figure_sum([t["budget_usd"]]) for t in in_force["tasks"]}
    moved = []
    for name in [*before, *(n for n in now if n not in before)]:
        if before.get(name) == now.get(name):
            continue
        moved.append({
            "task": name,
            "budget_v1": None if name not in before else money(before[name]),
            "budget_in_force": None if name not in now else money(now[name]),
            "changes": _changes_of(name, versions, number),
        })
    return {"available": True, "bac": money(budget_total(doc)), "ev": money(earned), "cpi": cpi,
            "cpi_upper_bound": ac.lower_bound and cpi != UNDEFINED, "moved": moved}


def _worth(tasks: list[dict[str, Any]], accepted: dict[str, bool],
           task_ac: dict[str, Spend]) -> dict[str, Any]:
    """SPEC §9.3 item 7: the baseline value of each accepted task that carries one."""
    rows = []
    values: list[Decimal] = []
    spent = Spend()
    for task in tasks:
        name = task["task"]
        if not accepted[name] or task.get("human_baseline") is None:
            continue              # unaccepted, or no baseline: it claims nothing
        value = baseline_value(task)
        empty = task["human_baseline"] == []
        ac = task_ac[name]
        values.append(value)
        spent.merge(ac)
        leverage = NO_HUMAN_EFFORT if empty else ratio(value, ac.total)
        rows.append({
            "task": name, "baseline_usd": money(value),
            "baseline_method": task["baseline_method"],
            "estimate": task["baseline_method"] == "estimate",
            "no_human_effort": empty, "ac": ac.as_dict(), "leverage": leverage,
            "leverage_upper_bound": ac.lower_bound and leverage not in (UNDEFINED,
                                                                         NO_HUMAN_EFFORT),
        })
    total = plans.figure_sum(values)
    leverage = ratio(total, spent.total)
    methods = sorted({row["baseline_method"] for row in rows})
    return {"tasks": rows, "baseline_usd": money(total), "ac": spent.as_dict(),
            "leverage": leverage, "leverage_upper_bound": spent.lower_bound and leverage != UNDEFINED,
            "baseline_methods": methods, "estimate": "estimate" in methods}


_EMPTY_FIGURES = ("plan_version", "issued_at", "issued_by", "bac", "ev", "ac", "ac_unstated_basis",
                  "ac_straddling_corrections", "ac_split", "pv", "cpi", "cpi_upper_bound", "spi", "tasks",
                  "unplanned_acceptances", "first_plan", "worth", "by_tag")


# ------------------------------------------------------------------ plan against actual by tag

def planned_value(task: dict[str, Any], key: str, row: Any) -> str | None:
    """A task's planned ``client``, ``cost_center`` or ``work_type``: its own (a valid tag
    value), else, for client and cost_center, its project's from the project list
    (``row``, an ``alr_emit.projects.Project`` or None); work_type has no default."""
    own = plans.planned_tag(task, key)
    if own is not None or key not in DEFAULTED_KEYS or row is None:
        return own
    default = getattr(row, key, None)
    return default if plans.valid_tag_value(key, default) else None


DEFAULTED_KEYS = ("client", "cost_center")


def project_rows() -> dict[str, Any]:
    """The project list's rows (``projects.open_list``, found as ``alr projects check``
    finds it with no option), or none when a named list cannot be found."""
    from alr_emit import projects

    try:
        return projects.open_list().rows
    except projects.ProjectsError:
        return {}


def _by_tag(tasks: list[dict[str, Any]], task_ac: dict[str, Spend],
            row: Any) -> dict[str, list[dict[str, Any]]]:
    """Per key (``plans.TASK_TAG_KEYS``), one row per planned value: the budget of the
    tasks planned with it and their AC (each task's AC, joined by its task: tag), in the
    plan's basis. A task with no planned value is the row whose ``value`` is null."""
    out: dict[str, list[dict[str, Any]]] = {}
    for key in plans.TASK_TAG_KEYS:
        groups: dict[str | None, list[dict[str, Any]]] = {}
        for task in tasks:
            groups.setdefault(planned_value(task, key, row), []).append(task)
        rows = []
        for value in sorted(groups, key=lambda v: (v is None, v or "")):
            spend = Spend()
            for task in groups[value]:
                spend.merge(task_ac[task["task"]])
            rows.append({"value": value, "tasks": len(groups[value]),
                         "budget_usd": money(plans.figure_sum(t["budget_usd"]
                                                              for t in groups[value])),
                         "ac": spend.as_dict()})
        out[key] = rows
    return out


def _plan(project: str, basis: str, held_plans: dict[tuple, plans.Held],
          accepted_now: dict[tuple, plans.Held], readings: list[_Reading],
          moment: datetime, rows: dict[str, Any] | None = None) -> dict[str, Any]:
    versions = plans.versions(held_plans, project, basis)
    entry: dict[str, Any] = {
        "project": project, "cost_basis": basis,
        "versions_held": [h.key[2] for h in versions],
        "versions_missing": [list(gap) for gap in plans.gaps(versions)],
        "versions_in_conflict": [h.key[2] for h in versions if h.conflict],
    }
    held = _version_in_force(versions, moment)
    if held is None:
        # Before version 1's issued_at no version is in force: not yet issued as of T.
        entry["status"] = NOT_ISSUED
        entry.update(dict.fromkeys(_EMPTY_FIGURES))
        return entry
    doc, number = held.doc, held.key[2]
    tasks = doc["tasks"]
    names = [t["task"] for t in tasks]

    # 1. BAC: the budgets of the version in force.
    bac = budget_total(doc)
    # 2. EV, the 0/100 rule: each task accepted as of T earns its budget in the version in force.
    state = {n: plans.acceptance_state(accepted_now, project, n) for n in names}
    accepted = {n: state[n][0] for n in names}
    earned = plans.figure_sum(t["budget_usd"] for t in tasks if accepted[t["task"]])

    # 3. AC in the plan's basis; unstated beside it; the other basis is not part of it.
    ac, unstated = Spend(), Spend()
    task_ac = {n: Spend() for n in names}
    unassigned, ambiguous = Spend(), Spend()
    unplanned: dict[str, Spend] = {}
    straddling: dict[str, str] = {}         # correction_id -> request_id, in this AC
    for reading in readings:
        if reading.project != project:      # AMBIGUOUS never equals a value
            continue
        for figure_basis, request_id, cid in reading.straddling:
            if figure_basis == basis:
                straddling[cid] = request_id
        for figure_basis, figure in reading.reported.items():
            if figure_basis is None:
                unstated.add(figure)
                continue
            if figure_basis != basis:
                continue
            ac.add(figure)
            if reading.task is None:
                unassigned.add(figure)
            elif reading.task is AMBIGUOUS:
                ambiguous.add(figure)
            elif reading.task in task_ac:
                task_ac[reading.task].add(figure)
            else:
                unplanned.setdefault(reading.task, Spend()).add(figure)

    # 4. PV: linear over each task's planned span; none for the plan if a task has no dates.
    pvs = {t["task"]: task_pv(t, moment) for t in tasks}
    pv: Any = UNAVAILABLE if any(v is None for v in pvs.values()) else plans.figure_sum(
        pvs.values())
    # 5. Ratios: a zero divisor is undefined; a CPI over a lower-bound AC is an upper bound.
    cpi = ratio(earned, ac.total)
    spi = UNAVAILABLE if pv == UNAVAILABLE else ratio(earned, pv)

    unplanned_acceptances = []
    for name in sorted({k[1] for k in accepted_now if k[0] == project} - set(names)):
        ok, deciding = plans.acceptance_state(accepted_now, project, name)
        unplanned_acceptances.append({"task": name, "accepted": ok,
                                      "acceptance": _acceptance(deciding)})

    entry.update({
        "status": IN_FORCE,
        "plan_version": number, "issued_at": doc["issued_at"], "issued_by": doc["issued_by"],
        "bac": money(bac), "ev": money(earned), "ac": ac.as_dict(),
        "ac_unstated_basis": unstated.as_dict(),
        # Corrections booked after T over records on both sides of T: the AC is a lower bound.
        "ac_straddling_corrections": {"count": len(straddling),
                                      "request_ids": sorted(set(straddling.values()))},
        "ac_split": {
            "unassigned": unassigned.as_dict(),
            "unplanned": [{"task": name, "dropped": _drop_of(name, versions, number),
                           **unplanned[name].as_dict()} for name in sorted(unplanned)],
            "ambiguous": ambiguous.as_dict(),
        },
        "pv": pv if pv == UNAVAILABLE else money(pv),
        "cpi": cpi, "cpi_upper_bound": ac.lower_bound and cpi != UNDEFINED,
        "spi": spi,
        "tasks": [{
            "task": t["task"], "budget_usd": money(plans.figure_sum([t["budget_usd"]])),
            "planned_start": t.get("planned_start"), "planned_finish": t.get("planned_finish"),
            "pv": None if pvs[t["task"]] is None else money(pvs[t["task"]]),
            "accepted": accepted[t["task"]], "acceptance": _acceptance(state[t["task"]][1]),
            "ac": task_ac[t["task"]].as_dict(),
        } for t in tasks],
        "unplanned_acceptances": unplanned_acceptances,
        "first_plan": _first_plan(project, versions, doc, number, accepted_now, ac),
        "worth": _worth(tasks, accepted, task_ac),
        # Planned budget beside AC per planned client, cost_center and work_type.
        "by_tag": _by_tag(tasks, task_ac, (rows or {}).get(project)),
    })
    return entry


# ------------------------------------------------------------------ no plan on record

def _no_plan(readings: list[_Reading], accepted_now: dict[tuple, plans.Held],
             in_force: set[str]) -> list[dict[str, Any]]:
    """Each project value with current spend or acceptances as of T and no plan in force.

    Per project: its spend per basis (never summed; a basis with no record is
    absent) and how many acceptances (held, without a conflict, as of T) name it.
    Sorted by project.
    """
    spend: dict[str, dict[str | None, Spend]] = {}
    for reading in readings:
        if not isinstance(reading.project, str) or reading.project in in_force:
            continue
        for figure_basis, figure in reading.reported.items():
            spend.setdefault(reading.project, {}).setdefault(figure_basis, Spend()).add(figure)
    counts: dict[str, int] = {}
    for key in accepted_now:
        if key[0] not in in_force:
            counts[key[0]] = counts.get(key[0], 0) + 1
    return [{"project": name, "spend": _by_basis(spend.get(name, {})),
             "acceptances": counts.get(name, 0)}
            for name in sorted(set(spend) | set(counts))]


# ------------------------------------------------------------------ the report

def report(corpus: Corpus, as_of: datetime | None = None,
           project: str | None = None, rows: dict[str, Any] | None = None) -> dict[str, Any]:
    """Earned value per plan as of ``as_of`` (default now), JSON-serializable.

    ``rows`` is the project list (``project_rows`` when not given), whose client and
    cost_center default a task's planned value in ``by_tag``.
    ``project`` keeps only that project's plans and ``no_plan`` entry; the spend
    that is in no project (``ambiguous_project_spend``, ``unplanned_spend``) is
    reported either way.
    """
    moment = _as_of(as_of)
    rows = project_rows() if rows is None else rows
    held_plans = plans.index(corpus.plans, plans.plan_key)
    accepted_now = _held_as_of(plans.index(corpus.acceptances, plans.acceptance_key), moment)
    readings = _readings(corpus, moment)
    keys = sorted({k[:2] for k in held_plans})
    in_force = {p for p, b in keys
                if _version_in_force(plans.versions(held_plans, p, b), moment) is not None}
    no_plan = _no_plan(readings, accepted_now, in_force)
    if project is not None:
        keys = [k for k in keys if k[0] == project]
        no_plan = [entry for entry in no_plan if entry["project"] == project]
    ambiguous: dict[str | None, Spend] = {}
    no_project: dict[str | None, Spend] = {}
    for reading in readings:
        if reading.project is AMBIGUOUS:
            target = ambiguous
        elif reading.project is None:
            target = no_project
        else:
            continue
        for figure_basis, figure in reading.reported.items():
            target.setdefault(figure_basis, Spend()).add(figure)
    return {
        "ev_version": EV_VERSION,
        "as_of": stamp(moment),
        "places": PLACES,
        "plans": [_plan(p, b, held_plans, accepted_now, readings, moment, rows)
                  for p, b in keys],
        # A project with spend or acceptances and no plan in force as of T: no plan on record.
        "no_plan": no_plan,
        # A record with two project: values is in no plan's AC (SPEC §9.3 item 3).
        "ambiguous_project_spend": _by_basis(ambiguous),
        # A record with no project: tag is in no plan's AC: unplanned spend.
        "unplanned_spend": _by_basis(no_project),
    }


# ------------------------------------------------------------------ alr check: tags against the plan

def tag_mismatches(corpus: Corpus, rows: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The turns of a planned task whose client, cost_center or work_type differs from the
    task's planned value (after the project-list default), one entry per task and key.

    The plan is each project's latest version held without a conflict, in each basis; a
    task planned with different values in the two bases accepts either. A record is read
    by its effective tags (``resolve.reserved_tags``): a record carrying no value of the
    key, or two (ambiguous, which ``alr check`` already names), is not compared, and a task
    with no planned value is not checked. Nothing is changed or written.
    """
    rows = project_rows() if rows is None else rows
    held = plans.index(corpus.plans, plans.plan_key)
    planned: dict[tuple[str, str, str], set[str]] = {}
    for project, basis in sorted({k[:2] for k in held}):
        latest = plans.latest(held, project, basis)
        if latest is None:
            continue
        for task in latest.doc["tasks"]:
            for key in plans.TASK_TAG_KEYS:
                value = planned_value(task, key, rows.get(project))
                if value is not None:
                    planned.setdefault((project, task["task"], key), set()).add(value)
    carried: dict[tuple[str, str, str], dict[str, int]] = {}
    for record in corpus.current_records(include_synthetic=True):
        own = reserved_tags(corpus.tags.get(record["alr_id"], [])).reserved
        project, task = own.get("project"), own.get("task")
        if not isinstance(project, str) or not isinstance(task, str):
            continue
        for key in plans.TASK_TAG_KEYS:
            value = own.get(key)
            want = planned.get((project, task, key))
            if isinstance(value, str) and want and value not in want:
                counts = carried.setdefault((project, task, key), {})
                counts[value] = counts.get(value, 0) + 1
    return [{"project": project, "task": task, "key": key,
             "planned": sorted(planned[(project, task, key)]),
             "carried": dict(sorted(counts.items())), "records": sum(counts.values())}
            for (project, task, key), counts in sorted(carried.items())]


def tag_mismatch_lines(items: list[dict[str, Any]]) -> list[str]:
    """``alr check``'s warning per ``tag_mismatches`` entry; every value escaped."""
    from alr_emit.projects import visible

    out = []
    for item in items:
        n = item["records"]
        values = ", ".join(f"{item['key']}:{visible(v)}" for v in item["carried"])
        out.append(f"warning: {n} turn{'s' if n != 1 else ''} on task {visible(item['task'])} "
                   f"carr{'y' if n != 1 else 'ies'} {values}; the plan says "
                   + " or ".join(visible(v) for v in item["planned"]))
    return out


# ------------------------------------------------------------------ alr summary: plan against actual

def plan_vs_actual(doc: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """``alr summary --by <key>``'s plan against actual: each plan in force in ``doc`` (an
    ``ev.report``), its ``by_tag[key]`` rows. One entry per plan: each basis its own."""
    return [{"project": p["project"], "cost_basis": p["cost_basis"],
             "plan_version": p["plan_version"], "rows": p["by_tag"][key]}
            for p in doc["plans"] if p.get("status") == IN_FORCE]


def plan_vs_actual_lines(entries: list[dict[str, Any]], key: str) -> list[str]:
    """The text of ``plan_vs_actual``: one table per plan; every value escaped."""
    from alr_emit.projects import visible
    from alr_emit.viewer import render

    if not entries:
        return []
    out = ["", f"Planned budget beside actual cost by {key}, per plan in force (AC joined to "
               "each plan's tasks by their task: tag; each basis its own plan, never added):"]
    for entry in entries:
        out.append(f"  plan {visible(entry['project'])} ({entry['cost_basis']}) version "
                   f"{entry['plan_version']}:")
        rows = [[("(none planned)" if r["value"] is None else visible(r["value"])),
                 str(r["tasks"]), _usd(r["budget_usd"]), _spent(r["ac"])]
                for r in entry["rows"]]
        out += ["    " + line for line in render.table(
            [f"planned {key}", "tasks", "budget", "actual (AC)"], rows)]
    return out


# ------------------------------------------------------------------ alr ev (text)

# Decimal places of every figure alr ev's text shows, money and ratios alike. The
# report (--json, the dashboard data) keeps every digit; only the text rounds.
SHOWN_PLACES = 2
_SHOWN_QUANTUM = Decimal(1).scaleb(-SHOWN_PLACES)


def two_places(text: str) -> Decimal:
    """A figure of the report (an exact decimal string) as people read it: rounded
    half-even to ``SHOWN_PLACES``, whatever scale the input was written in."""
    with localcontext(_QUOTIENT_CONTEXT):
        value = Decimal(text).quantize(_SHOWN_QUANTUM, rounding=ROUND_HALF_EVEN)
    return abs(value) if value == 0 else value      # never "-0.00"


def shown_instant(stamp: str) -> str:
    """The report's as-of instant for people: in UTC, to the second, with its zone named
    (``YYYY-MM-DD HH:MM:SS UTC``). The report keeps it to the microsecond."""
    return instant(stamp).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _usd(text: str) -> str:
    """Money for people: two places, thousands grouped (``$1,200.00``)."""
    return f"${two_places(text):,f}"


def _spent(spend: dict[str, Any]) -> str:
    bound = " (lower bound: a null or partial cost)" if spend["lower_bound"] else ""
    notes = [f"includes {summary.allocation_words(method)}"
             for method in spend.get("share_allocation") or {}]
    if spend.get("over_share_sessions"):
        notes.append("turn shares exceed a session's cost")
    return f"{_usd(spend['cost_usd'])}{bound}" + "".join(f" ({n})" for n in notes)


def _bound(value: str, upper: bool) -> str:
    return f"{value} (upper bound)" if upper else value


# A ratio over a zero divisor, as alr ev shows it: n/a and why, never the bare word.
NO_SPEND_YET = "n/a (no spend yet)"              # CPI and leverage: AC is 0
SPEND_NOT_KNOWN = "n/a (spend not known)"        # CPI: AC is 0 only as a lower bound
NOTHING_PLANNED_YET = "n/a (nothing planned yet)"  # SPI: PV is 0


def _cpi_why(ac: dict[str, Any]) -> str:
    """Why CPI has no value: no spend yet, or spend whose cost is not known (an AC of 0
    that is only a lower bound, from records with a null or partial cost)."""
    return SPEND_NOT_KNOWN if ac["lower_bound"] else NO_SPEND_YET


def _ratio(value: str, upper: bool, why: str) -> str:
    """A ratio of the report for people: two places, or ``why`` when its divisor is zero."""
    if value == UNDEFINED:
        return why
    if value == UNAVAILABLE:
        return value
    return _bound(format(two_places(value), "f"), upper)


def lines(doc: dict[str, Any]) -> list[str]:
    """``alr ev``'s plain text for a ``report`` document; every string from a file escaped."""
    from alr_emit.projects import visible
    from alr_emit.viewer import render

    as_of = shown_instant(doc["as_of"])
    out: list[str] = [f"earned value as of {as_of} (SPEC section 9.3)"]
    for plan in doc["plans"]:
        out.append("")
        head = f"plan {visible(plan['project'])} ({plan['cost_basis']})"
        if plan["status"] == NOT_ISSUED:
            out.append(f"{head}: not yet issued as of {as_of}")
            continue
        out.append(f"{head}: version {plan['plan_version']} in force, issued "
                   f"{visible(plan['issued_at'])} by {visible(plan['issued_by'])}")
        if plan["versions_missing"]:
            out.append("  missing versions: " + plans.gap_text(plan["versions_missing"]))
        for n in plan["versions_in_conflict"]:
            out.append(f"  version {n} is in conflict and is treated as missing")
        pv = plan["pv"] if plan["pv"] == UNAVAILABLE else _usd(plan["pv"])
        out.append(f"  BAC {_usd(plan['bac'])}  EV {_usd(plan['ev'])}  "
                   f"AC {_spent(plan['ac'])}  PV {pv}")
        cpi_why = _cpi_why(plan["ac"])
        out.append(f"  CPI {_ratio(plan['cpi'], plan['cpi_upper_bound'], cpi_why)}  "
                   f"SPI {_ratio(plan['spi'], False, NOTHING_PLANNED_YET)}")
        rows = [[visible(t["task"]), _usd(t["budget_usd"]),
                 "-" if t["planned_start"] is None
                 else f"{visible(t['planned_start'])} to {visible(t['planned_finish'])}",
                 "-" if t["pv"] is None else _usd(t["pv"]),
                 (f"yes, by {visible(t['acceptance']['accepted_by'])}" if t["accepted"] else "no"),
                 _spent(t["ac"])] for t in plan["tasks"]]
        out += ["  " + line for line in render.table(
            ["task", "budget", "planned", "PV", "accepted", "AC"], rows)]
        split = plan["ac_split"]
        out.append(f"  AC in no task: unassigned {_spent(split['unassigned'])}, "
                   f"ambiguous {_spent(split['ambiguous'])}")
        for item in split["unplanned"]:
            drop = item["dropped"]
            why = (f" (dropped in version {drop['plan_version']}: {drop['change']})"
                   if drop else "")
            out.append(f"  unplanned task {visible(item['task'])}{why}: {_spent(item)}")
        straddle = plan["ac_straddling_corrections"]
        if straddle["count"]:
            out.append(f"  AC is a lower bound: {straddle['count']} correction"
                       f"{'s' if straddle['count'] != 1 else ''} issued after T take records "
                       "on both sides of T (requests "
                       + ", ".join(visible(r) for r in straddle["request_ids"]) + ")")
        if plan["ac_unstated_basis"]["records"]:
            out.append(f"  beside the AC, basis not stated: {_spent(plan['ac_unstated_basis'])}")
        for item in plan["unplanned_acceptances"]:
            state = "accepted" if item["accepted"] else "not accepted"
            out.append(f"  unplanned acceptance: {visible(item['task'])} ({state}); it earns "
                       "nothing")
        first = plan["first_plan"]
        if first["available"]:
            out.append(f"  against version 1: EV {_usd(first['ev'])}  "
                       f"CPI {_ratio(first['cpi'], first['cpi_upper_bound'], cpi_why)}")
            for item in first["moved"]:
                changes = ", ".join(f"{c['change']} in version {c['plan_version']}"
                                    for c in item["changes"]) or "no change stated"
                was = "-" if item["budget_v1"] is None else _usd(item["budget_v1"])
                now = "-" if item["budget_in_force"] is None else _usd(item["budget_in_force"])
                out.append(f"    {visible(item['task'])}: {was} to {now} ({changes})")
        else:
            out.append("  against version 1: version 1 is not held")
        worth = plan["worth"]
        for item in worth["tasks"]:
            if item["no_human_effort"]:
                value = f"stated no human effort ({item['baseline_method']})"
            else:
                value = f"{_usd(item['baseline_usd'])} {item['baseline_method']}"
            out.append(f"  worth it: {visible(item['task'])}: baseline {value} beside AC "
                       f"{_spent(item['ac'])}")
        if worth["tasks"]:
            out.append(f"  worth it, accepted tasks: baseline {_usd(worth['baseline_usd'])} "
                       f"({', '.join(worth['baseline_methods'])}) beside AC "
                       f"{_spent(worth['ac'])}")
    if len({p["project"] for p in doc["plans"]}) < len(doc["plans"]):
        out += ["", "each basis is its own plan; their figures are never added"]
    for item in doc["no_plan"]:
        spent = "; ".join(f"{basis} {_spent(s)}" for basis, s in item["spend"].items()) or "no spend"
        n = item["acceptances"]
        out.append(f"project {visible(item['project'])}: no plan on record ({spent}; {n} "
                   f"acceptance{'s' if n != 1 else ''})")
    for key, words in (("ambiguous_project_spend", "two project: values"),
                       ("unplanned_spend", "no project: tag")):
        for basis, spend in doc[key].items():
            out.append(f"in no plan ({words}), {basis}: {_spent(spend)}, "
                       f"{spend['records']} record{'s' if spend['records'] != 1 else ''}")
    if not doc["plans"]:
        out.append("no plan")
    return out
