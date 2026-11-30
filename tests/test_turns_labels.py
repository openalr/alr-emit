"""The `#` cell of `alr turns`, and the basis of a harness-reported session cost."""

from test_viewer import _session, _turn, corpus_of, run, write_jsonl

from alr_emit.viewer import render
from alr_emit.viewer.pricebook import load_price_book


def _rows(records, corpus, book):
    lines = render.turn_lines(records, corpus, book, "utc", set())
    return [line.split()[0] for line in lines[2:2 + len(records)]]


def test_session_root_turn_and_subagent_labels():
    spawning = _turn("s", 1)
    sub = _turn("s:sub:a1", 1, parent=spawning["request_id"])
    session = _session("s", cost=0.5, finished_at="2026-10-01T12:09:00Z")
    corpus = corpus_of(spawning, sub, _turn("s", 2, finished_at="2026-10-01T12:05:00Z"), session)
    records = corpus.current_records()
    labels = dict(zip([r["request_id"] for r in records], _rows(records, corpus, load_price_book())))
    assert labels["s"] == "session"
    assert labels["s:t0001"] == "1" and labels["s:t0002"] == "2"      # a root turn is not "sub"
    assert labels["s:sub:a1:t0001"] == "sub"


def test_a_harness_reported_session_cost_shows_an_unstated_basis(tmp_path):
    """The viewer never infers a basis (SPEC 2.2): harness_reported with none stays `?`."""
    path = write_jsonl(tmp_path / "r.jsonl", [_session("s", cost=0.0408838), _turn("s", 1)])
    _, out = run("turns", "last", str(path))
    row = next(line for line in out.splitlines() if line.startswith("session ") and "$" in line)
    assert "$0.0408 ?" in row or "$0.0409 ?" in row
    assert "harness-reported" in out
