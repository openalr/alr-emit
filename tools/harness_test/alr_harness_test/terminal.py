"""The terminal interface and its tmux backend.

``Terminal`` is what a scenario drives: type literal text, press Enter (always
a separate send), paste (bracketed), read the screen, wait until the screen is
idle, kill. ``TmuxTerminal`` is the one backend today; it always talks to its
own tmux server, named by the full path of a socket file (``tmux -S``), and
never to the default server or to one in the shared socket directory.
"""

from __future__ import annotations

import abc
import contextlib
import os
import shlex
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

WIDTH = 200
HEIGHT = 50
SESSION = "alrht"
TMUX_CALL_TIMEOUT_S = 15.0
# AF_UNIX socket paths are limited to about 104 bytes on common systems.
SOCKET_PATH_MAX = 100


class TerminalError(RuntimeError):
    """The terminal could not do what was asked."""


class IdleTimeout(TerminalError):
    """The screen did not settle (or the marker did not appear) in time.

    ``screen_path`` is the saved copy of the last screen, or None."""

    def __init__(self, message: str, screen_path: Path | None, screen: str) -> None:
        super().__init__(message)
        self.screen_path = screen_path
        self.screen = screen


class Terminal(abc.ABC):
    """What a scenario needs from a terminal."""

    @abc.abstractmethod
    def send_literal(self, text: str) -> None:
        """Type ``text`` as literal characters. A newline in it is refused."""

    @abc.abstractmethod
    def send_enter(self) -> None:
        """Press Enter."""

    @abc.abstractmethod
    def paste(self, text: str) -> None:
        """Paste ``text`` (newlines allowed) as one bracketed paste."""

    @abc.abstractmethod
    def screen(self) -> str:
        """The whole screen and its scrollback, wrapped lines joined."""

    @abc.abstractmethod
    def wait_idle(self, marker: str, stable_for: float = 1.0, timeout: float = 30.0) -> str:
        """Return the screen once ``marker`` is on it and it has not changed for
        ``stable_for`` seconds. Raise ``IdleTimeout`` after ``timeout``."""

    @abc.abstractmethod
    def kill(self) -> None:
        """End the terminal and everything in it. Safe to call twice."""

    def send_line(self, text: str) -> None:
        """Literal text, then Enter as its own send."""
        self.send_literal(text)
        self.send_enter()


def refuse_newline(text: str) -> None:
    if "\n" in text or "\r" in text:
        raise ValueError("a literal newline in a send is refused; use send_enter() or paste()")


class TmuxTerminal(Terminal):
    """A command running in a detached tmux session on a private server."""

    def __init__(self, command: Sequence[str], *, socket_path: Path | str,
                 cwd: Path | str | None = None,
                 env: Mapping[str, str] | None = None, out_dir: Path | str | None = None,
                 tmux: str = "tmux", width: int = WIDTH, height: int = HEIGHT,
                 popen_env: Mapping[str, str] | None = None, session: str | None = None) -> None:
        self.socket_path = self._checked_socket_path(Path(socket_path))
        self.tmux = tmux
        self.out_dir = Path(out_dir) if out_dir is not None else None
        self._session = session or f"{SESSION}-{uuid.uuid4().hex[:8]}"
        self._killed = False
        self._baseline: str | None = None
        self._saved = 0
        # The tmux client itself runs with UTF-8 locale variables so that
        # non-ASCII literals are not mangled on their way to the server.
        self._client_env = dict(os.environ if popen_env is None else popen_env)
        self._client_env.update({"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
        pairs = [f"{k}={v}" for k, v in (env or {}).items()]
        pairs += ["LANG=C.UTF-8", "LC_ALL=C.UTF-8", "TERM=xterm-256color"]
        shell_cmd = shlex.join(["env", *pairs, *command])
        args = ["new-session", "-d", "-s", self._session, "-x", str(width), "-y", str(height)]
        if cwd is not None:
            args += ["-c", str(cwd)]
        args.append(shell_cmd)
        try:
            self._run(args)
        except BaseException:
            with contextlib.suppress(TerminalError):  # the start's own error is the one to report
                self.kill()
            raise

    # -- plumbing --------------------------------------------------------

    @staticmethod
    def _checked_socket_path(socket_path: Path) -> Path:
        if not socket_path.is_absolute():
            raise ValueError("socket_path must be a full path")
        if len(str(socket_path)) > SOCKET_PATH_MAX:
            raise ValueError(f"socket path is too long for a unix socket ({len(str(socket_path))} bytes)")
        return socket_path

    def _base(self) -> list[str]:
        # -f /dev/null: never read a configuration file; -u: UTF-8 regardless of locale.
        return [self.tmux, "-u", "-f", "/dev/null", "-S", str(self.socket_path)]

    def _run(self, args: Sequence[str], *, check: bool = True) -> subprocess.CompletedProcess:
        """One tmux call. Any way it can fail (an exit status when ``check``, a
        timeout, a tmux that cannot be run) is a ``TerminalError``."""
        try:
            proc = subprocess.run([*self._base(), *args], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, encoding="utf-8",
                                  timeout=TMUX_CALL_TIMEOUT_S, env=self._client_env,
                                  start_new_session=True, check=False)
        except (subprocess.SubprocessError, OSError) as exc:
            raise TerminalError(f"tmux {args[0]} failed: {exc}") from exc
        if check and proc.returncode != 0:
            raise TerminalError(f"tmux {args[0]} failed ({proc.returncode}): {proc.stderr.strip()}")
        return proc

    def _mark(self) -> None:
        self._baseline = self.screen()

    # -- Terminal --------------------------------------------------------

    def send_literal(self, text: str) -> None:
        refuse_newline(text)
        self._mark()
        self._run(["send-keys", "-t", self._session, "-l", "--", text])

    def send_enter(self) -> None:
        self._mark()
        self._run(["send-keys", "-t", self._session, "Enter"])

    def paste(self, text: str) -> None:
        self._mark()
        buf = f"{self._session}-buf"
        self._run(["set-buffer", "-b", buf, "--", text])
        # -p: wrap in bracketed-paste codes when the application asked for them; -d: drop the buffer.
        self._run(["paste-buffer", "-p", "-d", "-b", buf, "-t", self._session])

    def screen(self) -> str:
        proc = self._run(["capture-pane", "-p", "-J", "-S", "-", "-t", self._session])
        return proc.stdout.rstrip("\n")

    def wait_idle(self, marker: str, stable_for: float = 1.0, timeout: float = 30.0,
                  poll: float = 0.1, require_change: bool = True) -> str:
        deadline = time.monotonic() + timeout
        baseline = self._baseline if require_change else None
        last = None
        since = time.monotonic()
        changed = baseline is None
        while True:
            now = time.monotonic()
            cur = self.screen()
            if cur != last:
                last, since = cur, now
            if baseline is not None and cur != baseline:
                changed = True
            if changed and marker in cur and now - since >= stable_for:
                self._baseline = None
                return cur
            if now >= deadline:
                path = self.save_screen("idle-timeout", cur)
                why = "marker not on screen" if marker not in cur else "screen kept changing or never changed"
                raise IdleTimeout(f"no idle screen with marker {marker!r} within {timeout}s ({why}); "
                                  f"last screen saved to {path}", path, cur)
            time.sleep(poll)

    def save_screen(self, label: str, screen: str | None = None) -> Path | None:
        """Write the screen (or ``screen``) to the output directory; None if there is none."""
        if self.out_dir is None:
            return None
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._saved += 1
        path = self.out_dir / f"{label}-{self._saved}.txt"
        path.write_text((self.screen() if screen is None else screen) + "\n", encoding="utf-8")
        return path

    def kill(self) -> None:
        """Kill this terminal's server, then remove its socket file.

        When kill-server fails and the server still answers (or cannot be
        asked), the socket file is left in place, so the server stays
        reachable, and a ``TerminalError`` names it. When the server had
        already gone (its command ended), a socket file left behind is removed."""
        if self._killed:
            return
        self._killed = True
        try:
            proc = self._run(["kill-server"], check=False)
            failed = None if proc.returncode == 0 else f"exit {proc.returncode}: {proc.stderr.strip()}"
        except TerminalError as exc:
            failed = str(exc)
        if failed is not None:
            try:
                answers = self._run(["list-sessions"], check=False).returncode == 0
            except TerminalError:
                answers = True  # it cannot be asked, so it is not known to be gone
            if answers:
                raise TerminalError(f"tmux kill-server failed ({failed}); the server on {self.socket_path} "
                                    "may still be running, and its socket file is left in place")
        deadline = time.monotonic() + 3.0
        while self.socket_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass

    def server_alive(self) -> bool:
        """True while this terminal's own server answers."""
        if self._killed:
            return False
        return self._run(["list-sessions"], check=False).returncode == 0

    def has_session(self) -> bool:
        """True while this terminal's session exists on its own server."""
        if self._killed:
            return False
        return self._run(["has-session", "-t", self._session], check=False).returncode == 0


class TmuxPlan(TmuxTerminal):
    """A TmuxTerminal that runs nothing: each tmux call it would make is kept,
    as its full argv, in calls. The dry run prints these, so what it shows
    is what the same methods send on a live run."""

    def __init__(self, command: Sequence[str], *, socket_path: Path | str, **kwargs: object) -> None:
        self.calls: list[list[str]] = []
        super().__init__(command, socket_path=socket_path, popen_env={}, **kwargs)  # type: ignore[arg-type]

    @staticmethod
    def _checked_socket_path(socket_path: Path) -> Path:
        return socket_path  # a placeholder such as "<run dir>/t.sock" is fine: nothing connects

    def _run(self, args: Sequence[str], *, check: bool = True) -> subprocess.CompletedProcess:
        argv = [*self._base(), *args]
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def take(self) -> list[list[str]]:
        """The calls kept since the last take."""
        calls, self.calls = self.calls, []
        return calls


class WindowsTerminal(Terminal):
    """The Windows backend, a later addition. Constructing it raises, so nothing silently pretends."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("the Windows terminal backend is not implemented yet; only TmuxTerminal exists")

    def send_literal(self, text: str) -> None: raise NotImplementedError
    def send_enter(self) -> None: raise NotImplementedError
    def paste(self, text: str) -> None: raise NotImplementedError
    def screen(self) -> str: raise NotImplementedError
    def wait_idle(self, marker: str, stable_for: float = 1.0, timeout: float = 30.0) -> str: raise NotImplementedError
    def kill(self) -> None: raise NotImplementedError


# Real tmux is used only when the operator asks for it: on some hosts reading
# a screen (capture-pane) brings the tmux server down.
REAL_TMUX_ENV = "ALR_HARNESS_REAL_TMUX"


def real_tmux_allowed(env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """(True, "") when ``ALR_HARNESS_REAL_TMUX=1`` is set, else (False, why)."""
    env = os.environ if env is None else env
    if env.get(REAL_TMUX_ENV) == "1":
        return True, ""
    return False, (f"real tmux is off: set {REAL_TMUX_ENV}=1 to use it, on a host where tmux can "
                   "show a screen (reading one crashes the tmux server on some hosts)")


def tmux_available(tmux: str = "tmux") -> bool:
    from shutil import which
    return which(tmux) is not None


def tmux_usable(socket_path: Path | str, tmux: str = "tmux",
                env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """Whether real tmux may be used here and answers: (True, "") or (False, why).

    Nothing runs unless ``ALR_HARNESS_REAL_TMUX=1`` is set. Then it runs
    ``tmux -V``, starts a throwaway session on a private server at
    ``socket_path`` and asks that server ``has-session``. It never reads a
    screen (no capture-pane), and it kills the server afterwards."""
    ok, why = real_tmux_allowed(env)
    if not ok:
        return False, why
    from shutil import which
    if which(tmux) is None:
        return False, "tmux is not installed"
    term = None
    try:
        version = subprocess.run([tmux, "-V"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=TMUX_CALL_TIMEOUT_S, start_new_session=True, check=False)
        if version.returncode != 0:
            return False, f"tmux is not usable here: tmux -V failed ({version.returncode})"
        term = TmuxTerminal(["sleep", "5"], socket_path=socket_path, tmux=tmux)
        answered = term.has_session()
        term.kill()
        if not answered:
            return False, "tmux is not usable here: its server does not answer has-session"
        return True, ""
    except (TerminalError, subprocess.SubprocessError, OSError, ValueError) as exc:
        if term is not None:
            with contextlib.suppress(TerminalError):
                term.kill()
        return False, f"tmux is not usable here: {exc}"
