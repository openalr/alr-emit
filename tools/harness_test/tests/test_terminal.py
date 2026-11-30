import subprocess
import sys

import pytest
from alr_harness_test.terminal import (
    IdleTimeout,
    Terminal,
    TerminalError,
    TmuxTerminal,
    WindowsTerminal,
)

# Most tests here drive real tmux and skip unless it is turned on and usable;
# the socket-path refusal and the Windows stub need no tmux and always run
# (test_terminal_ungated.py, a module with no tmux mark, checks that).
needs_tmux = pytest.mark.usefixtures("require_tmux")


@pytest.fixture
def term(require_tmux, fake_tui, sock, tmp_path):
    t = TmuxTerminal([sys.executable, str(fake_tui)], socket_path=sock, cwd=tmp_path,
                     out_dir=tmp_path / "out")
    try:
        t.wait_idle("fake> ", stable_for=0.3, timeout=20, require_change=False)
        yield t
    finally:
        t.kill()
    assert not sock.exists()


def test_literal_text_and_enter_are_separate_sends(term):
    term.send_literal("/echo hello")
    assert "/echo hello" in term.screen()
    assert "echo: hello" not in term.screen()  # no Enter yet
    term.send_enter()
    assert "echo: hello" in term.wait_idle("echo: hello", stable_for=0.3, timeout=10)


def test_non_ascii_text_round_trips(term):
    term.send_line("/echo café ✓ 日本語")
    screen = term.wait_idle("echo: café ✓ 日本語", stable_for=0.3, timeout=10)
    assert "echo: café ✓ 日本語" in screen


@pytest.mark.parametrize("text", ["a\nb", "a\rb", "\n"])
def test_an_embedded_newline_is_refused_and_nothing_is_sent(term, text):
    before = term.screen()
    with pytest.raises(ValueError, match="newline"):
        term.send_literal(text)
    assert term.screen() == before


def test_a_multiline_paste_is_one_bracketed_paste_and_does_not_submit(term):
    term.paste("one\ntwo\nthree")
    screen = term.wait_idle("[pasted 3 lines]", stable_for=0.3, timeout=10)
    assert "got 3 lines" not in screen  # the newlines did not press Enter
    term.send_enter()
    screen = term.wait_idle("got 3 lines: one|two|three", stable_for=0.3, timeout=10)
    assert "got 3 lines: one|two|three" in screen


def test_idle_detection_waits_for_a_slow_command_to_finish(term):
    term.send_line("/slow 1.5")
    screen = term.wait_idle("slow done", stable_for=0.4, timeout=20)
    assert "slow done" in screen and screen.rstrip().endswith("fake>")


def test_an_idle_timeout_fails_loudly_with_the_saved_screen(term, tmp_path):
    term.send_line("/echo x")
    with pytest.raises(IdleTimeout) as err:
        term.wait_idle("a marker that never appears", stable_for=0.2, timeout=1.5)
    assert err.value.screen_path is not None
    assert err.value.screen_path.parent == tmp_path / "out"
    saved = err.value.screen_path.read_text(encoding="utf-8")
    assert "echo: x" in saved and "marker not on screen" in str(err.value)


@needs_tmux
def test_kill_removes_the_server_and_its_socket(fake_tui, sock):
    t = TmuxTerminal([sys.executable, str(fake_tui)], socket_path=sock)
    assert sock.exists() and t.server_alive()
    t.kill()
    assert not sock.exists() and not t.server_alive()
    t.kill()  # twice is fine
    probe = subprocess.run(["tmux", "-S", str(sock), "list-sessions"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10, check=False)
    assert probe.returncode != 0 and not sock.exists()


@needs_tmux
def test_a_command_that_ends_leaves_a_screen_and_kill_still_cleans_up(fake_tui, sock):
    t = TmuxTerminal([sys.executable, str(fake_tui)], socket_path=sock)
    try:
        t.wait_idle("fake> ", stable_for=0.3, timeout=20, require_change=False)
        t.send_line("/quit")
        assert "bye" in t.wait_idle("bye", stable_for=0.3, timeout=10)
    finally:
        t.kill()
    assert not sock.exists()


def test_a_relative_or_overlong_socket_path_is_refused(fake_tui, tmp_path):
    with pytest.raises(ValueError, match="full path"):
        TmuxTerminal([sys.executable, str(fake_tui)], socket_path="rel.sock")
    with pytest.raises(ValueError, match="too long"):
        TmuxTerminal([sys.executable, str(fake_tui)], socket_path=tmp_path / ("x" * 120))
    with pytest.raises(TypeError, match="socket_path"):
        TmuxTerminal([sys.executable, str(fake_tui)])


@needs_tmux
def test_a_failing_start_leaves_no_socket(sock):
    with pytest.raises((TerminalError, FileNotFoundError, ValueError)):
        TmuxTerminal(["x"], socket_path=sock, cwd="/nonexistent-directory-for-test")
    assert not sock.exists()


def test_the_windows_backend_is_a_stub_that_says_so():
    with pytest.raises(NotImplementedError, match="not implemented"):
        WindowsTerminal()
    assert issubclass(TmuxTerminal, Terminal)

