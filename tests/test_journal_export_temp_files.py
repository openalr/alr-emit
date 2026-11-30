"""Journal export writes through random temps beside the output, never a
fixed ``<out>.tmp`` that a planted file or link could stand in for."""

from __future__ import annotations

import os

import pytest

from alr_emit import atomicfile
from alr_emit.viewer import cli


def _symlink_or_skip(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")


def test_a_planted_link_at_out_tmp_is_never_followed(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    out = tmp_path / "journal.csv"
    _symlink_or_skip(tmp_path / "journal.csv.tmp", victim)
    cli._write_atomic(out, "a,b\n")
    assert out.read_text(encoding="utf-8") == "a,b\n"
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert (tmp_path / "journal.csv.tmp").is_symlink()


def test_a_planted_file_at_out_tmp_is_left_alone(tmp_path):
    out = tmp_path / "journal.csv"
    planted = tmp_path / "journal.csv.tmp"
    planted.write_text("someone else's", encoding="utf-8")
    cli._write_atomic(out, "x\n")
    assert planted.read_text(encoding="utf-8") == "someone else's"


def test_split_files_use_no_fixed_temp_name(tmp_path):
    outs = [tmp_path / "j-1.csv", tmp_path / "j-2.csv"]
    planted = [tmp_path / "j-1.csv.tmp", tmp_path / "j-2.csv.tmp"]
    for p in planted:
        p.write_text("planted", encoding="utf-8")
    cli._write_all_atomic([(outs[0], "one\n"), (outs[1], "two\n")])
    assert [p.read_text(encoding="utf-8") for p in outs] == ["one\n", "two\n"]
    assert [p.read_text(encoding="utf-8") for p in planted] == ["planted", "planted"]


def test_temps_are_made_with_mkstemp_in_the_output_directory(tmp_path, monkeypatch):
    seen = []
    real = atomicfile.tempfile.mkstemp

    def spy(*args, **kwargs):
        seen.append(kwargs.get("dir"))
        return real(*args, **kwargs)

    monkeypatch.setattr(atomicfile.tempfile, "mkstemp", spy)
    sub = tmp_path / "out"
    sub.mkdir()
    cli._write_atomic(sub / "j.csv", "x\n")
    cli._write_all_atomic([(sub / "a.csv", "a\n"), (sub / "b.csv", "b\n")])
    assert seen == [sub, sub, sub]


def test_split_is_still_all_or_none(tmp_path):
    first = tmp_path / "j-1.csv"
    first.write_text("old\n", encoding="utf-8")
    missing_dir = tmp_path / "gone" / "j-2.csv"
    with pytest.raises(OSError):
        cli._write_all_atomic([(first, "new\n"), (missing_dir, "two\n")])
    assert first.read_text(encoding="utf-8") == "old\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["j-1.csv"]
