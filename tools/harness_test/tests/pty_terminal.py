"""A test-only Terminal on a pseudo-terminal with a small screen model.

It lets the scenario tests run where tmux is missing or unusable. It follows
the Terminal interface: literal text, Enter, bracketed paste (only once the
program asked for it), a screen, idle waiting, kill.
"""

import os
import pty
import re
import select
import signal
import subprocess
import time

from alr_harness_test.terminal import IdleTimeout, Terminal, refuse_newline

CSI = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]")


class PtyTerminal(Terminal):
    def __init__(self, command, *, env, cwd, out_dir=None):
        master, slave = pty.openpty()
        self.master = master
        self.proc = subprocess.Popen(list(command), stdin=slave, stdout=slave, stderr=slave, env=env,
                                     cwd=cwd, close_fds=True, start_new_session=True)
        os.close(slave)
        self.raw = b""
        self.out_dir = out_dir
        self.bracketed = False
        self._baseline = None
        self._saved = 0

    def _pump(self, timeout=0.0):
        while select.select([self.master], [], [], timeout)[0]:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.raw += chunk
            timeout = 0.0

    def _send(self, data: bytes):
        self._baseline = self.screen()
        os.write(self.master, data)

    def send_literal(self, text):
        refuse_newline(text)
        self._send(text.encode("utf-8"))

    def send_enter(self):
        self._send(b"\r")

    def paste(self, text):
        self._pump()
        self.bracketed = b"\x1b[?2004h" in self.raw
        body = text.replace("\n", "\r").encode("utf-8")
        self._send(b"\x1b[200~" + body + b"\x1b[201~" if self.bracketed else body)

    def screen(self):
        self._pump(0.05)
        text = CSI.sub(b"", self.raw).decode("utf-8", "replace")
        lines, cur = [], []
        for ch in text:
            if ch == "\n":
                lines.append("".join(cur))
                cur = []
            elif ch == "\r":
                continue
            elif ch == "\b":
                if cur:
                    cur.pop()
            else:
                cur.append(ch)
        lines.append("".join(cur))
        return "\n".join(lines).rstrip("\n")

    def wait_idle(self, marker, stable_for=1.0, timeout=30.0, poll=0.05, require_change=True):
        deadline = time.monotonic() + timeout
        baseline = self._baseline if require_change else None
        changed = baseline is None
        last, since = None, time.monotonic()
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
                path = None
                if self.out_dir is not None:
                    self.out_dir.mkdir(parents=True, exist_ok=True)
                    self._saved += 1
                    path = self.out_dir / f"idle-timeout-{self._saved}.txt"
                    path.write_text(cur + "\n", encoding="utf-8")
                raise IdleTimeout(f"no idle screen with marker {marker!r}", path, cur)
            time.sleep(poll)

    def kill(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=5)
        try:
            os.close(self.master)
        except OSError:
            pass
