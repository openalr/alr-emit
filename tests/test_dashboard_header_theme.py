"""The header's top line: the OpenALR disc logo (inlined byte for byte), the title, and a sun/moon
button that switches the page between light and dark. The page follows the system setting until
the reader picks; the pick is kept in browser storage, and the page is drawn the same when storage,
the media query, the root element or the logo cannot be had. The first tests read the template,
the script and the stylesheet (no node); the page tests run the page."""

from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from dashboard_page_support import (
    PAGE_IDS,
    THEME_ICON_PATHS,
    THEME_LABELS,
    build_site,
    plain_records,
    run_page,
    text_of,
    unsafe_nodes,
    walk,
)

from alr_emit.dashboard import DATA_VERSION, site

STATIC = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
JS = (STATIC / "dashboard.js").read_text(encoding="utf-8")
CSS = (STATIC / "dashboard.css").read_text(encoding="utf-8")
FUNCTION = re.compile(r"^  function (\w+)\([^)]*\) \{\n(.*?)^  \}$", re.MULTILINE | re.DOTALL)

# openalr-docs docs/assets/openalr-logo-disc.svg, as published: its size and sha256.
DISC_BYTES = 1333
DISC_SHA256 = "6ab7e8c09d87a14a4dacd36599fddedff5d018f4a8ae93297235dd1daedbae51"
DISC_IDS = ["power-bar", "ring-right", "ring-left-L", "A", "R", "tm"]
LOGO_HOLDER = '<span id="alr-logo" class="logo" aria-hidden="true">'
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'"
THEME_KEY = "alr-dashboard-theme"
SUN, MOON = THEME_ICON_PATHS
TO_DARK, TO_LIGHT = THEME_LABELS


def _function(name):
    return dict(FUNCTION.findall(JS))[name]


class _Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.svgs = 0

    def handle_starttag(self, tag, attrs):
        self.svgs += tag == "svg"
        self.ids += [v for k, v in attrs if k == "id"]

    handle_startendtag = handle_starttag


def _template_ids():
    parsed = _Ids()
    parsed.feed(site.INDEX_HTML)
    return parsed


# ---------------------------------------------------------------- the source (runs everywhere)

def test_the_logo_is_the_docs_disc_file_byte_for_byte():
    data = site.LOGO_SVG.encode("ascii")
    assert len(data) == DISC_BYTES and hashlib.sha256(data).hexdigest() == DISC_SHA256
    assert site.INDEX_HTML.count(LOGO_HOLDER + site.LOGO_SVG + "</span>") == 1
    # one logo on the page, the disc: its six ids, each once, each a fixed page id
    parsed = _template_ids()
    assert parsed.svgs == 1
    assert parsed.ids == ["alr-logo", *DISC_IDS, "app"]
    assert set(parsed.ids) - {"app"} <= set(PAGE_IDS)


def test_the_policy_is_unchanged_and_the_logo_needs_nothing_from_it():
    assert site.CSP == CSP
    assert f'<meta http-equiv="Content-Security-Policy" content="{CSP}">' in site.INDEX_HTML
    assert "<img" not in site.INDEX_HTML and "href" not in site.LOGO_SVG and "src" not in site.LOGO_SVG


def test_the_header_takes_the_logo_by_its_fixed_id_and_draws_the_button():
    assert 'var LOGO_ID = "alr-logo";' in JS
    assert "return document.getElementById(LOGO_ID) || null;" in _function("pageLogo")
    header = _function("header")
    order = [header.index(s) for s in ('var bar = el("header", null, "topbar");', "bar.appendChild(logo);",
                                       "bar.appendChild(title);", "bar.appendChild(themeButton());",
                                       "app.appendChild(bar);")]
    assert order == sorted(order)


def test_the_theme_switch_is_one_attribute_on_the_root_set_to_light_or_dark():
    assert JS.count('"data-theme"') == 1 and JS.count("documentElement") == 1
    assert ('document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");'
            in _function("setRootTheme"))


def test_storage_holds_only_the_choice_and_every_access_is_guarded():
    assert JS.count(f'var THEME_KEY = "{THEME_KEY}";') == 1
    assert JS.count("var value = window.localStorage.getItem(THEME_KEY);") == 1
    assert JS.count("window.localStorage.setItem(THEME_KEY, themeChoice);") == 1
    for name, access in (("storedTheme", "localStorage"), ("systemDark", "matchMedia"),
                         ("followSystem", "matchMedia"), ("setRootTheme", "documentElement"),
                         ("pageLogo", "getElementById")):
        body = _function(name)
        assert body.index("try {") < body.index(access) < body.index("} catch (problem) {"), name
    click = _function("themeButton")
    assert click.index("try {") < click.index("localStorage") < click.index("} catch (problem) {")
    # a stored value is used only when it is one of the two words
    assert 'return value === "light" || value === "dark" ? value : null;' in _function("storedTheme")


def test_the_button_is_a_sun_or_moon_with_a_fixed_name_and_tooltip():
    draw = _function("themeButtonDraw")
    for label in THEME_LABELS:
        assert f'button.setAttribute("aria-label", "{label}");' in draw
        assert f'button.setAttribute("title", "{label}");' in draw
    assert draw.index("moonIcon()") < draw.index(TO_LIGHT) < draw.index("sunIcon()") < draw.index(TO_DARK)
    assert f'd: "{SUN}"' in _function("sunIcon") and f'd: "{MOON}"' in _function("moonIcon")
    # the icons are the WE 01 mock's, as it draws them
    assert SUN == ("M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8"
                   "M4.9 19.1l1.8-1.8M17.3 6.7l1.8-1.8")
    assert MOON == "M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z"
    assert 'svg("circle", { cx: 12, cy: 12, r: 4.5 })' in _function("sunIcon")
    assert JS.count('"aria-hidden": "true"') == 2


def _rule(selector):
    found = re.findall(r"^" + re.escape(selector) + r" \{([^}]*)\}$", CSS, re.MULTILINE)
    assert found, selector
    return " ".join(" ".join(found).split())


def test_the_logo_is_64_px_with_the_white_drop_shadow():
    rule = _rule("header.topbar .logo svg")
    assert "width: 64px; height: 64px;" in rule
    assert "filter: drop-shadow(0 0 0.1rem #FFFFFF) drop-shadow(0 0 0.3rem rgba(255,255,255,0.8));" in rule


def test_the_header_is_the_orange_bar_with_white_text_and_a_round_icon_button():
    assert ":root { --alr-orange: #FF6200; }" in CSS
    bar = _rule("header.topbar")
    for decl in ("display: flex;", "align-items: center;", "gap: 0.9rem;", "background: var(--alr-orange);",
                 "color: #fff;", "padding: 0.6rem 1rem;", "border-radius: 4px;", "font-size: 1.5rem;"):
        assert decl in bar, decl
    button = _rule("header.topbar .themebtn")
    for decl in ("color: #fff;", "background: transparent;", "cursor: pointer;", "display: inline-flex;",
                 "padding: 0.35rem;", "border-radius: 999px;", "line-height: 0;"):
        assert decl in button, decl
    assert _rule("header.topbar button.themebtn") == "border: 1px solid #ffffffb3;"
    # the title takes the bar's size and colour
    assert _rule("header.topbar h1") == "flex: 1; font-size: inherit; margin: 0;"
    # and the bar's own declarations are the ones that win on it, not merely present
    assert _bar_winners(BAR_DECLS) == BAR_DECLS


# The header bar's declarations the page relies on, as they must win on the bar.
BAR_DECLS = {"display": "flex", "align-items": "center", "gap": "0.9rem", "background": "var(--alr-orange)",
             "color": "#fff", "padding": "0.6rem 1rem", "border-radius": "4px", "font-size": "1.5rem"}
# Longhands that would override part of a shorthand above: refused on the bar outright.
BAR_LONGHANDS = re.compile(r"^(?:background-[\w-]+|padding-[\w-]+|border-[\w-]+-radius|font|flex-direction)$")
BAR_AT = [{"tag": "html", "class": ""}, {"tag": "body", "class": ""}, {"tag": "main", "class": ""},
          {"tag": "header", "class": "topbar"}]


def _bar_winners(names, css=None):
    """The value of each property in ``names`` that wins on the header bar by the cascade
    (importance, then specificity, then the later rule), over every rule that can reach the bar.
    A rule this test cannot read that may reach the bar, one inside a media query, or a longhand
    that overrides part of a pinned shorthand, fails."""
    won = {}
    for order, (media, selector, decls) in enumerate(_rules(css)):
        decls = {name.lower(): value for name, value in decls.items()}
        longhands = sorted(n for n in decls if BAR_LONGHANDS.match(n))
        if not (set(names) & set(decls) or longhands):
            continue
        for one in (s.strip() for s in selector.split(",")):
            last = one.split()[-1] if one.split() else one
            if COMPOUND.fullmatch(last) is None:
                # an attribute or pseudo form: refused when it can name the bar; the header carries
                # no attribute and no state, so [hidden] and the like cannot reach it
                assert not re.search(r"header|topbar|\*|^:(?!focus|hover|target|active)", last), \
                    f"a rule that may reach the header bar, in a form this test does not model: {one}"
                continue
            if not _selector_matches(one, BAR_AT):
                continue
            assert media is None, f"a media query sets the header bar: {media} {one}"
            assert not longhands, f"a longhand overrides the header bar's shorthand: {one} {longhands}"
            for name in set(names) & set(decls):
                important = IMPORTANT.search(decls[name]) is not None
                rank = (important, one.count("#"), one.count("."), len(re.findall(r"(?:^|\s)[a-z]", one)), order)
                if rank >= won.get(name, (rank, None))[0]:
                    won[name] = (rank, IMPORTANT.sub("", decls[name]))
    return {name: value for name, (_, value) in won.items()}


@pytest.mark.parametrize("planted", [
    "header.topbar { background: #ffffff; }",
    "main header.topbar { color: #000; }",
    "header { color: #000 !important; }",
    ".topbar { display: block !important; }",
    "header.topbar { background-color: #ffffff; }",
    "header.topbar { padding-left: 0; }",
    "@media (prefers-color-scheme: dark) {\n  header.topbar { color: #000; }\n}",
    "[class~=topbar] { color: #000; }",
    ":is(header) { color: #000; }",
], ids=["later-same-rule", "more-specific", "important-tag", "important-class", "longhand-background",
        "longhand-padding", "in-a-media-query", "attribute-form", "pseudo-form"])
def test_a_rule_that_overrides_the_header_bar_is_caught(planted):
    css = CSS + "\n" + planted + "\n"
    try:
        winners = _bar_winners(BAR_DECLS, css)
    except AssertionError as refused:
        assert "header bar" in str(refused), refused
        return
    assert winners != BAR_DECLS, planted


def test_the_readme_describes_the_logo_and_the_light_dark_button():
    readme = " ".join((Path(__file__).resolve().parents[1] / "MANUAL.md").read_text(encoding="utf-8").split())
    assert ("Its top line holds the OpenALR logo, the title, and a sun/moon button (a sun in light mode, a moon "
            "in dark mode) that switches the page, charts included, between light and dark; the page follows "
            "the system setting until you pick, and your browser keeps the pick when it allows storage.") in readme
    assert "light and dark follow the system setting until the reader picks one with the sun/moon button" in readme


# ---------------------------------------------------------------- the page (node)

@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return build_site(tmp_path_factory.mktemp("theme"), plain_records())


def _header(tree):
    [bar] = [n for n in walk(tree) if n.get("tag") == "header"]
    return bar


def _button(tree):
    [button] = [n for n in walk(tree) if n.get("attrs", {}).get("data-ctl") == "theme"]
    return button


def _icon(button):
    [icon] = [c for c in button["children"] if c.get("tag") == "svg"]
    shapes = [n["attrs"].get("d") for n in walk(icon) if n.get("tag") == "path"]
    return "sun" if shapes == [SUN] else "moon" if shapes == [MOON] else shapes


def _shows(tree):
    button = _button(tree)
    assert button["attrs"]["aria-label"] == button["attrs"]["title"]
    return _icon(button), button["attrs"]["aria-label"]


def test_page_the_header_line_holds_the_logo_the_title_and_the_button(built):
    page = run_page(built)
    assert page["error"] is None
    tree = page["tree"]
    assert tree["children"][0]["tag"] == "header"
    bar = _header(tree)
    assert bar["class"] == "topbar"
    assert [(c["tag"], c["class"]) for c in bar["children"]] == [("span", "logo"), ("h1", ""), ("button", "themebtn")]
    assert bar["children"][0]["attrs"] == {"id": "alr-logo", "aria-hidden": "true"}
    assert text_of(bar["children"][1]) == "Agent Labor Record - Dashboard"
    assert bar["children"][2]["attrs"]["type"] == "button"
    assert unsafe_nodes(tree) == []
    # no id twice on the whole page: the drawn tree and the logo's own ids together
    ids = [n["attrs"]["id"] for n in walk(tree) if "tag" in n and "id" in n["attrs"]] + DISC_IDS
    assert len(ids) == len(set(ids))


def test_page_with_no_stored_choice_it_follows_the_system(built):
    light = run_page(built)
    assert light["root"] == {} and _shows(light["tree"]) == ("sun", TO_DARK)
    dark = run_page(built, shims={"SCHEME": "dark"})
    assert dark["root"] == {} and _shows(dark["tree"]) == ("moon", TO_LIGHT)


@pytest.mark.parametrize("stored", ["sepia", "", "DARK", "dark "])
def test_page_a_stored_value_that_is_not_a_choice_is_ignored(built, stored):
    page = run_page(built, shims={"SCHEME": "dark", "STORAGE": json.dumps({THEME_KEY: stored})})
    assert page["error"] is None and page["root"] == {} and _shows(page["tree"]) == ("moon", TO_LIGHT)


def test_page_a_stored_choice_wins_over_the_system(built):
    page = run_page(built, shims={"SCHEME": "light", "STORAGE": json.dumps({THEME_KEY: "dark"})})
    assert page["root"] == {"data-theme": "dark"} and _shows(page["tree"]) == ("moon", TO_LIGHT)
    page = run_page(built, shims={"SCHEME": "dark", "STORAGE": json.dumps({THEME_KEY: "light"})})
    assert page["root"] == {"data-theme": "light"} and _shows(page["tree"]) == ("sun", TO_DARK)


def test_page_the_button_switches_the_scheme_and_keeps_the_choice(built):
    click = {"ctl": "theme", "click": True}
    page = run_page(built, actions=[click, click])
    assert page["error"] is None
    first, second = page["steps"]
    assert first["theme"] == "dark" and first["stored"] == {THEME_KEY: "dark"}
    assert second["theme"] == "light" and second["stored"] == {THEME_KEY: "light"}
    assert _shows(page["tree"]) == ("sun", TO_DARK)
    once = run_page(built, actions=[click])
    assert once["root"] == {"data-theme": "dark"} and _shows(once["tree"]) == ("moon", TO_LIGHT)


def test_page_the_button_follows_a_system_change_until_the_reader_picks(built):
    followed = run_page(built, actions=[{"scheme": "dark"}])
    assert followed["root"] == {} and _shows(followed["tree"]) == ("moon", TO_LIGHT)
    picked = run_page(built, actions=[{"ctl": "theme", "click": True}, {"scheme": "dark"}, {"scheme": "light"}])
    assert picked["root"] == {"data-theme": "dark"} and _shows(picked["tree"]) == ("moon", TO_LIGHT)


SIZES = ("width", "height", "max-width", "max-height", "min-width", "min-height")
# What else draws the logo at another size: a logical size, or a scale. Not modelled: a rule that
# sets one on the logo fails.
OTHER_SIZES = ("inline-size", "block-size", "min-inline-size", "max-inline-size", "min-block-size",
               "max-block-size", "transform", "scale", "zoom")
IMPORTANT = re.compile(r"\s*!\s*important\s*$", re.IGNORECASE)
COMPOUND = re.compile(r"([a-z][\w-]*)?((?:[.#][\w-]+)*)")


def _rules(css=None):
    """Every rule as (media or None, selector, {property: value}); one level of @media."""
    text = re.sub(r"/\*.*?\*/", "", CSS if css is None else css, flags=re.DOTALL)
    out = []

    def block(part, media):
        at = 0
        while (open_at := part.find("{", at)) >= 0:
            head = " ".join(part[at:open_at].split())
            depth, end = 1, open_at + 1
            while depth:
                depth += {"{": 1, "}": -1}.get(part[end], 0)
                end += 1
            body = part[open_at + 1:end - 1]
            if head.startswith("@media"):
                block(body, head)
            else:
                out.append((media, head, {n.strip(): v.strip() for n, v in
                                          (d.split(":", 1) for d in body.split(";") if ":" in d)}))
            at = end

    block(text, None)
    return out


def _compound_matches(compound, node):
    found = COMPOUND.fullmatch(compound)
    assert compound and found, f"a selector that sizes something, in a form this test does not model: {compound!r}"
    tag, rest = found.groups()
    return ((tag is None or tag == node["tag"])
            and set(re.findall(r"\.([\w-]+)", rest)) <= set(node["class"].split())
            and all(i == node.get("id") for i in re.findall(r"#([\w-]+)", rest)))


def _selector_matches(selector, chain):
    """Whether a selector of compounds joined by spaces (descendants) matches ``chain[-1]``."""
    parts = selector.split()
    if not _compound_matches(parts[-1], chain[-1]):
        return False
    at = len(chain) - 1
    for part in reversed(parts[:-1]):
        at -= 1
        while at >= 0 and not _compound_matches(part, chain[at]):
            at -= 1
        if at < 0:
            return False
    return True


def _logo_box(chain, css=None):
    """The width and height (px) the stylesheet gives the logo's svg with its holder under ``chain``
    (root first), by the cascade: importance, then specificity, then the later rule. Every rule that
    sets a size is read; one in a form this test cannot match fails it, and so does a logical size or
    a scale on the logo. An empty answer means no rule sizes the svg, which then draws at its own
    attributes' size, the file's 1004 x 1004."""
    target = [*chain, {"tag": "span", "class": "logo", "id": site.LOGO_ID}, {"tag": "svg", "class": ""}]
    won = {}
    for order, (media, selector, decls) in enumerate(_rules(css)):
        decls = {name.lower(): value for name, value in decls.items()}
        if not set(SIZES + OTHER_SIZES) & set(decls):
            continue
        for one in (s.strip() for s in selector.split(",")):
            if not _selector_matches(one, target):
                continue
            assert media is None, f"a media query sizes the logo: {media} {one}"
            other = sorted(set(OTHER_SIZES) & set(decls))
            assert not other, f"the logo is sized in a form this test does not model: {one} {other}"
            for name in set(SIZES) & set(decls):
                important = IMPORTANT.search(decls[name]) is not None
                rank = (important, one.count("#"), one.count("."), len(re.findall(r"(?:^|\s)[a-z]", one)), order)
                if rank >= won.get(name, (rank, None))[0]:
                    won[name] = (rank, IMPORTANT.sub("", decls[name]))
    assert set(won) <= {"width", "height"}, won
    box = {name: re.fullmatch(r"(\d+)px", value) for name, (_, value) in won.items()}
    assert all(box.values()), won
    return {name: int(found.group(1)) for name, found in box.items()}


# Where the harness reports the logo's holder on a refused document, and in the drawn bar.
IN_BODY = [{"tag": "html", "class": ""}, {"tag": "body", "class": ""}]
IN_BAR = [*IN_BODY, {"tag": "main", "class": ""}, {"tag": "header", "class": "topbar"}]


@pytest.mark.parametrize("planted", [
    "svg { width: 1004px !important; height: 1004px !important; }",
    "svg { width: 1004px!IMPORTANT; height: 1004px ! important; }",
    ".logo svg { inline-size: 1004px; block-size: 1004px; }",
    ".logo svg { transform: scale(16); }",
    "svg { scale: 16; }",
    "svg { zoom: 16; }",
    ".logo svg { WIDTH: 1004px; HEIGHT: 1004px; }\nheader.topbar .logo svg { WIDTH: 1004px; HEIGHT: 1004px; }",
], ids=["important", "important-spelled-otherwise", "logical-sizes", "transform", "scale", "zoom", "upper-case"])
def test_a_rule_that_draws_the_logo_larger_another_way_is_caught(planted):
    assert _logo_box(IN_BODY) == {"width": 64, "height": 64} == _logo_box(IN_BAR)
    css = CSS + "\n" + planted + "\n"
    for chain in (IN_BODY, IN_BAR):
        try:
            box = _logo_box(chain, css)
        except AssertionError as refused:
            assert "does not model" in str(refused), refused
            continue
        assert box != {"width": 64, "height": 64}, (planted, chain)


def test_page_the_logo_is_64_px_even_when_the_data_is_refused_and_it_stays_out_of_the_header(tmp_path, built):
    """On a refused document the header is never drawn, so the logo's holder stays where the template
    put it, in the body. The harness reports that position (its ancestors); this test then reads which
    of the stylesheet's rules match the logo's svg there and the width and height they set. The harness
    has no layout engine: the box is those two values (the svg's own attributes, 1004 x 1004, would
    draw it full size if no rule matched)."""
    assert 'width="1004" height="1004"' in site.LOGO_SVG
    refused = build_site(tmp_path, plain_records())
    doc = site.read_data_js((refused / "data.js").read_text())
    doc["data_version"] = str(int(DATA_VERSION) + 1)  # a version the page does not know
    (refused / "data.js").write_text(site.data_js(doc))
    page = run_page(refused)
    assert "data_version" in page["error"]
    assert not any(n.get("tag") == "header" for n in walk(page["tree"]))
    assert page["logoAt"] == [{"tag": "html", "class": ""}, {"tag": "body", "class": ""}]
    box = _logo_box(page["logoAt"])
    assert box == {"width": 64, "height": 64}, box
    # and the same 64 px where the drawn page puts it, in the bar
    drawn = run_page(built)
    assert [a["tag"] for a in drawn["logoAt"]] == ["html", "body", "main", "header"]
    assert drawn["logoAt"][-1]["class"] == "topbar"
    assert _logo_box(drawn["logoAt"]) == {"width": 64, "height": 64}


@pytest.mark.parametrize("shims", [
    {"STORAGE": "throw"}, {"STORAGE": "absent"}, {"SCHEME": "absent"}, {"SCHEME": "throw"}, {"ROOT": "throw"},
    {"LOGO": "throw"}, {"LOGO": "absent"},
    {"STORAGE": "throw", "SCHEME": "throw", "ROOT": "throw", "LOGO": "throw"},
], ids=lambda s: "-".join(f"{k.lower()}-{v}" for k, v in s.items()))
def test_page_is_drawn_without_storage_media_root_or_logo(built, shims):
    plain = run_page(built)
    page = run_page(built, shims=shims, actions=[{"ctl": "theme", "click": True}])
    assert page["error"] is None
    assert unsafe_nodes(page["tree"]) == []
    # everything below the header line is the same page
    assert page["tree"]["children"][1:] == plain["tree"]["children"][1:]
    bar = _header(page["tree"])
    has_logo = "LOGO" not in shims
    assert [c["tag"] for c in bar["children"]] == ["span"] * has_logo + ["h1", "button"]
    # the click still switches the page for this visit; only a working store keeps it
    assert _shows(page["tree"]) == ("moon", TO_LIGHT)
    if shims.get("STORAGE") in ("throw", "absent"):
        assert page["stored"] == {}
    if "ROOT" in shims:
        assert page["root"] == {}
    else:
        assert page["root"] == {"data-theme": "dark"}
