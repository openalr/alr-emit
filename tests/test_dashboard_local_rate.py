"""The dashboard shows the local-rate figure beside the estimate, as ``alr summary`` does.

A local rate is a view: it prices only a metered record with no reported cost, from an
entry the user declared paid, and is labelled "local rate". Every list-price figure, and
every figure of an api-equivalent record, is the same with and without a local rates file;
a model the book does not list keeps an unknown cost; nothing is written to a record, the
journal or any other file; and a redacted build carries no local-rate field at all.

Every record and file here is synthetic, under the test's own directory. The page tests
need node and skip without it (CI runs them).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import home_guard
import pytest
from alr_emit import config as cf
from alr_emit.dashboard import build_data
from alr_emit.dashboard.builder import LOCAL_COLUMNS
from alr_emit.record import build_record
from alr_emit.viewer import cli
from dashboard_page_support import heading_text, require_node, run_page, texts, unsafe_nodes, walk
from dashboard_view_support import data_of

ENTRY = {"vendor": "test", "source_url": "https://example.invalid/prices",
         "accessed": "2026-10-01", "verified_by": "maintainer",
         "higher_tier_above_prompt_tokens": None}
BOOK = {"alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
        "entries": [{**ENTRY, "model": "model-a", "input": 1.0, "output": 10.0,
                     "cache_read": 0.1, "cache_write": 2.0},
                    {**ENTRY, "model": "model-b", "input": 2.0, "output": 20.0,
                     "cache_read": None, "cache_write": None}]}
TOKENS = {"input": 1_000_000, "output": 100_000}     # model-a list: 1.00 + 1.00 = 2.00
PAID_RATE = {"model": "model-a", "input": 0.5, "output": 5.0, "cache_read": None,
             "cache_write": None, "paid": True}
AS_OF = datetime(2026, 10, 2, tzinfo=timezone.utc)
SCRIPT = (Path(__file__).resolve().parents[1] / "alr_emit" / "dashboard" / "static"
          / "dashboard.js").read_text(encoding="utf-8")


def _rec(n: int, basis: str | None, model: str = "model-a", **kw) -> dict:
    return build_record(request_id=f"00000000-0000-4000-8000-00000000000{n}",
                        alr_id=f"00000000-0000-4000-8000-0000000001{n:02d}",
                        agent_id="agent-1", outcome="ok", finished_at="2026-10-01T12:00:00Z",
                        emitted_at="2026-10-01T12:00:01Z", cost_usd=kw.pop("cost_usd", None),
                        pricing_source=kw.pop("pricing_source", "unknown"), harness="test-cli",
                        model=model, tokens=TOKENS, cost_basis=basis, session_id=f"s{n}", **kw)


def _write(path: Path, docs) -> Path:
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")
    return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    """(records file, price book file, the local rates path, the user config)."""
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    # The test home guard needs a sink for every process a test starts (the page runs in one);
    # it is the test's own, never read or written here (every command names its file).
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "sink" / "records.jsonl"))
    monkeypatch.chdir(tmp_path)
    records = _write(tmp_path / "records.jsonl", (
        _rec(1, "metered"), _rec(2, "api-equivalent"), _rec(3, None),
        _rec(4, "metered", "model-b"),
        _rec(5, "metered", cost_usd=0.75, pricing_source="harness_reported")))
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    user = tmp_path / "cfg" / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    user.write_text("", encoding="utf-8")
    return records, book, tmp_path / "emit" / "local-rates.json", user


def _local(path: Path, *entries) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"alr_local_rates": 1, "entries": list(entries)}),
                    encoding="utf-8")


def _book(book: Path):
    """The price book exactly as ``alr dashboard`` and ``alr summary`` get it (local rates read)."""
    return cli._book(argparse.Namespace(price_book=str(book)))


def _doc(records: Path, book: Path, **kw) -> dict:
    return build_data([records], price_book=_book(book), tz="utc", as_of=AS_OF, **kw)


def _dense(doc: dict) -> dict:
    cols = dict(doc["columns"])
    for name, spec in doc["sparse"].items():
        column = [spec["default"]] * doc["rows"]
        for at, value in zip(spec["at"], spec["values"], strict=True):
            column[at] = value
        cols[name] = column
    return cols


def _comparable(doc: dict) -> dict:
    """The document with its build time and only the local-rate additions taken out."""
    doc = json.loads(json.dumps(doc))
    doc["header"].pop("generated_at")
    doc["header"]["price_book"].pop("local_rates", None)
    for name in LOCAL_COLUMNS:
        doc["columns"].pop(name, None)
        doc["sparse"].pop(name, None)
    return doc


def _run(*argv) -> str:
    out = io.StringIO()
    assert cli.main([str(a) for a in argv], out=out) == 0
    return out.getvalue()


# ---------------------------------------------------------------- the document

def test_every_list_price_and_api_equivalent_figure_is_identical_with_a_local_file(world):
    records, book, local, _ = world
    before = _doc(records, book)
    _local(local, PAID_RATE, {"vendor": "test", "discount_percent": 50, "paid": True})
    after = _doc(records, book)
    assert not any(name in before["columns"] or name in before["sparse"] for name in LOCAL_COLUMNS)
    assert "local_rates" not in before["header"]["price_book"]
    assert any(name in after["columns"] or name in after["sparse"] for name in LOCAL_COLUMNS)
    # Byte for byte: every column, every count, the estimate and every basis.
    assert json.dumps(_comparable(after), sort_keys=True) == \
        json.dumps(_comparable(before), sort_keys=True)


def test_an_api_equivalent_only_input_is_unchanged_and_carries_no_figure(world, tmp_path):
    _, book, local, _ = world
    only = _write(tmp_path / "api.jsonl", (_rec(2, "api-equivalent"), _rec(3, None)))
    before = _doc(only, book)
    _local(local, PAID_RATE, {"vendor": "test", "discount_percent": 50, "paid": True})
    after = _doc(only, book)
    assert _comparable(after) == _comparable(before)
    assert _dense(after)["local_cost"] == [None, None]


def test_the_local_rate_figure_is_on_metered_rows_only(world):
    records, book, local, _ = world
    _local(local, PAID_RATE)
    doc = _doc(records, book)
    cols = _dense(doc)
    models = [doc["dicts"]["model"][m] for m in cols["model"]]
    bases = ["metered" if cols["bk_metered"][i] else "api" if cols["bk_api_equivalent"][i]
             else "unstated" for i in range(doc["rows"])]
    priced = [(bases[i], models[i]) for i in range(doc["rows"]) if cols["local_cost"][i] is not None]
    # model-a metered with no reported cost: 0.50 + 0.50. The api-equivalent and the
    # unstated rows, model-b (no entry) and the row with a reported cost get none.
    assert priced == [("metered", "model-a")]
    assert [c for c in cols["local_cost"] if c is not None] == [pytest.approx(1.0)]
    assert cols["local_file"] == [0 if c is not None else -1 for c in cols["local_cost"]]
    assert cols["local_lower"] == [0] * doc["rows"]
    # The list-price estimate of that row is unchanged beside it.
    i = cols["local_cost"].index(next(c for c in cols["local_cost"] if c is not None))
    assert cols["est_cost"][i] == pytest.approx(2.0)


def test_the_figures_equal_alr_summary(world):
    records, book, local, _ = world
    _local(local, {"model": "model-a", "discount_percent": 25, "paid": True},
           {"vendor": "test", "discount_percent": 50, "paid": True})
    doc = _doc(records, book)
    cols = _dense(doc)
    summary = json.loads(_run("summary", "--json", "--price-book", book, records))
    want = summary["total"]["local_rate"]
    known = [c for c in cols["local_cost"] if c is not None]
    files = doc["header"]["price_book"]["local_rates"]
    assert sum(known) == pytest.approx(want["cost_usd"])           # 1.50 + 2.00
    assert len(known) == want["records"] == 2
    assert any(cols["local_lower"]) is want["lower_bound"]
    assert sorted({files[f]["pricing_version"] for f in cols["local_file"] if f >= 0}) == \
        want["pricing_versions"]
    assert files == summary["price_book"]["local_rates"]


def test_a_model_the_book_does_not_list_stays_unknown(world, tmp_path):
    _, book, local, _ = world
    path = _write(tmp_path / "own.jsonl", (_rec(6, "api-equivalent", "own-model"),
                                           _rec(7, "metered", "other-model")))
    before = _doc(path, book)
    _local(local, {**PAID_RATE, "model": "own-model"})
    after = _doc(path, book)
    cols = _dense(after)
    # A subscription's figure is valued from the signed book only: unknown, with no rate.
    assert cols["local_cost"] == [None, None]
    assert cols["est_cost"] == [None, None]
    assert cols["unknown"] == [1, 1] and cols["unpriced"] == [1, 1]
    assert after["health"]["counts"]["rows_unpriced"] == 2
    assert _comparable(after) == _comparable(before)


def test_a_redacted_build_carries_nothing_new(world):
    records, book, local, _ = world
    key = b"k" * 32
    before = _doc(records, book, redact=True, redact_key=key)
    _local(local, PAID_RATE)
    after = _doc(records, book, redact=True, redact_key=key)
    for name in LOCAL_COLUMNS:
        assert name not in after["columns"] and name not in after["sparse"]
    assert "local_rates" not in after["header"]["price_book"]
    assert "local-rates" not in json.dumps(after)
    after["header"].pop("generated_at")
    before["header"].pop("generated_at")
    assert after == before


def test_the_file_is_named_by_its_name_alone_and_shown_on_one_line(world, tmp_path):
    records, book, _, user = world
    # A bidi override and a line separator in the file's name (the config refuses a control
    # character in the path itself): both are shown as "?", on one line.
    odd = "my" + chr(0x202E) + "rates" + chr(0x2028) + ".json"
    deep = tmp_path / "home" / "private" / odd
    _local(deep, PAID_RATE)
    spelled = deep.as_posix().replace(chr(0x202E), "\\u202E").replace(chr(0x2028), "\\u2028")
    user.write_text(f'local_rates = "{spelled}"\n', encoding="utf-8")
    sha = cf.file_sha256(deep.read_bytes())
    (entry,) = _doc(records, book)["header"]["price_book"]["local_rates"]
    assert entry == {"path": "my?rates?.json", "sha256": sha, "source": "user",
                     "pricing_version": f"local-rates:{sha} (my?rates?.json)", "entries": 1}
    assert "private" not in json.dumps(entry) and str(tmp_path) not in json.dumps(entry)


def test_a_local_rates_file_that_cannot_be_read_adds_nothing(world):
    records, book, local, _ = world
    before = _doc(records, book)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(b'{"alr_local_rates": 1, "entries": [\xff\xfe]}')
    after = _doc(records, book)
    assert _comparable(after) == _comparable(before)
    assert not any(name in after["columns"] or name in after["sparse"] for name in LOCAL_COLUMNS)


def _files(root: Path, skip: Path) -> dict[str, tuple[bytes, int]]:
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and skip not in path.parents:
            out[str(path)] = (path.read_bytes(), path.stat().st_mtime_ns)
    return out


def test_alr_dashboard_shows_the_rate_and_writes_nothing_else(world, tmp_path):
    records, book, local, _ = world
    _local(local, PAID_RATE)
    site = tmp_path / "site"
    before = _files(tmp_path, site)
    _run("dashboard", "--out", site, "--price-book", book, "--tz", "utc", records)
    # The record file, the local rates file, the config, the journal's files: all as they were.
    assert _files(tmp_path, site) == before
    doc = data_of(site)
    assert [c for c in doc["columns"]["local_cost"] if c is not None] == [pytest.approx(1.0)]
    (entry,) = doc["header"]["price_book"]["local_rates"]
    assert entry["path"] == "local-rates.json" and entry["source"] == "user"
    # No record gains a field: the records file is read, never written.
    assert all("local" not in line for line in records.read_text(encoding="utf-8").splitlines())


def test_a_redacted_alr_dashboard_names_no_local_rate(world, tmp_path):
    records, book, local, _ = world
    _local(local, PAID_RATE)
    site = tmp_path / "site"
    _run("dashboard", "--out", site, "--redact", "--price-book", book, records)
    text = "".join(p.read_text(encoding="utf-8") for p in site.iterdir() if p.suffix == ".js"
                   and p.name == "data.js")
    assert "local_cost" not in text and "local_rates" not in text and "local-rates" not in text


# ---------------------------------------------------------------- the page (source, no node)

def _function(name: str) -> str:
    m = re.search(rf"^  function {name}\([^)]*\) \{{\n(.*?)^  \}}$", SCRIPT, re.MULTILINE | re.DOTALL)
    assert m, name
    return m.group(1)


def test_the_page_labels_the_figure_local_rate_as_summary_does():
    body = _function("localRateText")
    assert '"local rate: "' in body
    words = " ".join(re.findall(r'"((?:[^"\\]|\\.)*)"', body))
    for phrase in ("metered records (money charged) with no reported cost",
                   "local rates you declared you pay", "never ", "added to it or to reported cost."):
        assert phrase in words, phrase
    assert "list price" not in words.lower() and "measured" not in words.lower()
    # Shown in the Cost panel, as a note, only when a record has a figure.
    cost = _function("costPanel")
    assert "localRateText(t, header)" in cost and 'el("p", local, "note")' in cost
    assert "panels.appendChild(costPanel(o, header));" in SCRIPT


def test_the_page_keeps_no_local_rate_in_its_own_state():
    """The figure is drawn from the document at each render: no storage, no address fragment,
    no export carries it. The one thing the page keeps in browser storage is the reader's
    light/dark choice: storage is named only on the two exact lines below, under its one fixed
    key, each at most once; no other storage is used; and the value stored is only ever "light"
    or "dark"."""
    assert theme_storage_faults(SCRIPT) == []


# The two lines that may name browser storage, and the one fixed key they use.
THEME_KEY_LINE = 'var THEME_KEY = "alr-dashboard-theme";'
THEME_STORAGE_LINES = ("var value = window.localStorage.getItem(THEME_KEY);",
                       "window.localStorage.setItem(THEME_KEY, themeChoice);")
# Any other spelling that reaches storage: a storage object or method by name, or a computed
# member of window (window["local" + "Storage"]). Only the two lines above may hold one.
STORAGE_WORDS = re.compile(r"Storage|setItem|getItem|removeItem|\bwindow\s*\[")
# What is stored is themeChoice, and it is only ever null or one of the two words: these are the
# only lines that may assign it, each once, and storedTheme() returns only "light", "dark" or null.
THEME_CHOICE_LINES = ("var themeChoice = null;", 'themeChoice = themeDark() ? "light" : "dark";',
                      "themeChoice = storedTheme();")
CHOICE_ASSIGNED = re.compile(r"\bthemeChoice\s*(?:[-+*/%&|^]|&&|\|\||\?\?|<<|>>>?|\*\*)?=(?!=)|"
                             r"\bthemeChoice\s*(?:\+\+|--)|(?:\+\+|--)\s*themeChoice\b")
STORED_THEME = ("    try {\n"
                "      var value = window.localStorage.getItem(THEME_KEY);\n"
                '      return value === "light" || value === "dark" ? value : null;\n'
                "    } catch (problem) {\n"
                "      return null;\n"
                "    }\n")


def theme_storage_faults(script):
    """Every way ``script`` uses browser storage other than the theme choice's two lines, and any
    way the value stored could be other than "light" or "dark"."""
    faults = [name for name in ("sessionStorage", "indexedDB", "document.cookie") if name in script]
    stored = [line.strip() for line in script.splitlines() if "localStorage" in line]
    faults += [f"storage line {line!r}" for line in stored if line not in THEME_STORAGE_LINES]
    faults += [f"storage line twice {line!r}" for line in set(stored) if stored.count(line) > 1]
    spelled = [line.strip() for line in script.splitlines() if STORAGE_WORDS.search(line)]
    faults += [f"storage spelled {line!r}" for line in spelled if line not in THEME_STORAGE_LINES]
    assigned = [line.strip() for line in script.splitlines() if CHOICE_ASSIGNED.search(line)]
    faults += [f"choice line {line!r}" for line in assigned if line not in THEME_CHOICE_LINES]
    faults += [f"choice line twice {line!r}" for line in set(assigned) if assigned.count(line) > 1]
    reader = re.findall(r"^  function storedTheme\(\) \{\n(.*?)^  \}$", script, re.MULTILINE | re.DOTALL)
    if reader != [STORED_THEME]:
        faults.append("storedTheme() does not return only light, dark or null")
    keys = [line.strip() for line in script.splitlines() if re.search(r"\bTHEME_KEY\s*=(?!=)", line)]
    faults += [f"key line {line!r}" for line in keys if line != THEME_KEY_LINE]
    if len(keys) > 1:
        faults.append("the key is set twice")
    return faults


@pytest.mark.parametrize("planted", [
    "window.localStorage.setItem(THEME_KEY, localRate);", "localStorage.setItem(THEME_KEY, themeChoice);",
    'window.localStorage.setItem("alr-local-rate", themeChoice);', "window.sessionStorage.setItem(THEME_KEY, x);",
    'var THEME_KEY = "alr-local-rate";', "THEME_KEY = rate;", "window.localStorage.clear();",
    "indexedDB.open(THEME_KEY);", "document.cookie = THEME_KEY;",
    # the value stored, and other spellings of the store
    "themeChoice = localRate;", "  themeChoice = localRate;", "themeChoice += localRate;", "themeChoice ||= rate;",
    "themeChoice++;", 'themeChoice = "sepia";', 'themeChoice = themeDark() ? "light" : "dark";',
    "themeChoice = storedTheme();", "if (x) { themeChoice = rate; }",
    'window["local" + "Storage"].setItem(THEME_KEY, themeChoice);', 'window["localStorage"].clear();',
    "var w = window; w[name].setItem(THEME_KEY, themeChoice);",
    "Storage.prototype.setItem.call(store, THEME_KEY, themeChoice);",
    "Storage.prototype.getItem.call(store, THEME_KEY);", "store.removeItem(THEME_KEY);",
])
def test_any_other_storage_use_is_refused(planted):
    assert theme_storage_faults(SCRIPT + "\n" + planted + "\n") != [], planted


@pytest.mark.parametrize("changed", [
    ('      return value === "light" || value === "dark" ? value : null;\n', "      return value;\n"),
    ('value === "dark" ? value : null;', 'value === "dark" ? value : localRate;'),
    ("      return null;\n    }\n", "      return rate;\n    }\n"),
], ids=["returns-any-stored-value", "returns-a-variable", "returns-a-variable-on-failure"])
def test_a_stored_value_reader_that_returns_anything_else_is_refused(changed):
    old, new = changed
    start = SCRIPT.index("  function storedTheme() {")
    assert SCRIPT.count(old, start, start + 400) == 1
    mutated = SCRIPT[:start] + SCRIPT[start:].replace(old, new, 1)
    assert theme_storage_faults(mutated) != []


def test_the_theme_lines_alone_pass():
    reader = "  function storedTheme() {\n" + STORED_THEME + "  }"
    alone = [THEME_KEY_LINE, *THEME_CHOICE_LINES, reader, THEME_STORAGE_LINES[1]]
    assert theme_storage_faults("\n".join(alone)) == []
    doubled = "\n".join([*alone, THEME_STORAGE_LINES[1]])
    assert theme_storage_faults(doubled) != []
    for line in SCRIPT.splitlines():
        if "location.hash" in line or "history." in line or "csv" in line.lower():
            assert "local" not in line.lower().replace("toLocale", ""), line


# ---------------------------------------------------------------- the page (node; CI)

def test_the_page_tests_environment_may_start_a_process(world):
    """The page runs in a process; the test home guard lets one start only with HOME,
    ALR_EMIT_HOME and ALR_EMIT_SINK set, none in the real home. Checked without node."""
    assert home_guard.environment_problems(dict(os.environ), require=True) == []


def _cost_notes(page) -> list[str]:
    for node in walk(page["tree"]):
        if (node.get("tag") == "section" and node["class"] == "panel"
                and heading_text(node["children"][0]) == "Cost"):
            return [t for t in texts(node) if t.startswith("local rate")]
    raise AssertionError("no Cost panel")


def test_the_page_shows_the_local_rate_beside_the_estimate(world, tmp_path):
    require_node()
    records, book, local, _ = world
    _local(local, PAID_RATE)
    site = tmp_path / "site"
    _run("dashboard", "--out", site, "--price-book", book, "--tz", "utc", records)
    page = run_page(site)
    assert page["error"] is None and unsafe_nodes(page["tree"]) == []
    sha = cf.file_sha256(local.read_bytes())
    (note,) = _cost_notes(page)
    assert note.startswith("local rate: ")
    assert (" for 1 metered records (money charged) with no reported cost, at the local rates "
            f"you declared you pay (local-rates:{sha} (local-rates.json)); shown beside the "
            "estimate, never added to it or to reported cost.") in note
    assert page["overview"]["totals"]["local_rate"]["money"]["nano"] == "1000000000"
    # The estimate beside it is the list price, unchanged.
    assert page["overview"]["totals"]["estimate"]["money"]["nano"] == "10000000000"


@pytest.mark.parametrize("which", ["no file", "api-equivalent only", "redacted"])
def test_the_page_shows_no_local_rate_where_there_is_none(world, tmp_path, which):
    require_node()
    records, book, local, _ = world
    extra = []
    if which != "no file":
        _local(local, PAID_RATE)
    if which == "api-equivalent only":
        records = _write(tmp_path / "api.jsonl", (_rec(2, "api-equivalent"),))
    if which == "redacted":
        extra = ["--redact"]
    site = tmp_path / "site"
    _run("dashboard", "--out", site, "--price-book", book, *extra, records)
    page = run_page(site)
    assert page["error"] is None
    assert _cost_notes(page) == []
    assert page["overview"]["totals"].get("local_rate", {"records": 0})["records"] == 0
    if which != "api-equivalent only":
        assert "local_rate" not in page["overview"]["totals"]
