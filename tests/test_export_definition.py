"""The one export definition: what `git archive` leaves out, and that the sdist matches it."""

from __future__ import annotations

import collections
import fnmatch
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from capture_support import NO_REAL_CAPTURES, REAL_CAPTURES, is_real_capture
from checkout_support import (
    NO_CHECKOUT,
    assert_git_is_this_tree,
    has_git_at_or_above,
    needs_checkout,
)

ROOT = Path(__file__).resolve().parent.parent
INTERNAL_FILE_GLOB = "RELEASE-rc-*.md"
INTERNAL_DIR = "docs/qa/"
INTERNAL_LOCK = "uv.lock"  # the private lock: tracked here, never published
# The repository's own hygiene scan, its allowlist and its test: internal tooling.
INTERNAL_TOOLING = ("tools/hygiene_scan.py", "tools/hygiene_allowlist.txt", "tests/test_hygiene.py")


def _is_internal(name: str) -> bool:
    # every kind the export leaves out: the notes glob at any depth, the dir at the root,
    # the internal tooling by its exact paths, the real captures (capture_support)
    return (fnmatch.fnmatchcase(name.rsplit("/", 1)[-1], INTERNAL_FILE_GLOB) or name.startswith(INTERNAL_DIR)
            or name in INTERNAL_TOOLING or name == INTERNAL_LOCK or is_real_capture(name))


def _is_a_checkout_of_the_export(tracked: set[str]) -> bool:
    # The published source is `git archive` of this repository, so a checkout of it tracks
    # NONE of the paths the export leaves out. This repository tracks some (the release
    # notes, the real captures), so here a missing tool still fails, never skips.
    return not any(_is_internal(name) for name in tracked)


def _run(*args: str, cwd: Path, input: bytes | None = None) -> bytes:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, timeout=120, check=True,
                          input=input if input is not None else None,
                          stdin=None if input is not None else subprocess.DEVNULL).stdout


def _archive_names(cwd: Path, rev: str = "HEAD") -> list[str]:
    assert_git_is_this_tree(cwd)
    data = _run("git", "archive", rev, cwd=cwd)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        return sorted(m.name for m in tf.getmembers() if not m.isdir())


def test_the_repo_declares_exactly_the_export_ignores():
    lines = [ln.strip() for ln in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()]
    rules = [ln for ln in lines if ln and not ln.startswith("#")]
    # the line-endings rules (tests/test_line_endings.py) are the non-export lines: the
    # default, and the one binary's -text (the generated planning workbook template)
    rules = [r for r in rules if r not in ("* text=auto eol=lf", "kit/plan-template.xlsx -text")]
    assert sorted(rules) == sorted([f"{INTERNAL_FILE_GLOB} export-ignore", f"{INTERNAL_LOCK} export-ignore",
                                    f"{INTERNAL_DIR} export-ignore",
                                    *(f"{path} export-ignore" for path in INTERNAL_TOOLING),
                                    *(f"{path} export-ignore" for path in REAL_CAPTURES)])


def test_ci_runs_the_hygiene_scan_exactly_where_the_left_out_files_are():
    # Every CI step that runs the scan is conditioned on the files the export leaves out:
    # it runs (and fails if the scan is missing) in this repository and is skipped in a
    # checkout of the published source, which holds none of them.
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    want = ("if: hashFiles(" + ", ".join(f"'{p}'" for p in (*INTERNAL_TOOLING, INTERNAL_FILE_GLOB))
            + ") != ''")
    steps = ci.split("\n      - ")
    runs_scan = [s for s in steps if "python tools/hygiene_scan.py" in s]
    assert len(runs_scan) == 2, runs_scan  # the messages job and the quick job
    assert [s.splitlines()[0] for s in runs_scan if f"\n        {want}\n" not in s] == []


@needs_checkout
def test_git_archive_of_head_carries_no_release_notes_no_qa_dir_and_no_internal_tooling():
    names = _archive_names(ROOT)
    assert names, "git archive listed nothing"
    assert "README.md" in names and "MANUAL.md" in names
    assert [n for n in names if n.startswith("RELEASE-rc-")] == []
    assert [n for n in names if n.startswith(INTERNAL_DIR)] == []
    assert [n for n in names if n in INTERNAL_TOOLING] == []
    assert INTERNAL_LOCK not in names
    assert [n for n in names if is_real_capture(n)] == []
    assert "fixtures/README.md" in names and "fixtures/claude-code/transcript-basic.jsonl" in names
    tracked = set(_tracked_names(ROOT))
    if _is_a_checkout_of_the_export(tracked):
        pytest.skip("a checkout of the published source: it holds none of the files the export "
                    "leaves out, so the maintainer tooling and real captures are absent by design")
    assert [p for p in INTERNAL_TOOLING if p not in tracked] == []  # each names a committed file
    # each real capture names committed files: a directory holds some, a file is one
    assert [p for p in REAL_CAPTURES if not any(t == p or (p.endswith("/") and t.startswith(p))
                                                for t in tracked)] == []


def test_the_definition_excludes_both_kinds_and_keeps_github_in_a_scratch_repo(tmp_path):
    repo = tmp_path / "r"
    (repo / "docs" / "qa").mkdir(parents=True)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "docs" / "keep.md").write_text("k\n")
    (repo / "docs" / "qa" / "report.md").write_text("q\n")
    (repo / "RELEASE-rc-9.md").write_text("n\n")
    (repo / "RELEASE-notes.md").write_text("n\n")
    (repo / "uv.lock").write_text("l\n")
    (repo / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    for path in INTERNAL_TOOLING:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("t\n")
    for path in REAL_CAPTURES:      # a directory gets a file deep inside it
        planted = repo / (path + "sub/c.jsonl" if path.endswith("/") else path)
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("c\n")
    (repo / "tools" / "keep.py").write_text("k\n")
    (repo / "fixtures" / "grok" / "result-cost-zero.json").write_text("k\n")  # a synthetic neighbour stays
    (repo / ".gitattributes").write_bytes((ROOT / ".gitattributes").read_bytes())
    _run("git", "init", "-q", cwd=repo)
    _run("git", "add", ".", cwd=repo)
    _run("git", "-c", "user.name=t", "-c", "user.email=nobody", "commit", "-q", "-m", "x", cwd=repo)
    assert _archive_names(repo) == [".gitattributes", ".github/workflows/ci.yml", "RELEASE-notes.md", "docs/keep.md",
                                    "fixtures/grok/result-cost-zero.json", "tools/keep.py"]


# Files the build backend writes itself; they are in no git tree.
SDIST_GENERATED = {"PKG-INFO"}


def _extract_archive(dest: Path) -> None:
    assert_git_is_this_tree(ROOT)
    data = _run("git", "archive", "HEAD", cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tf.extractall(dest)


def _sdist_names(sdist: Path) -> list[str]:
    with tarfile.open(sdist) as tf:
        names = [m.name for m in tf.getmembers() if not m.isdir()]
    tops = {n.split("/", 1)[0] for n in names}
    assert len(tops) == 1, f"the sdist has more than one top directory: {sorted(tops)}"
    return sorted(n.split("/", 1)[1] for n in names)


def _build_sdist(src: Path, out: Path) -> Path:
    # The PEP 517 hook of the backend the dev extra installs, run by this same
    # interpreter in the source tree: no network, no build frontend on PATH.
    out.mkdir()
    hook = "import sys, hatchling.build as b; print(b.build_sdist(sys.argv[1]))"
    name = _run(sys.executable, "-I", "-c", hook, str(out), cwd=src).decode().strip().splitlines()[-1]
    sdist = out / name
    assert sorted(out.iterdir()) == [sdist], "the hook did not write exactly the sdist it named"
    return sdist


def _hatchling_pins() -> dict[str, str]:
    try:
        import tomllib
    except ImportError:  # Python 3.10: the backend itself depends on tomli there
        import tomli as tomllib
    from packaging.requirements import Requirement

    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    places = {"build-system.requires": meta["build-system"]["requires"],
              "dev extra": meta["project"]["optional-dependencies"]["dev"]}
    pins = {}
    for place, reqs in places.items():
        found = [Requirement(r) for r in reqs if Requirement(r).name == "hatchling"]
        # count before unpacking, so a missing, unpinned or ranged spec fails with the place named
        assert len(found) == 1, f"{place}: names hatchling {len(found)} times, not one exact pin"
        (req,) = found
        specs = list(req.specifier)
        assert len(specs) == 1, f"{place}: {req} has {len(specs)} version specifiers, not one exact pin"
        (spec,) = specs
        assert spec.operator == "==" and not req.marker and not req.extras, f"{place}: {req} is not one exact pin"
        pins[place] = spec.version
    return pins


def test_the_build_backend_is_one_exact_pin_and_the_one_installed():
    # The publisher's isolated build takes what build-system.requires allows; the
    # dev extra installs the backend the sdist test runs. One exact version in
    # both, and the environment on it, so the test certifies what is shipped.
    from importlib.metadata import version

    pins = _hatchling_pins()
    assert len(set(pins.values())) == 1, f"the two pins differ: {pins}"
    assert version("hatchling") == pins["build-system.requires"], (
        f"installed hatchling {version('hatchling')} is not the pinned {pins}")


def _tracked_names(cwd: Path, rev: str = "HEAD") -> list[str]:
    assert_git_is_this_tree(cwd)
    out = _run("git", "ls-tree", "-r", "-z", "--name-only", rev, cwd=cwd)
    return sorted(n.decode() for n in out.split(b"\0") if n)


def _write_tracked_tree(dest: Path, rev: str = "HEAD") -> None:
    # Every committed file, export-ignore or not, so the sdist's own excludes
    # are all that stands between the internal paths and the sdist.
    assert_git_is_this_tree(ROOT)
    listing = _run("git", "ls-tree", "-r", "-z", rev, cwd=ROOT)
    for entry in filter(None, listing.split(b"\0")):
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        assert kind == "blob" and mode in ("100644", "100755"), f"unexpected tree entry: {entry!r}"
        path = dest / name.decode()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_run("git", "cat-file", "blob", oid, cwd=ROOT))
        if mode == "100755":
            path.chmod(0o755)


@needs_checkout
def test_no_generated_allowance_names_a_committed_path():
    # an allowance that names a real file would hide that file going missing, or leaking
    tracked = set(_tracked_names(ROOT))
    assert sorted(SDIST_GENERATED & tracked) == []
    assert sorted(n for n in SDIST_GENERATED if _is_internal(n)) == []


@needs_checkout
def test_the_sdist_lists_exactly_what_git_archive_lists(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write_tracked_tree(src)
    assert sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()) == _tracked_names(ROOT)
    # plant one more of each kind: the sdist must refuse them on its own
    (src / "RELEASE-rc-9.md").write_text("planted\n")
    (src / "docs" / "qa").mkdir(parents=True, exist_ok=True)
    (src / "docs" / "qa" / "planted.md").write_text("planted\n")
    sdist = _build_sdist(src, tmp_path / "dist")
    in_sdist = _sdist_names(sdist)
    generated = [n for n in in_sdist if n in SDIST_GENERATED]
    assert generated == sorted(SDIST_GENERATED), "the allowed generated files are not all in the sdist"
    from_sdist = {n for n in in_sdist if n not in SDIST_GENERATED}
    from_archive = set(_archive_names(ROOT))
    assert sorted(from_archive - from_sdist) == [], "git archive carries paths the sdist lacks"
    assert sorted(from_sdist - from_archive) == [], "the sdist carries paths git archive lacks"
    assert [n for n in in_sdist if _is_internal(n)] == []


# built from parts so this file is not itself a mention
_EXCLUDED_MENTION = re.compile(r"RELEASE" + r"-rc-[\w.-]*|docs/" + r"qa/")
_SHIPPED_ROOTS = ("alr_emit/", "kit/", "plugins/", "fixtures/")


@needs_checkout
def test_no_shipped_file_points_at_an_excluded_path(tmp_path):
    _extract_archive(tmp_path)
    hits = []
    for rel in _archive_names(ROOT):
        if not (rel in ("README.md", "MANUAL.md") or rel.startswith(_SHIPPED_ROOTS)):
            continue
        try:
            text = (tmp_path / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        hits += [f"{rel}:{n}" for n, line in enumerate(text.splitlines(), 1) if _EXCLUDED_MENTION.search(line)]
    assert hits == []


# The hits the leak scan reports over the whole exported tree today, none of
# them real. Each is pinned as (path, rule, match digest) with its EXACT count,
# never its line: a new hit, a different hit (a new digest), one more or one
# fewer copy, or an entry no longer seen fails; the same hit moved to another
# line passes. The digest is leak_scan's ``match_digest`` (``--digest`` prints
# it), so this file never repeats a matched text; each entry's comment names
# that text in words. The scanner's deny lists are not touched. A path may be
# a glob; each glob must name exactly one exported file.
CREDENTIAL_TEST = "tests/test_*provider_credential.py"
EXPORT_SCAN_BASE: dict[tuple[str, str, str], int] = {
    # the Apache Software Foundation's web host, in the licence header and its appendix
    ("LICENSE", "net.url-host", "a669dc3a1a47e0f1"): 2,
    # the dashboard's SVG namespace constant: the W3C's web host, a namespace name, never fetched
    ("alr_emit/dashboard/static/dashboard.js", "net.url-host", "1a2e36cc692d119d"): 1,
    # a deliberate AWS-access-key-shaped test input
    (CREDENTIAL_TEST, "secret.aws", "1a5d44a2dca19669"): 1,
    # a deliberate private-key block header, as test input
    (CREDENTIAL_TEST, "secret.private-key", "3021d90eb9437b2d"): 1,
    # a deliberate API-key-shaped assignment, as test input
    (CREDENTIAL_TEST, "secret.assignment", "940de4ea96542076"): 1,
    # a one-letter URL host in a test input
    (CREDENTIAL_TEST, "net.url-host", "2d711642b726b044"): 1,
    # two clock times (hour, minute, second, a second apart) that read as IPv6 addresses
    ("tests/test_grok_tui.py", "net.ipv6", "375c674cb3b608b1"): 1,
    ("tests/test_grok_tui.py", "net.ipv6", "2413296e0c7fa527"): 1,
    # three clock times (hour, minute, second) on one log line that read as IPv6 addresses
    ("tests/test_grok_tui_blocked_tag.py", "net.ipv6", "149f108b86b0dd2f"): 1,
    ("tests/test_grok_tui_blocked_tag.py", "net.ipv6", "26dedbe4dbff6bda"): 1,
    ("tests/test_grok_tui_blocked_tag.py", "net.ipv6", "d3d2ad63309372ea"): 1,
    # the leak scan's own IPv6 seed, an address of the documentation kind
    ("tests/test_leak_scan.py", "net.ipv6", "46ff5b5dae6e3cec"): 1,
    # the local test server's host name, the loopback name, in six URLs
    ("tests/test_prices_update.py", "net.url-host", "49960de5880e8c68"): 6,
    # the same loopback name, in the dry-run tests' three URLs over that local server
    ("tests/test_prices_dry_run.py", "net.url-host", "49960de5880e8c68"): 3,
    # the scanner's own home-path pattern: the root user's home directory
    ("tools/leak_scan.py", "fs.home-posix", "0fe68e7a8a473efa"): 1,
    # the TestPyPI workflow: the rehearsal index's host (the upload address and the install address)
    (".github/workflows/publish-testpypi.yml", "net.url-host", "9495278a74715c7e"): 2,
    # the PyPI workflow: the package index's host (the install-back address)
    (".github/workflows/publish-pypi.yml", "net.url-host", "a4aa2ac280bb8d1a"): 1,
}


# one line per hit with --digest: path:line: rule "match"  [digest]
HIT_LINE = re.compile(r'^(\S+?):(\d+): (\S+) .*  \[([0-9a-f]{16})\]$')


def _scan_export(tree: Path) -> list[tuple[str, str, str, int]]:
    """Every hit of the leak scan over ``tree``, as (path, rule, digest, line)."""
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "leak_scan.py"), ".", "--digest"],
                       cwd=tree, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                       stdin=subprocess.DEVNULL)
    assert r.returncode in (0, 1), r.stderr
    lines = [ln for ln in r.stdout.splitlines() if re.match(r"^\S+?:\d+: ", ln)]
    found = []
    for ln in lines:
        m = HIT_LINE.match(ln)
        assert m, f"a hit line without its digest: {ln}"
        path, line, rule, digest = m.groups()
        found.append((path, rule, digest, int(line)))
    return found


def _base_mismatch(found: list[tuple[str, str, str, int]]) -> dict[str, list]:
    """Hits outside the base, and base entries the scan no longer reports, as (path, rule, digest, n).

    The line is not compared: a hit is its path, rule and text, counted exactly.
    """
    def base_path(path: str) -> str:
        return next((g for g, *_ in EXPORT_SCAN_BASE if fnmatch.fnmatchcase(path, g)), path)

    seen = collections.Counter((base_path(p), rule, digest) for p, rule, digest, _line in found)
    base = collections.Counter(EXPORT_SCAN_BASE)
    out = {"not in the base": sorted((*k, n) for k, n in (seen - base).items()),
           "base entry not seen (stale)": sorted((*k, n) for k, n in (base - seen).items())}
    return {k: v for k, v in out.items() if v}


@needs_checkout
def test_the_exported_tree_has_no_leak_scan_hit_outside_the_known_base_set(tmp_path):
    _extract_archive(tmp_path)
    found = _scan_export(tmp_path)
    assert found, "the scan found nothing at all; it did not look at the exported tree"
    exported = _archive_names(ROOT)
    globs = {g for g, *_ in EXPORT_SCAN_BASE if any(c in g for c in "*?[")}
    named = {g: [n for n in exported if fnmatch.fnmatchcase(n, g)] for g in globs}
    assert {g: ns for g, ns in named.items() if len(ns) != 1} == {}
    assert _base_mismatch(found) == {}


def _digest(text: str) -> str:
    """leak_scan's ``match_digest``: sha256 of the matched text, first 16 hex digits."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# The base pins each hit by its text (digest) and an exact count, never by
# line: the dashboard's one URL host swapped for another host, a second copy
# of it, or its removal fails; the same hit moved to another line passes.
DASHBOARD = "alr_emit/dashboard/static/dashboard.js"
_SVG_HOST = "www.w3" + ".org"
_SWAP_HOST = "metrics.acme-co" + ".net"


def _edited_export(tmp_path: Path, how: str) -> dict[str, list]:
    _extract_archive(tmp_path)
    js = tmp_path / DASHBOARD
    text = js.read_text(encoding="utf-8")
    assert text.count(_SVG_HOST) == 1
    line = next(ln for ln in text.split("\n") if _SVG_HOST in ln)
    edited = {"swap": text.replace(_SVG_HOST, _SWAP_HOST),
              "duplicate": text.replace(line, line + "\n" + line.replace("SVG_NS", "SVG_NS_COPY")),
              "remove": text.replace(line, line.replace(_SVG_HOST, "")),
              "move": "\n\n" + text}[how]
    js.write_text(edited, encoding="utf-8")
    return _base_mismatch(_scan_export(tmp_path))


@needs_checkout
@pytest.mark.parametrize("how", ["swap", "duplicate", "remove"])
def test_a_swapped_duplicated_or_removed_base_hit_fails(tmp_path, how):
    svg = (DASHBOARD, "net.url-host", _digest(_SVG_HOST))
    swap = (DASHBOARD, "net.url-host", _digest(_SWAP_HOST))
    assert _base_mismatch_expected(how, svg, swap) == _edited_export(tmp_path, how)


def _base_mismatch_expected(how: str, svg: tuple, swap: tuple) -> dict[str, list]:
    return {"swap": {"not in the base": [(*swap, 1)], "base entry not seen (stale)": [(*svg, 1)]},
            "duplicate": {"not in the base": [(*svg, 1)]},
            "remove": {"base entry not seen (stale)": [(*svg, 1)]}}[how]


@needs_checkout
def test_the_same_base_hit_on_another_line_passes(tmp_path):
    assert _edited_export(tmp_path, "move") == {}


@needs_checkout
def test_an_unpacked_export_skips_the_listing_tests_visibly(tmp_path):
    assert not has_git_at_or_above(tmp_path), "tmp_path sits inside a checkout; the skip cannot be shown"
    out = tmp_path / "export"
    out.mkdir()
    _extract_archive(out)
    r = subprocess.run([sys.executable, "-m", "pytest", "tests/test_export_definition.py", "-rs", "-q",
                        "-p", "no:cacheprovider"], cwd=out, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    # the seven listing tests (the three edited-hit cases share one line), this one,
    # the capture-readers one and the foreign one
    assert r.stdout.count(NO_CHECKOUT) == 10, r.stdout
    assert "failed" not in r.stdout and "passed" in r.stdout  # the tests that need no listing still run


# Test files that read the real captures, one of each shape: a whole module marked, single
# tests marked, and one parametrized case marked (the emitter-fixture goldens).
CAPTURE_READERS = ("tests/test_claude_code_real_tui_296.py", "tests/test_hermes_grok_sdk_adapters.py",
                   "tests/test_summary_golden.py")


@needs_checkout
def test_an_unpacked_export_skips_the_capture_readers_with_the_reason(tmp_path):
    assert not has_git_at_or_above(tmp_path), "tmp_path sits inside a checkout; the skip cannot be shown"
    out = tmp_path / "export"
    out.mkdir()
    _extract_archive(out)
    assert [p for p in REAL_CAPTURES if (out / p.rstrip("/")).exists()] == []  # the export left them out
    r = subprocess.run([sys.executable, "-m", "pytest", *CAPTURE_READERS, "-rs", "-q", "-p", "no:cacheprovider"],
                       cwd=out, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert NO_REAL_CAPTURES in r.stdout, r.stdout
    # each file skips something; pytest names a file with the OS separator
    assert all(name.replace("/", os.sep) in r.stdout for name in CAPTURE_READERS), r.stdout
    assert "failed" not in r.stdout and "error" not in r.stdout and "passed" in r.stdout, r.stdout


@needs_checkout
def test_an_export_inside_a_foreign_repo_fails_and_does_not_skip(tmp_path):
    assert not has_git_at_or_above(tmp_path), "tmp_path sits inside a checkout; no foreign repo can be made"
    outer = tmp_path / "foreign"
    outer.mkdir()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    ident = ["-c", "user.name=throwaway", "-c", "user.email=nobody", "-c", "commit.gpgsign=false"]
    (outer / "note.txt").write_text("outer\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "note.txt"], ["commit", "-q", "-m", "outer"]):
        subprocess.run(["git", *ident, *args], cwd=outer, env=env, capture_output=True, timeout=60, check=True,
                       stdin=subprocess.DEVNULL)
    inner = outer / "nested" / "export"
    inner.mkdir(parents=True)
    _extract_archive(inner)
    r = subprocess.run([sys.executable, "-m", "pytest", *FOREIGN_RUN_FILES, "-rs", "-q", "-p", "no:cacheprovider"],
                       cwd=inner, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False,
                       stdin=subprocess.DEVNULL)
    _assert_the_listing_tests_failed_on_the_foreign_tree(r.returncode, r.stdout + r.stderr)
    assert r.stdout.count(NO_CHECKOUT) == 0, r.stdout  # and none of them turns into a skip


# The files the foreign run executes, and how many of their tests read the git listing.
FOREIGN_RUN_FILES = ("tests/test_export_definition.py", "tests/test_shipped_vocabulary.py")


def _listing_test_count() -> int:
    return sum((ROOT / name).read_text(encoding="utf-8").count("\n@needs_checkout\n") for name in FOREIGN_RUN_FILES)


def _assert_the_listing_tests_failed_on_the_foreign_tree(returncode: int, output: str) -> None:
    # Only the foreign evidence passes: pytest's "tests failed" exit (1, not 4 or 5 for a
    # run that collected nothing), the check's own "not this tree" message, and at least
    # one failure per listing test.
    listing = _listing_test_count()
    assert listing > 0, "no listing test was counted"
    assert returncode == 1, output
    assert "not this tree" in output, output
    failed = re.search(r"\b(\d+) failed\b", output)
    assert failed and int(failed.group(1)) >= listing, output


def test_the_foreign_evidence_check_refuses_a_run_that_collected_nothing():
    listing = _listing_test_count()
    real = f"git lists /outer, not this tree /outer/nested/export\n{listing} failed, 5 passed in 0.7s"
    _assert_the_listing_tests_failed_on_the_foreign_tree(1, real)
    for code, out in ((4, "ERROR: file or directory not found: tests/renamed.py\nno tests ran in 0.01s"),
                      (5, "no tests ran in 0.01s"),
                      (1, f"{listing} failed, 5 passed in 0.7s"),            # failed, but not on the listing
                      (1, f"not this tree\n{listing - 1} failed, 6 passed"),  # one listing test did not fail
                      (2, real)):
        with pytest.raises(AssertionError):
            _assert_the_listing_tests_failed_on_the_foreign_tree(code, out)
