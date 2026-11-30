"""`alr dashboard`: the command, the output directory and what it may hold."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from dashboard_page_support import plain_records, run, write_jsonl

from alr_emit.dashboard import site

FOUR = {"index.html", "dashboard.js", "dashboard.css", "data.js"}


@pytest.fixture
def records(tmp_path):
    return write_jsonl(tmp_path / "records.jsonl", plain_records())


def names(path):
    return {p.name for p in path.iterdir()}


def test_the_command_writes_exactly_the_four_files(tmp_path, records):
    out = tmp_path / "site"
    code, text = run("dashboard", "--out", out, records)
    assert code == 0
    assert names(out) == FOUR
    assert "wrote" in text and "4 rows" in text
    assert out.joinpath("data.js").read_text().startswith("window.ALR_DASHBOARD_DATA=JSON.parse(")


def test_the_viewer_file_discovery_applies(tmp_path, records, monkeypatch):
    sub = tmp_path / "dir"
    sub.mkdir()
    write_jsonl(sub / "a.jsonl", plain_records()[:2])
    write_jsonl(sub / "b.jsonl", plain_records()[2:])
    code, text = run("dashboard", "--out", tmp_path / "o1", sub)
    assert code == 0 and "4 rows" in text
    monkeypatch.setenv("ALR_EMIT_SINK", str(records))
    code, text = run("dashboard", "--out", tmp_path / "o2")
    assert code == 0 and "4 rows" in text


def test_a_missing_default_file_is_a_refusal_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ALR_EMIT_SINK", str(tmp_path / "nope.jsonl"))
    assert run("dashboard", "--out", tmp_path / "o")[0] == 1
    assert "no records yet" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_no_other_flag_is_accepted(tmp_path, records):
    with pytest.raises(SystemExit):
        run("dashboard", "--out", tmp_path / "o", "--by", "model", records)


def test_options_tz_synthetic_and_price_book_reach_the_data(tmp_path, records):
    import json

    from alr_emit.dashboard.builder import build_data  # noqa: F401
    book = tmp_path / "book.json"
    book.write_text(json.dumps({
        "alr_schema": "alr-prices/0.1", "as_of": "2026-10-01", "currency": "USD",
        "unit": "per_million_tokens", "published_at": "2026-10-01T00:00:00Z",
        "entries": [{"vendor": "t", "model": "model-b", "input": 1.0, "output": 10.0,
                     "cache_read": 0.1, "cache_write": 2.0,
                     "higher_tier_above_prompt_tokens": None,
                     "source_url": "https://example.invalid/p", "accessed": "2026-10-01",
                     "verified_by": "maintainer"}]}))
    out = tmp_path / "o"
    assert run("dashboard", "--out", out, "--tz", "utc", "--price-book", book,
               "--include-synthetic", records)[0] == 0
    text = (out / "data.js").read_text()
    doc = site.read_data_js(text)
    assert doc["header"]["tz"] == "utc"
    assert doc["header"]["include_synthetic"] is True
    assert doc["header"]["price_book"]["models"] == 1


# ------------------------------------------------------------------ output directory

def test_a_new_directory_is_created_under_an_existing_parent(tmp_path, records):
    out = tmp_path / "site"
    assert run("dashboard", "--out", out, records)[0] == 0
    assert names(out) == FOUR


def test_a_missing_parent_is_refused_and_no_directory_is_created(tmp_path, records, capsys):
    out = tmp_path / "a" / "b" / "site"
    assert run("dashboard", "--out", out, records)[0] == 1
    err = capsys.readouterr().err
    assert "does not exist" in err and "nothing was written" in err
    assert not (tmp_path / "a").exists()


def test_an_empty_directory_is_used(tmp_path, records):
    out = tmp_path / "site"
    out.mkdir()
    assert run("dashboard", "--out", out, records)[0] == 0


def test_a_previous_dashboard_is_replaced(tmp_path, records):
    out = tmp_path / "site"
    assert run("dashboard", "--out", out, records)[0] == 0
    (out / "data.js").write_text("old")
    assert run("dashboard", "--out", out, records)[0] == 0
    assert names(out) == FOUR
    assert (out / "data.js").read_text() != "old"


def test_a_directory_with_anything_else_is_refused_and_untouched(tmp_path, records, capsys):
    out = tmp_path / "site"
    out.mkdir()
    (out / "notes.txt").write_text("mine")
    (out / "data.js").write_text("old")
    assert run("dashboard", "--out", out, records)[0] == 1
    assert "notes.txt" in capsys.readouterr().err
    assert names(out) == {"notes.txt", "data.js"}
    assert (out / "data.js").read_text() == "old"


def test_a_file_as_the_directory_is_refused(tmp_path, records, capsys):
    target = tmp_path / "afile"
    target.write_text("x")
    assert run("dashboard", "--out", target, records)[0] == 1
    assert "not a directory" in capsys.readouterr().err


def test_a_symlinked_directory_is_refused(tmp_path, records, capsys):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link)
    assert run("dashboard", "--out", link, records)[0] == 1
    assert "symbolic link" in capsys.readouterr().err
    assert names(real) == set()


def test_a_symlinked_entry_is_refused_and_its_target_is_not_written(tmp_path, records, capsys):
    out = tmp_path / "site"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    os.symlink(victim, out / "data.js")
    assert run("dashboard", "--out", out, records)[0] == 1
    assert "not a regular file" in capsys.readouterr().err
    assert victim.read_text() == "keep"


def test_a_directory_named_like_a_site_file_is_refused(tmp_path, records):
    out = tmp_path / "site"
    (out / "data.js").mkdir(parents=True)
    assert run("dashboard", "--out", out, records)[0] == 1


def test_a_write_replaces_a_link_planted_after_the_check(tmp_path, monkeypatch):
    out = tmp_path / "site"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    os.symlink(victim, out / "index.html")
    monkeypatch.setattr(site, "check_out_dir", lambda d: Path(d))
    site.write_site(out, {"rows": 0})
    assert victim.read_text() == "keep"
    assert not (out / "index.html").is_symlink()


def test_nothing_is_left_behind_but_the_four_files(tmp_path, records):
    out = tmp_path / "site"
    run("dashboard", "--out", out, records)
    assert [p.name for p in out.iterdir() if p.name.startswith(".")] == []


# ------------------------------------------------------------------ write errors

def _previous(out, records):
    assert run("dashboard", "--out", out, records)[0] == 0
    (out / "data.js").write_text("old")
    return {p.name: p.read_bytes() for p in out.iterdir()}


def test_an_error_while_writing_is_a_refusal_and_the_previous_dashboard_is_kept(
        tmp_path, records, monkeypatch, capsys):
    out = tmp_path / "site"
    before = _previous(out, records)
    real = site._write_temp

    def failing(directory, name, text):
        if name == "dashboard.css":                 # after data.js and dashboard.js are written
            raise OSError(28, "No space left on device")
        return real(directory, name, text)

    monkeypatch.setattr(site, "_write_temp", failing)
    assert run("dashboard", "--out", out, records)[0] == 1
    err = capsys.readouterr().err
    assert "No space left on device" in err and "nothing was written" in err
    assert "Traceback" not in err
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before   # no temp file, no change


def test_an_error_writing_a_new_directory_removes_it(tmp_path, records, monkeypatch):
    out = tmp_path / "site"

    def failing(directory, name, text):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(site, "_write_temp", failing)
    assert run("dashboard", "--out", out, records)[0] == 1
    assert not out.exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0,
                    reason="needs POSIX directory permissions and a non-root user")
def test_a_read_only_previous_dashboard_is_a_refusal_not_a_traceback(tmp_path, records, capsys):
    out = tmp_path / "site"
    before = _previous(out, records)
    out.chmod(0o555)
    try:
        assert run("dashboard", "--out", out, records)[0] == 1
    finally:
        out.chmod(0o755)
    err = capsys.readouterr().err
    assert "cannot write" in err and "nothing was written" in err
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


def test_an_error_creating_the_directory_is_a_refusal_that_writes_nothing(
        tmp_path, records, monkeypatch, capsys):
    out = tmp_path / "site"
    real = Path.mkdir

    def failing(self, *args, **kwargs):
        if self == out:
            raise OSError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing)
    assert run("dashboard", "--out", out, records)[0] == 1
    err = capsys.readouterr().err
    assert f"cannot create {out}" in err and "Permission denied" in err
    assert "nothing was written" in err and "Traceback" not in err
    assert not out.exists()
    assert names(tmp_path) == {"records.jsonl"}


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0,
                    reason="needs POSIX directory permissions and a non-root user")
def test_a_read_only_parent_is_the_same_refusal(tmp_path, records, capsys):
    parent = tmp_path / "locked"
    parent.mkdir()
    parent.chmod(0o555)
    try:
        assert run("dashboard", "--out", parent / "site", records)[0] == 1
    finally:
        parent.chmod(0o755)
    err = capsys.readouterr().err
    assert "cannot create" in err and "nothing was written" in err and "Traceback" not in err
    assert list(parent.iterdir()) == []
