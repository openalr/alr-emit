"""The terminal tests that need no tmux are not behind the tmux gate.

This lives in its own module on purpose: a module-wide tmux mark on
test_terminal.py would skip a check kept there along with everything else."""

import inspect

import pytest
import test_terminal

UNGATED = ("test_a_relative_or_overlong_socket_path_is_refused", "test_the_windows_backend_is_a_stub_that_says_so")


def test_the_terminal_module_has_no_module_wide_mark():
    assert not hasattr(test_terminal, "pytestmark")


@pytest.mark.parametrize("name", UNGATED)
def test_a_test_that_needs_no_tmux_has_no_tmux_mark_or_fixture(name):
    test = getattr(test_terminal, name)
    assert not getattr(test, "pytestmark", [])
    assert not {"require_tmux", "term"} & set(inspect.signature(test).parameters)
