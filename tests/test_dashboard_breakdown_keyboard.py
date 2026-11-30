"""Every Breakdown control can be reached and used from the keyboard."""

from __future__ import annotations

from pathlib import Path

import pytest
from dashboard_page_support import VIEW_TABLE_LABELS, build_site, require_node, run_page, text_of, walk
from dashboard_view_support import code_of, control, data_of, drive, section_of
from test_dashboard_pivot import rich

CSS = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.css"
NATIVE = {"button", "input", "select", "a"}


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("keyboard"), rich(), "site", "--tz", "utc")


def with_parents(node, parent=None):
    yield node, parent
    for child in node.get("children", []):
        if "tag" in child:
            yield from with_parents(child, node)


def tab_order(tree):
    """Elements a Tab key visits, in document order: native controls, and an element with
    tabindex 0 (named by its aria-label), not hidden by themselves or a parent."""
    found = []

    def visit(node, hidden):
        hidden = hidden or node.get("hidden", False)
        stop = node.get("tag") in ("button", "select", "input") or node.get("attrs", {}).get("tabindex") == "0"
        if stop and not hidden:
            found.append(node)
        for child in node.get("children", []):
            if "tag" in child:
                visit(child, hidden)

    visit(section_of(tree), False)
    return [n["attrs"].get("data-ctl") or n["attrs"].get("aria-label") for n in found]


def is_the_table_stop(node):
    """The one stop that is not a control: the Breakdown table's scrolling region, exactly."""
    return (node.get("tag") == "div" and node.get("class") == "tablewrap"
            and node.get("attrs") == {"tabindex": "0", "role": "region", "aria-label": "Breakdown table"}
            and "Breakdown table" in VIEW_TABLE_LABELS and not node.get("listens")
            and [c.get("tag") for c in node.get("children", [])] == ["table"])


def check_the_stops(section):
    """Every Breakdown stop but the table's region is a native control with no tabindex."""
    stops = [n for n in walk(section) if "tabindex" in n.get("attrs", {})]
    assert len(stops) == 1 and is_the_table_stop(stops[0]), [n.get("attrs") for n in stops]
    for node in walk(section):
        if {"click", "keydown", "change", "input"} & set(node.get("listens", [])):
            assert node["tag"] in NATIVE, node["tag"]            # no div or span stands in for a control


def test_the_tab_order_is_the_reading_order_and_every_stop_is_a_native_control(site):
    page = run_page(site)
    order = tab_order(page["tree"])
    # no synthetic switch: these files hold no synthetic record, so it is hidden (it would change nothing)
    head = ["rows-1", "rows-2", "columns", "measure", "breakdown-mode"]
    toggles = [f"filter-toggle:{d}" for d in ("project", "task", "client", "cost_center", "work_type", "credential", "agent",
                                              "model", "provider", "harness", "harness_version", "task_class",
                                              "outcome", "session", "tag", "day", "week", "month")]
    # the 18 filter toggles, Expand all, the Breakdown table (its keyboard-scrollable region) and
    # each of its rows' +/- buttons, Download CSV
    rows = [n for n in order if n == "row-more"]
    assert rows and order == [*head, *toggles, "expand-all", "Breakdown table", *rows, "download-csv"]
    check_the_stops(section_of(page["tree"]))


def test_the_date_boxes_and_the_open_picker_join_the_tab_order_only_when_shown(site):
    custom = tab_order(drive(site, {"ctl": "breakdown-mode", "set": "custom"})["tree"])
    assert custom[4:8] == ["breakdown-mode", "breakdown-from", "breakdown-to", "filter-toggle:project"]
    opened = tab_order(drive(site, {"ctl": "filter-toggle:model", "click": True})["tree"])
    at = opened.index("filter-toggle:model")
    assert opened[at + 1] == "filter-search:model" and opened[at + 2].startswith("filter-opt:model:")
    assert opened[opened.index("filter-clear:model") + 1] == "filter-toggle:provider"


def test_every_control_has_a_name_a_screen_reader_can_read(site):
    page = run_page(site)
    for node, parent in with_parents(section_of(page["tree"])):
        if node["tag"] in ("select", "input"):
            named = "aria-label" in node["attrs"] or (parent["tag"] == "label" and text_of(parent) != "")
            assert named, node["attrs"]
        if node["tag"] == "button":
            assert text_of(node) != ""


def test_opening_a_picker_puts_the_cursor_in_its_search_box_and_escape_returns_it(site):
    opened = drive(site, {"ctl": "filter-toggle:model", "click": True})
    assert opened["steps"][-1]["focus"] == "filter-search:model"
    assert control(opened["tree"], "filter-toggle:model")["attrs"]["aria-expanded"] == "true"
    closed = drive(site, {"ctl": "filter-toggle:model", "click": True}, {"ctl": "filter-search:model", "key": "Escape"})
    assert closed["steps"][-1]["focus"] == "filter-toggle:model"
    assert control(closed["tree"], "filter-toggle:model")["attrs"]["aria-expanded"] == "false"
    assert control(closed["tree"], "filter-toggle:model")["hidden"] is False
    body = next(n for n, p in with_parents(section_of(closed["tree"])) if n.get("class") == "pickerbody"
                and p["children"][0]["attrs"]["data-ctl"] == "filter-toggle:project")
    assert body["hidden"] is True


def test_enter_on_a_value_picks_it_like_space_does(site):
    doc = data_of(site)
    code = code_of(doc, "model", "m-a")
    enter = drive(site, {"ctl": "filter-toggle:model", "click": True},
                  {"ctl": f"filter-opt:model:{code}", "key": "Enter"})
    space = drive(site, {"ctl": "filter-toggle:model", "click": True}, {"ctl": f"filter-opt:model:{code}", "click": True})
    assert enter["view"]["config"]["filters"] == space["view"]["config"]["filters"] == {"model": [str(code)]}
    assert enter["hash"] == space["hash"] and enter["view"]["table"] == space["view"]["table"]
    again = drive(site, {"ctl": "filter-toggle:model", "click": True},
                  {"ctl": f"filter-opt:model:{code}", "key": "Enter"}, {"ctl": f"filter-opt:model:{code}", "key": "Enter"})
    assert again["view"]["config"]["filters"] == {}
    assert control(again["tree"], "filter-toggle:model")["children"][0]["text"] == "Model (any)"


def test_other_keys_on_a_value_do_nothing(site):
    doc = data_of(site)
    code = code_of(doc, "model", "m-a")
    page = drive(site, {"ctl": "filter-toggle:model", "click": True}, {"ctl": f"filter-opt:model:{code}", "key": "a"},
                 {"ctl": f"filter-opt:model:{code}", "key": "Tab"})
    assert page["view"]["config"]["filters"] == {} and page["replaced"] == []


def test_the_focus_ring_is_never_taken_away():
    css = CSS.read_text(encoding="utf-8")
    assert ":focus-visible" in css
    assert "outline: none" not in css and "outline:none" not in css and "outline: 0" not in css
