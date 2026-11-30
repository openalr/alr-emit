"""A stand-in ``hermes`` launcher for the kit's Hermes tests (rc-0.1c).

It is a small Python script put on ``PATH`` (or into ``<hermes home>/bin`` as
``hermes.exe`` for the Windows layout). It never reaches a real Hermes, pip
or the network. It acts out what a probe in a scratch Hermes home saw of
Hermes v0.22.2:

- ``plugins enable alr-emit`` runs the plugin manager's dependency check: with a pinned
  ``python_dependencies`` line it installs ``alr-emit==X`` when ``$UV_FIND_LINKS``
  holds that wheel, else refuses ``DependencyConflict`` (observed of v0.22.2 with no
  index holding the pin). The "index" scenario, an index serving ``alr-emit==X`` while
  ``$UV_NO_INDEX`` is unset, is MODELLED on how a package manager resolves a pin, not
  observed on Hermes v0.22.2;
- ``--run-module alr_emit.kit`` answers only while the package is in
  "Hermes's environment", and then RUNS the real probe module in a
  subprocess with the test's python, so the installed plugin is really
  loaded and its ``register`` really runs;
- ``gateway status`` / ``gateway restart`` follow a scenario file.

"Hermes's environment" lives in the fake's own state directory, keyed by
``$HERMES_HOME``, so a test can drop the package (what a ``hermes update``
may do) without touching the Hermes home. ``config.yaml`` is written into
``$HERMES_HOME``, as Hermes does.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import refuse_real_home  # noqa: F401  (refuses a real home at import, before any write)

PACKAGE_ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r'''#!{python}
import hashlib, json, os, sys
from pathlib import Path

state = Path({state!r})
home = Path(os.environ.get("HERMES_HOME", ""))
argv = sys.argv[1:]
with open(state / "calls.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": argv, "HERMES_HOME": os.environ.get("HERMES_HOME"),
                         "UV_FIND_LINKS": os.environ.get("UV_FIND_LINKS"),
                         "UV_NO_INDEX": os.environ.get("UV_NO_INDEX")}}) + "\n")
env = state / "env" / (hashlib.sha256(str(home).encode()).hexdigest()[:16] + ".json")
config = home / "config.yaml"


def scenario(name, default=""):
    p = state / name
    return p.read_text(encoding="utf-8").strip() if p.exists() else default


def enabled():
    if not config.exists():
        return []
    out, inside = [], False
    for line in config.read_text(encoding="utf-8").splitlines():
        if line.strip() == "enabled:":
            inside = True
        elif inside and line.lstrip().startswith("- "):
            out.append(line.split("- ", 1)[1].strip())
        elif inside:
            inside = False
    return out


def write_enabled(names):
    text = "plugins:\n  enabled:\n" + "".join(f"  - {{n}}\n" for n in names)
    if not names:
        text = "plugins:\n  enabled: []\n"
    config.write_text(text, encoding="utf-8")


if argv == ["--version"]:
    print("Hermes Agent v0.22.2 (fake)")
    sys.exit(0)
if argv[:2] == ["plugins", "enable"] and len(argv) == 3:
    if scenario("fail-enable"):
        print("Error: " + scenario("fail-enable"), file=sys.stderr)
        sys.exit(1)
    plugin = home / "plugins" / argv[2] / "plugin.yaml"
    if not plugin.exists():
        print(f"Plugin '{{argv[2]}}' not found", file=sys.stderr)
        sys.exit(1)
    pins = [l.split("- ", 1)[1].strip() for l in plugin.read_text(encoding="utf-8").splitlines()
            if l.strip().startswith("- alr-emit")]
    if pins:
        version = pins[0].split("==", 1)[1] if "==" in pins[0] else None
        links = os.environ.get("UV_FIND_LINKS")
        name = f"alr_emit-{{version}}-py3-none-any.whl"
        wheel = Path(links) / name if links and version else None
        # An index (the "index" scenario file names the version it holds) serves the pin
        # unless the index is off, as a real package manager's would.
        from_index = (not os.environ.get("UV_NO_INDEX") and version
                      and scenario("index") == version)
        if not from_index and (wheel is None or not wheel.exists()):
            print("DependencyConflict: Because alr-emit was not found in the package registry "
                  f"and plugin alr-emit depends on {{pins[0]}}, ...", file=sys.stderr)
            sys.exit(1)
        env.parent.mkdir(parents=True, exist_ok=True)
        env.write_text(json.dumps({{"version": version}}), encoding="utf-8")
    if argv[2] not in enabled():
        write_enabled([*enabled(), argv[2]])
    print(f"Plugin {{argv[2]}} enabled.")
    if pins:
        print("Restart the gateway for the plugin to take effect")
    sys.exit(0)
if argv[:2] == ["plugins", "disable"] and len(argv) == 3:
    write_enabled([n for n in enabled() if n != argv[2]])
    print(f"Plugin {{argv[2]}} disabled.")
    if scenario("disable-says"):   # one more line, written as UTF-8 whatever the console is
        sys.stdout.flush()
        sys.stdout.buffer.write((scenario("disable-says") + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()
    sys.exit(0)
if argv == ["gateway", "status"]:
    s = scenario("gateway", "stopped")
    if s == "running":
        print("Gateway running (manual): PID 12345, not a service")
    elif s == "stopped":
        print("Gateway is not running")
    else:
        print("gateway: status unavailable")
    sys.exit(0)
if argv == ["gateway", "restart"]:
    if scenario("fail-restart"):
        print("Error: could not restart", file=sys.stderr)
        sys.exit(1)
    if scenario("restart-log"):
        (home / "logs").mkdir(parents=True, exist_ok=True)
        with open(home / "logs" / "errors.log", "a", encoding="utf-8") as fh:
            fh.write(scenario("restart-log") + "\n")
    print("Gateway restarted")
    sys.exit(0)
if argv == ["--run-module", "alr_emit.kit"]:
    if not env.exists():
        print("ModuleNotFoundError: No module named 'alr_emit'", file=sys.stderr)
        sys.exit(1)
    # The REAL probe module, run in a subprocess with the test's python (as
    # Hermes runs it under its own): it loads the installed plugin and runs
    # its register(). The fake's "environment" stands in for which alr-emit
    # Hermes's Python holds, so its version replaces the real one on success.
    import subprocess
    child = dict(os.environ)
    child["PYTHONPATH"] = {package!r} + os.pathsep + child.get("PYTHONPATH", "")
    child["HOME"] = str(state / "probe-home")
    child["ALR_EMIT_SINK"] = str(state / "probe-home" / "records.jsonl")
    with open(state / "probe-env.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"ALR_EMIT_PROBE_PLUGIN": os.environ.get("ALR_EMIT_PROBE_PLUGIN")}})
                 + "\n")
    proc = subprocess.run([sys.executable, "-m", "alr_emit.kit", *argv[2:]], env=child,
                          cwd={package!r}, capture_output=True, text=True, timeout=60)
    sys.stderr.write(proc.stderr)
    version = json.loads(env.read_text(encoding="utf-8"))["version"]
    for line in proc.stdout.splitlines():
        if line.startswith("alr-emit-probe "):
            answer = json.loads(line.split(" ", 1)[1])
            answer.update(version=version, file="/fake/env/alr_emit/__init__.py")
            line = "alr-emit-probe " + json.dumps(answer)
        print(line)
    sys.exit(proc.returncode)
print("fake hermes: unknown command " + " ".join(argv), file=sys.stderr)
sys.exit(2)
'''


WINDOWS = os.name == "nt"


def _distlib_launcher() -> bytes:
    """pip's console-script launcher (distlib's ``t64.exe``): a real Windows program that
    runs the zip appended to it with the python its ``#!`` line names, as pip's own
    ``.exe`` scripts do."""
    import importlib.util
    import platform

    spec = importlib.util.find_spec("pip._vendor.distlib")
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("fake_hermes: a hermes.exe needs pip's distlib launcher (t64.exe)")
    name = "t64-arm.exe" if platform.machine().upper() in ("ARM64", "AARCH64") else "t64.exe"
    return (Path(next(iter(spec.submodule_search_locations))) / name).read_bytes()


def windows_launcher(directory: Path, name: str, script: str) -> Path:
    """A launcher Windows can start: ``hermes.exe`` is distlib's launcher with the script
    appended as a zip's ``__main__.py``; any other name is ``<stem>.cmd`` running the
    script (kept beside it as ``<stem>-script.py``) with the test's python."""
    stem = name.rsplit(".", 1)[0] if name.lower().endswith((".exe", ".cmd")) else name
    if name.lower().endswith(".exe"):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as zf:
            zf.writestr("__main__.py", script)
        path = directory / name
        path.write_bytes(_distlib_launcher() + b'#!"' + os.fsencode(sys.executable) + b'"\n'
                         + packed.getvalue())
        return path
    body = directory / f"{stem}-script.py"
    body.write_text(script, encoding="utf-8")
    path = directory / f"{stem}.cmd"
    path.write_bytes(f'@"{sys.executable}" "{body}" %*\r\n'.encode())
    return path


def make_wheel(directory: Path, version: str) -> Path:
    """A minimal wheel file named and shaped as alr-emit's (it is never installed)."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"alr_emit-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"alr_emit-{version}.dist-info/METADATA",
                    f"Metadata-Version: 2.1\nName: alr-emit\nVersion: {version}\n")
        zf.writestr("alr_emit/__init__.py", f'__version__ = "{version}"\n')
    return path


class FakeHermes:
    def __init__(self, root: Path):
        self.root = root
        self.state = root / "state"
        self.state.mkdir(parents=True)
        (self.state / "calls.jsonl").touch()
        self.bin = root / "bin"

    def install_launcher(self, directory: Path, name: str = "hermes") -> Path:
        """The launcher, as the platform runs one: off Windows the script itself (its
        ``#!`` line names the test's python). Windows runs no script by its ``#!``
        line and starts a name without an extension as ``<name>.exe``, so there the
        script sits beside a real launcher (``windows_launcher``)."""
        directory.mkdir(parents=True, exist_ok=True)
        script = SCRIPT.format(python=sys.executable, state=str(self.state),
                               package=str(PACKAGE_ROOT))
        if WINDOWS:
            return windows_launcher(directory, name, script)
        path = directory / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        return path

    def calls(self) -> list[dict]:
        text = (self.state / "calls.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line]

    def argvs(self) -> list[list[str]]:
        return [c["argv"] for c in self.calls()]

    def set(self, name: str, value: str | None) -> None:
        path = self.state / name
        if value is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(value, encoding="utf-8")

    def env_file(self, hermes_home: Path) -> Path:
        key = hashlib.sha256(str(hermes_home).encode()).hexdigest()[:16]
        return self.state / "env" / f"{key}.json"

    def probe_plugin_dirs(self) -> list[str | None]:
        """The ``ALR_EMIT_PROBE_PLUGIN`` each probe run was handed."""
        path = self.state / "probe-env.jsonl"
        if not path.exists():
            return []
        return [json.loads(ln)["ALR_EMIT_PROBE_PLUGIN"]
                for ln in path.read_text(encoding="utf-8").splitlines() if ln]

    def has_package(self, hermes_home: Path) -> bool:
        return self.env_file(hermes_home).exists()

    def drop_package(self, hermes_home: Path) -> None:
        """What a ``hermes update`` that re-locks without the wheel may do."""
        self.env_file(hermes_home).unlink(missing_ok=True)


def profile_layout(monkeypatch, home: Path) -> None:
    """``home`` laid out as a user profile: LOCALAPPDATA under it, as Windows has it, so
    the kit's default Hermes home (``kit.hermes_dir``) is inside the scratch home on
    every platform (off Windows it is ``<home>/.hermes`` and LOCALAPPDATA is not read)."""
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))


def hermes_home_of(home: Path) -> Path:
    """The Hermes home the kit installs into for ``home`` on this platform."""
    from alr_emit import kit

    return kit.hermes_dir(home)


def hermes_left(home: Path) -> list[str]:
    """What an uninstall leaves in ``home``: the Hermes home's directories and Hermes's own
    ``config.yaml`` (its CLI wrote it), as ``files_of`` lists them."""
    rel = hermes_home_of(home).relative_to(home)
    dirs = [Path(*rel.parts[:i + 1]).as_posix() for i in range(len(rel.parts))]
    return sorted([*dirs, (rel / "config.yaml").as_posix()])


def path_with(directory: Path) -> str:
    """A PATH naming only ``directory`` (the fake needs nothing else)."""
    return str(directory) + os.pathsep
