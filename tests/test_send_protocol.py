"""``alr send`` against the loopback stub: the request, the bytes, the counts and every status."""

from __future__ import annotations

import ast
import gzip
import json
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from ingest_stub import (  # noqa: E402,F401
    TOKEN,
    Answer,
    Limits,
    args_for,
    ingest,
    rec,
    run,
    waits,
    write,
)

from alr_emit import about  # noqa: E402

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
BEARER = "Bear" + "er "


def _cursor_files(home: Path) -> list[Path]:
    return sorted((home / "send").glob("*.json")) if (home / "send").is_dir() else []


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "alr-home"
    path.mkdir()
    monkeypatch.setenv("ALR_EMIT_HOME", str(path))
    return path


# ------------------------------------------------------------------ the request

def test_the_headers_are_exactly_these(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f), capsys)[0] == 0
    (req,) = stub.requests
    assert (req.method, req.path) == ("POST", "/v1/records")
    names = {name.lower() for name, _ in req.headers}
    # host, connection and accept-encoding (identity) are the HTTP layer's own
    assert names == {"authorization", "content-type", "user-agent", "content-encoding",
                     "content-length", "host", "connection", "accept-encoding"}
    assert req.header("Accept-Encoding") == "identity"
    assert not [n for n in names if "schema" in n]
    assert req.header("Authorization") == BEARER + TOKEN
    assert req.header("Content-Type") == "application/x-ndjson"
    assert req.header("User-Agent") == f"alr-emit/{about.installed_version()}"
    assert req.header("Content-Encoding") == "gzip"
    assert int(req.header("Content-Length")) == len(req.raw)
    assert req.header("Transfer-Encoding") is None


def test_the_gzip_body_unzips_to_the_files_exact_lines(ingest, home, tmp_path, capsys):
    stub = ingest()
    lines = [rec(1), rec(2, note="caf" + chr(0xE9)), rec(3)]
    f = write(tmp_path / "r.jsonl", *lines)
    assert run(args_for(stub, f), capsys)[0] == 0
    (req,) = stub.requests
    assert gzip.decompress(req.raw) == f.read_bytes()


def test_no_gzip_sends_the_plain_bytes_without_the_encoding_header(ingest, home, tmp_path,
                                                                    capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    assert run(args_for(stub, f, extra=("--no-gzip",)), capsys)[0] == 0
    (req,) = stub.requests
    assert req.raw == f.read_bytes() and req.header("Content-Encoding") is None


def test_lines_go_byte_for_byte_with_their_carriage_return_and_byte_order_mark(
        ingest, home, tmp_path, capsys):
    stub = ingest()
    f = tmp_path / "r.jsonl"
    f.write_bytes(b"\xef\xbb\xbf" + rec(1) + b"\n" + rec(2) + b"\r\n" + rec(3) + b"\n")
    code, out, _ = run(args_for(stub, f, extra=("--no-gzip",)), capsys)
    assert code == 0
    assert stub.requests[0].raw == f.read_bytes()
    assert f"{f}:1: not_json" in out                 # the service quarantines the mark
    assert "accepted 2" in out


def test_blank_lines_are_skipped_counted_and_passed(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = tmp_path / "r.jsonl"
    f.write_bytes(b"\n" + rec(1) + b"\n  \n\r\n" + rec(2) + b"\n\n")
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0 and "4 blank lines skipped" in err
    assert gzip.decompress(stub.requests[0].raw) == rec(1) + b"\n" + rec(2) + b"\n"
    assert run(args_for(stub, f), capsys)[1].startswith("nothing new")


def test_a_torn_last_line_is_held_for_a_later_run(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), tail=rec(2)[:10])
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0 and f"{f}:2: unterminated last line" in err
    assert stub.sizes() == [1]
    with open(f, "ab") as fh:
        fh.write(rec(2)[10:] + b"\n")
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and stub.sizes() == [1, 1]
    assert gzip.decompress(stub.requests[1].raw) == rec(2) + b"\n"


def test_nothing_new_makes_no_request_and_exits_0(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1))
    assert run(args_for(stub, f), capsys)[0] == 0
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and out == f"nothing new for {stub.url}/v1/records\n"
    assert len(stub.requests) == 1


# ------------------------------------------------------------------ the counts

def _reply(**members):
    def answer(stub, req):
        n = len(req.lines)
        doc = {"status": "ok", "batch_id": "b", "received": n, "accepted": n, "duplicate": 0,
               "quarantined": 0, "lines": []}
        doc.update({k: (v(n) if callable(v) else v) for k, v in members.items()})
        for k in [k for k, v in members.items() if v is None]:
            del doc[k]
        return Answer(200, doc)
    return answer


@pytest.mark.parametrize("reply, advances", [
    (_reply(), True),
    (_reply(received=lambda n: n - 1, accepted=lambda n: n - 1), False),
    (_reply(received=lambda n: n + 1, accepted=lambda n: n + 1), False),
    (_reply(received=None), False),
    (_reply(received=lambda n: str(n)), False),
    (_reply(received=True), False),
])
def test_the_cursor_moves_only_when_received_equals_the_lines_sent(
        reply, advances, ingest, home, tmp_path, capsys):
    stub = ingest()
    stub.script = [reply]
    f = write(tmp_path / "r.jsonl", rec(1), rec(2), rec(3))
    code, out, err = run(args_for(stub, f), capsys)
    if advances:
        assert code == 0 and _cursor_files(home)
    else:
        assert code == 5 and not _cursor_files(home)
        assert "the cursor holds" in err
        # held: the same lines go again on the next run
        assert run(args_for(stub, f), capsys)[0] == 0 and stub.sizes() == [3, 3]


def test_a_mismatch_prints_both_numbers(ingest, home, tmp_path, capsys):
    stub = ingest()
    stub.script = [_reply(received=lambda n: n - 1, accepted=lambda n: n - 1)]
    f = write(tmp_path / "r.jsonl", rec(1), rec(2), rec(3))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 5 and "received 2 of 3 lines sent" in err


def test_the_counts_must_add_up_with_the_duplicates(ingest, home, tmp_path, capsys):
    """received = accepted + duplicate + quarantined: a batch of duplicates is taken."""
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    g = write(tmp_path / "s.jsonl", rec(1), rec(2), rec(3))      # two already taken
    assert run(args_for(stub, f), capsys)[0] == 0
    code, out, _ = run(args_for(stub, g), capsys)
    assert code == 0 and "accepted 1, duplicate 2, quarantined 0" in out
    assert len(_cursor_files(home)) == 1


def test_counts_that_do_not_add_up_are_a_protocol_error(ingest, home, tmp_path, capsys):
    stub = ingest()
    stub.script = [_reply(accepted=lambda n: n - 1)]
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 5 and not _cursor_files(home)


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b"", b"\xff\xfe"])
def test_a_200_whose_body_cannot_be_read_holds_the_cursor(body, ingest, home, tmp_path,
                                                          capsys):
    stub = ingest()
    stub.script = [Answer(200, body)]
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 5 and "could not be read" in err and not _cursor_files(home)


_OK = b'"accepted": 1, "duplicate": 0, "quarantined": 0'


@pytest.mark.parametrize("body", [
    b'{"received": 1, "received": 1, ' + _OK + b'}',                 # a repeated key
    b'{"received": 1, ' + _OK + b', "future": NaN}',                  # NaN
    b'{"received": 9007199254740993, "accepted": 9007199254740993, '
    b'"duplicate": 0, "quarantined": 0}',                            # a count above 2^53
], ids=["repeated-key", "nan", "above-2^53"])
def test_a_reply_json_does_not_read_is_no_counts_never_numbers(body, ingest, home, tmp_path,
                                                               capsys):
    """The reply is parsed strictly: each of these is "no counts" (the protocol-error path
    of an unreadable reply), never numbers, though a lenient parser would read them."""
    stub = ingest()
    stub.script = [Answer(200, body)]
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 5 and "could not be read" in err and not _cursor_files(home)


def test_unknown_members_are_ignored_in_a_200(ingest, home, tmp_path, capsys):
    stub = ingest()
    stub.script = [_reply(future={"nested": [1, 2]}, warnings=["w"], status="new-status")]
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and "accepted 2" in out and _cursor_files(home)


# ------------------------------------------------------------------ output

def test_the_output_of_a_mixed_batch(ingest, home, tmp_path, capsys):
    stub = ingest()
    f = write(tmp_path / "r.jsonl", rec(1), b'{"no":"schema"}', b"[1]", rec(2), rec(1),
              rec(3, alr_schema="alr/0.2"), b"PRIVATE-MARKER not json")
    code, out, err = run(args_for(stub, f), capsys)
    assert code == 0
    assert out == (
        f"batch 1: {f}:1 to 7: sent 7, received 7, accepted 2, duplicate 1, quarantined 4 "
        "(missing_schema 1, not_json 1, not_object 1, unsupported_schema 1)\n"
        f"  {f}:2: missing_schema\n"
        f"  {f}:3: not_object\n"
        f"  {f}:6: unsupported_schema\n"
        f"  {f}:7: not_json\n"
        f"sent 7 lines to {stub.url}/v1/records in 1 batch: received 7, accepted 2, "
        "duplicate 1, quarantined 4 (missing_schema 1, not_json 1, not_object 1, "
        "unsupported_schema 1)\n")
    assert "PRIVATE-MARKER" not in out + err


def test_positions_count_only_the_lines_sent(ingest, home, tmp_path, capsys):
    """The service numbers the non-empty lines of a batch from 1; blank lines are never
    sent, so each position maps back to its file:line through the lines sent."""
    stub = ingest()
    f = tmp_path / "r.jsonl"
    f.write_bytes(b"\n\n" + rec(1) + b"\n\n" + b"[1]\n")
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and f"  {f}:5: not_object\n" in out


# ------------------------------------------------------------------ other statuses

@pytest.mark.parametrize("status, code, words", [
    (400, 6, "refused the batch: HTTP 400 (error bad_request)"),
    (404, 6, "refused the batch: HTTP 404 (error bad_request)"),
    (405, 6, "refused the batch: HTTP 405 (error bad_request)"),
    (409, 6, "refused the batch: HTTP 409"),
    (415, 6, "refused the batch: HTTP 415"),
    (422, 6, "refused the batch: HTTP 422"),
    (301, 5, "a redirect"),
    (302, 5, "a redirect"),
    (307, 5, "a redirect"),
    (308, 5, "a redirect"),
    (201, 5, "not 200"),
    (202, 5, "not 200"),
    (204, 5, "not 200"),
    (102, 5, "not 200"),
])
def test_each_other_status_stops_holds_the_cursor_and_is_sent_once(
        status, code, words, ingest, home, tmp_path, capsys, waits):
    stub = ingest()
    body = None if status in (204, 102) else {"error": "bad_request", "echo": "PRIVATE-MARKER"}
    headers = {"Location": "/v1/elsewhere"} if 300 <= status < 400 else {}
    stub.script = [Answer(status, body, headers)]
    f = write(tmp_path / "r.jsonl", rec(1), rec(2))
    got, out, err = run(args_for(stub, f), capsys)
    assert got == code and words in err
    assert len(stub.requests) == 1 and waits == []            # never retried, never followed
    assert not _cursor_files(home)
    assert "PRIVATE-MARKER" not in out + err and "alr_id" not in err


def test_a_302_is_not_followed(ingest, home, tmp_path, capsys):
    stub = ingest()
    stub.script = [Answer(302, None, {"Location": "/v1/records-moved"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 5 and [r.path for r in stub.requests] == ["/v1/records"]


def test_an_error_code_that_is_free_text_is_not_printed(ingest, home, tmp_path, capsys):
    stub = ingest()
    stub.script = [Answer(400, {"error": "PRIVATE MARKER with spaces"})]
    f = write(tmp_path / "r.jsonl", rec(1))
    code, _, err = run(args_for(stub, f), capsys)
    assert code == 6 and "HTTP 400" in err and "PRIVATE" not in err


# ------------------------------------------------------------------ never reordered

def test_a_correction_and_its_target_go_in_file_order_in_separate_batches(
        ingest, home, tmp_path, capsys):
    stub = ingest(limits=Limits(batch_lines=1))
    target = rec(1)
    correction = json.dumps({"alr_schema": "alr-cost/0.1", "alr_id": "cost-1",
                             "target_alr_id": "id-1"}, separators=(",", ":")).encode("utf-8")
    f = write(tmp_path / "r.jsonl", correction, target)
    code, out, _ = run(args_for(stub, f), capsys)
    assert code == 0 and stub.sizes() == [2, 1, 1]        # a 413 (one line a batch), then two
    assert [r.lines for r in stub.requests[1:]] == [[correction], [target]]
    assert "accepted 2" in out
    assert run(args_for(stub, f), capsys)[1].startswith("nothing new")


def test_no_code_in_the_sender_reorders_lines():
    for name in ("send.py", "send_plan.py"):
        tree = ast.parse((PACKAGE_ROOT / "alr_emit" / name).read_text(encoding="utf-8"))
        called = {getattr(n.func, "id", None) or getattr(n.func, "attr", None)
                  for n in ast.walk(tree) if isinstance(n, ast.Call)}
        assert not called & {"sort", "reverse", "reversed", "shuffle", "groupby"}, name
        sorted_args = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                       and getattr(n.func, "id", None) == "sorted"]
        # sorted() only orders the quarantine codes of a printed count
        assert all("codes" in ast.unparse(n) for n in sorted_args), name
