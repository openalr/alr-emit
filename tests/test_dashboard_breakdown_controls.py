"""The Breakdown's controls: rows, columns, measure, period and the synthetic switch."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dashboard_page_support import (
    NO_DIMENSION,
    PAGE_DIMENSIONS,
    PAGE_MEASURES,
    PAGE_MODES,
    build_site,
    rec,
    require_node,
    rows_of,
    run_page,
    tables,
    text_of,
    unsafe_nodes,
    walk,
)
from test_dashboard_overview import at
from test_dashboard_pivot import rich


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def section_of(tree):
    return next(n for n in walk(tree) if n.get("tag") == "section" and n["children"]
                and "".join(c.get("text", "") for c in n["children"][0]["children"]) == "Breakdown")


def control(tree, ctl):
    return next(n for n in walk(section_of(tree)) if n.get("attrs", {}).get("data-ctl") == ctl)


def option_pairs(select):
    return [(o["attrs"]["value"], o["children"][0]["text"]) for o in select["children"]]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("controls"), rich(), "site", "--tz", "utc")


def drive(site, *actions):
    page = run_page(site, None, actions=list(actions))
    assert page["error"] is None, page["error"]
    return page


def test_the_breakdown_has_a_control_for_each_choice_and_every_option_value_is_the_pages_own_word(site):
    page = run_page(site)
    assert unsafe_nodes(page["tree"]) == []
    rows = option_pairs(control(page["tree"], "rows-1"))
    assert rows[0] == ("project", "Project (split by turn shares)") and ("model", "Model") in rows and ("week", "Week (Monday)") in rows
    assert option_pairs(control(page["tree"], "rows-2"))[0] == ("none", "(none)")
    assert option_pairs(control(page["tree"], "columns"))[0] == ("none", "(none)")
    measures = option_pairs(control(page["tree"], "measure"))
    assert ("metered", "Metered (USD)") in measures and ("graded_share", "Graded share") in measures
    for ctl in ("breakdown-mode", "breakdown-anchor", "breakdown-from", "breakdown-to", "synthetic"):
        assert control(page["tree"], ctl)
    assert option_pairs(control(page["tree"], "breakdown-mode"))[0] == ("all", "Whole input")


def test_the_period_selector_is_the_overviews_own_control_built_twice(site):
    page = run_page(site)
    overview_modes = option_pairs(next(n for n in walk(page["tree"]) if n.get("attrs", {}).get("data-ctl") == "overview-mode"))
    assert overview_modes == option_pairs(control(page["tree"], "breakdown-mode"))
    assert unsafe_nodes(page["tree"]) == []


def test_the_defaults_are_projects_by_records_over_the_whole_input_without_synthetic_records(site):
    config = run_page(site)["view"]["config"]
    assert (config["down"], config["across"], config["measure"], config["includeSynthetic"]) == (
        ["project"], None, "records", False)
    assert config["period"] == {"mode": "all"}
    day = drive(site, {"ctl": "breakdown-mode", "set": "day"})["view"]["config"]["period"]
    assert day == {"mode": "day", "anchor": "2026-11-02", "from": "2026-11-02", "to": "2026-11-02"}   # the latest day


def test_choosing_rows_a_second_row_a_column_and_a_measure_redraws_the_table(site):
    page = drive(site, {"ctl": "rows-1", "set": "model"}, {"ctl": "rows-2", "set": "agent"},
                 {"ctl": "columns", "set": "day"}, {"ctl": "measure", "set": "metered"})
    view = page["steps"][-1]["view"]
    assert view["config"]["down"] == ["model", "agent"] and view["config"]["across"] == "day"
    assert view["config"]["measure"] == "metered"
    assert view["table"]["headers"][:2] == ["Model", "Agent"] and view["table"]["headers"][-1] == "(Total)"
    assert page["steps"][0]["view"]["table"]["headers"][0] == "Model"           # each change redraws at once
    assert page["view"]["table"] == view["table"]


def test_the_period_controls_narrow_the_table(site):
    page = drive(site, {"ctl": "rows-1", "set": "day"}, {"ctl": "breakdown-mode", "set": "day"},
                 {"ctl": "breakdown-anchor", "set": "2026-10-06"})
    view = page["steps"][-1]["view"]
    assert [row[0] for row in view["table"]["body"]] == ["2026-10-06", "(total)"]
    assert view["config"]["period"]["mode"] == "day"
    custom = drive(site, {"ctl": "rows-1", "set": "day"}, {"ctl": "breakdown-mode", "set": "custom"},
                   {"ctl": "breakdown-from", "set": "2026-10-01"}, {"ctl": "breakdown-to", "set": "2026-10-06"})
    assert [r[0] for r in custom["steps"][-1]["view"]["table"]["body"]] == ["2026-10-01", "2026-10-06", "(total)"]


def test_the_breakdown_period_is_its_own_and_leaves_the_overview_alone(site):
    base = run_page(site)
    moved = drive(site, {"ctl": "breakdown-mode", "set": "day"}, {"ctl": "breakdown-anchor", "set": "2026-10-06"})
    assert moved["overview"] == base["overview"]


def test_a_period_that_cannot_be_read_says_so_and_keeps_no_table(site):
    page = drive(site, {"ctl": "breakdown-mode", "set": "custom"}, {"ctl": "breakdown-from", "set": "2026-10-09"},
                 {"ctl": "breakdown-to", "set": "2026-10-01"})
    assert any("after the last day" in t for t in bad_texts(page["tree"]))
    assert not [n for n in walk(section_of(page["tree"])) if n.get("tag") == "table"]


def bad_texts(tree):
    return ["".join(c.get("text", "") for c in n["children"]) for n in walk(section_of(tree))
            if n.get("class") == "bad"]


def test_a_dimension_chosen_twice_is_refused_in_words_and_the_next_choice_recovers(site):
    refused = drive(site, {"ctl": "rows-2", "set": "project"})
    assert any("used twice" in t for t in bad_texts(refused["tree"]))
    assert not [n for n in walk(section_of(refused["tree"])) if n.get("tag") == "table"]
    page = drive(site, {"ctl": "rows-2", "set": "project"}, {"ctl": "rows-2", "set": "model"})
    assert page["steps"][-1]["view"]["config"]["down"] == ["project", "model"]
    assert not any(bad_texts(page["tree"]))


def test_the_synthetic_switch_is_off_by_default_and_counted_when_on(tmp_path):
    docs = [rec(**at("10-01")), rec(synthetic=True, **at("10-02")), rec(synthetic=True, **at("10-03"))]
    built = build_site(tmp_path, docs, "site", "--tz", "utc", "--include-synthetic")
    page = drive(built, {"ctl": "synthetic", "check": True}, {"ctl": "synthetic", "check": False})
    on, off = (s["view"] for s in page["steps"])
    assert on["config"]["includeSynthetic"] is True and on["result"]["records"] == 3
    assert off["config"]["includeSynthetic"] is False and off["result"]["synthetic_left_out"] == 2
    assert run_page(built)["view"]["config"]["includeSynthetic"] is False


def _page_words(tree):
    """Every text on the page and every attribute value, lower-cased (a hidden switch's label included)."""
    out = []
    for node in walk(tree):
        if "text" in node:
            out.append(node["text"].lower())
        out.extend(str(v).lower() for k, v in node.get("attrs", {}).items() if k not in ("data-ctl", "id"))
    return out


def _visible_synthetic_texts(tree):
    found = []

    def visit(node, hidden):
        hidden = hidden or node.get("hidden") is True
        if "text" in node and "synthetic" in node["text"].lower() and not hidden:
            found.append(node["text"])
        for child in node.get("children", []):
            visit(child, hidden)
    visit(tree, False)
    return found


def test_files_with_no_synthetic_record_never_mention_one(tmp_path):
    built = build_site(tmp_path, [rec(**at("10-01")), rec(**at("10-02"))], "site", "--tz", "utc")
    page = run_page(built)
    # the shown input path holds the test's own temporary directory name, which pytest takes from
    # this test's name: it is the input's path, not a mention of synthetic records
    place = str(tmp_path).lower()
    assert [t for t in _visible_synthetic_texts(page["tree"]) if place not in t.lower()] == []
    assert not [w for w in _page_words(page["tree"])
                if "synthetic" in w and "include synthetic" not in w and place not in w]
    for ctl in ("synthetic", "sessions-synthetic"):       # the switches stay in the page, hidden and unchanged
        found = [n for n in walk(page["tree"]) if n.get("attrs", {}).get("data-ctl") == ctl]
        assert len(found) == 1


@pytest.mark.parametrize("include", [False, True])
def test_files_with_synthetic_records_have_one_data_health_line_and_the_switches(tmp_path, include):
    docs = [rec(**at("10-01")), rec(synthetic=True, **at("10-02")), rec(synthetic=True, **at("10-03"))]
    built = build_site(tmp_path, docs, "site", "--tz", "utc", *(["--include-synthetic"] if include else []))
    page = run_page(built)
    lines = [n for n in walk(page["tree"]) if n.get("attrs", {}).get("id") == "health-synthetic"]
    assert len(lines) == 1
    said = text_of(lines[0])
    assert said.startswith("Synthetic records (test or demo data; no alr adapter writes them): ")
    if include:
        assert "2 in this build, left out of the Breakdown and Sessions until you include them." in said
        hrefs = [n["attrs"]["href"] for n in walk(lines[0]) if n.get("tag") == "a"]
        assert hrefs == ["#breakdown-synthetic", "#sessions-synthetic"]
        for target in ("breakdown-synthetic", "sessions-synthetic"):
            box = next(n for n in walk(page["tree"]) if n.get("attrs", {}).get("id") == target)
            assert box["hidden"] is False and "Include synthetic records" in text_of(box)
    else:
        # the count is said once, in the check table's synthetic_left_out row; the line does not repeat it
        assert said.endswith("some left out when this dashboard was built (synthetic_left_out above).")
        assert not any(ch.isdigit() for ch in said)
        assert not [n for n in walk(lines[0]) if n.get("tag") == "a"]
        checks = next(rows_of(t) for t in tables(page["tree"]) if rows_of(t)[0] == ["Check", "Count"])
        assert ["synthetic_left_out", "2"] in checks


def test_hostile_values_never_reach_an_option_value(tmp_path):
    docs = [rec(model="<img src=x onerror=alert(1)>", agent_id="\"><script>alert(1)</script>", **at("10-01"))]
    page = run_page(build_site(tmp_path, docs, "site", "--tz", "utc"))
    values = [n["attrs"]["value"] for n in walk(section_of(page["tree"])) if "value" in n.get("attrs", {})]
    assert values and not any("<" in v or '"' in v for v in values)
    assert unsafe_nodes(page["tree"]) == []


def test_an_attribute_carrying_a_lowercase_record_string_is_unsafe():
    """The value, control-name and label pins are the page's own words, not a character class a
    lowercase record string would also fit."""
    def node(name, value):
        return {"tag": "input", "class": "", "attrs": {name: value}, "children": []}

    for name, value in (("value", "acme"), ("value", "model_a"), ("data-ctl", "filter-opt:model:acme"),
                        ("data-ctl", "filter-toggle:acme"), ("data-ctl", "acme"),
                        ("aria-label", "Search acme values")):
        assert unsafe_nodes(node(name, value)) == [f"attribute {name}={value!r} on input"], (name, value)
    for name, value in (("value", "model"), ("value", "none"), ("value", "graded_share"), ("value", "custom"),
                        ("value", "-2"), ("data-ctl", "filter-opt:model:-1"), ("data-ctl", "breakdown-anchor"),
                        ("aria-label", "Search Week (Monday) values")):
        assert unsafe_nodes(node(name, value)) == [], (name, value)


def test_the_closed_vocabulary_is_the_pages_own_lists():
    source = (Path(__file__).resolve().parent.parent / "alr_emit" / "dashboard" / "static" / "dashboard.js").read_text(
        encoding="utf-8")
    dims = dict(re.findall(r'\{ id: "([a-z_]+)", label: "([^"]+)", kind:', source))
    assert dims == PAGE_DIMENSIONS
    block = source[source.index("var MEASURES = ["):]
    assert re.findall(r'\["([a-z_]+)", "', block[:block.index("];")]) == list(PAGE_MEASURES)
    assert re.findall(r'\["([a-z]+)", "', re.search(r"var MODES = \[(.*)\];", source).group(1)) == list(PAGE_MODES)
    assert f'var NO_DIMENSION = "{NO_DIMENSION}";' in source


def test_every_open_picker_on_lowercase_records_carries_only_the_pages_own_words(tmp_path):
    docs = [rec(model="falcon", agent_id="builder", session_id="morning", harness="toolbox",
                tags=["project:acme", "client:globex", "task:payroll", "cost_center:ops", "docs"], **at("10-01")),
            rec(model="heron", agent_id="checker", tags=["project:zenith"], **at("10-02"))]
    built = build_site(tmp_path, docs, "site", "--tz", "utc")
    page = drive(built, *({"ctl": f"filter-toggle:{dim}", "click": True} for dim in PAGE_DIMENSIONS))
    boxes = [n for n in walk(section_of(page["tree"])) if n.get("attrs", {}).get("type") == "checkbox"
             and n["attrs"].get("data-ctl", "").startswith("filter-opt:")]
    assert len(boxes) > len(PAGE_DIMENSIONS)                    # every picker is open and lists its values
    assert unsafe_nodes(page["tree"]) == []
