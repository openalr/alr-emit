"""Make the staged (not-yet-installed) alr_emit package importable."""

import os
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
TESTS = str(Path(__file__).resolve().parent)
if TESTS not in sys.path:
    sys.path.insert(0, TESTS)

import home_guard

# The session's scratch locations (set at session start) and what is unset then.
SESSION_ENV: dict[str, str] = {}
SESSION_UNSET = ("ALR_LOG_DIR", "ALR_EMIT_PRICES_DIR", "GROK_HOME", "HERMES_HOME")


def _fail_on(problems: list[str], when: str) -> None:
    if problems:
        pytest.fail(f"{home_guard.GUARD_MESSAGE} ({when}): " + "; ".join(problems),
                    pytrace=False)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    """Before collection imports a helper module (each refuses a real home when it is
    imported): HOME, ALR_EMIT_HOME, ALR_EMIT_SINK and the XDG roots alr-emit uses
    point into a scratch directory of this session; the session ends at once, failed,
    if any variable the guard watches (``home_guard.ABSOLUTE``) is relative or blank
    as the session starts, or if they still resolve into the real home; then the
    guard's audit hook goes in."""
    relative = home_guard.relative_problems(os.environ)
    if relative:
        pytest.exit(f"{home_guard.GUARD_MESSAGE} (at session start): " + "; ".join(relative),
                    returncode=1)
    root = session.config._tmp_path_factory.mktemp("session-home")
    SESSION_ENV.update({
        "HOME": str(root / "home"),
        "ALR_EMIT_HOME": str(root / "alr-emit-home"),
        "ALR_EMIT_SINK": str(root / "sink" / "records.jsonl"),
        "XDG_CONFIG_HOME": str(root / "xdg-config"),
        "XDG_STATE_HOME": str(root / "xdg-state"),
        "XDG_DATA_HOME": str(root / "xdg-data"),
    })
    if os.name == "nt":
        # Windows names a home in USERPROFILE (Path.home() reads it, not HOME) and
        # Hermes's home under LOCALAPPDATA: both point into this session's scratch too.
        SESSION_ENV.update({
            "USERPROFILE": str(root / "home"),
            "LOCALAPPDATA": str(root / "home" / "AppData" / "Local"),
        })
    for name in ("home", "alr-emit-home", "sink"):
        (root / name).mkdir()
    for name in SESSION_UNSET:
        os.environ.pop(name, None)
    os.environ.update(SESSION_ENV)
    problems = home_guard.environment_problems(os.environ, require=True)
    if problems:
        pytest.exit(f"{home_guard.GUARD_MESSAGE} (at session start): " + "; ".join(problems),
                    returncode=1)
    home_guard.install()


@pytest.fixture(scope="session", autouse=True)
def _session_home():
    """Every test runs with HOME, ALR_EMIT_HOME and ALR_EMIT_SINK in this session's
    scratch directory (set again here, so nothing collection did survives); per-test
    fixtures still point them at their own tmp_path. The run fails if, at the start
    or after the last test, any of them resolves into the real home."""
    with pytest.MonkeyPatch.context() as patch:
        for name in SESSION_UNSET:
            patch.delenv(name, raising=False)
        for name, value in SESSION_ENV.items():
            patch.setenv(name, value)
        _fail_on(home_guard.environment_problems(os.environ, require=True), "at session start")
        yield Path(SESSION_ENV["HOME"]).parent
        _fail_on(home_guard.environment_problems(os.environ), "after the last test")


@pytest.fixture(autouse=True)
def _home_guard_each_test(monkeypatch):
    """Fail the test (not skip it) if the environment it starts or ends with names the
    real home, or if the guard refused anything while it ran (a refusal some code
    caught still counts). It holds ``monkeypatch``, so it judges the environment as
    the test left it, before that is undone."""
    before = len(home_guard.refusals)
    _fail_on(home_guard.environment_problems(os.environ), "before this test")
    yield
    problems = home_guard.environment_problems(os.environ) + home_guard.refusals[before:]
    _fail_on(problems, "after this test")


@pytest.fixture(autouse=True)
def _no_ambient_cost_basis(monkeypatch):
    """A cost basis declared in the developer's environment must not leak in."""
    monkeypatch.delenv("ALR_EMIT_COST_BASIS", raising=False)
    monkeypatch.delenv("ALR_EMIT_LOCK_TIMEOUT_S", raising=False)
    # The suite's older Claude Code tests pin turn records without an allocated
    # cost; the allocation tests (test_claude_code_turn_cost.py) switch it on.
    monkeypatch.setenv("ALR_EMIT_COST_ALLOCATION", "off")


@pytest.fixture(autouse=True)
def _no_ambient_tags(monkeypatch, tmp_path_factory):
    """Tags from the developer's environment or home must not leak in."""
    monkeypatch.delenv("ALR_TAGS", raising=False)
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path_factory.mktemp("emit-home")))
    # the session state, turn journal and config of the hooks
    # live under XDG roots; a developer's own must never be read or written.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("xdg-state")))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-config")))
    for name in ("ALR_TRANSMIT", "ALR_DESTINATION", "ALR_TASK_CLASS", "ALR_LOG_DIR",
                 "ALR_PROFILE", "ALR_SEND_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _fresh_reserved_key_notes(monkeypatch):
    """Each test sees every reserved-key replacement named: the once-per-process
    memory of ``tagmodel.one_value_per_reserved_key`` starts empty, and so does
    the invalid-tag memory of ``tags._note_once``."""
    from alr_emit import tagmodel, tags

    monkeypatch.setattr(tagmodel, "_NOTED", set(), raising=False)
    monkeypatch.setattr(tags, "_NOTED", set(), raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_price_books(monkeypatch, tmp_path_factory):
    """Price books stored in the developer's home must not leak into estimates."""
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(tmp_path_factory.mktemp("no-prices") / "none"))
    monkeypatch.delenv("ALR_EMIT_PRICES_URL", raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_openssl(request, monkeypatch):
    """The runner's own OpenSSL must not add a line to ``alr check``: a Python
    linked with OpenSSL older than 3.0 (the macOS 3.10 leg) adds a warning
    the suite's exact-output tests do not expect. test_syslog_tls_python
    stubs the version itself and reads the real one."""
    if request.module.__name__.endswith("test_syslog_tls_python"):
        return
    from alr_emit import syslog_send

    monkeypatch.setattr(syslog_send, "_openssl_version", lambda: ((3, 0), "OpenSSL 3.0"))


@pytest.fixture(autouse=True)
def _no_ambient_provider(monkeypatch):
    """A provider switch or credential in the developer's environment (a
    Claude Code session running the suite may itself run on Bedrock) must
    not leak into records (provider, credential)."""
    import os

    for name in list(os.environ):
        if name.startswith("CLAUDE_CODE_USE_"):
            monkeypatch.delenv(name, raising=False)
    for name in ("ALR_PROVIDER", "ALR_CREDENTIAL_LABEL", "ALR_CREDENTIAL_KIND",
                 "ALR_CREDENTIAL_ID"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_real_hermes(monkeypatch, tmp_path_factory):
    """No test may find or run a real Hermes (rc-0.1c).

    Every PATH directory holding a ``hermes`` launcher is dropped, and
    LOCALAPPDATA (Hermes's home on Windows) points at a scratch directory.
    The kit's Hermes tests name a scratch home (``--home``) as well; ``alr
    check`` reads the Hermes home only with no FILES, or with ``--home`` /
    ``--hermes-home``.
    """
    names = ("hermes", "hermes.exe", "hermes.cmd")
    kept = [d for d in os.environ.get("PATH", "").split(os.pathsep)
            if d and not any((Path(d) / n).exists() for n in names)]
    monkeypatch.setenv("PATH", os.pathsep.join(kept))
    scratch = tmp_path_factory.mktemp("no-real-hermes")
    monkeypatch.setenv("LOCALAPPDATA", str(scratch / "AppData" / "Local"))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("UV_FIND_LINKS", raising=False)


@pytest.fixture
def fake_hermes(tmp_path, monkeypatch):
    """A stand-in ``hermes`` on PATH and the wheel alr-emit "was installed from".

    The launcher is ``tests/fake_hermes.py``'s script: it records every call
    and acts out the Hermes a live run recorded; no real Hermes, pip or network.
    """
    import alr_emit
    from alr_emit import kit
    from fake_hermes import FakeHermes, make_wheel, path_with

    fake = FakeHermes(tmp_path / "fake-hermes")
    fake.install_launcher(fake.bin)
    monkeypatch.setenv("PATH", path_with(fake.bin))
    fake.wheel = make_wheel(tmp_path / "dist", alr_emit.__version__)
    monkeypatch.setattr(kit, "installed_wheel", lambda: fake.wheel)
    return fake
