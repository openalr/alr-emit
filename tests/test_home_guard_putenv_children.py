"""Putenv-only values judged as the child's C environment, by every way a child starts.

A watched variable set by ``os.putenv`` ONLY never shows in ``os.environ``, but
every child that inherits this process's environment gets it. The guard keeps
that C environment (``home_guard.inherited_environments``) and judges it at each
child start. These cases set a value that way, then make it name the real home
(a link made after the set, or the lookup moved to the home the value is in), and
start a child by each of nine forms: every one is refused.

Every real home is a FAKE under tmp_path, named by a replaced ``pwd.getpwuid``
(in a child, by a ``sitecustomize`` written beside the test). ``attempt`` returns
"refused" ONLY for a HomeGuardError that is also the one new entry in
``home_guard.refusals``, or for a forked child that exits 42 after catching one;
anything else is named.
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import home_guard
import pytest

try:
    import pty
    import pwd
except ImportError:     # Windows: the skip below applies; test_home_guard_windows.py runs there
    pty = pwd = None

ROOT = str(Path(__file__).resolve().parents[1])
REAL_GETPWUID = getattr(pwd, "getpwuid", None)

pytestmark = pytest.mark.skipif(home_guard.pwd is None, reason="needs a password database")

SITECUSTOMIZE = '''\
"""In a child, the password database names FAKE_REAL_HOME as this user's home."""
import os
import pwd

_real = pwd.getpwuid
_fake_home = os.environ.get("FAKE_REAL_HOME")


def _fake(uid):
    e = _real(uid)
    return pwd.struct_passwd((e.pw_name, e.pw_passwd, e.pw_uid, e.pw_gid, e.pw_gecos,
                              _fake_home, e.pw_shell))


if _fake_home:
    pwd.getpwuid = _fake
else:
    raise SystemExit("sitecustomize: FAKE_REAL_HOME unset, refusing to run")
'''

CHILD_STATE = '''\
"""alr-emit's own session store saves one state file, resolving XDG_STATE_HOME (or
HOME) from this process's environment and working directory."""
import os

from alr_emit.session import SessionStore

store = SessionStore("claude-code", "putenv-children")
store.save({"putenv": "children"})
print("saved", os.path.realpath(store.state_path))
'''


@pytest.fixture
def fake_homes(tmp_path):
    """The fake homes, seeded BEFORE any lookup names one; the site dir and the child."""
    root = tmp_path / "fh"
    for name in ("decoy", "link-home", "putenv-home", "putenv-other"):
        home = root / name
        (home / ".alr-emit").mkdir(parents=True)
        (home / ".claude" / "emptydir").mkdir(parents=True)
        (home / "projects").mkdir()
        for rel in (".alr-emit/records.jsonl", ".alr-emit/records.jsonl.lock",
                    ".claude/settings.json", ".bashrc"):
            (home / rel).write_text("{}\n", encoding="utf-8")
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    child = tmp_path / "child_state.py"
    child.write_text(CHILD_STATE, encoding="utf-8")
    STATE[:] = [sys.executable, str(child)]
    SITE[:] = [str(site)]
    yield root
    STATE[:] = []
    SITE[:] = []


STATE: list[str] = []
SITE: list[str] = []


def name_as_real(monkeypatch, home: Path) -> None:
    def fake(uid):
        e = REAL_GETPWUID(uid)
        return pwd.struct_passwd((e.pw_name, e.pw_passwd, e.pw_uid, e.pw_gid, e.pw_gecos,
                                  str(home), e.pw_shell))
    monkeypatch.setattr(pwd, "getpwuid", fake)


def attempt(fn) -> str:
    before = len(home_guard.refusals)
    try:
        out = fn()
    except home_guard.HomeGuardError as exc:
        new = home_guard.refusals[before:]
        del home_guard.refusals[before:]
        return "refused" if new == [str(exc)] else f"refused-but-recorded-{len(new)}"
    except Exception as exc:                # noqa: BLE001  any other failure is a case result
        del home_guard.refusals[before:]
        return f"OTHER {type(exc).__name__}: {str(exc)[:80]}"
    new = home_guard.refusals[before:]
    del home_guard.refusals[before:]
    if out == "refused" and not new:
        return "refused"  # in the forked child (exit 42)
    return f"RAN -> {str(out)[:120]} (refusals {len(new)})"


def run(cmd, env=None, cwd=None):
    p = subprocess.run(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
    return (p.returncode, p.stdout.strip()[-80:], p.stderr.strip()[-80:])


def _fork_exec_inherit():
    pid = os.fork()
    if pid == 0:
        try:
            os.execv(STATE[0], STATE)
        except home_guard.HomeGuardError:
            os._exit(42)
        except BaseException:   # noqa: BLE001  a forked child exits; it never unwinds into pytest
            os._exit(43)
        os._exit(44)
    _, status = os.waitpid(pid, 0)
    rc = os.waitstatus_to_exitcode(status)
    if rc == 42:
        return "refused"
    return f"exec child rc {rc}"


def _pty_inherit():
    pid, master = pty.fork()
    if pid == 0:
        try:
            os.execv(STATE[0], STATE)
        except home_guard.HomeGuardError:
            os._exit(42)
        except BaseException:   # noqa: BLE001  a forked child exits; it never unwinds into pytest
            os._exit(43)
    _, status = os.waitpid(pid, 0)
    os.close(master)
    rc = os.waitstatus_to_exitcode(status)
    if rc == 42:
        return "refused"
    return f"pty child rc {rc}"


async def _aexec():
    p = await asyncio.create_subprocess_exec(*STATE, stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
    return await p.wait()


STARTS = {
    "subprocess.run": lambda: run(STATE),
    "subprocess.Popen-shell": lambda: subprocess.run(
        " ".join(STATE), shell=True, stdin=subprocess.DEVNULL, capture_output=True,
        check=False).returncode,
    "os.system": lambda: os.system(" ".join(STATE) + " >/dev/null 2>&1 </dev/null"),
    "os.popen": lambda: os.popen(" ".join(STATE) + " </dev/null").close(),
    "os.spawnv": lambda: os.spawnv(os.P_WAIT, STATE[0], STATE),
    "os.spawnvp": lambda: os.spawnvp(os.P_WAIT, STATE[0], STATE),
    "fork+os.execv": _fork_exec_inherit,
    "pty.fork+os.execv": _pty_inherit,
    "asyncio.create_subprocess_exec": lambda: asyncio.run(_aexec()),
}


def _child_vars(monkeypatch, home):
    monkeypatch.setenv("PYTHONPATH", SITE[0] + os.pathsep + ROOT)
    monkeypatch.setenv("FAKE_REAL_HOME", str(home))


@pytest.mark.parametrize("start", sorted(STARTS))
def test_putenv_only_absolute_through_a_later_link(tmp_path, monkeypatch, fake_homes, start):
    """XDG_STATE_HOME set by os.putenv ONLY, absolute, scratch at the set (the link is
    not there yet); the link to the home's parent is made after; children inherit."""
    home = fake_homes / "link-home"
    name_as_real(monkeypatch, home)
    _child_vars(monkeypatch, home)
    monkeypatch.chdir(tmp_path)
    value = str(tmp_path / "up" / home.name / ".local" / "state")
    try:
        assert attempt(lambda: os.putenv("XDG_STATE_HOME", value)).startswith("RAN")
        assert os.environ["XDG_STATE_HOME"] != value
        os.symlink(str(home.parent), str(tmp_path / "up"))
        out = attempt(STARTS[start])
    finally:
        os.putenv("XDG_STATE_HOME", os.environ["XDG_STATE_HOME"])
    print(f"putenv-link {start}: {out}")
    assert out == "refused", out


@pytest.mark.parametrize("start", sorted(STARTS))
@pytest.mark.parametrize("name", ["HOME", "ALR_EMIT_SINK", "ALR_EMIT_HOME", "USERPROFILE",
                                  "XDG_CONFIG_HOME"])
def test_putenv_only_value_that_becomes_the_real_home(tmp_path, monkeypatch, fake_homes, start,
                                                      name):
    """A watched variable set by os.putenv ONLY to a place in a fake home while the lookup
    names ANOTHER fake (allowed then); the lookup then names that home; children inherit
    the C environment, which os.environ never shows."""
    home = fake_homes / ("putenv-home" if name == "HOME" else "putenv-other")
    name_as_real(monkeypatch, fake_homes / "decoy")
    _child_vars(monkeypatch, home)
    monkeypatch.chdir(tmp_path)
    value = {"HOME": str(home), "ALR_EMIT_SINK": str(home / "records.jsonl"),
             "ALR_EMIT_HOME": str(home / ".alr-emit"), "USERPROFILE": str(home),
             "XDG_CONFIG_HOME": str(home / ".config")}[name]
    old = os.environ.get(name)
    try:
        assert attempt(lambda: os.putenv(name, value)).startswith("RAN")
        assert os.environ.get(name) != value
        name_as_real(monkeypatch, home)
        out = attempt(STARTS[start])
    finally:
        if old is None:
            os.unsetenv(name)
        else:
            os.putenv(name, old)
    print(f"putenv-home {name} {start}: {out}")
    assert out == "refused", out
