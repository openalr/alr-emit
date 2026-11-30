"""Check an installed alr-emit: its version, and one record round-trip.

Usage: VENV_PYTHON tools/check_installed.py EXPECTED_VERSION FIXTURES_DIR

Run it with the Python of the environment the wheel was installed into, from
any directory but the source tree's own (so the installed package, not the
source, is imported). It

1. checks that `alr --version` prints EXPECTED_VERSION;
2. copies a shipped test transcript into a scratch projects tree;
3. mines it with `alr-emit-claude backfill` into a scratch sink (the record is
   written);
4. reads the sink back with `alr summary --json` and `alr check` (the record is
   read and counted).

It uses a scratch ALR_EMIT_HOME and sink, so it touches nothing of the user's.
Standard library only; the same on Linux, macOS and Windows.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TRANSCRIPT = Path("claude-code") / "transcript-basic.jsonl"


def script(name: str) -> str:
    # the console script next to the interpreter: bin/ on POSIX, Scripts/ on Windows
    bindir = Path(sys.executable).parent
    for candidate in (bindir / name, bindir / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    raise SystemExit(f"FAIL no console script {name} next to {sys.executable}")


def run(env: dict[str, str], *args: str, echo: bool = True) -> str:
    r = subprocess.run(list(args), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
                       check=False, stdin=subprocess.DEVNULL)
    print(f"$ {' '.join(Path(args[0]).name if i == 0 else a for i, a in enumerate(args))}")
    if echo:
        print(r.stdout, end="")
    if r.returncode != 0:
        raise SystemExit(f"FAIL exit {r.returncode}: {r.stderr}")
    return r.stdout


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    version, fixtures = argv[1], Path(argv[2])
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        home, sink = scratch / "home", scratch / "sink"
        home.mkdir()
        sink.mkdir()
        env = {**os.environ, "ALR_EMIT_HOME": str(home), "ALR_EMIT_SINK": str(sink)}
        shown = run(env, script("alr"), "--version").strip()
        if shown.split()[-1] != version:
            raise SystemExit(f"FAIL alr --version printed {shown!r}, not {version}")
        projects = scratch / "projects" / "demo"
        projects.mkdir(parents=True)
        shutil.copy(fixtures / TRANSCRIPT, projects / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl")
        out = run(env, script("alr-emit-claude"), "--sink", str(sink / "records.jsonl"), "--grain", "session",
                  "backfill", str(scratch / "projects"))
        if "emitted 1 record(s)" not in out:
            raise SystemExit(f"FAIL backfill wrote no record: {out!r}")
        summary = json.loads(run(env, script("alr"), "summary", "--json", str(sink), echo=False))
        if summary["total"]["records"] != 1 or summary["problems"]:
            raise SystemExit(f"FAIL alr summary read back {summary['total']['records']} record(s), "
                             f"problems {summary['problems']}")
        print(f"$ alr summary --json: {summary['total']['records']} record(s), no problems")
        run(env, script("alr"), "check", str(sink))
    print(f"ok: alr-emit {version} installed; one record written and read back")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
