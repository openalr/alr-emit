"""Build Details: every value is the data document's own, so a screenshot of it can be cited.

Build Details holds what the About screen used to say: the build's versions, time zone and
schemas, the price book in use, the document's record counts and each input with its sha256.
"""

from __future__ import annotations

import hashlib

import pytest
from dashboard_page_support import (
    build_site,
    heading_text,
    rec,
    require_node,
    rows_of,
    run,
    run_page,
    synthetic_held,
    tables,
    text_of,
    unsafe_nodes,
    walk,
    write_jsonl,
    zoned,
)
from dashboard_quality_support import (
    at,
    build_details_section,
    called,
    quality_docs,
    quality_page,
)

from alr_emit.dashboard import DATA_VERSION
from alr_emit.dashboard import site as site_mod
from alr_emit.viewer import pricesig

# The rule's own words; "never added" is said once, in Cost's kinds, so the rule does not repeat it.
RULE_WORDS = ("three kinds of cost apart", "not money paid", "Every total names its kind.")
NAMES = ["Data Version", "Engine Version", "Document Schemas Read", "Time Zone", "Redacted Build",
         "Synthetic Records", "Price Book Label", "Price Book Version", "Price Book Format", "Price Book As Of",
         "Price Book Published At", "Price Book Origin", "Price Book Models", "Price Book SHA-256",
         "Price Book Signing Key"]
COUNTS = ["records_read", "records_current", "records_superseded", "synthetic_left_out", "rows", "grades",
          "cost_corrections", "tag_events", "problems"]
BUILT_IN_ID = pricesig.key_id(pricesig.PRODUCTION_KEY)


def names_for(doc):
    """The facts shown: synthetic records are named only when the files hold some."""
    return NAMES if synthetic_held(doc) else [n for n in NAMES if n != "Synthetic Records"]


def counts_for(doc):
    return COUNTS if synthetic_held(doc) else [n for n in COUNTS if n != "synthetic_left_out"]


@pytest.fixture(autouse=True)
def _node_or_skip_or_fail_in_ci():
    require_node()


def doc_of(site):
    return site_mod.read_data_js((site / "data.js").read_text(encoding="utf-8"))


def save(site, doc):
    (site / "data.js").write_text(site_mod.data_js(doc), encoding="utf-8")


def facts(tree):
    dl = next(n for n in walk(build_details_section(tree)) if n.get("tag") == "dl")
    cells = [text_of(c) for c in dl["children"]]
    return dict(zip(cells[::2], cells[1:][::2], strict=True))


def details_tables(tree):
    return [rows_of(t) for t in tables(build_details_section(tree))]


@pytest.fixture
def two_files(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("details")
    one = write_jsonl(tmp / "one.jsonl", quality_docs()[:5])
    two = write_jsonl(tmp / "two.jsonl", [rec(request_id="z", **at("10-09")), *quality_docs()[9:11]])
    out = tmp / "site"
    code, said = run("dashboard", "--out", out, "--tz", "utc", "--include-synthetic", one, two)
    assert code == 0, said
    return out, [one, two]


def test_every_fact_is_the_documents_header_as_it_is(two_files):
    site, _ = two_files
    doc, page = doc_of(site), quality_page(site)
    h, book = doc["header"], doc["header"]["price_book"]
    want = {
        "Data Version": doc["data_version"], "Engine Version": h["engine_version"],
        "Document Schemas Read": ", ".join(h["schemas"]), "Time Zone": "utc", "Redacted Build": "no",
        "Synthetic Records": "included", "Price Book Label": book["label"], "Price Book Version": book["version"],
        "Price Book Format": book["format"], "Price Book As Of": book["as_of"],
        "Price Book Published At": zoned(book["published_at"]), "Price Book Origin": book["origin"],
        "Price Book Models": str(book["models"]), "Price Book SHA-256": book["sha256"],
        "Price Book Signing Key": f"{BUILT_IN_ID}, the built-in key",
    }
    assert facts(page["tree"]) == {k: v for k, v in want.items() if k in names_for(doc)}
    assert list(facts(page["tree"])) == names_for(doc)


def test_the_record_counts_are_the_documents_counts_not_a_recount(two_files):
    site, _ = two_files
    doc = doc_of(site)
    counts = details_tables(quality_page(site)["tree"])[0]
    assert counts[0] == ["Count", "Value"]
    assert counts[1:] == [[name, f"{doc['health']['counts'][name]:,}"] for name in counts_for(doc)]
    # change the document's counts and the box follows them: it recomputes nothing
    for name in COUNTS:
        doc["health"]["counts"][name] = 700000 + COUNTS.index(name)
    save(site, doc)
    shown = details_tables(quality_page(site)["tree"])[0]
    assert shown[1:] == [[name, f"{700000 + i:,}"] for i, name in enumerate(COUNTS)]   # now some are left out


def test_synthetic_records_are_not_named_when_the_files_hold_none(tmp_path):
    out = tmp_path / "site"
    code, said = run("dashboard", "--out", out, "--tz", "utc",
                     write_jsonl(tmp_path / "plain.jsonl", [rec(**at("10-01")), rec(**at("10-02"))]))
    assert code == 0, said
    assert not synthetic_held(doc_of(out))
    tree = quality_page(out)["tree"]
    assert "Synthetic Records" not in facts(tree)
    assert "synthetic_left_out" not in [r[0] for r in details_tables(tree)[0]]


def test_each_input_shows_its_path_sha256_and_size_and_the_hash_is_the_files(two_files):
    site, files = two_files
    shown = details_tables(quality_page(site)["tree"])[1]
    assert shown[0] == ["Path", "SHA-256", "Bytes"]
    assert [r[0] for r in shown[1:]] == [str(f) for f in files]
    for row, path in zip(shown[1:], files, strict=True):
        data = path.read_bytes()
        assert row[1:] == [hashlib.sha256(data).hexdigest(), f"{len(data):,}"]


def test_an_input_that_could_not_be_read_says_so_rather_than_showing_a_hash(tmp_path):
    good = write_jsonl(tmp_path / "good.jsonl", quality_docs()[:3])
    gone = tmp_path / "gone.jsonl"
    out = tmp_path / "site"
    code, said = run("dashboard", "--out", out, good, gone)
    assert code == 0, said
    rows = details_tables(quality_page(out)["tree"])[1]
    assert rows[2] == [str(gone), "not read", "not read"]
    assert rows[1][1] != "not read"


def _rule_paragraphs(tree):
    """The two-bases rule's paragraphs: each one an item of a notes list (under Cost's table)."""
    found = []
    for ul in walk(tree):
        if ul.get("tag") == "ul" and ul.get("class") == "notes":
            found += [text_of(p) for li in ul["children"] for p in li["children"] if RULE_WORDS[0] in text_of(p)]
    assert len(found) == len([n for n in walk(tree) if n.get("tag") == "p" and RULE_WORDS[0] in text_of(n)])
    return found


def test_the_two_bases_rule_is_one_fixed_paragraph(two_files, tmp_path):
    site, _ = two_files
    tree = quality_page(site)["tree"]
    # Build Details holds no paragraph: the rule belongs to no table of its own and is under Cost's
    assert [n for n in walk(build_details_section(tree)) if n.get("tag") == "p"] == []
    paragraphs = _rule_paragraphs(tree)
    assert len(paragraphs) == 1
    for words in RULE_WORDS:
        assert words in paragraphs[0]
    assert "never" not in paragraphs[0]
    # nothing in the data changes it
    doc = doc_of(site)
    doc["header"]["tz"] = "x"
    doc["header"]["price_book"]["label"] = "y"
    doc["health"]["counts"]["problems"] = 9
    save(site, doc)
    assert _rule_paragraphs(quality_page(site)["tree"]) == paragraphs


def test_a_header_data_version_that_differs_from_the_documents_is_named(two_files):
    site, _ = two_files
    doc = doc_of(site)
    doc["header"]["data_version"] = "1"
    save(site, doc)
    assert facts(quality_page(site)["tree"])["Data Version"] == f"{DATA_VERSION} (the header states 1)"


@pytest.mark.parametrize(("path", "value", "shown"), [
    (("engine_version",), {"a": 1}, "not a plain value"),
    (("engine_version",), [1, 2], "not a plain value"),
    (("engine_version",), None, "not stated"),
    (("tz",), 5, "5"),
    (("schemas",), "alr/0.1", "not stated"),
    (("schemas",), [], "none"),
    (("schemas",), ["a", {"b": 1}, None], "a, not a plain value, not stated"),
    (("include_synthetic",), "yes", "not stated"),
    (("redact",), 1, "not stated"),
    (("price_book",), "text", "not stated"),
    (("price_book",), None, "not stated"),
])
def test_a_value_that_is_not_a_plain_one_is_said_to_be_so_and_never_drawn(two_files, path, value, shown):
    site, _ = two_files
    doc = doc_of(site)
    doc["header"][path[0]] = value
    save(site, doc)
    page = quality_page(site)
    got = facts(page["tree"])
    if path[0] == "include_synthetic" and not synthetic_held(doc):
        assert "Synthetic Records" not in got and unsafe_nodes(page["tree"]) == []
        return
    key = {"engine_version": "Engine Version", "tz": "Time Zone", "schemas": "Document Schemas Read",
           "include_synthetic": "Synthetic Records", "redact": "Redacted Build",
           "price_book": "Price Book Version"}[path[0]]
    assert got[key] == shown
    assert unsafe_nodes(page["tree"]) == []


def test_missing_header_inputs_and_counts_are_said_to_be_missing(two_files):
    site, _ = two_files
    doc = doc_of(site)
    del doc["header"]["inputs"]
    doc["health"]["counts"] = {"records_read": 3}
    save(site, doc)
    page = quality_page(site)
    assert "The document does not list its inputs." in [text_of(n) for n in walk(build_details_section(page["tree"]))]
    counts = details_tables(page["tree"])[0]
    assert counts[1] == ["records_read", "3"] and all(r[1] == "not stated" for r in counts[2:])
    doc = doc_of(site)
    doc["header"]["inputs"] = ["text", 5, {"path": "p", "sha256": 4, "bytes": []}]
    save(site, doc)
    rows = details_tables(quality_page(site)["tree"])[1]
    assert rows[1:] == [["not stated", "not stated", "not stated"], ["not stated", "not stated", "not stated"],
                        ["p", "4", "not a plain value"]]


def test_a_redacted_build_says_so_and_names_no_input(tmp_path):
    files = [write_jsonl(tmp_path / "private-name.jsonl", quality_docs()[:3])]
    out = tmp_path / "site"
    code, said = run("dashboard", "--out", out, "--redact", *files)
    assert code == 0, said
    page = quality_page(out)
    assert facts(page["tree"])["Redacted Build"] == "yes"
    assert "private-name" not in " ".join(text_of(n) for n in walk(build_details_section(page["tree"])))


def test_the_tables_are_keyboard_regions_and_the_bytes_are_right_aligned(two_files):
    site, _ = two_files
    section = build_details_section(quality_page(site)["tree"])
    regions = [n for n in walk(section) if n.get("tag") == "div" and n["attrs"]]
    assert [r["attrs"] for r in regions] == [
        {"tabindex": "0", "role": "region", "aria-label": "Build Details: record counts"},
        {"tabindex": "0", "role": "region", "aria-label": "Build Details: inputs"}]
    inputs = tables(regions[1])[0]
    for row in inputs["children"]:
        assert [c["class"] for c in row["children"]] == ["", "", "num"]
    for row in tables(regions[0])[0]["children"]:
        assert [c["class"] for c in row["children"]] == ["", "num"]


def test_there_is_no_about_screen_and_build_details_follows_the_header(tmp_path):
    site = build_site(tmp_path, quality_docs(), "site", "--tz", "utc")
    page = run_page(site)
    assert page["error"] is None, page["error"]
    names = [heading_text(n["children"][0]) for n in walk(page["tree"]) if n.get("tag") == "section" and n["children"]]
    assert names[-1] == "Quality" and "About these numbers" not in names
    assert "About these numbers" not in text_of(page["tree"])
    # directly below the header and the contents (the nav and its heading): before every section
    order = [n["tag"] for n in walk(page["tree"]) if n.get("tag") in ("h1", "h2", "section", "details")]
    assert order[:3] == ["h1", "h2", "details"], order[:4]
    build_details_section(page["tree"])
    assert called(site, "buildDetails")["facts"][0] == ["Data Version", DATA_VERSION]
