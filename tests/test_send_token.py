"""``alr send``'s token: ALR_SEND_TOKEN, else the token file; never argv, never printed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from ingest_stub import (  # noqa: E402,F401
    FORBIDDEN_TOKEN,
    TOKEN,
    args_for,
    ingest,
    rec,
    run,
    waits,
    write,
)

from alr_emit import otel_ctl, send_plan  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "alr-home"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(path))
    monkeypatch.delenv("ALR_SEND_TOKEN", raising=False)
    return path


def _token_file(home: Path, data: bytes, mode: int = 0o600) -> Path:
    path = home / "send.token"
    path.write_bytes(data)
    os.chmod(path, mode)
    return path


def test_the_token_file_is_read(home):
    _token_file(home, TOKEN.encode("ascii"))
    assert send_plan.read_token() == TOKEN


def test_one_final_line_feed_is_the_files_end_not_the_token(home):
    _token_file(home, TOKEN.encode("ascii") + b"\n")
    assert send_plan.read_token() == TOKEN


def test_the_variable_wins_over_the_file(home, monkeypatch):
    _token_file(home, b"from-the-file")
    monkeypatch.setenv("ALR_SEND_TOKEN", "from-the-variable")
    assert send_plan.read_token() == "from-the-variable"


def test_no_token_is_refused_naming_both_places(home):
    with pytest.raises(send_plan.Refused) as refused:
        send_plan.read_token()
    assert "ALR_SEND_TOKEN" in str(refused.value) and "send.token" in str(refused.value)


@pytest.mark.parametrize("data", [
    b"CANARY-TOK-1\r\n", b"CANARY-TOK-1\r", b"CANARY\nTOK-1", b"CANARY TOK-1", b"CANARY\tTOK",
    b"", b"\n", ("CANARY-TOK-" + chr(0xE9)).encode("utf-8"), b"CANARY-TOK-1\n\n",
])
def test_a_token_file_with_whitespace_or_other_bytes_is_refused_unshown(home, data):
    _token_file(home, data)
    with pytest.raises(send_plan.Refused) as refused:
        send_plan.read_token()
    assert "CANARY" not in str(refused.value) and "visible ASCII" in str(refused.value)


@pytest.mark.parametrize("value", ["CANARY TOK", "CANARY\nTOK", "CANARY-" + chr(0xE9)])
def test_a_bad_variable_is_refused_unshown(home, monkeypatch, value):
    monkeypatch.setenv("ALR_SEND_TOKEN", value)
    with pytest.raises(send_plan.Refused) as refused:
        send_plan.read_token()
    assert "CANARY" not in str(refused.value)


def test_a_token_file_too_large_is_refused(home):
    _token_file(home, b"x" * (send_plan.TOKEN_MAX_BYTES + 1))
    with pytest.raises(send_plan.Refused, match="larger than"):
        send_plan.read_token()


def test_a_directory_is_refused(home):
    (home / "send.token").mkdir()
    with pytest.raises(send_plan.Refused, match="not a regular file"):
        send_plan.read_token()


@pytest.mark.skipif(not otel_ctl.is_posix(), reason="a symbolic link needs POSIX")
def test_a_link_is_refused_even_to_a_good_file(home, tmp_path):
    real = tmp_path / "real.token"
    real.write_bytes(TOKEN.encode("ascii"))
    os.chmod(real, 0o600)
    (home / "send.token").symlink_to(real)
    with pytest.raises(send_plan.Refused, match="is a link"):
        send_plan.read_token()


@pytest.mark.skipif(not otel_ctl.is_posix(), reason="file modes need POSIX")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o601])
def test_a_token_file_others_may_read_is_refused(home, mode):
    _token_file(home, TOKEN.encode("ascii"), mode)
    with pytest.raises(send_plan.Refused, match="make it 0600"):
        send_plan.read_token()


@pytest.mark.skipif(not otel_ctl.is_posix(), reason="file owners need POSIX")
def test_a_token_file_of_another_user_is_refused(home, monkeypatch):
    _token_file(home, TOKEN.encode("ascii"))
    monkeypatch.setattr(send_plan, "_uid", lambda: os.stat(home / "send.token").st_uid + 1)
    with pytest.raises(send_plan.Refused, match="not yours"):
        send_plan.read_token()


def test_off_posix_only_the_link_and_regular_file_checks_run(home, monkeypatch):
    """Through the is_posix seam: a mode that POSIX refuses is not judged on Windows."""
    _token_file(home, TOKEN.encode("ascii"), 0o644)
    monkeypatch.setattr(otel_ctl, "is_posix", lambda: False)
    assert send_plan.read_token() == TOKEN


# ------------------------------------------------------------------ never printed, never kept

def _everything(home: Path, tmp_path: Path, *texts: str) -> str:
    """Every byte a run could have left the token in: its output, the cursor and the records."""
    kept = [p.read_bytes().decode("utf-8", "replace") for p in home.rglob("*") if p.is_file()
            and p.name != "send.token"]
    kept += [p.read_bytes().decode("utf-8", "replace") for p in tmp_path.glob("*.jsonl")]
    return "\n".join([*texts, *kept])


def test_a_refused_token_holds_the_cursor_and_is_never_shown(ingest, home, tmp_path, capsys,
                                                             monkeypatch, waits):
    stub = ingest()
    canary = "CANARY-SECRET-" + "4k" * 10
    monkeypatch.setenv("ALR_SEND_TOKEN", canary)
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 4
    assert "HTTP 401" in err and "error unauthorized" in err
    assert canary not in _everything(home, tmp_path, out, err)
    assert stub.requests[0].header("Authorization") == "Bearer " + canary
    assert not list((home / "send").glob("*.json"))          # nothing was taken: no cursor
    assert waits == []                                        # 401 is never retried


def test_a_forbidden_token_exits_4_and_is_never_shown(ingest, home, tmp_path, capsys,
                                                      monkeypatch, waits):
    stub = ingest()
    _token_file(home, FORBIDDEN_TOKEN.encode("ascii"))
    f = write(tmp_path / "r.jsonl", rec(1))
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 4 and "HTTP 403" in err and "error forbidden" in err
    assert FORBIDDEN_TOKEN not in _everything(home, tmp_path, out, err)


def test_a_good_token_from_the_file_sends_and_is_never_kept(ingest, home, tmp_path, capsys):
    stub = ingest()
    _token_file(home, TOKEN.encode("ascii") + b"\n")
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0 and "accepted 2" in out
    assert list((home / "send").glob("*.json"))               # the cursor was written
    assert TOKEN not in _everything(home, tmp_path, out, err)


def test_a_dry_run_reads_no_token(home, tmp_path, capsys):
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(["--destination", "https://ingest.example.test", "--dry-run", str(f)],
                       capsys)
    assert code == 0 and "nothing sent" in err
