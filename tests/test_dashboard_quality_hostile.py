"""Hostile text in the Quality and About screens: every value from the document is only ever text.

The data document is untrusted at display. A tampered document puts control and escape
characters, bidirectional marks, lone surrogates, markup, a 3000-character value and the page's
own row names into every string these two screens print, and the screens must draw them as text,
make no element or attribute from them, and keep the figures as they were.
"""

from __future__ import annotations

import json

import pytest
from dashboard_page_support import (
    build_site,
    rec,
    require_node,
    rows_of,
    run,
    run_page,
    tables,
    text_of,
    unsafe_nodes,
    walk,
    write_jsonl,
)
from dashboard_quality_support import (
    build_details_section,
    called,
    quality_docs,
    quality_page,
    quality_section,
    quality_tables,
)

from alr_emit.dashboard import site as site_mod

SPECIAL = ("(none)", "(untagged)", "(ambiguous)", "(total)", "")
NASTY = [
    "".join(chr(c) for c in range(32)),                       # every C0 control, NUL and line breaks among them
    "\x1b[31mred\x1b[0m\x1b]0;title\x07",                      # terminal escapes
    "\x7f\x80\x9b\x9d",                                        # DEL and C1 controls
    "\u202egnp.exe\u202c",                                     # right-to-left override
    "\u2066isolate\u2069\u200f\u200e\u061c",                    # isolates and direction marks
    "\u2028\u2029\u0085",                                      # line and paragraph separators
    "x\ud800y",                                                # a lone high surrogate
    "x\udfffy",                                                # a lone low surrogate
    "A" * 3000,                                                # oversized
    "<img src=x onerror=alert(1)>",
    '"><svg/onload=alert(1)>',
    "</script><script>alert(1)</script>",
    "javascript:alert(1)",
    "=cmd|' /C calc'!B0",
    "(untagged)", "(none)", "(ambiguous)", "(total)", "",
    "__proto__", "constructor", "hasOwnProperty",
    "\ufeff\u200b\u2060",                                       # zero-width characters
]
BAD_TAGS = ("script", "img", "iframe", "style", "svg", "object", "embed", "link")


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def label_text(value):
    """The label the page gives a value of the records: quoted when empty or like one of its own rows."""
    return json.dumps(value) if value in SPECIAL else value


def set_column(doc, name, values):
    doc["sparse"].pop(name, None)
    doc["columns"][name] = values


def hostile_docs():
    """One record per hostile value, each with its own agent, model and project: the dictionaries
    (built in record order) are replaced, entry by entry, by the hostile strings."""
    return [rec(request_id=f"h{i}", agent_id=f"a{i}", model=f"m{i}", tags=[f"project:p{i}"], cost_usd=1.0 + i,
                cost_basis="metered", finished_at="2026-10-01T12:00:00Z", emitted_at="2026-10-01T12:00:01Z")
            for i in range(len(NASTY))]


def dense_column(doc, name):
    if name in doc["sparse"]:
        spec = doc["sparse"][name]
        out = [spec["default"]] * doc["rows"]
        for at, value in zip(spec["at"], spec["values"], strict=True):
            out[at] = value
        return out
    return doc["columns"][name]


@pytest.fixture(scope="module")
def tampered(tmp_path_factory):
    """A built site whose agent, model and project values, and every header string, are hostile."""
    site = build_site(tmp_path_factory.mktemp("quality-hostile"), hostile_docs(), "site", "--tz", "utc")
    doc = site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))
    assert doc["rows"] == len(NASTY)
    doc["dicts"]["agent"] = list(NASTY)
    doc["dicts"]["model"] = list(reversed(NASTY))
    doc["reserved_dicts"]["project"] = [NASTY[(i * 5) % len(NASTY)] for i in range(len(NASTY))]
    h = doc["header"]
    h["tz"] = NASTY[3]
    h["engine_version"] = NASTY[8]
    h["generated_at"] = NASTY[1]
    h["schemas"] = [NASTY[0], NASTY[9], NASTY[6]]
    h["price_book"].update(version=NASTY[2], as_of=NASTY[4], published_at=NASTY[5], origin=NASTY[10],
                           label=NASTY[11], models=NASTY[12])
    h["inputs"] = [{"path": p, "sha256": NASTY[(i + 1) % len(NASTY)], "bytes": NASTY[(i + 2) % len(NASTY)]}
                   for i, p in enumerate(NASTY)]
    for name in doc["health"]["counts"]:
        doc["health"]["counts"][name] = NASTY[9] if name == "problems" else doc["health"]["counts"][name]
    (site / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")
    return site, doc


def assert_text_only(tree):
    assert unsafe_nodes(tree) == []
    assert not [n["tag"] for n in walk(tree) if n.get("tag") in BAD_TAGS and n.get("ns") is None]
    for node in walk(tree):
        for value in node.get("attrs", {}).values():
            assert "<" not in value and "\x00" not in value


def test_the_tampered_document_really_holds_the_hostile_values(tampered):
    _, doc = tampered
    assert "A" * 3000 in doc["dicts"]["agent"] and "x\ud800y" in doc["dicts"]["model"]
    assert any(ord(ch) < 32 for ch in doc["dicts"]["agent"][0])


@pytest.mark.parametrize("dim", ["agent", "model", "project"])
def test_hostile_group_names_are_the_text_of_the_tables_and_nothing_else(tampered, dim):
    site, doc = tampered
    page = quality_page(site)
    assert_text_only(page["tree"])
    shown = quality_tables(page["tree"])
    summary = shown[f"Quality by {dim}: summary"]
    split = shown[f"Quality by {dim}: cost by grade"]
    column = {"agent": doc["dicts"]["agent"], "model": doc["dicts"]["model"],
              "project": doc["reserved_dicts"]["project"]}[dim]
    codes = dense_column(doc, "rk_project" if dim == "project" else dim)
    expect = {label_text(column[c]) for c in codes}
    assert {r[0] for r in summary[1:-1]} == expect, dim
    assert {r[0] for r in split[1:]} <= expect
    assert len(summary[0]) == 10 and all(len(r) == 10 for r in summary)
    assert any(len(r[0]) == 3000 for r in summary[1:-1])
    section = quality_section(page["tree"])
    assert len([t for t in tables(section)]) == 7


def test_the_figures_are_unchanged_by_what_the_names_say(tampered, tmp_path):
    site, _ = tampered
    plain = build_site(tmp_path, hostile_docs(), "plain", "--tz", "utc")
    got, want = called(site, "quality"), called(plain, "quality")
    assert got["total"] == want["total"]
    for mine, theirs in zip(got["dims"], want["dims"], strict=True):
        assert [g["figures"] for g in mine["groups"]] == [g["figures"] for g in theirs["groups"]]
        assert [g["grades"] for g in mine["groups"]] == [g["grades"] for g in theirs["groups"]]
    assert [d["id"] for d in got["dims"]] == ["project", "agent", "model"]
    for dim in got["dims"]:
        assert sum(g["records"] for g in dim["groups"]) == got["records"] == len(NASTY)


def test_hostile_header_values_reach_build_details_as_text_only(tampered):
    site, _doc = tampered
    page = quality_page(site)
    assert_text_only(page["tree"])
    section = build_details_section(page["tree"])
    dl = next(n for n in walk(section) if n.get("tag") == "dl")
    cells = [text_of(c) for c in dl["children"]]
    shown = dict(zip(cells[::2], cells[1:][::2], strict=True))
    assert shown["Time Zone"] == NASTY[3] and shown["Engine Version"] == "A" * 3000
    assert shown["Document Schemas Read"] == ", ".join([NASTY[0], NASTY[9], NASTY[6]])
    assert shown["Price Book Label"] == NASTY[11] and shown["Price Book Models"] == NASTY[12]
    counts, inputs = (rows_of(t) for t in tables(section))
    assert dict(counts[1:])["problems"] == NASTY[9]
    assert [r[0] for r in inputs[1:]] == NASTY
    assert [r[1] for r in inputs[1:]] == [NASTY[(i + 1) % len(NASTY)] for i in range(len(NASTY))]


def test_the_page_never_draws_markup_from_a_hostile_document_even_in_its_other_screens(tampered):
    site, _ = tampered
    page = run_page(site)
    assert page["error"] is None
    assert_text_only(page["tree"])


@pytest.mark.parametrize("field", ["grade", "agent", "model", "rk_project", "request"])
def test_a_column_of_the_wrong_type_is_refused_or_shown_as_text_never_executed(tampered, tmp_path, field):
    site, _ = tampered
    copy = tmp_path / "copy"
    copy.mkdir()
    for name in ("index.html", "dashboard.js", "dashboard.css", "data.js"):
        (copy / name).write_bytes((site / name).read_bytes())
    doc = site_mod.read_data_js((copy / "data.js").read_text(encoding="utf-8"))
    set_column(doc, field, ["<img src=x onerror=alert(1)>"] * doc["rows"])
    (copy / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")
    page = run_page(copy)
    assert_text_only(page["tree"])
    if field in ("grade", "agent", "model"):
        assert page["error"] is None, page["error"]
        refusals = [text_of(n) for n in walk(quality_section(page["tree"])) if n.get("class") == "bad"]
        assert len(refusals) == 1 and refusals[0].startswith("This screen cannot be shown: ")
        assert quality_tables(page["tree"]) == {}


def write_lines(path, lines):
    path.write_bytes(b"".join(lines))
    return path


def test_invalid_utf8_in_an_input_file_never_leaves_a_half_built_dashboard(tmp_path):
    good = [json.dumps(d).encode("utf-8") + b"\n" for d in quality_docs()[:3]]
    bad = [b'{"alr_schema": "alr/0.1", "agent_id": "caf\xe9 \xff\xfe \xc3("}\n', b"\xff\xfe\x00\x00\n"]
    path = write_lines(tmp_path / "bytes.jsonl", [good[0], bad[0], good[1], bad[1], good[2]])
    out = tmp_path / "site"
    try:
        code, said = run("dashboard", "--out", out, "--tz", "utc", path)
    except UnicodeDecodeError:                    # the loader refuses the file: nothing is written
        assert not out.exists()
        return
    assert code == 0, said                        # or it counts the lines as problems and the screens stand
    page = quality_page(out)
    assert_text_only(page["tree"])
    doc = site_mod.read_data_js((out / "data.js").read_text(encoding="utf-8"))
    assert doc["health"]["counts"]["problems"] >= 1
    counts = dict(rows_of(tables(build_details_section(page["tree"]))[0])[1:])
    assert counts["problems"] == str(doc["health"]["counts"]["problems"])


@pytest.mark.parametrize("redact", [False, True])
def test_a_record_with_a_lone_surrogate_is_counted_as_a_problem_and_never_reaches_a_screen(tmp_path, redact):
    docs = [rec(request_id="surr-a", agent_id="agent-\ud800-x", model="model-\udfff", tags=["project:p-\ud83d"]),
            rec(request_id="surr-b", agent_id="agent-ok")]
    path = write_jsonl(tmp_path / "surrogate.jsonl", docs)
    out = tmp_path / "site"
    code, said = run("dashboard", "--out", out, "--tz", "utc", *(["--redact"] if redact else []), path)
    assert code == 0, said
    assert (out / "data.js").read_text(encoding="utf-8").isascii()
    page = quality_page(out)
    assert_text_only(page["tree"])
    shown = quality_tables(page["tree"])
    assert shown["Cost against grade, all records"][-1][1] == "1"
    counts = dict(rows_of(tables(build_details_section(page["tree"]))[0])[1:])
    assert int(counts["problems"]) >= 1 and counts["records_read"] == "1"
    assert not any("\ud800" in c or "\udfff" in c for rows in shown.values() for r in rows for c in r)
