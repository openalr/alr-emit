"""The process's own stdout and stderr, made safe to write to (rc-0.1i re-cut B1, B2)."""

from __future__ import annotations

import sys


def own_streams() -> None:
    """The process's own stdout and stderr, made safe to write to: a character the
    stream's encoding cannot show is written as ``?`` and never raises (the encoding
    itself is left alone), and stdout is line-buffered, so each line appears as it
    is written even when stdout is a pipe (an ssh run with no terminal). A stream
    that cannot be reconfigured (a replaced one) is left as it is."""
    for stream, line_buffered in ((sys.stdout, True), (sys.stderr, False)):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if line_buffered:
                reconfigure(errors="replace", line_buffering=True)
            else:
                reconfigure(errors="replace")
        except (OSError, ValueError):
            pass
