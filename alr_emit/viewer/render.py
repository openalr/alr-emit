"""Plain-text rendering for the ``alr`` viewer (no colour, no terminal control).

Every string taken from a record file passes through ``clean`` before it
is printed: a hostile file must not be able to move the cursor, clear the
screen or reorder text on the reader's terminal.
"""

from __future__ import annotations

from typing import Any, Sequence

from alr_emit.display import clean
from alr_emit.viewer.corpus import Corpus, parent_inclusion
from alr_emit.viewer.pricebook import PriceBook
from alr_emit.viewer.resolve import instant
from alr_emit.viewer.summary import (
    BASES,
    RESERVED_DIMENSIONS,
    Summary,
    allocation_words,
    cost_verdict,
    remainder_exceeds,
)

BASIS_LABEL = {"metered": "metered", "api-equivalent": "api-equiv", None: "unstated"}
BASIS_SHORT = {"metered": "m", "api-equivalent": "a", None: "?"}

# ``clean`` (``render.clean``) is ``alr_emit.display.clean``: the command
# replies a harness shows use the same rule.


def fmt_tokens(n: int) -> str:
    if n < 1000:
        return str(n)
    for size, suffix in ((1_000_000_000, "G"), (1_000_000, "M"), (1000, "k")):
        if n >= size:
            value = n / size
            return f"{value:.1f}{suffix}" if value < 100 else f"{value:.0f}{suffix}"
    return str(n)  # pragma: no cover


def fmt_usd(value: float | None, lower_bound: bool = False) -> str:
    if value is None:
        return "?"
    text = f"${value:,.2f}" if abs(value) >= 1 else f"${value:.4f}"
    return text + ("+" if lower_bound else "")


def table(headers: Sequence[str], rows: Sequence[Sequence[str]], left: int = 1) -> list[str]:
    """Columns padded to width; the first ``left`` columns left-aligned."""
    headers = [clean(h) for h in headers]
    rows = [[clean(c) for c in row] for row in rows]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def line(cells: Sequence[str]) -> str:
        parts = [c.ljust(widths[i]) if i < left else c.rjust(widths[i]) for i, c in enumerate(cells)]
        return clean("  ".join(parts)).rstrip()

    out = [line(headers), line(["-" * w for w in widths])]
    out.extend(line(r) for r in rows)
    return out


def estimate_note(book: PriceBook) -> str:
    if not book.models:
        return f"est.: the price book ({clean(book.version)}) has no rates."
    return (f"est.: ESTIMATE from price book {clean(book.version)} ({clean(book.label)}); "
            "only for records with no reported cost; never added to reported cost.")


def summary_lines(summary: Summary, corpus: Corpus, synthetic_left_out: int,
                  names: dict[str, str] | None = None) -> list[str]:
    """The summary table and its notes. ``names`` (``project_names``, or the client and
    cost-center list files' names) adds a ``name`` column beside the codes of ``--by
    project``, ``client`` or ``cost_center``, when one of its rows has a name:
    display only, the rows stay keyed by the code."""
    bases = [b for b in BASES if b in summary.total.reported] or ["metered"]
    named = {} if summary.by not in ("project", "client", "cost_center") else {
        r.key: names[r.key] for r in summary.rows if names and r.key in names}
    headers = [summary.by] + (["name"] if named else []) + ["records", "input", "output",
                                                             "cache rd", "cache wr"]
    headers += [BASIS_LABEL[b] for b in bases] + ["est."]

    reserved = summary.by in RESERVED_DIMENSIONS

    def cells(row) -> list[str]:
        # an empty reserved value (the tag ``project:``) is shown as "" (no tag can spell a quote)
        shown = '""' if reserved and row.key == "" else row.key
        name = "" if row is summary.total else named.get(row.key, "")
        out = [shown] + ([clean(name)] if named else []) + [str(row.records)]
        out += [fmt_tokens(row.tokens[k]) for k in ("input", "output", "cache_read", "cache_write")]
        for basis in bases:
            figure = row.reported.get(basis)
            out.append("" if figure is None else fmt_usd(figure.cost_or_none, not figure.complete))
        out.append(fmt_usd(row.estimated, row.estimate_lower_bound) if row.estimated_records else "")
        return out

    body = [cells(r) for r in summary.rows]
    lines = table(headers, body + [cells(summary.total)], left=2 if named else 1)
    # a rule above the total row
    lines.insert(len(lines) - 1, lines[1])
    total = summary.total
    tz = "local time" if summary.tz == "local" else "UTC"
    lines.append("")
    lines.append(f"{total.records} current records, {len(total.requests)} requests"
                 + (f"; days in {tz}" if summary.by == "day" else "") + ".")
    lines.append("Reported cost is the figure on each record, kept per cost basis and never "
                 "added across bases. '+' marks a lower bound (a figure in it is unknown or partial).")
    lines.append(estimate_note(summary.price_book))
    if total.local_rate_records:
        lines.append(f"local rate: {fmt_usd(total.local_rate, total.local_rate_lower_bound)} "
                     f"for {total.local_rate_records} metered records (money charged) with no "
                     "reported cost, at the local rates you declared you pay ("
                     + "; ".join(clean(v) for v in sorted(total.local_rate_versions))
                     + "); shown beside est., never added to it or to reported cost.")
    if total.included_children:
        lines.append(f"{total.included_children} subagent records are already inside their "
                     "parent's tokens and cost, and are not added again.")
    if total.for_parent_records:
        lines.append(f"{fmt_usd(total.for_parent_estimated)} of est. is estimated from "
                     f"{total.for_parent_records} turn records whose session's cost is unknown; "
                     "it stands in for that cost and gives way to it once reported.")
    if total.unknown_cost:
        parts = []
        if total.estimated_records:
            parts.append(f"{total.estimated_records} estimated")
        if total.unpriced:
            parts.append(f"{total.unpriced} with no rate")
        if total.empty:
            parts.append(f"{total.empty} with no tokens to estimate")
        if total.in_reported_session:
            parts.append(f"{total.in_reported_session} inside a session whose cost is "
                         "reported on another record")
        lines.append(f"{total.unknown_cost} records have no reported cost: {', '.join(parts)}.")
    if summary.by == "tag":
        lines.append("A record with several tags counts in each tag's row, so the rows "
                     "do not add up to the total.")
        if any(r.share_records for r in summary.rows):
            lines.append("A turn's share of its session's cost is shown on the turn's own "
                         "tags and taken off the session's tags; shares are never added to the total.")
    if reserved:
        lines.append(f"Each record counts once, in the row of its {summary.by} value: "
                     f"'(ambiguous)' holds records with two different values, '(none)' "
                     "records with none, so the rows add up to the total.")
        lines.append(f"Split by turn shares: a turn's share of its session's cost is booked under "
                     f"the turn's own {summary.by} value and taken off the session's, which keeps "
                     "the remainder; a session with no turn shares is booked whole.")
    if summary.by == "tag" or reserved:
        shown = (lambda key: '""' if reserved and key == "" else clean(key))
        for row in summary.rows:
            for basis, value in sorted(row.remainder.items(), key=lambda i: BASES.index(i[0])):
                if abs(value) > 1e-9:
                    note = " (shares exceed the session's cost)" if remainder_exceeds(row.exact_remainder[basis]) else ""
                    lines.append(f"{shown(row.key)}: {fmt_usd(value)} {BASIS_LABEL[basis]} "
                                 f"remains on the session after its turns' shares{note}.")
        for row in summary.rows:
            for method, count in sorted(row.allocated.items()):
                lines.append(f"{shown(row.key)}: includes {allocation_words(method)} ({count} "
                             f"turn share{'s' if count != 1 else ''} allocated from the session's "
                             "cost, not measured).")
    if synthetic_left_out:
        lines.append(f"{synthetic_left_out} synthetic (test) records left out; "
                     "--include-synthetic counts them.")
    lines.extend(problem_footer(corpus))
    return lines


def problem_footer(corpus: Corpus) -> list[str]:
    out = []
    if corpus.other:
        kinds = ", ".join(clean(k) for k in sorted(corpus.other)[:3])
        more = ", ..." if len(corpus.other) > 3 else ""
        out.append(f"{sum(corpus.other.values())} documents of another schema ({kinds}{more}) "
                   "were not read; 'alr check' lists them.")
    if corpus.unmatched_tags:
        out.append(f"{len(corpus.unmatched_tags)} tag events match no record held; "
                   "'alr check' lists them.")
    if corpus.problems:
        out.append(f"{len(corpus.problems)} lines or records could not be used; "
                   "'alr check' lists them.")
    if corpus.ambiguous_corrections:
        out.append(f"{len(corpus.ambiguous_corrections)} cost corrections are ambiguous "
                   "and not applied; 'alr check' lists them.")
    out.extend(tag_warnings(corpus))
    return out


def tag_warnings(corpus: Corpus) -> list[str]:
    """Warn-only lines: records missing a required key, and ambiguous reserved keys."""
    out = []
    missing = corpus.missing_required()
    for key, ids in sorted(missing.items()):
        out.append(f"{len(ids)} records carry no {clean(key)}: tag (required_tags); "
                   "counted, not dropped.")
    if corpus.ambiguous_tags:
        out.append(f"{len(corpus.ambiguous_tags)} records hold two values of a reserved tag "
                   "key and are not allocated to either; 'alr check' lists them.")
    return out


def _iana_zone() -> str | None:
    """The IANA name of the local zone when it can be found reliably, else None."""
    import os
    from pathlib import Path
    from zoneinfo import ZoneInfo
    name = os.environ.get("TZ")
    if name is None:
        try:
            target = os.path.realpath("/etc/localtime")
        except OSError:
            return None
        marker = "/zoneinfo/"
        if marker not in target:
            return None
        name = target.split(marker, 1)[1]
    name = name.lstrip(":")
    if not name or Path(name).is_absolute():
        return None
    try:
        ZoneInfo(name)
    except Exception:
        return None
    return name


def _on_windows() -> bool:
    import os

    return os.name == "nt"


def _windows_zone_name() -> str | None:
    """Windows's own name of the local zone (``Central Standard Time``): the registry's
    ``TimeZoneKeyName``, else ``time.tzname`` (on Windows the standard name, not an
    abbreviation). None when neither gives one."""
    try:
        import winreg  # type: ignore[import-not-found]

        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                             r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation")
        try:
            value, _ = winreg.QueryValueEx(key, "TimeZoneKeyName")
        finally:
            winreg.CloseKey(key)
        if isinstance(value, str) and value.strip("\x00").strip():
            return value.strip("\x00").strip()
    except (ImportError, OSError):
        pass
    import time

    name = time.tzname[0] if time.tzname else ""
    return name.strip() or None


def zone_label(tz: str) -> str:
    """The name of the zone ``clock`` prints in, for a column header.

    Local names the zone only (never an abbreviation or offset, which depend on
    the instant): each local cell carries its own offset. The IANA name where
    the platform gives one; on Windows, which has none, Windows's own zone name.
    """
    if tz == "local":
        name = _iana_zone() or (_windows_zone_name() if _on_windows() else None)
        return f"local {name}" if name else "local"
    return "UTC"


def clock(timestamp: str, tz: str) -> str:
    moment = instant(timestamp)
    if tz == "local":
        return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def share_cell(record: dict[str, Any]) -> str | None:
    """The cost cell of a ``cost_in_parent`` record that states its share
    (``share $0.0300 m``, `` alloc.`` when the share was allocated), or None.
    ``alr turns`` and ``/alr-turns`` both show a turn's share with it."""
    share = record.get("cost_share_usd")
    if parent_inclusion(record) != "cost_in_parent" or isinstance(share, bool) \
            or not isinstance(share, (int, float)):
        return None
    partial = bool(record.get("cost_is_partial"))
    allocated = " alloc." if record.get("cost_allocation") else ""
    basis = record.get("cost_basis")
    mark = BASIS_SHORT.get(basis, "?") if isinstance(basis, str) or basis is None else "?"
    return f"share {fmt_usd(share, partial)} {mark}{allocated}"


def cost_cell(corpus: Corpus, record: dict[str, Any]) -> str:
    bookings = corpus.bookings.get(record["alr_id"], [])
    if not bookings:
        if parent_inclusion(record) == "cost_in_parent":
            return share_cell(record) or "in parent"
        if parent_inclusion(record) == "included_in_parent":
            return "in parent"
        return "(corrected)"
    texts = []
    for booking in bookings:
        partial = booking.correction_id is None and bool(record.get("cost_is_partial"))
        mark = BASIS_SHORT[booking.basis]
        texts.append(f"{fmt_usd(booking.cost_usd, partial)} {mark}"
                     + ("*" if booking.correction_id else ""))
    return ", ".join(texts)


def is_sub(corpus: Corpus, record: dict[str, Any]) -> bool:
    """Whether ``alr turns`` lists ``record`` as ``sub``, a subagent's record: it names a
    parent request, and either a current record of that request has a turn index, or no
    current record of it is held and the record's request id carries a ``:sub:`` segment
    (a child turn written while its parent turn is still open). The one rule: the
    dashboard's ``sub`` column is this function's answer."""
    parent = record.get("parent_request_id")
    if not parent:
        return False
    held = corpus.current_by_request.get(parent, [])
    return any(p.get("turn_index") is not None for p in held) or (
        not held and ":sub:" in str(record.get("request_id")))


def turn_label(corpus: Corpus, record: dict[str, Any], ordinal: int,
               numbered: dict[Any, dict[int, dict[str, Any]]] | None = None) -> str:
    """The ``#`` cell of ``alr turns``.

    A subagent's record is ``sub`` (``is_sub``: its parent is itself a turn record, or its
    parent is not held and its request id carries a ``:sub:`` segment); a session record (no turn index, no
    parent, and turn records name it as their parent) is ``session``; any
    other record with a turn index shows that index, so a root turn that is a
    child of its session record reads as its turn number, not ``sub``. A finished
    turn that the one numbering (``commands.number_turns``; ``numbered``: session id ->
    its numbering) does not name by its index, because another record of the session
    holds that number and finished later, shows the index in brackets, ``(3)``: a bare
    number is always the record ``alr tag --turns`` and ``/alr-turns`` name by it. An
    auxiliary call with no turn index (``task_class`` ``aux``) is ``aux``. A record with
    none of these shows ``-`` (no number: never its position, which ``--turns`` would
    not take). ``ordinal`` is kept for callers and no longer shown.
    """
    parent = record.get("parent_request_id")
    index = record.get("turn_index")
    if parent:
        if is_sub(corpus, record):
            return "sub"
    elif index is None and any(
            r.get("parent_request_id") == record.get("request_id")
            for r in (corpus.records[a] for a in corpus.current)):
        return "session"
    from alr_emit.commands import is_aux, is_finished_turn

    if isinstance(index, int) and not isinstance(index, bool):
        sid = record.get("session_id")
        if numbered is not None and is_finished_turn(record, sid):
            held = numbered.get(sid, {}).get(index)
            if held is not None and held.get("alr_id") != record.get("alr_id"):
                return f"({index})"
        return str(index)
    if is_aux(record):
        return "aux"  # an auxiliary call (Hermes's title call) is no turn: never a number
    return "-"


def turn_rows(records: list[dict[str, Any]], corpus: Corpus, book: PriceBook, tz: str,
              covered_sessions: set[str]) -> list[dict[str, Any]]:
    """The figures of ``alr turns``, one dict per record: the structured
    values and the text cells the table shows for them. ``turn_lines`` prints
    the cells and ``alr turns --json`` the values, so the two cannot differ."""
    from alr_emit.commands import number_turns

    numbered = {sid: number_turns(records, sid)
                for sid in {r.get("session_id") for r in records} if sid is not None}
    rows = []
    for ordinal, record in enumerate(records, start=1):
        tokens = record.get("tokens") or {}
        verdict = cost_verdict(corpus, record, book, covered_sessions)
        est = ""
        if verdict.kind == "in-reported-session":
            est = "in session"
        elif verdict.kind in ("own", "for-parent"):
            if verdict.estimate is None:
                est = "no rate"
            else:
                est = fmt_usd(verdict.estimate.cost_usd, verdict.estimate.lower_bound)
                if verdict.kind == "for-parent":
                    est += " (for parent)"
        grade = corpus.latest_grade.get(record["request_id"])
        number = turn_label(corpus, record, ordinal, numbered)
        tags = list(corpus.tags.get(record["alr_id"], record.get("tags") or []))
        figures = {key: tokens.get(key, 0) for key in
                   ("input", "output", "cache_read", "cache_write")}
        cost_text = cost_cell(corpus, record)
        share = record.get("cost_share_usd")
        rows.append({
            "record": record, "label": number, "tags": tags, "tokens": figures,
            "cost_text": cost_text, "estimate_text": est, "verdict": verdict, "grade": grade,
            "cells": [
                number,
                clock(record["finished_at"], tz),
                record.get("model") or "",
                fmt_tokens(figures["input"]),
                fmt_tokens(figures["output"]),
                fmt_tokens(figures["cache_read"]),
                fmt_tokens(figures["cache_write"]),
                cost_text,
                est,
                record["outcome"],
                str(grade["grade"]) if grade else "",
                " ".join(tags),
            ],
            "share_usd": share if isinstance(share, (int, float)) and not isinstance(share, bool)
            else None,
        })
    return rows


def turn_lines(records: list[dict[str, Any]], corpus: Corpus, book: PriceBook, tz: str,
               covered_sessions: set[str]) -> list[str]:
    headers = ["#", f"finished ({zone_label(tz)})", "model", "input", "output", "cache rd", "cache wr",
               "cost", "est.", "outcome", "grade", "tags"]
    body = [row["cells"] for row in turn_rows(records, corpus, book, tz, covered_sessions)]
    lines = table(headers, body, left=3)
    lines.append("")
    lines.append("cost basis: m = metered, a = api-equivalent, ? = unstated; * = from a cost "
                 "correction; '+' = lower bound; sub = a subagent record; aux = an auxiliary "
                 "call, no turn of its own; "
                 "session = the session's "
                 "own record; a basis is shown only when the record states one (a "
                 "harness-reported cost with no stated basis shows ?); 'in parent' = its "
                 "cost is inside its parent's; 'share' = its share of that cost, never added "
                 "('alloc.' = allocated, not measured); '(for parent)' = an estimate "
                 "standing in for the parent's unknown cost.")
    lines.append(estimate_note(book))
    return lines


def tail_line(record: dict[str, Any], tz: str) -> str:
    tokens = record.get("tokens") or {}
    cost = record.get("cost_usd")
    basis = BASIS_SHORT[record.get("cost_basis")]
    parts = [
        clock(record["finished_at"], tz),
        record.get("harness") or "-",
        record.get("model") or "-",
        f"in {fmt_tokens(tokens.get('input', 0))}",
        f"out {fmt_tokens(tokens.get('output', 0))}",
        f"cache {fmt_tokens(tokens.get('cache_read', 0) + tokens.get('cache_write', 0))}",
        "cost ?" if cost is None else f"cost {fmt_usd(cost, bool(record.get('cost_is_partial')))} {basis}",
        record["outcome"],
    ]
    tags = record.get("tags") or []
    if tags:
        parts.append("[" + " ".join(tags) + "]")
    if record.get("supersedes"):
        parts.append(f"(restates {record['supersedes'][:8]})")
    if record.get("synthetic"):
        parts.append("(synthetic)")
    return clean("  ".join(parts))
