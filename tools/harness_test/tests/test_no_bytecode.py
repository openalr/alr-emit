"""The tool's tests write no bytecode into the checkout.

The fake harness imports alr_emit in a child process, often under an
environment the test builds itself, so a child that is not told otherwise
writes ``__pycache__`` next to alr's sources. This runs the whole tool suite
in a fresh copy, with a Python that imports the copy's alr_emit, and checks
that the copy gains no ``__pycache__``."""

import os
import shutil
import subprocess
import sys
import sysconfig
import venv
from pathlib import Path

from alr_harness_test.terminal import REAL_TMUX_ENV

REPO = Path(__file__).resolve().parents[3]


def caches(root: Path) -> list[Path]:
    return sorted(p.relative_to(root) for top in ("alr_emit", "tools") for p in (root / top).rglob("__pycache__"))


def python_on_the_copy(where: Path, copy: Path) -> Path:
    """A Python whose alr_emit is the copy's, with this one's test packages:
    a bare virtual environment whose path file names the copy, then the
    packages this Python has installed (as a plain path, so their own path
    files, which point at the checkout, are not read)."""
    venv.create(where, with_pip=False)
    site = Path(sysconfig.get_path("purelib", vars={"base": str(where), "platbase": str(where)}))
    site.mkdir(parents=True, exist_ok=True)
    (site / "the-copy.pth").write_text(f"{copy}\n{sysconfig.get_path('purelib')}\n", encoding="utf-8")
    return where / ("Scripts" if os.name == "nt" else "bin") / Path(sys.executable).name


def test_the_tool_suite_leaves_no_bytecode_in_a_fresh_copy(tmp_path):
    copy = tmp_path / "copy"
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(REPO / "alr_emit", copy / "alr_emit", ignore=skip)
    shutil.copytree(REPO / "tools" / "harness_test", copy / "tools" / "harness_test", ignore=skip)
    shutil.copy2(REPO / "Makefile", copy / "Makefile")
    assert caches(copy) == []
    python = python_on_the_copy(tmp_path / "py", copy)

    # Even a child with a bare environment, as the fake harness gets, imports the copy.
    found = subprocess.run([str(python), "-B", "-c", "import alr_emit; print(alr_emit.__file__)"],
                           env={"PATH": os.environ.get("PATH", "")}, cwd=tmp_path, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60, check=True)
    assert Path(found.stdout.strip()).parent == copy / "alr_emit"

    env = {k: v for k, v in os.environ.items() if k not in (REAL_TMUX_ENV, "PYTHONPATH")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # the suite's own process, as it is meant to be run
    tests = copy / "tools" / "harness_test" / "tests"
    # Its own temporary directories stay at pytest's default: the socket paths
    # under them must stay short enough for a unix socket.
    run = subprocess.run([str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider",
                          f"--ignore={tests / Path(__file__).name}", str(tests)],
                         env=env, cwd=copy, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         timeout=900, check=False)
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
    assert " passed" in run.stdout
    assert caches(copy) == []
