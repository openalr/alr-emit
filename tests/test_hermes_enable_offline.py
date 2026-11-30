"""With a wheel at hand, ``hermes plugins enable alr-emit`` runs with the
package index OFF: the kit's wheel folder is the only source, so a same-named
package on an index can never satisfy the pin. With no wheel (a PyPI install)
the index is left on and the pin is resolved there; tests/test_kit_hermes.py
covers that path. Proved in-process (no Hermes is spawned); the real-Hermes
run is a release step."""

from __future__ import annotations

import io

from alr_emit import kit


def test_enable_env_turns_the_index_off_and_names_the_wheel_folder(tmp_path):
    env = kit.enable_env(tmp_path / "wheels")
    assert env == {"UV_FIND_LINKS": str(tmp_path / "wheels"),
                   "UV_NO_INDEX": "1", "PIP_NO_INDEX": "1"}


def test_the_enable_step_passes_no_index_and_the_wheel_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    target = home / ".hermes"
    target.mkdir(parents=True)
    exe = tmp_path / "bin" / "hermes"
    wheel = tmp_path / "dist" / kit.wheel_name("0.1.0rc6")
    links = tmp_path / "kept"
    calls = []

    def run_hermes(exe_, args, target_, env_, extra=None, timeout=kit.HERMES_TIMEOUT_S):
        calls.append((list(args), dict(extra or {})))
        return 0, "ok"

    monkeypatch.setattr(kit, "find_hermes", lambda *a, **k: exe)
    monkeypatch.setattr(kit, "resolve_wheel", lambda *a, **k: wheel)
    monkeypatch.setattr(kit, "_keep_wheel", lambda *a, **k: links / wheel.name)
    monkeypatch.setattr(kit, "_run_hermes", run_hermes)
    plan = kit._hermes_install(home, target, "linux", {"HOME": str(home)}, wheel, "0.1.0rc6")
    assert plan.blocker is None
    steps = {step.label: step for step in plan.post}
    out = io.StringIO()
    steps["keep the wheel"].run(out)
    steps["enable the plugin"].run(out)
    enable = [extra for args, extra in calls if args[:2] == ["plugins", "enable"]]
    assert enable == [{"UV_FIND_LINKS": str(links), "UV_NO_INDEX": "1", "PIP_NO_INDEX": "1"}]
