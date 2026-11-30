"""The test home guard on Windows: the real home comes from the OS profile API.

Windows has no password database, so ``home_guard`` asks the OS for the profile
directory of this process's user (``windows_profile_dir``), never an environment
variable. These run on every platform: the Windows branch is chosen by
``home_guard._WINDOWS``, and here that flag, ``pwd`` and the profile source are
replaced, so the branch runs on Linux too, both with an API that names a FAKE real
home under tmp_path and with one that fails (the guard must then refuse, never pass).
The last test asks the real API, where it exists.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import home_guard
import pytest

MESSAGE = home_guard.GUARD_MESSAGE
pytestmark = pytest.mark.smoke
# What the tests and conftest.py overwrite: none of them may move the real home.
OVERWRITTEN = ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA")


def _as_windows(patch: pytest.MonkeyPatch, source) -> None:
    patch.setattr(home_guard, "_WINDOWS", True)
    patch.setattr(home_guard, "pwd", None)
    patch.setattr(home_guard, "windows_profile_dir", source)


@pytest.fixture
def windows_home(tmp_path):
    """Run as Windows, with the profile API naming a fake real home, for one test. The
    replacement is undone when this fixture is torn down, before tmp_path is removed."""
    home = tmp_path / "fake-profile"
    home.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        _as_windows(patch, lambda: str(home))
        yield home


def _scratch(tmp_path: Path) -> dict[str, str]:
    return {"HOME": str(tmp_path / "h"), "ALR_EMIT_HOME": str(tmp_path / "e"),
            "ALR_EMIT_SINK": str(tmp_path / "s" / "records.jsonl")}


def _refusals_for(home: Path, scratch: dict[str, str]) -> dict[str, list[str]]:
    """The guard's verdict on one watched variable at a time pointed into ``home``."""
    cases = {
        "HOME": str(home), "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "ALR_EMIT_HOME": str(home / ".alr-emit"),
        "ALR_EMIT_SINK": str(home / "records.jsonl"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GROK_HOME": str(home / ".grok"),
        "HERMES_HOME": str(home / ".hermes"),
        "ALR_EMIT_PROBE_PLUGIN": str(home / ".hermes" / "plugins" / "alr-emit"),
        "USERPROFILE-control": "C:" + chr(0) + "x",
    }
    out = {}
    for name, value in cases.items():
        var = name.split("-")[0]
        out[name] = home_guard.environment_problems({**scratch, var: value}, require=True)
    return out


def test_on_windows_the_real_home_is_the_profile_api_never_a_variable(windows_home, tmp_path,
                                                                     monkeypatch):
    assert home_guard.real_home() == os.path.realpath(windows_home)
    for name in OVERWRITTEN:                    # moving every variable moves nothing
        monkeypatch.setenv(name, str(tmp_path / "elsewhere" / name))
    home_guard._real_home_cache.clear()         # asked anew, with every variable moved
    assert home_guard.real_home() == os.path.realpath(windows_home)
    assert home_guard.environment_problems(_scratch(tmp_path), require=True) == []


def test_on_windows_the_same_variables_are_refused_as_on_posix(windows_home, tmp_path):
    scratch = _scratch(tmp_path)
    windows = _refusals_for(windows_home, scratch)
    assert windows["HOME"][0] == "HOME is the real home"
    assert windows["USERPROFILE"][0] == "USERPROFILE is the real home"
    hermes = os.path.join(os.path.realpath(windows_home), "AppData", "Local", "hermes")
    assert windows["LOCALAPPDATA"] == [f"LOCALAPPDATA resolves into {hermes}"]
    assert windows["USERPROFILE-control"] == ["USERPROFILE carries a control character ('C:\\x00x')"]
    assert all(windows.values()), {k: v for k, v in windows.items() if not v}
    # the very same verdicts the password-database branch gives when it names that home
    fake_pwd = SimpleNamespace(getpwuid=lambda uid: SimpleNamespace(pw_dir=str(windows_home)))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(home_guard, "_WINDOWS", False)
        patch.setattr(home_guard, "pwd", fake_pwd)
        patch.setattr(os, "getuid", lambda: 4242, raising=False)
        posix = _refusals_for(windows_home, scratch)
    assert windows == posix


def test_on_windows_a_write_in_the_real_home_is_refused_at_the_call(windows_home):
    claude = windows_home / ".claude"
    before = len(home_guard.refusals)
    with pytest.raises(home_guard.HomeGuardError, match="is in"):
        claude.mkdir()
    del home_guard.refusals[before:]            # the refusal is this test's expectation
    assert not claude.exists()


@pytest.mark.parametrize("failure", ["raises", "empty", "relative", "not-text"])
def test_on_windows_a_failed_profile_api_refuses_every_check(failure, tmp_path):
    """Fail closed: no real home named means every check refuses, never passes."""
    def source():
        if failure == "raises":
            raise OSError(5, "Access is denied")
        return {"empty": "", "relative": "Users\\someone", "not-text": None}[failure]

    scratch = _scratch(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        _as_windows(patch, source)
        with pytest.raises(home_guard.HomeGuardError) as real:
            home_guard.real_home()
        with pytest.raises(home_guard.HomeGuardError) as env:
            home_guard.environment_problems(scratch, require=True)
        with pytest.raises(home_guard.HomeGuardError):
            home_guard.where(str(tmp_path / "x"), writing=True)
    for raised in (real.value, env.value):
        assert str(raised).startswith(f"{MESSAGE}: the Windows profile API did not name the real home (")


def test_off_windows_no_password_database_still_refuses_as_before(tmp_path):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(home_guard, "_WINDOWS", False)
        patch.setattr(home_guard, "pwd", None)
        with pytest.raises(home_guard.HomeGuardError) as raised:
            home_guard.environment_problems(_scratch(tmp_path), require=True)
    assert str(raised.value) == f"{MESSAGE}: no password database to find the real home"


def test_the_platform_choice_is_os_name():
    assert home_guard._WINDOWS is (os.name == "nt")


@pytest.mark.skipif(os.name != "nt", reason="the OS profile API exists on Windows only")
def test_the_real_profile_api_names_the_home_whatever_the_variables_say(tmp_path, monkeypatch):
    named = home_guard.windows_profile_dir()
    assert os.path.isabs(named) and os.path.isdir(named), named
    for name in OVERWRITTEN:
        monkeypatch.setenv(name, str(tmp_path / "elsewhere" / name))
    assert home_guard.windows_profile_dir() == named
    home_guard._real_home_cache.clear()
    assert home_guard.real_home() == os.path.realpath(named)
    problems = home_guard.environment_problems({**_scratch(tmp_path), "USERPROFILE": named},
                                               require=True)
    assert problems and problems[0] == "USERPROFILE is the real home"
