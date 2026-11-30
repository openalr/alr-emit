"""Check the sdist and the wheel that `uv build` wrote into one directory.

Usage: python tools/check_dists.py DIST_DIR [REPO_ROOT]

It fails (exit 1, one line per problem) unless

* DIST_DIR holds exactly one sdist and one wheel;
* the sdist holds nothing the export leaves out (every `export-ignore` line of
  REPO_ROOT/.gitattributes), and neither does the wheel;
* the sdist holds every file the wheel ships from the package, the spec
  directory and the kit plugins, with the same bytes, so a wheel built from the
  sdist is the wheel built from the commit;
* the metadata of each (the wheel's METADATA, the sdist's PKG-INFO) parses with
  validation (packaging reads Metadata-Version 2.5), declares a Markdown long
  description, and that description renders (markdown-it-py) to a page with a heading
  and no unclosed code fence.

It needs packaging and markdown-it-py (the CI steps pin both; see the workflows), and runs
the same on Linux, macOS and Windows.
"""

from __future__ import annotations

import fnmatch
import sys
import tarfile
import zipfile
from pathlib import Path

# wheel path prefix -> the path of the same file in the source tree (pyproject.toml's
# force-include and packages entries)
WHEEL_FROM_SOURCE = (("alr_emit/spec/", "spec/"), ("alr_emit/plugins/", "plugins/"), ("alr_emit/", "alr_emit/"))
SDIST_NEEDS = ("pyproject.toml", "README.md", "LICENSE")


def export_ignored(gitattributes: Path) -> list[str]:
    rules = []
    for line in gitattributes.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == "export-ignore":
            rules.append(parts[0])
    return rules


def is_ignored(name: str, rules: list[str]) -> bool:
    for rule in rules:
        if rule.endswith("/"):
            if name.startswith(rule):
                return True
        elif "/" in rule:
            if name == rule:
                return True
        elif fnmatch.fnmatchcase(name.rsplit("/", 1)[-1], rule):
            return True
    return False


def read_sdist(path: Path) -> dict[str, bytes]:
    files = {}
    with tarfile.open(path) as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            _, _, rel = member.name.partition("/")
            data = tf.extractfile(member)
            assert data is not None
            files[rel] = data.read()
    return files


def read_wheel(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {n: zf.read(n) for n in zf.namelist() if not n.endswith("/")}


def source_name(wheel_name: str) -> str | None:
    for prefix, source in WHEEL_FROM_SOURCE:
        if wheel_name.startswith(prefix):
            return source + wheel_name[len(prefix):]
    return None  # the wheel's own metadata (.dist-info)


def metadata_problems(label: str, raw: bytes) -> list[str]:
    """The metadata file parses with validation, and its Markdown long description renders."""
    from markdown_it import MarkdownIt
    from packaging.metadata import Metadata

    try:
        meta = Metadata.from_email(raw, validate=True)
    except Exception as exc:  # noqa: BLE001  (an exception group of every invalid field, or one parse error)
        return [f"{label}: invalid metadata: {exc!r}"]
    problems = []
    content_type = (meta.description_content_type or "").split(";")[0].strip()
    if content_type != "text/markdown":
        problems.append(f"{label}: Description-Content-Type is {meta.description_content_type!r}, not text/markdown")
    text = meta.description or ""
    if not text.strip():
        problems.append(f"{label}: the long description is empty")
        return problems
    fences = [ln for ln in text.splitlines() if ln.lstrip().startswith(("```", "~~~"))]
    if len(fences) % 2:
        problems.append(f"{label}: the long description has an unclosed code fence ({len(fences)} fence lines)")
    html = MarkdownIt("commonmark").enable("table").render(text)
    if "<h1" not in html and "<h2" not in html:
        problems.append(f"{label}: the long description renders without a heading")
    return problems


def check(dist_dir: Path, root: Path) -> list[str]:
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    wheels = sorted(dist_dir.glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1:
        return [f"{dist_dir}: want one sdist and one wheel, found {[p.name for p in (*sdists, *wheels)]}"]
    rules = export_ignored(root / ".gitattributes")
    if not rules:
        return [f"{root / '.gitattributes'}: no export-ignore rule read"]
    sdist, wheel = read_sdist(sdists[0]), read_wheel(wheels[0])
    problems = [f"{sdists[0].name}: missing {need}" for need in SDIST_NEEDS if need not in sdist]
    problems += [f"{sdists[0].name}: holds {name}, which the export leaves out" for name in sorted(sdist)
                 if is_ignored(name, rules)]
    problems += [f"{wheels[0].name}: holds {name}, which the export leaves out" for name in sorted(wheel)
                 if is_ignored(name, rules)]
    if "PKG-INFO" in sdist:
        problems += metadata_problems(f"{sdists[0].name}: PKG-INFO", sdist["PKG-INFO"])
    else:
        problems.append(f"{sdists[0].name}: no PKG-INFO")
    wheel_meta = [n for n in wheel if n.endswith(".dist-info/METADATA")]
    if len(wheel_meta) == 1:
        problems += metadata_problems(f"{wheels[0].name}: METADATA", wheel[wheel_meta[0]])
    else:
        problems.append(f"{wheels[0].name}: want one METADATA, found {wheel_meta}")
    shipped = 0
    for name, data in sorted(wheel.items()):
        src = source_name(name)
        if src is None:
            continue
        shipped += 1
        if src not in sdist:
            problems.append(f"{wheels[0].name}: {name} is not in the sdist as {src}")
        elif sdist[src] != data:
            problems.append(f"{wheels[0].name}: {name} differs from {src} in the sdist")
    if not any(n.startswith("alr_emit/spec/schema/") for n in wheel):
        problems.append(f"{wheels[0].name}: no spec schema inside the wheel")
    print(f"{sdists[0].name}: {len(sdist)} files; {wheels[0].name}: {len(wheel)} files, "
          f"{shipped} checked against the sdist; {len(rules)} export-ignore rules")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__)
        return 2
    problems = check(Path(argv[1]), Path(argv[2]) if len(argv) == 3 else Path("."))
    for problem in problems:
        print(f"FAIL {problem}")
    if not problems:
        print("ok: valid metadata and a rendering description; the sdist and the wheel agree and hold nothing the export leaves out")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
