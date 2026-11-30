"""Conformance as a suite: the page's figures equal ``alr summary --json``, set by set.

For every input set (``dashboard_sets.build_sets``) and every configuration (each ``--tz``,
with and without a price book, with and without ``--include-synthetic``) the figures the
page reads from ``data.js`` equal the engine's summary: per dimension (day, model, harness,
agent, tag, and the reserved keys project, task, client, cost_center) and per basis
(metered, api-equivalent, unstated), counts included. The decode here is the page's own
(``site.read_data_js`` then the sparse expansion of ``dashboard.js``); when node is present
the page itself is run too and its totals are compared. A failure names the set, the
dimension, the key and, for a reported figure, the basis.
"""

from __future__ import annotations

import itertools
import json
from datetime import datetime

import pytest
from dashboard_conformance import assert_doc_conforms, view
from dashboard_page_support import pinned_local_zone, require_node, run
from dashboard_sets import BOOK, build_sets, cost_shares_docs, record, write_jsonl
from test_dashboard_page_conformance import assert_page_equals_summary

from alr_emit.dashboard import build_data
from alr_emit.dashboard import site as site_mod
from alr_emit.dashboard.builder import BASIS_COLUMNS

SETS = build_sets()
CONFIGS = [(tz, book, synth) for tz, book, synth in itertools.product(
    ("local", "utc"), (False, True), (False, True))]

MATRIX = [pytest.param(name, build, tz, book, synth,
                       id=f"{name}|tz={tz}|book={'yes' if book else 'no'}|synthetic={'yes' if synth else 'no'}")
          for (name, build), (tz, book, synth) in itertools.product(SETS, CONFIGS)]


@pytest.fixture(autouse=True)
def _local_zone_pinned():
    """``--tz local`` is the pinned zone here, so it differs from ``--tz utc`` on every host."""
    with pinned_local_zone():
        yield


def label(name, tz, book, synth):
    return f"set={name} tz={tz} book={'yes' if book else 'no'} synthetic={'yes' if synth else 'no'}"


def prepare(tmp_path, build, book):
    paths = build(tmp_path)
    book_file = None
    if book:
        book_file = tmp_path / "book.json"
        book_file.write_text(json.dumps(BOOK), encoding="utf-8")
    return paths, book_file


def page_view(paths, tz, synth, book_file):
    """The document exactly as the page receives it: through data.js, then expanded."""
    built = build_data(paths, price_book=book_file, tz=tz, include_synthetic=synth)
    return view(site_mod.read_data_js(site_mod.data_js(built)))


def test_the_matrix_is_what_the_suite_says_it_is():
    names = [n for n, _ in SETS]
    assert len(names) == len(set(names))
    assert len(MATRIX) == len(SETS) * 8
    dims = ("fixture:", "fixtures:all-together", "random:", "synthetic-corpus", "turn-shares",
            "partial-unknown-synthetic-mix")
    for prefix in dims:
        assert any(n.startswith(prefix) for n in names), prefix


@pytest.mark.parametrize(("name", "build", "tz", "book", "synth"), MATRIX)
def test_the_pages_figures_equal_alr_summary(name, build, tz, book, synth, tmp_path):
    paths, book_file = prepare(tmp_path, build, book)
    where = label(name, tz, book, synth)
    doc = page_view(paths, tz, synth, book_file)
    try:
        groups = assert_doc_conforms(doc, paths, where, tz, synth, book_file)
    except AssertionError as exc:
        raise AssertionError(f"{where}: {exc}") from exc
    assert groups > 0 or doc["rows"] == 0, where


EV_AS_OF = "2026-10-26T00:00:00Z"   # inside the spec examples' plans, so their figures are live


@pytest.mark.parametrize(("name", "build"), SETS, ids=[n for n, _ in SETS])
def test_every_ev_figure_equals_alr_ev_json(name, build, tmp_path):
    """The earned-value data the page reads (``ev`` in data.js) is ``alr ev --json`` for the
    same files and the same instant, with and without ``--include-synthetic`` and redaction
    aside (``test_dashboard_ev`` holds the redacted figures to the plain ones)."""
    paths = build(tmp_path)
    as_of = datetime.fromisoformat(EV_AS_OF.replace("Z", "+00:00"))
    code, said = run("ev", "--json", "--as-of", EV_AS_OF, *paths)
    assert code == 0, f"set={name}: {said}"
    for synth in (False, True):
        built = build_data(paths, tz="utc", include_synthetic=synth, as_of=as_of)
        seen = site_mod.read_data_js(site_mod.data_js(built))["ev"]
        assert seen == json.loads(said), f"set={name} synthetic={synth}: ev differs"


@pytest.mark.parametrize("config", CONFIGS, ids=lambda c: f"tz={c[0]}|book={c[1]}|synthetic={c[2]}")
def test_the_running_page_shows_the_engines_totals(config, tmp_path_factory):
    """With node present: the page's own code, run on its own data.js, gives the summary's totals."""
    require_node()
    tz, book, synth = config
    for name, build in SETS:
        tmp = tmp_path_factory.mktemp("page")
        paths, book_file = prepare(tmp, build, book)
        flags = ["--tz", tz] + (["--include-synthetic"] if synth else [])
        try:
            assert_page_equals_summary(paths, tmp, *flags, book=book_file)
        except AssertionError as exc:
            raise AssertionError(f"{label(name, tz, book, synth)}: page totals: {exc}") from exc


def test_a_wrong_figure_is_named_by_set_dimension_key_and_basis(tmp_path):
    path = write_jsonl(tmp_path / "r.jsonl", [
        record(request_id="r1", cost_usd=1.0, cost_basis="metered", model="model-a")])
    doc = page_view([path], "utc", False, None)
    doc["columns"]["cost_metered"] = [9.0]
    with pytest.raises(AssertionError) as caught:
        assert_doc_conforms(doc, [path], "set=demo", "utc")
    text = str(caught.value)
    assert "set=demo" in text and "day" in text and "metered" in text


def test_a_share_planted_in_its_childs_cost_column_fails_the_main_suite(tmp_path):
    """A share written into its child's cost column too (a cost with no booking, the share columns
    left as built): the reader reads the cost columns of a row with a share even where the row
    books nothing of that basis, so the main suite fails, not only the share tests."""
    paths = [write_jsonl(tmp_path / "cs.jsonl", cost_shares_docs())]
    doc = page_view(paths, "utc", False, None)
    assert assert_doc_conforms(doc, paths, "as built", "utc") > 0
    c = doc["columns"]
    planted = 0
    for i in range(doc["rows"]):
        for _, name in BASIS_COLUMNS:
            if c["sh_add_" + name][i] is not None and not c["bk_" + name][i]:
                c["cost_" + name][i] = c["sh_add_" + name][i] / 1e9
                planted += 1
    assert planted >= 5
    with pytest.raises(AssertionError) as caught:
        assert_doc_conforms(doc, paths, "planted", "utc")
    assert "no booking" in str(caught.value)
