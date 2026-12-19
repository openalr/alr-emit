"""Shared helpers for the dashboard page tests: records on disk, the CLI, a built site."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from reserved_key_support import as_written_tags

from alr_emit.record import build_record
from alr_emit.viewer import cli


def rec(**kw):
    defaults = dict(  # noqa: C408
        request_id=str(uuid.uuid4()), agent_id="agent-1", outcome="ok",
        finished_at="2026-10-01T12:00:00Z", emitted_at="2026-10-01T12:00:01Z",
        cost_usd=None, pricing_source="unknown", harness="test-cli", model="model-a",
        tokens={"input": 1000, "output": 200},
    )
    written = as_written_tags(kw)       # tags exactly as a record file may hold them
    defaults.update(kw)
    if defaults["cost_usd"] is not None and defaults["pricing_source"] == "unknown":
        defaults["pricing_source"] = "harness_reported"
    return {**build_record(**defaults), **written}


_INSTANT = re.compile(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})")


def zoned(value):
    """An instant as the page shows it (dashboard.js zonedInstant): the date and the time
    to the second, then the zone named ("UTC", or "UTC-06:00"); any other value as it is."""
    m = _INSTANT.fullmatch(value) if isinstance(value, str) else None
    if m is None:
        return value
    zone = "UTC" if m.group(3) in ("Z", "+00:00") else "UTC" + m.group(3)
    return f"{m.group(1)} {m.group(2)} {zone}"


def write_jsonl(path: Path, docs) -> Path:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for doc in docs:
            fh.write((doc if isinstance(doc, str) else json.dumps(doc)) + "\n")
    return path


def plain_records():
    """A few ordinary records: both bases, an unknown cost, a tag."""
    return [
        rec(cost_usd=0.25, cost_basis="metered", model="model-a",
            tags=["project:p1", "docs"]),
        rec(cost_usd=1.5, cost_basis="api-equivalent", model="model-b",
            finished_at="2026-10-02T12:00:00Z", emitted_at="2026-10-02T12:00:01Z",
            tags=["project:p2"]),
        rec(model="model-b", finished_at="2026-10-02T13:00:00Z",
            emitted_at="2026-10-02T13:00:01Z"),
        rec(cost_usd=0.5, model="model-a", finished_at="2026-10-03T13:00:00Z",
            emitted_at="2026-10-03T13:00:01Z"),
    ]


def synthetic_held(doc) -> bool:
    """Whether a data document's files hold a synthetic record (dashboard.js syntheticHeld): one
    the build left out, or a row flagged synthetic. Only then does the page name them."""
    left = ((doc.get("health") or {}).get("counts") or {}).get("synthetic_left_out")
    if isinstance(left, int) and left > 0:
        return True
    dense = (doc.get("columns") or {}).get("synthetic")
    if dense is not None:
        return any(dense)
    sparse = (doc.get("sparse") or {}).get("synthetic")
    if sparse is None:
        return False
    return any(sparse["values"]) or (bool(sparse["default"]) and len(sparse["at"]) < doc["rows"])


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


# ---------------------------------------------------------------- the page, run on a fake DOM

HARNESS = Path(__file__).resolve().parent / "dashboard_dom_harness.js"
NODE = shutil.which("node")

# The local zone the page and the ``--tz local`` builds run in, whatever the host's own zone
# (a CI runner is UTC). Far west of UTC (UTC-10 in winter, UTC-9 in summer), so a midnight in
# UTC is the previous day here and a record's UTC day is often not its local day: a page that
# reads local time, or re-cuts a day from a timestamp, shows a wrong day under it.
PINNED_ZONE = "America/Adak"
PINNED_OFFSETS_MIN = {"winter": -600, "summer": -540}

# A second pin, east of UTC and on a half hour (UTC+5:30, no summer time). West of UTC a UTC
# midnight is the previous local day; east of it a local midnight is the previous UTC day. A page
# that builds a day from local midnight is wrong only east, one that reads a UTC midnight in local
# time is wrong only west, so a conformance run needs both.
EAST_ZONE = "Asia/Kolkata"
EAST_OFFSETS_MIN = {"winter": 330, "summer": 330}

ZONES = {"west": (PINNED_ZONE, PINNED_OFFSETS_MIN), "east": (EAST_ZONE, EAST_OFFSETS_MIN)}


def node_env(zone: str = PINNED_ZONE) -> dict:
    """The environment for a node run: the caller's, with the local zone pinned."""
    return {**os.environ, "TZ": zone}


@contextmanager
def pinned_local_zone(zone: str = PINNED_ZONE):
    """Run the block with this process's local zone pinned to ``zone`` (default ``PINNED_ZONE``).

    Where ``time.tzset`` is missing (Windows) the zone is left alone and False is yielded.
    """
    if not hasattr(time, "tzset"):
        yield False
        return
    before = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        yield True
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


def require_node():
    """Skip a page test when node is missing locally; under CI a missing node FAILS.

    The page tests are the only guard for a sink spelled to evade the source grep,
    so CI must never lose them silently.
    """
    if NODE is not None:
        return
    if os.environ.get("CI"):
        pytest.fail("node is not installed but CI is set: the page tests must run in CI",
                    pytrace=False)
    pytest.skip("node is not installed; the page is not run")


def build_site(tmp_path, docs, name="site", *extra):
    """Write ``docs`` as a records file and build the dashboard; return the directory."""
    records = write_jsonl(tmp_path / f"{name}.jsonl", docs)
    out = tmp_path / name
    code, text = run("dashboard", "--out", out, *extra, records)
    assert code == 0, text
    return out


def run_page(site_dir, period=None, zone: str = PINNED_ZONE, pivots=None, blob: bool = False,
             fragment: str = "", actions=None, engine=None, calls=None, shims=None):
    """Run the built page's scripts on the fake DOM (needs node); return its JSON result.

    ``period`` (a dict with ``mode`` and, as the mode needs, ``anchor``, ``from``, ``to``) is
    applied through the page's own control path before the result is read. ``fragment`` is the address
    fragment the page loads with; ``actions`` are operations on its controls (see the harness).
    ``engine`` is a list of breakdown configurations given to the pivot engine itself, which draws
    nothing; the result's ``engine`` holds what it made for each. ``calls`` is a list of
    ``{"fn": name, "arg": value}`` for the page's session functions; ``calls`` in the result holds each result.
    ``shims`` sets the harness's shell: {"LOGO": "absent"|"throw", "ROOT": "throw", "STORAGE":
    "throw"|"absent"|<JSON of stored items>, "SCHEME": "light"|"dark"|"absent"|"throw", "PHONE":
    "true"|"false"|"throw"} (PHONE: the phone-width query's answer; unset, the query is refused).
    """
    require_node()
    extra = [json.dumps(period) if period else ""]
    if pivots or actions:
        extra.append(json.dumps(pivots) if pivots else "")
    if actions:
        extra.append(json.dumps(actions))
    env = {**node_env(zone), "ALR_HARNESS_BLOB": "1" if blob else "0", "ALR_HARNESS_HASH": fragment}
    if engine is not None:
        env["ALR_HARNESS_ENGINE"] = json.dumps(engine)
    if calls is not None:
        env["ALR_HARNESS_CALLS"] = json.dumps(calls)
    for name, value in (shims or {}).items():
        env["ALR_HARNESS_" + name] = value
    done = subprocess.run([NODE, str(HARNESS), str(site_dir), *extra], capture_output=True, text=True, encoding="utf-8",
                          timeout=120, check=True, stdin=subprocess.DEVNULL, env=env)
    return json.loads(done.stdout)


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def texts(tree):
    return [n["text"] for n in walk(tree) if "text" in n]


def text_of(node):
    return "".join(texts(node))


def heading_text(node):
    """A heading's own title: its text without the back-to-top link a section heading ends with."""
    return "".join(text_of(c) for c in node.get("children", []) if c.get("class") != "totop")


def tables(tree):
    return [n for n in walk(tree) if n.get("tag") == "table"]


def page_tables(tree):
    """The page's tables outside Build Details (whose two tables come first, in a closed box)."""
    inside = {id(t) for d in walk(tree) if d.get("tag") == "details" for t in tables(d)}
    return [t for t in tables(tree) if id(t) not in inside]


_RAW_MONEY = re.compile(r"\$(-?)(\d+)\.(\d{4})(.*)", re.DOTALL)


class AmbiguousCent(AssertionError):
    """A four-place CSV value on a half cent: only the exact sum can say which cent the page shows."""


def page_form(raw: str, places: int) -> str:
    """The ONE text the page shows for a figure cell that its CSV writes as ``raw`` (the CSV's
    own form: four places, plain digits, "no figure"). ``places`` is the page table's: 2 for a
    total (the Breakdown), 4 for the per-record drill-down. "no figure" is "n/a"; a count is
    grouped (1,322,992); at 4 places dollars are the CSV's text; at 2 they become cents, half
    away from zero, keeping any suffix such as " (incomplete)". Rounding the four-place text
    again gives the page's cent except when its last two digits are 50: the exact sum may lie
    either side of the half cent, so that cell is refused (``AmbiguousCent``) and must be
    pinned from the exact sum (``usd2_of_nano``). Any other text is shown as the CSV writes it."""
    if raw == "no figure":
        return "n/a"
    if re.fullmatch(r"\d+", raw):
        return f"{int(raw):,}"
    found = _RAW_MONEY.fullmatch(raw)
    if found is None or places == 4:
        return raw
    sign, whole, frac, rest = found.groups()
    q4 = int(whole) * 10_000 + int(frac)
    if q4 % 100 == 50:
        raise AmbiguousCent(f"{raw}: on a half cent; pin it from the exact sum")
    cents = (q4 + 50) // 100
    return f"${sign if cents else ''}{cents // 100}.{cents % 100:02d}{rest}"


def _usd_of_nano(nano: str, places: int) -> str:
    """Whole nano-dollars (a decimal string) as the page writes them: rounded half away from zero."""
    value = int(nano)
    step = 10 ** (9 - places)
    q = (abs(value) + step // 2) // step
    whole, frac = divmod(q, 10 ** places)
    return f"${'-' if value < 0 and q else ''}{whole}.{frac:0{places}d}"


def usd2_of_nano(nano: str) -> str:
    return _usd_of_nano(nano, 2)


def usd4_of_nano(nano: str) -> str:
    return _usd_of_nano(nano, 4)


PIVOT_MONEY = {"Metered (USD)": "metered", "API-Equivalent (USD)": "api_equivalent",
               "Unstated Basis (USD)": "unstated", "Estimate (USD, List Price)": "estimate"}


def pivot_exact(result, headers):
    """For a one-header-row Breakdown (no column dimension): each money cell's ONE page text and
    its CSV text, from the exact nano sums in ``result`` (the pivot result the page drew), as
    (page, csv); None for a cell that is not a money figure with a known sum."""
    figures = [line["figures"] for line in result["lines"]] + [result["total"]]

    def exact(r, c):
        key = PIVOT_MONEY.get(headers[c])
        if key is None:
            return None
        f = figures[r - 1]
        if f[key] is None or f["not_exact"][key]:
            return None
        if key == "estimate":
            suffix = " (lower bound)" if f["estimate_lower_bound"] else ""
        else:
            suffix = "" if f["complete"][key] else " (incomplete)"
        return usd2_of_nano(f[key]) + suffix, usd4_of_nano(f[key]) + suffix
    return exact


_TITLE_WORD = re.compile(r"(^|[\s(/-])([a-z])")


def title_case(text: str) -> str:
    """The page's title case: the first letter of each word a capital (a word starts after a
    space, "(", "-" or "/"); nothing else changes, so "API" and "USD" stay as they are."""
    return _TITLE_WORD.sub(lambda m: m.group(1) + m.group(2).upper(), text)


def page_column_names(headers, data_columns=()) -> list:
    """A CSV's header row as the page draws it: each column name in title case (which is also
    how "API-equivalent" becomes the page's "API-Equivalent"), and the columns in
    ``data_columns`` (a column dimension's values, the records' own) exactly as they are."""
    return [h if i in data_columns else title_case(h) for i, h in enumerate(headers)]


def assert_shown_in_page_forms(shown, raw, numeric_from: int, places: int, exact=None,
                               data_columns=()) -> None:
    """``shown`` (the table drawn, header row first) is ``raw`` (the CSV's table, header row
    first) cell for cell: label columns exactly and headings as page_column_names draws the CSV's
    (``data_columns`` exactly), every figure cell in the page's ONE form. ``exact`` (``pivot_exact``)
    pins a money cell from its exact sum: the page's cents and the CSV's four places must both be
    that sum's."""
    assert len(shown) == len(raw)
    assert shown[0] == page_column_names(raw[0], data_columns)
    for r, (got, want) in enumerate(zip(shown[1:], raw[1:]), start=1):
        assert len(got) == len(want), r
        for c, (text, written) in enumerate(zip(got, want)):
            if c < numeric_from:
                assert text == written, (r, c, text, written)
                continue
            pinned = exact(r, c) if exact is not None else None
            if pinned is not None:
                assert (text, written) == pinned, (r, c, text, written, pinned)
            else:
                assert text == page_form(written, places), (r, c, text, written)


def cell_text(node):
    """A table cell's own text: without the ways back a Data health row carries (class backlinks)
    and without a two-row table's +/- button (class expander)."""
    return "".join(cell_text(c) if "tag" in c else text_of(c) for c in node.get("children", [])
                   if c.get("class") not in ("backlinks", "expander")) if "tag" in node else text_of(node)


def rows_of(table):
    """A table's rows, each a list of its cells' text. A two-row table's second rows (class
    detailrow, which repeat figures the row already holds) are left out: see detail_rows."""
    return [[cell_text(c) for c in tr["children"]] for tr in table["children"] if tr.get("class") != "detailrow"]


def detail_rows(table):
    """A two-row table's second rows, each as its (name, value) pairs."""
    out = []
    for tr in table["children"]:
        if tr.get("class") != "detailrow":
            continue
        dl = tr["children"][0]["children"][0]
        items = [text_of(n) for n in dl["children"]]
        out.append([(items[i], items[i + 1]) for i in range(0, len(items) - 1, 2)])
    return out


# ---------------------------------------------------------------- classic scripts only

_SKIP_LITERALS = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`",
    re.DOTALL)
# `import` / `export` as a keyword: not a property (`a.export`), not a key (`{export: 1}`),
# not part of a longer name. Anywhere on a line, so `})();export {};` is found.
_MODULE_KEYWORD = re.compile(r"(?<![\w$.])(?:import|export)(?![\w$])(?!\s*:)")


def code_only(source: str) -> str:
    """``source`` with every string, template, and comment emptied (their length kept)."""
    return _SKIP_LITERALS.sub(lambda m: " " * len(m.group(0)), source)


def module_syntax(source: str) -> list[str]:
    """Each ``import``/``export`` keyword in the code of ``source``, strings and comments ignored.

    A classic script has none; a module has them anywhere a statement can start,
    which is not only the start of a line.
    """
    code = code_only(source)
    return [f"{m.group(0)} at offset {m.start()}: {code[max(0, m.start() - 12):m.end() + 12]!r}"
            for m in _MODULE_KEYWORD.finditer(code)]


# ---------------------------------------------------------------- what a node may carry

SAFE_TAGS = {"main", "h1", "h2", "h3", "dl", "dt", "dd", "p", "table", "tr", "th", "td", "ul", "li",
             "section", "div", "span", "a", "select", "option", "input", "button", "label",
             "svg", "title", "line", "rect", "text", "details", "summary",
             # the contents below the header: a nav holding numbered lists of in-page links
             "nav", "ol",
             # the header's top line, and the light/dark button's sun and moon icons
             "header", "circle", "path"}
SAFE_CLASSES = {"", "meta", "note", "num", "nowrap", "bad", "fatal", "panel", "panels", "overview", "periodbar",
                "controls", "field", "filters", "picker", "pickerbody",
                "tz", "trust", "chart", "axis", "label", "bar-metered", "bar-api", "tablewrap", "title-prefix",
                # the contents' nav
                "toc",
                # the back-to-top link on a section heading
                "totop",
                # a group heading: larger, with the orange rule before it
                "group",
                # the ways back on a Data health row a Trust line links to
                "backlinks",
                # the bulleted list of a table's or chart's notes, drawn after it
                "notes",
                # the header's top line, the logo's holder and the light/dark button
                "topbar", "logo", "themebtn",
                # the Table Controls panel (its caption and steps) and the Showing bar with its chips
                "settings", "settings-cap", "settings-sub", "showing", "showlead", "chips", "chip",
                # a table drawn in two rows (twoRowTable): the table, a row's +/- button, the
                # Expand all / Collapse all button, the second row and its name: value pairs
                "tworow", "tworow-narrow", "expander", "expandall", "detailrow", "detail",
                # the holder of a two-row table's Expand all button and its region
                "twotable",
                # a Quality subheading (h3): smaller, with a rule beside it
                "qsub"}
_NUMBER = r"-?\d+(?:\.\d+)?"
_INDEX = r"-?\d+"

# The page's closed vocabulary: its dimensions (id and label), measures and period modes. A value,
# control name or label an element carries is made only of these words and numbers. A reserved-key
# dimension is split by turn shares, and its label says so.
SPLIT_BY_SHARES = " (split by turn shares)"
PAGE_DIMENSIONS = {
    "project": "Project" + SPLIT_BY_SHARES, "task": "Task" + SPLIT_BY_SHARES,
    "client": "Client" + SPLIT_BY_SHARES, "cost_center": "Cost center" + SPLIT_BY_SHARES,
    "work_type": "Work type" + SPLIT_BY_SHARES,
    "credential": "Credential", "agent": "Agent", "model": "Model", "provider": "Provider",
    "harness": "Harness", "harness_version": "Harness version", "task_class": "Task class",
    "outcome": "Outcome", "session": "Session", "tag": "Tag", "day": "Day", "week": "Week (Monday)",
    "month": "Month",
}
PAGE_MEASURES = ("records", "metered", "api_equivalent", "unstated", "estimate", "tokens_input",
                 "tokens_output", "tokens_cache_read", "tokens_cache_write", "tokens_reasoning", "unknown",
                 "turns", "wall", "grade_mean", "graded_share")
PAGE_MODES = ("all", "day", "week", "month", "custom")
NO_DIMENSION = "none"
PAGE_CONTROLS = ("rows-1", "rows-2", "columns", "measure", "synthetic", "download-csv", "sessions-synthetic",
                 "download-drill-csv", "theme",
                 # a two-row table's +/- button on each row and its Expand all / Collapse all button
                 "row-more", "expand-all",
                 *(f"{bar}-{part}" for bar in ("overview", "breakdown", "sessions")
                   for part in ("mode", "anchor", "from", "to")))


def one_of(words) -> str:
    """A pattern matching exactly one of ``words``, each taken literally."""
    return "(?:" + "|".join(re.escape(w) for w in sorted(set(words))) + ")"


_DIM_ID = one_of(PAGE_DIMENSIONS)

# The fixed names of the Quality and Build Details tables (aria-label of the keyboard-focusable wrapper).
QUALITY_DIMS = ("project", "agent", "model")
TABLE_LABELS = ("Cost against grade, all records", "Build Details: record counts",
                "Build Details: inputs",
                *(f"Quality by {d}: {part}" for d in QUALITY_DIMS for part in ("summary", "cost by grade")),
                "Earned value: spend with two projects", "Earned value: spend with no project")
# The Overview panels that hold a table and no control: each is its own keyboard-focusable region.
PANEL_LABELS = ("Cost", "For What", "Headline Figures")
# The Breakdown's table and a session drill-down's table: each is its own keyboard stop.
VIEW_TABLE_LABELS = ("Breakdown table", "Session drill-down table")
# The Earned value screen's tables: fixed words and the plan's (or no-plan entry's) ordinal only.
EV_PARTS = ("figures", "tasks", "AC in no task", "unplanned acceptances", "over time", "first plan",
            "moved tasks", "worth it", "plan against actual by tag")
EV_TABLE_LABELS = (rf"Earned value plan \d{{1,6}}: {one_of(EV_PARTS)}"
                   r"|Earned value project with no plan \d{1,6}: spend")
# The section headings' fixed titles: a heading is named by its own title alone (its aria-label),
# so the way back to the top inside it is not read as part of its name.
HEADING_TITLES = ("Overview", "Cost", "For What", "Worth It", "Headline Figures", "Cost Per Day", "Trust",
                  "Breakdown", "Sessions", "Session Drill-Down", "Earned Value", "Reference", "Glossary",
                  "Totals By Basis (Whole Input, No Period)", "Counts", "Data Health", "Quality",
                  "Ignored Supersedes Links", "Ambiguous Cost Corrections", "Ignored Cost Corrections",
                  "Token Counts Above 2^53-1 (Shown As 9007199254740991)", "Unmatched Tag Events",
                  "Other Documents Read")
# The name of the way back to the top on every section heading (its text with no arrow).
TOP_LINK_LABEL = "Back to Top"
# The name of the way back to Trust from Data health (its text with no arrow).
TRUST_LINK_LABEL = "Back to Trust"
# attribute name -> the one shape its value may have; every value is fixed text or a number
# the script computed, so none of it can carry a record's string.
# The page's own element ids: fixed words, never a record's string. A link goes to one of them.
PAGE_IDS = ("health", "earned-value", "breakdown-synthetic", "sessions-synthetic", "health-synthetic",
            # the in-page Glossary, the target of the "What these mean" link under Earned value's Figures
            "glossary",
            # the Overview's Worth it heading, the target of Earned value's back link
            "worth-it",
            # the Earned Value Figures heading, the target of the Glossary's back link
            "ev-figures",
            # the page title, the target of the back-to-top link on every section heading
            "top",
            # the group headings, each the target of its entry in the contents
            "overview", "breakdown", "sessions", "reference",
            # the Overview's section headings, each the target of its entry in the contents
            "cost", "for-what", "headline-figures", "cost-per-day", "trust",
            # the Sessions and Reference section headings, each the target of its entry in the contents
            "session-drill-down", "totals", "counts", "quality",
            # a Data health item row, the target of the Trust lines that link to it
            "health-partial", "health-untagged", "health-problems",
            # Data health's Incomplete cost row, the target of the Trust complete-cost line
            "health-incomplete",
            # the logo's holder in index.html, which the header takes in
            "alr-logo",
            # the six ids the OpenALR disc logo's own bytes carry (inlined byte for byte, never renamed)
            "power-bar", "ring-right", "ring-left-L", "A", "R", "tm")
_PAGE_ID = one_of(PAGE_IDS)
# The light/dark button's name and tooltip: the mode it switches to, one of two fixed texts.
THEME_LABELS = ("Switch to dark mode", "Switch to light mode")
# A two-row table's +/- button: fixed words, the same on every row (never a record's value).
ROW_CONTROL_LABELS = ("Show more figures", "Show fewer figures")
# The sun and moon icons' fixed shapes.
THEME_ICON_PATHS = ("M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8"
                    "M4.9 19.1l1.8-1.8M17.3 6.7l1.8-1.8",
                    "M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z")

SAFE_ATTRS = {
    "href": rf"#{_PAGE_ID}|#drill1;i=-?\d{{1,9}}(?:;s=1)?",
    "id": _PAGE_ID,
    "type": r"date|button|checkbox|search",
    "aria-expanded": r"true|false",
    "role": r"img|region",
    # 0: a scrolling region a keyboard must reach; -1: a heading the script moves focus to
    "tabindex": r"0|-1",
    # an option's value is one of this script's own words (a dimension, none, a measure, a mode);
    # a check box's is an index
    "value": one_of([*PAGE_DIMENSIONS, NO_DIMENSION, *PAGE_MEASURES, *PAGE_MODES]) + "|" + _INDEX,
    "data-ctl": one_of(PAGE_CONTROLS) + rf"|(?:sessions-)?(?:filter-(?:toggle|search|clear):{_DIM_ID}|filter-opt:{_DIM_ID}:{_INDEX})",
    "aria-label": r"Period|Day in the period|First day|Last day|Metered Cost Per Day"
                  r"|API-Equivalent Value Per Day|Rows|Then rows by|Columns|Measure|Breakdown period"
                  r"|Breakdown day in the period|Breakdown first day|Breakdown last day"
                  r"|Sessions period|Sessions day in the period|Sessions first day|Sessions last day"
                  r"|Include synthetic records|Include synthetic records in the sessions|Search " + one_of(PAGE_DIMENSIONS.values()) + " values|" + one_of(TABLE_LABELS) + "|" + one_of(PANEL_LABELS) + "|" + one_of(VIEW_TABLE_LABELS) + "|" + EV_TABLE_LABELS
                  + "|" + one_of(HEADING_TITLES) + "|" + one_of([TOP_LINK_LABEL, TRUST_LINK_LABEL])
                  + "|" + one_of(THEME_LABELS) + "|" + one_of(ROW_CONTROL_LABELS),
    # a two-row table's cell that sits in the second row (twoRowTable): one fixed value
    "data-more": r"1",
    # the Table Controls panel's step heading kept out of title case: one fixed value
    "data-tc": r"1",
    # the light/dark button's tooltip; the logo and the icons are hidden from assistive technology
    "title": one_of(THEME_LABELS),
    "aria-hidden": r"true",
    # the sun and moon icons: fixed shapes drawn in the text colour
    "fill": r"none", "stroke": r"currentColor", "stroke-width": r"2", "stroke-linecap": r"round",
    "stroke-linejoin": r"round", "cx": r"12", "cy": r"12", "r": r"4\.5", "d": one_of(THEME_ICON_PATHS),
    "viewBox": rf"0 0 {_NUMBER} {_NUMBER}",
    "width": _NUMBER, "height": _NUMBER, "x": _NUMBER, "y": _NUMBER,
    "x1": _NUMBER, "y1": _NUMBER, "x2": _NUMBER, "y2": _NUMBER,
    "text-anchor": r"start|end",
    "class": r"axis|label|bar-metered|bar-api",
}


def unsafe_nodes(tree) -> list[str]:
    """Every element or attribute on the page the script may not have made; empty when none."""
    found = []
    for node in walk(tree):
        if "tag" not in node:
            continue
        if node["tag"] not in SAFE_TAGS:
            found.append(f"tag {node['tag']}")
        if node["class"] not in SAFE_CLASSES:
            found.append(f"class {node['class']!r}")
        for name, value in node["attrs"].items():
            allowed = SAFE_ATTRS.get(name)
            if allowed is None or re.fullmatch(allowed, value) is None:
                found.append(f"attribute {name}={value!r} on {node['tag']}")
    return found
