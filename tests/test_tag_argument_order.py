"""``alr tag`` parses its TAG the same wherever it stands among the options.

Before Python 3.12 argparse matched the optional TAG empty together with REQUEST, so a TAG
after ``--session`` (or any option) was left over and refused as an unrecognized argument.
Every order gives the same result on every supported Python.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest

from alr_emit import commands
from alr_emit.record import build_record
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli

SID = "5e551011-0000-4000-8000-00000000c0e0"


@pytest.fixture
def sink(tmp_path, monkeypatch):
    for key, value in {"HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"),
                       "XDG_CONFIG_HOME": str(tmp_path / "config"),
                       "ALR_EMIT_HOME": str(tmp_path / "emit"),
                       "ALR_EMIT_SINK": str(tmp_path / "records.jsonl")}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ALR_TAGGER", "tester")
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "records.jsonl"
    write = JsonlSink(path)
    for n in range(1, 6):
        write(commands.stamp_eager(build_record(
            request_id=f"{SID}:t{n:04d}", agent_id="agent", outcome="ok",
            finished_at=f"2026-11-06T10:00:{n:02d}Z", cost_usd=0.01 * n,
            pricing_source="harness_reported", harness="claude-code", session_id=SID,
            turn_index=n, tags=["team:a"]), n))
    return path


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(argv, out)
    return code, out.getvalue(), err.getvalue()


ADD_ORDERS = [
    ["tag", "last", "task:x", "--session"],
    ["tag", "--session", "last", "task:x"],
    ["tag", "last", "--session", "task:x"],
    ["tag", "last", "--by", "me", "task:x", "--session"],
    ["tag", "last", "--session", "--turns", "3-4", "task:x"],
    ["tag", "--session", "--turns", "3-4", "last", "task:x"],
    ["tag", "last", "--session", "--", "task:x"],
    ["tag", "--session", "last", "--", "task:x"],
]


@pytest.mark.parametrize("argv", ADD_ORDERS, ids=lambda a: " ".join(a))
def test_a_tag_after_an_option_is_the_tag(sink, argv):
    code, out, err = _run(argv)
    assert code == 0, err
    assert "tagged task:x on" in out


def test_every_order_writes_the_same_number_of_lines(sink, tmp_path):
    counts = set()
    for n, argv in enumerate(ADD_ORDERS[:3]):
        path = tmp_path / f"copy{n}.jsonl"
        path.write_bytes(sink.read_bytes())
        code, _out, err = _run([*argv, "--file", str(path)])
        assert code == 0, err
        counts.add(len(path.read_text(encoding="utf-8").splitlines()))
    assert len(counts) == 1 and counts.pop() > 5


def test_a_move_parses_with_the_session_first(sink):
    code, out, err = _run(["tag", "--session", "last", "--turns", "3-4", "--move", "team:a",
                           "team:b", "--reason", "r"])
    assert code == 0, err
    assert "moved team:a -> team:b" in out


def test_a_second_leftover_is_still_unrecognized(sink):
    with pytest.raises(SystemExit):
        with contextlib.redirect_stderr(io.StringIO()):
            cli.main(["tag", "last", "--session", "task:x", "task:y"], io.StringIO())
