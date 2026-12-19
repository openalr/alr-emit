"""``alr send``'s batches: their size, the 413 halving and the limits the service advertises."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from ingest_stub import (  # noqa: E402,F401
    Answer,
    Limits,
    args_for,
    ingest,
    rec,
    run,
    waits,
    write,
)

from alr_emit import send_plan  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "alr-home"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(path))
    return path


def _records(n: int, **extra) -> list[bytes]:
    return [rec(i, **extra) for i in range(1, n + 1)]


# ------------------------------------------------------------------ the largest batch

def test_at_most_1000_lines_a_batch(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False)
    f = write(tmp_path / "r.jsonl", *_records(2500))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes() == [1000, 1000, 500]


def test_at_most_1_mib_a_batch_counted_before_gzip(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits=Limits(batch_bytes=4 << 20, line_bytes=1 << 20))
    pad = "p" * 100_000
    f = write(tmp_path / "r.jsonl", *_records(25, pad=pad))
    assert run(args_for(stub, f), capsys)[0] == 0
    line = len(rec(1, pad=pad)) + 1
    per_batch = (1 << 20) // line
    assert stub.sizes()[0] == per_batch
    assert all(len(r.body) <= 1 << 20 for r in stub.requests)
    assert sum(stub.sizes()) == 25
    assert all(len(r.raw) < len(r.body) for r in stub.requests)      # gzip made them smaller


def test_a_batch_never_spans_two_files(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "a.jsonl", *_records(3))
    g = write(tmp_path / "b.jsonl", rec(4), rec(5))
    assert run(args_for(stub, f, g), capsys)[0] == 0
    assert stub.sizes() == [3, 2]
    assert gzip.decompress(stub.requests[0].raw) == f.read_bytes()
    assert gzip.decompress(stub.requests[1].raw) == g.read_bytes()


def test_the_limits_endpoint_is_never_called(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", *_records(3))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert {r.path for r in stub.requests} == {"/v1/records"}


# ------------------------------------------------------------------ 413 halving

def test_a_413_halves_the_batch_until_it_fits_and_it_never_grows_again(
        ingest, home, tmp_path, capsys, waits):
    stub = ingest(advertise=False, limits_in_413=False, limits=Limits(batch_lines=3))
    f = write(tmp_path / "r.jsonl", *_records(10))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0
    assert stub.sizes() == [10, 5, 3, 3, 3, 1]
    assert waits == []                                    # a 413 is no retry: no wait
    assert "accepted 10" in out


def test_an_odd_batch_is_halved_rounding_up(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits_in_413=False, limits=Limits(batch_lines=4))
    f = write(tmp_path / "r.jsonl", *_records(9))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes() == [9, 5, 3, 3, 3]


def test_a_service_that_413s_everything_stops_at_one_line_with_exit_6(
        ingest, home, tmp_path, capsys, waits):
    """The service promises never to 413 one line; a stub that breaks the promise
    meets the sender's last defence: it stops, never loops."""
    stub = ingest(always_413=True, advertise=False, limits_in_413=False)
    f = write(tmp_path / "r.jsonl", *_records(4))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 6 and "a 413 still refused at one line" in err and f"{f}:1" in err
    assert stub.sizes() == [4, 2, 1]
    assert not (home / "send").is_dir() or not list((home / "send").glob("*.json"))


def test_a_line_over_the_batch_limit_but_within_the_line_cap_is_still_sent_alone(
        ingest, home, tmp_path, capsys):
    """The 413 says 600 bytes a batch and 1,000 a line; a 950-byte line still goes,
    alone (one line never gets 413), and the service takes it."""
    stub = ingest(limits=Limits(batch_bytes=600, line_bytes=1000))
    big = rec(2, pad="q" * 900)
    assert 600 < len(big) <= 1000
    f = write(tmp_path / "r.jsonl", rec(1), big, rec(3))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0
    assert [r.lines for r in stub.requests] == [[rec(1), big, rec(3)], [rec(1)], [big], [rec(3)]]
    assert "line_too_large" not in out and "accepted 3" in out


# ------------------------------------------------------------------ the line cap

CAP = send_plan.MAX_LINE_BYTES
MARKER = "OVERSIZE-CONTENT-MARKER"


def _sized(n: int, size: int, end: bytes = b"") -> bytes:
    """A record line of exactly ``size`` bytes (no line feed), ``end`` its last bytes."""
    base = len(rec(n, pad=MARKER)) + len(end)
    line = rec(n, pad=MARKER + "x" * (size - base)) + end
    assert len(line) == size
    return line


def _report(f: Path, line_no: int, body: bytes) -> str:
    return (f"  {f}:{line_no}: line_too_large ({len(body)} bytes, sha256 "
            f"{hashlib.sha256(body).hexdigest()})\n")


def _wide(**options) -> Limits:
    """Service limits that never refuse a line the sender's own cap lets through."""
    return Limits(**{"batch_bytes": 8 << 20, "line_bytes": 4 << 20, **options})


def _cursor_files(home: Path) -> list[str]:
    folder = home / "send"
    return sorted(p.suffix for p in folder.iterdir()) if folder.is_dir() else []


def test_a_line_of_exactly_the_cap_is_sent(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits=_wide())
    exact = _sized(2, CAP)
    f = write(tmp_path / "r.jsonl", rec(1), exact, rec(3))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0
    # over the 1 MiB batch with its line feed, so it goes alone; never skipped
    assert [r.lines for r in stub.requests] == [[rec(1)], [exact], [rec(3)]]
    assert "line_too_large" not in out and "accepted 3" in out


def test_a_line_one_byte_over_the_cap_is_skipped_reported_and_never_sent(
        ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits=_wide())
    big = _sized(3, CAP + 1)
    f = write(tmp_path / "r.jsonl", rec(1), rec(2), big, rec(4), rec(5))
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0
    # the lines before and after batch as usual, in file order; the big one never travels
    assert [r.lines for r in stub.requests] == [[rec(1), rec(2)], [rec(4), rec(5)]]
    assert all(MARKER.encode() not in r.raw and MARKER.encode() not in (r.body or b"")
               for r in stub.requests)
    assert _report(f, 3, big) in out
    assert MARKER not in out + err
    assert out.endswith(f"sent 4 lines to {stub.url}/v1/records in 2 batches: received 4, "
                        "accepted 4, duplicate 0, quarantined 1 (line_too_large 1)\n")
    assert _cursor_files(home) == [".json", ".lock"]      # no new file: the report is the record
    # the cursor is past it: a second run sends nothing and reports nothing
    stub.requests.clear()
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and out.startswith("nothing new") and stub.requests == []
    assert "line_too_large" not in out


def test_a_run_whose_only_lines_are_over_the_cap_exits_0_and_passes_them(
        ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits=_wide())
    big = _sized(1, CAP + 1)
    f = write(tmp_path / "r.jsonl", big)
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0 and stub.requests == []
    assert out == (_report(f, 1, big) + f"sent 0 lines to {stub.url}/v1/records in 0 batches: "
                   "received 0, accepted 0, duplicate 0, quarantined 1 (line_too_large 1)\n")
    assert MARKER not in out + err
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and out.startswith("nothing new") and stub.requests == []


def test_a_trailing_carriage_return_counts_toward_the_size(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits=_wide())
    at_cap = _sized(1, CAP, end=b"\r")
    over = _sized(2, CAP + 1, end=b"\r")
    f = write(tmp_path / "r.jsonl", at_cap, over, rec(3))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0
    assert [r.lines for r in stub.requests] == [[at_cap], [rec(3)]]
    assert _report(f, 2, over) in out
    assert f":1: line_too_large" not in out


def test_the_size_excludes_the_line_feed_and_a_last_line_without_one_is_measured_whole():
    limits = send_plan.Limits()
    for end in (b"\n", b""):
        exact = send_plan.Item("line", "f:1", 0, raw=b"a" * CAP + end)
        over = send_plan.Item("line", "f:1", 0, raw=b"a" * (CAP + 1) + end)
        crlf = send_plan.Item("line", "f:1", 0, raw=b"a" * CAP + b"\r" + end)
        assert send_plan.line_body(exact.raw) == b"a" * CAP
        assert not send_plan.over_cap(exact, limits)
        assert send_plan.over_cap(over, limits)
        assert send_plan.over_cap(crlf, limits)
    assert send_plan.skip_report(send_plan.Item("line", "f:9", 0, raw=b"a" * (CAP + 1))) == (
        f"  f:9: line_too_large ({CAP + 1} bytes, sha256 "
        f"{hashlib.sha256(b'a' * (CAP + 1)).hexdigest()})")


def test_an_unterminated_last_line_over_the_cap_is_held_not_skipped(
        ingest, home, tmp_path, capsys):
    """A last line with no line feed may still be being written: held for a later run,
    as any such line is, never reported or passed while it is unfinished."""
    stub = ingest(advertise=False, limits=_wide())
    big = _sized(2, CAP + 1)
    f = write(tmp_path / "r.jsonl", rec(1), tail=big)
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0 and [r.lines for r in stub.requests] == [[rec(1)]]
    assert "line_too_large" not in out and f"{f}:2: unterminated last line" in err
    with f.open("ab") as fh:
        fh.write(b"\n")
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and _report(f, 2, big) in out and len(stub.requests) == 1


def test_an_advertised_line_limit_below_1_mib_lowers_the_cap(ingest, home, tmp_path, capsys):
    stub = ingest(limits=_wide(line_bytes=1000))
    first = write(tmp_path / "a.jsonl", rec(1))
    exact, big = _sized(3, 1000), _sized(4, 1001)
    f = write(tmp_path / "r.jsonl", rec(2), exact, big, rec(5))
    code, out, err = run(args_for(stub, first, f), capsys)
    assert code == 0
    assert [r.lines for r in stub.requests] == [[rec(1)], [rec(2), exact], [rec(5)]]
    assert _report(f, 3, big) in out and MARKER not in out + err


def test_a_413_bodys_line_limit_lowers_the_cap(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits_in_413=True, limits=_wide(batch_lines=2,
                                                                    line_bytes=1000))
    big = _sized(3, 1001)
    f = write(tmp_path / "r.jsonl", rec(1), rec(2), big, rec(4))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0
    # the first try went before the service had said a line limit; after the 413 the
    # big line is over the lowered cap and is skipped, never sent again
    assert [r.lines for r in stub.requests] == [[rec(1), rec(2), big, rec(4)],
                                                [rec(1), rec(2)], [rec(4)]]
    assert _report(f, 3, big) in out


@pytest.mark.parametrize("where", ["header", "413"])
def test_an_advertised_line_limit_above_1_mib_never_raises_the_cap(
        where, ingest, home, tmp_path, capsys):
    if where == "header":
        stub = ingest(limits=_wide(line_bytes=2 << 20))
    else:
        stub = ingest(advertise=False)
        stub.script = [Answer(413, {"error": "batch_too_large",
                                    "limits": {"max_batch_lines": 1, "max_batch_bytes": 8 << 20,
                                               "max_line_bytes": 2 << 20}})]
        stub.limits = _wide()
    first = write(tmp_path / "a.jsonl", rec(1), rec(2))
    big = _sized(3, CAP + 1)
    f = write(tmp_path / "r.jsonl", big, rec(4))
    code, out, _ = run(args_for(stub, first, f), capsys)
    assert code == 0
    assert all(big not in r.lines for r in stub.requests)
    assert _report(f, 1, big) in out
    limits = send_plan.Limits()
    limits.advertised(line_bytes=2 << 20)
    assert limits.line_bytes == CAP


def test_a_cap_lowered_mid_batch_skips_the_line_at_the_front(ingest, home, tmp_path, capsys):
    """A 413 for a batch that holds a line the service's limit now puts over the cap:
    the batch is cut before that line, and the line, at the front, is skipped."""
    stub = ingest(advertise=False, limits_in_413=True, limits=_wide(batch_lines=1,
                                                                    line_bytes=1000))
    big = _sized(1, 1001)
    f = write(tmp_path / "r.jsonl", big, rec(2))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0
    assert [r.lines for r in stub.requests] == [[big, rec(2)], [rec(2)]]
    assert _report(f, 1, big) in out


def test_two_files_each_with_a_line_over_the_cap(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits=_wide())
    a_big, b_big = _sized(2, CAP + 1), _sized(4, CAP + 5)
    f = write(tmp_path / "a.jsonl", rec(1), a_big)
    g = write(tmp_path / "b.jsonl", b_big, rec(3))
    code, out, _ = run(args_for(stub, f, g), capsys)
    assert code == 0
    assert [r.lines for r in stub.requests] == [[rec(1)], [rec(3)]]
    assert _report(f, 2, a_big) in out and _report(g, 1, b_big) in out
    assert "quarantined 2 (line_too_large 2)" in out


def test_a_dry_run_reports_the_skip_and_sends_nothing(home, tmp_path, capsys):
    big = _sized(2, CAP + 1)
    f = write(tmp_path / "r.jsonl", rec(1), big, rec(3))
    code, out, err = run(["--destination", "https://ingest.example.test", "--dry-run", str(f)],
                         capsys)
    assert code == 0
    assert out == (f"batch 1: {f}:1 to 1, 1 lines, {len(rec(1)) + 1} bytes\n"
                   + _report(f, 2, big)
                   + f"batch 2: {f}:3 to 3, 1 lines, {len(rec(3)) + 1} bytes\n")
    assert "dry run: 2 lines in 2 batches" in err and MARKER not in out + err
    assert not (home / "send").exists()


# ------------------------------------------------------------------ advertised limits

def test_a_413_bodys_limits_are_used_without_headers(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False, limits_in_413=True, limits=Limits(batch_lines=2))
    f = write(tmp_path / "r.jsonl", *_records(10))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes() == [10, 2, 2, 2, 2, 2]


def test_headers_on_a_200_lower_the_next_batches(ingest, home, tmp_path, capsys):
    stub = ingest(limits=Limits(batch_lines=4, batch_bytes=1 << 20))
    f = write(tmp_path / "a.jsonl", *_records(3))
    g = write(tmp_path / "b.jsonl", *[rec(i) for i in range(10, 20)])
    assert run(args_for(stub, f, g), capsys)[0] == 0
    assert stub.sizes() == [3, 4, 4, 2]


def test_a_larger_advertised_limit_never_grows_the_batch(ingest, home, tmp_path, capsys):
    """Halved to 3 by two 413s; the service then takes and advertises 1,000 lines, and
    the batch stays at 3 for the rest of the run."""
    stub = ingest(advertise=False, limits_in_413=False, limits=Limits(batch_lines=3))

    def grow(s, req):
        s.limits, s.advertise = Limits(batch_lines=1000), True
        return None

    stub.script = [lambda s, req: None, lambda s, req: None, grow]
    f = write(tmp_path / "r.jsonl", *_records(10))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes() == [10, 5, 3, 3, 3, 1]
    assert stub.requests[2].lines and stub.advertise


@pytest.mark.parametrize("value", ["0", "abc", "-5", "1.5", ""])
def test_an_advertised_limit_that_is_not_a_positive_integer_is_ignored_with_one_note(
        value, ingest, home, tmp_path, capsys, waits):
    stub = ingest(advertise=False)
    stub.script = [Answer(503, None, {"ALR-Max-Batch-Lines": value,
                                      "ALR-Max-Batch-Bytes": value})]
    f = write(tmp_path / "r.jsonl", *_records(5))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 0 and stub.sizes() == [5, 5]
    assert err.count("not a positive integer") == 1


def test_a_413_with_extra_members_is_read(ingest, home, tmp_path, capsys):
    stub = ingest(advertise=False)
    stub.script = [Answer(413, {"error": "batch_too_large", "future": {"x": 1},
                                "limits": {"max_batch_lines": 2, "max_batch_bytes": 1 << 20,
                                           "max_line_bytes": 1 << 18, "max_other": 7}})]
    f = write(tmp_path / "r.jsonl", *_records(6))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes() == [6, 2, 2, 2]


@pytest.mark.parametrize("bad", [0, -1, "2", 1.5, True, None])
def test_a_413_limit_that_is_not_a_positive_integer_is_ignored(bad, ingest, home, tmp_path,
                                                                capsys):
    stub = ingest(advertise=False)
    stub.script = [Answer(413, {"error": "batch_too_large", "limits": {"max_batch_lines": bad}})]
    f = write(tmp_path / "r.jsonl", *_records(6))
    assert run(args_for(stub, f), capsys)[0] == 0
    assert stub.sizes() == [6, 3, 3]


# ------------------------------------------------------------------ a time 413

def _run_against(ingest, tmp_path, capsys, home, detail):
    stub = ingest(advertise=False, limits=Limits(batch_lines=1000))
    stub.script = [lambda s, req: Answer(413, {"error": "batch_too_large", "detail": detail,
                                               "limits": s.limits.doc()})]
    f = write(tmp_path / f"r-{len(detail)}.jsonl", *_records(8))
    code, out, err = run(args_for(stub, f), capsys)
    return code, stub.sizes(), out.replace(str(f), "FILE").replace(stub.url, "URL"), err


def test_a_time_413_is_halved_exactly_like_a_size_413(ingest, home, tmp_path, capsys,
                                                      monkeypatch):
    size = _run_against(ingest, tmp_path, capsys, home, "the batch is over a limit")
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "other-home"))
    timed = _run_against(ingest, tmp_path, capsys, home, "not processed in time")
    assert size == timed
    assert size[0] == 0 and size[1] == [8, 4, 4]


# ------------------------------------------------------------------ the batcher alone

def test_take_never_reorders_and_keeps_blank_lines_with_their_batch():
    items = [send_plan.Item("line", f"f:{i}", i, raw=b"x\n") for i in range(1, 4)]
    blank = send_plan.Item("blank", "f:b", 0, raw=b"\n")
    queue = [items[0], blank, items[1], items[2], blank]
    assert send_plan.take(queue, send_plan.Limits(lines=2)) == 3
    assert send_plan.take(queue, send_plan.Limits()) == 4
    assert json.dumps([i.where for i in queue]) == json.dumps(["f:1", "f:b", "f:2", "f:3", "f:b"])
