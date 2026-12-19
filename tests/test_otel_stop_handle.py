"""``alr otel stop`` ends the sink through a handle on its process, and only the
process that wrote the pid file: the pidfd (Linux) or the start-stamp re-check
(macOS, an older Linux) on POSIX, OpenProcess and TerminateProcess on Windows.
The Windows branch runs here through ``otel_ctl.is_posix`` and a fake kernel32
(no kernel call is made). Every path a test uses is under its own tmp dir, and
every process a test signals is one it started."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from alr_emit import otel, otel_ctl

POSIX = os.name == "posix"
posix_only = pytest.mark.skipif(not POSIX, reason="a real process and its start stamp: POSIX")
KEYS = ("CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER",
        "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT")


@pytest.fixture
def home(monkeypatch, tmp_path):
    for name in ("ALR_EMIT_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR", *KEYS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


def _env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "USERPROFILE": str(home), "PATH": os.environ.get("PATH", ""),
            "ALR_EMIT_HOME": str(home / "emit"), "ALR_EMIT_SINK": str(home / "records.jsonl")}


def _stand_in(home: Path) -> subprocess.Popen:
    """A live process this test started (never the sink): the pid a pid file names."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            cwd=str(home), env={**_env(home),
                                                "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})


def _end(proc) -> None:
    if proc is not None and proc.poll() is None:
        proc.kill()
        proc.wait(timeout=10)


def _held_file(env, pid: int, **extra) -> tuple[Path, int]:
    """A pid file naming ``pid`` and LOCKED by this test (as a sink holds its own):
    (its path, the descriptor whose lock holds it)."""
    otel.sink_token(env)
    path = otel.pid_path(env)
    path.write_text(json.dumps({"pid": pid, "port": 4318, **extra}), encoding="utf-8")
    fd = os.open(path, os.O_RDONLY)
    assert otel._try_lock(fd)
    return path, fd


# --------------------------------------------------------------------------
# the start stamp
# --------------------------------------------------------------------------

def test_the_pid_file_carries_the_start_stamp_it_was_given(home):
    path = home / "sink.pid"
    held = otel.hold_pid_file(path, 4318, start=123456789)
    try:
        assert json.loads(path.read_text(encoding="utf-8"))["start"] == 123456789
        assert otel.pid_file_state(path) == (
            "alive", {"pid": os.getpid(), "port": 4318, "start": 123456789})
    finally:
        otel.release_pid_file(path, held)


@pytest.mark.parametrize("bad", ["1", -1, True, 1.5, None])
def test_a_start_stamp_not_in_the_shape_the_sink_writes_names_no_sink(home, bad):
    env = _env(home)
    path, fd = _held_file(env, 4242, start=bad)
    try:
        assert otel.pid_file_state(path) == ("alive", None)
        with pytest.raises(otel.SettingsRefused, match="does not name a sink alr can stop"):
            otel_ctl.stop_sink(env)
    finally:
        os.close(fd)


@posix_only
def test_a_process_start_stamp_is_stable_and_gone_with_the_process(home):
    me = otel_ctl.process_start(os.getpid())
    assert isinstance(me, int) and me == otel_ctl.process_start(os.getpid())
    proc = _stand_in(home)
    try:
        other = otel_ctl.process_start(proc.pid)
        assert isinstance(other, int) and other == otel_ctl.process_start(proc.pid)
    finally:
        _end(proc)
    assert otel_ctl.process_start(proc.pid) is None          # exited and reaped


@posix_only
def test_a_process_start_stamp_orders_processes_and_on_macos_is_the_wall_clock_start(home):
    """macOS: the stamp is the start time in microseconds since the epoch, so a child's
    stamp lies in the wall-clock window around its spawn (proving the libproc offset,
    not only that a number comes back). Linux: the stamp is clock ticks since boot, not
    wall-clock, so only the ORDER is asserted there. Both: a child spawned 1.1 s later
    has a strictly later stamp."""
    before = time.time()
    first = _stand_in(home)
    after = time.time()
    second = None
    try:
        early = otel_ctl.process_start(first.pid)
        assert isinstance(early, int)
        if sys.platform == "darwin":
            assert before - 1 <= early / 1_000_000 <= after + 1
        time.sleep(1.1)
        second = _stand_in(home)
        late = otel_ctl.process_start(second.pid)
        assert isinstance(late, int) and late > early
        assert otel_ctl.process_start(first.pid) == early
    finally:
        _end(first)
        _end(second)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc's stat: Linux")
def test_the_linux_stamp_is_field_22_even_with_a_parenthesis_in_the_name(monkeypatch):
    stat = b"77 (a) b) c) S " + b" ".join(str(n).encode() for n in range(4, 22)) + b" 9876 0 0\n"
    monkeypatch.setattr(Path, "read_bytes", lambda self: stat)
    assert otel_ctl._proc_stat_start(77) == 9876


def test_the_windows_stamp_is_the_creation_time_through_a_query_handle(monkeypatch):
    kills: list = []
    kernel = FakeKernel32(kills, creation={4242: (7 << 32) | 9})
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: False)
    monkeypatch.setattr(otel_ctl, "_kernel32", lambda: kernel)
    assert otel_ctl.process_start(4242) == (7 << 32) | 9
    assert kernel.calls[0] == ("OpenProcess", otel_ctl.PROCESS_QUERY_LIMITED_INFORMATION,
                               False, 4242)
    assert kernel.closed == [0x100] and kills == []
    kernel.open_ok = False
    assert otel_ctl.process_start(4242) is None


@posix_only
def test_a_started_sink_writes_its_own_start_stamp(home, monkeypatch):
    from alr_emit.viewer import cli

    class Server:
        server_address = (otel.LOOPBACK_V4, 4318)

        def serve_forever(self):
            info = otel.pid_file_state(otel.pid_path())[1]
            seen.append(info)

        def server_close(self):
            return None

    import signal

    seen: list = []
    monkeypatch.setattr(signal, "signal", lambda sig, fn: None)     # no handler in this process
    monkeypatch.setattr(otel, "make_server", lambda *a, **k: Server())
    assert cli.main(["otel-sink", "--pid-file"]) == 0
    assert seen == [{"pid": os.getpid(), "port": 4318,
                     "start": otel_ctl.process_start(os.getpid())}]


# --------------------------------------------------------------------------
# POSIX: the pidfd, else the start-stamp re-check, immediately before the signal
# --------------------------------------------------------------------------

@posix_only
@pytest.mark.parametrize("pidfd", [True, False])
def test_a_reused_pid_is_never_signalled(home, monkeypatch, pidfd):
    # the pid file a sink wrote names a pid that another process now has (its
    # start stamp differs): stop refuses and the process lives on
    if not pidfd:
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    elif not hasattr(os, "pidfd_open"):
        pytest.skip("no pidfd on this platform")
    env = _env(home)
    proc = fd = None
    try:
        proc = _stand_in(home)
        stamp = otel_ctl.process_start(proc.pid)
        path, fd = _held_file(env, proc.pid, start=stamp + 1)
        with pytest.raises(otel.SettingsRefused, match="started at another time"):
            otel_ctl.stop_sink(env)
        time.sleep(0.2)
        assert proc.poll() is None, "stop signalled a process that is not the sink"
        assert path.exists()
    finally:
        if fd is not None:
            os.close(fd)
        _end(proc)


@posix_only
@pytest.mark.parametrize("pidfd", [True, False])
def test_the_recorded_sink_is_signalled_when_its_stamp_matches(home, monkeypatch, pidfd):
    if not pidfd:
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    elif not hasattr(os, "pidfd_open"):
        pytest.skip("no pidfd on this platform")
    monkeypatch.setattr(otel_ctl, "WAIT_S", 0.3)
    env = _env(home)
    proc = fd = None
    try:
        proc = _stand_in(home)
        path, fd = _held_file(env, proc.pid, start=otel_ctl.process_start(proc.pid))
        said = otel_ctl.stop_sink(env)
        assert proc.wait(timeout=10) == -15                 # SIGTERM reached it
        # the stand-in never held the lock, so the file still reads held here
        assert said == f"asked the sink (pid {proc.pid}) to stop; it was still running after 0.3 s"
    finally:
        if fd is not None:
            os.close(fd)
        _end(proc)


def _sequence(monkeypatch, *, pidfd: bool, info: dict, stamp=None):
    """stop_sink's POSIX calls in order, every one recorded and none real."""
    import signal

    calls: list = []
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: True)
    monkeypatch.setattr(otel_ctl, "WAIT_S", 0.05)
    monkeypatch.setattr(otel_ctl, "POLL_S", 0.01)
    looks = []

    def state(path):
        looks.append(1)
        calls.append("pid_file_state")
        return ("alive", info) if len(looks) <= 2 else ("none", None)

    monkeypatch.setattr(otel, "pid_file_state", state)
    monkeypatch.setattr(otel_ctl, "process_start",
                        lambda pid: calls.append(("process_start", pid)) or stamp)
    monkeypatch.setattr(os, "kill", lambda pid, sig: calls.append(("kill", pid, sig)))
    if pidfd:
        devnull = os.devnull

        def opener(pid):
            calls.append(("pidfd_open", pid))
            return os.open(devnull, os.O_RDONLY)

        monkeypatch.setattr(os, "pidfd_open", opener, raising=False)
        monkeypatch.setattr(signal, "pidfd_send_signal",
                            lambda fd, sig: calls.append(("pidfd_send_signal", sig)),
                            raising=False)
    else:
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    return calls


def test_posix_the_pidfd_is_opened_then_the_file_rechecked_then_signalled_through_it(
        home, monkeypatch):
    import signal

    calls = _sequence(monkeypatch, pidfd=True, info={"pid": 4242, "port": 4318, "start": 5},
                      stamp=5)
    assert otel_ctl.stop_sink(_env(home)) == "stopped the sink (pid 4242)"
    assert calls[:5] == ["pid_file_state", ("pidfd_open", 4242), "pid_file_state",
                         ("process_start", 4242), ("pidfd_send_signal", signal.SIGTERM)]
    assert not [c for c in calls if c[0] == "kill"]


def test_posix_without_a_pidfd_the_stamp_is_rechecked_immediately_before_the_kill(
        home, monkeypatch):
    import signal

    calls = _sequence(monkeypatch, pidfd=False, info={"pid": 4242, "port": 4318, "start": 5},
                      stamp=5)
    assert otel_ctl.stop_sink(_env(home)) == "stopped the sink (pid 4242)"
    assert calls[:4] == ["pid_file_state", "pid_file_state", ("process_start", 4242),
                         ("kill", 4242, signal.SIGTERM)]


@pytest.mark.parametrize("pidfd", [True, False])
def test_posix_a_stamp_that_differs_at_the_recheck_refuses_and_signals_nothing(
        home, monkeypatch, pidfd):
    calls = _sequence(monkeypatch, pidfd=pidfd, info={"pid": 4242, "port": 4318, "start": 5},
                      stamp=6)
    with pytest.raises(otel.SettingsRefused, match="started at another time"):
        otel_ctl.stop_sink(_env(home))
    assert not [c for c in calls if c[0] in ("kill", "pidfd_send_signal")]


@pytest.mark.parametrize("pidfd", [True, False])
def test_posix_a_process_gone_at_the_recheck_is_named_and_not_signalled(
        home, monkeypatch, pidfd):
    calls = _sequence(monkeypatch, pidfd=pidfd, info={"pid": 4242, "port": 4318, "start": 5},
                      stamp=None)
    assert otel_ctl.stop_sink(_env(home)) == (
        "the sink (pid 4242) exited before alr signalled it; no process was signalled")
    assert not [c for c in calls if c[0] in ("kill", "pidfd_send_signal")]


def test_posix_a_pidfd_open_that_finds_no_process_signals_nothing(home, monkeypatch):
    calls = _sequence(monkeypatch, pidfd=True, info={"pid": 4242, "port": 4318, "start": 5},
                      stamp=5)

    def gone(pid):
        raise ProcessLookupError(3, "no such process")

    monkeypatch.setattr(os, "pidfd_open", gone)
    assert "exited before alr signalled it" in otel_ctl.stop_sink(_env(home))
    assert not [c for c in calls if c[0] in ("kill", "pidfd_send_signal")]


@pytest.mark.parametrize("pidfd", [True, False])
def test_posix_a_file_another_sink_took_before_the_signal_is_left(home, monkeypatch, pidfd):
    calls = _sequence(monkeypatch, pidfd=pidfd, info={"pid": 4242, "port": 4318, "start": 5},
                      stamp=5)
    looks = []

    def state(path):
        looks.append(1)
        return ("alive", {"pid": 4242, "port": 4318, "start": 5} if len(looks) == 1
                else {"pid": 5151, "port": 4318, "start": 9})

    monkeypatch.setattr(otel, "pid_file_state", state)
    assert otel_ctl.stop_sink(_env(home)) == (
        "the pid file now names another process (pid 5151) than the sink (pid 4242) it named "
        "a moment ago; no process was signalled and the file was left as it is")
    assert not [c for c in calls if c[0] in ("kill", "pidfd_send_signal")]


# --------------------------------------------------------------------------
# Windows: OpenProcess, the re-check on the handle, TerminateProcess through it
# --------------------------------------------------------------------------

class FakeKernel32:
    """kernel32's five process calls, stubbed: no kernel call is made."""

    def __init__(self, kills: list, creation: dict | None = None):
        self.kills = kills
        self.creation = creation if creation is not None else {}
        self.handles: dict[int, int] = {}
        self.calls: list[tuple] = []
        self.closed: list[int] = []
        self.open_ok = True

    def OpenProcess(self, access, inherit, pid):
        self.calls.append(("OpenProcess", access, inherit, pid))
        if not self.open_ok:
            return None
        handle = 0x100 + len(self.handles)
        self.handles[handle] = pid
        return handle

    def GetProcessTimes(self, handle, created, exited, kernel, user):
        self.calls.append(("GetProcessTimes", handle))
        value = self.creation.get(self.handles[handle])
        if value is None:
            return 0
        created.contents.low, created.contents.high = value & 0xFFFFFFFF, value >> 32
        return 1

    def TerminateProcess(self, handle, code):
        self.calls.append(("TerminateProcess", handle, code))
        self.kills.append(self.handles[handle])
        return 1

    def WaitForSingleObject(self, handle, ms):
        self.calls.append(("WaitForSingleObject", handle, ms))
        return 0

    def CloseHandle(self, handle):
        self.calls.append(("CloseHandle", handle))
        self.closed.append(handle)
        return 1


@pytest.fixture
def win(home, monkeypatch):
    """The Windows branch: a fake kernel32; the pid file held by pid 4242 (stamp
    0x0000000700000009) until it is terminated, then stale; os.kill must stay unused."""
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: False)
    monkeypatch.setattr(otel_ctl, "WAIT_S", 0.2)
    monkeypatch.setattr(otel_ctl, "POLL_S", 0.01)
    kills: list = []
    kernel = FakeKernel32(kills, creation={4242: (7 << 32) | 9})
    monkeypatch.setattr(otel_ctl, "_kernel32", lambda: kernel)
    looks: list = []
    info = {"pid": 4242, "port": 4318, "start": (7 << 32) | 9}

    def state(path):
        looks.append(("pid_file_state", len(kernel.calls)))
        return ("stale", None) if kills else ("alive", dict(info))

    monkeypatch.setattr(otel, "pid_file_state", state)
    monkeypatch.setattr(otel, "remove_stale", lambda p: otel.STALE_REMOVED)
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("os.kill on Windows"))
    return _env(home), kernel, kills, looks, info


def test_windows_stop_opens_a_handle_rechecks_then_terminates_through_it(win):
    env, kernel, kills, looks, _ = win
    assert otel_ctl.stop_sink(env) == "stopped the sink (pid 4242)"
    access = (otel_ctl.PROCESS_TERMINATE | otel_ctl.SYNCHRONIZE
              | otel_ctl.PROCESS_QUERY_LIMITED_INFORMATION)
    assert access == 0x00101001
    assert [c[0] for c in kernel.calls] == ["OpenProcess", "GetProcessTimes", "TerminateProcess",
                                            "WaitForSingleObject", "CloseHandle"]
    assert kernel.calls[0] == ("OpenProcess", access, False, 4242)
    handle = 0x100
    assert kernel.calls[2] == ("TerminateProcess", handle, 1)       # the handle that was checked
    assert kernel.calls[3] == ("WaitForSingleObject", handle, 200)
    assert kills == [4242] and kernel.closed == [handle]
    # the pid file was looked at again AFTER the handle was opened, before the end
    assert looks[0] == ("pid_file_state", 0) and looks[1] == ("pid_file_state", 1)


def test_windows_a_handle_whose_process_started_at_another_time_is_never_terminated(win):
    env, kernel, kills, _, info = win
    kernel.creation[4242] = (7 << 32) | 10                  # the pid now names another process
    with pytest.raises(otel.SettingsRefused, match="started at another time"):
        otel_ctl.stop_sink(env)
    assert kills == [] and "TerminateProcess" not in [c[0] for c in kernel.calls]
    assert kernel.closed == [0x100]


def test_windows_a_process_that_cannot_be_opened_is_refused_while_the_file_is_held(win):
    env, kernel, kills, _, _ = win
    kernel.open_ok = False
    with pytest.raises(otel.SettingsRefused, match="could not open the sink's process"):
        otel_ctl.stop_sink(env)
    assert kills == []


def test_windows_a_process_that_cannot_be_opened_with_the_file_already_stale_is_not_signalled(
        win, monkeypatch):
    env, kernel, kills, _, _ = win
    kernel.open_ok = False
    looks: list = []

    def state(path):
        looks.append(1)
        return ("alive", {"pid": 4242, "port": 4318, "start": (7 << 32) | 9}) if len(looks) == 1 \
            else ("stale", None)

    monkeypatch.setattr(otel, "pid_file_state", state)
    said = otel_ctl.stop_sink(env)
    assert said == ("the sink (pid 4242) exited before alr signalled it; no process was "
                    "signalled")
    assert kills == [] and "TerminateProcess" not in [c[0] for c in kernel.calls]


def test_windows_a_start_time_that_cannot_be_read_says_so_and_nothing_is_terminated(win):
    env, kernel, kills, _, _ = win
    kernel.creation.clear()                                 # GetProcessTimes fails
    with pytest.raises(otel.SettingsRefused, match="start time of the sink's process .* could "
                                                   "not be read") as err:
        otel_ctl.stop_sink(env)
    assert "another time" not in str(err.value)
    assert kills == [] and "TerminateProcess" not in [c[0] for c in kernel.calls]
    assert kernel.closed == [0x100]


def test_windows_a_file_another_sink_took_after_the_open_is_left(win, monkeypatch):
    env, kernel, kills, _, _ = win
    looks: list = []

    def state(path):
        looks.append(1)
        return ("alive", {"pid": 4242, "port": 4318, "start": (7 << 32) | 9} if len(looks) == 1
                else {"pid": 5151, "port": 4318, "start": 1})

    monkeypatch.setattr(otel, "pid_file_state", state)
    assert "now names another process (pid 5151)" in otel_ctl.stop_sink(env)
    assert kills == [] and kernel.closed == [0x100]


def test_windows_a_legacy_file_with_no_stamp_is_ended_by_the_handle_and_the_lock(win,
                                                                                  monkeypatch):
    env, kernel, kills, _, _ = win
    monkeypatch.setattr(otel, "pid_file_state", lambda path: (
        ("stale", None) if kills else ("alive", {"pid": 4242, "port": 4318})))
    assert otel_ctl.stop_sink(env) == "stopped the sink (pid 4242)"
    assert "GetProcessTimes" not in [c[0] for c in kernel.calls] and kills == [4242]


# --------------------------------------------------------------------------
# start's timeout: the sink is ended by its own pid file, never the child's pid
# --------------------------------------------------------------------------

class _Child:
    """The Popen child: on Windows a venv redirector (pid 1111), not the sink."""

    pid = 1111

    def __init__(self):
        self.terminated = 0

    def poll(self):
        return None

    def terminate(self):
        self.terminated += 1


def _timeout(home, monkeypatch, *, posix: bool, writes_pid_file: bool):
    env = _env(home)
    otel.sink_token(env)
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: posix)
    monkeypatch.setattr(otel_ctl, "WAIT_S", 0.05)
    monkeypatch.setattr(otel_ctl, "POLL_S", 0.01)
    child = _Child()
    spawned: list = []
    stops: list = []
    monkeypatch.setattr(otel_ctl, "spawn_sink",
                        lambda env, port: spawned.append(port) or child)
    monkeypatch.setattr(otel_ctl, "_answers", lambda url: (False, not spawned))
    monkeypatch.setattr(otel, "pid_file_state", lambda path: (
        ("alive", {"pid": 2222, "port": 4318}) if spawned and writes_pid_file else ("none", None)))
    monkeypatch.setattr(otel_ctl, "stop_sink",
                        lambda env: stops.append(env) or "stopped the sink (pid 2222)")
    with pytest.raises(otel.SettingsRefused) as refused:
        otel_ctl.run_sink(env, 4318, "t")
    return str(refused.value), child, stops


@pytest.mark.parametrize("posix", [True, False])
def test_a_sink_that_never_answers_is_stopped_by_its_pid_file_never_the_child(home, monkeypatch,
                                                                              posix):
    said, child, stops = _timeout(home, monkeypatch, posix=posix, writes_pid_file=True)
    assert child.terminated == 0, "start ended the child, which may be a redirector"
    assert len(stops) == 1
    assert said.startswith("the sink did not answer within 0.05 s, so it was stopped by its pid "
                           "file (stopped the sink (pid 2222)) (see ")
    assert said.endswith("); nothing was changed")


def test_posix_with_no_pid_file_the_child_is_the_sink_and_is_terminated(home, monkeypatch):
    said, child, stops = _timeout(home, monkeypatch, posix=True, writes_pid_file=False)
    assert child.terminated == 1 and stops == []
    assert said.startswith("the sink did not answer within 0.05 s, so it was stopped (see ")


def test_windows_with_no_pid_file_the_redirector_is_never_ended(home, monkeypatch):
    said, child, stops = _timeout(home, monkeypatch, posix=False, writes_pid_file=False)
    assert child.terminated == 0 and stops == []
    assert ("and it holds no pid file yet, so it was not stopped (alr otel stop ends it once it "
            "does)") in said


def test_a_pid_file_stop_refuses_is_named_in_the_start_refusal(home, monkeypatch):
    def refuse(env):
        raise otel.SettingsRefused("another alr otel command is checking the sink; try again")

    env = _env(home)
    otel.sink_token(env)
    child = _Child()
    spawned: list = []
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: False)
    monkeypatch.setattr(otel_ctl, "WAIT_S", 0.05)
    monkeypatch.setattr(otel_ctl, "POLL_S", 0.01)
    monkeypatch.setattr(otel_ctl, "spawn_sink", lambda env, port: spawned.append(port) or child)
    monkeypatch.setattr(otel_ctl, "_answers", lambda url: (False, not spawned))
    monkeypatch.setattr(otel, "pid_file_state", lambda path: (
        ("alive", {"pid": 2222, "port": 4318}) if spawned else ("none", None)))
    monkeypatch.setattr(otel_ctl, "stop_sink", refuse)
    with pytest.raises(otel.SettingsRefused, match="could not be stopped by its pid file "
                       r"\(another alr otel command is checking the sink; try again\)"):
        otel_ctl.run_sink(env, 4318, "t")
    assert child.terminated == 0


# --------------------------------------------------------------------------
# a busy check lock after the signal; a pid file changed at its removal
# --------------------------------------------------------------------------

BUSY = "another alr otel command is checking the sink; try again"


@pytest.mark.parametrize("posix", [True, False])
def test_a_busy_check_after_the_signal_is_named_and_the_settings_are_still_restored(
        home, monkeypatch, posix):
    import io
    import signal

    env = _env(home)
    settings = home / ".claude" / "settings.json"
    otel_ctl.claim_settings(env, settings, otel_ctl.wanted(4318, "T" * 32))
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: posix)
    sent: list = []
    if posix:
        monkeypatch.delattr(os, "pidfd_open", raising=False)
        monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
        if not hasattr(os, "getuid"):   # a Windows runner: the file's owner reads as uid 0
            monkeypatch.setattr(os, "getuid", lambda: 0, raising=False)
    else:
        kernel = FakeKernel32(sent)
        monkeypatch.setattr(otel_ctl, "_kernel32", lambda: kernel)

    def state(path):                    # held by 4242 until signalled; then the check is busy
        if sent:
            raise otel.CheckBusy(BUSY)
        return "alive", {"pid": 4242, "port": 4318}

    monkeypatch.setattr(otel, "pid_file_state", state)
    out = io.StringIO()
    assert otel_ctl.stop(env=env, home=home, out=out) == 0
    said = out.getvalue()
    assert sent in ([(4242, signal.SIGTERM)], [4242])
    assert (f"alr otel stop: asked the sink (pid 4242) to stop; whether it stopped was not "
            f"checked ({BUSY}); alr otel status tells\n") in said
    assert f"removed {', '.join(KEYS)} from {settings}" in said        # the restore still ran
    assert said.endswith("restart claude: a running claude keeps its old settings until it is "
                         "restarted\n")
    assert not settings.exists()


def test_windows_a_left_pid_file_that_changed_at_its_removal_is_named(win, monkeypatch):
    env, kernel, kills, _, _ = win
    monkeypatch.setattr(otel, "remove_stale", lambda p: otel.STALE_CHANGED)
    path = otel.pid_path(env)
    assert otel_ctl.stop_sink(env) == (
        f"stopped the sink (pid 4242); the pid file {path} changed while it was checked and "
        "was left as it is")
