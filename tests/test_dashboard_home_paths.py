"""``alr dashboard --out``: no file the page writes names the user's home directory.

A file under the home is written ``~`` and the rest (``builder.home_relative``), in each
input's ``path``, the price book's ``origin`` and each problem's source and wording; a
path outside the home is written as it is. ``--redact`` is untouched: its paths are
tokens, and its files are the bytes they were before this rule.

The home directories here are built from parts, so the source holds no home path.
"""

from __future__ import annotations

import json
import os
import re

import pytest
from dashboard_page_support import rec, run, write_jsonl

from alr_emit.dashboard import build_data, site
from alr_emit.dashboard import builder as builder_mod
from alr_emit.dashboard.builder import home_relative, home_relative_document

BS = chr(92)                                   # one backslash
POSIX_HOME = "/".join(["", "ho" + "me", "ada"])
WIN_HOME = BS.join(["C:", "Us" + "ers", "ada"])
KEY = b"a key held by the test, long enough to be a key"
STAMP = "2026-10-20T00:00:00+00:00"

# The shapes tools/leak_scan.py reads as a home directory (fs.home-posix, fs.home-windows),
# here in any case, as Windows reads a path.
HOME_SHAPES = [re.compile(r"(?<![\w.])/(?:home|Users)/[\w.-]+"),
               re.compile(r"\b[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[\w.-]+", re.IGNORECASE)]


def is_home_shaped(text):
    return any(p.search(text) for p in HOME_SHAPES)


def names_home(document, home):
    """True if the dumped document holds ``home`` as written or as JSON writes it (a
    backslash doubled), so a Windows home cannot hide in the dump."""
    dumped = json.dumps(document)
    return home in dumped or json.dumps(home)[1:-1] in dumped


# ------------------------------------------------------------------ the pure rule

@pytest.mark.parametrize("given, shown", [
    (POSIX_HOME + "/.alr-emit/records.jsonl", "~/.alr-emit/records.jsonl"),
    (POSIX_HOME, "~"),
    (POSIX_HOME + "/r.jsonl:3", "~/r.jsonl:3"),
    ("cannot read " + POSIX_HOME + "/r.jsonl: Permission denied",
     "cannot read ~/r.jsonl: Permission denied"),
    (POSIX_HOME + "//x/r.jsonl", "~//x/r.jsonl"),
    ("/srv/alr/records.jsonl", "/srv/alr/records.jsonl"),         # outside the home: as it is
    (POSIX_HOME + "x/r.jsonl", POSIX_HOME + "x/r.jsonl"),         # another directory
    (POSIX_HOME + ".bak/r.jsonl", POSIX_HOME + ".bak/r.jsonl"),
    ("/data" + POSIX_HOME + "/r.jsonl", "/data" + POSIX_HOME + "/r.jsonl"),
    ("records.jsonl", "records.jsonl"),                           # relative: as it is
])
def test_a_posix_path_under_the_home_is_written_from_tilde(given, shown):
    assert home_relative(given, POSIX_HOME, windows=False) == shown
    assert home_relative(given, POSIX_HOME + "/", windows=False) == shown


@pytest.mark.parametrize("given, shown", [
    (BS.join([WIN_HOME, "AppData", "alr", "r.jsonl"]), BS.join(["~", "AppData", "alr", "r.jsonl"])),
    (WIN_HOME.lower() + BS + "r.jsonl", "~" + BS + "r.jsonl"),          # the drive in any case
    (WIN_HOME.upper() + BS + "r.jsonl", "~" + BS + "r.jsonl"),
    (WIN_HOME.replace(BS, "/") + "/r.jsonl", "~/r.jsonl"),              # either separator
    (WIN_HOME + BS + "r.jsonl:7", "~" + BS + "r.jsonl:7"),
    (BS.join(["D:", "data", "r.jsonl"]), BS.join(["D:", "data", "r.jsonl"])),   # outside
    (WIN_HOME + "x" + BS + "r.jsonl", WIN_HOME + "x" + BS + "r.jsonl"),
])
def test_a_windows_shaped_path_under_the_home_is_written_from_tilde(given, shown):
    assert home_relative(given, WIN_HOME, windows=True) == shown
    if shown.startswith("~"):
        assert is_home_shaped(given) and not is_home_shaped(shown), (given, shown)


def test_a_unc_home_is_matched_from_its_two_leading_separators():
    home = BS * 2 + BS.join(["server", "share", "ada"])
    assert home_relative(home + BS + "r.jsonl", home, windows=True) == "~" + BS + "r.jsonl"


@pytest.mark.parametrize("home, windows", [
    ("", False), ("/", False), ("relative/home", False),
    ("", True), ("C:" + BS, True), ("C:", True), ("ada" + BS + "x", True),
])
def test_an_empty_relative_or_root_home_changes_nothing(home, windows):
    for text in ("/srv/r.jsonl", "C:" + BS + "r.jsonl", "r.jsonl", POSIX_HOME + "/r.jsonl"):
        assert home_relative(text, home, windows=windows) == text


# ------------------------------------------------------------------ the document

def plain_doc(tmp_path, home):
    good = write_jsonl(home / "records.jsonl", [rec(cost_usd=0.5, cost_basis="metered")])
    missing = home / "gone.jsonl"
    return build_data([good, missing], tz="utc"), good, missing


def test_the_document_names_its_files_from_tilde_and_changes_nothing_else(tmp_path):
    native = tmp_path / "people" / "ada"
    native.mkdir(parents=True)
    doc, _, _ = plain_doc(tmp_path, native)
    doc["header"]["price_book"] = {**doc["header"]["price_book"],
                                   "origin": str(native / "prices.json")}
    # The document is data: write its paths under a POSIX-shaped home the filesystem never
    # sees, so the POSIX rule is judged the same way on every OS.
    home = POSIX_HOME

    def moved(text):
        return text.replace(str(native), home).replace(BS, "/")

    doc["header"]["inputs"] = [{**x, "path": moved(x["path"])} for x in doc["header"]["inputs"]]
    doc["header"]["price_book"]["origin"] = moved(doc["header"]["price_book"]["origin"])
    doc["health"]["problems"] = [{**p, "source": moved(p["source"]), "reason": moved(p["reason"])}
                                 for p in doc["health"]["problems"]]
    before = json.dumps(doc, sort_keys=True)
    shown = home_relative_document(doc, [home], windows=False)
    assert json.dumps(doc, sort_keys=True) == before                 # not changed in place
    assert [x["path"] for x in shown["header"]["inputs"]] == ["~/records.jsonl", "~/gone.jsonl"]
    assert shown["header"]["price_book"]["origin"] == "~/prices.json"
    problems = shown["health"]["problems"]
    assert problems and all(p["source"].startswith("~/") for p in problems), problems
    assert home not in json.dumps(shown)
    # every other member is the plain document's own
    for key in set(doc) - {"header", "health"}:
        assert shown[key] == doc[key], key
    assert {k: v for k, v in shown["header"].items() if k not in ("inputs", "price_book")} == \
        {k: v for k, v in doc["header"].items() if k not in ("inputs", "price_book")}
    assert {k: v for k, v in shown["health"].items() if k != "problems"} == \
        {k: v for k, v in doc["health"].items() if k != "problems"}
    assert home_relative_document(doc, [], windows=False) == doc


@pytest.mark.skipif(os.name != "nt", reason="the native home is a Windows path only on Windows")
def test_the_native_home_is_absent_from_the_shown_document_on_windows(tmp_path):
    home = tmp_path / "people" / "ada"
    home.mkdir(parents=True)
    doc, _, _ = plain_doc(tmp_path, home)
    shown = home_relative_document(doc, [str(home)])             # windows left at its default
    assert not names_home(shown, str(home))
    assert [x["path"] for x in shown["header"]["inputs"]] == [
        "~" + BS + "records.jsonl", "~" + BS + "gone.jsonl"]
    problems = shown["health"]["problems"]
    assert problems and all(p["source"].startswith("~" + BS) for p in problems), problems


def test_the_document_rule_reads_windows_shaped_paths(tmp_path):
    doc = build_data([write_jsonl(tmp_path / "r.jsonl", [rec()])], tz="utc")
    given = BS.join([WIN_HOME, "AppData", "r.jsonl"])
    doc["header"]["inputs"] = [{"path": given, "sha256": None, "bytes": None}]
    doc["health"]["problems"] = [{"source": given + ":2", "reason": "cannot read " + given}]
    shown = home_relative_document(doc, [WIN_HOME], windows=True)
    text = json.dumps(shown)
    assert not is_home_shaped(json.loads(text)["header"]["inputs"][0]["path"])
    assert WIN_HOME not in text and WIN_HOME.replace(BS, BS * 2) not in text
    assert shown["header"]["inputs"][0]["path"] == BS.join(["~", "AppData", "r.jsonl"])


# ------------------------------------------------------------------ alr dashboard --out

@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "people" / "ada"
    path.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.setattr(builder_mod, "generated_at", lambda: STAMP)
    return path


def written(out):
    return {name: (out / name).read_bytes() for name in site.SITE_FILES}


def test_no_written_file_names_the_home_directory(tmp_path, home):
    (home / ".alr-emit").mkdir()
    good = write_jsonl(home / ".alr-emit" / "records.jsonl", [rec(cost_usd=0.5, cost_basis="metered")])
    missing = home / "gone.jsonl"
    out = tmp_path / "site"
    code, _ = run("dashboard", "--out", out, good, missing, "--tz", "utc")
    assert code == 0
    files = written(out)
    for name, data in files.items():
        text = data.decode("utf-8")
        for name_of_home in {str(home), os.path.realpath(home)}:
            assert name_of_home not in text, name
            assert json.dumps(name_of_home)[1:-1] not in text, name
    doc = site.read_data_js(files["data.js"].decode("utf-8"))
    assert [x["path"] for x in doc["header"]["inputs"]] == [
        "~" + os.sep + os.path.join(".alr-emit", "records.jsonl"), "~" + os.sep + "gone.jsonl"]
    assert doc["health"]["problems"] and all(
        p["source"].startswith("~") for p in doc["health"]["problems"])


def test_a_file_outside_the_home_is_written_as_it_is(tmp_path, home):
    outside = write_jsonl(tmp_path / "shared.jsonl", [rec()])
    out = tmp_path / "site"
    assert run("dashboard", "--out", out, outside, "--tz", "utc")[0] == 0
    doc = site.read_data_js((out / "data.js").read_text(encoding="utf-8"))
    assert [x["path"] for x in doc["header"]["inputs"]] == [str(outside)]


def test_redact_writes_the_bytes_it_wrote_before(tmp_path, home):
    good = write_jsonl(home / "records.jsonl", [rec(cost_usd=0.5, cost_basis="metered")])
    key_file = tmp_path / "key"
    key_file.write_bytes(KEY)
    out = tmp_path / "site"
    code, _ = run("dashboard", "--out", out, good, home / "gone.jsonl", "--tz", "utc",
                  "--redact", "--redact-key-file", key_file)
    assert code == 0
    # the files the build wrote before ~-relative paths: build_data, then write_site
    site.write_site(tmp_path / "before", build_data([str(good), str(home / "gone.jsonl")],
                                                    tz="utc", redact=True, redact_key=KEY))
    assert written(out) == written(tmp_path / "before")
    assert str(home) not in written(out)["data.js"].decode("utf-8")
