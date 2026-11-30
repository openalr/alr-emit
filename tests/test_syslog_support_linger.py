"""The receiver's zero-linger reset tolerates macOS's EINVAL and nothing else."""

from __future__ import annotations

import errno

import pytest
import syslog_support


class _Conn:
    def __init__(self, error: OSError | None) -> None:
        self.error = error
        self.calls = 0

    def setsockopt(self, *_args: object) -> None:
        self.calls += 1
        if self.error is not None:
            raise self.error


def test_linger_is_set_when_the_platform_accepts_it():
    conn = _Conn(None)
    assert syslog_support.zero_linger(conn) is True
    assert conn.calls == 1


def test_a_macos_einval_is_tolerated(monkeypatch):
    monkeypatch.setattr(syslog_support.sys, "platform", "darwin")
    conn = _Conn(OSError(errno.EINVAL, "Invalid argument"))
    assert syslog_support.zero_linger(conn) is False
    assert conn.calls == 1


def test_einval_elsewhere_still_propagates(monkeypatch):
    monkeypatch.setattr(syslog_support.sys, "platform", "linux")
    with pytest.raises(OSError) as raised:
        syslog_support.zero_linger(_Conn(OSError(errno.EINVAL, "Invalid argument")))
    assert raised.value.errno == errno.EINVAL


def test_another_error_on_macos_still_propagates(monkeypatch):
    monkeypatch.setattr(syslog_support.sys, "platform", "darwin")
    with pytest.raises(OSError) as raised:
        syslog_support.zero_linger(_Conn(OSError(errno.EBADF, "Bad file descriptor")))
    assert raised.value.errno == errno.EBADF
