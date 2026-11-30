"""The page header lists the project tags used, each input's path and when the page was
generated; an input entry that is not an object (null included), or an input list that is not
a list, is said to be so and never stops the page."""

from __future__ import annotations

import pytest
from dashboard_page_support import build_site, heading_text, require_node, run_page, text_of, unsafe_nodes, walk, zoned
from dashboard_quality_support import quality_docs

from alr_emit.dashboard import site as site_mod


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("header"), quality_docs()[:3], "site", "--tz", "utc")


def _doc(site):
    return site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))


def _save(site, doc):
    (site / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")


def _page(site):
    page = run_page(site)
    assert page["error"] is None, page["error"]
    assert not [n for n in walk(page["tree"]) if n.get("class") == "fatal"]
    assert unsafe_nodes(page["tree"]) == []
    return page


def _header_inputs(tree) -> list[str]:
    dl = next(n for n in walk(tree) if n.get("tag") == "dl")
    cells = [text_of(c) for c in dl["children"]]
    assert len(cells) % 2 == 0
    return [cells[i + 1] for i in range(0, len(cells), 2) if cells[i] == "Input"]


def test_the_control_lists_each_input(built):
    shown = _header_inputs(_page(built)["tree"])
    doc = _doc(built)
    assert shown == [doc["header"]["inputs"][0]["path"]]      # its path only: sha256 and size are in Build Details


def test_the_header_shows_only_projects_input_and_generated_at_in_that_order(built):
    page = _page(built)
    doc = _doc(built)
    (h1,) = [n for n in walk(page["tree"]) if n.get("tag") == "h1"]
    assert text_of(h1) == "Agent Labor Record - Dashboard"
    assert [(n["tag"], n["class"], text_of(n)) for n in h1["children"] if "tag" in n] == \
        [("span", "title-prefix", "Agent Labor Record - ")]           # left out under 40rem: "Dashboard"
    dl = next(n for n in walk(page["tree"]) if n.get("tag") == "dl")
    cells = [text_of(c) for c in dl["children"]]
    assert cells[::2] == ["Projects", "Input", "Generated At"]
    projects = doc["reserved_dicts"]["project"]
    assert projects and cells[1] == ", ".join(projects)
    assert cells[5] == zoned(doc["header"]["generated_at"])


@pytest.mark.parametrize(("inputs", "expected"), [
    ([None], ["not a plain value"]),
    ([None, None], ["not a plain value", "not a plain value"]),
    (["text", 5, True, [1]], ["not a plain value"] * 4),
    ([{"path": "p", "sha256": None, "bytes": None}, None],
     ["p", "not a plain value"]),
    ([{"sha256": "x"}], ["not stated"]),
    (None, []),
    ("text", []),
    ({"path": "p"}, []),
    (5, []),
])
def test_an_entry_that_is_not_an_object_is_a_problem_not_a_stop(built, tmp_path, inputs, expected):
    site = tmp_path / "copy"
    site.mkdir()
    for path in built.iterdir():
        if path.is_file():
            (site / path.name).write_bytes(path.read_bytes())
    doc = _doc(site)
    doc["header"]["inputs"] = inputs
    _save(site, doc)
    page = _page(site)
    assert _header_inputs(page["tree"]) == expected
    # The rest of the page is still drawn.
    names = [heading_text(n["children"][0]) for n in walk(page["tree"])
             if n.get("tag") == "section" and n["children"]]
    assert names[-1] == "Quality"
