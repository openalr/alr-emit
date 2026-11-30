"""A stand-in for a coding-agent terminal UI, for the offline tests.

Prints a prompt marker, echoes what is typed, takes bracketed pastes, and
answers a few scripted commands. When the run's ALR_EMIT_HOME and
ALR_EMIT_SINK are set, an alr command is answered by alr's own command code
(``alr_emit.commands``), so what it shows and what it journals are alr's own
words, and a plain prompt is a turn written the way an adapter writes one.
Run it as a script; it never starts anything else and never touches a path
outside the ones named by its environment.
"""

import os
import sys
import termios
import time
import tty

PROMPT = "fake> "
PASTE_ON, PASTE_OFF = b"\x1b[200~", b"\x1b[201~"
SESSION_ID = "fake-1"


def out(text: str) -> None:
    sys.stdout.write(text.replace("\n", "\r\n"))
    sys.stdout.flush()


class Emitter:
    """alr's command core and turn journal, under ALR_EMIT_HOME and ALR_EMIT_SINK only.

    Nothing here composes a reply: ``command`` prints what ``commands.run``
    returns, and that call writes the session's changes and replies journals.
    A turn is journalled by ``commands.turn_start`` and its record is stamped
    by ``commands.stamp_eager`` and appended through alr's own sink."""

    def __init__(self, harness: str) -> None:
        from alr_emit import commands
        from alr_emit.sink import JsonlSink

        self.commands = commands
        self.harness = harness
        self.ctx = commands.Context(harness=harness, session_id=SESSION_ID, env=dict(os.environ),
                                    cwd=os.getcwd())
        self.sink = JsonlSink(os.environ["ALR_EMIT_SINK"])

    def command(self, text: str) -> str | None:
        result = self.commands.run(text, self.ctx)
        return None if result is None else result.text

    def turn(self, text: str) -> str:
        line = self.commands.turn_start(self.ctx)
        n = line["n"]
        tags, _task_class, _basis = self.commands.turn_tags(self.ctx, n)
        record = {"alr_schema": "alr/0.1", "alr_id": f"fake-alr-{n}", "request_id": f"fake-request-{n}",
                  "session_id": SESSION_ID, "harness": self.harness, "model": "fake-model",
                  "tokens": {"input": 1, "output": 1}, "tags": tags}
        self.sink(self.commands.stamp_eager(record, n))
        self.commands.mark_emitted(self.ctx, n)
        return "ok: " + text


EMITTER = (Emitter(os.environ.get("FAKE_HARNESS", "claude-code"))
           if os.environ.get("ALR_EMIT_HOME") and os.environ.get("ALR_EMIT_SINK") else None)


def answer(text: str) -> str | None:
    """The scripted reply to one submitted line (None ends the program)."""
    if EMITTER is not None and text.startswith("/alr-"):
        reply = EMITTER.command(text)
        if reply is not None:
            return reply
    if EMITTER is not None and not text.startswith("/"):
        return EMITTER.turn(text)
    if text == "/quit":
        return None
    if text.startswith("/echo "):
        return "echo: " + text[6:]
    if text.startswith("/slow "):
        time.sleep(float(text[6:]))
        return "slow done"
    if text == "/len":
        return "len: 0"
    return "ok: " + text


def main() -> int:
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    out("\x1b[?2004h")  # ask for bracketed paste
    out("fake-tui ready\n" + PROMPT)
    line = bytearray()
    pasted = False
    buf = b""
    try:
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                return 0
            buf += chunk
            while buf:
                if buf.startswith(PASTE_ON):
                    buf, pasted = buf[len(PASTE_ON):], True
                    continue
                if buf.startswith(PASTE_OFF):
                    buf, pasted = buf[len(PASTE_OFF):], False
                    n = line.count(b"\n") + 1
                    out(f"[pasted {n} lines]")
                    continue
                if PASTE_ON.startswith(buf[:1]) and len(buf) < len(PASTE_ON) and PASTE_ON.startswith(buf):
                    break  # wait for the rest of an escape sequence
                byte, buf = buf[:1], buf[1:]
                if pasted:
                    line += b"\n" if byte in (b"\r", b"\n") else byte
                    continue
                if byte in (b"\r", b"\n"):
                    text = line.decode("utf-8", "replace")
                    line.clear()
                    reply = answer(text.replace("\n", "|")) if "\n" in text else answer(text)
                    if "\n" in text:
                        reply = f"got {text.count(chr(10)) + 1} lines: " + text.replace("\n", "|")
                    if reply is None:
                        out("\nbye\n")
                        return 0
                    out("\n" + reply + "\n" + PROMPT)
                elif byte == b"\x7f":
                    if line:
                        line.pop()
                        out("\b \b")
                else:
                    line += byte
                    sys.stdout.buffer.write(byte)
                    sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


if __name__ == "__main__":
    sys.exit(main())
