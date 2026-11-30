"""TmuxTerminal against a fake tmux executable: what it sends and how it waits."""

import time
from pathlib import Path

import pytest
from alr_harness_test import terminal
from alr_harness_test.terminal import IdleTimeout, TerminalError, TmuxTerminal


def make(fake_tmux, sock, tmp_path, **kw):
    return TmuxTerminal(["prog", "--flag"], socket_path=sock, tmux=str(fake_tmux.exe),
                        out_dir=tmp_path / "out", env={"ALR_EMIT_HOME": "/run/x"}, **kw)


def test_every_call_names_the_private_socket_by_full_path(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    t.send_literal("hi")
    t.send_enter()
    t.paste("a\nb")
    t.screen()
    t.kill()
    for argv in fake_tmux.calls():
        assert argv[argv.index("-S") + 1] == str(sock) and "-L" not in argv
        assert argv[:1] == ["-u"] and "-f" in argv


def test_literal_and_enter_are_two_calls_and_a_newline_makes_none(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    n = len(fake_tmux.calls())
    t.send_literal("/alr-tag add x")
    t.send_enter()
    sent = [a for a in fake_tmux.calls()[n:] if "send-keys" in a]
    assert len(sent) == 2
    assert "-l" in sent[0] and sent[0][-2] == "--"
    assert sent[0][-1] == "/alr-tag add x" and "Enter" not in sent[0]
    assert sent[1][-1] == "Enter"
    with pytest.raises(ValueError):
        t.send_literal("x\ny")
    assert len([a for a in fake_tmux.calls()[n:] if "send-keys" in a]) == 2
    t.kill()


def test_paste_goes_through_a_buffer_with_bracketed_paste(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    t.paste("one\ntwo")
    got = fake_tmux.calls()
    setb = next(a for a in got if "set-buffer" in a)
    pasteb = next(a for a in got if "paste-buffer" in a)
    assert setb[-1] == "one\ntwo" and "-p" in pasteb
    t.kill()


def test_the_screen_is_read_with_joined_lines_and_full_scrollback(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    fake_tmux.screens("line one\nline two\n\n")
    assert t.screen() == "line one\nline two"
    cap = [a for a in fake_tmux.calls() if "capture-pane" in a][-1]
    assert cap[cap.index("capture-pane") + 1:cap.index("capture-pane") + 5] == ["-p", "-J", "-S", "-"]
    t.kill()


def test_the_command_runs_under_env_with_the_run_variables(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    new = next(a for a in fake_tmux.calls() if "new-session" in a)
    assert "-x" in new and new[new.index("-x") + 1] == "200" and new[new.index("-y") + 1] == "50"
    shell = new[-1]
    assert shell.startswith("env ") and "ALR_EMIT_HOME=/run/x" in shell
    assert "LC_ALL=C.UTF-8" in shell and shell.endswith("prog --flag")
    t.kill()


def test_wait_idle_needs_the_marker_and_a_stable_screen(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    fake_tmux.screens("working", "working.", "done\nfake> ", "done\nfake> ")
    began = time.monotonic()
    out = t.wait_idle("fake> ", stable_for=0.3, timeout=10, poll=0.05, require_change=False)
    assert out == "done\nfake> " and time.monotonic() - began >= 0.3
    t.kill()


def test_wait_idle_after_a_send_ignores_the_unchanged_screen(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    fake_tmux.screens("fake> ")
    t.send_line("/x")  # baseline captured: "fake> "
    fake_tmux.screens("fake> ", "fake> ", "fake> /x\nreply\nfake> ")
    out = t.wait_idle("fake> ", stable_for=0.2, timeout=10, poll=0.05)
    assert out.endswith("reply\nfake> ")
    t.kill()


def test_wait_idle_times_out_loudly_and_saves_the_last_screen(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    fake_tmux.screens("stuck here")
    with pytest.raises(IdleTimeout) as err:
        t.wait_idle("fake> ", stable_for=0.1, timeout=0.5, poll=0.05)
    assert err.value.screen_path.read_text() == "stuck here\n"
    assert "marker not on screen" in str(err.value)
    t.kill()


def test_kill_removes_the_socket_and_is_idempotent(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    assert sock.exists()
    t.kill()
    assert not sock.exists()
    n = len(fake_tmux.calls())
    t.kill()
    assert len(fake_tmux.calls()) == n


def test_kill_removes_a_socket_left_behind(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    (fake_tmux.state / "keep-socket").write_text("")
    t.kill()
    assert not sock.exists()


def test_a_failed_start_cleans_up_its_socket(fake_tmux, sock, tmp_path):
    sock.touch()
    (fake_tmux.state / "fail-new").write_text("")
    with pytest.raises(Exception, match="create session failed"):
        TmuxTerminal(["prog"], socket_path=sock, tmux=str(fake_tmux.exe))
    assert not sock.exists()


def test_the_server_is_named_only_by_a_socket_file_path(fake_tmux, sock):
    with pytest.raises(TypeError, match="socket_name"):
        TmuxTerminal(["prog"], socket_path=sock, socket_name="shared", tmux=str(fake_tmux.exe))
    with pytest.raises(TypeError, match="socket_path"):
        TmuxTerminal(["prog"], tmux=str(fake_tmux.exe))
    assert not (fake_tmux.state / "calls.jsonl").exists()  # nothing was started
    assert '"-L"' not in Path(terminal.__file__).read_text(encoding="utf-8")


def test_a_failed_kill_server_leaves_the_socket_and_reports_the_server(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    (fake_tmux.state / "fail-kill").write_text("")
    with pytest.raises(TerminalError, match="may still be running") as err:
        t.kill()
    assert str(sock) in str(err.value)
    assert sock.exists()  # the surviving server stays reachable through its socket
    assert [c for c in fake_tmux.calls() if "list-sessions" in c]  # it was asked whether it answers


def test_a_failed_kill_server_after_the_server_went_away_removes_the_stale_socket(fake_tmux, sock, tmp_path):
    t = make(fake_tmux, sock, tmp_path)
    (fake_tmux.state / "fail-kill").write_text("")
    (fake_tmux.state / "server-gone").write_text("")
    t.kill()
    assert not sock.exists()


def test_the_windows_stub_says_in_plain_words_that_it_comes_later():
    assert "a later addition" in terminal.WindowsTerminal.__doc__
