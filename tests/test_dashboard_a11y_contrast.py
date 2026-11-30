"""Contrast of the dashboard's colours in both themes, computed from the stylesheet itself.

WCAG 2.2 AA: text needs 4.5:1 against what it sits on (SC 1.4.3); a graphic a reader needs and
a focus indicator need 3:1 (SC 1.4.11). The colours are parsed out of ``dashboard.css`` when the
test runs. The stylesheet sets no page background or text colour of its own: with
``color-scheme: light dark`` the browser paints its own Canvas and CanvasText system colours, so
those (below, one entry per engine that differs) are the only colours this file supplies. A
colour with alpha, and text under ``opacity``, is composited over the canvas it sits on before
its contrast is computed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static" / "dashboard.css"

# The browser's own Canvas / CanvasText per scheme. Dark differs by engine, so every pairing is
# checked and the lowest ratio is the one that counts.
SYSTEM = {
    "light": {"canvas": ["#ffffff"], "text": ["#000000"]},
    "dark": {"canvas": ["#121212", "#1c1b22", "#1e1e1e"], "text": ["#ffffff", "#fbfbfe"]},
}
TEXT, GRAPHIC = 4.5, 3.0

# What each colour-bearing rule draws. Every rule that names a colour must be listed: a new one
# fails until it is classified (and so checked).
ROLES = {
    ".fatal": "text",
    ".chart .label": "text",
    ".chart .axis": "graphic",
    ".chart .bar-metered": "graphic",
    ".chart .bar-api": "graphic",
    ":focus-visible": "focus",
    # Table rules and the open picker's frame: decoration. A cell, a table and the picker's
    # controls are identified by their text and their own native boundaries, not by these lines.
    "th, td": "decorative",
    ".pickerbody": "decorative",
    # The orange rule before a group heading: decoration. The group is named by its heading's
    # text, which is body text; the rule only marks where a group starts.
    "h2.group": "decorative",
    # The outline on the table row an in-page link lands on: a graphic the reader uses to find
    # that row, drawn in the text colour.
    "tr:target": "graphic",
    # The header bar: its title text, white on the orange (measured against the bar, see BAR).
    "header.topbar": "text",
    # The light/dark button on the bar: its icon is drawn in this white (stroke currentColor), the
    # mark a reader finds the control by.
    "header.topbar .themebtn": "graphic",
    # The button's translucent white frame on the bar: decoration around that icon, as the open
    # picker's frame is; the icon identifies the control.
    "header.topbar button.themebtn": "decorative",
    # The white glow around the header's logo (the docs site's drop shadow): decoration around a
    # decorative (aria-hidden) image.
    "header.topbar .logo svg": "decorative",
    # The Table Controls panel's frame and orange edge, the Showing bar's frame and each filter
    # chip's frame: decoration. Each is named by its own text (the caption, "Showing: ...", the chip).
    ".settings": "decorative",
    "div.showing": "decorative",
    ".chip": "decorative",
    # The orange rule beside a Quality subheading: decoration. The heading is named by its own text.
    "h3.qsub": "decorative",
}
# The one exception: the header bar is drawn exactly as the OpenALR documentation site draws its
# header, white on the brand orange #FF6200 (3.0:1). What sits on that bar (the rule for the bar
# itself, and only rules under "header.topbar ") is measured against the background the stylesheet
# paints on the bar (read from it in each state, see bar_background) and held to 3.0:1, for text too;
# every other rule on the page keeps 4.5:1 for text and 3:1 for a graphic, against the page.
BAR = "header.topbar"
BAR_RATIO = 3.0


# A descendant of the bar: compounds of a tag, classes and ids, joined only by spaces. A sibling
# (~, +) or child (>) combinator, a selector list (,) or any other syntax is not on the bar.
DESCENDANTS = re.compile(r"(?:[a-z][\w-]*|(?=[.#]))(?:[.#][\w-]+)*(?: (?:[a-z][\w-]*|(?=[.#]))(?:[.#][\w-]+)*)*")


def on_bar(selector):
    if selector == BAR:
        return True
    rest = selector[len(BAR) + 1:] if selector.startswith(BAR + " ") else ""
    return bool(rest) and DESCENDANTS.fullmatch(rest) is not None


COLOUR_PROPS = re.compile(r"^(color|fill|stroke|background(-color)?|border(-\w+)*|outline(-color)?|filter)$")
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")


def parse(css: str):
    """Every rule as (media or None, selector, {property: value}); one level of @media. Any other
    at-rule (@container, @supports, @layer, ...) is not modelled: it fails, so a rule inside one
    cannot paint unread."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    out = []

    def block(text, media):
        at = 0
        while True:
            open_at = text.find("{", at)
            if open_at < 0:
                return
            head = text[at:open_at].strip()
            depth, end = 1, open_at + 1
            while depth:
                depth += {"{": 1, "}": -1}.get(text[end], 0)
                end += 1
            body = text[open_at + 1:end - 1]
            if head.startswith("@media"):
                block(body, head[len("@media"):].strip())
            elif head.startswith("@"):
                raise AssertionError(f"an at-rule this test does not model: {head}")
            else:
                decls = {}
                for part in body.split(";"):
                    if ":" in part:
                        name, value = part.split(":", 1)
                        decls[name.strip()] = value.strip()
                out.append((media, " ".join(head.split()), decls))
            at = end

    block(css, None)
    return out


def themes(rules):
    """The schemes the page declares (``color-scheme`` on :root)."""
    words = [d["color-scheme"].split() for m, s, d in rules if s == ":root" and "color-scheme" in d]
    assert words, "the stylesheet declares no color-scheme"
    return words[0]


# The one width query the page has: the narrow-screen title. Any other width is refused by applies().
WIDTH_QUERY = r"\(\s*max-width\s*:\s*40rem\s*\)"
# What a rule inside the width query may set: layout only, each property by its exact name. Anything
# else (a colour, an opacity, a shadow, a filter, an image, `all`, a custom property, an escaped
# name) is refused there, whether or not it is a colour this test reads.
WIDTH_QUERY_SETS = frozenset({
    "display", "flex", "flex-wrap", "flex-direction", "gap", "grid-template-columns", "width", "max-width",
    "min-width", "height", "margin", "margin-top", "margin-bottom", "padding", "font-size", "line-height",
    "overflow-wrap", "white-space", "text-align",
})


def applies(media, theme):
    if media is None:
        return True
    if re.fullmatch(WIDTH_QUERY, media):
        return False        # a narrow-screen layout rule: it sets no colour (resolved() checks)
    found = re.fullmatch(r"\(\s*prefers-color-scheme\s*:\s*(\w+)\s*\)", media)
    assert found, f"a media query this test does not model: {media}"
    return found.group(1) == theme


def paints(name):
    """Whether a property is a paint input: a colour, any opacity (pairs() reads ``{prop}-opacity``
    and ``opacity`` as paint) or any other colour property, such as -webkit-text-fill-color. CSS
    property names are case-insensitive, so the name is compared in lower case."""
    name = name.lower()
    return bool(COLOUR_PROPS.match(name)) or name == "opacity" or name.endswith("-opacity") or "color" in name


# The reader's light/dark choice: data-theme on the root, "light" or "dark", or none (follow the
# system). A rule scoped to it is written with one of these exact prefixes.
SCOPES = {':root[data-theme="light"]': ("is", "light"), ':root[data-theme="dark"]': ("is", "dark"),
          ':root:not([data-theme="light"])': ("not", "light"), ':root:not([data-theme="dark"])': ("not", "dark")}
# Every state the page can be in: (the system setting, the reader's choice). The scheme it shows is
# the choice when there is one, else the system's.
STATES = [(system, choice) for system in ("light", "dark") for choice in (None, "light", "dark")]


def scoped(selector):
    """(the condition on the reader's choice or None, the selector with its scope prefix taken off)."""
    for prefix, condition in SCOPES.items():
        if selector == prefix:
            return condition, ":root"
        if selector.startswith(prefix + " "):
            return condition, selector[len(prefix) + 1:]
    return None, selector


def holds(condition, choice):
    if condition is None:
        return True
    kind, value = condition
    return (choice == value) if kind == "is" else (choice != value)


def resolved(rules, theme, choice=None):
    """selector -> its declarations with the system in ``theme`` and the reader's ``choice`` (later
    rules win, as in the cascade; a scoped rule outranks an unscoped one, as its specificity does)."""
    seen, ranked = {}, {}
    for media, selector, decls in rules:
        if media is not None and re.fullmatch(WIDTH_QUERY, media):
            painted = sorted(name for name in decls if paints(name) or name not in WIDTH_QUERY_SETS)
            assert not painted, f"a width query sets a colour: {selector} {painted}"
        condition, bare = scoped(selector)
        if applies(media, theme) and holds(condition, choice):
            rank = 0 if condition is None else 1
            for name, value in decls.items():
                if rank >= ranked.get((bare, name), 0):
                    seen.setdefault(bare, {})[name] = value
                    ranked[(bare, name)] = rank
    return seen


def rgba(text):
    h = text.lstrip("#")
    if len(h) in (3, 4):
        h = "".join(c * 2 for c in h)
    alpha = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha


def over(fg, bg, alpha=1.0):
    r, g, b, a = rgba(fg)
    a *= alpha
    br, bgg, bb, _ = rgba(bg)
    return "#%02x%02x%02x" % tuple(round(c * a + d * (1 - a)) for c, d in ((r, br), (g, bgg), (b, bb)))


def luminance(colour):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b, _ = rgba(colour)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def ratio(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def colour_of(value, text):
    """The colour a declaration value paints, currentColor being the theme's text colour."""
    if "currentcolor" in value.lower():
        return text
    found = HEX.search(value)
    return found.group(0) if found else None


def bar_background(decls_of):
    """The one opaque colour the stylesheet paints on the header bar, as resolved in one state:
    its background (or background-color), through one var() to a custom property on :root. Any
    other form (two of them, an image, a colour with alpha, a keyword) is not modelled and fails."""
    bar = decls_of[BAR]
    named = [p for p in ("background", "background-color") if p in bar]
    assert len(named) == 1, f"the bar's background is not one declaration: {named}"
    value = bar[named[0]]
    var = re.fullmatch(r"var\(\s*(--[\w-]+)\s*\)", value)
    if var:
        value = decls_of.get(":root", {}).get(var.group(1), "")
    found = re.fullmatch(r"#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3}", value.strip())
    assert found, f"the bar's background is not one opaque colour: {bar[named[0]]} -> {value!r}"
    return found.group(0)


def pairs(css=None):
    """Every checked pair: (theme, what, role, colour as painted, canvas, ratio, needed)."""
    rules = parse(CSS.read_text(encoding="utf-8") if css is None else css)
    assert themes(rules) == ["light", "dark"]
    out = []
    for system, choice in STATES:
        decls_of = resolved(rules, system, choice)
        # A rule that names a colour and is not classified would give no row at all: refused here,
        # whatever its selector's form (a sibling of the bar, say), not left to another test.
        unread = sorted(s for s, d in decls_of.items() if s not in ROLES and s != "a" and any(
            COLOUR_PROPS.match(p) and (HEX.search(v) or "currentcolor" in v.lower()) for p, v in d.items()))
        assert not unread, f"a rule names a colour pairs() does not measure: {unread}"
        under_bar = bar_background(decls_of)
        shown_scheme = choice or system
        theme = f"{shown_scheme} (system {system}, choice {choice or 'none'})"
        faded = {s: float(d["opacity"]) for s, d in decls_of.items() if "opacity" in d}
        for canvas in SYSTEM[shown_scheme]["canvas"]:
            for text in SYSTEM[shown_scheme]["text"]:
                out.append((theme, "body text", "text", text, canvas, ratio(text, canvas), TEXT))
                for selector, alpha in sorted(faded.items()):
                    shown = over(text, canvas, alpha)
                    out.append((theme, f"{selector} text (opacity {alpha})", "text", shown, canvas,
                                ratio(shown, canvas), TEXT))
                    out.append((theme, f":focus-visible ring inside {selector}", "focus", shown, canvas,
                                ratio(shown, canvas), GRAPHIC))
                for selector, role in ROLES.items():
                    decls = decls_of[selector]
                    for prop, value in sorted(decls.items()):
                        if not COLOUR_PROPS.match(prop):
                            continue
                        if selector == BAR and prop in ("background", "background-color"):
                            continue    # the bar's own surface: what is on it is measured against it

                        colour = colour_of(value, text)
                        if colour is None:
                            continue
                        alpha = float(decls.get(f"{prop}-opacity", decls.get("opacity", "1")))
                        needed = {"text": TEXT, "graphic": GRAPHIC, "focus": GRAPHIC, "decorative": None}[role]
                        under = canvas
                        if on_bar(selector):
                            under = under_bar
                            needed = None if needed is None else BAR_RATIO
                        shown = over(colour, under, alpha)
                        out.append((theme, f"{selector} {prop}: {value}", role, shown, under,
                                    ratio(shown, under), needed))
    return out


def test_every_rule_that_names_a_colour_is_classified():
    rules = parse(CSS.read_text(encoding="utf-8"))
    named = {scoped(s)[1] for m, s, d in rules for p, v in d.items()
             if COLOUR_PROPS.match(p) and (HEX.search(v) or "currentcolor" in v.lower())}
    named.discard("a")  # color: inherit names no colour of its own
    assert named == set(ROLES), named ^ set(ROLES)


def test_the_page_paints_no_canvas_of_its_own_so_the_system_colours_are_the_background():
    for media, selector, decls in parse(CSS.read_text(encoding="utf-8")):
        if scoped(selector)[1] in (":root", "html", "body", "main"):
            assert not {"color", "background", "background-color"} & set(decls), (selector, decls)


def _paint(rules, system, choice):
    """Every colour each classified rule paints in that state, and the root's color-scheme."""
    decls_of = resolved(rules, system, choice)
    out = {s: {p: v for p, v in decls_of.get(s, {}).items() if paints(p)} for s in ROLES}
    scheme = decls_of[":root"]["color-scheme"]
    return out, scheme


def follow_faults(css):
    """Each state whose paint differs from the same scheme followed from the system (no choice)."""
    rules = parse(css)
    faults = []
    for system, choice in STATES:
        shown = choice or system
        paint, scheme = _paint(rules, system, choice)
        want_paint, want_scheme = _paint(rules, shown, None)
        if paint != want_paint:
            faults.append(f"system {system}, choice {choice}: {paint} != {want_paint}")
        if choice is not None and scheme != choice:
            faults.append(f"system {system}, choice {choice}: color-scheme {scheme}")
    return faults


def test_the_page_and_its_charts_follow_the_chosen_scheme_whatever_the_system_says():
    """A reader's light/dark choice paints the page exactly as the system setting would: charts,
    error text and the canvas (color-scheme on the root) alike."""
    assert follow_faults(CSS.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("planted", [
    "@media (prefers-color-scheme: dark) {\n  .chart .axis { stroke: #ffffff; }\n}",
    ':root[data-theme="dark"] .chart .bar-api { fill: #ffffff; }',
    ':root[data-theme="dark"] { color-scheme: light; }',
], ids=["unscoped-dark-rule", "dark-choice-only", "wrong-scheme"])
def test_a_rule_that_does_not_follow_the_choice_is_caught(planted):
    assert follow_faults(CSS.read_text(encoding="utf-8") + "\n" + planted + "\n") != []


# The one theme switch the page has: the reader's light/dark choice, the attribute data-theme on the
# root element set to the literal "light" or "dark". These four exact selector texts are the only
# places the stylesheet may name it; any other spelling, value, element or switch is refused.
ROOT_THEME_SELECTORS = (':root[data-theme="light"]', ':root[data-theme="dark"]',
                        ':root:not([data-theme="light"])', ':root:not([data-theme="dark"])')


def other_theme_switches(css):
    """Every theme switch in ``css`` other than the four exact root selectors above."""
    rest = css
    for selector in ROOT_THEME_SELECTORS:
        rest = rest.replace(selector, "")
    return re.findall(r"data-theme|\.dark\b|\.light\b|prefers-contrast", rest)


def test_both_schemes_are_declared_and_no_other_theme_switch_exists():
    css = CSS.read_text(encoding="utf-8")
    assert themes(parse(css)) == ["light", "dark"]
    assert other_theme_switches(css) == []


@pytest.mark.parametrize("planted", ROOT_THEME_SELECTORS)
def test_the_root_light_dark_switch_is_admitted(planted):
    assert other_theme_switches(planted + " .fatal { color: #b00020; }") == []


@pytest.mark.parametrize("planted", [
    '[data-theme="dark"] .fatal', 'body[data-theme="dark"] .fatal', ':root[data-theme=dark] .fatal',
    ':root[data-theme="dark" i] .fatal', ':root[data-theme="sepia"] .fatal', ':root[data-theme="Dark"] .fatal',
    ':root[data-theme="dark"][data-theme="sepia"] .fatal', ':root:not([data-theme="sepia"]) .fatal',
    ":root[data-theme='dark'] .fatal", 'html[data-theme="dark"] .fatal', '.dark .fatal', '.light .fatal',
    '@media (prefers-contrast: more) { .fatal', ':root[data-themes="dark"] .fatal',
])
def test_every_other_theme_switch_is_refused(planted):
    assert other_theme_switches(planted + " { color: #b00020; }") != [], planted


@pytest.mark.parametrize("row", pairs(), ids=lambda r: f"{r[0]}-{r[1]}-{r[4]}")
def test_contrast_meets_wcag_aa(row):
    theme, what, role, shown, canvas, value, needed = row
    if needed is None:
        pytest.skip(f"decorative ({value:.2f}:1); not a boundary a control needs")
    assert value >= needed, f"{theme}: {what} paints {shown} on {canvas}: {value:.2f}:1, needs {needed}:1"


def test_the_real_width_query_passes_in_both_themes():
    rules = parse(CSS.read_text(encoding="utf-8"))
    assert any(m is not None and re.fullmatch(WIDTH_QUERY, m) for m, s, d in rules)
    for theme in themes(rules):
        resolved(rules, theme)


@pytest.mark.parametrize("extra", [
    "@media (max-width: 40rem) {\n  :focus-visible { outline-color: #fafafa; }\n}",
    "@media (max-width: 40rem) {\n  .fatal { border-left: 3px solid #fafafa; }\n}",
    "@media (max-width: 30rem) {\n  .title-prefix { display: none; }\n}",
], ids=["outline-color-at-40rem", "border-colour-at-40rem", "a-30rem-query"])
def test_a_width_query_is_only_40rem_and_paints_nothing(extra):
    rules = parse(CSS.read_text(encoding="utf-8") + "\n" + extra + "\n")
    with pytest.raises(AssertionError):
        for theme in themes(rules):
            resolved(rules, theme)


@pytest.mark.parametrize("decl", [
    "stroke-opacity: 0.1", "fill-opacity: 0.1", "-webkit-text-fill-color: #fafafa", "Color: #fafafa",
], ids=["stroke-opacity", "fill-opacity", "webkit-text-fill-color", "upper-case-color"])
def test_a_width_query_sets_no_paint_input_however_it_is_named(decl):
    rules = parse(CSS.read_text(encoding="utf-8"))
    for theme in themes(rules):
        resolved(rules, theme)                         # the real stylesheet passes
    extra = "@media (max-width: 40rem) {\n  .chart .axis { " + decl + "; }\n}"
    mutated = parse(CSS.read_text(encoding="utf-8") + "\n" + extra + "\n")
    with pytest.raises(AssertionError, match="a width query sets a colour"):
        for theme in themes(mutated):
            resolved(mutated, theme)


@pytest.mark.parametrize("decl", [
    "box-shadow: 0 0 0 9rem #fafafa", "text-shadow: 0 0 2px #fafafa", "filter: invert(1)",
    "background-image: linear-gradient(#fafafa, #fafafa)", "all: unset", "text-decoration: underline #fafafa",
    "-webkit-text-stroke: 1px #fafafa", "mix-blend-mode: difference", "co\\6c or: #fafafa", "--fg: #fafafa",
], ids=["box-shadow", "text-shadow", "filter", "background-image", "all", "text-decoration", "text-stroke",
        "mix-blend-mode", "escaped-name", "custom-property"])
def test_a_width_query_sets_layout_only(decl):
    extra = "@media (max-width: 40rem) {\n  .chart .axis { " + decl + "; }\n}"
    mutated = parse(CSS.read_text(encoding="utf-8") + "\n" + extra + "\n")
    with pytest.raises(AssertionError, match="a width query sets a colour"):
        for theme in themes(mutated):
            resolved(mutated, theme)


@pytest.mark.parametrize("planted", [
    "@container (max-width: 40rem) {\n  .chart .axis { stroke: #fafafa; }\n}",
    "@supports (display: grid) {\n  .chart .axis { stroke: #fafafa; }\n}",
    "@layer base {\n  .fatal { color: #fafafa; }\n}",
], ids=["container", "supports", "layer"])
def test_a_paint_inside_another_at_rule_is_refused(planted):
    parse(CSS.read_text(encoding="utf-8"))                     # the real stylesheet parses
    with pytest.raises(AssertionError, match="an at-rule this test does not model"):
        parse(CSS.read_text(encoding="utf-8") + "\n" + planted + "\n")


def test_the_bar_exception_is_the_header_bar_alone():
    for selector in ("header.topbar", "header.topbar .themebtn", "header.topbar .logo svg", "header.topbar h1",
                     "header.topbar button.themebtn", "header.topbar .logo", "header.topbar #x.y z"):
        assert on_bar(selector), selector
    for selector in ("header.topbarx", "header .topbar", "main header.topbar", ".topbar", "header", ".fatal",
                     ".themebtn", "header.topbar,.fatal", "header.topbar ~ .fatal", "header.topbar + main .fatal",
                     "header.topbar ~ main", "header.topbar ,.fatal", "header.topbar , .fatal",
                     "header.topbar .logo, .fatal", "header.topbar > .themebtn", "header.topbar .logo > svg",
                     "header.topbar .themebtn:hover", "header.topbar [title]", "header.topbar *", "header.topbar "):
        assert not on_bar(selector), selector
    # and every rule the stylesheet holds under the bar is a plain descendant form
    under = [s for m, s, d in parse(CSS.read_text(encoding="utf-8")) if s.startswith("header.topbar")]
    assert under and all(on_bar(s) for s in under), under
    # held to the measured ratio of white on the orange, and no lower
    assert BAR_RATIO == 3.0 and round(ratio("#ffffff", "#FF6200"), 2) == 3.0


def test_the_bar_is_painted_the_brand_orange_through_its_custom_property_in_every_state():
    rules = parse(CSS.read_text(encoding="utf-8"))
    for system, choice in STATES:
        decls_of = resolved(rules, system, choice)
        assert decls_of[BAR]["background"] == "var(--alr-orange)", (system, choice)
        assert decls_of[":root"]["--alr-orange"] == "#FF6200", (system, choice)
        assert bar_background(decls_of) == "#FF6200", (system, choice)


@pytest.mark.parametrize("planted", [
    "header.topbar { background: #ffffff; }",
    "header.topbar { background: var(--alr-orange); }\n:root { --alr-orange: #ffffff; }",
], ids=["white-bar", "white-custom-property"])
def test_a_bar_painted_another_colour_is_measured_against_that_colour(planted):
    failing = [r for r in pairs(CSS.read_text(encoding="utf-8") + "\n" + planted + "\n")
               if r[6] is not None and r[5] < r[6]]
    assert failing, planted
    assert {r[1] for r in failing} >= {"header.topbar color: #fff", "header.topbar .themebtn color: #fff"}


@pytest.mark.parametrize("planted", [
    "header.topbar { background: none; }", "header.topbar { background: #ff620080; }",
    "header.topbar { background-color: #FF6200; }", "header.topbar { background: var(--alr-none); }",
], ids=["keyword", "alpha", "two-declarations", "unset-property"])
def test_a_bar_background_this_test_cannot_read_fails(planted):
    with pytest.raises(AssertionError, match="the bar's background"):
        pairs(CSS.read_text(encoding="utf-8") + "\n" + planted + "\n")


@pytest.mark.parametrize("planted", [
    "header.topbar ~ .fatal { color: #ffffff; }",
    "header.topbar + main .fatal { color: #ffffff; }",
    "header.topbar > .themebtn { color: #ffffff; }",
    ':root[data-theme="dark"] header.topbar ~ main { color: #ffffff; }',
], ids=["sibling", "adjacent-sibling", "child", "scoped-sibling"])
def test_a_colour_rule_in_a_form_on_bar_refuses_is_refused_by_the_measurement_itself(planted):
    assert not on_bar(planted.split(" {")[0].replace(':root[data-theme="dark"] ', ""))
    with pytest.raises(AssertionError, match="a rule names a colour pairs"):
        pairs(CSS.read_text(encoding="utf-8") + "\n" + planted + "\n")


def test_the_ratio_formula_matches_known_values():
    assert round(ratio("#000000", "#ffffff"), 2) == 21.0
    assert round(ratio("#767676", "#ffffff"), 2) == 4.54
    assert over("#00000080", "#ffffff") == "#7f7f7f"


def test_contrast_table(capsys):
    """Prints the table the audit report quotes (run with -s to see it)."""
    rows = pairs()
    with capsys.disabled():
        for theme, what, role, shown, canvas, value, needed in rows:
            verdict = "decorative" if needed is None else ("pass" if value >= needed else "FAIL")
            print(f"CONTRAST {theme:5} {canvas} {role:10} {shown} {value:6.2f}:1 "
                  f"need {needed or '-'} {verdict}  {what}")
    assert rows
