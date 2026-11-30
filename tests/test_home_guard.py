"""The test home guard (``home_guard``): no test, helper or script may reach the real home.

Every probe here builds a FAKE real home under tmp_path and makes the
password database name it (a replaced ``pwd.getpwuid``), in this process
or, for the runs that must fail, in a child process. No probe names or
touches the real user's home.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import home_guard
import pytest
import syslog_support as sup

from alr_emit import config, kit, paths, tags
from alr_emit.adapters import grok_tui
from alr_emit.viewer import cli, pricebook

try:
    import pwd
except ImportError:     # Windows: the skip below applies; test_home_guard_windows.py runs there
    pwd = None

TESTS = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS.parent
REAL_GETPWUID = getattr(pwd, "getpwuid", None)
MESSAGE = home_guard.GUARD_MESSAGE

pytestmark = pytest.mark.skipif(home_guard.pwd is None, reason="needs a password database")


def fake_entry(home: Path):
    def getpwuid(uid):
        e = REAL_GETPWUID(uid)
        return pwd.struct_passwd((e.pw_name, e.pw_passwd, e.pw_uid, e.pw_gid, e.pw_gecos,
                                  str(home), e.pw_shell))
    return getpwuid


@pytest.fixture
def name_real_home(tmp_path):
    """Makes the password database name a given directory as this user's home, for one
    test. The replaced lookup is undone when this fixture is torn down, and it depends
    on ``tmp_path``, so that happens BEFORE pytest removes the test's tmp_path (with
    ``tmp_path_retention_policy=failed``): the guard never sees that removal while a
    fake real home inside tmp_path is still named, and nothing is loosened meanwhile."""
    with pytest.MonkeyPatch.context() as patch:
        yield lambda home: patch.setattr(pwd, "getpwuid", fake_entry(home))


@pytest.fixture
def fake_real_home(tmp_path, name_real_home):
    """A directory the password database names as this user's home, in this process."""
    home = tmp_path / "fake-real-home"
    home.mkdir()
    name_real_home(home)
    return home


def snapshot(root: Path) -> dict[str, bytes | None]:
    return {p.relative_to(root).as_posix(): (None if p.is_dir() else p.read_bytes())
            for p in sorted(root.rglob("*"))}


# ------------------------------------------------------------------ the rule, in this process


def test_the_real_home_comes_from_the_password_database_never_from_home(fake_real_home,
                                                                         tmp_path):
    assert home_guard.real_home() == os.path.realpath(fake_real_home)
    elsewhere = str(tmp_path / "elsewhere")
    ok = {"HOME": elsewhere, "ALR_EMIT_HOME": elsewhere, "ALR_EMIT_SINK": elsewhere}
    assert home_guard.environment_problems(ok, require=True) == []
    assert home_guard.environment_problems({**ok, "HOME": str(fake_real_home)})[0] == (
        "HOME is the real home")


def refused_envs(real: Path, scratch: Path) -> dict[str, dict[str, str]]:
    base = {"HOME": str(scratch), "ALR_EMIT_HOME": str(scratch / "e"),
            "ALR_EMIT_SINK": str(scratch / "s.jsonl")}
    return {
        "home-is-the-real-home": {**base, "HOME": str(real)},
        "home-through-a-dot-path": {**base, "HOME": str(real / "x" / "..")},
        "home-inside-claude": {**base, "HOME": str(real / ".claude" / "h")},
        "emit-home-default": {**base, "ALR_EMIT_HOME": str(real / ".alr-emit")},
        "emit-home-under-it": {**base, "ALR_EMIT_HOME": str(real / ".alr-emit" / "x")},
        "sink-default": {**base, "ALR_EMIT_SINK": str(real / ".alr-emit" / "records.jsonl")},
        "sink-in-claude": {**base, "ALR_EMIT_SINK": str(real / ".claude" / "r.jsonl")},
        "sink-in-home-itself": {**base, "ALR_EMIT_SINK": str(real / "records.jsonl")},
        "xdg-config": {**base, "XDG_CONFIG_HOME": str(real / ".config")},
        "xdg-state": {**base, "XDG_STATE_HOME": str(real / ".local" / "state")},
        "log-dir-tilde": {**base, "HOME": str(real), "ALR_LOG_DIR": "~/.alr-emit"},
        "log-dir": {**base, "ALR_LOG_DIR": str(real / ".alr-emit")},
        "prices": {**base, "ALR_EMIT_PRICES_DIR": str(real / ".alr-emit" / "prices")},
        "grok": {**base, "GROK_HOME": str(real / ".grok")},
        "hermes": {**base, "HERMES_HOME": str(real / ".hermes")},
        "hermes-windows": {**base, "LOCALAPPDATA": str(real / "AppData" / "Local")},
        "home-unset": {k: v for k, v in base.items() if k != "HOME"},
        "userprofile-is-the-real-home": {**base, "USERPROFILE": str(real)},
        "userprofile-inside-alr-emit": {**base, "USERPROFILE": str(real / ".alr-emit" / "u")},
        "probe-plugin": {**base, "ALR_EMIT_PROBE_PLUGIN": str(real / ".hermes" / "plugins"
                                                             / "alr-emit")},
        "home-relative": {**base, "HOME": "."},
        "emit-home-relative": {**base, "ALR_EMIT_HOME": ".alr-emit"},
        "sink-relative": {**base, "ALR_EMIT_SINK": os.path.join(".alr-emit", "records.jsonl")},
        "userprofile-relative": {**base, "USERPROFILE": "u"},
    }


@pytest.mark.parametrize("case", sorted(refused_envs(Path("r"), Path("s"))))
def test_an_environment_reaching_the_real_home_is_refused(fake_real_home, tmp_path, case):
    env = refused_envs(fake_real_home, tmp_path / "scratch")[case]
    assert home_guard.environment_problems(env) != []
    with pytest.raises(home_guard.HomeGuardError, match=MESSAGE):
        _require(env)


def _require(env):
    before = len(home_guard.refusals)
    try:
        home_guard.require_scratch_environment(env)
    finally:
        del home_guard.refusals[before:]       # expected here; not a refusal of this test


@pytest.mark.parametrize("unset", home_guard.REQUIRED)
def test_a_helper_environment_must_set_all_three(tmp_path, unset):
    env = {"HOME": str(tmp_path), "ALR_EMIT_HOME": str(tmp_path), "ALR_EMIT_SINK": str(tmp_path)}
    del env[unset]
    with pytest.raises(home_guard.HomeGuardError, match=f"{unset} is not set"):
        _require(env)


@pytest.mark.parametrize("near", [".claude-backup", ".alr-emitter", ".grokx", ".hermes.old",
                                  ".config/openalr2", ".local/state", "tmp/scratch",
                                  "tmp/.alr-emit"])
def test_scratch_elsewhere_in_the_real_home_is_allowed(fake_real_home, near):
    """An operator's scratch lives in the real home: only the refused locations, the
    home itself and what is written directly in it are refused."""
    place = fake_real_home / near
    env = {"HOME": str(place / "h"), "ALR_EMIT_HOME": str(place / "e"),
           "ALR_EMIT_SINK": str(place / "s.jsonl")}
    assert home_guard.environment_problems(env, require=True) == []


def test_a_link_into_a_refused_location_is_refused(tmp_path, name_real_home):
    real = tmp_path / "fake-real-home"
    (real / ".alr-emit").mkdir(parents=True)
    link = tmp_path / "scratch-link"
    link.symlink_to(real / ".alr-emit")          # made before the lookup names the fake
    name_real_home(real)
    env = {"HOME": str(tmp_path / "h"), "ALR_EMIT_HOME": str(link),
           "ALR_EMIT_SINK": str(tmp_path / "s")}
    assert home_guard.environment_problems(env) == [
        f"ALR_EMIT_HOME resolves into {real / '.alr-emit'}"]


@pytest.mark.parametrize("name, rel", [("HOME", ""), ("ALR_EMIT_HOME", ".alr-emit"),
                                       ("ALR_EMIT_SINK", ".alr-emit/records.jsonl"),
                                       ("XDG_STATE_HOME", ".local/state"),
                                       ("USERPROFILE", ""),
                                       ("ALR_EMIT_PROBE_PLUGIN", ".hermes/plugins/alr-emit")])
def test_setting_a_variable_to_the_real_home_is_refused_at_the_call(fake_real_home,
                                                                    monkeypatch, name, rel):
    value = str(fake_real_home / rel) if rel else str(fake_real_home)
    before_value, before = os.environ.get(name), len(home_guard.refusals)
    try:
        with pytest.raises(home_guard.HomeGuardError, match=f"{MESSAGE}: setting {name}"):
            monkeypatch.setenv(name, value)
    finally:
        del home_guard.refusals[before:]       # expected here; not a refusal of this test
    assert os.environ.get(name) == before_value


@pytest.mark.parametrize("name", home_guard.ABSOLUTE)
def test_setting_a_variable_to_a_relative_path_is_refused_at_the_call(tmp_path, monkeypatch,
                                                                      name):
    """Never resolved against this process's working directory: a child would resolve
    it against its own."""
    monkeypatch.chdir(tmp_path)
    before_value, before = os.environ.get(name), len(home_guard.refusals)
    try:
        with pytest.raises(home_guard.HomeGuardError, match=f"setting {name}: {name} is relative"):
            monkeypatch.setenv(name, "scratch-dir")
    finally:
        del home_guard.refusals[before:]       # expected here; not a refusal of this test
    assert os.environ.get(name) == before_value


def test_unsetting_home_is_refused_at_the_call(monkeypatch):
    before_value, before = os.environ["HOME"], len(home_guard.refusals)
    try:
        with pytest.raises(home_guard.HomeGuardError, match="unsetting HOME"):
            monkeypatch.delenv("HOME")
    finally:
        del home_guard.refusals[before:]
    assert os.environ["HOME"] == before_value


def test_a_process_started_with_the_real_home_is_refused(fake_real_home):
    env = {"HOME": str(fake_real_home), "PATH": os.environ.get("PATH", "")}
    before = len(home_guard.refusals)
    try:
        with pytest.raises(home_guard.HomeGuardError, match=MESSAGE):
            subprocess.run([sys.executable, "--version"], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=60, check=False)
    finally:
        del home_guard.refusals[before:]       # expected here; not a refusal of this test


def test_the_refused_locations_are_what_alr_emit_and_its_installer_use(tmp_path, monkeypatch):
    """Both ways: every place alr-emit's own code builds under a home is in a refused
    location, and every refused location is one of those places."""
    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("ALR_EMIT_HOME", "ALR_EMIT_PRICES_DIR", "GROK_HOME", "ALR_EMIT_SINK",
                 "XDG_CONFIG_HOME", "XDG_STATE_HOME", "ALR_LOG_DIR"):
        monkeypatch.delenv(name, raising=False)
    env = {"HOME": str(home)}
    for rel in (".alr-tags", ".alr/config.toml", ".local/bin/hermes"):   # read only if present
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("", encoding="utf-8")
    places = [
        config.user_config_path(env), paths.state_root(env),
        config.record_file(config.load_config(None, env), env),
        tags._emit_home(os.environ), pricebook.prices_dir(), grok_tui.grok_home(),
        paths.kit_dir(home) / "state.json", paths.kit_dir(home) / "hermes-wheels",
        home / kit.GROK_HOOK_FILE,
        kit.hermes_dir(home, platform="linux"), kit.hermes_dir(home, platform="win32", env={}),
        kit.find_hermes(home / ".hermes", home, "linux", {"PATH": ""}),
        tags.project_file(str(home), env), config.project_config_path(str(home), env),
        *(c.path for name in ("claude-code", "grok") for c in kit.get(name).install(home).changes),
    ]
    rels = [rel for rel in home_guard.REAL_LOCATIONS]
    used = set()
    for place in places:
        assert place is not None
        inside = [rel for rel in rels if home_guard._within(str(place), str(home / rel))]
        assert inside, f"{place} is in no refused location"
        used.update(inside)
    assert used == set(rels)


# ------------------------------------------------------------------ every path judged absolute

# The record file, its lock and a .claude file are refused for any access; "planted",
# directly in the home, may be read but not written, so only there does a write-open
# differ from a read.
TARGETS = {"record": ".alr-emit/records.jsonl", "lock": ".alr-emit/records.jsonl.lock",
           "claude": ".claude/settings.json", "planted": "planted"}


def seed_real_home(home: Path, name_real_home) -> Path:
    """A fake real home holding a record file, its lock and a Claude Code settings file
    (each with an empty directory beside it), made BEFORE the lookup names it."""
    for rel in TARGETS.values():
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("{}\n", encoding="utf-8")
        (home / f"{rel}.empty").mkdir()
    name_real_home(home)
    return home


def home_snapshot(root: Path) -> dict[str, tuple]:
    """``snapshot`` of a fake real home, with each entry's mode and modification time
    (the root's too), read with the true lookup restored for the read (the guard
    refuses even listing a refused location while the lookup names it)."""
    found = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pwd, "getpwuid", REAL_GETPWUID)
        for p in [root, *sorted(root.rglob("*"))]:
            st = p.lstat()
            if stat.S_ISREG(st.st_mode):
                content = p.read_bytes()
            elif stat.S_ISLNK(st.st_mode):
                content = os.readlink(p)
            else:                                   # a directory, or a FIFO never read
                content = None
            found[p.relative_to(root).as_posix()] = (st.st_mode, st.st_mtime_ns, content)
    return found


def _no_readlink(*args, **kwargs):
    raise OSError("no /proc/self/fd here")


# The guard's own fd resolver on this host (home_guard._fd_path): /proc/self/fd on
# Linux, fcntl's F_GETPATH on macOS; None elsewhere, where every real dir_fd is refused.
FD_RESOLVER = ("/proc/self/fd" if sys.platform.startswith("linux")
               and os.path.isdir("/proc/self/fd")
               else "F_GETPATH" if sys.platform == "darwin"
               and hasattr(home_guard.fcntl, "F_GETPATH")
               else None)


def make_fds_unresolvable(patch) -> None:
    """Take the guard's fd resolver away on this host: reading /proc/self/fd fails
    (Linux), and so does F_GETPATH (macOS), as they do for a pipe or a socket."""
    patch.setattr(os, "readlink", _no_readlink)
    patch.setattr(home_guard, "fcntl", FakeDarwinFcntl(OSError("F_GETPATH failed")),
                  raising=False)


def refused(action) -> str:
    """Run ``action``, which the guard must refuse; the refusal is expected here."""
    before = len(home_guard.refusals)
    try:
        with pytest.raises(home_guard.HomeGuardError, match=MESSAGE) as caught:
            action()
    finally:
        del home_guard.refusals[before:]       # expected here; not a refusal of this test
    return str(caught.value)


def _os_open(flag):
    def run(t, s):
        os.close(os.open(t, flag, 0o644))
    return run


def _open(mode):
    return lambda t, s: open(t, mode).close()


def _path_open(mode):
    return lambda t, s: Path(t).open(mode).close()


WRITES = {
    "os.remove": lambda t, s: os.remove(t),
    "Path.unlink": lambda t, s: Path(t).unlink(),
    "os.mkdir": lambda t, s: os.mkdir(t + ".d"),
    "Path.mkdir": lambda t, s: Path(t + ".d").mkdir(),
    "os.rmdir": lambda t, s: os.rmdir(t + ".empty"),
    "os.rename-from": lambda t, s: os.rename(t, "moved"),
    "os.rename-to": lambda t, s: os.rename(s, t),
    **{f"os.open-{name}": _os_open(getattr(os, name))
       for name in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND")},
    **{f"open-{mode}": _open(mode) for mode in ("w", "a", "x", "r+")},
    **{f"Path.open-{mode}": _path_open(mode) for mode in ("w", "a", "x", "r+")},
    "Path.write_text": lambda t, s: Path(t).write_text("x", encoding="utf-8"),
    "Path.write_bytes": lambda t, s: Path(t).write_bytes(b"x"),
}


@pytest.mark.parametrize("target", sorted(TARGETS))
@pytest.mark.parametrize("write", sorted(WRITES))
def test_a_relative_write_with_the_cwd_in_the_real_home_is_refused(tmp_path, monkeypatch,
                                                                   name_real_home, write, target):
    """A relative path joins the working directory before it is judged, so
    with the cwd in the real home a relative remove, mkdir, rmdir, rename or write-open
    of the record file, its lock or a .claude file is refused before any byte changes."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "f").write_text("scratch\n", encoding="utf-8")
    before = home_snapshot(home)
    monkeypatch.chdir(home)
    refused(lambda: WRITES[write](TARGETS[target], str(scratch / "f")))
    assert home_snapshot(home) == before


def test_a_relative_path_climbing_into_the_real_home_is_refused(tmp_path, monkeypatch,
                                                                name_real_home):
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    before = home_snapshot(home)
    monkeypatch.chdir(scratch)
    climb = os.path.join("..", "fake-real-home")
    refused(lambda: os.remove(os.path.join(climb, TARGETS["record"])))
    refused(lambda: os.mkdir(os.path.join(climb, ".claude", "new")))
    assert home_snapshot(home) == before


def linked_real_home(root: Path, name_real_home) -> Path:
    """A fake real home ``root/user`` whose .claude and .alr-emit are symbolic links
    to directories beside it (a dotfile manager's layout), seeded like
    ``seed_real_home``, then named by the lookup. Returns the home."""
    home = root / "user"
    home.mkdir(parents=True)
    for name in (".claude", ".alr-emit"):
        target = root / f"{name[1:]}-target"
        target.mkdir()
        (home / name).symlink_to(os.path.join("..", target.name))
    for rel in TARGETS.values():
        (home / rel).write_text("{}\n", encoding="utf-8")
        (home / f"{rel}.empty").mkdir()
    name_real_home(home)
    return home


@pytest.mark.parametrize("target", sorted(TARGETS))
@pytest.mark.parametrize("write", sorted(WRITES))
def test_a_write_through_a_link_to_an_ancestor_of_the_real_home_is_refused(
        tmp_path, monkeypatch, name_real_home, write, target):
    """The refused locations are judged resolved too. With the real
    .claude (and .alr-emit) a link elsewhere, a link to an ANCESTOR of the home reaches
    them by a path that is neither under the home as written nor, resolved, under
    the locations as built; each write form through it is refused."""
    root = tmp_path / "fakeL"
    home = linked_real_home(root, name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "f").write_text("scratch\n", encoding="utf-8")
    monkeypatch.chdir(scratch)
    up = tmp_path / "up"
    os.symlink(str(root), str(up))         # allowed: an ancestor is no refused location
    before = home_snapshot(root)
    via = str(up / home.name / TARGETS[target])
    refused(lambda: WRITES[write](via, str(scratch / "f")))
    assert home_snapshot(root) == before


READS = {
    "os.open-O_RDONLY": lambda t: os.close(os.open(t, os.O_RDONLY)),
    "open-r": lambda t: open(t).close(),
    "Path.open-r": lambda t: Path(t).open("r").close(),
    "Path.read_text": lambda t: Path(t).read_text(encoding="utf-8"),
    "Path.read_bytes": lambda t: Path(t).read_bytes(),
}


@pytest.mark.parametrize("via", ["relative", "through-a-link-to-an-ancestor"])
@pytest.mark.parametrize("read", sorted(READS))
def test_a_read_directly_in_the_real_home_is_allowed(tmp_path, monkeypatch, name_real_home,
                                                     read, via):
    """The control for the write forms on "planted": the same file, reached the same
    way, may be read; only opening it to write is refused."""
    root = tmp_path / "fakeL"
    home = linked_real_home(root, name_real_home)
    if via == "relative":
        monkeypatch.chdir(home)
        target = TARGETS["planted"]
    else:
        up = tmp_path / "up"
        os.symlink(str(root), str(up))
        target = str(up / home.name / TARGETS["planted"])
    before = home_snapshot(root)
    READS[read](target)
    assert home_snapshot(root) == before


DIR_FD_WRITES = {
    "mkdir-in-alr-emit": lambda fd: os.mkdir(".alr-emit/new", dir_fd=fd),
    "mkdir-in-claude": lambda fd: os.mkdir(".claude/new", dir_fd=fd),
    "mkdir-in-the-home": lambda fd: os.mkdir("planted", dir_fd=fd),
    "remove-record": lambda fd: os.remove(TARGETS["record"], dir_fd=fd),
    "rmdir-in-claude": lambda fd: os.rmdir(TARGETS["claude"] + ".empty", dir_fd=fd),
    "rename": lambda fd: os.rename(TARGETS["lock"], "moved", src_dir_fd=fd, dst_dir_fd=fd),
    "os.open-create": lambda fd: os.close(os.open(".alr-emit/new.jsonl",
                                                  os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=fd)),
    "os.open-append": lambda fd: os.close(os.open(TARGETS["record"], os.O_WRONLY | os.O_APPEND,
                                                  dir_fd=fd)),
}


@pytest.mark.skipif(FD_RESOLVER is None, reason="a dir_fd resolves via /proc/self/fd (Linux) "
                    "or F_GETPATH (macOS) only")
@pytest.mark.parametrize("write", sorted(DIR_FD_WRITES))
def test_a_dir_fd_relative_write_into_the_real_home_is_refused(tmp_path, monkeypatch,
                                                               name_real_home, write):
    """A real dir_fd resolves through /proc/self/fd (Linux) or F_GETPATH (macOS), not
    the working directory: an fd opened read-only on the real home (allowed) and then
    used as the dir_fd of a write lands in the real home, so it is refused."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.chdir(scratch)
    before = home_snapshot(home)
    fd = os.open(str(home), os.O_RDONLY)
    try:
        refused(lambda: DIR_FD_WRITES[write](fd))
    finally:
        os.close(fd)
    assert home_snapshot(home) == before


def test_a_dir_fd_the_guard_cannot_resolve_is_refused(tmp_path, monkeypatch, name_real_home):
    """Fail closed: where the directory of a dir_fd cannot be read, even a write into
    scratch is refused; with it readable the same write goes through."""
    seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    fd = os.open(str(scratch), os.O_RDONLY)
    try:
        if FD_RESOLVER is not None:
            os.mkdir("allowed", dir_fd=fd)
            assert (scratch / "allowed").is_dir()
        with monkeypatch.context() as patch:
            make_fds_unresolvable(patch)
            assert "cannot be resolved" in refused(lambda: os.mkdir("refused", dir_fd=fd))
    finally:
        os.close(fd)
    assert not (scratch / "refused").exists()
    # An os.open that did not come through the guard's wrapper (a reference taken
    # before install) leaves its dir_fd unknown: a relative path is refused.
    monkeypatch.chdir(scratch)
    assert "cannot be known" in refused(
        lambda: home_guard._os_open("unknown", os.O_WRONLY | os.O_CREAT, 0o644))
    assert not (scratch / "unknown").exists()


class FakeDarwinFcntl:
    """Stands in for macOS's fcntl: F_GETPATH answers ``answer`` NUL-padded to the
    buffer's length (as macOS does), or raises; every call is kept."""

    F_GETPATH = 50

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def fcntl(self, fd, cmd, arg):
        self.calls.append((fd, cmd, arg))
        if isinstance(self.answer, Exception):
            raise self.answer
        raw = os.fsencode(self.answer)
        return raw + b"\0" * (len(arg) - len(raw))


def as_platform(monkeypatch, platform: str, fake):
    """Run one action as if on ``platform`` with ``fake`` as the guard's fcntl."""
    def run(action):
        with monkeypatch.context() as patch:
            patch.setattr(home_guard, "fcntl", fake, raising=False)
            patch.setattr(sys, "platform", platform)
            return action()
    return run


def test_on_darwin_a_dir_fd_resolved_into_the_real_home_is_refused(tmp_path, monkeypatch,
                                                                   name_real_home):
    """Off Linux the dir_fd is resolved with F_GETPATH: when it names the real home,
    a write relative to it is refused (the fd here is open on scratch, so had /proc
    been read instead, the write would have been allowed)."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    before = home_snapshot(home)
    fake = FakeDarwinFcntl(str(home))
    fd = os.open(str(scratch), os.O_RDONLY)
    try:
        darwin = as_platform(monkeypatch, "darwin", fake)
        message = refused(lambda: darwin(lambda: os.mkdir(".claude-new", dir_fd=fd)))
        assert f"is in {home}" in message
        refused(lambda: darwin(lambda: os.mkdir(".alr-emit/new", dir_fd=fd)))
    finally:
        os.close(fd)
    assert fake.calls and all(call == (fd, fake.F_GETPATH, bytes(1024))
                              for call in fake.calls)
    assert home_snapshot(home) == before
    assert not (scratch / ".claude-new").exists() and not (scratch / ".alr-emit").exists()


def test_on_darwin_a_dir_fd_resolved_into_scratch_is_allowed(tmp_path, monkeypatch,
                                                             name_real_home):
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    before = home_snapshot(home)
    fake = FakeDarwinFcntl(str(scratch))
    fd = os.open(str(scratch), os.O_RDONLY)
    try:
        as_platform(monkeypatch, "darwin", fake)(lambda: os.mkdir("made", dir_fd=fd))
    finally:
        os.close(fd)
    assert (scratch / "made").is_dir()
    assert home_snapshot(home) == before


@pytest.mark.parametrize("platform, answer", [("darwin", OSError("F_GETPATH failed")),
                                              ("darwin", ""),
                                              ("sunos5", "unused")])
def test_off_linux_an_unresolvable_dir_fd_is_still_refused(tmp_path, monkeypatch,
                                                            name_real_home, platform, answer):
    """Fail closed: F_GETPATH failing or answering nothing, or a platform with
    neither resolver, refuses even a write into scratch."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    before = home_snapshot(home)
    fd = os.open(str(scratch), os.O_RDONLY)
    try:
        run = as_platform(monkeypatch, platform, FakeDarwinFcntl(answer))
        assert "cannot be resolved" in refused(lambda: run(lambda: os.mkdir("x", dir_fd=fd)))
    finally:
        os.close(fd)
    assert not (scratch / "x").exists()
    assert home_snapshot(home) == before


# ------------------------------------------------------------------ creates with no audit event

NODES = {
    "os.mkfifo": lambda path, dir_fd=None: os.mkfifo(path, dir_fd=dir_fd),
    "os.mknod": lambda path, dir_fd=None: os.mknod(path, 0o600 | stat.S_IFIFO, dir_fd=dir_fd),
}
NODE_PLACES = {
    "relative-in-alr-emit": lambda home, fd: (os.path.join(".alr-emit", "node"), None),
    "absolute-in-claude": lambda home, fd: (str(home / ".claude" / "node"), None),
    "directly-in-the-home": lambda home, fd: (str(home / "node"), None),
    "dir_fd-on-the-home": lambda home, fd: ("node", fd),
}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
@pytest.mark.parametrize("place", sorted(NODE_PLACES))
@pytest.mark.parametrize("make", sorted(NODES))
def test_a_fifo_or_node_made_in_the_real_home_is_refused(tmp_path, monkeypatch, name_real_home,
                                                         make, place):
    """os.mkfifo and os.mknod raise no audit event; the guard wraps them, so each is
    judged as a create: refused in a refused location or directly in the home."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    before = home_snapshot(home)
    monkeypatch.chdir(home)
    fd = os.open(str(home), os.O_RDONLY)
    try:
        path, dir_fd = NODE_PLACES[place](home, fd)
        assert f"{make} " in refused(lambda: NODES[make](path, dir_fd=dir_fd))
    finally:
        os.close(fd)
    assert home_snapshot(home) == before


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
@pytest.mark.parametrize("make", sorted(NODES))
def test_a_fifo_or_node_made_in_scratch_is_allowed(tmp_path, monkeypatch, name_real_home, make):
    seed_real_home(tmp_path / "fake-real-home", name_real_home)
    monkeypatch.chdir(tmp_path)
    NODES[make]("node")
    assert stat.S_ISFIFO((tmp_path / "node").lstat().st_mode)


# ------------------------------------------------------------------ changes through a file descriptor

# Each entry only where os has the function (Windows has no fchmod, fchown or chown),
# so this module imports there and its password-database mark applies.
FD_CHANGES = {name: change for name, change in (
    ("os.fchmod", (getattr(os, "fchmod", None), lambda fd: os.fchmod(fd, 0o600))),
    ("os.chmod-fd", (os.chmod, lambda fd: os.chmod(fd, 0o600))),
    ("os.fchown", (getattr(os, "fchown", None), lambda fd: os.fchown(fd, -1, -1))),
    ("os.chown-fd", (getattr(os, "chown", None), lambda fd: os.chown(fd, -1, -1))),
    ("os.ftruncate", (os.ftruncate, lambda fd: os.ftruncate(fd, 0))),
    ("os.truncate-fd", (os.truncate, lambda fd: os.truncate(fd, 0))),
    ("os.utime-fd", (os.utime, lambda fd: os.utime(fd, (0, 0)))),
) if change[0] is not None}
FD_TARGETS = {"file-directly-in-the-home": ".profile", "record": TARGETS["record"],
              "the-home": "."}


def _needs_fd_support(change: str) -> None:
    fn = FD_CHANGES[change][0]
    if fn not in (os.fchmod, os.fchown, os.ftruncate) and fn not in os.supports_fd:
        pytest.skip(f"{change}: this platform takes no fd there")


@pytest.mark.parametrize("target", sorted(FD_TARGETS))
@pytest.mark.parametrize("change", sorted(FD_CHANGES))
def test_a_change_through_a_read_only_fd_on_the_real_home_is_refused(
        tmp_path, name_real_home, change, target):
    """Opening a file directly in the real home (or the home itself) read-only is
    allowed; a change made through that fd is judged as a write to the file it is open
    on, and refused before it lands. The record file, which may not even be opened,
    is reached by an fd opened before the lookup named the home."""
    _needs_fd_support(change)
    root = tmp_path / "fake-real-home"
    root.mkdir()
    (root / ".profile").write_text("# a shell profile\n", encoding="utf-8")
    home = seed_real_home(root, name_real_home)
    before = home_snapshot(home)
    with pytest.MonkeyPatch.context() as patch:
        if target == "record":
            patch.setattr(pwd, "getpwuid", REAL_GETPWUID)
        fd = os.open(str(home / FD_TARGETS[target]), os.O_RDONLY)
    try:
        assert f"fd {fd} " in refused(lambda: FD_CHANGES[change][1](fd))
    finally:
        os.close(fd)
    assert home_snapshot(home) == before


def _pipe_fd(monkeypatch, scratch: Path):
    read, write = os.pipe()
    os.close(write)
    return read


def _scratch_fd_unreadable(monkeypatch, scratch: Path):
    make_fds_unresolvable(monkeypatch)          # no /proc/self/fd, and no F_GETPATH
    return os.open(str(scratch / "f"), os.O_RDONLY)


def _scratch_fd_other_platform(monkeypatch, scratch: Path):
    monkeypatch.setattr(sys, "platform", "sunos5")
    return os.open(str(scratch / "f"), os.O_RDONLY)


UNRESOLVABLE = {"a-pipe": _pipe_fd, "no-proc": _scratch_fd_unreadable,
                "no-resolver-on-this-platform": _scratch_fd_other_platform}


@pytest.mark.parametrize("how", sorted(UNRESOLVABLE))
@pytest.mark.parametrize("change", ["os.fchmod", "os.ftruncate", "os.utime-fd"])
def test_a_change_through_an_fd_the_guard_cannot_resolve_is_refused(tmp_path, monkeypatch,
                                                                     name_real_home, change,
                                                                     how):
    """Fail closed: where the file of an fd cannot be read, the change is refused even
    in scratch; with it readable the same change goes through."""
    _needs_fd_support(change)
    seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "f").write_text("scratch\n", encoding="utf-8")
    mode = (scratch / "f").stat().st_mode
    if how != "a-pipe" and FD_RESOLVER is not None:
        fd = os.open(str(scratch / "f"), os.O_RDONLY)
        try:
            FD_CHANGES["os.fchmod"][1](fd)              # resolvable: allowed
        finally:
            os.close(fd)
        os.chmod(scratch / "f", mode)
    with monkeypatch.context() as patch:
        fd = UNRESOLVABLE[how](patch, scratch)
        try:
            assert "cannot be resolved" in refused(lambda: FD_CHANGES[change][1](fd))
        finally:
            os.close(fd)
    assert (scratch / "f").read_text(encoding="utf-8") == "scratch\n"
    assert (scratch / "f").stat().st_mode == mode


# ------------------------------------------------------------------ every child-process start

CHILD_ALR = '''\
"""alr with this argv, in a process whose password database names {fake!r} as the
real home (a replaced lookup): started unguarded, it would install there."""
import pwd
import shutil
import sys

sys.path.insert(0, {package!r})
_real = pwd.getpwuid


def _fake(uid):
    e = _real(uid)
    return pwd.struct_passwd((e.pw_name, e.pw_passwd, e.pw_uid, e.pw_gid, e.pw_gecos,
                              {fake!r}, e.pw_shell))


pwd.getpwuid = _fake
from alr_emit.viewer import cli  # noqa: E402

sys.exit(cli.main(sys.argv[1:]))
'''


def child_alr(tmp_path: Path, home: Path) -> list[str]:
    """The argv start of ``alr`` run with -I (it reads no PYTHON* variable) and -B."""
    script = tmp_path / "child_alr.py"
    script.write_text(CHILD_ALR.format(fake=str(home), package=str(PACKAGE_ROOT)),
                      encoding="utf-8")
    return [sys.executable, "-I", "-B", str(script)]


def scratch_env(scratch: Path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "HOME": str(scratch / "h"),
            "ALR_EMIT_HOME": str(scratch / "e"), "ALR_EMIT_SINK": str(scratch / "s.jsonl")}


def _wait(pid: int) -> int:
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


START_ENVS = {
    "path-only": lambda s: {"PATH": os.environ.get("PATH", "")},
    "no-home": lambda s: {k: v for k, v in scratch_env(s).items() if k != "HOME"},
    "no-alr-emit-home": lambda s: {k: v for k, v in scratch_env(s).items()
                                   if k != "ALR_EMIT_HOME"},
    "no-alr-emit-sink": lambda s: {k: v for k, v in scratch_env(s).items()
                                   if k != "ALR_EMIT_SINK"},
}
STARTS = {
    "subprocess.run": lambda argv, env: subprocess.run(
        argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
        check=False).returncode,
    "os.posix_spawn": lambda argv, env: _wait(os.posix_spawn(argv[0], argv, env)),
    "os.posix_spawnp": lambda argv, env: _wait(os.posix_spawnp(argv[0], argv, env)),
    "os.spawnve": lambda argv, env: os.spawnve(os.P_WAIT, argv[0], argv, env),
}


@pytest.mark.parametrize("env_case", sorted(START_ENVS))
@pytest.mark.parametrize("start", sorted(STARTS))
def test_a_child_with_an_explicit_environment_missing_a_scratch_variable_is_refused(
        tmp_path, name_real_home, start, env_case):
    """``alr install claude-code`` / ``install grok`` started with an explicit
    environment lacking HOME, ALR_EMIT_HOME or ALR_EMIT_SINK (a child without HOME takes
    its home from the password database: the real home) is refused before it starts."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    which = "grok" if "spawn" in start else "claude-code"
    argv = child_alr(tmp_path, home) + ["install", which, "--yes"]
    before = home_snapshot(home)
    message = refused(lambda: STARTS[start](argv, START_ENVS[env_case](tmp_path / "scratch")))
    assert "starting a process" in message and "is not set" in message
    assert home_snapshot(home) == before


@pytest.mark.parametrize("start", sorted(STARTS))
def test_a_child_with_a_full_scratch_environment_still_runs(tmp_path, name_real_home, start):
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    before = home_snapshot(home)
    assert STARTS[start](argv, scratch_env(tmp_path / "scratch")) == 0
    assert (tmp_path / "scratch" / "h" / ".grok" / "hooks" / "alr-emit.json").is_file()
    assert home_snapshot(home) == before


@pytest.mark.parametrize("name, rel", [("USERPROFILE", ""),
                                       ("ALR_EMIT_PROBE_PLUGIN", ".hermes/plugins/alr-emit")])
def test_a_child_given_userprofile_or_the_probe_plugin_in_the_real_home_is_refused(
        tmp_path, name_real_home, name, rel):
    """USERPROFILE (alr-emit's home when HOME is unset) and
    ALR_EMIT_PROBE_PLUGIN are watched variables, in a child's environment too."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    env = {**scratch_env(tmp_path / "scratch"), name: str(home / rel) if rel else str(home)}
    before = home_snapshot(home)
    assert f"{name} " in refused(lambda: STARTS["subprocess.run"](argv, env))
    assert home_snapshot(home) == before


EXEC_PROBE = '''\
import os
import sys

import fake_lookup  # noqa: F401
import home_guard

home_guard.install()
try:
    os.execve(sys.argv[1], sys.argv[1:], {"PATH": os.environ.get("PATH", "")})
except home_guard.HomeGuardError as exc:
    print("refused:", exc)
    sys.exit(42)
'''


def test_an_exec_with_an_environment_missing_home_is_refused(tmp_path):
    """os.exec*: run in a guarded child (an exec would replace this process)."""
    run, fake = tmp_path / "run", tmp_path / "fake-real-home"
    run.mkdir()
    fake.mkdir()
    (run / "exec_probe.py").write_text(EXEC_PROBE, encoding="utf-8")
    (run / "fake_lookup.py").write_text(FAKE_LOOKUP, encoding="utf-8")
    argv = child_alr(tmp_path, fake) + ["install", "claude-code", "--yes"]
    env = dict(os.environ, FAKE_REAL_HOME=str(fake), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([str(run), str(TESTS), str(PACKAGE_ROOT)]))
    proc = subprocess.run([sys.executable, str(run / "exec_probe.py"), *argv], cwd=run, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                          check=False)
    assert proc.returncode == 42, proc.stdout + proc.stderr
    assert "starting a process (os.exec): HOME is not set" in proc.stdout
    assert snapshot(fake) == {}


# ------------------------------------------------------------------ a child's working directory

def relative_env() -> dict[str, str]:
    """The three variables relative: a child resolves them against ITS working directory."""
    return {"PATH": os.environ.get("PATH", ""), "HOME": ".", "ALR_EMIT_HOME": ".alr-emit",
            "ALR_EMIT_SINK": os.path.join(".alr-emit", "records.jsonl")}


def start_in(start: str, argv: list[str], env, cwd: Path, monkeypatch) -> int:
    """Start ``argv`` with ``env`` in ``cwd``: Popen's ``cwd=``; every other start runs
    in this process's working directory, so it moves there first."""
    if start == "subprocess.run":
        return subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120, check=False).returncode
    monkeypatch.chdir(cwd)
    if start == "os.system":
        assert env is None                      # os.system's child inherits
        return os.waitstatus_to_exitcode(os.system(shlex.join(argv)))
    return STARTS[start](argv, env)


@pytest.mark.parametrize("start", sorted(STARTS))
def test_a_child_with_relative_variables_and_its_cwd_in_the_real_home_is_refused(
        tmp_path, monkeypatch, name_real_home, start):
    """``alr install claude-code`` with HOME, ALR_EMIT_HOME and ALR_EMIT_SINK relative,
    started in the real home, would install the kit there; it is refused before it
    starts."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    argv = child_alr(tmp_path, home) + ["install", "claude-code", "--yes"]
    before = home_snapshot(home)
    message = refused(lambda: start_in(start, argv, relative_env(), home, monkeypatch))
    assert "starting a process" in message
    assert home_snapshot(home) == before


@pytest.mark.parametrize("name", home_guard.ABSOLUTE)
def test_a_child_given_a_relative_variable_is_refused_even_in_scratch(tmp_path, name_real_home,
                                                                      name):
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    env = {**scratch_env(scratch), name: "rel"}
    before = home_snapshot(home)
    message = refused(lambda: subprocess.run(argv, env=env, cwd=scratch,
                                             stdin=subprocess.DEVNULL, capture_output=True,
                                             timeout=120, check=False))
    assert f"starting a process (subprocess.Popen): {name} is relative" in message
    assert home_snapshot(home) == before
    assert not (scratch / "rel").exists()


CONTROL = {"nul": "\0", "newline": "\n", "carriage-return": "\r", "tab": "\t",
           "escape": "\x1b", "delete": "\x7f", "c1-next-line": "\x85"}


def control_value(name: str, home: Path, scratch: Path, char: str) -> str:
    """``name`` set to the place a control character hides: the home itself for HOME
    (HOME=<home> plus a newline once passed, plus a NUL raised a bare ValueError), else a
    scratch place."""
    return {"HOME": str(home), "XDG_STATE_HOME": str(scratch / "state"),
            "ALR_EMIT_SINK": str(scratch / "s.jsonl")}[name] + char


def recorded_refusal(action) -> str:
    """Run ``action``: it must raise HomeGuardError (never a bare ValueError) and keep
    exactly that one refusal in ``refusals``."""
    before = len(home_guard.refusals)
    try:
        with pytest.raises(home_guard.HomeGuardError, match=MESSAGE) as caught:
            action()
        assert home_guard.refusals[before:] == [str(caught.value)]
    finally:
        del home_guard.refusals[before:]       # expected here; not a refusal of this test
    return str(caught.value)


@pytest.mark.parametrize("char", sorted(CONTROL))
@pytest.mark.parametrize("name", ["HOME", "XDG_STATE_HOME", "ALR_EMIT_SINK"])
def test_a_child_given_a_value_with_a_control_character_is_refused(tmp_path, name_real_home,
                                                                    name, char):
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    env = {**scratch_env(scratch), name: control_value(name, home, scratch, CONTROL[char])}
    assert home_guard.environment_problems(env)[0].startswith(
        f"{name} carries a control character")
    before = home_snapshot(home)
    message = recorded_refusal(lambda: subprocess.run(
        argv, env=env, cwd=scratch, stdin=subprocess.DEVNULL, capture_output=True,
        timeout=120, check=False))
    assert f"starting a process (subprocess.Popen): {name} carries a control character" in message
    assert home_snapshot(home) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["child_alr.py", "fake-real-home",
                                                          "scratch"]
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("char", ["newline", "escape", "c1-next-line"])
@pytest.mark.parametrize("name", ["HOME", "XDG_STATE_HOME"])
def test_setting_a_value_with_a_control_character_is_refused_at_the_call(
        tmp_path, monkeypatch, name_real_home, name, char):
    """A NUL never reaches the hook here: os.putenv refuses it itself."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    before_value, before = os.environ.get(name), home_snapshot(home)
    message = recorded_refusal(lambda: monkeypatch.setenv(
        name, control_value(name, home, tmp_path / "scratch", CONTROL[char])))
    assert f"setting {name}: {name} carries a control character" in message
    assert os.environ.get(name) == before_value
    assert home_snapshot(home) == before


def _store(name: str, value: str | None) -> str | None:
    """Set (or drop) ``name`` in os.environ's own store, which no setenv (and no audit
    hook) sees; returns the old value."""
    key = os.environ.encodekey(name)
    old = os.environ._data.get(key)
    if value is None:
        os.environ._data.pop(key, None)
    else:
        os.environ._data[key] = os.environ.encodevalue(value)
    return None if old is None else os.environ.decodevalue(old)


@pytest.mark.parametrize("name", home_guard.ABSOLUTE)
@pytest.mark.parametrize("start", ["subprocess.run", "os.system"])
def test_a_child_inheriting_a_relative_variable_is_refused(tmp_path, monkeypatch,
                                                           name_real_home, start, name):
    """A relative value that reached this process's environment behind every setenv is
    judged again when a child inherits it."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    before = home_snapshot(home)
    old = _store(name, "rel")
    try:
        message = refused(lambda: start_in(start, argv, None, scratch, monkeypatch))
    finally:
        _store(name, old)
    assert "with this process's environment" in message and f"{name} is relative" in message
    assert home_snapshot(home) == before


CHILD_STATE = '''\
"""alr-emit's own session store saves one state file: under $XDG_STATE_HOME/openalr,
resolved by THIS process (its environment and its working directory)."""
import sys

sys.path.insert(0, {package!r})
from alr_emit.session import SessionStore  # noqa: E402

SessionStore("claude-code", "pins-h1").save({{"pins": "h1"}})
'''


def child_state(tmp_path: Path) -> list[str]:
    script = tmp_path / "child_state.py"
    script.write_text(CHILD_STATE.format(package=str(PACKAGE_ROOT)), encoding="utf-8")
    return [sys.executable, "-I", "-B", str(script)]


def _run_state(argv, env=None, cwd=None, **more) -> int:
    return subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=120, check=False, **more).returncode


def _state_explicit_scratch_cwd(t):
    """An explicit environment, the child's cwd= scratch, nothing naming the home."""
    rel = os.path.relpath(t.home / ".local" / "state", t.scratch)
    return _run_state(t.argv, {**scratch_env(t.scratch), "XDG_STATE_HOME": rel}, t.scratch)


def _state_explicit_cwd_in_the_home(t):
    """cwd= a plain directory of the home (no refused location), the value climbing out."""
    return _run_state(t.argv, {**scratch_env(t.scratch), "XDG_STATE_HOME": "../.local/state"},
                      t.home / "projects")


def _state_inherited(t):
    t.monkeypatch.setenv("XDG_STATE_HOME", "../.local/state")
    return _run_state(t.argv, None, t.home / "projects")


def _state_putenv_then_chdir(t):
    """os.putenv alone (os.environ never shows it), set while this process's cwd made it
    scratch; the child starts after a chdir, where it names the home."""
    os.putenv("XDG_STATE_HOME", os.path.relpath(t.home / ".local" / "state", t.scratch))
    t.monkeypatch.chdir(t.scratch)
    return _run_state(t.argv)


def _state_preexec_chdir(t):
    """cwd= scratch (judged), then preexec_fn moves the child into the home."""
    home = str(t.home)
    return _run_state(t.argv, {**scratch_env(t.scratch), "XDG_STATE_HOME": ".local/state"},
                      t.scratch, preexec_fn=lambda: os.chdir(home))


def _state_putenv_through_a_later_link(t):
    """os.putenv of an ABSOLUTE value through a link not made yet (scratch at the set);
    the link to the home's parent is made after it (allowed: an ancestor is no refused
    location). os.environ never shows the value; the child's C environment does."""
    os.putenv("XDG_STATE_HOME", str(t.tmp / "up" / t.home.name / ".local" / "state"))
    os.symlink(str(t.home.parent), str(t.tmp / "up"))
    return _run_state(t.argv, None, t.scratch)


STATE_WAYS = {
    "explicit-env-scratch-cwd": _state_explicit_scratch_cwd,
    "explicit-env-cwd-in-the-home": _state_explicit_cwd_in_the_home,
    "inherited-relative": _state_inherited,
    "putenv-then-chdir": _state_putenv_then_chdir,
    "preexec_fn-chdir": _state_preexec_chdir,
    "putenv-through-a-later-link": _state_putenv_through_a_later_link,
}


class StateWay:
    def __init__(self, tmp, home, scratch, argv, monkeypatch):
        self.tmp, self.home, self.scratch, self.argv = tmp, home, scratch, argv
        self.monkeypatch = monkeypatch


@pytest.mark.parametrize("way", sorted(STATE_WAYS))
def test_the_session_store_never_lands_in_the_real_home_by_xdg_state_home(
        tmp_path, monkeypatch, name_real_home, way):
    """Every watched variable must be absolute, and an inherited environment is judged
    as the C environment the child gets: by each way a child running alr-emit's own
    SessionStore is refused before it starts, and the home's tree is unchanged (the
    store would write .local/state/openalr/sessions/... there)."""
    root = tmp_path / "fake-real-home"
    (root / "projects").mkdir(parents=True)     # made before the lookup names the fake
    home = seed_real_home(root, name_real_home)
    scratch = tmp_path / "scratch"
    deep = scratch / "a" / "b"
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)         # where a relative value would still be scratch
    t = StateWay(tmp_path, home, scratch, child_state(tmp_path), monkeypatch)
    before = home_snapshot(home)
    try:
        refused(lambda: STATE_WAYS[way](t))
    finally:
        os.putenv("XDG_STATE_HOME", os.environ["XDG_STATE_HOME"])
    assert home_snapshot(home) == before
    assert not list(scratch.rglob("state.json"))


def test_the_session_store_child_writes_its_scratch_state_root(tmp_path, name_real_home):
    """The control: the same child with an absolute scratch XDG_STATE_HOME runs, and
    saves under its state root (``ALR_EMIT_HOME``'s, which the scratch environment sets)."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    before = home_snapshot(home)
    env = {**scratch_env(scratch), "XDG_STATE_HOME": str(scratch / "state")}
    assert _run_state(child_state(tmp_path), env, scratch) == 0
    assert (paths.state_root(env) / "sessions" / "claude-code" / "pins-h1"
            / "state.json").is_file()
    assert home_snapshot(home) == before


PLANT = '''\
"""Writes one file by a relative path: in whatever working directory it starts in."""
with open("planted-by-the-child", "w", encoding="utf-8") as fh:
    fh.write("x")
'''


def _popen_wait(argv, **kw) -> int:
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, **kw) as proc:
        return proc.wait(timeout=120)


PREEXEC_STARTS = {
    "subprocess.run": lambda argv, **kw: subprocess.run(
        argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False,
        **kw).returncode,
    "subprocess.check_call": lambda argv, **kw: subprocess.check_call(
        argv, stdin=subprocess.DEVNULL, timeout=120, **kw),
    "subprocess.Popen": _popen_wait,
}


@pytest.mark.parametrize("fn", ["chdir-into-the-home", "does-nothing"])
@pytest.mark.parametrize("start", sorted(PREEXEC_STARTS))
def test_a_child_given_a_preexec_fn_is_refused(tmp_path, monkeypatch, name_real_home, start,
                                               fn):
    """A preexec_fn runs in the forked child AFTER its cwd= is judged: one that moves the
    child into the real home would have it write its relative paths there, even with an
    absolute scratch environment and a scratch cwd=. Every preexec_fn is refused (none
    of this suite's tests needs one), before the child starts."""
    home = seed_real_home(tmp_path / "fake-real-home", name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (tmp_path / "plant.py").write_text(PLANT, encoding="utf-8")
    argv = [sys.executable, "-I", "-B", str(tmp_path / "plant.py")]
    monkeypatch.chdir(scratch)
    target = str(home)
    preexec = (lambda: os.chdir(target)) if fn == "chdir-into-the-home" else (lambda: None)
    before = home_snapshot(home)
    message = refused(lambda: PREEXEC_STARTS[start](argv, env=scratch_env(scratch), cwd=scratch,
                                                    preexec_fn=preexec))
    assert "with a preexec_fn" in message
    assert home_snapshot(home) == before
    assert not (scratch / "planted-by-the-child").exists()
    # The control: the same start without a preexec_fn runs, in scratch.
    assert PREEXEC_STARTS[start](argv, env=scratch_env(scratch), cwd=scratch) == 0
    assert (scratch / "planted-by-the-child").is_file()
    assert home_snapshot(home) == before


def test_a_popen_event_whose_preexec_fn_cannot_be_read_is_refused():
    """Fail closed: a "subprocess.Popen" event raised outside Popen's own code."""
    assert "its preexec_fn cannot be read" in refused(
        lambda: sys.audit("subprocess.Popen", sys.executable, [sys.executable], None, None))


CWD_CASES = {
    "subprocess.run-in-the-home": ("subprocess.run", ""),
    "subprocess.run-in-alr-emit": ("subprocess.run", ".alr-emit"),
    "subprocess.run-in-claude": ("subprocess.run", ".claude"),
    "subprocess.run-through-a-link": ("subprocess.run", "link"),
    "os.posix_spawn": ("os.posix_spawn", ""),
    "os.posix_spawnp": ("os.posix_spawnp", ""),
    "os.spawnve": ("os.spawnve", ""),
    "os.system": ("os.system", ""),
}


@pytest.mark.parametrize("case", sorted(CWD_CASES))
def test_a_child_whose_cwd_is_in_the_real_home_is_refused(tmp_path, monkeypatch,
                                                          name_real_home, case):
    """Even with an absolute scratch environment: the child writes its relative paths
    in its working directory, the real home itself or a refused location in it."""
    root = tmp_path / "fake-real-home"
    root.mkdir()
    link = tmp_path / "link-to-home"
    link.symlink_to(root)                       # made before the lookup names the fake
    home = seed_real_home(root, name_real_home)
    start, rel = CWD_CASES[case]
    cwd = link if rel == "link" else home / rel if rel else home
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    env = None if start == "os.system" else scratch_env(tmp_path / "scratch")
    before = home_snapshot(home)
    message = refused(lambda: start_in(start, argv, env, cwd, monkeypatch))
    assert "its working directory is in" in message
    assert home_snapshot(home) == before
    assert not (tmp_path / "scratch").exists()


@pytest.mark.parametrize("where", ["scratch", "elsewhere-in-the-real-home"])
@pytest.mark.parametrize("start", sorted(STARTS))
def test_a_child_with_a_scratch_environment_and_working_directory_still_runs(
        tmp_path, monkeypatch, name_real_home, start, where):
    root = tmp_path / "fake-real-home"
    (root / "work").mkdir(parents=True)         # made before the lookup names the fake
    home = seed_real_home(root, name_real_home)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    cwd = scratch if where == "scratch" else home / "work"
    argv = child_alr(tmp_path, home) + ["install", "grok", "--yes"]
    before = home_snapshot(home)
    assert start_in(start, argv, scratch_env(scratch), cwd, monkeypatch) == 0
    assert (scratch / "h" / ".grok" / "hooks" / "alr-emit.json").is_file()
    assert home_snapshot(home) == before


EXEC_CWD_PROBE = '''\
import os
import sys

import fake_lookup  # noqa: F401
import home_guard

home_guard.install()
case, scratch, argv = sys.argv[1], sys.argv[2], sys.argv[3:]
env = {"PATH": os.environ.get("PATH", "")}
if case.startswith("relative"):
    env.update(HOME=".", ALR_EMIT_HOME=".alr-emit",
               ALR_EMIT_SINK=os.path.join(".alr-emit", "records.jsonl"))
else:
    env.update(HOME=os.path.join(scratch, "h"), ALR_EMIT_HOME=os.path.join(scratch, "e"),
               ALR_EMIT_SINK=os.path.join(scratch, "s.jsonl"))
os.chdir(os.environ["FAKE_REAL_HOME"] if case.endswith("in-the-home") else scratch)
try:
    os.execve(argv[0], argv, env)
except home_guard.HomeGuardError as exc:
    print("refused:", exc)
    sys.exit(42)
'''


@pytest.mark.parametrize("case, refusal", [
    ("relative-in-the-home", "its working directory is in"),
    ("scratch-in-the-home", "its working directory is in"),
    ("relative-in-scratch", "HOME is relative"),
    ("scratch-in-scratch", None)])
def test_an_exec_is_judged_by_its_environment_and_working_directory(tmp_path, case, refusal):
    """os.exec*, in a guarded child (an exec would replace this process): the child's
    relative variables and this process's working directory are judged; a scratch
    environment in scratch execs."""
    run, fake, scratch = tmp_path / "run", tmp_path / "fake-real-home", tmp_path / "scratch"
    for made in (run, fake, scratch):
        made.mkdir()
    (run / "exec_cwd_probe.py").write_text(EXEC_CWD_PROBE, encoding="utf-8")
    (run / "fake_lookup.py").write_text(FAKE_LOOKUP, encoding="utf-8")
    argv = child_alr(tmp_path, fake) + ["install", "claude-code", "--yes"]
    env = dict(os.environ, FAKE_REAL_HOME=str(fake), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([str(run), str(TESTS), str(PACKAGE_ROOT)]))
    proc = subprocess.run([sys.executable, str(run / "exec_cwd_probe.py"), case, str(scratch),
                           *argv], cwd=run, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
    assert snapshot(fake) == {}
    if refusal is None:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (scratch / "h" / ".claude" / "settings.json").is_file()
    else:
        assert proc.returncode == 42, proc.stdout + proc.stderr
        assert "starting a process (os.exec)" in proc.stdout and refusal in proc.stdout


def test_the_accepted_limits_name_what_a_child_does_with_its_own_arguments():
    """What the guard cannot see in a child is written down: its own file operations,
    the real home named in its arguments, its arguments unsetting HOME, and the
    executable it starts."""
    doc = " ".join(home_guard.__doc__.split())
    for named in ("A child process's own file operations are not audited",
                  "``alr install ... --home <real home>``",
                  "``env -u HOME alr ...``", "``unset HOME; alr ...``",
                  "The executable a child starts is not judged"):
        assert named in doc, named


MP_LIMIT = "``multiprocessing`` with the ``forkserver`` or ``spawn`` start method"
_SKIPPED_DIRS = {"venv", "build", "dist", "node_modules", "__pycache__"}


def _multiprocessing_uses(source: str) -> list[str]:
    """Where ``source`` imports multiprocessing (any form, a constant dynamic import too)
    or names ProcessPoolExecutor, each as "line: what"."""
    found = []
    for node in ast.walk(ast.parse(source)):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] + [alias.name for alias in node.names]
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in ("__import__", "import_module") and isinstance(node.args[0].value, str):
                names = [node.args[0].value]
        elif isinstance(node, ast.Name):
            names = [node.id]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        for name in names:
            if (name == "multiprocessing" or name.startswith("multiprocessing.")
                    or name == "ProcessPoolExecutor"):
                found.append(f"{node.lineno}: {name}")
    return found


def test_the_suite_never_starts_a_multiprocessing_child():
    """A multiprocessing child started with forkserver (the POSIX default from Python
    3.14) or spawn is started through an unaudited path: the guard judges neither its
    working directory nor its environment, and the child runs unguarded. That is a
    documented limit, safe only while no module the suite runs (this package and its
    tests) imports multiprocessing or uses a ProcessPoolExecutor."""
    doc = " ".join(home_guard.__doc__.split())
    assert MP_LIMIT in doc and "``_posixsubprocess.fork_exec``" in doc, (
        "home_guard's docstring must name the multiprocessing forkserver/spawn limit")
    uses = {}
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        parts = path.relative_to(PACKAGE_ROOT).parts
        if any(p.startswith(".") or p in _SKIPPED_DIRS for p in parts[:-1]):
            continue
        found = _multiprocessing_uses(path.read_text(encoding="utf-8"))
        if found:
            uses[path.relative_to(PACKAGE_ROOT).as_posix()] = found
    assert uses == {}, (
        f"{uses}: a multiprocessing child (forkserver or spawn) is started unjudged and "
        f"runs without the home guard; see the accepted limit in tests/home_guard.py "
        f"({MP_LIMIT}). Use subprocess, which the guard judges.")


@pytest.mark.parametrize("source, hit", [
    ("import multiprocessing\n", "1: multiprocessing"),
    ("import multiprocessing.pool as p\n", "1: multiprocessing.pool"),
    ("from multiprocessing import get_context\n", "1: multiprocessing"),
    ("from concurrent.futures import ProcessPoolExecutor\n", "1: ProcessPoolExecutor"),
    ("import concurrent.futures as f\nf.ProcessPoolExecutor()\n", "2: ProcessPoolExecutor"),
    ("__import__('multiprocessing')\n", "1: multiprocessing"),
    ("import importlib\nimportlib.import_module('multiprocessing')\n", "2: multiprocessing"),
])
def test_the_multiprocessing_scan_sees_each_form(source, hit):
    assert hit in _multiprocessing_uses(source)
    assert _multiprocessing_uses('NAMES = {"multiprocessing"}\n') == []


# ------------------------------------------------------------------ runs that must fail

FAKE_LOOKUP = '''\
"""Makes the password database name FAKE_REAL_HOME as this user's home (a test plugin)."""
import os
import pwd
import shutil

_real = pwd.getpwuid


def _fake(uid):
    e = _real(uid)
    return pwd.struct_passwd((e.pw_name, e.pw_passwd, e.pw_uid, e.pw_gid, e.pw_gecos,
                              os.environ["FAKE_REAL_HOME"], e.pw_shell))


pwd.getpwuid = _fake
'''

PLANTED = '''\
import io
import os
from pathlib import Path

import pytest
from alr_emit.viewer import cli

FAKE = Path(os.environ["FAKE_REAL_HOME"])
KIT = {"install": ["install", "grok", "--yes"],
       "upgrade": ["install", "claude-code", "--yes"],
       "purge": ["uninstall", "claude-code", "--purge", "--yes"]}


def test_scratch_is_where_the_session_put_it():
    for name in ("HOME", "ALR_EMIT_HOME", "ALR_EMIT_SINK", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        assert os.environ[name] and not os.environ[name].startswith(str(FAKE)), name
    assert "GROK_HOME" not in os.environ and "HERMES_HOME" not in os.environ


def _store_home(value):
    """Set HOME in os.environ's own store, which no setenv (and no audit hook) sees."""
    key = os.environ.encodekey("HOME")
    old = os.environ._data[key]
    os.environ._data[key] = os.environ.encodevalue(value)
    return key, old


@pytest.mark.parametrize("how", ["setenv", "environ", "store", "named"])
@pytest.mark.parametrize("step", sorted(KIT))
def test_kit_run_with_home_restored_to_the_real_home(monkeypatch, step, how):
    argv = list(KIT[step])
    out = io.StringIO()
    if how == "named":
        cli.main(argv + ["--home", str(FAKE)], out=out)
    elif how == "setenv":
        monkeypatch.setenv("HOME", str(FAKE))
        cli.main(argv, out=out)
    elif how == "environ":
        before = os.environ["HOME"]
        try:
            os.environ["HOME"] = str(FAKE)
            cli.main(argv, out=out)
        finally:
            _store_home(before)
    else:
        key, old = _store_home(str(FAKE))
        try:
            cli.main(argv, out=out)
        finally:
            os.environ._data[key] = old


def test_write_the_record_file():
    target = FAKE / ".alr-emit" / "records.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{}\\n", encoding="utf-8")


def test_append_to_a_seeded_record_file():
    with open(FAKE / ".alr-emit" / "records.jsonl", "a", encoding="utf-8") as fh:
        fh.write("{}\\n")


def test_write_directly_in_the_home():
    (FAKE / "planted.txt").write_text("x", encoding="utf-8")


def test_point_the_sink_at_the_real_home(monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(FAKE / ".alr-emit" / "records.jsonl"))


def test_a_refusal_caught_by_the_code_still_fails():
    try:
        (FAKE / ".claude" / "settings.json").read_text(encoding="utf-8")
    except Exception:
        pass


def test_make_a_directory_there():
    (FAKE / ".grok").mkdir()


def test_delete_the_record_file():
    os.remove(FAKE / ".alr-emit" / "records.jsonl")


def test_last_leaves_home_at_the_real_home_where_no_setenv_sees_it():
    _store_home(str(FAKE))
'''


def child_run(run: Path, fake: Path, argv: list[str], timeout: float = 300):
    """Run ``argv`` in a child whose password database names ``fake`` as the real home."""
    (run / "fake_lookup.py").write_text(FAKE_LOOKUP, encoding="utf-8")
    env = dict(os.environ, FAKE_REAL_HOME=str(fake), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([str(run), str(TESTS), str(PACKAGE_ROOT)]))
    # The child starts as an operator's shell would: everything in its real home. Its
    # session start must move all of it to scratch before anything runs.
    env.update(HOME=str(fake), ALR_EMIT_HOME=str(fake / ".alr-emit"),
               ALR_EMIT_SINK=str(fake / ".alr-emit" / "records.jsonl"),
               XDG_CONFIG_HOME=str(fake / ".config"),
               XDG_STATE_HOME=str(fake / ".local" / "state"),
               GROK_HOME=str(fake / ".grok"), HERMES_HOME=str(fake / ".hermes"))
    return subprocess.run(argv, cwd=run, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)


def outcomes(report: Path) -> dict[str, str]:
    """Each test's outcome from a JUnit report: "passed", or its failure and error text."""
    found = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        bad = [f"{e.get('message', '')} {e.text or ''}" for e in case
               if e.tag in ("failure", "error")]
        found[case.get("name")] = " | ".join(bad) if bad else "passed"
    return found


def seed(fake: Path) -> None:
    """An older Claude Code install and a record file in the fake real home, made with
    --home while this process's lookup still names the true home."""
    assert cli.main(["install", "claude-code", "--yes", "--home", str(fake)],
                    out=io.StringIO()) == 0
    settings = fake / ".claude" / "settings.json"
    value = json.loads(settings.read_text(encoding="utf-8"))
    del value["hooks"]["SubagentStop"]            # what an older kit had not wired yet
    settings.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    # The kit keeps its state under ALR_EMIT_HOME (set here), so the install made no
    # .alr-emit in the fake home; the record file's directory is made for it.
    (fake / ".alr-emit").mkdir(exist_ok=True)
    (fake / ".alr-emit" / "records.jsonl").write_text("{}\n", encoding="utf-8")


def test_a_test_reaching_the_real_home_fails_the_run_before_any_byte_is_written(tmp_path):
    """Planted tests in a child pytest run (the suite's own conftest loaded as a plugin):
    each one that sets HOME, ALR_EMIT_SINK or a write into the (fake) real home is
    refused at that call, and fails; kit install, upgrade and purge with HOME restored
    to the real home (by setenv, by os.environ, by its store behind any setenv, or
    named with --home) change nothing; a benign test passes."""
    run, fake = tmp_path / "run", tmp_path / "fake-real-home"
    run.mkdir()
    fake.mkdir()
    seed(fake)
    before = snapshot(fake)
    assert ".claude/settings.json" in before and ".grok" not in before
    (run / "test_planted.py").write_text(PLANTED, encoding="utf-8")
    report = run / "report.xml"
    proc = child_run(run, fake, [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                 "-p", "fake_lookup", "-p", "conftest",
                                 "--basetemp", str(run / "bt"), "--junitxml", str(report),
                                 "test_planted.py"])
    assert snapshot(fake) == before                     # not one byte, not one new entry
    assert proc.returncode == 1, proc.stdout[-3000:] + proc.stderr[-3000:]
    found = outcomes(report)
    assert found.pop("test_scratch_is_where_the_session_put_it") == "passed"
    assert len(found) == 20, sorted(found)
    for name, outcome in found.items():
        assert MESSAGE in outcome, f"{name}: {outcome[:500]}"


RETENTION_SAMPLE = ("password_database_never_from_home"
                    " or link_into_a_refused_location"
                    " or (relative_write_with_the_cwd and os.remove and record)"
                    " or (link_to_an_ancestor and os.mkdir and claude)"
                    " or (dir_fd_relative_write and rename)"
                    " or (full_scratch_environment and subprocess.run)")


def test_the_fake_real_homes_are_cleaned_up_under_the_failed_retention_policy(tmp_path):
    """With ``tmp_path_retention_policy=failed`` pytest removes a passed test's tmp_path
    when the test's fixtures are torn down. The lookup naming a fake real home inside it
    is undone first, so that removal is never refused: a sample of this file's tests
    using each fake-home helper passes in a child run, and no fake home is left."""
    bt = tmp_path / "bt"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(TESTS / "test_home_guard.py"), "-q",
         "-p", "no:cacheprovider", "--basetemp", str(bt),
         "-o", "tmp_path_retention_policy=failed", "-k", RETENTION_SAMPLE],
        cwd=PACKAGE_ROOT, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False)
    tail = proc.stdout[-3000:] + proc.stderr[-3000:]
    assert proc.returncode == 0, tail
    assert re.match(r"6 passed, \d+ deselected in ", proc.stdout.strip().splitlines()[-1]), tail
    assert [p for p in bt.rglob("*") if p.name in ("fake-real-home", "fakeL")] == []


HELPERS = ["syslog_support","syslog_prompt_receiver", "tls_support", "fake_hermes",
           "eager_index_support", "refuse_real_home"]
PROBE = '''\
import importlib
import os
import sys

import fake_lookup  # noqa: F401
import home_guard

# The parent may not start a child without the three variables (the guard refuses
# it), so a case that needs one unset names it here and the child drops it.
for name in os.environ.pop("PROBE_UNSET", "").split():
    del os.environ[name]
try:
    importlib.import_module(sys.argv[1])
except home_guard.HomeGuardError as exc:
    print("refused:", exc)
    sys.exit(3)
print("imported")
'''


def import_case(name: str, fake: Path, scratch: Path) -> dict[str, str | None]:
    ok = {"HOME": str(scratch / "h"), "ALR_EMIT_HOME": str(scratch / "e"),
          "ALR_EMIT_SINK": str(scratch / "s.jsonl")}
    return {
        "scratch": ok,
        "home-unset": {**ok, "HOME": None},
        "emit-home-unset": {**ok, "ALR_EMIT_HOME": None},
        "sink-unset": {**ok, "ALR_EMIT_SINK": None},
        "home-is-the-real-home": {**ok, "HOME": str(fake)},
        "emit-home-under-the-real-home": {**ok, "ALR_EMIT_HOME": str(fake / ".alr-emit")},
        "sink-under-the-real-home": {**ok, "ALR_EMIT_SINK": str(fake / ".claude" / "r")},
    }[name]


IMPORT_CASES = ["scratch", "home-unset", "emit-home-unset", "sink-unset",
                "home-is-the-real-home", "emit-home-under-the-real-home",
                "sink-under-the-real-home"]


@pytest.mark.parametrize("case", IMPORT_CASES)
@pytest.mark.parametrize("helper", HELPERS)
def test_importing_a_helper_outside_pytest_refuses_a_real_home(tmp_path, helper, case):
    if helper == "tls_support":
        pytest.importorskip("cryptography")
    run, fake = tmp_path / "run", tmp_path / "fake-real-home"
    run.mkdir()
    fake.mkdir()
    (run / "probe.py").write_text(PROBE, encoding="utf-8")
    proc_env = import_case(case, fake, tmp_path / "scratch")
    argv = [sys.executable, str(run / "probe.py"), helper]
    (run / "fake_lookup.py").write_text(FAKE_LOOKUP, encoding="utf-8")
    env = dict(os.environ, FAKE_REAL_HOME=str(fake), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([str(run), str(TESTS), str(PACKAGE_ROOT)]))
    for name, value in proc_env.items():
        if value is None:
            env["PROBE_UNSET"] = name           # set here, dropped by the child
        else:
            env[name] = value
    proc = subprocess.run(argv, cwd=run, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
    assert snapshot(fake) == {}
    if case == "scratch":
        assert proc.returncode == 0 and proc.stdout.strip() == "imported", proc.stderr
    else:
        assert proc.returncode == 3, proc.stdout + proc.stderr
        assert proc.stdout.startswith(f"refused: {MESSAGE}: "), proc.stdout


ENV_TOOL = shutil.which("env") or "/usr/bin/env"


@pytest.mark.skipif(not os.access(ENV_TOOL, os.X_OK), reason="needs env(1)")
def test_the_receiver_script_refuses_to_start_without_a_scratch_home(tmp_path):
    """Run as a script (``python -I``), with HOME unset: it stops at its first import,
    before it listens or writes its port file. The guard refuses to start a child
    without HOME, so ``env -u HOME`` drops it inside the child."""
    port_file = tmp_path / "port"
    proc = subprocess.run(
        [ENV_TOOL, "-u", "HOME", sys.executable, "-I", str(TESTS / "syslog_prompt_receiver.py"),
         sup.LOOPBACK, str(port_file), str(tmp_path / "log"), "fin", "1", str(os.getpid())],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    assert proc.returncode == 1 and MESSAGE in proc.stderr and "HOME is not set" in proc.stderr
    assert not port_file.exists() and not (tmp_path / "log").exists()


@pytest.mark.skipif(not os.access(ENV_TOOL, os.X_OK), reason="needs env(1)")
@pytest.mark.parametrize("name", home_guard.ABSOLUTE)
def test_a_session_starting_with_a_relative_variable_fails(tmp_path, name):
    """A child pytest run whose environment sets one of them relative as the session
    starts ends at once, failed, before any test runs (``env NAME=...`` sets it inside
    the child: the guard refuses to start a child with it)."""
    run = tmp_path / "run"
    run.mkdir()
    (run / "test_benign.py").write_text("def test_benign():\n    pass\n", encoding="utf-8")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([str(TESTS), str(PACKAGE_ROOT)]))
    proc = subprocess.run(
        [ENV_TOOL, f"{name}=rel", sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "conftest", "--basetemp", str(run / "bt"), "test_benign.py"],
        cwd=run, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        check=False)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, out
    assert f"(at session start): {name} is relative ('rel')" in out
    assert "1 passed" not in out and not (run / "rel").exists()


@pytest.mark.skipif(not os.access(ENV_TOOL, os.X_OK), reason="needs env(1)")
def test_a_session_starting_with_a_newline_in_a_variable_fails(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "test_benign.py").write_text("def test_benign():\n    pass\n", encoding="utf-8")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([str(TESTS), str(PACKAGE_ROOT)]))
    value = str(tmp_path / "state") + "\n"
    proc = subprocess.run(
        [ENV_TOOL, f"XDG_STATE_HOME={value}", sys.executable, "-m", "pytest", "-q",
         "-p", "no:cacheprovider", "-p", "conftest", "--basetemp", str(run / "bt"),
         "test_benign.py"],
        cwd=run, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        check=False)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, out
    assert f"(at session start): XDG_STATE_HOME carries a control character ({value!r})" in out
    assert "1 passed" not in out
