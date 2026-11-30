"""The breakdown engine: rows by one or two dimensions and an optional column dimension."""

from __future__ import annotations

from collections import Counter

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    walk,
)
from test_dashboard_overview import at


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def shown(tmp_path, docs, configs, *flags):
    """The page's results for ``configs``; the build is in UTC so a day is the record's UTC day."""
    site = build_site(tmp_path, docs, "site", "--tz", "utc", *flags)
    page = run_page(site, None, pivots=configs)
    assert page["error"] is None, page["error"]
    return page


def counts(result):
    """Row labels (a tuple, one per row dimension) -> that row's record count."""
    return {tuple(r["labels"]): r["figures"]["records"] for r in result["lines"]}


# Three records, each with a distinct value in every dimension, and one with none of them.
FIELDS = {
    "r1": dict(  # noqa: C408
        agent_id="ag-1", model="m-a", provider="pv-1", harness="h-1", harness_version="1.0",
        task_class="review", session_id="s-1", credential={"label": "cred-1"}, outcome="ok",
        tags=["project:p1", "task:t1", "client:c1", "cost_center:cc1", "alpha"], day="10-01"),
    "r2": dict(  # noqa: C408
        agent_id="ag-2", model="m-b", provider="pv-2", harness="h-2", harness_version="2.0",
        task_class="build", session_id="s-2", credential={"label": "cred-2"}, outcome="error",
        tags=["project:p2", "task:t2", "client:c2", "cost_center:cc2", "alpha", "beta"], day="10-06"),
    "r3": dict(  # noqa: C408
        agent_id="ag-1", model=None, provider=None, harness=None, harness_version=None,
        task_class=None, session_id=None, credential=None, outcome="ok", tags=[], day="11-02"),
}


def rich():
    docs = []
    for name, fields in FIELDS.items():
        kw = {k: v for k, v in fields.items() if k != "day"}
        docs.append(rec(request_id=name, **kw, **at(fields["day"])))
    return docs


def expected(field, none="(none)"):
    """What a dimension's rows should be: value -> records, with the missing value as ``none``."""
    return dict(Counter((fields[field] or none,) for fields in FIELDS.values()))


DICT_DIMENSIONS = {
    "agent": "agent_id", "model": "model", "provider": "provider", "harness": "harness",
    "harness_version": "harness_version", "task_class": "task_class", "outcome": "outcome",
    "session": "session_id",
}


def test_every_dictionary_dimension_groups_by_its_value_and_names_the_missing_one(tmp_path):
    page = shown(tmp_path, rich(), [{"down": [dim]} for dim in DICT_DIMENSIONS])
    for (dim, field), got in zip(DICT_DIMENSIONS.items(), page["pivots"], strict=True):
        assert counts(got["result"]) == expected(field), dim


def test_the_credential_dimension_groups_by_the_credential_label(tmp_path):
    got = shown(tmp_path, rich(), [{"down": ["credential"]}])["pivots"][0]["result"]
    assert counts(got) == {("cred-1",): 1, ("cred-2",): 1, ("(none)",): 1}


@pytest.mark.parametrize("key", ["project", "task", "client", "cost_center"])
def test_a_reserved_key_dimension_groups_by_its_value_and_names_the_untagged(tmp_path, key):
    got = shown(tmp_path, rich(), [{"down": [key]}])["pivots"][0]["result"]
    values = {"project": ("p1", "p2"), "task": ("t1", "t2"), "client": ("c1", "c2"),
              "cost_center": ("cc1", "cc2")}[key]
    assert counts(got) == {(values[0],): 1, (values[1],): 1, ("(untagged)",): 1}


def test_the_tag_dimension_puts_a_record_in_each_of_its_tags(tmp_path):
    got = shown(tmp_path, rich(), [{"down": ["tag"]}])["pivots"][0]["result"]
    want = Counter()
    for fields in FIELDS.values():
        for tag in fields["tags"] or ["(untagged)"]:
            want[(tag,)] += 1
    assert counts(got) == dict(want)
    assert counts(got)[("alpha",)] == 2 and sum(counts(got).values()) > got["total"]["records"]


def test_day_week_and_month_are_cut_from_the_days_in_the_shown_zone(tmp_path):
    got = shown(tmp_path, rich(), [{"down": ["day"]}, {"down": ["week"]}, {"down": ["month"]}])["pivots"]
    assert counts(got[0]["result"]) == {("2026-10-01",): 1, ("2026-10-06",): 1, ("2026-11-02",): 1}
    # the weeks start on a Monday: 2026-10-01 is a Thursday, 2026-10-06 a Tuesday
    assert counts(got[1]["result"]) == {("2026-09-28",): 1, ("2026-10-05",): 1, ("2026-11-02",): 1}
    assert counts(got[2]["result"]) == {("2026-10",): 2, ("2026-11",): 1}


def test_a_week_and_a_month_cross_a_year_boundary(tmp_path):
    docs = [rec(request_id="a", **at("12-31")), rec(request_id="b", finished_at="2027-01-01T12:00:00Z",
                                                   emitted_at="2027-01-01T12:00:01Z")]
    got = shown(tmp_path, docs, [{"down": ["week"]}, {"down": ["month"]}])["pivots"]
    assert counts(got[0]["result"]) == {("2026-12-28",): 2}      # a Thursday and a Friday, one week
    assert counts(got[1]["result"]) == {("2026-12",): 1, ("2027-01",): 1}


def test_two_row_dimensions_group_by_the_pair(tmp_path):
    got = shown(tmp_path, rich(), [{"down": ["agent", "model"]}])["pivots"][0]["result"]
    assert counts(got) == {("ag-1", "m-a"): 1, ("ag-1", "(none)"): 1, ("ag-2", "m-b"): 1}


def test_a_column_dimension_gives_a_cell_per_row_and_column_and_the_totals_agree(tmp_path):
    got = shown(tmp_path, rich(), [{"down": ["agent"], "across": "month"}])["pivots"][0]["result"]
    assert [c["label"] for c in got["cols"]] == ["2026-10", "2026-11"]
    by_row = {r["labels"][0]: [c["records"] if c else 0 for c in r["cells"]] for r in got["lines"]}
    assert by_row == {"ag-1": [1, 1], "ag-2": [1, 0]}
    for row in got["lines"]:
        assert row["figures"]["records"] == sum(c["records"] for c in row["cells"] if c)
    for i, col in enumerate(got["cols"]):
        assert col["figures"]["records"] == sum(r["cells"][i]["records"] for r in got["lines"] if r["cells"][i])
    assert got["total"]["records"] == sum(r["figures"]["records"] for r in got["lines"]) == 3


def test_rows_are_sorted_with_the_explicit_rows_last(tmp_path):
    docs = [rec(request_id="a", model="zz", **at("10-01")), rec(request_id="b", model="aa", **at("10-02")),
            rec(request_id="c", model=None, **at("10-03")), rec(request_id="d", model="mm", **at("10-04"))]
    got = shown(tmp_path, docs, [{"down": ["model"]}, {"down": ["day"]}])["pivots"]
    assert [r["labels"][0] for r in got[0]["result"]["lines"]] == ["aa", "mm", "zz", "(none)"]
    days = [r["labels"][0] for r in got[1]["result"]["lines"]]
    assert days == sorted(days)


def test_a_period_limits_the_rows_the_pivot_groups(tmp_path):
    configs = [{"down": ["agent"], "period": {"mode": "month", "anchor": "2026-10-15"}},
               {"down": ["agent"], "period": {"mode": "custom", "from": "2026-10-06", "to": "2026-11-02"}},
               {"down": ["agent"], "period": {"mode": "day", "anchor": "2026-12-01"}}]
    got = shown(tmp_path, rich(), configs)["pivots"]
    assert counts(got[0]["result"]) == {("ag-1",): 1, ("ag-2",): 1}
    assert counts(got[1]["result"]) == {("ag-1",): 1, ("ag-2",): 1}
    assert got[2]["result"]["lines"] == [] and got[2]["result"]["total"]["records"] == 0


@pytest.mark.parametrize(("config", "message"), [
    ({"down": ["nope"]}, "unknown dimension"),
    ({"down": []}, "one or two row dimensions"),
    ({"down": ["model", "agent", "day"]}, "one or two row dimensions"),
    ({"down": ["model", "model"]}, "used twice"),
    ({"down": ["model"], "across": "model"}, "used twice"),
    ({"down": ["model"], "across": "nope"}, "unknown dimension"),
    ({"down": ["model"], "measure": "nope"}, "unknown measure"),
    ({"down": ["model"], "period": {"mode": "day", "anchor": "yesterday"}}, "Enter a day"),
])
def test_a_configuration_that_is_not_a_pivot_is_refused_by_name(tmp_path, config, message):
    site = build_site(tmp_path, rich(), "site", "--tz", "utc")
    page = run_page(site, None, pivots=[config])
    assert page["error"] is not None and message in page["error"]


def test_the_default_table_is_by_project_and_is_drawn_without_controls(tmp_path):
    site = build_site(tmp_path, rich(), "site", "--tz", "utc")
    page = run_page(site)
    section = next(n for n in walk(page["tree"])
                   if n.get("tag") == "section" and n["children"] and heading_text(n["children"][0]) == "Breakdown")
    shown_rows = rows_of(tables(section)[0])
    assert shown_rows[0][0] == "Project (Split By Turn Shares)"
    assert [r[0] for r in shown_rows[1:]] == ["p1", "p2", "(untagged)", "(total)"]


def test_a_configured_project_name_is_shown_beside_its_code(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    (cfg / "openalr").mkdir(parents=True)
    (cfg / "openalr" / "config.toml").write_bytes(b'[projects]\np1 = "Project <One>"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    site = build_site(tmp_path, rich(), "site", "--tz", "utc")
    page = run_page(site)
    assert page["error"] is None, page["error"]
    section = next(n for n in walk(page["tree"])
                   if n.get("tag") == "section" and n["children"] and heading_text(n["children"][0]) == "Breakdown")
    shown_rows = rows_of(tables(section)[0])
    # the name is text, never markup; the rows stay one per code
    assert [r[0] for r in shown_rows[1:]] == ["p1 (Project <One>)", "p2", "(untagged)", "(total)"]


def test_project_names_that_are_not_text_are_refused_on_the_page(tmp_path):
    from alr_emit.dashboard import site as site_mod

    site = build_site(tmp_path, rich(), "site", "--tz", "utc")
    data = site / "data.js"
    doc = site_mod.read_data_js(data.read_text(encoding="utf-8"))
    doc["project_names"] = {"p1": {"not": "text"}}
    data.write_bytes(site_mod.data_js(doc).encode("utf-8"))
    page = run_page(site)
    assert page["error"] is not None and "project name" in page["error"]


PROJECT_NOTE = ("Projects are shown by the code in their project tag. "
                "A name in parentheses after a project comes from the [projects] table of the "
                "user's config; it is shown only, and the rows stay one per value.")


def breakdown_children(tree):
    section = next(n for n in walk(tree)
                   if n.get("tag") == "section" and n["children"] and heading_text(n["children"][0]) == "Breakdown")
    return section["children"][-1]["children"]          # the results; the controls come before it


def _wrap_of_one_table(node):
    return node.get("tag") == "div" and node.get("class") == "tablewrap" and \
        [c.get("tag") for c in node["children"]] == ["table"]


def after_the_table(children, config):
    """What the results show right under the table: the table sits in its keyboard-scrollable
    wrap (class tablewrap). With no column dimension (no "across" in ``config``) the table is in two
    rows, and the wrap sits in a holder (div.twotable) whose children are exactly the Expand all
    button and the wrap; with one, the grid stays and the wrap is drawn directly. The next node
    follows the holder, or the wrap."""
    two = not (config or {}).get("across")
    at = next(i for i, n in enumerate(children) if n.get("class") in ("tablewrap", "twotable"))
    node = children[at]
    if two:
        kids = node["children"]
        assert (node.get("tag"), node.get("class")) == ("div", "twotable")
        assert [(k.get("tag"), k.get("class")) for k in kids] == [("button", "expandall"), ("div", "tablewrap")]
        assert _wrap_of_one_table(kids[1])
        assert [c["class"] for c in kids[1]["children"]] == ["tworow"]
    else:
        assert _wrap_of_one_table(node)
        assert [c["class"] for c in node["children"]] == [""]
    return children[at + 1]


@pytest.mark.parametrize("config", [None, {"down": ["project"]}, {"down": ["day"], "across": "project"},
                                    {"down": ["model", "project"]}])
def test_a_table_grouped_by_project_says_under_it_where_the_names_come_from(tmp_path, config):
    site = build_site(tmp_path, rich(), "site", "--tz", "utc")
    page = run_page(site, None, pivots=[config] if config else None)
    assert page["error"] is None
    notes = after_the_table(breakdown_children(page["tree"]), config)
    assert (notes["tag"], notes["class"]) == ("ul", "notes")
    held = [(p["tag"], p["class"], text_of(p)) for li in notes["children"] for p in li["children"]]
    assert held.count(("p", "note", PROJECT_NOTE)) == 1
    assert "[projects]" in PROJECT_NOTE and "shown only" in PROJECT_NOTE


def test_a_table_not_grouped_by_project_has_no_project_note(tmp_path):
    page = shown(tmp_path, rich(), [{"down": ["model"], "across": "day"}])
    assert PROJECT_NOTE not in [text_of(n) for n in breakdown_children(page["tree"])]


TAG_NOTE = "A record is in every one of its tags, so tag rows overlap and do not add up to the total."


@pytest.mark.parametrize(("config", "noted"), [
    ({"down": ["tag"]}, True), ({"down": ["model", "tag"]}, True), ({"down": ["day"], "across": "tag"}, True),
    ({"down": ["model"]}, False), ({"down": ["project"], "across": "day"}, False),
])
def test_a_table_grouped_by_tag_says_its_rows_overlap(tmp_path, config, noted):
    page = shown(tmp_path, rich(), [config])
    # the notes are a list after the table: each one a paragraph in it
    notes = [(p["tag"], p["class"], text_of(p)) for n in breakdown_children(page["tree"])
             for p in ([q for li in n["children"] for q in li["children"]]
                       if (n.get("tag"), n.get("class")) == ("ul", "notes") else [n])]
    assert (("p", "note", TAG_NOTE) in notes) is noted
    assert sum(1 for n in notes if "tag rows" in n[2]) == (1 if noted else 0)
