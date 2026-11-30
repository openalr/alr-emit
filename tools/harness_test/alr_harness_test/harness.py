"""What the tool knows about each harness: how to start it, how to ask its
version, and which text on screen means it is ready for input."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

VERSION_TIMEOUT_S = 15.0
_VERSION = re.compile(r"\d+(?:\.\d+)+(?:[-+.\w]*)?")


class ProbeError(RuntimeError):
    """The harness binary could not be found or did not report a version."""


@dataclass(frozen=True)
class HarnessProfile:
    name: str
    binary: str
    command: tuple[str, ...]
    version_args: tuple[str, ...]
    # Text that is on screen when the harness waits for input. The first live
    # run per harness may need it adjusted: --marker overrides it.
    marker: str


PROFILES: dict[str, HarnessProfile] = {
    "claude-code": HarnessProfile("claude-code", "claude", ("claude",), ("--version",), "? for shortcuts"),
    "grok": HarnessProfile("grok", "grok", ("grok",), ("--version",), ">"),
    "hermes": HarnessProfile("hermes", "hermes", ("hermes",), ("--version",), ">"),
}


def which(binary: str, env: Mapping[str, str]) -> str | None:
    return shutil.which(binary, path=env.get("PATH"))


def probe_version(profile: HarnessProfile, env: Mapping[str, str]) -> str:
    """Run ``<binary> --version`` and return the version text (the number if
    one is there, else the first line). Only the live path calls this."""
    exe = which(profile.binary, env)
    if exe is None:
        raise ProbeError(f"{profile.binary} is not on PATH")
    try:
        proc = subprocess.run([exe, *profile.version_args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=dict(env),
                              timeout=VERSION_TIMEOUT_S, start_new_session=True, check=False)
    except (subprocess.SubprocessError, OSError) as exc:
        raise ProbeError(f"{profile.binary} {' '.join(profile.version_args)} failed: {exc}") from exc
    text = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or not text:
        raise ProbeError(f"{profile.binary} {' '.join(profile.version_args)} gave no version (exit {proc.returncode})")
    first = text.splitlines()[0].strip()
    found = _VERSION.search(first)
    return (found.group(0) if found else first)[:60]


def start_command(profile: HarnessProfile, extra: Sequence[str] = ()) -> list[str]:
    return [*profile.command, *extra]
