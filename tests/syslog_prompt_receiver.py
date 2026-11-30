"""A syslog receiver that the tests run as a process of its own.

It reads each connection to the end of the sender's stream, then at once
either closes it (a TCP FIN, and under TLS no close_notify of its own) or
resets it (a zero linger), as a prompt receiver on the same host might.
Standard library only, so it runs with ``python -I``.

Usage: syslog_prompt_receiver.py HOST PORT_FILE LOG_FILE END CONNECTIONS PARENT [CERT KEY]

``END`` is ``fin`` or ``reset``; with ``CERT`` and ``KEY`` it serves TLS. Once
it listens (on ``HOST``, port 0) it writes its port to ``PORT_FILE``, and it
appends one line per connection to ``LOG_FILE``: ``read <bytes>``, or
``error <name>``. Every socket has a timeout (an accept waits at most
``ACCEPT_TIMEOUT_S``); it serves at most ``CONNECTIONS`` connections, one
after another, then exits.

``PARENT`` is the pid of the process that started it. It never outlives
that process: within ``PARENT_POLL_S`` of its parent's end (by any signal,
SIGKILL included) it exits with ``PARENT_GONE``. Its parent is compared,
not looked up: once the parent has ended, ``os.getppid()`` names whoever
adopted it, which was alive alongside the parent and so cannot carry its
pid, even if that pid is used again later.

``--as-parent PID_FILE ARGS...`` runs it as a stand-in parent instead: that
process starts the receiver (``ARGS``, with its own pid as ``PARENT``) in a
session of its own, writes the receiver's pid to ``PID_FILE`` and waits, at
most ``PARENT_WAIT_S``, to be killed.
"""

from __future__ import annotations

import os
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True      # ``-I`` ignores PYTHONDONTWRITEBYTECODE; write no cache
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # ``-I`` leaves it out
import refuse_real_home  # noqa: F401  (refuses a real home at import, before any write)

TIMEOUT_S = 10.0
ACCEPT_TIMEOUT_S = 3.0
PARENT_POLL_S = 0.05
PARENT_GONE = 3
PARENT_WAIT_S = 30.0


def command(host: str, port_file: str, log_file: str, end: str, connections: int,
            parent: int, cert: str | None = None, key: str | None = None) -> list[str]:
    """The command line that runs this receiver."""
    argv = [sys.executable, "-I", os.path.abspath(__file__), host, port_file, log_file, end,
            str(connections), str(parent)]
    return argv + ([cert, key] if cert else [])


def exit_with_parent(parent: int) -> None:
    """End this process, at once, when ``parent`` is no longer its parent."""
    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(PARENT_POLL_S)
        os._exit(PARENT_GONE)

    if os.getppid() != parent:          # it ended before this process got here
        os._exit(PARENT_GONE)
    threading.Thread(target=watch, daemon=True).start()


def serve_one(listener: socket.socket, context: ssl.SSLContext | None, end: str) -> str:
    conn, _ = listener.accept()
    conn.settimeout(TIMEOUT_S)
    stream = conn
    try:
        if context is not None:
            stream = context.wrap_socket(conn, server_side=True)
        size = 0
        while True:
            chunk = stream.recv(65536)      # under TLS the sender's close_notify reads as b""
            if not chunk:
                break
            size += len(chunk)
        if end == "reset":
            stream.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        return f"read {size}"
    except OSError as exc:
        return f"error {type(exc).__name__}"
    finally:
        stream.close()                      # at once, and without a close_notify


def as_parent(pid_file: str, args: list[str]) -> int:
    """Start the receiver as a child of this process, note its pid, and wait to be killed."""
    child = subprocess.Popen(command(*args[:5], os.getpid(), *args[5:]),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    written = pid_file + ".part"
    with open(written, "w", encoding="utf-8") as out:
        out.write(str(child.pid))
    os.replace(written, pid_file)
    time.sleep(PARENT_WAIT_S)
    child.kill()
    child.wait(TIMEOUT_S)
    return 1


def main(argv: list[str]) -> int:
    if argv[1:2] == ["--as-parent"]:
        return as_parent(argv[2], argv[3:])
    host, port_file, log_file, end, connections, parent = argv[1:7]
    exit_with_parent(int(parent))
    if end not in ("fin", "reset"):
        raise SystemExit(f"unknown end: {end}")
    context = None
    if len(argv) > 7:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(argv[7], argv[8])
    with socket.socket() as listener, open(log_file, "a", encoding="utf-8") as log:
        listener.settimeout(ACCEPT_TIMEOUT_S)
        listener.bind((host, 0))
        listener.listen(4)
        written = port_file + ".part"
        with open(written, "w", encoding="utf-8") as out:
            out.write(str(listener.getsockname()[1]))
        os.replace(written, port_file)
        for _ in range(int(connections)):
            try:
                line = serve_one(listener, context, end)
            except OSError as exc:              # nobody connected in time
                log.write(f"accept {type(exc).__name__}\n")
                return 1
            log.write(line + "\n")
            log.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
