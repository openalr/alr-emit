"""Trust's lines link to their own Data health rows, and the way back.

Each Trust line with a Data health row links to that row: incomplete cost, the three untagged lines,
problems. The row landed on is highlighted (a CSS :target style) and carries a way back to Trust
and to the top; the Data health heading has a "Back to Trust" under it. The gaps line is plain
text. The first tests read the script, the stylesheet and the page guard (no node); the page tests
run the page."""

from __future__ import annotations

import re
from pathlib import Path

from dashboard_page_support import (
    PAGE_IDS,
    build_site,
    plain_records,
    run_page,
    text_of,
    unsafe_nodes,
    walk,
)

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
CSS = (STATIC / "dashboard.css").read_text(encoding="utf-8")
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)
UP = chr(0x2191)
DOT = chr(0x00B7)

ROW_IDS = ("health-incomplete", "health-partial", "health-untagged", "health-problems")
# Each Trust line, as its text starts, and the Data health row (id, label) it links to; None: text.
TRUST_TARGETS = (("Records with a complete cost:", ("health-incomplete", "Incomplete cost")),
                 ("Records tagged with a project:", ("health-untagged", "Untagged spend (no project)")),
                 ("Metered cost tagged with a project:", ("health-untagged", "Untagged spend (no project)")),
                 ("API-Equivalent value tagged with a project:", ("health-untagged", "Untagged spend (no project)")),
                 ("Usage gaps:", None),
                 ("Records file:", ("health-problems", "Problem lines from loading")))
REFUSED = {"mode": "custom", "from": "2026-10-10", "to": "2026-10-01"}     # first day after last


def _function(name):
    return dict(FUNCTION.findall(JS))[name]


def _node(tag, **attrs):
    return {"tag": tag, "ns": None, "class": "", "attrs": attrs, "children": []}


def _page(*nodes):
    return {"tag": "main", "ns": None, "class": "", "attrs": {}, "children": list(nodes)}


# ---------------------------------------------------------------- the page guard (runs everywhere)

def test_the_health_row_ids_are_allowed_and_nothing_like_them_is():
    """Each row id and the link to it pass the page guard; an id or address shaped like one is refused."""
    for good in ROW_IDS:
        assert good in PAGE_IDS
        assert unsafe_nodes(_page(_node("tr", id=good), _node("a", href="#" + good))) == [], good
        for bad in (good + "-x", "x" + good, good.upper(), good.replace("-", "_"), "health-", "health-x"):
            assert unsafe_nodes(_page(_node("tr", id=bad))) == [f"attribute id={bad!r} on tr"], bad
        for bad in ("#" + good + "-x", good, "##" + good, "#" + good + "#x", "#" + good.upper()):
            assert unsafe_nodes(_page(_node("a", href=bad))) == [f"attribute href={bad!r} on a"], bad


def test_the_backlinks_class_is_allowed_and_nothing_like_it_is():
    assert unsafe_nodes(_page({**_node("span"), "class": "backlinks"})) == []
    for cls in ("backlink", "backlinks ", "Backlinks", "backlinks2", "back-links"):
        assert unsafe_nodes(_page({**_node("span"), "class": cls})) == [f"class {cls!r}"], cls


def test_the_back_to_trust_name_is_allowed_and_nothing_like_it_is():
    assert unsafe_nodes(_page(_node("a", **{"aria-label": "Back to Trust"}))) == []
    for bad in ("Back to trust", "Back to Trust ", UP + " Back to Trust", "Back to Trustx", UP + " Trust",
                "Back to Trust" + UP + " Back to Top"):
        assert unsafe_nodes(_page(_node("a", **{"aria-label": bad}))) == [f"attribute aria-label={bad!r} on a"], bad


# ---------------------------------------------------------------- the source (runs everywhere)

def test_each_trust_line_links_to_its_own_row_by_a_fixed_id_and_the_gaps_line_is_text():
    strip = _function("trustStrip")
    assert re.findall(r"item\(anchor\((\w+), \"([a-z-]+)\"\)\);", strip) == [
        ("partial", "health-incomplete"), ("untaggedRecords", "health-untagged"),
        ("untaggedMetered", "health-untagged"), ("untaggedApi", "health-untagged"),
        ("problems", "health-problems")]
    assert '"health")' not in strip
    assert 'item(document.createTextNode("Usage gaps: this version does not check for them yet"));' in strip
    # the rows' ids are literals in the item list, set where the row is drawn and nowhere else
    assert re.findall(r'target: "([a-z-]+)"', _function("healthItems")) == [
        "health-untagged", "health-partial", "health-problems"]
    assert set(ROW_IDS) <= set(PAGE_IDS)
    assert JS.count("item.target") == 2 and JS.count('tr.setAttribute("id", item.target);') == 1
    # the Incomplete cost row is drawn on its own, with its fixed id and the ways back
    row = _function("incompleteCostRow")
    assert 'tr.setAttribute("id", "health-incomplete");' in row and "label.appendChild(rowBackLinks());" in row
    assert JS.count('"health-incomplete"') == 2


def test_the_ways_back_are_fixed_links_shown_only_while_trust_is_drawn():
    assert JS.count('anchor(BACK_TO + "Trust", "trust")') == 1
    assert JS.count('anchor("\\u2191 Trust", "trust")') == 1
    assert JS.count('anchor("\\u2191 Top", "top")') == 1
    assert JS.count('el("span", " \\u00b7 ")') == 1
    assert JS.count('link.setAttribute("aria-label", "Back to Trust");') == 2
    assert "app.appendChild(trustBackLink());" in _function("healthSection")
    assert "label.appendChild(rowBackLinks());" in _function("healthSection")
    show = _function("overviewScreen")
    assert show.count("trustBackShown(false);") == 1 and show.count("trustBackShown(true);") == 1


def test_the_row_landed_on_is_highlighted_by_a_target_style_with_no_colour_of_its_own():
    rule = re.search(r"^tr:target \{([^}]*)\}$", CSS, re.MULTILINE)
    assert rule is not None
    assert "outline: 3px solid currentColor;" in rule.group(1)
    assert "background" not in rule.group(1) and "#" not in rule.group(1)


def test_the_readme_describes_the_trust_links_and_the_way_back():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    flat = " ".join(readme.split())
    for words in ("Each Trust line links to its own row in Data Health",
                  'the three project-tag lines to "Untagged spend (no project)"',
                  "The row you land on is outlined and carries a way back to Trust and to the top",
                  'Data Health has "Back to Trust" under its heading',
                  "The gaps line is plain text, not a link."):
        assert words in flat, words


# ---------------------------------------------------------------- the page (node)

def _site(tmp_path):
    return build_site(tmp_path, [*plain_records(), "this is not json"])


def _ids(tree):
    ids = [n["attrs"]["id"] for n in walk(tree) if "tag" in n and "id" in n["attrs"]]
    assert len(ids) == len(set(ids)), ids
    return ids


def _links(tree):
    return [n for n in walk(tree) if n.get("tag") == "a" and n["attrs"].get("href", "").startswith("#")
            and not n["attrs"]["href"].startswith("#drill1;")]


def _by_id(tree, wanted):
    return [n for n in walk(tree) if "tag" in n and n["attrs"].get("id") == wanted]


def _trust_items(tree):
    [section] = [n for n in walk(tree) if n.get("tag") == "section"
                 and any(c.get("attrs", {}).get("id") == "trust" for c in n.get("children", []))]
    return [li for li in walk(section) if li.get("tag") == "li"]


def _row_label(tr):
    """The row's label: its first cell's own text, without the ways back."""
    first = tr["children"][0]
    return "".join(text_of(c) for c in first["children"] if c.get("class") != "backlinks")


def test_page_every_trust_link_lands_on_its_own_row_and_every_back_link_has_a_target(tmp_path):
    page = run_page(_site(tmp_path))
    assert page["error"] is None
    tree = page["tree"]
    assert unsafe_nodes(tree) == []
    ids = _ids(tree)
    items = _trust_items(tree)
    assert len(items) == len(TRUST_TARGETS)
    for li, (start, target) in zip(items, TRUST_TARGETS):
        assert text_of(li).startswith(start), text_of(li)
        [content] = li["children"]
        if target is None:
            assert "tag" not in content            # plain text, no link
            continue
        assert content["tag"] == "a" and content["attrs"] == {"href": "#" + target[0]}
        [row] = _by_id(tree, target[0])
        assert row["tag"] == "tr" and _row_label(row) == target[1]
    # each landed-on row carries the way back to Trust and to the top
    for row_id in ROW_IDS:
        [row] = _by_id(tree, row_id)
        [back] = [c for c in row["children"][0]["children"] if c.get("class") == "backlinks"]
        assert text_of(back) == UP + " Trust " + DOT + " " + UP + " Top"
        hrefs = [a["attrs"]["href"] for a in walk(back) if a.get("tag") == "a"]
        assert hrefs == ["#trust", "#top"]
    # the Data health heading has "Back to Trust" under it
    [heading] = _by_id(tree, "health")
    parent = next(n for n in walk(tree) if heading in n.get("children", []))
    under = parent["children"][parent["children"].index(heading) + 1]
    assert under["tag"] == "p" and not under["hidden"]
    assert text_of(under) == UP + " Back to Trust"
    assert [a["attrs"] for a in walk(under) if a.get("tag") == "a"] == [
        {"href": "#trust", "aria-label": "Back to Trust"}]
    # every in-page link on the page has its target
    assert [a["attrs"]["href"] for a in _links(tree) if a["attrs"]["href"][1:] not in ids] == []
    # only these three rows carry an id or the ways back
    rows = [n for n in walk(tree) if n.get("tag") == "tr" and "id" in n["attrs"]]
    assert sorted(r["attrs"]["id"] for r in rows) == sorted(ROW_IDS)
    assert len([n for n in walk(tree) if n.get("class") == "backlinks"]) == len(ROW_IDS)


def test_page_a_refused_period_leaves_no_way_back_to_a_trust_that_is_not_drawn(tmp_path):
    page = run_page(_site(tmp_path), period=REFUSED)
    assert page["error"] is None
    tree = page["tree"]
    ids = _ids(tree)
    assert "trust" not in ids
    assert [a for a in _links(tree) if a["attrs"]["href"] == "#trust"] == []
    assert [a["attrs"]["href"] for a in _links(tree) if a["attrs"]["href"][1:] not in ids] == []
    [heading] = _by_id(tree, "health")
    parent = next(n for n in walk(tree) if heading in n.get("children", []))
    under = parent["children"][parent["children"].index(heading) + 1]
    assert under["tag"] == "p" and under["hidden"] and text_of(under) == ""
    for row_id in ROW_IDS:
        [row] = _by_id(tree, row_id)
        [back] = [c for c in row["children"][0]["children"] if c.get("class") == "backlinks"]
        assert text_of(back) == UP + " Top"
    assert unsafe_nodes(tree) == []


def test_page_the_ways_back_to_trust_return_when_the_period_is_fixed(tmp_path):
    page = run_page(_site(tmp_path), period=[REFUSED, {"mode": "all"}])
    assert page["error"] is None
    tree = page["tree"]
    # the contents' Trust entry, the one under the Data health heading and one on each row
    assert len([a for a in _links(tree) if a["attrs"]["href"] == "#trust"]) == 2 + len(ROW_IDS)
    ids = _ids(tree)
    assert [a["attrs"]["href"] for a in _links(tree) if a["attrs"]["href"][1:] not in ids] == []
