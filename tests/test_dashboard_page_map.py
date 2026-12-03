"""The page's map: the Overview's panels in one column, the contents below the header, a way back
to the top on every section heading, and the group headings (larger, with an orange rule before
each). The first tests read the script and the stylesheet (no node); the page tests run the page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from dashboard_page_support import (
    HEADING_TITLES,
    PAGE_IDS,
    build_site,
    heading_text,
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
TOP = UP + " Back to Top"

GROUPS = ["Overview", "Breakdown", "Sessions", "Earned Value", "Reference"]
SECTIONS = {
    "Overview": ["Cost", "For What", "Worth It", "Headline Figures", "Cost Per Day", "Trust"],
    "Breakdown": [],
    "Sessions": ["Session Drill-Down"],
    "Earned Value": [],
    "Reference": ["Glossary", "Totals By Basis (Whole Input, No Period)", "Counts", "Data Health", "Quality"],
}
OVERVIEW_IDS = ["cost", "for-what", "worth-it", "headline-figures", "cost-per-day", "trust"]
REFUSED = {"mode": "custom", "from": "2026-10-10", "to": "2026-10-01"}     # first day after last


def _function(name):
    return dict(FUNCTION.findall(JS))[name]


# ---------------------------------------------------------------- the source (runs everywhere)

def test_the_overview_panels_stack_in_one_full_width_column():
    assert ".panels { display: grid; grid-template-columns: 1fr; gap: 1rem; align-items: start; }" in CSS
    assert "auto-fit" not in CSS


def test_every_section_heading_is_made_by_section_heading_and_ends_with_the_way_to_the_top():
    # the one h2 made elsewhere is the contents' own title, which sits at the top already
    assert JS.count('el("h2"') == 2
    assert 'nav.appendChild(el("h2", "Contents"));' in _function("contentsNav")
    heading = _function("sectionHeading")
    assert 'var heading = el("h2", title, group === true ? "group" : null);' in heading
    assert 'var top = anchor(BACK_TO + "Top", "top");' in heading
    assert 'top.className = "totop";' in heading and "heading.appendChild(top);" in heading
    # the heading is named by its title alone, the link by its own words
    assert 'heading.setAttribute("aria-label", title);' in heading
    assert 'top.setAttribute("aria-label", "Back to Top");' in heading
    assert 'var TOP_ID = "top";' in JS and 'title.setAttribute("id", TOP_ID);' in _function("header")


def test_the_five_group_headings_and_their_rule():
    made = re.findall(r'sectionHeading\("([^"]+)", [\w"-]+, true\)', JS)
    assert sorted(made) == sorted(GROUPS)
    rule = re.search(r"^h2\.group \{([^}]*)\}$", CSS, re.MULTILINE)
    assert rule is not None
    assert "border-top: 4px solid #FF6200;" in rule.group(1)
    group_size = float(re.search(r"font-size: ([\d.]+)rem", rule.group(1)).group(1))
    section_size = float(re.search(r"^h2 \{ font-size: ([\d.]+)rem", CSS, re.MULTILINE).group(1))
    assert group_size > section_size
    # the Reference heading comes before the Glossary and the totals, after Earned value
    render = _function("render")
    order = [render.index(s) for s in ("evScreen(app, doc);", 'sectionHeading("Reference", "reference", true)',
                                       "glossarySection(app);", "totalsSection(app, t);")]
    assert order == sorted(order)


def test_the_contents_name_fixed_ids_only_and_sit_below_the_header():
    block = JS[JS.index("var CONTENTS = ["):JS.index("var contentsEntries")]
    ids = re.findall(r'\["([a-z-]+)", "', block)
    assert ids == ["overview", "cost", "for-what", "worth-it", "headline-figures", "cost-per-day", "trust",
                   "breakdown", "sessions", "session-drill-down", "earned-value", "reference", "glossary",
                   "totals", "counts", "health", "quality"]
    assert set(ids) <= set(PAGE_IDS)
    titles = re.findall(r'\["[a-z-]+", "([^"]+)"', block)
    assert titles == [t for g in GROUPS for t in [g, *SECTIONS[g]]]
    render = _function("render")
    assert render.index("header(app, doc);") < render.index("contentsNav(app);") < render.index("buildDetails(app, doc)")


def test_a_contents_entry_is_a_link_only_while_its_heading_is_drawn():
    drawn = _function("contentsDrawn")
    assert "entry.holder.removeChild(drawn ? entry.plain : entry.link);" in drawn
    assert "entry.holder.appendChild(drawn ? entry.link : entry.plain);" in drawn
    entry = _function("contentsEntry")
    assert "holder.appendChild(entry.plain);" in entry      # plain text until the heading is drawn
    assert "contentsDrawn(id, true);" in _function("sectionHeading")
    assert 'var OVERVIEW_SECTIONS = ["cost", "for-what", "worth-it", "headline-figures", "cost-per-day", "trust"];' in JS
    show = _function("overviewScreen")
    assert ('host.textContent = "";\n      OVERVIEW_SECTIONS.forEach(function (id) { contentsDrawn(id, false); });'
            in show)


def test_the_readme_describes_the_contents_the_way_to_the_top_and_the_groups():
    readme = (Path(__file__).resolve().parents[1] / "MANUAL.md").read_text(encoding="utf-8")
    flat = " ".join(readme.split())
    for words in ("Below it come the **contents**, one column: the five groups, numbered (Overview, Breakdown, "
                  "Sessions, Earned Value, and Reference), each with its sections lettered under it",
                  "an Overview section that the chosen period does not draw is listed as plain text, not a link",
                  'Every section heading ends with a "Back to Top" link',
                  "A group heading is larger than the sections under it and has an orange rule above it",
                  "panels stack in one full-width column"):
        assert words in flat, words


NEW_IDS = ("top", "overview", "breakdown", "sessions", "reference", "cost", "for-what", "headline-figures",
           "cost-per-day", "trust", "session-drill-down", "totals", "counts", "quality")


def _node(tag, **attrs):
    return {"tag": tag, "ns": None, "class": "", "attrs": attrs, "children": []}


def _page(*nodes):
    return {"tag": "main", "ns": None, "class": "", "attrs": {}, "children": list(nodes)}


def test_the_contents_and_top_ids_and_links_are_allowed_and_nothing_like_them_is():
    """Each new id and the link to it pass the page guard; an id or in-page address shaped like
    one of them is still refused."""
    for good in NEW_IDS:
        assert unsafe_nodes(_page(_node("h2", id=good), _node("a", href="#" + good))) == [], good
        for bad in (good + "-x", "x" + good, good.upper(), good.replace("-", "_") + "_", ""):
            assert unsafe_nodes(_page(_node("h2", id=bad))) == [f"attribute id={bad!r} on h2"], bad
        for bad in ("#" + good + "-x", good, "##" + good, "#" + good + "#x", "#" + good.upper()):
            assert unsafe_nodes(_page(_node("a", href=bad))) == [f"attribute href={bad!r} on a"], bad
    # the new tags and classes, and nothing near them
    assert unsafe_nodes(_page({**_node("nav"), "class": "toc"}, _node("ol"), {**_node("a"), "class": "totop"},
                              {**_node("h2"), "class": "group"})) == []
    for tag in ("navx", "ul2", "olx", "hr"):
        assert unsafe_nodes(_page(_node(tag))) == [f"tag {tag}"], tag
    for cls in ("toc2", "totop ", "groups", "Group"):
        assert unsafe_nodes(_page({**_node("h2"), "class": cls})) == [f"class {cls!r}"], cls
    # every id is a literal in the page: never built from a value of the records
    for good in NEW_IDS:
        assert f'"{good}"' in JS, good


def test_the_heading_and_top_link_names_are_allowed_and_nothing_like_them_is():
    """Each section heading's title and the top link's name pass the page guard as an aria-label;
    a name shaped like one of them is still refused."""
    for good in (*HEADING_TITLES, "Back to Top"):
        assert unsafe_nodes(_page(_node("h2", **{"aria-label": good}))) == [], good
    for bad in ("Back to top", "Back to Top ", UP + " Back to Top", "Back to Topx", "Reference x",
                "Data health", "Totals By Basis", "Session Drill-Down" + UP + " Back to Top", ""):
        assert unsafe_nodes(_page(_node("a", **{"aria-label": bad}))) == [f"attribute aria-label={bad!r} on a"], bad


# ---------------------------------------------------------------- the page (node)

def _site(tmp_path):
    return build_site(tmp_path, plain_records())


def _contents(tree):
    [nav] = [n for n in walk(tree) if n.get("tag") == "nav"]
    return nav


def _entries(nav):
    """(group title, linked?, [(section title, linked?)]) for each numbered group."""
    [groups] = [c for c in nav["children"] if c.get("tag") == "ol"]
    out = []
    for item in groups["children"]:
        label, *rest = item["children"]
        sections = []
        for sub in rest:
            for line in sub["children"]:
                [holder] = line["children"]
                sections.append((text_of(holder), _linked(holder)))
        out.append((text_of(label), _linked(label), sections))
    return out


def _linked(holder):
    return any(n.get("tag") == "a" for n in walk(holder))


def _ids(tree):
    """Every id on the page, in page order; no id is on the page twice."""
    ids = [n["attrs"]["id"] for n in walk(tree) if "tag" in n and "id" in n["attrs"]]
    assert len(ids) == len(set(ids)), sorted(i for i in set(ids) if ids.count(i) > 1)
    return ids


def test_an_id_on_the_page_twice_is_caught():
    assert _ids(_page(_node("h2", id="top"), _node("h2", id="cost"))) == ["top", "cost"]
    with pytest.raises(AssertionError, match=r"\['cost'\]"):
        _ids(_page(_node("h2", id="cost"), _node("h2", id="top"), _node("h3", id="cost")))


def _dangling(tree):
    ids = _ids(tree)
    return [n["attrs"]["href"] for n in walk(tree)
            if n.get("tag") == "a" and n["attrs"].get("href", "").startswith("#")
            and not n["attrs"]["href"].startswith("#drill1;") and n["attrs"]["href"][1:] not in ids]


def test_page_the_contents_list_the_five_groups_with_their_sections_each_a_working_link(tmp_path):
    page = run_page(_site(tmp_path))
    assert page["error"] is None
    tree = page["tree"]
    tags = [n["tag"] for n in tree["children"]]
    assert tags[:2] == ["header", "dl"] and tags[2:4] == ["nav", "details"]
    nav = _contents(tree)
    assert nav["class"] == "toc" and heading_text(nav["children"][0]) == "Contents"
    entries = _entries(nav)
    assert [e[0] for e in entries] == GROUPS and all(e[1] for e in entries)
    for title, _linked_, sections in entries:
        assert sections == [(s, True) for s in SECTIONS[title]]
    assert _dangling(tree) == []
    assert unsafe_nodes(tree) == []


def test_page_every_section_heading_carries_the_way_to_the_top_and_the_groups_are_marked(tmp_path):
    page = run_page(_site(tmp_path))
    tree = page["tree"]
    [h1] = [n for n in walk(tree) if n.get("tag") == "h1"]
    assert h1["attrs"]["id"] == "top"
    headings = [n for n in walk(tree) if n.get("tag") == "h2"]
    contents_title = _contents(tree)["children"][0]
    for h in headings:
        if h is contents_title:
            continue
        last = h["children"][-1]
        assert last["tag"] == "a" and last["class"] == "totop", heading_text(h)
        assert last["attrs"] == {"href": "#top", "aria-label": "Back to Top"} and text_of(last) == TOP
    assert [heading_text(h) for h in headings if h["class"] == "group"] == GROUPS
    reference = next(i for i, h in enumerate(headings) if heading_text(h) == "Reference")
    assert heading_text(headings[reference + 1]) == "Glossary"
    assert _dangling(tree) == []


def _name(node):
    """A node's accessible name, as a screen reader computes it from the tree: its aria-label when
    it has one, else the names of its children run together (a text node is its own text)."""
    if "tag" not in node:
        return text_of(node)
    if "aria-label" in node["attrs"]:
        return node["attrs"]["aria-label"]
    return "".join(_name(c) for c in node.get("children", []))


def test_page_a_section_heading_is_named_by_its_own_title_alone(tmp_path):
    page = run_page(_site(tmp_path))
    tree = page["tree"]
    contents_title = _contents(tree)["children"][0]
    headings = [n for n in walk(tree) if n.get("tag") == "h2" and n is not contents_title]
    assert len(headings) > len(GROUPS)
    for h in headings:
        assert _name(h) == heading_text(h), _name(h)
        [top] = [c for c in h["children"] if c.get("class") == "totop"]
        assert _name(top) == "Back to Top" and "Back to Top" not in _name(h)
    assert _name(contents_title) == "Contents"
    names = [_name(h) for h in headings]
    assert set(GROUPS) | {s for g in GROUPS for s in SECTIONS[g]} <= set(names)


def test_page_a_refused_period_leaves_the_overview_sections_unlinked_and_no_link_dangles(tmp_path):
    page = run_page(_site(tmp_path), period=REFUSED)
    assert page["error"] is None
    tree = page["tree"]
    assert not set(OVERVIEW_IDS) & set(_ids(tree))
    overview = _entries(_contents(tree))[0]
    assert overview[:2] == ("Overview", True)
    assert overview[2] == [(s, False) for s in SECTIONS["Overview"]]
    assert _dangling(tree) == []
    assert unsafe_nodes(tree) == []


def test_page_the_overview_links_come_back_when_the_period_is_fixed(tmp_path):
    page = run_page(_site(tmp_path), period=[REFUSED, {"mode": "all"}])
    assert page["error"] is None
    overview = _entries(_contents(page["tree"]))[0]
    assert overview[2] == [(s, True) for s in SECTIONS["Overview"]]
    assert _dangling(page["tree"]) == []
