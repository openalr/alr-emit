"""Real tmux runs only when the operator opts in, and its probe never reads a screen."""

import os

import pytest
from alr_harness_test.terminal import REAL_TMUX_ENV, real_tmux_allowed, tmux_usable


def test_unset_a_real_tmux_test_skips_with_the_reason_even_with_a_tmux_on_path(fake_tmux, monkeypatch, request):
    monkeypatch.delenv(REAL_TMUX_ENV, raising=False)
    monkeypatch.setenv("PATH", f"{fake_tmux.exe.parent}{os.pathsep}{os.environ.get('PATH', '')}")
    with pytest.raises(pytest.skip.Exception, match=f"set {REAL_TMUX_ENV}=1"):
        request.getfixturevalue("require_tmux")
    assert tmux_usable(fake_tmux.state / "p.sock") == real_tmux_allowed()
    assert tmux_usable(fake_tmux.state / "p.sock", tmux=str(fake_tmux.exe))[0] is False
    assert not (fake_tmux.state / "calls.jsonl").exists()  # the tmux on PATH never ran


@pytest.mark.parametrize("value", ["", "0", "yes", "true", " 1"])
def test_only_the_value_one_turns_real_tmux_on(value):
    assert real_tmux_allowed({REAL_TMUX_ENV: value})[0] is False
    assert real_tmux_allowed({}) == real_tmux_allowed({REAL_TMUX_ENV: value})
    assert real_tmux_allowed({REAL_TMUX_ENV: "1"}) == (True, "")


def test_set_the_probe_asks_version_and_has_session_and_never_reads_a_screen(fake_tmux, sock, monkeypatch):
    monkeypatch.setenv(REAL_TMUX_ENV, "1")
    assert tmux_usable(sock, tmux=str(fake_tmux.exe)) == (True, "")
    calls = fake_tmux.calls()
    assert calls[0] == ["-V"]
    assert [c for c in calls if "new-session" in c] and [c for c in calls if "has-session" in c]
    assert not [c for c in calls if "capture-pane" in c]
    assert all(c[c.index("-S") + 1] == str(sock) and "-L" not in c for c in calls[1:])
    assert calls[-1][-1] == "kill-server" and not sock.exists()


def test_set_a_server_that_does_not_start_is_not_usable(fake_tmux, sock, monkeypatch):
    monkeypatch.setenv(REAL_TMUX_ENV, "1")
    (fake_tmux.state / "fail-new").write_text("")
    ok, why = tmux_usable(sock, tmux=str(fake_tmux.exe))
    assert not ok and why.startswith("tmux is not usable here")
    assert not [c for c in fake_tmux.calls() if "capture-pane" in c]


def test_set_a_failing_version_check_is_not_usable_and_nothing_else_runs(fake_tmux, sock, monkeypatch):
    monkeypatch.setenv(REAL_TMUX_ENV, "1")
    (fake_tmux.state / "fail-version").write_text("")
    assert tmux_usable(sock, tmux=str(fake_tmux.exe)) == (False, "tmux is not usable here: tmux -V failed (1)")
    assert fake_tmux.calls() == [["-V"]]
    assert not sock.exists()
