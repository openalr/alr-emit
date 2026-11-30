"""The demo kit (examples/demo): setup, seed and every show step run in a scratch directory.

The scripts are started from an "outer" home (HOME, ALR_EMIT_HOME, ALR_EMIT_SINK and
the XDG roots of this test) and must leave it exactly as it was: everything they
write lands under the demo directory. The user's real home (the password
database's) is watched too, at its top level only: its own mtime and the names
directly in it must not change, and nothing below it is ever read. The scripts
name a home only inside demo_env.sh's home refusal (a static check). What the show
steps print, the dashboard they build and the records they leave carry no absolute
path and no user name.
"""

from __future__ import annotations

import getpass
import http.server
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "examples" / "demo"
# The scripts' bash, found once on this run's PATH: a test that changes the scripts'
# PATH still runs them with the same bash.
BASH = shutil.which("bash") or "bash"

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="the demo kit is bash; Linux and macOS"),
    pytest.mark.skipif(shutil.which("bash") is None, reason="no bash"),
]

# An absolute path into some home directory, on Linux or macOS.
HOME_PATH = re.compile(r"/(home|Users)/[^\s\"'<>]+")


def _outer(tmp_path: Path) -> dict[str, str]:
    """The environment the scripts start from: its own home, empty, to be left alone."""
    outer = tmp_path / "outer"
    env = dict(os.environ)
    env.update({
        "HOME": str(outer / "home"),
        "ALR_EMIT_HOME": str(outer / "alr-emit-home"),
        "ALR_EMIT_SINK": str(outer / "sink" / "records.jsonl"),
        "XDG_CONFIG_HOME": str(outer / "xdg-config"),
        "XDG_STATE_HOME": str(outer / "xdg-state"),
        "XDG_DATA_HOME": str(outer / "xdg-data"),
        "XDG_CACHE_HOME": str(outer / "xdg-cache"),
    })
    for name in ("home", "alr-emit-home", "sink"):
        (outer / name).mkdir(parents=True)
    return env


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every path under root, with a file's bytes (None for a directory)."""
    return {str(p.relative_to(root)): (None if p.is_dir() else p.read_bytes())
            for p in sorted(root.rglob("*"))}


def _run(script: str, *args: str, env: dict[str, str], cwd: Path,
         timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([BASH, str(DEMO / script), *args], env=env, cwd=cwd,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout, check=False)


def _ok(proc: subprocess.CompletedProcess[str], what: str) -> None:
    assert proc.returncode == 0, f"{what} exited {proc.returncode}:\n{proc.stdout}\n{proc.stderr}"


def _wheel(directory: Path) -> Path:
    hatchling = pytest.importorskip("hatchling", reason="hatchling not installed; CI runs this")
    del hatchling
    from hatchling.builders.wheel import WheelBuilder

    return Path(next(iter(WheelBuilder(str(ROOT)).build(directory=str(directory),
                                                        versions=["standard"]))))


def _real_home() -> str:
    """The user's own home, from the password database (never $HOME; POSIX only)."""
    import pwd

    return pwd.getpwuid(os.getuid()).pw_dir


def _home_top() -> tuple[int, list[str]]:
    """The real home's own mtime and the names directly in it (never anything below)."""
    home = _real_home()
    return os.stat(home).st_mtime_ns, sorted(os.listdir(home))


def _names() -> list[str]:
    """The user names that must not show: the login name and the real home's last part."""
    names = {getpass.getuser(), Path(_real_home()).name}
    return sorted(n for n in names if len(n) >= 3)


def _assert_nothing_identifying(text: str, where: str, demo: Path) -> None:
    real_home = _real_home()
    assert real_home not in text, f"{where} names the real home"
    for form in {str(demo), os.path.realpath(demo)}:
        assert form not in text, f"{where} names the demo directory's absolute path"
    hit = HOME_PATH.search(text)
    assert hit is None, f"{where} carries a home path: {hit.group(0) if hit else ''}"
    for name in _names():
        assert re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", text) is None, \
            f"{where} carries the user name"


def test_setup_seed_and_every_show_step_leave_the_outer_home_alone(tmp_path):
    env = _outer(tmp_path)
    outer_before = _tree(tmp_path / "outer")
    wheel = _wheel(tmp_path / "dist")
    demo = tmp_path / "demo"
    home_before = _home_top()

    _ok(_run("./setup.sh", str(demo), "--wheel", str(wheel), "--python", sys.executable,
             env=env, cwd=tmp_path, timeout=600), "./setup.sh")
    assert _tree(tmp_path / "outer") == outer_before, "./setup.sh wrote into the home it started from"
    assert _home_top() == home_before, "./setup.sh changed the real home's top level"
    settings = json.loads((demo / "home" / ".claude" / "settings.json").read_text("utf-8"))
    assert "alr hook claude-code-tag" in json.dumps(settings)
    assert (demo / "home" / ".claude" / "commands" / "alr-help.md").is_file()

    _ok(_run("./seed_corpus.sh", str(demo), env=env, cwd=tmp_path), "./seed_corpus.sh")
    assert _tree(tmp_path / "outer") == outer_before, "./seed_corpus.sh wrote into the home it started from"
    assert _home_top() == home_before, "./seed_corpus.sh changed the real home's top level"
    records = [json.loads(line) for line in
               (demo / "alr-home" / "records.jsonl").read_text("utf-8").splitlines() if line]
    assert records
    assert {r["agent_id"] for r in records if "agent_id" in r} == {"demo-dev"}

    listing = _run("./show.sh", str(demo), "--list", env=env, cwd=tmp_path)
    _ok(listing, "./show.sh --list")
    steps = [line.split(".", 1)[0] for line in listing.stdout.splitlines() if line]
    assert steps == [str(n) for n in range(1, len(steps) + 1)] and len(steps) >= 9

    shown = []
    for step in steps:
        proc = _run("./show.sh", str(demo), step, env=env, cwd=tmp_path)
        _ok(proc, f"./show.sh step {step}")
        assert proc.stdout.lstrip().startswith(f"== Step {step}: ")
        _assert_nothing_identifying(proc.stdout + proc.stderr, f"./show.sh step {step}", demo)
        shown.append(proc.stdout)
    assert "profile managed" in "".join(shown)
    assert "metering cannot be turned off" in "".join(shown)

    dashboard = demo / "out" / "dashboard"
    files = sorted(p for p in dashboard.rglob("*") if p.is_file())
    assert dashboard / "index.html" in files
    for path in files:
        _assert_nothing_identifying(path.read_text("utf-8"), f"dashboard {path.name}", demo)
    # Built with --redact: the tag value and the agent id are keyed hashes on the page.
    data = (dashboard / "data.js").read_text("utf-8")
    assert "demo:walkthrough" not in data and "demo-dev" not in data

    # The managed profile is put back: the demo is personal between steps.
    assert not (demo / "home" / ".config" / "openalr" / "config.toml").exists()
    assert _tree(tmp_path / "outer") == outer_before
    assert _home_top() == home_before, "./show.sh changed the real home's top level"

    # Every name the final record file carries is demo-dev: the records' agent, the
    # tag events' tagger and the grade's grader.
    final = [json.loads(line) for line in
             (demo / "alr-home" / "records.jsonl").read_text("utf-8").splitlines() if line]
    who = {key: {doc[key] for doc in final if key in doc}
           for key in ("agent_id", "tagged_by", "grader")}
    assert who == {"agent_id": {"demo-dev"}, "tagged_by": {"demo-dev"}, "grader": {"demo-dev"}}
    _assert_nothing_identifying(json.dumps(final), "the final record file", demo)


@pytest.mark.parametrize("script", ["./setup.sh", "./seed_corpus.sh", "./show.sh"])
def test_every_script_refuses_the_home_it_was_started_from(tmp_path, script):
    env = _outer(tmp_path)
    before = _tree(tmp_path / "outer")
    for target in (env["HOME"], str(tmp_path / "outer")):
        proc = _run(script, target, env=env, cwd=tmp_path)
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "may not be a home" in proc.stderr
    assert _tree(tmp_path / "outer") == before


@pytest.mark.parametrize("script", ["./setup.sh", "./seed_corpus.sh", "./show.sh"])
def test_every_script_refuses_a_relative_demo_directory(tmp_path, script):
    proc = _run(script, "demo", env=_outer(tmp_path), cwd=tmp_path)
    assert proc.returncode == 2
    assert "must be an absolute path" in proc.stderr
    assert not (tmp_path / "demo").exists()


def test_setup_refuses_a_directory_that_holds_something_else(tmp_path):
    target = tmp_path / "busy"
    target.mkdir()
    (target / "keep.txt").write_text("mine", "utf-8")
    proc = _run("./setup.sh", str(target), env=_outer(tmp_path), cwd=tmp_path)
    assert proc.returncode == 2
    assert "holds no demo" in proc.stderr
    assert sorted(p.name for p in target.iterdir()) == ["keep.txt"]


@pytest.mark.parametrize("script", ["./seed_corpus.sh", "./show.sh"])
def test_seed_and_show_refuse_a_directory_setup_did_not_make(tmp_path, script):
    target = tmp_path / "empty"
    target.mkdir()
    proc = _run(script, str(target), env=_outer(tmp_path), cwd=tmp_path)
    assert proc.returncode == 2
    assert "run ./setup.sh first" in proc.stderr
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("script", ["./setup.sh", "./seed_corpus.sh", "./show.sh"])
@pytest.mark.parametrize("spelling", ["dot", "dotdot", "link", "link-above"])
def test_every_script_refuses_a_home_however_it_is_spelled(tmp_path, script, spelling):
    """``<home>/.``, ``<home>/sub/..`` and a symbolic link to a home (or above one) are
    the home: the demo directory is resolved before it is judged."""
    env = _outer(tmp_path)
    home = env["HOME"]
    if spelling == "dot":
        target = home + "/."
    elif spelling == "dotdot":
        target = home + "/no-such-sub/.."
    else:
        target = str(tmp_path / "link")
        os.symlink(home if spelling == "link" else str(tmp_path / "outer"), target)
    before = _tree(tmp_path / "outer")
    proc = _run(script, target, env=env, cwd=tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "may not be a home" in proc.stderr
    assert _tree(tmp_path / "outer") == before


def _synthetic_home(env: dict[str, str]) -> Path:
    """The caller's home of a test (a temp directory) laid out like a real one: dot
    directories holding a "transcript" each, and a plain tmp directory holding a demo
    corpus. ALR_DEMO_CORPUS is judged against it; the real home is never pointed at
    by a path that exists."""
    home = Path(env["HOME"])
    for dot in (".claude/projects/private-project", ".alr-emit", ".other/sub"):
        (home / dot).mkdir(parents=True)
        (home / dot / "private.jsonl").write_text('{"private": true}\n', "utf-8")
    shutil.copytree(ROOT / "fixtures" / "claude-code" / "multi-turn" / "demo-project",
                    home / "tmp" / "corpus" / "demo-project")
    return home


NOT_A_HOME = "ALR_DEMO_CORPUS may not be a home, or above one"
NOT_A_DOT_DIRECTORY = "ALR_DEMO_CORPUS may not be in a home's dot-directory"


@pytest.mark.parametrize("case, refusal", [
    ("home", NOT_A_HOME),
    ("home-dot-spelling", NOT_A_HOME),
    ("above-home", NOT_A_HOME),
    ("dot-claude", NOT_A_DOT_DIRECTORY),
    ("dot-claude-projects", NOT_A_DOT_DIRECTORY),
    ("dot-alr-emit", NOT_A_DOT_DIRECTORY),
    ("any-dot-directory", NOT_A_DOT_DIRECTORY),
    ("dot-via-dotdot", NOT_A_DOT_DIRECTORY),
    ("link-to-dot", NOT_A_DOT_DIRECTORY),
    ("real-home-dot", NOT_A_DOT_DIRECTORY),
])
def test_seed_refuses_a_home_or_its_dot_directories_before_reading_them(tmp_path, case, refusal):
    """ALR_DEMO_CORPUS is read-only input, but never a home itself, a directory above one
    (a home's files are in it), or a home's dot-directory (~/.claude holds your real
    transcripts, ~/.alr-emit your records): resolved first, then refused before setup
    is even checked. The real home is named only by a top-level path that does not
    exist, so nothing in it is touched."""
    env = _outer(tmp_path)
    home = _synthetic_home(env)
    corpus = {
        "home": str(home),
        "home-dot-spelling": f"{home}/.",
        "above-home": str(tmp_path / "outer"),
        "dot-claude": str(home / ".claude"),
        "dot-claude-projects": str(home / ".claude" / "projects"),
        "dot-alr-emit": str(home / ".alr-emit"),
        "any-dot-directory": str(home / ".other" / "sub"),
        "dot-via-dotdot": f"{home}/tmp/../.claude",
        "link-to-dot": str(tmp_path / "link"),
        "real-home-dot": os.path.join(_real_home(),
                                      f".alr-demo-no-such-corpus-{os.urandom(4).hex()}", "x"),
    }[case]
    if case == "link-to-dot":
        os.symlink(home / ".claude", corpus)
    env["ALR_DEMO_CORPUS"] = corpus
    outer_before = _tree(tmp_path / "outer")
    home_before = _home_top()
    proc = _run("./seed_corpus.sh", str(tmp_path / "demo"), env=env, cwd=tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert refusal in proc.stderr
    assert not (tmp_path / "demo").exists()
    assert _tree(tmp_path / "outer") == outer_before
    assert _home_top() == home_before
    if case == "real-home-dot":
        assert not os.path.lexists(os.path.dirname(corpus))


@pytest.mark.parametrize("case, after_the_guard", [
    ("plain-subdirectory", "run ./setup.sh first"),
    ("dot-directory-inside-a-plain-one", "run ./setup.sh first"),
    ("real-home-plain", "ALR_DEMO_CORPUS is not a directory"),
])
def test_seed_admits_a_plain_directory_under_a_home(tmp_path, case, after_the_guard):
    """A plain directory under a home, such as ~/tmp/corpus, gets past the guard: the
    seed then stops at the next check (no demo set up here, or no such directory).
    The real home is named only by a top-level path that does not exist."""
    env = _outer(tmp_path)
    home = _synthetic_home(env)
    if case == "plain-subdirectory":
        corpus = str(home / "tmp" / "corpus")
    elif case == "dot-directory-inside-a-plain-one":
        corpus = str(home / "tmp" / ".corpus")
        shutil.copytree(home / "tmp" / "corpus", corpus)
    else:
        corpus = os.path.join(_real_home(), f"alr-demo-no-such-corpus-{os.urandom(4).hex()}")
    env["ALR_DEMO_CORPUS"] = corpus
    outer_before = _tree(tmp_path / "outer")
    home_before = _home_top()
    target = tmp_path / "empty"
    target.mkdir()
    proc = _run("./seed_corpus.sh", str(target), env=env, cwd=tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "may not be" not in proc.stderr
    assert after_the_guard in proc.stderr
    assert list(target.iterdir()) == []
    assert _tree(tmp_path / "outer") == outer_before
    assert _home_top() == home_before
    if case == "real-home-plain":
        assert not os.path.lexists(corpus)


def test_seed_refuses_a_corpus_that_holds_a_symbolic_link(tmp_path):
    """A link inside an admitted corpus could lead the copy into a home's dot-directory:
    a corpus holding any symbolic link is refused before anything is copied."""
    env = _outer(tmp_path)
    home = _synthetic_home(env)
    os.symlink(home / ".claude" / "projects" / "private-project",
               home / "tmp" / "corpus" / "demo-project" / "leak")
    env["ALR_DEMO_CORPUS"] = str(home / "tmp" / "corpus")
    demo = tmp_path / "demo"
    demo.mkdir()
    (demo / ".alr-demo").write_text("", "utf-8")
    proc = _run("./seed_corpus.sh", str(demo), env=env, cwd=tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "ALR_DEMO_CORPUS may not hold a symbolic link" in proc.stderr
    assert sorted(p.name for p in demo.iterdir()) == [".alr-demo"]


def test_seed_mines_a_corpus_from_a_plain_directory_under_the_home_and_only_reads_it(tmp_path):
    """The whole path: a corpus under the caller's home (~/tmp/corpus) is copied into the
    demo and mined there; the home it came from, dot-directories and all, is left
    byte-for-byte as it was, and so is the real home's top level."""
    env = _outer(tmp_path)
    home = _synthetic_home(env)
    wheel = _wheel(tmp_path / "dist")
    demo = tmp_path / "demo"
    _ok(_run("./setup.sh", str(demo), "--wheel", str(wheel), "--python", sys.executable,
             env=env, cwd=tmp_path, timeout=600), "./setup.sh")
    env["ALR_DEMO_CORPUS"] = str(home / "tmp" / "corpus")
    outer_before = _tree(tmp_path / "outer")
    home_before = _home_top()
    _ok(_run("./seed_corpus.sh", str(demo), env=env, cwd=tmp_path), "./seed_corpus.sh")
    assert _tree(tmp_path / "outer") == outer_before, "the seed wrote into the home it read from"
    assert _home_top() == home_before
    assert _tree(demo / "corpus" / "project-1") == _tree(home / "tmp" / "corpus" / "demo-project")
    records = [json.loads(line) for line in
               (demo / "alr-home" / "records.jsonl").read_text("utf-8").splitlines() if line]
    assert records
    assert {r["agent_id"] for r in records if "agent_id" in r} == {"demo-dev"}
    assert "private" not in json.dumps(records)


# ------------------------------------------------------------- installs are offline

PROXY_VARIABLES = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                   "all_proxy", "ALL_PROXY")


def _run_quietly(argv: list[str]) -> str:
    """A short lookup command's stdout, or "" if it could not run: never raises."""
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return proc.stdout


def _owner_of_client_port(port: int) -> str:
    """Best effort, on Linux and macOS: the process (not this one) holding the client
    end of a loopback connection, named by lsof, with its command line and its
    parent's from ps. A missing lsof or ps, or one that fails, only says so."""
    if sys.platform not in ("darwin", "linux"):
        return "owner not looked up on this platform"
    lsof = shutil.which("lsof") or next(
        (p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.access(p, os.X_OK)), None)
    if lsof is None:
        return "owner unknown: no lsof"
    pids: list[str] = []
    for line in _run_quietly([lsof, "-nP", f"-iTCP:{port}", "-Fp"]).splitlines():
        if line.startswith("p") and line[1:] != str(os.getpid()) and line[1:] not in pids:
            pids.append(line[1:])
    if not pids:
        return "owner unknown: lsof named no other process"
    owners = []
    for pid in pids:
        ps = _run_quietly(["ps", "-o", "ppid=", "-o", "command=", "-p", pid]).strip()
        ppid, _, command = ps.partition(" ")
        parent = _run_quietly(["ps", "-o", "command=", "-p", ppid.strip()]).strip() if ppid else ""
        owners.append(f"pid {pid} {command.strip() or '?'} (parent pid {ppid or '?'} {parent or '?'})")
    return "; ".join(owners)


class _Recorder(http.server.BaseHTTPRequestHandler):
    """Answers every request 404 and keeps its request line: a package index and a
    proxy that only bear witness. Each request is attributed while its client still
    waits for the answer: the client's port and, where lsof can say, its process."""

    seen: ClassVar[list[str]] = []

    def _record(self) -> None:
        port = self.client_address[1]
        type(self).seen.append(f"{self.requestline} [client port {port}: "
                               f"{_owner_of_client_port(port)}]")
        self.send_error(404)

    do_GET = do_HEAD = do_POST = do_CONNECT = _record

    def log_message(self, format, *args):
        del format, args


def _setup_watched(tmp_path: Path, source: str, *,
                   first_on_path: Callable[[str], Path] | None = None,
                   ) -> tuple[subprocess.CompletedProcess[str], Path]:
    """./setup.sh run with every package index and proxy pip could use pointed at a
    local recorder (the recorder's URL is handed to first_on_path, whose directory
    goes first on the runner's own PATH). The run, and the demo directory."""
    pytest.importorskip("hatchling", reason="hatchling not installed; CI runs this")
    _Recorder.seen = []
    loopback = str(ipaddress.ip_address(socket.INADDR_LOOPBACK))
    server = http.server.ThreadingHTTPServer((loopback, 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://{loopback}:{server.server_address[1]}"
        env = _outer(tmp_path)
        for name in ("PIP_NO_INDEX", "PIP_FIND_LINKS", "PIP_EXTRA_INDEX_URL", "PIP_NO_BUILD_ISOLATION",
                     "NO_PROXY", "no_proxy", "RUSTUP_AUTO_INSTALL"):
            env.pop(name, None)
        env.update({name: url for name in PROXY_VARIABLES})
        env.update({"PIP_INDEX_URL": f"{url}/simple/", "PIP_CONFIG_FILE": os.devnull,
                    "PIP_RETRIES": "0", "PIP_TIMEOUT": "5"})
        if first_on_path is not None:
            env["PATH"] = os.pathsep.join([str(first_on_path(url)), env.get("PATH", "")])
        if source == "wheel":
            args = ["--wheel", str(_wheel(tmp_path / "dist"))]
        else:
            args = ["--checkout", str(ROOT)]
        demo = tmp_path / "demo"
        proc = _run("./setup.sh", str(demo), *args, "--python", sys.executable,
                    env=env, cwd=tmp_path, timeout=600)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
    return proc, demo


@pytest.mark.parametrize("source", ["wheel", "checkout"])
def test_setup_installs_offline_and_fetches_nothing(tmp_path, source):
    """./setup.sh installs from a local wheel, or builds one from the checkout with the
    build backend already installed, with pip's --no-index: no fetch is even tried.
    Every package index and proxy pip could use is a local recorder, and it must see
    no request. The scripts run on the runner's own PATH, so a tool on it that fetches
    for them (rustup's rustc, which pip runs for its User-Agent) fails this test."""
    proc, demo = _setup_watched(tmp_path, source)
    assert _Recorder.seen == [], f"./setup.sh --{source} tried to fetch: {_Recorder.seen}"
    _ok(proc, f"./setup.sh --{source}")
    assert (demo / "venv" / "bin" / "alr").is_file()


# A stand-in for rustup's rustc proxy with no toolchain installed: unless
# RUSTUP_AUTO_INSTALL is "0" it would install one, so it leaves a mark and asks the
# test's recorder (only through the proxy variable the test set, for a host that
# cannot resolve) for the toolchain.
FAKE_RUSTC = """\
#!{python} -IS
import os
import sys
import urllib.request

if os.environ.get("RUSTUP_AUTO_INSTALL") == "0":
    sys.stderr.write("error: auto-install is disabled\\n")
    sys.exit(1)
with open({mark!r}, "a") as mark:
    mark.write(f"rustc {{' '.join(sys.argv[1:])}} would install a toolchain\\n")
if os.environ.get("http_proxy") == {recorder!r}:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({{"http": {recorder!r}}}))
    try:
        opener.open("http://static.rust-lang.invalid/dist/channel-rust-stable.toml", timeout=2)
    except Exception:
        pass
sys.exit(1)
"""


def test_setup_keeps_rustup_from_installing_a_toolchain(tmp_path):
    """pip runs `rustc --version` for its User-Agent whenever a rustc is on PATH, even
    with --no-index: once inside `python -m venv` (ensurepip), once for the install.
    With HOME moved, rustup's proxy finds no toolchain and installs one unless
    RUSTUP_AUTO_INSTALL is "0", which every child the kit starts must carry."""
    mark = tmp_path / "rustc-ran"

    def fake_rustc(recorder: str) -> Path:
        shim = tmp_path / "fake-rust" / "rustc"
        shim.parent.mkdir()
        shim.write_text(FAKE_RUSTC.format(python=sys.executable, mark=str(mark),
                                          recorder=recorder))
        shim.chmod(0o755)
        return shim.parent

    proc, demo = _setup_watched(tmp_path, "wheel", first_on_path=fake_rustc)
    ran = mark.read_text() if mark.exists() else ""
    assert ran == "", f"./setup.sh let rustc install a toolchain:\n{ran}"
    assert _Recorder.seen == [], f"./setup.sh --wheel tried to fetch: {_Recorder.seen}"
    _ok(proc, "./setup.sh --wheel")
    assert (demo / "venv" / "bin" / "alr").is_file()


def test_every_pip_call_in_the_kit_is_offline():
    """Every pip call the scripts make carries --no-index, and no script asks pip to
    download anything."""
    calls = [(name, line) for name, text in _scripts().items() for line in text.splitlines()
             if re.search(r"-m pip\b|\bpip3? ", line) and not line.lstrip().startswith("#")]
    assert calls, "the kit installs alr-emit with pip"
    for name, line in calls:
        assert "--no-index" in line, f"{name}: {line.strip()}"
        assert not re.search(r"\bpip3?\s+download\b", line), f"{name}: {line.strip()}"


# --------------------------------------------------------------- the static check

# The one place a script may name the caller's or the user's own home.
REFUSAL_BLOCK = re.compile(r"^# ---- BEGIN home refusal -+\n.*?^# ---- END home refusal -+\n",
                           re.MULTILINE | re.DOTALL)
# The one inline program the kit may run outside the refusal: the resolver, pinned
# to exactly this text (it resolves its argument and nothing else).
RESOLVER = """\
demo_resolve() {
    python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}
"""
# Every way a script could reach a home other than the demo's own. The password
# database is banned in every form, not only in a call: `pwd` and `getpw*` are not
# written at all outside the refusal (the scripts find their own directory with
# $PWD), so `import pwd as P` with `P.getpwall()` is caught too.
HOME_REACH = {
    "the refusal's home variables": re.compile(r"DEMO_(USER|CALLER)_HOME"),
    "a tilde": re.compile(r"~"),
    "the password database": re.compile(r"getent|getpw\w*|dscl|\bpwd\b|/etc/passwd"),
    "a home lookup": re.compile(r"expanduser|Path\.home\b"),
    "the user id or name": re.compile(r"\$\(\s*id\b|`\s*id\b|\bwhoami\b|\$\{?(USER|LOGNAME)\b"),
    "an absolute home path": re.compile(r"/(home|Users|root)/"),
    "another home variable": re.compile(r"\b(USERPROFILE|HOMEPATH|HOMEDRIVE)\b"),
    "eval": re.compile(r"\beval\b"),
    # An aliased import hides which module a later line calls (`from pathlib import Path
    # as P` then `P.home()`), and a name built from strings or looked up at run time
    # (`__import__`, `importlib`, `getattr(`) hides it from this check altogether.
    "an aliased import of a home module": re.compile(
        r"\bimport\s+(?:[\w.]+\s*,\s*)*(?:pwd|pathlib|getpass|posixpath|ntpath|os(?:\.path)?)"
        r"\s+as\b"
        r"|\bfrom\s+(?:pwd|pathlib|getpass|posixpath|ntpath|os(?:\.path)?)\s+import\b[^\n]*\bas\b"),
    "a name resolved at run time": re.compile(r"__import__|\bimportlib\b|\bgetattr\s*\("),
    "an inline program": re.compile(r"(?i)\bpython[0-9.]*\b[^\n]*\s-[a-z]*c\b"
                                    r"|\b(perl|ruby|node|php|osascript)\b|<<"),
}
HOME_USE = re.compile(r"\$\{?HOME\b")
# The kit's Python helpers and its data files; with the scripts and the README they
# are everything in examples/demo, so a new file there must be added to the check.
HELPERS = ("hook_reply.py", "dated_plan.py")
DATA_FILES = ("plan.json", "plan_records.jsonl")


def _scripts() -> dict[str, str]:
    return {name: (DEMO / name).read_text("utf-8")
            for name in ("demo_env.sh", "./setup.sh", "./seed_corpus.sh", "./show.sh")}


def test_the_scripts_name_a_home_only_inside_the_home_refusal():
    scripts = _scripts()
    blocks = REFUSAL_BLOCK.findall(scripts["demo_env.sh"])
    assert len(blocks) == 1, "demo_env.sh has exactly one home refusal block"
    assert "demo_refuse_home_or_above" in blocks[0] and "demo_refuse_home_files" in blocks[0]
    assert scripts["demo_env.sh"].count(RESOLVER) == 1, "demo_resolve is exactly the pinned resolver"
    assert scripts["demo_env.sh"].count("demo_resolve()") == 1
    rest = REFUSAL_BLOCK.sub("", scripts["demo_env.sh"]).replace(RESOLVER, "")
    outside = dict(scripts, **{"demo_env.sh": rest})
    # Every file the kit runs or reads is checked: the scripts, the Python helpers and
    # the data files.
    kit = ["README.md", *HELPERS, *DATA_FILES, *(Path(name).name for name in scripts)]
    assert sorted(p.name for p in DEMO.iterdir()) == sorted(kit)
    for name in (*HELPERS, *DATA_FILES):
        outside[name] = (DEMO / name).read_text("utf-8")
    hits = [f"{name}:{n}: {what}"
            for name, text in outside.items()
            for n, line in enumerate(text.splitlines(), 1)
            for what, pattern in HOME_REACH.items() if pattern.search(line)]
    assert hits == []


def test_no_script_uses_home_before_demo_env_has_moved_it():
    for name, text in _scripts().items():
        if name == "demo_env.sh":
            text = REFUSAL_BLOCK.sub("", text)
            moved = text.index('export HOME="$DEMO_DIR/home"')
        else:
            moved = text.index('demo_env "${1:-}"')
        first = HOME_USE.search(text)
        assert first is None or first.start() > moved, f"{name} uses HOME before demo_env"
    assert re.search(r"(?m)^\s*demo_homes$", _scripts()["demo_env.sh"]), \
        "demo_env reads the homes (inside the refusal) before it moves HOME"


@pytest.mark.parametrize("line", [
    ': > "$DEMO_USER_HOME/.x"', 'cp a "$DEMO_CALLER_HOME/x"', "cat ~/.x",
    'h="$(getent passwd "$(id -u)" | cut -d: -f6)"', "cd /" + "home/someone/x", "eval cd x",
    # the password database through an alias, with no home variable named
    (': > "$(python3 -I -c \'import os, pwd as P; print([e.pw_dir for e in P.getpwall()'
     ' if e.pw_uid == os.getuid()][0])\')/.x"'),
    "import pwd as P", "P.getpwall()", "from pwd import getpwuid", "x = getpwnam(n)",
    "HERE=\"$(cd x && pwd)\"", "cut -d: -f6 /etc/passwd",
    "h=$(python3 -c 'print(1)')", "h=$(python3 -Ic 'print(1)')", '"$PYTHON" -c "print(1)"',
    "perl -e 'print 1'", "python3 - <<EOF", 'h="$(python3 -c "import os.path as p; p.expanduser(chr(126))")"',
])
def test_the_static_check_catches_a_reach_for_a_home(line):
    assert any(p.search(line) for p in HOME_REACH.values())


@pytest.mark.parametrize(("what", "line"), [
    # an aliased import of a home module
    ("an aliased import of a home module", "import pwd as P"),
    ("an aliased import of a home module", "from pwd import getpwuid as g"),
    ("an aliased import of a home module", "import os, pwd as P"),
    ("an aliased import of a home module", "from pathlib import Path as P"),
    ("an aliased import of a home module", "from os import path as p"),
    ("an aliased import of a home module", "import getpass as g"),
    # a name built from strings or resolved at run time
    ("a name resolved at run time", 'm = __import__("p" + "wd")'),
    ("a name resolved at run time", 'importlib.import_module("pw" + "d")'),
    ("a name resolved at run time", "from importlib import import_module"),
    ("a name resolved at run time", 'getattr(os, "get" + "pwuid")'),
    ("a name resolved at run time", 'x = getattr (m, "home")'),
], ids=lambda value: value[:24])
def test_the_static_check_refuses_an_alias_or_a_name_built_at_run_time(what, line):
    assert HOME_REACH[what].search(line), line


@pytest.mark.parametrize("line", [
    'HERE="$(cd "$(dirname "$0")" && printf \'%s\\n\' "$PWD")"',
    '"$DEMO_DIR/venv/bin/python" -m pip install --quiet --no-index --no-deps \\',
    '"$PYTHON" -m hatchling build -t wheel -d "$DIST"', '"$PYTHON" -m venv "$DEMO_DIR/venv"',
    "--checkout) CHECKOUT=\"$2\"; shift 2 ;;",
])
def test_the_static_check_lets_the_kit_s_own_lines_through(line):
    assert not any(p.search(line) for p in HOME_REACH.values())
