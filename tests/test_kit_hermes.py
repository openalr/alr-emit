"""rc-0.1c: ``alr install hermes`` does the whole Hermes install,
and ``alr check`` reports a Hermes plugin that is not enabled or cannot load.

The cases are four Hermes install failures reported against rc-0.1b (no terminal
Hermes, plugin not enabled, the wrong Python, a stale gateway). Every test
runs a stand-in ``hermes`` (``fake_hermes``) against a scratch home: never a
real Hermes, pip or the network.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import alr_emit
import pytest
from alr_emit import kit
from alr_emit.display import clean
from alr_emit.viewer import cli
from fake_hermes import FakeHermes, hermes_home_of, hermes_left, make_wheel, profile_layout

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_REAL_INSTALLED_WHEEL = kit.installed_wheel
VERSION = alr_emit.__version__
WHEEL = f"alr_emit-{VERSION}-py3-none-any.whl"


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "scratch-home"
    path.mkdir()
    profile_layout(monkeypatch, path)
    return path


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def scratch_env(**extra):
    """An explicit environment the kit may start Hermes with: the test home guard
    refuses a child whose environment lacks the session's three scratch variables."""
    # SYSTEMROOT and USERPROFILE where the host has them: a Windows python may not start
    # without SYSTEMROOT, and finds no home (Path.home() reads USERPROFILE, not HOME)
    # without USERPROFILE (conftest points it at the session scratch on Windows)
    return {**{name: os.environ[name] for name in ("HOME", "ALR_EMIT_HOME", "ALR_EMIT_SINK")},
            **{name: os.environ[name] for name in ("SYSTEMROOT", "USERPROFILE")
               if name in os.environ},
            **extra}


def target_of(home: Path) -> Path:
    return hermes_home_of(home)


def install(home, *extra):
    return run("install", "hermes", "--home", str(home), *extra)


def check(home, *extra):
    return run("check", "--home", str(home), *extra)


def files_of(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


# --------------------------------------------------------------------------
# Terminal Hermes first (a Windows host may have none)
# --------------------------------------------------------------------------

def test_without_terminal_hermes_the_install_refuses_and_writes_nothing(home, capsys):
    code, out = install(home)
    assert code == 0 and "terminal Hermes was not found" in out       # the preview says so
    assert "--yes refuses until that is fixed" in out and "run again with --yes" not in out
    code, _ = install(home, "--yes")
    err = capsys.readouterr().err
    assert code == 1 and "terminal Hermes was not found" in err and "install" in err
    assert "nothing changed" in err
    assert files_of(home) == []


def test_without_terminal_hermes_on_windows_names_its_installer(home, tmp_path):
    local = tmp_path / "Local"
    (local / "hermes").mkdir(parents=True)
    harness = kit.hermes_harness(platform="win32", env={"LOCALAPPDATA": str(local), "PATH": ""})
    plan = harness.install(home)
    assert plan.blocker and "install.ps1" in plan.blocker and "PowerShell" in plan.blocker
    with pytest.raises(kit.KitError, match="terminal Hermes was not found"):
        kit.carry_out(plan, io.StringIO())
    assert files_of(local / "hermes") == []


@pytest.mark.smoke
def test_windows_finds_hermes_exe_in_the_hermes_bin_folder(home, tmp_path, fake_hermes):
    """Hermes's install.ps1 puts hermes.exe in %LOCALAPPDATA%\\hermes\\bin; an old
    PowerShell window may not have it on PATH yet."""
    local = tmp_path / "Local"
    hermes = local / "hermes"
    exe = fake_hermes.install_launcher(hermes / "bin", "hermes.exe")
    harness = kit.hermes_harness(platform="win32",
                                 env=scratch_env(LOCALAPPDATA=str(local), PATH=""))
    plan = harness.install(home)
    assert plan.blocker is None and str(exe) in "\n".join(plan.notes)
    out = io.StringIO()
    kit.carry_out(plan, out)
    assert ["plugins", "enable", "alr-emit"] in fake_hermes.argvs()
    assert fake_hermes.has_package(hermes)
    assert (hermes / "plugins" / "alr-emit" / "plugin.yaml").exists()


# --------------------------------------------------------------------------
# The whole install (the other three failures)
# --------------------------------------------------------------------------

def test_the_preview_names_every_step_and_runs_nothing(home, fake_hermes):
    code, out = install(home)
    assert code == 0 and "run again with --yes" in out
    assert "hermes plugins enable alr-emit" in out and "UV_FIND_LINKS" in out
    assert "gateway" in out and "prove" in out
    assert fake_hermes.calls() == []
    assert files_of(home) == []


@pytest.mark.smoke
def test_install_yes_does_the_whole_install(home, fake_hermes):
    code, out = install(home, "--yes")
    assert code == 0, out
    target = target_of(home)
    # the plugin, with alr-emit pinned in python_dependencies
    yaml = (target / "plugins" / "alr-emit" / "plugin.yaml").read_text(encoding="utf-8")
    assert f"  - alr-emit=={VERSION}\n" in yaml
    # the wheel, kept in a kit-owned directory
    kept = kit.hermes_wheels_dir(home) / WHEEL
    assert kept.read_bytes() == fake_hermes.wheel.read_bytes()
    calls = fake_hermes.calls()
    assert [c["argv"] for c in calls] == [
        ["--version"],
        ["plugins", "enable", "alr-emit"],
        ["gateway", "status"],
        ["--run-module", "alr_emit.kit"],
    ]
    assert all(c["HERMES_HOME"] == str(target) for c in calls)
    enable = calls[1]
    assert enable["UV_FIND_LINKS"] == str(kept.parent)
    assert all(c["UV_FIND_LINKS"] is None for c in calls if c is not enable)
    # Hermes's PM installed it (no pip, no uv into a Hermes environment)
    assert fake_hermes.has_package(target)
    assert not [c for c in calls if {"pip", "uv"} & set(c["argv"])]
    assert f"alr-emit {VERSION} loads under Hermes's own Python" in out
    assert "installed for hermes" in out
    # the probe was handed the installed plugin, loaded it and ran its register
    assert fake_hermes.probe_plugin_dirs() == [str(target / "plugins" / "alr-emit")]
    assert not (target / "plugins" / "alr-emit" / "__pycache__").exists()


def test_a_running_gateway_is_restarted(home, fake_hermes):
    fake_hermes.set("gateway", "running")
    code, out = install(home, "--yes")
    assert code == 0, out
    argvs = fake_hermes.argvs()
    assert argvs.index(["gateway", "restart"]) > argvs.index(["plugins", "enable", "alr-emit"])
    assert argvs.index(["--run-module", "alr_emit.kit"]) > argvs.index(["gateway", "restart"])
    assert "restarted the running gateway" in out


def test_a_gateway_whose_state_is_unknown_is_named_plainly(home, fake_hermes):
    fake_hermes.set("gateway", "unknown")
    code, out = install(home, "--yes")
    assert code == 0, out
    assert ["gateway", "restart"] not in fake_hermes.argvs()
    assert "hermes gateway restart" in out and "must be restarted" in out


def test_a_failed_restart_is_loud(home, fake_hermes, capsys):
    fake_hermes.set("gateway", "running")
    fake_hermes.set("fail-restart", "1")
    code, _ = install(home, "--yes")
    err = capsys.readouterr().err
    assert code == 1 and "gateway restart" in err and "could not restart" in err


def test_a_refused_enable_is_loud_and_names_hermes_s_answer(home, fake_hermes, capsys):
    fake_hermes.set("fail-enable", "plugin admission failed")
    code, _ = install(home, "--yes")
    err = capsys.readouterr().err
    assert code == 1 and "plugin admission failed" in err
    assert "install incomplete" in err and "alr install hermes --yes" in err
    assert ["--run-module", "alr_emit.kit"] not in fake_hermes.argvs()


def test_a_load_failure_logged_by_the_restart_is_superseded_when_the_probe_loads(
        home, fake_hermes, capsys):
    """A failed-load line the install's own gateway restart logged (the package was still
    being installed) is superseded once the probe loads the plugin under Hermes's own
    Python: a working install says it worked, and ``check`` reads the log from the proof on.
    A failure the probe sees still fails the install (test_a_shim_that_cannot_register...)."""
    target = target_of(home)
    (target / "logs").mkdir(parents=True)
    # an old failure, from before this install, is not this install's
    (target / "logs" / "errors.log").write_text(
        "Failed to load plugin 'alr-emit': No module named 'alr_emit'\n", encoding="utf-8")
    assert install(home, "--yes")[0] == 0
    capsys.readouterr()
    fake_hermes.set("gateway", "running")
    fake_hermes.set("restart-log", "Failed to load plugin 'alr-emit': boom")
    code, out = install(home, "--yes")
    err = capsys.readouterr().err
    assert code == 0, err
    assert "proved: alr-emit" in out and "1 failed-load line(s)" in out and "superseded" in out
    assert "incomplete" not in out + err
    assert "failed load" not in check(home)[1]


# A shim whose register() raises, and one that is not even Python: either
# must fail the install and alr check, not just an import of alr-emit.
BAD_SHIMS = {
    "register-raises": ("def register(ctx):\n    raise RuntimeError('boom from register')\n",
                        "fails to load or register: RuntimeError"),
    "syntax-error": ("def register(ctx)\n    pass\n", "SyntaxError"),
}


def _plugin_source(tmp_path, monkeypatch, init_text):
    """The package's plugins/ with the Hermes shim replaced by ``init_text``."""
    root = tmp_path / "pkg-plugins"
    (root / "hermes").mkdir(parents=True)
    for name in kit.HERMES_FILES:
        (root / "hermes" / name).write_bytes((PACKAGE_ROOT / "plugins" / "hermes" / name)
                                             .read_bytes())
    (root / "hermes" / "__init__.py").write_text(init_text, encoding="utf-8")
    monkeypatch.setattr(kit, "plugin_dir", lambda: root)
    return root


@pytest.mark.parametrize("shim", sorted(BAD_SHIMS))
def test_a_broken_shim_fails_the_install(home, fake_hermes, tmp_path, monkeypatch, capsys, shim):
    text, said = BAD_SHIMS[shim]
    _plugin_source(tmp_path, monkeypatch, text)
    code, out = install(home, "--yes")
    err = capsys.readouterr().err
    installed = target_of(home) / "plugins" / "alr-emit"
    # the substitution took effect: the broken shim is what was installed and probed
    assert (installed / "__init__.py").read_text(encoding="utf-8") == text
    assert code == 1, out
    assert fake_hermes.probe_plugin_dirs() == [str(installed)]
    assert "install incomplete" in err and "fails to load or register" in err and said in err
    assert "boom" not in err        # the class, never the plugin exception's message
    assert "alr install hermes --yes" in err and "installed for hermes" not in out


@pytest.mark.parametrize("shim", sorted(BAD_SHIMS))
def test_check_flags_a_broken_installed_shim(home, fake_hermes, shim):
    assert install(home, "--yes")[0] == 0
    code, out = check(home)
    assert code == 0 and "problem" not in out, out
    text, said = BAD_SHIMS[shim]
    shim_file = target_of(home) / "plugins" / "alr-emit" / "__init__.py"
    shim_file.write_text(text, encoding="utf-8")
    code, out = check(home)
    assert code == 1
    assert "problem: hermes: alr-emit is enabled but Hermes cannot load its plugin" in out
    assert said in out and "alr install hermes --yes" in out


def test_a_second_install_disables_then_enables_to_readmit_and_nudge(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    first = len(fake_hermes.calls())
    code, out = install(home, "--yes")
    assert code == 0, out
    argvs = fake_hermes.argvs()[first:]
    assert argvs[:3] == [["--version"], ["plugins", "disable", "alr-emit"],
                         ["plugins", "enable", "alr-emit"]]


def test_hermes_update_loses_the_package_check_names_it_and_install_restores_it(home, fake_hermes):
    """The rc-0.1c acceptance case, with a stand-in for the update."""
    assert install(home, "--yes")[0] == 0
    code, out = check(home)
    assert code == 0 and "hermes: alr-emit" in out and "problem" not in out, out
    fake_hermes.drop_package(target_of(home))
    code, out = check(home)
    assert code == 1
    assert "problem: hermes: alr-emit is enabled but Hermes cannot load it" in out
    assert "No module named 'alr_emit'" in out and "alr install hermes --yes" in out
    assert install(home, "--yes")[0] == 0
    code, out = check(home)
    assert code == 0 and "problem" not in out, out


def test_a_plugin_copied_by_hand_blocks_the_install_before_anything_runs(home, fake_hermes,
                                                                         capsys):
    """A plugin.yaml the kit did not write would never give Hermes alr-emit==<version>,
    so enabling it would fail again and again: the install says so up front."""
    plugin = target_of(home) / "plugins" / "alr-emit"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text("name: alr-emit\n", encoding="utf-8")
    code, out = install(home)
    assert code == 0 and "cannot apply yet" in out
    code, _ = install(home, "--yes")
    err = capsys.readouterr().err
    assert code == 1 and str(plugin / "plugin.yaml") in err and "move" in err
    assert fake_hermes.calls() == []
    assert (plugin / "plugin.yaml").read_text(encoding="utf-8") == "name: alr-emit\n"


# --------------------------------------------------------------------------
# A reinstall over current files still proves the install, or refuses
# --------------------------------------------------------------------------

def _no_file_changes(home):
    """The plugin files are current: what the kit would write is what is there."""
    plan = kit.get("hermes").install(home)
    assert plan.changes == [], [c.path for c in plan.changes]
    return plan


def test_current_files_but_hermes_gone_refuses(home, fake_hermes, monkeypatch, capsys):
    assert install(home, "--yes")[0] == 0
    capsys.readouterr()
    monkeypatch.setenv("PATH", "")
    plan = _no_file_changes(home)
    assert plan.empty and plan.blocker and "terminal Hermes was not found" in plan.blocker
    for extra in ((), ("--yes",)):
        code, out = install(home, *extra)
        err = capsys.readouterr().err
        assert code == 1, out
        assert "terminal Hermes was not found" in err and "nothing changed" in err


def test_current_files_but_the_wheel_gone_installs_from_the_index(home, fake_hermes,
                                                                  monkeypatch, capsys):
    assert install(home, "--yes")[0] == 0
    capsys.readouterr()
    (kit.hermes_wheels_dir(home) / WHEEL).unlink()
    monkeypatch.setattr(kit, "installed_wheel", lambda: None)
    fake_hermes.set("index", VERSION)
    first = len(fake_hermes.calls())
    code, out = install(home, "--yes")
    assert code == 0, out
    enable = [c for c in fake_hermes.calls()[first:] if c["argv"][:2] == ["plugins", "enable"]]
    assert [c["UV_FIND_LINKS"] for c in enable] == [None]


def test_current_files_and_all_healthy_yes_runs_the_probe(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    _no_file_changes(home)
    first = len(fake_hermes.calls())
    code, out = install(home, "--yes")
    assert code == 0, out
    argvs = fake_hermes.argvs()[first:]
    assert ["plugins", "enable", "alr-emit"] in argvs and argvs[-1] == ["--run-module",
                                                                         "alr_emit.kit"]
    assert "hermes: proved:" in out and "installed for hermes" in out


# --------------------------------------------------------------------------
# The wheel: Hermes's PM gets it through UV_FIND_LINKS, from a kit-owned directory
# --------------------------------------------------------------------------

def _no_direct_url(monkeypatch, url=None):
    """alr-emit as an index install (no direct_url.json) or from a non-file url."""
    class Dist:
        def read_text(self, name):
            return None if url is None else json.dumps({"url": url, "archive_info": {}})

    monkeypatch.setattr(kit.importlib.metadata, "distribution", lambda name: Dist())


@pytest.mark.parametrize("remote", [False, True])
def test_with_no_wheel_known_the_install_uses_the_index_pin(home, fake_hermes, monkeypatch,
                                                            remote):
    import urllib.parse
    # the real installed_wheel, over a distribution with no direct_url or a non-file one
    url = urllib.parse.urlunsplit(("https", "example.invalid", "/a.whl", "", "")) if remote else None
    with monkeypatch.context() as scoped:
        _no_direct_url(scoped, url)
        assert _REAL_INSTALLED_WHEEL() is None
    monkeypatch.setattr(kit, "installed_wheel", lambda: None)
    code, out = install(home)
    assert code == 0 and "run again with --yes" in out
    assert "with Hermes's own package sources" in out and "cannot apply" not in out
    assert "no wheel of alr-emit" not in out and "UV_FIND_LINKS=" not in out
    assert fake_hermes.calls() == [] and files_of(home) == []
    fake_hermes.set("index", VERSION)
    code, out = install(home, "--yes")
    assert code == 0, out
    yaml = (target_of(home) / "plugins" / "alr-emit" / "plugin.yaml").read_text(encoding="utf-8")
    assert f"  - alr-emit=={VERSION}\n" in yaml
    enable = [c for c in fake_hermes.calls() if c["argv"][:2] == ["plugins", "enable"]]
    assert [(c["UV_FIND_LINKS"], c["UV_NO_INDEX"]) for c in enable] == [(None, None)]
    assert not kit.hermes_wheels_dir(home).exists()
    assert fake_hermes.has_package(target_of(home))
    assert "keep the wheel" not in out


def test_the_index_pin_is_exact_and_a_missing_index_version_fails_loudly(home, fake_hermes,
                                                                         monkeypatch, capsys):
    monkeypatch.setattr(kit, "installed_wheel", lambda: None)
    fake_hermes.set("index", "9.9.9")           # the index holds another version only
    code, out = install(home, "--yes")
    assert code == 1
    assert not fake_hermes.has_package(target_of(home))


def test_a_named_wheel_beats_the_index(home, fake_hermes, monkeypatch, tmp_path):
    monkeypatch.setattr(kit, "installed_wheel", lambda: None)
    fake_hermes.set("index", VERSION)
    wheel = make_wheel(tmp_path / "mine", VERSION)
    code, out = install(home, "--wheel", str(wheel), "--yes")
    assert code == 0, out
    assert "with Hermes's own package sources" not in out
    enable = [c for c in fake_hermes.calls() if c["argv"][:2] == ["plugins", "enable"]]
    assert [(c["UV_FIND_LINKS"], c["UV_NO_INDEX"]) for c in enable] == [
        (str(kit.hermes_wheels_dir(home)), "1")]


def test_a_named_wheel_is_used_and_kept(home, fake_hermes, monkeypatch, tmp_path):
    monkeypatch.setattr(kit, "installed_wheel", lambda: None)
    wheel = make_wheel(tmp_path / "mine", VERSION)
    code, out = install(home, "--wheel", str(wheel), "--yes")
    assert code == 0, out
    assert (kit.hermes_wheels_dir(home) / WHEEL).read_bytes() == wheel.read_bytes()
    # the next run finds the kept copy on its own (the recovery after a hermes update)
    wheel.unlink()
    assert install(home, "--yes")[0] == 0


def test_a_wheel_of_another_version_is_refused(home, fake_hermes, tmp_path, capsys):
    wheel = make_wheel(tmp_path / "old", "0.0.9")
    code, _ = install(home, "--wheel", str(wheel), "--yes")
    err = capsys.readouterr().err
    assert code == 1 and "0.0.9" in err and VERSION in err
    assert files_of(home) == []


def test_a_file_that_is_not_the_wheel_is_refused(home, fake_hermes, tmp_path, capsys):
    bogus = tmp_path / "x" / WHEEL
    bogus.parent.mkdir()
    bogus.write_bytes(b"not a zip")
    code, _ = install(home, "--wheel", str(bogus), "--yes")
    assert code == 1 and "not an alr-emit wheel" in capsys.readouterr().err


def test_wheel_is_for_hermes_only(home, tmp_path, capsys):
    assert run("install", "grok", "--home", str(home), "--wheel", str(tmp_path))[0] == 1
    assert "hermes harness only" in capsys.readouterr().err


def test_installed_wheel_reads_pep_610_direct_url(tmp_path, monkeypatch):
    wheel = make_wheel(tmp_path / "w", VERSION)

    class Dist:
        def read_text(self, name):
            assert name == "direct_url.json"
            return json.dumps({"url": wheel.as_uri(), "archive_info": {}})

    monkeypatch.setattr(kit.importlib.metadata, "distribution", lambda name: Dist())
    assert kit.installed_wheel() == wheel
    wheel.unlink()
    assert kit.installed_wheel() is None


def test_installed_wheel_is_none_for_a_checkout(monkeypatch):
    class Dist:
        def read_text(self, name):
            return json.dumps({"url": "file:///src/openalr-emit", "dir_info": {"editable": True}})

    monkeypatch.setattr(kit.importlib.metadata, "distribution", lambda name: Dist())
    assert kit.installed_wheel() is None


# --------------------------------------------------------------------------
# Uninstall: the hand step is gone
# --------------------------------------------------------------------------

# kit's own hand-step line, printed only when terminal Hermes is not found; its
# fixed words before the config.yaml path
HAND_STEP_HEAD = kit.HERMES_HAND_STEP.split("{config}")[0]


def hand_step_of(home: Path) -> str:
    """The hand-step line as the uninstall prints it for ``home``'s Hermes."""
    return kit.HERMES_HAND_STEP.format(config=clean(target_of(home) / "config.yaml"))


@pytest.mark.smoke
def test_uninstall_disables_the_plugin_and_removes_the_kit_s_files(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    fake_hermes.set("gateway", "running")
    first = len(fake_hermes.calls())
    code, out = run("uninstall", "hermes", "--home", str(home), "--yes")
    assert code == 0, out
    argvs = fake_hermes.argvs()[first:]
    assert ["plugins", "disable", "alr-emit"] in argvs and ["gateway", "restart"] in argvs
    # what is left is Hermes's own config.yaml, with alr-emit out of plugins.enabled
    assert files_of(home) == hermes_left(home)
    assert "alr-emit" not in (target_of(home) / "config.yaml").read_text(encoding="utf-8")
    # no hand step: kit's own line is not printed (the removed /alr-plan skill's text,
    # which the uninstall shows, may say "by hand" in its own words)
    assert hand_step_of(home) not in out and HAND_STEP_HEAD not in out


def test_uninstall_without_hermes_names_the_hand_step(home, fake_hermes, monkeypatch):
    assert install(home, "--yes")[0] == 0
    monkeypatch.setenv("PATH", "")
    code, out = run("uninstall", "hermes", "--home", str(home), "--yes")
    assert code == 0, out
    assert "hermes plugins disable alr-emit" in out and hand_step_of(home) in out
    assert not (target_of(home) / "plugins" / "alr-emit").exists()
    assert not (kit.hermes_wheels_dir(home)).exists()


def test_two_hermes_homes_share_the_kept_wheel_until_the_last_uninstall(home, fake_hermes,
                                                                        tmp_path):
    a, b = tmp_path / "ha", tmp_path / "hb"
    a.mkdir()
    b.mkdir()
    for h in (a, b):
        assert install(home, "--hermes-home", str(h), "--yes")[0] == 0
    run("uninstall", "hermes", "--home", str(home), "--hermes-home", str(a), "--yes")
    assert (kit.hermes_wheels_dir(home) / WHEEL).exists()
    run("uninstall", "hermes", "--home", str(home), "--hermes-home", str(b), "--yes")
    assert not (home / ".alr-emit").exists()


# --------------------------------------------------------------------------
# alr check flags an installed-but-not-enabled plugin, and one that cannot load
# --------------------------------------------------------------------------

def _copy_plugin_by_hand(target: Path, pinned: bool = True) -> None:
    plugin = target / "plugins" / "alr-emit"
    plugin.mkdir(parents=True)
    for name in kit.HERMES_FILES:
        (plugin / name).write_bytes((PACKAGE_ROOT / "plugins" / "hermes" / name).read_bytes())
    if pinned:
        text = (plugin / "plugin.yaml").read_text(encoding="utf-8")
        (plugin / "plugin.yaml").write_text(kit.pin_plugin_yaml(text, VERSION), encoding="utf-8")


def test_check_without_a_hermes_plugin_says_nothing_of_hermes(home, fake_hermes, tmp_path,
                                                             monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    code, out = check(home)
    assert code == 1 and "hermes" not in out
    assert fake_hermes.calls() == []


def test_check_flags_an_installed_but_not_enabled_plugin(home, fake_hermes):
    _copy_plugin_by_hand(target_of(home))
    code, out = check(home)
    assert code == 1
    assert "problem: hermes: alr-emit is installed but not enabled" in out
    assert "alr install hermes --yes" in out


def test_check_json_carries_the_hermes_lines_the_text_prints(home, fake_hermes):
    import json

    _copy_plugin_by_hand(target_of(home))
    code, out = check(home)
    jcode, jout = check(home, "--json")
    doc = json.loads(jout)
    assert (jcode, code) == (1, 1) and doc["ok"] is False
    assert doc["hermes"]["checked"] is True and doc["records_unavailable"]
    lines = doc["hermes"]["lines"]
    assert lines and all(item["level"] in ("problem", "ok") for item in lines)
    printed = [x for x in out.splitlines() if x.startswith(("problem: hermes: ", "hermes: "))]
    assert printed == [("problem: hermes: " if item["level"] == "problem" else "hermes: ")
                       + item["text"] for item in lines]


def test_check_flags_a_disabled_plugin(home, fake_hermes):
    target = target_of(home)
    _copy_plugin_by_hand(target)
    (target / "config.yaml").write_text(
        "plugins:\n  enabled: [alr-emit]\n  disabled:\n    - 'alr-emit'\n", encoding="utf-8")
    code, out = check(home)
    assert code == 1 and "plugins.disabled" in out


def test_check_flags_an_older_plugin_without_python_dependencies(home, fake_hermes):
    target = target_of(home)
    _copy_plugin_by_hand(target, pinned=False)
    text = (target / "plugins" / "alr-emit" / "plugin.yaml").read_text(encoding="utf-8")
    rc01b = text.split("python_dependencies:")[0]
    (target / "plugins" / "alr-emit" / "plugin.yaml").write_text(rc01b, encoding="utf-8")
    (target / "config.yaml").write_text("plugins:\n  enabled:\n  - alr-emit\n", encoding="utf-8")
    code, out = check(home)
    assert code == 1 and "python_dependencies" in out and "alr install hermes --yes" in out


def test_check_says_when_it_cannot_find_hermes_to_prove_the_load(home, fake_hermes, monkeypatch):
    assert install(home, "--yes")[0] == 0
    monkeypatch.setenv("PATH", "")
    code, out = check(home)
    assert code == 1 and "terminal Hermes was not found" in out


def test_check_flags_a_load_failure_logged_since_the_install(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    log = target_of(home) / "logs" / "errors.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write("2026-10-23 ERROR Failed to load plugin 'alr-emit': ImportError: x\n")
    code, out = check(home)
    assert code == 1 and "Failed to load plugin 'alr-emit': ImportError: x" in out


def test_check_with_no_records_still_reports_hermes(home, fake_hermes, tmp_path, monkeypatch):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "none.jsonl"))
    assert install(home, "--yes")[0] == 0
    code, out = check(home)
    assert code == 0 and "no records yet" in out and "loads under Hermes's own Python" in out


def test_check_hermes_home_names_the_directory(home, fake_hermes, tmp_path):
    named = tmp_path / "named"
    named.mkdir()
    assert install(home, "--hermes-home", str(named), "--yes")[0] == 0
    code, out = check(home, "--hermes-home", str(named))
    assert code == 0 and str(named) in out


# --------------------------------------------------------------------------
# The probe Hermes runs, and the one process the kit may start
# --------------------------------------------------------------------------

def _probe_env(tmp_path, plugin):
    env = {k: v for k, v in os.environ.items() if k not in ("HERMES_HOME", kit.PROBE_PLUGIN_ENV)}
    env.update(HOME=str(tmp_path / "probe-home"), ALR_EMIT_SINK=str(tmp_path / "r.jsonl"))
    if plugin is not None:
        env[kit.PROBE_PLUGIN_ENV] = str(plugin)
    return env


def test_the_probe_module_answers_with_its_version(tmp_path):
    plugin = PACKAGE_ROOT / "plugins" / "hermes"
    proc = subprocess.run([sys.executable, "-m", "alr_emit.kit"], cwd=PACKAGE_ROOT,
                          env=_probe_env(tmp_path, plugin),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = [ln for ln in proc.stdout.splitlines() if ln.startswith(kit.PROBE_MARK + " ")]
    assert len(line) == 1
    answer = json.loads(line[0].split(" ", 1)[1])
    assert answer["version"] == VERSION
    # it loaded the named plugin and ran its register (8 hooks + one per installed command)
    assert answer["plugin"] == str(plugin) and answer["registered"] == 8 + len(kit.INSTALLED_COMMANDS)


def test_the_probe_module_with_no_plugin_named_fails_loudly(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "alr_emit.kit"], cwd=PACKAGE_ROOT,
                          env=_probe_env(tmp_path, None),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 1
    assert proc.stdout.startswith(kit.PROBE_FAIL_MARK + " ")


def test_the_shipped_plugin_yaml_declares_alr_emit_once_and_the_kit_pins_it():
    text = (PACKAGE_ROOT / "plugins" / "hermes" / "plugin.yaml").read_text(encoding="utf-8")
    assert "python_dependencies:\n  - alr-emit\n" in text
    pinned = kit.pin_plugin_yaml(text, VERSION)
    assert pinned.count("alr-emit==") == 1 and f"  - alr-emit=={VERSION}\n" in pinned
    with pytest.raises(kit.KitError):
        kit.pin_plugin_yaml("name: alr-emit\n", VERSION)


@pytest.mark.parametrize("text,enabled,disabled", [
    ("plugins:\n  enabled:\n    - alr-emit\n    - other\n", {"alr-emit", "other"}, set()),
    ("plugins:\n  enabled:\n  - alr-emit\n  disabled: []\n", {"alr-emit"}, set()),
    ("plugins:\n  enabled: [alr-emit, \"x\"]\n  disabled: ['alr-emit']\n",
     {"alr-emit", "x"}, {"alr-emit"}),
    ("model: x\nplugins:\n  enabled: []\nother:\n  enabled:\n    - alr-emit\n", set(), set()),
    ("plugins: {}\n", set(), set()),
    ("", set(), set()),
])
def test_plugin_lists_read_from_config_yaml(text, enabled, disabled):
    assert kit.plugin_lists(text) == (enabled, disabled)


def test_try_md_quotes_what_the_hermes_install_does_word_for_word():
    text = (PACKAGE_ROOT / "kit" / "TRY.md").read_text(encoding="utf-8")
    for step in kit.HERMES_DOES:
        assert f"\n{step}\n" in text, step


def test_the_hermes_install_step_3_says_both_wheel_paths():
    """The preview's step 3 reads true on its own line, with a wheel or with none."""
    step = kit.HERMES_DOES[2]
    assert step.startswith("3. Runs `hermes plugins enable alr-emit`")
    assert "With a wheel at hand it keeps the wheel in `~/.alr-emit/kit/hermes-wheels/`" in step
    assert "names that folder in `UV_FIND_LINKS`, with the package index off" in step
    assert ("with none it sets no `UV_FIND_LINKS`, and Hermes's "
            "package manager installs `alr-emit==<this version>` from PyPI") in step


def test_the_preview_prints_each_install_step_wrapped_to_80_columns(home, fake_hermes,
                                                                    monkeypatch):
    """Every step of the preview's list is at most 80 columns wide, and the lines of a step
    read, joined, as the step TRY.md quotes (the PyPI path included: step 3 says it)."""
    monkeypatch.setattr(kit, "installed_wheel", lambda: None)
    code, out = install(home)
    assert code == 0
    lines = out.splitlines()
    first = lines.index("With --yes, the install then does all of this:") + 1
    shown = []
    for step in kit.HERMES_DOES:
        got = [lines[first]]
        first += 1
        while lines[first].startswith("     "):
            got.append(lines[first])
            first += 1
        assert max(len(line) for line in got) <= 80, got
        assert len(got) > 1, step
        shown.append(" ".join(line.strip() for line in got))
    assert shown == [f"  {s}".strip() for s in kit.HERMES_DOES]
    assert "no wheel of alr-emit" not in out


def test_the_plugin_readme_installs_with_the_kit_only():
    """A hand copy could overwrite the pinned plugin.yaml with an unpinned one,
    so the plugin's own README (and the shim's docstring) name the kit's
    install, check and uninstall, and no hand copy or pip step."""
    readme = (PACKAGE_ROOT / "plugins" / "hermes" / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Install\n", 1)[1].split("\n## ", 1)[0]
    for needed in ("`alr install hermes --yes`", "`alr check`", "`alr uninstall hermes",
                   "https://openalr.org/"):
        assert needed in section, needed
    assert "kit/TRY.md" not in readme   # not in the wheel
    shim = (PACKAGE_ROOT / "plugins" / "hermes" / "__init__.py").read_text(encoding="utf-8")
    for text in (readme, shim.split('"""')[1]):
        low = text.lower()
        assert "pip install" not in low and "python environment" not in low
        assert "copy this directory" not in low and "drop this directory" not in low
        assert "copy it into" not in low


def test_fake_hermes_is_not_a_real_one(fake_hermes):
    assert isinstance(fake_hermes, FakeHermes)
    # found as the kit finds it (shutil.which: PATHEXT on Windows, where the launcher is
    # hermes.cmd and a bare "hermes" would be started as hermes.exe)
    launcher = shutil.which("hermes")
    assert launcher, os.environ["PATH"]
    assert "(fake)" in subprocess.run([launcher, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=60).stdout


def test_the_kit_starts_no_process_but_hermes():
    """kit.py is the one module that may import subprocess (the no-network test
    exempts it for this alone), and only ``_run_hermes`` uses it, to run the
    resolved ``hermes`` launcher."""
    import ast

    tree = ast.parse(Path(kit.__file__).read_text(encoding="utf-8"))
    assert not [n for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module == "subprocess"]
    where = {}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "subprocess"):
                    where.setdefault(fn.name, set()).add(node.attr)
    assert where == {"_run_hermes": {"run", "DEVNULL", "TimeoutExpired"}}


# A phrase may be wrapped across lines of a preview: any white space between its words.
_PRE_RELEASE = re.compile(r"\brc-?0\.\d|kit/TRY\.md|\(alr\s+installed\s+from\s+PyPI\)")


def test_the_pre_release_check_finds_a_phrase_wrapped_across_lines():
    assert _PRE_RELEASE.search("the kit (alr installed\n     from PyPI) runs")
    assert _PRE_RELEASE.search("(alr installed from PyPI)")


def test_no_pre_release_label_in_what_the_hermes_install_previews_or_writes(home, fake_hermes):
    code, preview = install(home)
    assert code == 0 and not _PRE_RELEASE.search(preview), preview
    code, out = install(home, "--yes")
    assert code == 0, out
    assert not _PRE_RELEASE.search(out), out
    written = [p for p in target_of(home).rglob("*") if p.is_file()
               and p.suffix in (".yaml", ".py", ".md")]
    assert {p.name for p in written} >= {"plugin.yaml", "__init__.py", "README.md", "SKILL.md"}
    for path in written:
        assert not _PRE_RELEASE.search(path.read_text(encoding="utf-8")), path
    # the plugin README points to the published documentation
    readme = (target_of(home) / "plugins" / "alr-emit" / "README.md").read_text(encoding="utf-8")
    assert "https://openalr.org/" in readme


def test_check_names_an_unpinned_plugin_as_a_copy_from_an_earlier_build(home, fake_hermes):
    assert install(home, "--yes")[0] == 0
    yaml = target_of(home) / "plugins" / "alr-emit" / "plugin.yaml"
    yaml.write_text("name: alr-emit\nversion: \"0.1.0\"\n", encoding="utf-8")
    code, out = check(home)
    flat = " ".join(out.split())
    assert "declares no alr-emit in python_dependencies (a copy from an earlier build)" in flat, out
    assert not _PRE_RELEASE.search(out), out
