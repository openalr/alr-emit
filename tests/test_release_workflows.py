"""The release workflows: what only a maintainer's hand may start, and what they may hold.

`publish-testpypi.yml` uploads to a package index. Three things keep that safe, and each is
pinned here by the text of the file (there is no YAML reader in the dev extra):

* a manual dispatch is its ONLY trigger;
* the OpenID Connect permission (`id-token: write`) is on the publish job alone;
* no secret, token or password is named anywhere (trusted publishing needs none).

`publish-pypi.yml` is the same workflow for the real PyPI, started by hand with the tag to
publish; its tests also run its tag guard and diff its build steps against the dry run's.

The package check in `ci.yml` is pinned the same way, and all three workflow files are in the
export.
"""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from checkout_support import needs_checkout
from test_export_definition import _archive_names

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
PUBLISH = "publish-testpypi.yml"
PUBLISH_PYPI = "publish-pypi.yml"


def _lines(name: str) -> list[str]:
    # the file's lines without comment-only lines (a comment may say "no token")
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]


def _top_level(name: str) -> dict[str, list[str]]:
    """The file's top-level keys, each with the lines under it."""
    blocks: dict[str, list[str]] = {}
    key = None
    for ln in _lines(name):
        m = re.match(r"^([A-Za-z_-]+):(.*)$", ln)
        if m:
            key = m.group(1)
            blocks[key] = [m.group(2)] if m.group(2).strip() else []
        elif key is not None:
            blocks[key].append(ln)
    return blocks


def _jobs(name: str) -> dict[str, str]:
    body = [ln for ln in _top_level(name)["jobs"] if ln.strip()]
    jobs: dict[str, list[str]] = {}
    current = None
    for ln in body:
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", ln)
        if m:
            current = m.group(1)
            jobs[current] = []
        else:
            assert current is not None, ln
            jobs[current].append(ln)
    return {k: "\n".join(v) for k, v in jobs.items()}


def _triggers(name: str) -> list[str]:
    on = _top_level(name)["on"]
    assert on and re.match(r"^ {2}\S", on[0]), f"{name}: `on:` must be a block of triggers, not {on[:1]}"
    return [m.group(1) for ln in on if (m := re.match(r"^  ([A-Za-z_-]+):", ln))]


def test_the_testpypi_workflow_starts_only_by_a_manual_dispatch():
    assert _triggers(PUBLISH) == ["workflow_dispatch"]
    for word in ("push", "pull_request", "schedule", "release", "workflow_run", "tags"):
        assert not re.search(rf"^\s*{word}\b", "\n".join(_top_level(PUBLISH)["on"]), re.MULTILINE), word


def test_the_id_token_permission_is_on_the_publish_job_alone():
    top = _top_level(PUBLISH)
    assert "id-token" not in "\n".join(top["permissions"])
    jobs = _jobs(PUBLISH)
    assert sorted(jobs) == ["build", "publish", "verify"]
    holders = [name for name, text in jobs.items() if "id-token: write" in text]
    assert holders == ["publish"]
    assert "".join(_lines(PUBLISH)).count("id-token") == 1
    assert re.search(r"^    environment: testpypi\s*$", jobs["publish"], re.MULTILINE)
    assert re.search(r"^    permissions:\s*\n      id-token: write\s*$", jobs["publish"], re.MULTILINE)


def test_no_release_workflow_names_a_secret_token_or_password():
    for name in (PUBLISH, PUBLISH_PYPI, "ci.yml"):
        text = "\n".join(_lines(name))
        assert re.findall(r"secrets\.|password|(?<!id)[-_]token|TWINE_|PYPI_API", text, re.IGNORECASE) == [], name
    text = "\n".join(_lines(PUBLISH))
    assert "https:" + "//test.pypi" + ".org/legacy/" in text  # built from parts: this file is not itself a mention
    assert "upload.pypi" + ".org" not in text
    assert "upload.pypi" + ".org" not in "\n".join(_lines(PUBLISH_PYPI))  # the action's own default
    assert "gh-action-pypi-publish" not in "\n".join(_lines("ci.yml"))
    assert "id-token" not in "\n".join(_lines("ci.yml"))


def test_every_action_is_pinned_and_the_publish_action_by_commit():
    # a released tag (@vN) or a 40-hex commit with a version comment; the action that
    # publishes must be the commit form
    sha = re.compile(r"[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+){0,2}")
    tag = re.compile(r"[\w./-]+@v\d+(\.\d+){0,2}")
    for name in (PUBLISH, PUBLISH_PYPI, "ci.yml"):
        uses = re.findall(r"^\s*(?:- )?uses: (.*\S)\s*$", "\n".join(_lines(name)), re.MULTILINE)
        assert uses, name
        assert [u for u in uses if not (tag.fullmatch(u) or sha.fullmatch(u))] == [], name
        publishing = [u for u in uses if "gh-action-pypi-publish" in u]
        assert [u for u in publishing if not sha.fullmatch(u)] == [], name
    publishing = [u for u in re.findall(r"uses: (.*\S)", "\n".join(_lines(PUBLISH))) if "gh-action-pypi-publish" in u]
    assert publishing == ["pypa/gh-action-pypi-publish" + "@7245906fb61fa33a13554f9d5fb856fe61758086 # v1.14.3"]


def test_every_action_in_the_testpypi_workflow_is_pinned_by_a_40_hex_commit():
    # the workflow that uploads: no action by a movable tag, each by its full commit
    # with the tag it stood for as a comment
    uses = re.findall(r"^\s*(?:- )?uses: (.*\S)\s*$", "\n".join(_lines(PUBLISH)), re.MULTILINE)
    assert len(uses) == 6
    pinned = re.compile(r"[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+){0,2}")
    assert [u for u in uses if not pinned.fullmatch(u)] == []
    assert sorted(u.split("@")[0] for u in uses) == [
        "actions/checkout", "actions/download-artifact", "actions/setup-python",
        "actions/setup-python", "actions/upload-artifact", "pypa/gh-action-pypi-publish"]


def test_the_package_check_in_ci_covers_both_dists_and_three_systems():
    text = "\n".join(_lines("ci.yml"))
    jobs = _jobs("ci.yml")
    assert {"dists", "dists-install"} <= set(jobs)
    # the metadata check is tools/check_dists.py with its readers pinned (packaging 26 reads Metadata-Version 2.5)
    for name in ("ci.yml", PUBLISH):
        wf = "\n".join(_lines(name))
        assert "uv run --no-project --with \"packaging==26.3\" --with \"markdown-it-py==4.2.0\" --with \"mdurl==0.1.2\" python tools/check_dists.py dist ." in wf, name
        assert 'uvx --from "twine==7.0.0" twine check --strict dist/*' in wf, name
    assert "python tools/check_dists.py dist ." in jobs["dists"]
    assert "uv build --out-dir dist" in jobs["dists"] and "--wheel" not in jobs["dists"]
    install = jobs["dists-install"]
    assert "[ubuntu-latest, macos-latest, windows-latest]" in install
    assert "--no-index --find-links dist" in install and "tools/check_installed.py" in install
    assert "needs: dists" in install
    assert "pypa" not in text and "pypi" + ".org" not in text


def test_the_testpypi_install_back_reads_only_that_index_and_no_dependencies():
    # alr-emit has no dependencies, so nothing is read from the main index: a package of the
    # same name there cannot satisfy the pin
    verify = _jobs(PUBLISH)["verify"]
    assert "--index-url https:" + "//test.pypi" + ".org/simple/" in verify
    assert "--no-deps" in verify
    assert "--extra-index-url" not in verify and "pypi" + ".org" not in verify.replace("test.pypi" + ".org", "")
    assert "dependencies = []" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_the_release_checks_are_in_the_maintainer_readme_not_the_pypi_page():
    for name in ("README.md", "MANUAL.md"):
        assert "## Checking a release" not in (ROOT / name).read_text(encoding="utf-8")


def test_the_readme_gives_the_ci_check_commands_and_there_are_exactly_three_workflows():
    readme = (ROOT / "tools" / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Checking a release", 1)[1]
    ci = "\n".join(_lines("ci.yml"))
    for command in re.findall(r"^        run: ((?:uv run|uvx) .*)$", ci, re.MULTILINE):
        assert command in section, command
    assert "own workflow" not in section
    assert len(list((WORKFLOWS).glob("*.yml"))) == 3  # another release workflow would need its own README words


def _section() -> str:
    readme = (ROOT / "tools" / "README.md").read_text(encoding="utf-8")
    return " ".join(readme.split("## Checking a release", 1)[1].split("\n## ", 1)[0].split())


def test_the_readme_names_three_workflows_and_no_missing_one():
    section = _section()
    assert section.startswith("Three GitHub Actions workflows check the package and publish it. None uses a secret.")
    assert "Two GitHub Actions workflows" not in section
    assert "no workflow for it yet" not in section
    assert "Publishing to PyPI itself is a separate step" not in section
    for name in ("ci", "publish-testpypi", "publish-pypi"):
        assert f"- **`{name}`** (`.github/workflows/{name}.yml`)" in section, name


def test_the_readme_says_how_the_pypi_workflow_is_started_guarded_and_set_up():
    bullet = _section().split("- **`publish-pypi`**", 1)[1]
    for phrase in (
        "started only by hand from the Actions tab with the release tag",
        "refuses a tag that is not `v<major>.<minor>.<patch>` or `v<major>.<minor>.<patch>rc<N>`, a checkout",
        "a checkout that is not the commit the tag names",
        "a tag whose version is not the package's",
        "builds and checks the distributions as the dry run does",
        "through trusted publishing with the environment `pypi`",
        "installs the published version back from PyPI to run `alr --version`",
        "PyPI takes each version once.",
        "a trusted publisher on PyPI for this repository, the workflow file `publish-pypi.yml`, and the "
        "environment `pypi`, and that environment in the repository's settings.",
    ):
        assert phrase in bullet, phrase


@needs_checkout
def test_the_export_includes_all_three_workflow_files():
    names = _archive_names(ROOT)
    assert ".github/workflows/ci.yml" in names
    assert f".github/workflows/{PUBLISH}" in names
    assert f".github/workflows/{PUBLISH_PYPI}" in names
    assert "tools/check_dists.py" in names and "tools/check_installed.py" in names


# ------------------------------------------------- publish-pypi.yml, the release to PyPI
# Started by hand with the tag to publish, never by a push of any kind; the OpenID
# Connect permission and the environment pypi on the publish job alone; the real index.

def test_the_pypi_workflow_starts_only_by_a_manual_dispatch_naming_the_tag():
    assert _triggers(PUBLISH_PYPI) == ["workflow_dispatch"]
    on = "\n".join(_top_level(PUBLISH_PYPI)["on"])
    for word in ("push", "pull_request", "schedule", "release", "workflow_run", "tags", "branches"):
        assert not re.search(rf"^\s*{word}\b", on, re.MULTILINE), word
    inputs = _tree(PUBLISH_PYPI)["on"]["workflow_dispatch"]["inputs"]
    assert list(inputs) == ["tag"]
    assert inputs["tag"]["required"] == "true"
    assert inputs["tag"]["type"] == "string"
    assert "default" not in inputs["tag"]
    assert "release tag" in inputs["tag"]["description"]
    top = lambda name: [ln for ln in _top_level(name)["permissions"] if ln.strip()]  # noqa: E731
    assert top(PUBLISH_PYPI) == top(PUBLISH) == ["  contents: read"]


def test_the_pypi_id_token_and_environment_are_on_the_publish_job_alone():
    assert "id-token" not in "\n".join(_top_level(PUBLISH_PYPI)["permissions"])
    jobs = _jobs(PUBLISH_PYPI)
    assert sorted(jobs) == ["build", "publish", "verify"]
    assert [name for name, text in jobs.items() if "id-token: write" in text] == ["publish"]
    assert "".join(_lines(PUBLISH_PYPI)).count("id-token") == 1
    assert [name for name, text in jobs.items() if "environment:" in text] == ["publish"]
    assert re.search(r"^    environment: pypi\s*$", jobs["publish"], re.MULTILINE)
    assert re.search(r"^    permissions:\s*\n      id-token: write\s*$", jobs["publish"], re.MULTILINE)
    assert re.search(r"^    needs: build\s*$", jobs["publish"], re.MULTILINE)
    assert re.search(r"^    needs: \[build, publish\]\s*$", jobs["verify"], re.MULTILINE)


def test_the_pypi_workflow_publishes_to_the_real_index_and_installs_back_from_it():
    text = "\n".join(_lines(PUBLISH_PYPI))
    assert "repository-url" not in text
    assert "test.pypi" not in text.lower() and "testpypi" not in text.lower()
    publish = _jobs(PUBLISH_PYPI)["publish"]
    assert "pypa/gh-action-pypi-publish" + "@7245906fb61fa33a13554f9d5fb856fe61758086 # v1.14.3" in publish
    assert "packages-dir: dist/" in publish
    verify = _jobs(PUBLISH_PYPI)["verify"]
    assert "--index-url https:" + "//pypi" + ".org/simple/" in verify
    assert "--no-deps" in verify and "--no-cache-dir" in verify
    assert "--extra-index-url" not in verify
    assert '"alr-emit==$VERSION"' in verify
    assert 'test "$shown" = "OpenALR alr-emit $VERSION"' in verify
    # the same retry as the dry run's install back
    retry = re.compile(r"for attempt in 1 2 3 4 5 6; do.*?done", re.DOTALL)
    strip = lambda s: re.sub(r"\"\$RUNNER_TEMP/[a-z]+-venv|--index-url \S+", "", s)  # noqa: E731
    assert strip(retry.search(verify).group(0)) == strip(retry.search(_jobs(PUBLISH)["verify"]).group(0))


def test_every_action_in_the_pypi_workflow_is_pinned_as_in_the_dry_run():
    def uses(name: str) -> list[str]:
        return re.findall(r"^\s*(?:- )?uses: (.*\S)\s*$", "\n".join(_lines(name)), re.MULTILINE)

    pinned = re.compile(r"[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+){0,2}")
    real, dry = uses(PUBLISH_PYPI), uses(PUBLISH)
    assert len(real) == 6
    assert [u for u in real if not pinned.fullmatch(u)] == []
    dry_pin = {u.split("@")[0]: u for u in dry}
    assert [u for u in real if u != dry_pin.get(u.split("@")[0])] == []
    assert sorted(real) == sorted(dry)


# the dry run as it stands at the release that dated its build from the commit; it does not move
PUBLISH_SHA256 = "30c3cf81d3097f2eefe7ac39e449381b9cc3c35d1dcb4beb8e06117ed6935e91"

# the step that dates a build: before `uv build`, SOURCE_DATE_EPOCH is the committer time of the
# commit (for the release, the commit the tag names, never the annotated tag's own date), so the
# same commit builds the same files whenever it is built
EPOCH_STEP_PYPI = [
    "      - name: Set the build date from the tag's commit time",
    "        env:",
    "          TAG: ${{ inputs.tag }}",
    '        run: echo "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct "refs/tags/$TAG^{commit}")" >> "$GITHUB_ENV"',
]
EPOCH_STEP_TESTPYPI = [
    "      - name: Set the build date from the commit time",
    '        run: echo "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct HEAD)" >> "$GITHUB_ENV"',
]


def test_both_publish_workflows_date_the_build_from_the_commit_time_before_uv_build():
    for name, step in ((PUBLISH_PYPI, EPOCH_STEP_PYPI), (PUBLISH, EPOCH_STEP_TESTPYPI)):
        steps = _steps(name, "build")
        at = [i for i, s in enumerate(steps) if s == step]
        assert len(at) == 1, name
        build = next(i for i, s in enumerate(steps) if s[0] == "      - name: Build the sdist and the wheel")
        assert at[0] == build - 1, name
        text = "\n".join(_lines(name))
        assert text.count("SOURCE_DATE_EPOCH") == 1, name
        assert "%ct" in text and "%at" not in text and "%cd" not in text, name
    # the tag's own date is never the source: the commit it names is
    assert "^{commit}" in EPOCH_STEP_PYPI[-1] and "refs/tags/$TAG" in EPOCH_STEP_PYPI[-1]


def test_the_testpypi_workflow_is_unchanged():
    assert hashlib.sha256((WORKFLOWS / PUBLISH).read_bytes()).hexdigest() == PUBLISH_SHA256


def _shell_lines(text: str) -> list[str]:
    """Every line a shell reads: each `run:` line and every line of a `run: |` block."""
    raw = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(raw):
        m = re.match(r"^(\s*)(?:- )?run:(.*)$", raw[i])
        i += 1
        if not m:
            continue
        out.append(raw[i - 1])
        if m.group(2).strip() in ("|", "|-", ">", ">-"):
            indent = len(m.group(1))
            while i < len(raw) and (not raw[i].strip() or len(raw[i]) - len(raw[i].lstrip(" ")) > indent):
                out.append(raw[i])
                i += 1
    return out


def test_the_tag_input_never_reaches_a_shell_line():
    text = (WORKFLOWS / PUBLISH_PYPI).read_text(encoding="utf-8")
    shell = _shell_lines(text)
    assert len(shell) > 20
    assert [ln for ln in shell if "${{" in ln or "inputs." in ln] == []
    # the input is read in exactly these places: four env values and the checkout ref
    assert [ln.strip() for ln in text.splitlines() if "inputs." in ln] == [
        "TAG: ${{ inputs.tag }}", "ref: refs/tags/${{ inputs.tag }}",
        "TAG: ${{ inputs.tag }}", "TAG: ${{ inputs.tag }}", "TAG: ${{ inputs.tag }}"]
    # and the reader sees an interpolation planted on a run line or inside a block
    for planted in ("      - run: echo ${{ inputs.tag }}\n",
                    "      - run: |\n          true\n          echo \"${{ inputs.tag }}\"\n"):
        assert [ln for ln in _shell_lines(text + planted) if "inputs." in ln], planted


def _steps(name: str, job: str) -> list[list[str]]:
    """A job's steps, each as its lines (comment-only and blank lines left out)."""
    body = _jobs(name)[job].split("\n")
    steps: list[list[str]] = []
    for ln in body[body.index("    steps:") + 1:]:
        if ln.startswith("      - "):
            steps.append([ln])
        else:
            steps[-1].append(ln)
    return steps


def _guard_pattern() -> str:
    guard = _steps(PUBLISH_PYPI, "build")[0]
    assert guard[:3] == ["      - name: Refuse a tag that is not a release tag",
                         "        env:", "          TAG: ${{ inputs.tag }}"]
    tests = [m.group(1) for ln in guard if (m := re.fullmatch(r'\s*if ! \[\[ "\$TAG" =~ (\S+) \]\]; then', ln))]
    assert len(tests) == 1, guard
    assert [ln.strip() for ln in guard[-2:]] == ["exit 1", "fi"]  # a tag that fails stops the job
    pattern = tests[0]
    # anchored at both ends, so it is matched below as a whole-string match (bash reads
    # an unquoted pattern as an extended regular expression; `$` is the end of the string)
    assert pattern.startswith("^") and pattern.endswith("$"), pattern
    return pattern[1:-1]


@pytest.mark.parametrize("tag,accepted", [
    ("v0.1.0rc8", True), ("v0.1.0rc9", True), ("v0.1.0", True), ("v1.2.3", True),
    ("v0.1.0rc8-ci1", False), ("v1.0.0-ci2", False), ("0.1.0rc8", False), ("v0.1", False),
    ("v0.1.0rc", False), ("v0.1.0-rc8", False), ("", False), ("v0.1.0rc8; echo x", False),
    ("v0.1.0rc8\n", False), ("-v0.1.0", False), ("v0.1.0 ", False), ("refs/tags/v0.1.0", False),
    ("v0.1.0rc8$(id)", False), ("v0.1.0\nrc8", False),
])
def test_the_tag_guard_accepts_only_a_release_tag(tag, accepted):
    assert bool(re.fullmatch(_guard_pattern(), tag)) is accepted


# what publish-pypi.yml adds to the dry run's build steps, from the checkout to the upload,
# and nothing else: the checkout of the tag, the tag-commit check, the version-is-the-tag check
ADDED_TO_BUILD = [
    "\n".join([
        "        with:",
        "          ref: refs/tags/${{ inputs.tag }}",
        "      - name: Refuse a checkout that is not the commit the tag names",
        "        env:",
        "          TAG: ${{ inputs.tag }}",
        "        run: |",
        '          head="$(git rev-parse HEAD)"',
        '          tagged="$(git rev-parse --verify "refs/tags/$TAG^{commit}")"',
        '          if [ "$head" != "$tagged" ]; then',
        '            echo "::error::the checkout is not the commit the tag names"',
        "            exit 1",
        "          fi",
    ]),
    "\n".join(["        env:", "          TAG: ${{ inputs.tag }}"]),
    "\n".join([
        '          if [ "v$version" != "$TAG" ]; then',
        "            echo \"::error::the package version is not the tag's\"",
        "            exit 1",
        "          fi",
    ]),
]


def test_the_pypi_build_steps_are_the_dry_runs_plus_the_named_checks():
    def from_checkout(name: str) -> list[str]:
        steps = _steps(name, "build")
        start = next(i for i, s in enumerate(steps) if s[0].startswith("      - uses: actions/checkout@"))
        assert steps[-1][0] == "      - name: Upload the distributions for the publish job", name
        # the date step differs by design (the tag's commit, the checked-out commit): pinned above
        return [ln for s in steps[start:] if s[0] != EPOCH_STEP_PYPI[0] and s[0] != EPOCH_STEP_TESTPYPI[0]
                for ln in s]

    dry, real = from_checkout(PUBLISH), from_checkout(PUBLISH_PYPI)
    ops = difflib.SequenceMatcher(None, dry, real, autojunk=False).get_opcodes()
    assert [op for op in ops if op[0] not in ("equal", "insert")] == []
    assert ["\n".join(real[j1:j2]) for op, _i1, _i2, j1, j2 in ops if op == "insert"] == ADDED_TO_BUILD
    # before the checkout, the guard alone
    assert len(_steps(PUBLISH_PYPI, "build")) == len(_steps(PUBLISH, "build")) + 2
    assert _steps(PUBLISH_PYPI, "build")[1][0] == "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4"


# ------------------------------------------------- the workflows ship in the public tree
# .github/ is exported. A workflow names no private host, home path, address or secret
# (the leak scan's rules, unloosened), and none of the private markers below, held as
# digests so this file does not name them either (sha256 of the lower-case word, first
# 16 hex digits).
PRIVATE_MARKERS = frozenset({"eef8edaea69b3d61", "ff7a5b1ae2f5233f"})
INDEX_HOSTS = frozenset({"test.pypi" + ".org", "pypi" + ".org"})  # the two package indexes, public


def _leak_scan():
    if "leak_scan" in sys.modules:
        return sys.modules["leak_scan"]
    spec = importlib.util.spec_from_file_location("leak_scan", ROOT / "tools" / "leak_scan.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["leak_scan"] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def _public_tree_hits(paths: list[Path], root: Path, markers: frozenset[str] = PRIVATE_MARKERS) -> list[str]:
    ls = _leak_scan()
    report = ls.scan(paths, root=root)
    hits = [f"{h.path}:{h.line}: {h.rule}" for h in report.hits
            if not (h.rule == "net.url-host" and h.match in INDEX_HOSTS)]
    for path in paths:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for word in re.findall(r"[a-z0-9]+", line.lower()):
                if hashlib.sha256(word.encode("utf-8")).hexdigest()[:16] in markers:
                    hits.append(f"{path.relative_to(root).as_posix()}:{number}: private marker")
    return hits


def test_no_workflow_names_a_private_marker():
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert [p.name for p in files] == ["ci.yml", PUBLISH_PYPI, PUBLISH]
    assert _public_tree_hits(files, ROOT) == []


@pytest.mark.parametrize("plant,expect", [
    ("# built on " + "build01." + "corp", "net.private-host"),
    ("# from /" + "home/alice/alr-emit", "fs.home-posix"),
    ("# ask someone" + "@" + "example" + ".net", "net.email"),
    ("# org: Zeph" + "yrbox/alr-emit", "private marker"),
])
def test_a_marker_planted_in_a_workflow_is_a_hit(tmp_path, plant, expect):
    target = tmp_path / ".github" / "workflows" / PUBLISH_PYPI
    target.parent.mkdir(parents=True)
    target.write_text((WORKFLOWS / PUBLISH_PYPI).read_text(encoding="utf-8") + plant + "\n", encoding="utf-8")
    planted = PRIVATE_MARKERS | {hashlib.sha256(("zeph" + "yrbox").encode("utf-8")).hexdigest()[:16]}
    assert _public_tree_hits([target], tmp_path, planted) == [f".github/workflows/{PUBLISH_PYPI}:"
                                                             f"{len(target.read_text().splitlines())}: {expect}"]


# ------------------------------------------------- which events run which legs of ci.yml
# The full matrix (every system x every supported Python) runs on a version tag push
# only. A manual run runs exactly one leg of it, named by two required inputs that
# offer no "all". Branch pushes, pull requests and main keep their own jobs.

SYSTEMS = ["ubuntu-latest", "macos-latest", "windows-latest"]
PYTHONS = ["3.10", "3.11", "3.12", "3.13", "3.14"]
TAG_PUSH = "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
DISPATCH = "github.event_name == 'workflow_dispatch'"


def _tree(name: str) -> dict:
    """The mapping structure of a workflow file, read by indentation.

    Enough of YAML for this file: block mappings, flow lists and folded or literal
    scalars are kept (a scalar as its text); a sequence item (a step) is kept as its
    first line under the key "-", with what it holds left out.
    """
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    lines = [ln for ln in _lines(name) if ln.strip()]
    i = 0
    while i < len(lines):
        ln = lines[i]
        indent = len(ln) - len(ln.lstrip(" "))
        while stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        body = ln.strip()
        i += 1
        if body.startswith("- "):
            parent.setdefault("-", []).append(body[2:])
            while i < len(lines) and len(lines[i]) - len(lines[i].lstrip(" ")) > indent:
                i += 1
            continue
        m = re.fullmatch(r"([A-Za-z0-9_-]+):(?: (.*))?", body)
        assert m, f"{name}: unread line {ln!r}"
        key, value = m.group(1), (m.group(2) or "").strip()
        assert key not in parent, f"{name}: {key} twice"
        if value in (">-", ">", "|", "|-"):
            folded = []
            while i < len(lines) and len(lines[i]) - len(lines[i].lstrip(" ")) > indent:
                folded.append(lines[i].strip())
                i += 1
            parent[key] = " ".join(folded)
        elif value:
            parent[key] = value
        else:
            parent[key] = {}
            stack.append((indent, parent[key]))
    return root


def _flow(value: str) -> list[str]:
    """A one-line flow list's items, unquoted."""
    assert value.startswith("[") and value.endswith("]"), value
    return [item.strip().strip('"') for item in value[1:-1].split(",")]


def test_ci_runs_on_push_pull_request_and_a_manual_run():
    on = _tree("ci.yml")["on"]
    assert list(on) == ["push", "pull_request", "workflow_dispatch"]
    assert on["push"] == {"branches-ignore": '["*-qa-reports-*"]', "tags": '["v*"]'}
    assert on["pull_request"] == {}
    assert list(on["workflow_dispatch"]) == ["inputs"]


def test_a_manual_run_must_name_one_system_and_one_python():
    inputs = _tree("ci.yml")["on"]["workflow_dispatch"]["inputs"]
    assert list(inputs) == ["os", "python"]
    for key, options in (("os", SYSTEMS), ("python", PYTHONS)):
        spec = inputs[key]
        assert spec["required"] == "true", key
        assert spec["type"] == "choice", key
        assert "default" not in spec, key  # no default: the run names the leg
        assert _flow(spec["options"]) == options, key
        assert "all" not in _flow(spec["options"]), key
        assert set(spec) == {"description", "required", "type", "options"}, key


def test_the_full_matrix_runs_on_a_version_tag_push_only():
    jobs = _tree("ci.yml")["jobs"]
    full = jobs["full"]
    assert full["if"] == TAG_PUSH
    matrix = full["strategy"]["matrix"]
    assert set(matrix) == {"os", "python-version"}
    assert _flow(matrix["os"]) == SYSTEMS  # macOS stays in the sweep
    assert _flow(matrix["python-version"]) == PYTHONS
    assert "inputs." not in _jobs("ci.yml")["full"]
    # no other job runs every system x every Python
    for name, job in jobs.items():
        if name == "full":
            continue
        m = job.get("strategy", {}).get("matrix", {})
        assert not (m.get("os") and _flow(m["os"]) == SYSTEMS
                    and m.get("python-version") and _flow(m["python-version"]) == PYTHONS), name


def test_a_manual_run_runs_only_the_named_leg_with_the_full_legs_steps():
    jobs = _tree("ci.yml")["jobs"]
    leg = jobs["leg"]
    assert leg["if"] == DISPATCH
    assert leg["strategy"]["matrix"] == {"os": '["${{ inputs.os }}"]',
                                         "python-version": '["${{ inputs.python }}"]'}
    assert leg["runs-on"] == jobs["full"]["runs-on"] == "${{ matrix.os }}"
    assert leg["timeout-minutes"] == jobs["full"]["timeout-minutes"]
    texts = _jobs("ci.yml")
    assert texts["leg"].split("    steps:", 1)[1] == texts["full"].split("    steps:", 1)[1]
    # only these two jobs ever run on a tag push or a manual run alone
    for name, job in jobs.items():
        if name not in ("full", "leg"):
            assert "workflow_dispatch'" not in job.get("if", "") or job["if"].startswith("!("), name
            assert "inputs." not in texts[name], name


def test_the_windows_python_310_leg_alone_gets_240_minutes_and_the_rest_150():
    jobs = _tree("ci.yml")["jobs"]
    for name in ("full", "leg"):
        expr = jobs[name]["timeout-minutes"]
        m = re.fullmatch(r"\$\{\{ (.*) \}\}", expr)
        assert m, (name, expr)
        # the same and/or the workflow language reads, evaluated for every leg
        py = m.group(1).replace("&&", " and ").replace("||", " or ")
        got = {}
        for system in SYSTEMS:
            for python in PYTHONS:
                got[system, python] = eval(  # noqa: S307  (the repository's own workflow text)
                    py.replace("matrix.python-version", "pv").replace("matrix.os", "os"),
                    {"__builtins__": {}}, {"os": system, "pv": python})
        assert got == {(s, p): 240 if (s, p) == ("windows-latest", "3.10") else 150
                       for s in SYSTEMS for p in PYTHONS}, name


def test_branch_pull_request_and_main_behaviour_is_unchanged():
    jobs = _tree("ci.yml")["jobs"]
    assert list(jobs) == ["messages", "quick", "full", "leg", "wheel", "dists", "dists-install", "smoke"]
    assert jobs["quick"]["if"] == f"!({DISPATCH} || ({TAG_PUSH}))"
    assert _flow(jobs["quick"]["strategy"]["matrix"]["python-version"]) == ["3.10", "3.14"]
    assert jobs["quick"]["runs-on"] == "ubuntu-latest"
    assert jobs["smoke"]["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert _flow(jobs["smoke"]["strategy"]["matrix"]["os"]) == ["macos-latest", "windows-latest"]
    assert _flow(jobs["smoke"]["strategy"]["matrix"]["python-version"]) == ["3.14"]
    for name in ("messages", "wheel", "dists", "dists-install"):
        assert "if" not in jobs[name], name


def test_the_makefile_points_at_the_live_harness_test_where_it_is():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert 'See "Live harness test" in tools/README.md' in makefile
    assert "in README.md" not in makefile.replace("tools/README.md", "")
    tools = (ROOT / "tools" / "README.md").read_text(encoding="utf-8")
    assert "## Live harness test" in tools


def test_the_project_urls_name_the_documentation_site_the_source_and_the_specification():
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        tomllib = pytest.importorskip("tomli")
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert meta["project"]["urls"] == {
        "Documentation": "https://openalr.org/",
        "Source": "https://github.com/openalr/alr-emit",
        "Issues": "https://github.com/openalr/alr-emit/issues",
        "Specification": "https://github.com/openalr/openalr",
    }


def test_the_pypi_page_sends_a_maintainer_to_the_sdist_for_tools_readme():
    readme = " ".join((ROOT / "MANUAL.md").read_text(encoding="utf-8").split())
    section = readme.split("## Maintainer tools", 1)[1].split(" ## ", 1)[0]
    assert "`tools/README.md` in the source distribution (the sdist" in section
    assert "source repository" not in section
