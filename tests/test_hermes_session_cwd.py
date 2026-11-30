"""Hermes: the project config comes from the session's directory."""

from __future__ import annotations

import atexit
import importlib.util
import sys
from pathlib import Path

import pytest
from test_hermes_hooks import SHIM, ListSink

from alr_emit.adapters.hermes import AlrEmitObserver

USAGE = {"input_tokens": 10, "output_tokens": 5}


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # The project files here are meant to apply (alr trust is tested apart).
    (tmp_path / "config" / "openalr").mkdir(parents=True)
    (tmp_path / "config" / "openalr" / "config.toml").write_text(
        'repo_settings = "trusted"\n', encoding="utf-8")
    monkeypatch.delenv("ALR_EMIT_PROJECT_DIR", raising=False)
    project = tmp_path / "work" / "proj"
    (project / ".alr").mkdir(parents=True)
    (project / ".alr" / "config.toml").write_text(
        'default_tags = ["project:sessiondir"]\n', encoding="utf-8")
    (project / ".git").mkdir()
    gateway = tmp_path / "gateway-cwd"
    gateway.mkdir()
    monkeypatch.chdir(gateway)
    return project, gateway


def _turn(obs, sink, sid="s1", turn="t1"):
    obs.start_turn(turn_id=turn, session_id=sid)
    obs.capture_api_usage(turn_id=turn, session_id=sid, usage=USAGE, model="m",
                          started_at=1760965153.5, ended_at=1760965159.3)
    obs.flush_turn(turn_id=turn, session_id=sid)
    return sink.records[-1]


def test_the_session_cwd_supplies_the_project_config_not_the_gateway_cwd(dirs):
    project, _gateway = dirs
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink, cwd_provider=lambda: str(project))
    assert _turn(obs, sink)["tags"] == ["project:sessiondir"]


def test_without_a_provider_or_path_the_gateway_cwd_gives_no_session_config(dirs):
    _project, _gateway = dirs
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink, cwd_provider=lambda: None)
    assert "tags" not in _turn(obs, sink)  # a provider that has no answer: no project layer


def test_a_configured_path_is_the_fallback_when_the_session_has_no_cwd(dirs, monkeypatch):
    project, _gateway = dirs
    monkeypatch.setenv("ALR_EMIT_PROJECT_DIR", str(project))
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink, cwd_provider=lambda: "")
    assert _turn(obs, sink)["tags"] == ["project:sessiondir"]


def test_the_plugin_hands_the_observer_ctx_session_cwd(dirs, monkeypatch):
    project, _gateway = dirs
    monkeypatch.setattr(atexit, "register", lambda *_: None)
    spec = importlib.util.spec_from_file_location("alr_emit_hermes_shim_cwd", SHIM)
    module = importlib.util.module_from_spec(spec)
    sys.modules["alr_emit_hermes_shim_cwd"] = module
    try:
        spec.loader.exec_module(module)

        class Ctx:
            def register_hook(self, name, callback):
                pass

            def session_cwd(self):
                return Path(project)

        module.register(Ctx())
        assert module.OBSERVER.cwd_provider is not None
        sink = ListSink()
        obs = module.OBSERVER
        obs.record_sink = sink
        assert _turn(obs, sink)["tags"] == ["project:sessiondir"]
    finally:
        sys.modules.pop("alr_emit_hermes_shim_cwd", None)


def test_with_no_provider_and_no_path_the_gateway_cwd_is_never_read(dirs, capsys):
    """An older Hermes (no ``session_cwd``) and no configured path: the project layer is
    skipped, not taken from the gateway process's own directory, and the reason noted."""
    _project, gateway = dirs
    (gateway / ".alr").mkdir()
    (gateway / ".alr" / "config.toml").write_text('default_tags = ["project:gateway"]\n',
                                                 encoding="utf-8")
    (gateway / ".git").mkdir()
    sink = ListSink()
    obs = AlrEmitObserver(agent_id="a", record_sink=sink)  # no cwd_provider
    assert "tags" not in _turn(obs, sink)
    assert obs.project_skipped and "session directory" in obs.project_skipped
    assert capsys.readouterr().err.count("project config skipped") == 1  # noted once
    assert "tags" not in _turn(obs, sink, turn="t2")
    assert "project config skipped" not in capsys.readouterr().err
