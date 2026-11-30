"""A single-file HTML report: inline CSS and SVG, no script, nothing fetched."""

from __future__ import annotations

import html
from pathlib import Path

from alr_emit.viewer import render
from alr_emit.viewer.corpus import Corpus
from alr_emit.viewer.pricebook import PriceBook
from alr_emit.viewer.summary import BASES, Row, Summary, generated_at, summarize

# The report's sections; the reserved-key dimensions of ``alr summary --by`` are not among them.
DIMENSIONS = ("day", "model", "harness", "agent", "tag")

STYLE = """
:root { color-scheme: light; --surface-1:#fcfcfb; --surface-2:#f1f0ed; --text-primary:#0b0b0b;
  --text-secondary:#52514e; --rule:#dddcd6; --series-1:#2a78d6; }
@media (prefers-color-scheme: dark) { :root { color-scheme: dark; --surface-1:#1a1a19;
  --surface-2:#252523; --text-primary:#f0efec; --text-secondary:#c3c2b7; --rule:#3a3a37;
  --series-1:#3987e5; } }
html, body { margin:0; background:var(--surface-1); color:var(--text-primary); }
.alr { font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif;
  max-width:1100px; margin:0 auto; padding:24px; }
.alr h1 { font-size:22px; margin:0 0 4px; } .alr h2 { font-size:17px; margin:28px 0 8px; }
.alr .meta, .alr .note { color:var(--text-secondary); }
.alr .note { font-size:13px; margin:6px 0; }
.alr table { border-collapse:collapse; width:100%; font-variant-numeric:tabular-nums; }
.alr th, .alr td { padding:4px 8px; border-bottom:1px solid var(--rule); text-align:right;
  white-space:nowrap; }
.alr th:first-child, .alr td:first-child { text-align:left; white-space:normal; }
.alr th { color:var(--text-secondary); font-weight:600; }
.alr tr.total td { font-weight:600; border-top:2px solid var(--rule); }
.alr .est { font-style:italic; }
.alr svg text { fill:var(--text-secondary); font-size:11px; }
.alr svg .bar { fill:var(--series-1); }
.alr svg .bar:hover { opacity:.8; }
.alr svg .axis { stroke:var(--rule); }
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _bases(summary: Summary) -> list:
    return [b for b in BASES if b in summary.total.reported] or ["metered"]


def _row_cells(row: Row, bases: list) -> list[str]:
    cells = [_esc(row.key), str(row.records)]
    cells += [render.fmt_tokens(row.tokens[k]) for k in ("input", "output", "cache_read",
                                                          "cache_write")]
    for basis in bases:
        figure = row.reported.get(basis)
        cells.append("" if figure is None else _esc(render.fmt_usd(figure.cost_or_none,
                                                                   not figure.complete)))
    cells.append(f'<span class="est">{_esc(render.fmt_usd(row.estimated, row.estimate_lower_bound))}</span>'
                 if row.estimated_records else "")
    return cells


def _table(summary: Summary) -> str:
    bases = _bases(summary)
    heads = [summary.by, "records", "input", "output", "cache read", "cache write"]
    heads += [render.BASIS_LABEL[b] for b in bases] + ["est."]
    out = ["<table><thead><tr>" + "".join(f"<th>{_esc(h)}</th>" for h in heads)
           + "</tr></thead><tbody>"]
    for row in summary.rows:
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in _row_cells(row, bases)) + "</tr>")
    out.append('<tr class="total">' + "".join(f"<td>{c}</td>" for c in
                                              _row_cells(summary.total, bases)) + "</tr>")
    out.append("</tbody></table>")
    return "\n".join(out)


def _day_chart(summary: Summary) -> str:
    """Tokens per day, one series (input + output + cache), hover title per bar."""
    rows = summary.rows
    if not rows:
        return ""
    totals = [r.tokens["input"] + r.tokens["output"] + r.tokens["cache_read"]
              + r.tokens["cache_write"] for r in rows]
    peak = max(totals) or 1
    width, height, left, bottom, top = 1000, 200, 56, 24, 12
    plot_w = width - left - 8
    slot = plot_w / len(rows)
    bar_w = max(2.0, min(40.0, slot - 2))
    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
             'aria-label="Tokens per day (input, output and cache)">']
    base_y = height - bottom
    parts.append(f'<line class="axis" x1="{left}" y1="{base_y}" x2="{width - 8}" y2="{base_y}"/>')
    parts.append(f'<text x="{left - 6}" y="{top + 4}" text-anchor="end">'
                 f'{_esc(render.fmt_tokens(peak))}</text>')
    parts.append(f'<text x="{left - 6}" y="{base_y}" text-anchor="end">0</text>')
    label_every = max(1, len(rows) // 12)
    for i, (row, total) in enumerate(zip(rows, totals)):
        h = (base_y - top) * total / peak
        x = left + i * slot + (slot - bar_w) / 2
        tip = f"{row.key}: {render.fmt_tokens(total)} tokens, {row.records} records"
        parts.append(f'<rect class="bar" x="{x:.1f}" y="{base_y - h:.1f}" width="{bar_w:.1f}" '
                     f'height="{h:.1f}" rx="2"><title>{_esc(tip)}</title></rect>')
        if i % label_every == 0:
            parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{height - 6}" text-anchor="middle">'
                         f'{_esc(row.key[5:])}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def build_report(corpus: Corpus, book: PriceBook, tz: str = "local",
                 include_synthetic: bool = False) -> str:
    summaries = {by: summarize(corpus, by, book, tz=tz, include_synthetic=include_synthetic)
                 for by in DIMENSIONS}
    first = summaries["day"]
    total = first.total
    body = [
        "<h1>Agent labor records</h1>",
        f'<p class="meta">{total.records} current records, {len(total.requests)} requests · '
        f"generated {_esc(generated_at())} · days in {'local time' if tz == 'local' else 'UTC'}</p>",
        '<p class="note">Reported cost is the figure on each record, kept per cost basis and never '
        "added across bases. '+' marks a lower bound.</p>",
        f'<p class="note est">{_esc(render.estimate_note(book))}</p>',
    ]
    if total.records:
        body.append("<h2>Tokens per day</h2>")
        body.append(_day_chart(first))
    titles = {"day": "By day", "model": "By model", "harness": "By harness",
              "agent": "By agent", "tag": "By tag"}
    for by in DIMENSIONS:
        body.append(f"<h2>{titles[by]}</h2>")
        body.append(_table(summaries[by]))
        if by == "tag":
            body.append('<p class="note">A record with several tags counts in each tag\'s row, '
                        "so the rows do not add up to the total.</p>")
    for line in render.problem_footer(corpus):
        body.append(f'<p class="note">{_esc(line)}</p>')
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Agent labor records</title>"
            f"<style>{STYLE}</style></head><body><main class=\"alr\">\n"
            + "\n".join(body) + "\n</main></body></html>\n")


def write_report(corpus: Corpus, book: PriceBook, target: Path, tz: str = "local",
                 include_synthetic: bool = False) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(build_report(corpus, book, tz=tz, include_synthetic=include_synthetic),
                      encoding="utf-8", newline="\n")
