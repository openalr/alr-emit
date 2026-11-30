"""A stand-in tmux for the tests: logs every call, plays back scripted screens.

State lives in the directory named by FAKE_TMUX_DIR: calls.jsonl (one argv per
line), screens/ (screen text, played in name order, the last one repeating) and
a counter. new-session creates the socket file; kill-server removes it; -V prints a version.
Flag files in that directory: fail-version, fail-new, fail-kill (the call fails), keep-socket
(kill-server leaves the file), server-gone (the server no longer answers).
"""
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_TMUX_DIR"])
argv = sys.argv[1:]
with (state / "calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\n")
sock = Path(argv[argv.index("-S") + 1]) if "-S" in argv else None
cmd = next((a for a in argv if a in ("new-session", "send-keys", "set-buffer", "paste-buffer",
                                      "capture-pane", "kill-server", "list-sessions", "has-session")), None)
if argv == ["-V"]:
    if (state / "fail-version").exists():
        print("no server", file=sys.stderr)
        sys.exit(1)
    print("tmux 3.4")
    sys.exit(0)
if cmd == "new-session":
    if (state / "fail-new").exists():
        print("create session failed", file=sys.stderr)
        sys.exit(1)
    sock.touch()
elif cmd == "kill-server":
    if (state / "fail-kill").exists():
        print("kill failed", file=sys.stderr)
        sys.exit(1)
    if sock is not None and not (state / "keep-socket").exists():
        sock.unlink(missing_ok=True)
elif cmd in ("list-sessions", "has-session"):
    gone = (state / "server-gone").exists()
    sys.exit(0 if sock is not None and sock.exists() and not gone else 1)
elif cmd == "capture-pane":
    names = sorted(p.name for p in (state / "screens").iterdir())
    n = int((state / "n").read_text()) if (state / "n").exists() else 0
    (state / "n").write_text(str(n + 1))
    sys.stdout.write((state / "screens" / names[min(n, len(names) - 1)]).read_text(encoding="utf-8") + "\n\n")
