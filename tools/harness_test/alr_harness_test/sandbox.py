"""The run sandbox: one fresh directory per run, and the environment that
keeps alr's own state inside it.

Layout of a run directory::

    <run>/home/        ALR_EMIT_HOME  (alr's state: sessions, journals)
    <run>/records.jsonl  ALR_EMIT_SINK  (the record file the emitter writes)
    <run>/config/      XDG_CONFIG_HOME (alr's user configuration)
    <run>/work/        the harness's working directory
    <run>/out/         screens saved on failure, result.json, config backups

The tool never reads, copies or writes a harness's credential or
configuration files. The one exception is a step that would change a
harness's user-level configuration: it is refused unless the operator allowed
it, and then ``UserConfigGuard`` saves a byte copy of exactly the files that
step changes and puts them back.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

# Variables alr reads. A value inherited from the operator's shell must not
# reach a run, so every ALR_* name is dropped before the run's own are set.
ALR_PREFIX = "ALR_"
ENV_HOME = "ALR_EMIT_HOME"
ENV_SINK = "ALR_EMIT_SINK"
UTF8 = "C.UTF-8"

# File names that hold credentials. The guard refuses them even when the
# operator allows user-config changes.
CREDENTIAL_NAMES = frozenset({
    ".credentials.json", "credentials.json", "auth.json", ".env", "api_key", "api_keys.json",
    "token", "tokens.json", "id_rsa", "id_ed25519",
})


class SandboxError(RuntimeError):
    """The sandbox refused something."""


class UserConfigRefused(SandboxError):
    """A step would change user-level harness configuration and was not allowed."""


@dataclass(frozen=True)
class RunSandbox:
    root: Path

    @classmethod
    def create(cls, base: Path | str, run_id: str | None = None) -> RunSandbox:
        base = Path(base)
        if not base.is_absolute():
            raise SandboxError("the runs directory must be a full path")
        run_id = run_id if run_id is not None else f"run-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{secrets.token_hex(3)}"
        if "/" in run_id or "\\" in run_id or run_id in {"", ".", ".."}:
            raise SandboxError(f"bad run id {run_id!r}")
        root = base / run_id
        root.mkdir(parents=True, exist_ok=False)  # never reuse a run directory
        box = cls(root)
        for d in (box.home, box.config, box.work, box.out):
            d.mkdir()
        return box

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def sink(self) -> Path:
        return self.root / "records.jsonl"

    @property
    def config(self) -> Path:
        return self.root / "config"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def out(self) -> Path:
        return self.root / "out"

    @property
    def sessions(self) -> Path:
        """Where alr keeps per-session journals under this run's home."""
        return self.home / "state" / "sessions"

    def contains(self, path: Path | str) -> bool:
        p = Path(os.path.abspath(path))
        return p == self.root or self.root in p.parents

    def env(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        """The environment for a harness process: ``base`` (default: the
        invoking user's, so the harness keeps its login) without any ALR_*
        variable, plus this run's own."""
        src = os.environ if base is None else base
        env = {k: v for k, v in src.items() if not k.startswith(ALR_PREFIX)}
        env.update({
            ENV_HOME: str(self.home),
            ENV_SINK: str(self.sink),
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_STATE_HOME": str(self.home / "xdg-state"),
            "LANG": UTF8,
            "LC_ALL": UTF8,
        })
        return env

    def socket_path(self) -> Path:
        return self.root / "t.sock"


class UserConfigGuard:
    """Context manager around a step that changes user-level config files.

    ``paths`` are exactly the files the step changes. Without ``allowed`` it
    raises ``UserConfigRefused`` on entry and touches nothing. With it, it
    saves a byte copy of each (or notes that it was absent) under ``backup_dir``
    and, on exit, success or not, puts every file back: contents and mode, or
    removal when it did not exist."""

    def __init__(self, paths: Iterable[Path | str], *, allowed: bool, backup_dir: Path | str) -> None:
        self.paths = [Path(p) for p in paths]
        self.allowed = allowed
        self.backup_dir = Path(backup_dir)
        self._saved: list[tuple[Path, bool, Path | None, int | None]] = []

    def __enter__(self):
        if not self.paths:
            return self
        if not self.allowed:
            raise UserConfigRefused(
                "this step would change user-level harness configuration "
                f"({', '.join(str(p) for p in self.paths)}); rerun with --allow-user-config to permit it")
        for p in self.paths:
            if not p.is_absolute():
                raise SandboxError(f"config path must be a full path: {p}")
            if p.name in CREDENTIAL_NAMES:
                raise SandboxError(f"{p.name} holds credentials; the tool never reads or writes it")
            if p.is_dir():
                raise SandboxError(f"{p} is a directory; name the files the step changes")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        for i, p in enumerate(self.paths):
            if p.exists():
                copy = self.backup_dir / f"{i}.bak"
                copy.write_bytes(p.read_bytes())
                self._saved.append((p, True, copy, stat.S_IMODE(p.stat().st_mode)))
            else:
                self._saved.append((p, False, None, None))
        manifest = [{"path": str(p), "existed": existed, "copy": str(c) if c else None}
                    for p, existed, c, _ in self._saved]
        (self.backup_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return self

    def __exit__(self, *exc: object) -> None:
        failures = []
        for p, existed, copy, mode in reversed(self._saved):
            try:
                if existed:
                    assert copy is not None and mode is not None
                    p.write_bytes(copy.read_bytes())
                    p.chmod(mode)
                elif p.exists():
                    p.unlink()
            except OSError as err:
                failures.append(f"{p}: {err}")
        self._saved = []
        if failures:
            raise SandboxError("could not restore: " + "; ".join(failures) +
                               f" (byte copies are in {self.backup_dir})")
