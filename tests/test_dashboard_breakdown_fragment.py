"""The Breakdown's view in the address fragment: a versioned encoding, round trips, and refusals."""

from __future__ import annotations

import copy
import re
import shutil

import pytest
from dashboard_page_support import build_site, rec, require_node, run_page, unsafe_nodes
from dashboard_view_support import (
    bad_texts,
    code_of,
    control,
    data_of,
    drive,
    open_and_pick,
    section_of,
)
from test_dashboard_hostile import ATTACKS
from test_dashboard_overview import at
from test_dashboard_pivot import rich

NOTE = "This page's address holds a saved table view that could not be read, so the default view is shown."


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("fragment"), rich(), "site", "--tz", "utc")


def without_note(tree):
    """The page tree with the fragment note's place emptied (the one thing a bad fragment may change)."""
    tree = copy.deepcopy(tree)
    section = section_of(tree)
    section["children"][1]["children"] = []
    return tree


def note_of(tree):
    return [c["children"][0]["text"] for c in section_of(tree)["children"][1]["children"]]


def view_of(page):
    """What the page shows: the configuration (only the period fields its mode reads), the table, the CSV."""
    view = page["view"]
    config = copy.deepcopy(view["config"])
    mode = config["period"]["mode"]
    reads = {"all": [], "custom": ["from", "to"]}.get(mode, ["anchor"])
    config["period"] = {k: v for k, v in config["period"].items() if k == "mode" or k in reads}
    return {"config": config, "table": view["table"], "csv": view["csv"]}


KNOWN = [{"ctl": "rows-1", "set": "model"}, {"ctl": "rows-2", "set": "agent"}, {"ctl": "columns", "set": "day"},
         {"ctl": "measure", "set": "metered"}, {"ctl": "synthetic", "check": True},
         {"ctl": "breakdown-mode", "set": "custom"}, {"ctl": "breakdown-from", "set": "2026-10-01"},
         {"ctl": "breakdown-to", "set": "2026-10-31"}]
KNOWN_FRAGMENT = "#v1;d=model.agent;a=day;m=metered;s=1;p=custom,2026-10-01,2026-10-31;f=model:0.1"


def test_the_default_view_writes_nothing_to_the_address(site):
    page = drive(site)
    assert page["replaced"] == [] and page["hash"] == ""
    assert note_of(page["tree"]) == []


def test_a_change_writes_the_view_as_a_versioned_fragment_without_navigating(site):
    doc = data_of(site)
    models = [code_of(doc, "model", "m-a"), code_of(doc, "model", "m-b")]
    page = drive(site, *KNOWN, *open_and_pick("model", *models))
    assert page["hash"] == KNOWN_FRAGMENT
    assert page["replaced"][-1] == KNOWN_FRAGMENT
    assert all(url.startswith("#v1;") for url in page["replaced"])


def test_the_fragment_encoding_is_pinned_field_by_field(site):
    doc = data_of(site)
    a = code_of(doc, "model", "m-a")
    cases = [
        ([{"ctl": "measure", "set": "turns"}], "#v1;d=project;m=turns"),
        ([{"ctl": "rows-1", "set": "day"}, {"ctl": "columns", "set": "model"}], "#v1;d=day;a=model;m=records"),
        ([{"ctl": "synthetic", "check": True}], "#v1;d=project;m=records;s=1"),
        ([{"ctl": "breakdown-mode", "set": "week"}, {"ctl": "breakdown-anchor", "set": "2026-10-06"}],
         "#v1;d=project;m=records;p=week,2026-10-06"),
        (open_and_pick("model", a, -1), f"#v1;d=project;m=records;f=model:-1.{a}"),
        ([*open_and_pick("model", a), *open_and_pick("agent", 0)], f"#v1;d=project;m=records;f=agent:0~model:{a}"),
    ]
    for actions, want in cases:
        assert drive(site, *actions)["hash"] == want, actions


def test_a_fragment_restores_the_view_the_controls_made(site):
    doc = data_of(site)
    models = [code_of(doc, "model", "m-a"), code_of(doc, "model", "m-b")]
    made = drive(site, *KNOWN, *open_and_pick("model", *models))
    loaded = drive(site, fragment=KNOWN_FRAGMENT)
    assert view_of(loaded) == view_of(made)
    assert loaded["replaced"] == [] and note_of(loaded["tree"]) == []
    assert control(loaded["tree"], "filter-toggle:model")["children"][0]["text"] == "Model (2 selected)"


def test_a_week_or_month_filter_travels_as_its_place_in_the_list_not_as_text(site):
    page = drive(site, *open_and_pick("month", 1), {"ctl": "rows-1", "set": "day"})
    assert page["hash"] == "#v1;d=day;m=records;f=month:1"
    loaded = drive(site, fragment=page["hash"])
    assert loaded["view"]["config"]["filters"] == {"month": ["2026-11"]}
    assert [r[0] for r in loaded["view"]["table"]["body"]] == ["2026-11-02", "(total)"]


# Addresses that are not a saved view (they do not start with the version word v1): an in-page link,
# another version, anything else. The Breakdown leaves them alone and shows no note.
NOT_A_VIEW = [
    "#v2;d=model;m=records", "#v0;d=model;m=records", "#V1;d=model;m=records", "#;d=model;m=records",
    "#v10;d=model;m=records", "#health", "#earned-value", "#worth-it", "#ev-figures", "#top", "#trust",
    "#nonsense",
    "#<script>alert(1)</script>", "#javascript:alert(1)", "#" + "a" * 5000,
]

# Saved-view addresses that cannot be read: the default view and the note.
BAD = [
    "#v1", "#v1;", "#v1;d=model", "#v1;m=records", "#v1;d=;m=records", "#v1;d=model;m=",
    "#v1;d=model;m=records;f=model:99", "#v1;d=model;m=records;f=model:-3", "#v1;d=model;m=records;f=model:0.0",
    "#v1;d=model;m=records;f=model:", "#v1;d=model;m=records;f=:0", "#v1;d=model;m=records;f=nope:0",
    "#v1;d=model;m=records;f=model:99999999999999999999", "#v1;d=model;m=records;f=model:1e3",
    "#v1;d=model;m=records;f=model:0~model:1", "#v1;d=model;m=records;f=month:99",
    "#v1;d=model;m=records;m=records", "#v1;d=model;m=records;x=1", "#v1;d=model;m=records;;",
    "#v1;d=model.agent.day;m=records", "#v1;d=model.model;m=records", "#v1;d=model;a=model;m=records",
    "#v1;d=model;m=nope", "#v1;d=model;m=records;s=2", "#v1;d=model;m=records;s=0",
    "#v1;d=model;m=records;p=day,2026-13-45", "#v1;d=model;m=records;p=day", "#v1;d=model;m=records;p=all",
    "#v1;d=model;m=records;p=custom,2026-10-09,2026-10-01", "#v1;d=model;m=records;p=custom,2026-10-01",
    '#v1;d="onload=alert(1)";m=records', "#v1;d=m" + chr(0xF6) + "del;m=records",
    "#v1;d=%3Cscript%3E;m=records", "#v1;d=model;m=records;f=model:" + chr(0x1F600),
    "#v1;d=model;m=records;" + "f=model:0." * 700, "#v1;" + "a" * 5000, "#v1;d=model;m=records\n",
    "#v1;d=__proto__;m=records", "#v1;d=constructor;m=records", "#v1;d=model;m=records;__proto__=1",
]


@pytest.mark.parametrize("fragment", BAD)
def test_a_fragment_that_does_not_decode_changes_nothing_but_the_note(site, fragment):
    base = drive(site)
    page = drive(site, fragment=fragment)
    assert note_of(page["tree"]) == [NOTE]
    assert without_note(page["tree"]) == without_note(base["tree"])
    assert view_of(page) == view_of(base)
    assert page["replaced"] == [] and unsafe_nodes(page["tree"]) == [] and bad_texts(page["tree"]) == [NOTE]


def test_the_note_never_repeats_the_fragment(site):
    page = drive(site, fragment="#v1;d=<img src=x onerror=alert(1)>;m=records")
    assert note_of(page["tree"]) == [NOTE]


def test_the_page_own_anchor_and_an_empty_fragment_are_not_refused(site):
    for fragment in ("#health", "#", ""):
        page = drive(site, fragment=fragment)
        assert note_of(page["tree"]) == [], fragment


IN_PAGE_LINKS = ["#health", "#earned-value", "#worth-it", "#ev-figures", "#top", "#trust"]


def test_every_in_page_link_is_also_loaded_with_as_an_address():
    """Each in-page link a reader can follow after load is also a page address loaded with."""
    assert [a for a in IN_PAGE_LINKS if a not in NOT_A_VIEW] == []


@pytest.mark.parametrize("fragment", NOT_A_VIEW)
def test_an_address_that_is_not_a_saved_view_is_left_alone(site, fragment):
    base = drive(site)
    page = drive(site, fragment=fragment)
    assert note_of(page["tree"]) == [] and view_of(page) == view_of(base) and page["replaced"] == []


@pytest.mark.parametrize("anchor", IN_PAGE_LINKS)
def test_an_in_page_link_after_load_leaves_the_breakdown_and_its_note_unchanged(site, anchor):
    shown = drive(site, {"hash": "#v1;d=model;m=metered"}, {"hash": anchor})
    good, after = shown["steps"]
    assert after["view"] == good["view"] and note_of(shown["tree"]) == []
    noted = drive(site, {"hash": "#v1;d=model;m=nope"}, {"hash": anchor})
    bad, after = noted["steps"]
    assert after["view"] == bad["view"] and note_of(noted["tree"]) == [NOTE]


def test_a_fragment_that_changes_after_load_is_read_again_and_a_bad_one_shows_the_default(site):
    base = drive(site)
    page = drive(site, {"hash": "#v1;d=model;m=metered"}, {"hash": "#v1;d=model;m=nope"}, {"hash": "#health"})
    good, bad, own = page["steps"]
    assert good["view"]["config"]["measure"] == "metered" and good["view"]["config"]["down"] == ["model"]
    assert view_of(bad) == view_of(base) and own["view"] == bad["view"]
    assert note_of(page["tree"]) == [NOTE]                       # "#health" does not clear it; a good one does
    again = drive(site, {"hash": "#v1;d=model;m=nope"}, {"hash": "#v1;d=agent;m=records"})
    assert note_of(again["tree"]) == [] and again["view"]["config"]["down"] == ["agent"]
    assert again["replaced"] == []                               # reading an address never writes one


def test_a_change_after_a_bad_fragment_clears_the_note_and_writes_the_view(site):
    page = drive(site, {"ctl": "measure", "set": "turns"}, fragment="#nonsense")
    assert note_of(page["tree"]) == [] and page["hash"] == "#v1;d=project;m=turns"


def test_hostile_dictionary_text_never_enters_the_fragment(tmp_path):
    attacks = [f"{prefix}{attack}" for prefix in ("m-",) for attack in ATTACKS.values()]
    docs = [rec(request_id=f"h{i}", model=a, agent_id=f"agent-{a}", session_id=f"session-{a}",
                tags=["project:onerror.alert"], **at("10-01")) for i, a in enumerate(attacks)]
    built = build_site(tmp_path, docs, "site", "--tz", "utc")
    assert len(data_of(built)["dicts"]["model"]) == len(attacks)
    page = drive(built, *open_and_pick("model", *range(len(attacks))), *open_and_pick("agent", 0, -1),
                 *open_and_pick("session", 1), {"ctl": "rows-1", "set": "agent"})
    fragment = page["hash"]
    assert re.fullmatch(r"#v1;[a-z0-9_;=.,:~-]+", fragment), fragment
    assert not any(attack in fragment for attack in ATTACKS.values())
    loaded = drive(built, fragment=fragment)
    assert view_of(loaded) == view_of(page) and note_of(loaded["tree"]) == []


def test_a_change_sets_the_address_through_replace_state_and_nothing_else(site):
    page = run_page(site, None, actions=[{"ctl": "measure", "set": "turns"}])
    assert page["error"] is None and page["replaced"][-1] == "#v1;d=project;m=turns"


# A code check loosened to accept anything: what a field added without its own validator would be.
STRICT_CODES = "var CODE_PATTERN = /^-?\\d{1,9}$/;"
LOOSE_CODES = "var CODE_PATTERN = /^/;"


@pytest.fixture(scope="module")
def loose_site(site, tmp_path_factory):
    """The site with its per-code check loosened, nothing else changed."""
    loose = tmp_path_factory.mktemp("loose") / "site"
    shutil.copytree(site, loose)
    script = loose / "dashboard.js"
    source = script.read_text(encoding="utf-8")
    assert source.count(STRICT_CODES) == 1
    script.write_text(source.replace(STRICT_CODES, LOOSE_CODES), encoding="utf-8")
    return loose


def test_with_the_code_check_loosened_a_good_code_still_decodes(loose_site):
    page = drive(loose_site, fragment="#v1;d=model;m=records;f=model:0")
    assert note_of(page["tree"]) == [] and page["view"]["config"]["filters"] == {"model": ["0"]}


@pytest.mark.parametrize("code", ["+0", " 0", "\t0", " 0", "0X0", "0B0", "0E0", "0\n"])
def test_the_character_rule_alone_refuses_a_code_only_a_field_check_would_otherwise_refuse(loose_site, code):
    """Each of these reads as index 0 once the code check is gone; only the fragment's own
    character rule (a lowercase letter, a digit, or one of _ ; = . , : ~ -) still refuses it."""
    base = drive(loose_site)
    page = drive(loose_site, fragment=f"#v1;d=model;m=records;f=model:{code}")
    assert note_of(page["tree"]) == [NOTE], code
    assert view_of(page) == view_of(base) and page["replaced"] == [], code
