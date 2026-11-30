"""Both address-fragment decoders refuse the same hostile shapes.

The Breakdown's view and the session drill-down are read from the address by two decoders that
share one set of rules: this script's characters only, a length limit, their own version word,
no field without a key, no key twice, no key they do not know, and codes written as integers
inside their range. Each hostile fragment below is made from a fragment the decoder accepts, and
is run against both decoders.
"""

from __future__ import annotations

import pytest
from dashboard_page_support import build_site, require_node, run_page
from dashboard_session_support import session_docs
from dashboard_view_support import data_of

VIEW = "#v1;d=project;m=records"
DRILL = "#drill1;i=0"


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("scaffold"), session_docs(), "site", "--tz", "utc")


def decoded(site, fn, raws):
    page = run_page(site, None, calls=[{"fn": fn, "arg": raw} for raw in raws])
    assert page["error"] is None, page["error"]
    return page["calls"]


def hostile(base, other_version):
    """Fragments made from ``base`` (a fragment the decoder accepts), each breaking one shared rule."""
    bare = base[1:]
    version = bare.split(";")[0]
    return {
        "character": [base + "<", base + " ", base + "\n", base + "%30", base + "#", base + "\u202e",
                      base.replace("=", "\uff1d"), base + ";s=1&", base + ";s=\"1\""],
        "case": [base.upper(), "#" + version.upper() + bare[len(version):]],
        "length": [base + ";s=1" + ";" * 5000, base + "x" * 5000],
        "version": ["#" + other_version + bare[len(version):], "#" + version + "x" + bare[len(version):],
                    "#" + bare[len(version):].lstrip(";"), "", "#", "#" + version + "=1"],
        "field": [base + ";", base + ";;s=1", base + ";=1", base + ";s", base + ";=",
                  "#" + version + ";" + bare[len(version) + 1:].replace("=", "", 1)],
        "duplicate": [base + ";s=1;s=1", base + ";" + bare.split(";")[1]],
        "unknown": [base + ";x=1", base + ";__proto__=1", base + ";constructor=1", base + ";hasownproperty=1",
                    base + ";tostring=1", base + ";valueof=1", base + ";i_=1", base + ";s_=1"],
    }


CODES = ["-3", "1e0", "0x0", "+1", "1234567890", "", "-", "01.", "0,1"]


def code_cases(site):
    doc = data_of(site)
    view = [f"{VIEW};f=model:{c}" for c in [*CODES, str(len(doc["dicts"]["model"]))]]
    drill = [f"#drill1;i={c}" for c in [*CODES, "1.0", str(len(doc["dicts"]["session"])), "-2"]]
    return view, drill


def test_each_decoder_accepts_its_own_well_formed_fragment_and_refuses_the_others(site):
    [view] = decoded(site, "decodeView", [VIEW])
    assert view is not None and view["down"] == ["project"] and view["measure"] == "records"
    [drill] = decoded(site, "decodeDrill", [DRILL])
    assert drill == {"code": 0, "includeSynthetic": False}
    assert decoded(site, "decodeView", [f"{VIEW};f=model:0", f"{VIEW};s=1"])[0] is not None
    assert decoded(site, "decodeDrill", ["#drill1;i=-1;s=1"]) == [{"code": -1, "includeSynthetic": True}]
    assert decoded(site, "decodeView", [DRILL]) == [None]
    assert decoded(site, "decodeDrill", [VIEW]) == [None]


@pytest.mark.parametrize("rule", sorted(hostile(VIEW, "drill1")))
@pytest.mark.parametrize(("fn", "base", "other"), [("decodeView", VIEW, "drill1"), ("decodeDrill", DRILL, "v1")],
                         ids=["view", "drill"])
def test_both_decoders_refuse_each_hostile_fragment(site, fn, base, other, rule):
    raws = hostile(base, other)[rule]
    assert decoded(site, fn, raws) == [None] * len(raws), (fn, rule)


@pytest.mark.parametrize("fn", ["decodeView", "decodeDrill"], ids=["view", "drill"])
def test_both_decoders_refuse_a_code_that_is_not_an_integer_in_range(site, fn):
    view, drill = code_cases(site)
    raws = view if fn == "decodeView" else drill
    assert decoded(site, fn, raws) == [None] * len(raws)
