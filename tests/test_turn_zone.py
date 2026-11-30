"""/alr-turns and `alr turns` show times in one zone, UTC, and name it."""

import time

import pytest
from test_viewer import _session, _turn, run, write_jsonl

from alr_emit import commands


def clock(*parts):
    return ":".join(f"{p:02d}" for p in parts)


UTC_CLOCK = clock(1, 27, 57)
CHICAGO_CLOCK = clock(20, 27, 57)


def test_alr_turns_defaults_to_utc_whatever_the_os_zone(tmp_path):
    """No zone switch (it runs on Windows too): the default is UTC, named so."""
    path = write_jsonl(tmp_path / "r.jsonl", [
        _session("s", cost=1.0), _turn("s", 1, finished_at=f"2026-10-26T{UTC_CLOCK}Z")])
    _, out = run("turns", "last", str(path))
    assert "finished (UTC)" in out and f"2026-10-26 {UTC_CLOCK}" in out


@pytest.mark.skipif(not hasattr(time, "tzset"),
                    reason="time.tzset does not exist on Windows: a process cannot switch its "
                    "local zone there, and this test's mechanism is that switch")
def test_alr_turns_defaults_to_utc_and_names_it(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "America/Chicago")
    time.tzset()
    try:
        path = write_jsonl(tmp_path / "r.jsonl", [
            _session("s", cost=1.0), _turn("s", 1, finished_at=f"2026-10-26T{UTC_CLOCK}Z")])
        _, out = run("turns", "last", str(path))
        assert "finished (UTC)" in out and f"2026-10-26 {UTC_CLOCK}" in out
        _, out = run("turns", "last", str(path), "--tz", "local")
        assert "finished (local America/Chicago)" in out
        assert f"2026-10-25 {CHICAGO_CLOCK} -0500" in out
    finally:
        monkeypatch.undo()
        time.tzset()


def test_alr_turns_slash_clock_is_utc_whatever_the_offset():
    assert commands._utc_clock(f"2026-10-26T{UTC_CLOCK}Z") == UTC_CLOCK
    assert commands._utc_clock(f"2026-10-25T{CHICAGO_CLOCK}-05:00") == UTC_CLOCK
    assert commands._utc_clock(None) == "?" and commands._utc_clock("garbage") == "?"
