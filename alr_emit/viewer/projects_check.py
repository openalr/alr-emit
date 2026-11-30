"""``alr projects check``: the records' project codes against the project list.

Three lists and a verdict, from the engine's own readings (no tag
splitting here): the effective tags of every current record
(``Corpus.tags``, after the tag amendments), the reserved-key rule
(``resolve.reserved_tags``) and the tag summary's per-basis figures
(``summary.summarize``).

(a) codes the records carry that the file lacks, with their record
    counts and spend per cost basis (kept apart, never added), biggest
    first (metered, then api-equivalent, then unstated);
(b) rows of the file no record carries;
(c) the file's problems. A code the file carries twice is reported once,
    as its duplicate problem (c), never also as missing (a).

A record that carries two or more ``project:`` values is allocated to neither
(SPEC §2.3): it is reported on its own line and never assigned to either
code, and a file row for one of its codes is not called "never seen". A
code the file lacks is missing even when only ambiguous records carry it:
that item is marked ``ambiguous_only``, with no records and no spend of its
own (the spend stays unallocated, on the ambiguous line). Every missing
item counts the ambiguous records that name it (``ambiguous_records``). The
exit status is 1 when (a) or (c) is non-empty, else 0 (an ambiguous record
whose codes are all in the file does not fail it).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from alr_emit.projects import Problem, Project, visible
from alr_emit.viewer import render
from alr_emit.viewer.corpus import Corpus
from alr_emit.viewer.pricebook import PriceBook
from alr_emit.viewer.resolve import reserved_key, reserved_tags
from alr_emit.viewer.summary import AMBIGUOUS_VALUE, Row, summarize

VERSION = 1
BASES = ("metered", "api-equivalent", "unstated")     # the JSON spelling (as_dict)
_AMBIGUOUS_KEY = f"project:{AMBIGUOUS_VALUE}"


def _spend(row: Row) -> dict[str, Any]:
    figures = row.as_dict()
    return {"records": row.records, "reported": figures["reported"],
            "unknown_cost_records": figures["unknown_cost_records"]}


def _order(item: dict[str, Any]) -> tuple:
    reported = item["reported"]
    return (*(-(reported.get(b, {}).get("cost_usd") or 0.0) for b in BASES), item["project"])


def build_report(corpus: Corpus, book: PriceBook, rows: Mapping[str, Project],
                 problems: list[Problem], *, source: str | None, path: str | None,
                 include_synthetic: bool = False) -> dict[str, Any]:
    """The check as plain data (the ``--json`` document, version 1)."""
    summary = summarize(corpus, "tag", book, tz="utc", include_synthetic=include_synthetic)
    seen: dict[str, Row] = {}
    ambiguous_row: Row | None = None
    for row in summary.rows:
        if row.key == _AMBIGUOUS_KEY:
            ambiguous_row = row
        elif reserved_key(row.key) == "project":
            seen[row.key.split(":", 1)[1]] = row

    competing: Counter = Counter()
    for record in corpus.current_records(include_synthetic=include_synthetic):
        tags = reserved_tags(corpus.tags.get(record["alr_id"], []))
        if "project" in tags.ambiguous:
            competing[tuple(tags.values["project"])] += 1
    on_ambiguous: Counter = Counter()          # code -> ambiguous records naming it
    for values, n in competing.items():
        for code in set(values):
            on_ambiguous[code] += n
    named_by_ambiguous = set(on_ambiguous)

    # A duplicated code is in the file (more than once): its duplicate problem
    # is the one report of it, never also "missing".
    in_file = set(rows) | {p.duplicate for p in problems if p.duplicate is not None}
    missing = [{"project": code, **_spend(row), "ambiguous_only": False,
                "ambiguous_records": on_ambiguous[code]}
               for code, row in seen.items() if code not in in_file]
    missing += [{"project": code, "records": 0, "reported": {}, "unknown_cost_records": 0,
                 "ambiguous_only": True, "ambiguous_records": on_ambiguous[code]}
                for code in named_by_ambiguous if code not in seen and code not in in_file]
    missing.sort(key=_order)
    orphans = [{"project": code, "name": row.name, "line": row.line}
               for code, row in sorted(rows.items(), key=lambda i: (i[1].line, i[0]))
               if code not in seen and code not in named_by_ambiguous]
    ambiguous = (_spend(ambiguous_row) if ambiguous_row is not None
                 else {"records": 0, "reported": {}, "unknown_cost_records": 0})
    ambiguous["combinations"] = [{"values": list(values), "records": n}
                                 for values, n in sorted(competing.items())]
    listed = [{"path": p.path, "line": p.line, "level": p.level, "message": p.message}
              for p in problems]
    failed = bool(missing) or any(p["level"] == "problem" for p in listed)
    return {
        "projects_check_version": VERSION,
        "projects_file": path,
        "projects_source": source,
        "project_rows": len(rows),
        # every code a record carries, the ones only ambiguous records carry included
        "project_codes_in_records": len(set(seen) | named_by_ambiguous),
        "missing": missing,
        "unused": orphans,
        "ambiguous": ambiguous,
        "problems": listed,
        "ok": not failed,
    }


def exit_status(report: Mapping[str, Any]) -> int:
    return 0 if report["ok"] else 1


def _cell(report_reported: Mapping[str, Any], basis: str) -> str:
    figure = report_reported.get(basis)
    if figure is None:
        return "-"
    return render.fmt_usd(figure["cost_usd"], lower_bound=not figure["complete"])


def _spend_cells(item: Mapping[str, Any]) -> list[str]:
    return [_cell(item["reported"], b) for b in BASES]


def _records(n: int) -> str:
    return f"{n} record{'s' if n != 1 else ''}"


def _others(report: Mapping[str, Any], code: str) -> str:
    """The other ``project:`` values the ambiguous records naming ``code`` carry."""
    others = sorted({v for c in report["ambiguous"]["combinations"] if code in c["values"]
                     for v in c["values"] if v != code})
    if not others:
        return "another project: value"
    noun = "project: value" if len(others) == 1 else "project: values"
    return f"{noun} " + ", ".join(visible(v) for v in others)


def render_lines(report: Mapping[str, Any], looked_at: str) -> list[str]:
    """The human output: every string from a file or a record escaped visibly."""
    out: list[str] = []
    none_seen = report["project_codes_in_records"] == 0
    if report["projects_file"] is None:
        out.append(f"no project list found (looked for {visible(looked_at)}); "
                   + ("ok: the records carry no project codes" if none_seen and report["ok"]
                      else "every project code in the records is missing from it"))
    else:
        out.append(f"project list: {visible(report['projects_file'])} "
                   f"({report['projects_source']}); {report['project_rows']} rows, "
                   f"{report['project_codes_in_records']} project codes in records")
    headers = ["project", "records", "metered", "api-equiv", "unstated"]
    if report["missing"]:
        out += ["", (f"missing from the project list ({len(report['missing'])}), "
                     "biggest spend first; cost bases are never added:")]
        out += ["  " + line for line in render.table(headers, [
            [visible(m["project"]), str(m["records"]), *_spend_cells(m)]
            for m in report["missing"]])]
        out += [f"  {visible(m['project'])}: ambiguous only ({_records(m['ambiguous_records'])} "
                f"carr{'y' if m['ambiguous_records'] != 1 else 'ies'} it with "
                f"{_others(report, m['project'])}); its spend is unallocated"
                for m in report["missing"] if m["ambiguous_only"]]
    amb = report["ambiguous"]
    if amb["records"]:
        sizes = sorted({len(c["values"]) for c in amb["combinations"]})
        count = (str(sizes[0]) if len(sizes) == 1 else f"{sizes[0]} to {sizes[-1]}" if sizes
                 else "more than one")
        out += ["", (f"ambiguous: {_records(amb['records'])}, "
                     f"each carrying {count} project: values, allocated to neither "
                     f"(metered {_cell(amb['reported'], 'metered')}, "
                     f"api-equiv {_cell(amb['reported'], 'api-equivalent')}, "
                     f"unstated {_cell(amb['reported'], 'unstated')}):")]
        out += [f"  {' / '.join(visible(v) for v in c['values'])}  ({c['records']} "
                f"record{'s' if c['records'] != 1 else ''})" for c in amb["combinations"]]
    if report["unused"]:
        out += ["", f"in the project list but never seen in records ({len(report['unused'])}):"]
        out += [f"  {visible(u['project'])}"
                + (f"  {visible(u['name'])}" if u["name"] else "")
                + f"  (line {u['line']})" for u in report["unused"]]
    if report["problems"]:
        out += ["", f"problems with the project list ({len(report['problems'])}):"]
        out += [f"  {'warning: ' if p['level'] == 'warning' else ''}"
                + visible(f"{p['path']}:{p['line']}: {p['message']}" if p["line"]
                          else f"{p['path']}: {p['message']}") for p in report["problems"]]
    if report["ok"] and not (report["projects_file"] is None and none_seen):
        out += ["", "ok: every project code in the records is in the list"]
    return out
