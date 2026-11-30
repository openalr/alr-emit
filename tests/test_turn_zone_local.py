"""``--tz local`` names the zone once and gives every cell its own offset."""

import time
from datetime import datetime, timezone
from unittest import mock

import pytest
from test_viewer import _session, _turn, run, write_jsonl

from alr_emit.viewer import render


def hms(*parts):
    return ":".join(f"{p:02d}" for p in parts)


NO_TZSET = ("time.tzset does not exist on Windows: a process cannot switch its local "
            "zone there, so a test whose mechanism is that switch cannot run")


@pytest.fixture
def zone(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip(NO_TZSET)

    def _set(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield _set
    monkeypatch.undo()
    time.tzset()


def _out(tmp_path, stamp):
    path = write_jsonl(tmp_path / "r.jsonl", [
        _session("s", cost=1.0), _turn("s", 1, finished_at=stamp)])
    return run("turns", "last", "5", str(path), "--tz", "local")[1]


@pytest.mark.parametrize("name,stamp,cell", [
    ("America/Chicago", "2026-10-26T01:27:57Z", f"2026-10-25 {hms(20, 27, 57)} -0500"),
    ("America/Chicago", "2026-11-05T01:27:57Z", f"2026-11-04 {hms(19, 27, 57)} -0600"),
    ("Asia/Kolkata", "2026-10-26T01:27:57Z", f"2026-10-26 {hms(6, 57, 57)} +0530"),
])
def test_each_local_cell_carries_its_own_offset(tmp_path, zone, name, stamp, cell):
    zone(name)
    out = _out(tmp_path, stamp)
    assert cell in out
    assert f"finished (local {name})" in out
    assert "CDT" not in out and "CST" not in out and "IST" not in out


def test_rows_either_side_of_a_dst_change_are_each_correct(tmp_path, zone):
    zone("America/Chicago")
    path = write_jsonl(tmp_path / "r.jsonl", [
        _session("s", cost=1.0),
        _turn("s", 1, finished_at="2026-10-26T01:27:57Z"),
        _turn("s", 2, finished_at="2026-11-05T01:27:57Z")])
    out = run("turns", "last", "5", str(path), "--tz", "local")[1]
    assert "-0500" in out and "-0600" in out


def test_alr_tail_gives_each_line_its_own_offset_either_side_of_a_dst_change(tmp_path, zone):
    # `alr tail` prints local time by default; each line's time ends with the offset
    # that held at that instant, not one offset for the whole output
    zone("America/Chicago")
    path = write_jsonl(tmp_path / "r.jsonl", [
        _turn("s", 1, finished_at="2026-10-26T01:27:57Z"),
        _turn("s", 2, finished_at="2026-11-05T01:27:57Z")])
    code, out = run("tail", "-n", "5", str(path))
    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 2, out
    assert lines[0].startswith(f"2026-10-25 {hms(20, 27, 57)} -0500  "), lines[0]
    assert lines[1].startswith(f"2026-11-04 {hms(19, 27, 57)} -0600  "), lines[1]


def _frozen(now):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)
    return Frozen


def test_output_does_not_depend_on_the_clock_at_render_time(tmp_path, zone):
    zone("America/Chicago")
    outs = []
    for now in (datetime(2026, 10, 25, 12, tzinfo=timezone.utc),
                datetime(2026, 11, 5, 12, tzinfo=timezone.utc)):
        with mock.patch("datetime.datetime", _frozen(now)), \
                mock.patch("time.time", return_value=now.timestamp()):
            outs.append((render.zone_label("local"),
                         render.clock("2026-10-26T01:27:57Z", "local")))
    assert outs[0] == outs[1]
    assert outs[0] == ("local America/Chicago", f"2026-10-25 {hms(20, 27, 57)} -0500")


def test_unknown_zone_is_just_local(zone):
    zone(":not/a/zone")
    assert render.zone_label("local") == "local"


def test_a_local_cell_is_the_os_zone_s_own_clock_with_its_offset(tmp_path):
    """No zone switch (it runs on Windows too): ``--tz local`` prints each turn on
    the clock of the zone the OS is in, with that instant's offset, as
    ``time.localtime`` gives them, and names the zone ``local``."""
    stamp = "2026-10-26T01:27:57Z"
    epoch = datetime(2026, 10, 26, 1, 27, 57, tzinfo=timezone.utc).timestamp()
    lt = time.localtime(epoch)
    minutes = lt.tm_gmtoff // 60
    offset = ("+" if minutes >= 0 else "-") + f"{abs(minutes) // 60:02d}{abs(minutes) % 60:02d}"
    cell = time.strftime("%Y-%m-%d %H:%M:%S", lt) + " " + offset
    assert render.clock(stamp, "local") == cell
    out = _out(tmp_path, stamp)
    assert cell in out and "finished (local" in out, out


def test_utc_is_unchanged():
    assert render.zone_label("utc") == "UTC"
    assert render.clock("2026-10-26T01:27:57Z", "utc") == f"2026-10-26 {hms(1, 27, 57)}"
