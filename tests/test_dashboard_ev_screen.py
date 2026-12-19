"""The Earned value screen: the data document's ``ev``, drawn as it is, on the fake DOM.

The page reads only ``ev``. Every figure it shows is the string ``ev`` holds (nothing is
added, divided or rounded in the page), each plan (project, cost basis) is its own block,
and every value reaches the page as text. The corpus is hostile where the engine lets a
string through (principals and request ids; project and task names keep the tag grammar).
"""

from __future__ import annotations

import io
import json
import re
import shlex
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import pytest
from dashboard_page_support import (
    heading_text,
    require_node,
    rows_of,
    run_page,
    text_of,
    texts,
    title_case,
    unsafe_nodes,
    walk,
    write_jsonl,
    zoned,
)
from test_dashboard_hostile import ATTACKS
from test_ev import acc, at, plan, spend

from alr_emit.dashboard import build_data, site
from alr_emit.viewer import cli as viewer_cli

AS_OF = "2026-10-20T00:00:00Z"
KEY = b"0123456789abcdef0123456789abcdef"
OWNER = "owner-" + ATTACKS["script_close_upper"]
REVIEWER = "reviewer-" + ATTACKS["img"]
REQUEST = "req-" + ATTACKS["svg"] + ATTACKS["line_sep"]
P = "onerror.alert"           # both bases, a re-plan and a drop
Q = "javascript:alert.1"      # spend and an acceptance, no plan


@pytest.fixture(autouse=True)
def _node():
    require_node()


def corpus():
    v1 = plan(1, project=P, issued_at="2026-10-01T00:00:00Z",
              tasks=[{"task": "x.onload.y", "budget_usd": 100, "planned_start": "2026-10-01",
                      "planned_finish": "2026-10-30", "human_baseline": [
                          {"role": "dev", "hours": 5, "rate_usd": 100}],
                      "baseline_method": "estimate"},
                     {"task": "t2", "budget_usd": 50, "planned_start": "2026-10-01",
                      "planned_finish": "2026-10-05", "human_baseline": [],
                      "baseline_method": "measured",
                      "baseline_note": "note-" + ATTACKS["entity"]},
                     {"task": "t3", "budget_usd": 25.5, "planned_start": "2026-10-15",
                      "planned_finish": "2026-10-25"},
                     {"task": "gone", "budget_usd": 7}])
    v2 = plan(2, project=P, issued_at="2026-10-10T00:00:00Z",
              tasks=[{**v1["tasks"][0], "budget_usd": 120, "change": "re_estimate"},
                     v1["tasks"][1], v1["tasks"][2]],
              dropped=[{"task": "gone", "change": "scope"}])
    v1["issued_by"] = v2["issued_by"] = OWNER
    api = plan(1, project=P, basis="api-equivalent",
               tasks=[{"task": "x.onload.y", "budget_usd": 300}])
    first = spend(1, project=P, task="t3", emitted="2026-10-12T00:00:00Z", request_id=REQUEST)
    second = spend(1, project=P, task="t3", emitted="2026-10-25T00:00:00Z", request_id=REQUEST)
    correction = {"alr_schema": "alr-cost/0.1", "correction_id": "c-straddle",
                  "request_id": REQUEST, "cost_usd": 3, "reason": "rebilled",
                  "occurred_at": "2026-10-26T00:00:00Z", "cost_basis": "metered"}
    return [
        v1, v2, api, first, second, correction,
        acc("x.onload.y", 1, "2026-10-08T00:00:00Z", project=P, by=REVIEWER),
        acc("t2", 1, "2026-10-04T00:00:00Z", project=P, by=REVIEWER),
        acc("t3", 1, "2026-10-06T00:00:00Z", project=P, by=REVIEWER),
        acc("t3", 2, "2026-10-07T00:00:00Z", project=P, by=REVIEWER, withdrawn=True),
        acc("gone", 1, "2026-10-11T00:00:00Z", project=P, by=REVIEWER),
        spend(10.5, project=P, task="x.onload.y", emitted="2026-10-03T00:00:00Z"),
        spend(None, project=P, task="t2", emitted="2026-10-03T00:00:00Z"),
        spend(4.25, project=P, emitted="2026-10-04T00:00:00Z"),                 # unassigned
        spend(3, project=P, task="gone", emitted="2026-10-12T00:00:00Z"),       # unplanned
        spend(2, project=P, task=["t2", "t3"], emitted="2026-10-13T00:00:00Z"),  # ambiguous
        spend(9, project=P, task="t2", basis=None, emitted="2026-10-13T00:00:00Z"),
        spend(20, project=P, task="x.onload.y", basis="api-equivalent",
              emitted="2026-10-13T00:00:00Z"),
        spend(1.5, project=Q, emitted="2026-10-05T00:00:00Z"),
        acc("a", 1, "2026-10-05T00:00:00Z", project=Q, by=REVIEWER),
        spend(7, project=[P, Q], emitted="2026-10-05T00:00:00Z"),
        spend(0.75, project=None, emitted="2026-10-05T00:00:00Z"),
    ]


def shown_basis(basis):
    """A cost basis as the page shows it: the one spelling; any other value as it is."""
    return {"api-equivalent": "API-Equivalent"}.get(basis, basis)


def site_of(tmp_path, docs, name="site", **kw):
    path = write_jsonl(tmp_path / f"{name}.jsonl", docs)
    doc = build_data([path], tz="utc", as_of=at(AS_OF), **kw)
    out = tmp_path / name
    site.write_site(out, doc)
    return out, doc


def ev_section(tree):
    for node in walk(tree):
        if node.get("tag") == "section" and any(
                c.get("tag") == "h2" and heading_text(c) == "Earned Value" for c in node["children"]):
            return node
    raise AssertionError("no Earned value screen")


def blocks(section):
    """Each plan's or no-plan project's block: (its h3 title, the block)."""
    out = []
    for child in section["children"]:
        if (child.get("tag") == "div" and child["class"] == "" and child["children"]
                and child["children"][0].get("tag") == "h3"):
            out.append((text_of(child["children"][0]), child))
    return out


def tables_in(block):
    """aria-label -> table rows, for every keyboard-reachable table in ``block``."""
    out = {}
    for node in walk(block):
        if node.get("tag") == "div" and node["class"] == "tablewrap":
            assert node["attrs"]["tabindex"] == "0" and node["attrs"]["role"] == "region"
            out[node["attrs"]["aria-label"]] = rows_of(node["children"][0])
    return out


def part(tables, n, name):
    return tables[f"Earned value plan {n}: {name}"]


def bound(flag, word):
    return word if flag else ""


def money(value):
    """What the page shows for a figure of the data: two places, rounded half-even on the
    exact decimal (the page's evPlaces); a word as it is, a missing figure as "-"."""
    if value is None:
        return "-"
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        return value
    shown = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return format(abs(shown) if shown == 0 else shown, "f")


def ratio(value, why):
    """A ratio as the page shows it: n/a and why for a zero divisor, else two places."""
    return f"n/a ({why})" if value == "undefined" else money(value)


def cpi_why(ac):
    """Why CPI has no value: the spend is not known while AC is only a lower bound."""
    return "spend not known" if ac["lower_bound"] else "no spend yet"


def leverage(value):
    """A task's leverage as the page shows it: a stated-zero baseline in words."""
    return "n/a (no human effort stated)" if value == "no_human_effort" else ratio(
        value, "no spend yet")


def marked(text, flag, mark):
    """A Figures value with its bound said on it; only a figure is marked, never an n/a."""
    return text + mark if flag is True and re.match(r"-?\d", text) else text


def check_plan(entry, n, block, as_of):
    """Every figure the block shows is the data string to two places; every bound is said
    as the data says."""
    tables = tables_in(block)
    figures = {row[0]: row[1:] for row in part(tables, n, "figures")[1:]}
    assert part(tables, n, "figures")[0] == ["Figure", "Value"]
    ac = entry["ac"]
    assert figures["BAC, budget at completion (USD)"] == [money(entry["bac"])]
    assert figures["EV, earned value, 0/100 (USD)"] == [money(entry["ev"])]
    assert figures["AC, actual cost in this basis (USD)"] == [
        marked(money(ac["cost_usd"]), ac["lower_bound"], " (at least)")]
    assert figures["AC records"] == [str(ac["records"])]
    assert figures["PV, planned value (USD)"] == [money(entry["pv"])]
    assert figures["CPI"] == [marked(ratio(entry["cpi"], cpi_why(ac)), entry["cpi_upper_bound"],
                                     " (at most)")]
    assert figures["SPI"] == [ratio(entry["spi"], "nothing planned yet")]
    un = entry["ac_unstated_basis"]
    assert figures["Beside the AC, not in it: basis not stated (USD)"] == [
        marked(money(un["cost_usd"]), un["lower_bound"], " (at least)")]
    rows = part(tables, n, "tasks")[1:]
    assert [r[0] for r in rows] == [t["task"] for t in entry["tasks"]]
    for row, t in zip(rows, entry["tasks"]):
        assert row[2:8] == [money(t["budget_usd"]), t["planned_start"] or "-",
                            t["planned_finish"] or "-", money(t["pv"]),
                            money(t["ac"]["cost_usd"]), bound(t["ac"]["lower_bound"], "lower bound")]
        a = t["acceptance"]
        assert row[8] == ("-" if a is None else
                          f"seq {a['seq']}{' (withdrawal)' if a['withdrawn'] else ''} by "
                          f"{a['accepted_by']} at {a['accepted_at']}")
    split = entry["ac_split"]
    rows = part(tables, n, "AC in no task")[1:]
    assert rows[0][1] == money(split["unassigned"]["cost_usd"])
    assert rows[1][1] == money(split["ambiguous"]["cost_usd"])
    assert [r[1] for r in rows[2:]] == [money(u["cost_usd"]) for u in split["unplanned"]]
    assert part(tables, n, "over time")[1:] == [
        [zoned(as_of), money(entry["pv"]), money(entry["ev"]), money(ac["cost_usd"]),
         bound(ac["lower_bound"], "lower bound")]]
    first = entry["first_plan"]
    if first["available"]:
        rows = {r[0]: r[1:] for r in part(tables, n, "first plan")[1:]}
        assert rows == {"BAC (USD)": [money(first["bac"]), ""], "EV (USD)": [money(first["ev"]), ""],
                        "CPI": [ratio(first["cpi"], cpi_why(ac)),
                                bound(first["cpi_upper_bound"], "upper bound")]}
        moved = part(tables, n, "moved tasks")[1:]
        empty = "No task's budget moved since version 1."
        assert (empty in texts(block)) == (not first["moved"])
        assert [r[:3] for r in moved] == [[m["task"], money(m["budget_v1"]),
                                           money(m["budget_in_force"])] for m in first["moved"]]
    worth = entry["worth"]
    rows = part(tables, n, "worth it")[1:]
    assert [(r[0], r[1], r[4], r[6]) for r in rows[:len(worth["tasks"])]] == [
        (w["task"], money(w["baseline_usd"]), money(w["ac"]["cost_usd"]),
         leverage(w["leverage"])) for w in worth["tasks"]]
    if worth["tasks"]:
        assert (rows[-1][1], rows[-1][4], rows[-1][6]) == (
            money(worth["baseline_usd"]), money(worth["ac"]["cost_usd"]),
            ratio(worth["leverage"], "no spend yet"))
    return tables


def test_every_figure_shown_is_the_data_string(tmp_path):
    out, doc = site_of(tmp_path, corpus())
    ev = doc["ev"]
    page = run_page(out)
    assert page["error"] is None
    shown = blocks(ev_section(page["tree"]))
    assert len(shown) == len(ev["plans"]) + len(ev["no_plan"])
    for n, (entry, (title, block)) in enumerate(zip(ev["plans"], shown), 1):
        assert title == f"Project {entry['project']}, {title_case(shown_basis(entry['cost_basis']) + ' basis')}"
        check_plan(entry, n, block, ev["as_of"])
    metered = next(p for p in ev["plans"] if p["cost_basis"] == "metered")
    # the corpus reaches every mark: a lower-bound AC, an upper-bound CPI, a straddle,
    # a dropped task's spend, a moved budget, a stated zero, an estimate
    assert metered["ac"]["lower_bound"] and metered["cpi_upper_bound"]
    assert metered["ac_straddling_corrections"]["count"] == 1
    assert metered["first_plan"]["moved"] and metered["ac_split"]["unplanned"]
    n = [p["cost_basis"] for p in ev["plans"]].index("metered") + 1
    block = shown[n - 1][1]
    status = {r[0]: r[1] for r in part(tables_in(block), n, "tasks")[1:]}
    assert status == {"x.onload.y": "accepted", "t2": "accepted", "t3": "withdrawn"}
    worth = {r[0]: r for r in part(tables_in(block), n, "worth it")[1:]}
    assert worth["t2"][2:4] == ["yes (stated zero)", "measured"]
    assert worth["t2"][6] == "n/a (no human effort stated)"
    assert worth["x.onload.y"][3] == "estimate (an estimate)"
    said = texts(block)
    assert any(REQUEST in t and "AC is a minimum: 1 correction(s)" in t for t in said)
    assert not any("AC is a lower bound" in t for t in said)


def test_the_two_bases_are_separate_blocks_and_never_added(tmp_path):
    out, doc = site_of(tmp_path, corpus())
    page = run_page(out)
    titles = [title for title, _ in blocks(ev_section(page["tree"]))]
    assert titles.count(f"Project {P}, Metered Basis") == 1
    assert titles.count(f"Project {P}, API-Equivalent Basis") == 1
    both = [p for p in doc["ev"]["plans"] if p["project"] == P]
    sums = set()
    for get in (lambda p: p["bac"], lambda p: p["ev"], lambda p: p["ac"]["cost_usd"]):
        total = sum(Decimal(get(p)) for p in both)
        sums |= {str(total), format(total, "f"), format(total.normalize(), "f")}
    shown = texts(ev_section(page["tree"]))
    assert not sums & set(shown), sums & set(shown)


def test_no_plan_shows_no_plan_on_record_and_the_command(tmp_path):
    out, doc = site_of(tmp_path, corpus())
    page = run_page(out)
    [entry] = doc["ev"]["no_plan"]
    block = dict(blocks(ev_section(page["tree"])))[f"Project {Q}"]
    said = texts(block)
    assert "no plan on record" in said
    assert f"alr plan new --project={Q} --basis metered --from plan.json" in said
    rows = tables_in(block)["Earned value project with no plan 1: spend"]
    assert rows[1:] == [["metered", money(entry["spend"]["metered"]["cost_usd"]), "", "1"]]
    assert f"Acceptances naming it: {entry['acceptances']}." in said


def test_the_basis_is_shown_as_api_equivalent_and_the_command_keeps_the_data_value(tmp_path):
    """A plan's heading and a spend table's Basis cell show the page's one spelling; the data's
    key and the printed ``alr plan new --basis`` command keep the data's value."""
    docs = [plan(1, project="p.api", basis="api-equivalent", tasks=[{"task": "a", "budget_usd": 10}]),
            spend(2, project="q.none", basis="api-equivalent", emitted="2026-10-05T00:00:00Z")]
    out, doc = site_of(tmp_path, docs)
    assert [p["cost_basis"] for p in doc["ev"]["plans"]] == ["api-equivalent"]
    assert list(doc["ev"]["no_plan"][0]["spend"]) == ["api-equivalent"]
    page = run_page(out)
    assert page["error"] is None
    shown = dict(blocks(ev_section(page["tree"])))
    assert "Project p.api, API-Equivalent Basis" in shown
    block = shown["Project q.none"]
    rows = tables_in(block)["Earned value project with no plan 1: spend"]
    assert rows[0][0] == "Basis" and [r[0] for r in rows[1:]] == ["API-Equivalent"]
    said = texts(block)
    assert "alr plan new --project=q.none --basis api-equivalent --from plan.json" in said
    assert not [t for t in texts(ev_section(page["tree"])) if "api-equivalent" in t and "--basis" not in t]


def plan_commands(out):
    """Each no-plan project's block title -> the ``alr plan new`` lines it prints."""
    page = run_page(out)
    assert page["error"] is None
    return {title: [t for t in texts(block) if t.startswith("alr plan new")]
            for title, block in blocks(ev_section(page["tree"]))
            if not title.endswith((", Metered Basis", ", API-Equivalent Basis"))}


def plan_new_args(line):
    """``line`` read as a shell would (shlex), then by ``alr``'s own parser: the namespace
    ``alr plan new`` gets. A line that is not one command of ``alr plan new`` fails here."""
    words = shlex.split(line)
    assert words[:3] == ["alr", "plan", "new"], words
    # read with the shell's operators too: an unquoted | ; & < or > would be a word of its own
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    assert list(lexer) == words, "the line holds a shell operator"
    args = viewer_cli.build_parser().parse_args(words[1:])
    assert args.plan_command == "new"
    return args


def plan_new_help(capsys):
    with pytest.raises(SystemExit):
        viewer_cli.build_parser().parse_args(["plan", "new", "--help"])
    return capsys.readouterr().out


def test_a_project_starting_with_a_dash_prints_a_command_alr_plan_new_reads(tmp_path, capsys):
    out, _ = site_of(tmp_path, [spend(1.5, project="-h", emitted="2026-10-05T00:00:00Z")])
    [line] = plan_commands(out)["Project -h"]
    assert line == "alr plan new --project=-h --basis metered --from plan.json"
    args = plan_new_args(line)
    assert (args.project, args.basis, args.from_file, args.by) == (
        "-h", "metered", "plan.json", None)
    shown = plan_new_help(capsys)          # every option the line uses is alr plan new's
    for option in ("--project PROJECT", "--basis {metered,api-equivalent}", "--from FILE"):
        assert option in shown, option


def test_the_readme_says_one_command_per_basis_as_the_page_prints(tmp_path):
    """The README's sentence on a project with no plan matches the page: commands, one
    per basis the spend holds, both when it holds neither or both."""
    readme = Path(__file__).resolve().parents[1] / "MANUAL.md"
    text = " ".join(readme.read_text(encoding="utf-8").split())
    start = text.index('shows "no plan on record" and the `alr plan new`')
    said = text[start:text.index(".", start)]
    assert said == ('shows "no plan on record" and the `alr plan new` commands that would '
                    "create its plans, one per basis its spend holds (both when it holds "
                    "neither or both)"), said
    docs = [spend(1, project="one.basis", basis="metered", emitted="2026-10-05T00:00:00Z"),
            spend(2, project="two.bases", basis="metered", emitted="2026-10-05T00:00:00Z"),
            spend(3, project="two.bases", basis="api-equivalent", emitted="2026-10-05T00:00:00Z"),
            spend(4, project="no.basis", basis=None, emitted="2026-10-05T00:00:00Z")]
    out, _ = site_of(tmp_path, docs)
    counts = {title: len(lines) for title, lines in plan_commands(out).items()}
    assert counts == {"Project one.basis": 1, "Project two.bases": 2, "Project no.basis": 2}


def test_a_zero_divisor_shows_n_a_and_its_reason_never_the_bare_word(tmp_path):
    """A fresh plan, accepted before any spend and before its dates: CPI, SPI, the
    first-plan CPI and the leverage are n/a with the reason, never "undefined"."""
    docs = [plan(tasks=[{"task": "a", "budget_usd": 10, "planned_start": "2026-11-01",
                         "planned_finish": "2026-11-05", "human_baseline": [
                             {"role": "dev", "hours": 1, "rate_usd": 100}],
                         "baseline_method": "estimate"}]),
            acc("a", 1, "2026-10-02T00:00:00Z")]
    out, doc = site_of(tmp_path, docs)
    [entry] = doc["ev"]["plans"]
    assert (entry["cpi"], entry["spi"], entry["worth"]["leverage"]) == ("undefined",) * 3
    page = run_page(out)
    assert page["error"] is None
    section = ev_section(page["tree"])
    [(_, block)] = blocks(section)
    tables = tables_in(block)
    figures = {row[0]: row[1] for row in part(tables, 1, "figures")[1:]}
    assert (figures["CPI"], figures["SPI"]) == ("n/a (no spend yet)", "n/a (nothing planned yet)")
    first = {row[0]: row[1] for row in part(tables, 1, "first plan")[1:]}
    assert first["CPI"] == "n/a (no spend yet)"
    worth = part(tables, 1, "worth it")[1:]
    assert [row[6] for row in worth] == ["n/a (no spend yet)", "n/a (no spend yet)"]
    assert not any("undefined" in t for t in texts(section))


def test_cpi_over_an_ac_of_0_that_is_only_a_lower_bound_says_the_spend_is_not_known(tmp_path):
    """Spend booked with a null cost: AC is 0.00 only as a lower bound, so CPI and the
    first-plan CPI are n/a because the spend is not known, never "no spend yet"."""
    docs = [plan(), acc("a", 1, "2026-10-02T00:00:00Z"), spend(None, task="a")]
    out, doc = site_of(tmp_path, docs)
    [entry] = doc["ev"]["plans"]
    assert entry["ac"]["lower_bound"] is True and entry["cpi"] == "undefined"
    page = run_page(out)
    assert page["error"] is None
    section = ev_section(page["tree"])
    [(_, block)] = blocks(section)
    tables = tables_in(block)
    figures = {row[0]: row[1:] for row in part(tables, 1, "figures")[1:]}
    assert figures["AC, actual cost in this basis (USD)"] == ["0.00 (at least)"]
    assert figures["CPI"] == ["n/a (spend not known)"]
    first = {row[0]: row[1] for row in part(tables, 1, "first plan")[1:]}
    assert first["CPI"] == "n/a (spend not known)"


def test_every_figure_shows_two_places_whatever_its_scale(tmp_path):
    """Budgets written 18, 18.0 and 0.4 and a cost of 10.831482 show 18.00, 18.00, 0.40
    and 10.83; CPI and SPI show two places too. The data keeps every digit."""
    dates = {"planned_start": "2026-10-01", "planned_finish": "2026-10-02"}
    docs = [plan(tasks=[{"task": "a", "budget_usd": 18, **dates},
                        {"task": "b", "budget_usd": 18.0, **dates},
                        {"task": "c", "budget_usd": 0.4, **dates}]),
            acc("a", 1, "2026-10-02T00:00:00Z"), spend(10.831482, task="a")]
    out, doc = site_of(tmp_path, docs)
    [entry] = doc["ev"]["plans"]
    assert (entry["ac"]["cost_usd"], entry["cpi"]) == ("10.831482", "1.661822")
    page = run_page(out)
    assert page["error"] is None
    [(_, block)] = blocks(ev_section(page["tree"]))
    tables = tables_in(block)
    figures = {row[0]: row[1] for row in part(tables, 1, "figures")[1:]}
    assert [figures[k] for k in ("BAC, budget at completion (USD)", "EV, earned value, 0/100 (USD)",
                                 "AC, actual cost in this basis (USD)", "PV, planned value (USD)",
                                 "CPI", "SPI")] == ["36.40", "18.00", "10.83", "36.40", "1.66", "0.49"]
    rows = part(tables, 1, "tasks")[1:]
    assert [(r[0], r[2], r[6]) for r in rows] == [
        ("a", "18.00", "10.83"), ("b", "18.00", "0.00"), ("c", "0.40", "0.00")]
    check_plan(entry, 1, block, doc["ev"]["as_of"])


def test_the_as_of_reads_to_the_second_in_utc_and_generated_at_names_its_zone(tmp_path):
    path = write_jsonl(tmp_path / "t.jsonl", [plan(issued_at="2026-12-01T00:00:00Z")])
    doc = build_data([path], tz="utc", as_of=at("2026-10-19T19:00:00.123456-05:00"))
    doc["header"]["generated_at"] = "2026-10-19T19:00:01-05:00"
    site.write_site(tmp_path / "site", doc)
    assert doc["ev"]["as_of"] == "2026-10-20T00:00:00.123456Z"
    page = run_page(tmp_path / "site")
    assert page["error"] is None
    said = texts(page["tree"])
    # written with their T, so a clock time never stands alone in this file (the leak scan)
    as_of = "2026-10-20T00:00:00".replace("T", " ") + " UTC"
    generated = "2026-10-19T19:00:01".replace("T", " ") + " UTC-05:00"
    assert f"As of {as_of}." in said
    assert generated in said                                  # the header's Generated at
    assert any(f"issued as of {as_of}:" in t for t in said)
    assert not any(".123456" in t for t in said)


def test_a_redacted_build_prints_no_command_or_hint_for_a_token(tmp_path):
    """A redacted build names a project by its token, which no plan can be issued for:
    the no-plan block says "no plan on record" and prints no command and no hint."""
    out, doc = site_of(tmp_path, [spend(1.5, project="P7", emitted="2026-10-05T00:00:00Z")],
                       name="red", redact=True, redact_key=KEY)
    [entry] = doc["ev"]["no_plan"]
    page = run_page(out)
    assert page["error"] is None
    block = dict(blocks(ev_section(page["tree"])))[f"Project {entry['project']}"]
    said = texts(block)
    assert "no plan on record" in said
    assert not any("alr plan" in t or "would create one" in t for t in said), said
    assert not any("alr plan" in t for t in texts(page["tree"]))


PLAN_JSON = '{"tasks": [{"task": "t1", "budget_usd": "1"}]}'


@pytest.mark.parametrize("principal", [None, "owner-1"])
def test_a_printed_line_pasted_as_it_is_never_issues_a_plan_under_a_stand_in(
        tmp_path, monkeypatch, capsys, principal):
    """The page's line names no issuer: alr takes ``$ALR_PRINCIPAL``, else refuses and
    writes nothing. It never writes a plan whose ``issued_by`` the page chose."""
    out, _ = site_of(tmp_path, [spend(1.5, project="P7", emitted="2026-10-05T00:00:00Z")])
    [line] = plan_commands(out)["Project P7"]
    assert "--by" not in shlex.split(line) and "<" not in line and ">" not in line, line
    (tmp_path / "plan.json").write_text(PLAN_JSON, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    sink = tmp_path / "pasted.jsonl"
    if principal is None:
        monkeypatch.delenv("ALR_PRINCIPAL", raising=False)
    else:
        monkeypatch.setenv("ALR_PRINCIPAL", principal)
    capsys.readouterr()
    code = viewer_cli.main(shlex.split(line)[1:] + ["--file", str(sink)], out=io.StringIO())
    err = capsys.readouterr().err
    if principal is None:
        assert code == 2 and not sink.exists(), (code, err)
        assert "--by NAME or $ALR_PRINCIPAL" in err, err
    else:
        assert code == 0, err
        [doc] = [json.loads(x) for x in sink.read_text(encoding="utf-8").splitlines()]
        assert doc["issued_by"] == principal


def test_a_project_with_two_bases_prints_one_command_per_basis(tmp_path, capsys):
    docs = [spend(1, project="two.bases", basis="metered", emitted="2026-10-05T00:00:00Z"),
            spend(2, project="two.bases", basis="api-equivalent", emitted="2026-10-05T00:00:00Z"),
            spend(3, project="no.basis", basis=None, emitted="2026-10-05T00:00:00Z")]
    out, _ = site_of(tmp_path, docs)
    commands = plan_commands(out)
    for title in ("Project two.bases", "Project no.basis"):   # both bases, or neither
        lines = commands[title]
        assert len(lines) == 2 and not any("|" in line for line in lines), lines
        parsed = [plan_new_args(line) for line in lines]
        assert [a.basis for a in parsed] == ["metered", "api-equivalent"]
        assert {a.project for a in parsed} == {title.split(" ", 1)[1]}
    assert "{metered,api-equivalent}" in plan_new_help(capsys)


def test_a_project_holding_shell_characters_is_quoted_as_one_word(tmp_path):
    """The project is one shell word whatever it holds (a page reads only the data)."""
    path = write_jsonl(tmp_path / "s.jsonl", [spend(1, project="P9", emitted="2026-10-05T00:00:00Z")])
    doc = build_data([path], tz="utc", as_of=at(AS_OF))
    odd = "it's $(x) `y` a|b; -h"
    doc["ev"]["no_plan"][0]["project"] = odd
    site.write_site(tmp_path / "site", doc)
    [line] = plan_commands(tmp_path / "site")[f"Project {odd}"]
    assert shlex.split(line)[3] == f"--project={odd}"
    assert plan_new_args(line).project == odd


def test_hostile_values_reach_the_page_as_text_only(tmp_path):
    out, _ = site_of(tmp_path, corpus())
    data = (out / "data.js").read_text(encoding="utf-8")
    # ASCII only, so no line or paragraph separator either
    assert data.isascii() and not set("<>&") & set(data)
    page = run_page(out)
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    section = ev_section(page["tree"])
    said = "\n".join(texts(section))
    for value in (OWNER, REVIEWER, REQUEST, P, Q):
        assert value in said, value
    assert not any(bad in said for bad in ("NaN", "Infinity", "[object"))
    for node in walk(page["tree"]):
        for name, value in node.get("attrs", {}).items():
            for hostile in (OWNER, REVIEWER, REQUEST, *ATTACKS.values()):
                assert hostile not in value, (name, value)


def test_redact_shows_the_tokens_exactly_as_the_data_has_them(tmp_path):
    out, doc = site_of(tmp_path, corpus(), name="red", redact=True, redact_key=KEY)
    ev = doc["ev"]
    page = run_page(out)
    shown = blocks(ev_section(page["tree"]))
    for n, (entry, (title, block)) in enumerate(zip(ev["plans"], shown), 1):
        assert title == f"Project {entry['project']}, {title_case(shown_basis(entry['cost_basis']) + ' basis')}"
        check_plan(entry, n, block, ev["as_of"])
    said = "\n".join(texts(page["tree"]))
    for raw in (OWNER, REVIEWER, REQUEST, "onerror.alert", "x.onload.y"):
        assert raw not in said, raw
    metered = next(p for p in ev["plans"] if p["cost_basis"] == "metered")
    [token] = metered["ac_straddling_corrections"]["request_ids"]
    assert token.startswith("req_") and token in said
    assert json.dumps(ev).count("req_") >= 1


# ---------------------------------------------------------------- the ways back up the page

UP = chr(0x2191)


def headings_with_id(tree, ident):
    return [n for n in walk(tree) if n.get("tag") in ("h2", "h3") and n["attrs"].get("id") == ident]


def test_earned_value_links_back_to_worth_it_under_its_heading(tmp_path):
    out, _doc = site_of(tmp_path, corpus())
    page = run_page(out)
    assert page["error"] is None
    heading, back = ev_section(page["tree"])["children"][:2]
    assert heading["tag"] == "h2" and heading["attrs"] == {"id": "earned-value", "aria-label": "Earned Value"}
    assert back["tag"] == "p" and back["class"] == "note" and back["attrs"] == {}
    [link] = back["children"]
    assert link["tag"] == "a" and link["attrs"] == {"href": "#worth-it"}
    assert text_of(link) == UP + " Back to Worth It"
    [target] = headings_with_id(page["tree"], "worth-it")       # the one target, on the page
    assert target["tag"] == "h2" and heading_text(target) == "Worth It"
    assert unsafe_nodes(page["tree"]) == []


REFUSED = {"mode": "custom", "from": "2026-10-10", "to": "2026-10-01"}     # first day after last
SHOWN = {"mode": "all"}


def worth_it_links(tree):
    """The links to Worth it outside the contents (whose entry is checked in test_dashboard_page_map)."""
    contents = {id(n) for nav in walk(tree) if nav.get("tag") == "nav" for n in walk(nav)}
    return [n for n in walk(tree) if n.get("tag") == "a" and n["attrs"].get("href") == "#worth-it"
            and id(n) not in contents]


def test_a_refused_period_draws_no_worth_it_and_earned_value_has_no_way_back_to_it(tmp_path):
    out, _doc = site_of(tmp_path, corpus())
    page = run_page(out, period=REFUSED)
    assert page["error"] is None
    assert headings_with_id(page["tree"], "worth-it") == []
    assert worth_it_links(page["tree"]) == []
    heading, back = ev_section(page["tree"])["children"][:2]
    assert heading["attrs"] == {"id": "earned-value", "aria-label": "Earned Value"}
    assert back["tag"] == "p" and back["children"] == [] and back["hidden"] is True
    assert unsafe_nodes(page["tree"]) == []


def test_the_way_back_to_worth_it_returns_when_the_period_is_fixed(tmp_path):
    out, _doc = site_of(tmp_path, corpus())
    page = run_page(out, period=[REFUSED, SHOWN])
    assert page["error"] is None
    [target] = headings_with_id(page["tree"], "worth-it")
    [link] = worth_it_links(page["tree"])
    back = ev_section(page["tree"])["children"][1]
    assert back["children"] == [link] and back["hidden"] is False
    assert text_of(link) == UP + " Back to Worth It" and heading_text(target) == "Worth It"


def glossary_section(tree):
    for node in walk(tree):
        if node.get("tag") == "section" and any(
                c.get("tag") == "h2" and heading_text(c) == "Glossary" for c in node["children"]):
            return node
    raise AssertionError("no Glossary")


def test_the_glossary_links_back_to_the_first_plans_figures_heading(tmp_path):
    out, doc = site_of(tmp_path, corpus())
    assert len(doc["ev"]["plans"]) == 2
    page = run_page(out)
    assert page["error"] is None
    # one Figures heading per plan; only the first plan's carries the id, so it is the page's one
    figures = [n for n in walk(ev_section(page["tree"])) if n.get("tag") == "h3" and text_of(n) == "Figures"]
    assert len(figures) == 2
    assert figures[0]["attrs"] == {"id": "ev-figures"} and figures[1]["attrs"] == {}
    assert headings_with_id(page["tree"], "ev-figures") == [figures[0]]
    first_block = blocks(ev_section(page["tree"]))[0][1]
    assert figures[0] in first_block["children"]
    heading, back = glossary_section(page["tree"])["children"][:2]
    assert heading["attrs"] == {"id": "glossary", "aria-label": "Glossary"}
    assert back["tag"] == "p" and back["class"] == "note" and back["attrs"] == {}
    [link] = back["children"]
    assert link["tag"] == "a" and link["attrs"] == {"href": "#ev-figures"}
    assert text_of(link) == UP + " Back to Earned Value Figures"
    assert unsafe_nodes(page["tree"]) == []


NOT_YET = "2026-11-01T00:00:00Z"      # issued after AS_OF: the plan is not in force


def test_a_first_plan_not_in_force_leaves_the_id_to_the_first_figures_heading_drawn(tmp_path):
    docs = [plan(1, project="a.later", issued_at=NOT_YET), plan(1, project="b.now")]
    out, doc = site_of(tmp_path, docs)
    assert [(p["project"], p["status"]) for p in doc["ev"]["plans"]] == [
        ("a.later", "not_issued"), ("b.now", "in_force")]
    page = run_page(out)
    assert page["error"] is None
    shown = blocks(ev_section(page["tree"]))
    assert [title for title, _ in shown] == ["Project a.later, Metered Basis", "Project b.now, Metered Basis"]
    assert not [n for n in walk(shown[0][1]) if n.get("tag") == "h3" and text_of(n) == "Figures"]
    [target] = headings_with_id(page["tree"], "ev-figures")
    assert text_of(target) == "Figures" and target in shown[1][1]["children"]
    [link] = [n for n in walk(glossary_section(page["tree"])) if n.get("tag") == "a" and n["class"] != "totop"]
    assert link["attrs"] == {"href": "#ev-figures"}
    assert text_of(link) == UP + " Back to Earned Value Figures"


def test_with_no_plan_in_force_the_glossary_has_no_way_back(tmp_path):
    out, doc = site_of(tmp_path, [plan(1, project="a.later", issued_at=NOT_YET)])
    assert [p["status"] for p in doc["ev"]["plans"]] == ["not_issued"]
    page = run_page(out)
    assert page["error"] is None
    assert headings_with_id(page["tree"], "ev-figures") == []
    section = glossary_section(page["tree"])
    assert not [n for n in walk(section) if n.get("tag") == "a" and n["class"] != "totop"]
    assert [c["tag"] for c in section["children"]] == ["h2", "ul"]


def test_with_no_plan_the_glossary_has_no_way_back_to_a_figures_table(tmp_path):
    out, doc = site_of(tmp_path, [spend(1.5, project=Q, emitted="2026-10-05T00:00:00Z")])
    assert doc["ev"]["plans"] == []
    page = run_page(out)
    assert page["error"] is None
    assert headings_with_id(page["tree"], "ev-figures") == []
    section = glossary_section(page["tree"])
    assert not [n for n in walk(section) if n.get("tag") == "a" and n["class"] != "totop"]
    assert [c["tag"] for c in section["children"]] == ["h2", "ul"]


def test_the_ac_minimum_note_source_spaces_its_concatenation():
    """The page writes every string concatenation as ``" + (``, the AC minimum note too."""
    page_js = (Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
               / "dashboard.js").read_text(encoding="utf-8")
    assert '"AC is a minimum: " + (typeof straddle.count' in page_js
    assert '" +(' not in page_js


def test_the_status_column_of_the_tasks_table_never_breaks_a_word(tmp_path):
    """The stylesheet lets a cell break anywhere (overflow-wrap: anywhere), which split
    "accepted" into "accepte" and "d" in a narrow column. The Status column carries the
    class the stylesheet keeps on one line; no other column of the table does."""
    out, doc = site_of(tmp_path, corpus())
    page = run_page(out)
    assert page["error"] is None
    n = [p["cost_basis"] for p in doc["ev"]["plans"]].index("metered") + 1
    block = blocks(ev_section(page["tree"]))[n - 1][1]
    wanted = f"Earned value plan {n}: tasks"
    wrap = next(node for node in walk(block) if node.get("tag") == "div"
                and node["class"] == "tablewrap" and node["attrs"]["aria-label"] == wanted)
    table = wrap["children"][0]
    rows = [tr for tr in table["children"] if tr.get("class") != "detailrow"]
    assert len(rows) > 1
    for tr in rows:
        classes = [c["class"] for c in tr["children"]]
        assert "nowrap" in classes[1].split(), classes
        assert not any("nowrap" in c.split() for i, c in enumerate(classes) if i != 1), classes
    css = (Path(__file__).resolve().parent.parent / "alr_emit" / "dashboard" / "static"
           / "dashboard.css").read_text(encoding="utf-8")
    assert ".tablewrap td.nowrap" in css and "white-space: nowrap" in css
