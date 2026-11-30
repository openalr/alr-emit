"""One way to replace a file whole: the shared atomic writer.

``write_atomic(path, data)`` writes ``data`` to a fresh temporary file in the
SAME directory (``tempfile.mkstemp``: a random name, created 0600 with
``O_EXCL``, so a planted file or link at a guessable name is never opened),
flushes and fsyncs it, then ``os.replace``s it over the target. A reader
sees the old file or the new one, never half of either.

Modes and links:

- a file already at the target keeps its mode (``shutil.copymode``);
- a new file takes the ``mode`` the caller passes, else the umask default
  (``0o666`` less the umask), as ``open(path, "w")`` would have made it;
- a target that is a symbolic link to an existing file is written at its
  resolved path, so a dotfile manager's link stays a link;
- a target that is a DANGLING link is refused (``DanglingLink``): writing
  through it would create a file wherever the link points.

This module imports nothing from the package, so any module may use it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import tempfile
import time
from pathlib import Path

# Windows refuses to replace a file another handle holds open without delete
# sharing; such a PermissionError is retried this long.
_SHARING_RETRY_S = 5.0
_SHARING_POLL_S = 0.01


class DanglingLink(OSError):
    """The target is a symbolic link whose target does not exist."""


def _umask_default() -> int:
    """``0o666`` less the process umask (read by setting it and putting it back)."""
    mask = os.umask(0o022)
    os.umask(mask)
    return 0o666 & ~mask


def resolve_target(path: str | os.PathLike[str]) -> Path:
    """The file a write to ``path`` must replace: ``path`` itself, or for a
    link to an existing file, the resolved file. A dangling link raises
    ``DanglingLink``."""
    target = Path(path)
    if not os.path.islink(target):
        return target
    real = Path(os.path.realpath(target))
    if not real.exists() or os.path.islink(real):
        raise DanglingLink(errno.ENOENT, "refused: a symbolic link to a missing file",
                           str(target))
    return real


def _replace(src: str, dst: Path) -> None:
    if os.name != "nt":
        os.replace(src, dst)
        return
    deadline = time.monotonic() + _SHARING_RETRY_S
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_SHARING_POLL_S)


def _stage(path: str | os.PathLike[str], data: bytes | str, mode: int | None,
           encoding: str) -> tuple[str, Path]:
    """Write ``data`` to a fresh same-directory temp with its final mode set,
    fsynced; return (temp name, target). The temp is removed on failure."""
    target = resolve_target(path)
    payload = data.encode(encoding) if isinstance(data, str) else bytes(data)
    try:
        existing = target.exists()
    except OSError:
        existing = False
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if existing:
            shutil.copymode(target, tmp)
        else:
            os.chmod(tmp, _umask_default() if mode is None else mode)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return tmp, target


def write_atomic(path: str | os.PathLike[str], data: bytes | str, *,
                 mode: int | None = None, encoding: str = "utf-8") -> Path:
    """Replace the file at ``path`` with ``data`` (``str`` is encoded with
    ``encoding``; no newline translation) atomically, and return the path
    written (the resolved file for a link). ``mode`` applies only to a NEW
    file; an existing file keeps its own."""
    tmp, target = _stage(path, data, mode, encoding)
    try:
        _replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return target


def write_all_atomic(files: list[tuple[str | os.PathLike[str], bytes | str]], *,
                     mode: int | None = None, encoding: str = "utf-8") -> list[Path]:
    """Write every file or none: each is staged (as ``write_atomic`` stages
    one) before any is put in place; a failure while staging leaves every
    target as it was and no temp behind."""
    staged: list[tuple[str, Path]] = []
    try:
        for path, data in files:
            staged.append(_stage(path, data, mode, encoding))
        for tmp, target in staged:
            _replace(tmp, target)
    finally:
        for tmp, _ in staged:
            with contextlib.suppress(FileNotFoundError, OSError):
                os.unlink(tmp)
    return [target for _, target in staged]
