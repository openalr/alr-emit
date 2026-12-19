"""Every reader survives damaged input: no traceback, nothing dropped silently,
no line text in a message, and the good lines around a bad one still read.

Table-driven over ``tests/malformed_corpus.py``: each damage class (rows) is
run through each reader (columns). A damaged line is named by ``file:line``;
the figures of the lines around it are unchanged.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
from pathlib import Path

import malformed_corpus as mc
import pytest

from alr_emit import jsonl
from alr_emit.session import SessionStore
from alr_emit.sink import JsonlSink
from alr_emit.viewer import cli
from alr_emit.viewer.corpus import load
from alr_emit.viewer.pricebook import load_price_book
from alr_emit.viewer.summary import summarize

RECORD_CASES = {c.name: c for c in mc.build_cases()}
LINE_CASES = {c.name: c for c in mc.build_cases(good=mc.good_reply, scope="line")}
TURN_CASES = {c.name: c for c in mc.build_cases(good=mc.good_turn, scope="line")}


def positions(lines, path: Path) -> list[int]:
    """The line numbers of ``<path>:<n>`` entries in ``lines``, in order."""
    pattern = re.compile(re.escape(str(path)) + r":(\d+)(?::|$)")
    return [int(m.group(1)) for line in lines if (m := pattern.match(line))]


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(argv, out)
    return code, out.getvalue(), err.getvalue()


def write(tmp_path: Path, case: mc.Case) -> Path:
    path = tmp_path / "records.jsonl"
    path.write_bytes(case.data)
    return path


def assert_reasons(case: mc.Case, lines, path: Path) -> None:
    """Each damaged line the case states a reason for is named with that reason."""
    for number, reason in case.bad_reasons:
        named = [line for line in lines if line.startswith(f"{path}:{number}: ")]
        assert named, (number, reason)
        assert all(line.endswith(reason) for line in named), (number, reason, named)


def assert_clean(*texts: str) -> None:
    for text in texts:
        assert mc.MARK not in text


# --------------------------------------------------------------- the readers
# Each takes (case, path, tmp_path) and asserts its own contract.

def r_corpus_load(case, path, tmp_path):
    corpus = load([path])
    assert sorted(positions([str(p) for p in corpus.problems], path)) == list(case.bad_lines)
    assert_reasons(case, [str(p) for p in corpus.problems], path)
    assert len(corpus.records) == case.good
    assert len(corpus.current) == case.good
    assert sum(corpus.other.values()) == case.other
    assert_clean(*(str(p) for p in corpus.problems), *corpus.other)


def r_corpus_summary(case, path, tmp_path):
    corpus = load([path])
    summary = summarize(corpus, "day", load_price_book(None), tz="utc")
    assert summary.total.records == case.good


def r_summary_json(case, path, tmp_path):
    code, out, err = run(["summary", "--json", str(path)])
    assert code == 0                       # a summary reports problems, it does not fail on them
    doc = json.loads(out)                  # and its JSON is JSON (no NaN / Infinity)
    assert doc["total"]["records"] == case.good
    assert positions(doc["problems"], path) == list(case.bad_lines)
    assert_reasons(case, doc["problems"], path)
    assert sum(doc["other_schemas"].values()) == case.other
    assert_clean(out, err)


def r_summary_text(case, path, tmp_path):
    code, out, err = run(["summary", str(path)])
    assert code == 0
    if case.bad_lines:
        assert f"{len(case.bad_lines)} lines or records could not be used" in out
    assert_clean(out, err)


def r_turns_json(case, path, tmp_path):
    code, out, err = run(["turns", "last", "--json", str(path)])
    assert_clean(out, err)
    if not case.good:
        assert code == 1 and "no current records" in err
        return
    assert code == 0
    assert json.loads(out)["record_count"] == case.good


def r_turns_text(case, path, tmp_path):
    code, out, err = run(["turns", "last", str(path)])
    assert_clean(out, err)
    assert code == (0 if case.good else 1)
    if case.good and case.bad_lines:
        assert f"{len(case.bad_lines)} lines or records could not be used" in out


def r_check_json(case, path, tmp_path):
    code, out, err = run(["check", "--json", str(path)])
    doc = json.loads(out)
    assert code == (1 if case.bad_lines else 0)    # a problem is an error here
    assert doc["ok"] is (not case.bad_lines)
    assert doc["records"] == case.good
    assert positions(doc["problems"], path) == list(case.bad_lines)
    assert_reasons(case, doc["problems"], path)
    assert sum(doc["other_schemas"].values()) == case.other
    assert_clean(out, err)


def r_check_text(case, path, tmp_path):
    code, out, err = run(["check", str(path)])
    assert code == (1 if case.bad_lines else 0)
    shown = [line[len("problem: "):] for line in out.splitlines() if line.startswith("problem: ")]
    assert positions(shown, path) == list(case.bad_lines)
    assert_reasons(case, shown, path)
    assert_clean(out, err)


def r_tail(case, path, tmp_path):
    code, out, err = run(["tail", "-n", "100", str(path)])
    assert code == 0
    assert len(out.splitlines()) == case.good
    # a line that is not a usable record is named on stderr, by position
    skipped = [line[len("alr: "):] for line in err.splitlines()]
    assert positions(skipped, path) == list(case.bad_lines)
    assert_reasons(case, skipped, path)
    assert_clean(out, err)


def r_report(case, path, tmp_path):
    target = tmp_path / "report.html"
    code, out, err = run(["report", "--html", str(target), str(path)])
    assert code == 0 and target.is_file()
    assert_clean(out, err, target.read_text(encoding="utf-8"))


def r_sink_chain(case, path, tmp_path):
    """The emitters' own read-back of the sink (dedupe, attempt chaining)."""
    sink = JsonlSink(path)
    last = sink.last_records()
    assert case.good <= len(last) <= case.good + len(case.bad_lines)
    sink.lineage()


RECORD_READERS = [r_corpus_load, r_corpus_summary, r_summary_json, r_summary_text,
                  r_turns_json, r_turns_text, r_check_json, r_check_text, r_tail, r_report,
                  r_sink_chain]


@pytest.mark.parametrize("reader", RECORD_READERS, ids=lambda f: f.__name__[2:])
@pytest.mark.parametrize("name", sorted(RECORD_CASES))
def test_record_readers_survive_damaged_files(name, reader, tmp_path):
    case = RECORD_CASES[name]
    reader(case, write(tmp_path, case), tmp_path)


# ------------------------------------------------------ the session journals

def _store(tmp_path: Path) -> SessionStore:
    return SessionStore("test-cli", "sess-1", {"XDG_STATE_HOME": str(tmp_path / "state")})


@pytest.mark.parametrize("journal", ["replies", "turns", "changes"])
@pytest.mark.parametrize("name", sorted(LINE_CASES))
def test_session_journals_survive_damaged_files(name, journal, tmp_path):
    case = (TURN_CASES if journal == "turns" else LINE_CASES)[name]
    store = _store(tmp_path)
    store.dir.mkdir(parents=True)
    (store.dir / f"{journal}.jsonl").write_bytes(case.data)
    docs, damaged = getattr(store, f"{journal}_checked")()
    assert len(docs) == case.good
    assert positions(damaged, store.dir / f"{journal}.jsonl") == list(case.bad_lines)
    assert_reasons(case, damaged, store.dir / f"{journal}.jsonl")
    assert_clean(*damaged)
    assert getattr(store, journal)() == docs


def test_reply_journal_append_survives_a_damaged_file(tmp_path):
    """An append onto a damaged journal keeps the readable replies and numbers on."""
    case = LINE_CASES["invalid_utf8"]
    store = _store(tmp_path)
    store.dir.mkdir(parents=True)
    store.replies_path.write_bytes(case.data)
    before = store.replies()
    with store.locked():
        entry = store.append_reply("/alr-turns", "ok", None)
    assert len(before) == case.good
    assert entry["seq"] == max(d["seq"] for d in before) + 1
    docs, _ = store.replies_checked()
    assert docs[-1]["reply"] == "ok"
    assert len(docs) == case.good + 1


def test_tail_follow_names_a_damaged_line_that_arrives_later(tmp_path, monkeypatch, capsys):
    """Following a file, a damaged line appended later is named by its file line."""
    import random

    rng = random.Random(1)
    path = tmp_path / "records.jsonl"
    path.write_bytes(mc.dumps(mc.good_record(rng, 1)) + b"\n" + mc.dumps(mc.good_record(rng, 2)) + b"\n")
    later = [b'{"torn":' + mc.MARK.encode() + b"\n" + mc.dumps(mc.good_record(rng, 3)) + b"\n"]

    def append(_seconds):
        if later:
            with path.open("ab") as fh:
                fh.write(later.pop())

    monkeypatch.setattr(cli.time, "sleep", append)
    args = cli.build_parser().parse_args(["tail", "-f", "-n", "10", str(path)])
    out = io.StringIO()
    cli.cmd_tail(args, out, max_polls=2)
    err = capsys.readouterr().err
    assert len(out.getvalue().splitlines()) == 3
    assert f"{path}:3: skipped" in err
    assert mc.MARK not in err + out.getvalue()


# ------------------------------------------------------------ the depth limit

DEPTH_ROWS = ("deeply_nested_object", "deeply_nested_array", "unbalanced_open_brackets",
              "nested_to_the_depth_limit", "nested_one_past_the_depth_limit",
              "nested_extension_900_deep", "brackets_inside_strings_do_not_count")


def _verdicts() -> dict[str, list[str | None]]:
    """Per depth row, the reader's verdict on each of its lines."""
    out = {}
    for name in DEPTH_ROWS:
        case = RECORD_CASES[name]
        out[name] = [jsonl.parse_line(slot.raw)[1] for slot in case.slots]
    return out


def test_the_depth_limit_is_the_readers_own():
    """At the limit a line is read; one level past it, and anything deeper, is
    damage named as nested too deeply (never the interpreter's own limit)."""
    verdicts = _verdicts()
    for name, case in ((n, RECORD_CASES[n]) for n in DEPTH_ROWS):
        want = [slot.reason if slot.kind == "bad" else None for slot in case.slots]
        assert verdicts[name] == want, name
    assert jsonl.MAX_DEPTH == 64
    assert not jsonl.too_deep("[" * 64 + "]" * 64)
    assert jsonl.too_deep("[" * 65 + "]" * 65)
    assert not jsonl.too_deep('{"a":"' + "[" * 100 + '\\"' + "{" * 100 + '"}')


def test_the_depth_verdict_does_not_depend_on_the_callers_stack():
    """Called from 300 extra frames, the reader gives the same verdicts."""
    shallow = _verdicts()

    def deeper(n: int):
        return deeper(n - 1) if n else _verdicts()

    assert deeper(300) == shallow


_PROBE = """
import json, sys
from alr_emit import jsonl
data = json.loads(sys.stdin.read())
print(json.dumps([jsonl.parse_line(bytes.fromhex(raw))[1] for raw in data]))
"""

# Sets the stack limit, then becomes the probe (an exec keeps the limit and stdin), so
# the probe's interpreter starts under that limit. The test home guard refuses a
# preexec_fn, which would run in the child after its start was judged.
_LAUNCH = """
import os, resource, sys
resource.setrlimit(resource.RLIMIT_STACK, (int(sys.argv[1]), int(sys.argv[2])))
os.execv(sys.executable, [sys.executable, "-c", sys.argv[3]])
"""


def _stack_limit_refused(platform: str, returncode: int, stderr: str) -> bool:
    """True only for the one failure seen on the macOS CI leg: the launcher's own
    setrlimit(RLIMIT_STACK) refused. Any other failure, or any other platform, is a
    real failure."""
    return (platform == "darwin" and returncode != 0
            and "ValueError: current limit exceeds maximum limit" in stderr)


def test_only_the_observed_macos_refusal_skips_the_stack_test():
    refusal = "Traceback\nValueError: current limit exceeds maximum limit\n"
    assert _stack_limit_refused("darwin", 1, refusal)
    assert not _stack_limit_refused("linux", 1, refusal)
    assert not _stack_limit_refused("darwin", 0, refusal)
    assert not _stack_limit_refused("darwin", 1, "Traceback\nValueError: other\n")


@pytest.mark.skipif(os.name == "nt", reason="Windows has no stack rlimit to set: the resource "
                    "module (setrlimit RLIMIT_STACK) does not exist there, and a thread's "
                    "stack size is fixed when it is made")
@pytest.mark.parametrize("stack", ["small", "unlimited"])
def test_the_depth_verdict_does_not_depend_on_the_stack_size(stack, tmp_path):
    """The same lines under a small and an unlimited stack give the same verdicts
    (an interpreter that sizes its parser by the stack would differ here)."""
    import os
    import resource
    import subprocess
    import sys

    hard = resource.getrlimit(resource.RLIMIT_STACK)[1]
    want = resource.RLIM_INFINITY if stack == "unlimited" else 4 * 1024 * 1024
    if hard != resource.RLIM_INFINITY and (want == resource.RLIM_INFINITY or want > hard):
        pytest.skip("the stack limit cannot be raised here")

    lines = [slot.raw for name in DEPTH_ROWS for slot in RECORD_CASES[name].slots]
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-c", _LAUNCH, str(want), str(hard), _PROBE],
                          input=json.dumps([raw.hex() for raw in lines]), text=True, encoding="utf-8", errors="replace",
                          capture_output=True, env=env, cwd=tmp_path,
                          check=False, timeout=300)
    if _stack_limit_refused(sys.platform, done.returncode, done.stderr):
        pytest.skip("the launcher's setrlimit(RLIMIT_STACK) was refused on this macOS host "
                    "(ValueError 'current limit exceeds maximum limit', EINVAL), so the "
                    "child never started under the stack limit; the cause is not verified")
    assert done.returncode == 0, done.stderr[-2000:]
    expected = [jsonl.parse_line(raw)[1] for raw in lines]
    assert json.loads(done.stdout) == expected


def test_whole_file_readers_hold_the_same_limit(tmp_path, monkeypatch):
    """The kit state, the session state and a file being purged are held to
    the same limit: one level past it is refused, never parsed (a purge keeps
    the line and names it)."""
    from alr_emit import kit, purge

    deep = json.dumps({"schema": "x", "a": json.loads("[" * 64 + "]" * 64)})
    assert jsonl.too_deep(deep) and not jsonl.too_deep(deep.replace("[", "", 1).replace("]", "", 1))

    home = tmp_path / "home"
    state = kit.paths.kit_dir(home) / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(deep, encoding="utf-8")
    with pytest.raises(kit.KitError):
        kit.load_state(home)

    store = _store(tmp_path)
    store.dir.mkdir(parents=True)
    store.state_path.write_text(deep, encoding="utf-8")
    with pytest.raises(ValueError, match=jsonl.TOO_DEEP):
        store.load("personal")

    records = tmp_path / "records.jsonl"
    records.write_text(deep + "\n", encoding="utf-8")
    planned = purge.plan(records, ("test-cli",))
    assert planned.unreadable == [(1, jsonl.TOO_DEEP)] and planned.records == 0
    assert planned.keep == 1


# ------------------------------------------------------- text that is not Unicode

def _strict_run(argv: list[str]) -> tuple[int, str, str]:
    """``run``, writing through strict UTF-8 streams as a terminal would."""
    out_raw, err_raw = io.BytesIO(), io.BytesIO()
    out = io.TextIOWrapper(out_raw, encoding="utf-8", errors="strict", write_through=True)
    err = io.TextIOWrapper(err_raw, encoding="utf-8", errors="strict", write_through=True)
    with contextlib.redirect_stderr(err):
        code = cli.main(argv, out)
    return code, out_raw.getvalue().decode(), err_raw.getvalue().decode()


def test_a_lone_surrogate_in_a_shown_field_is_damage_not_a_crash(tmp_path):
    """A record whose agent id holds a lone surrogate is named as damage; the
    commands that print or write that field go on with the other records."""
    import random

    rng = random.Random(3)
    bad = mc.dumps({**mc.good_record(rng, 2), "agent_id": "a"}).replace(
        b'"agent_id":"a"', b'"agent_id":"a\\ud800"')
    path = tmp_path / "records.jsonl"
    path.write_bytes(mc.dumps(mc.good_record(rng, 1)) + b"\n" + bad + b"\n"
                     + mc.dumps(mc.good_record(rng, 3)) + b"\n")
    for argv in (["turns", "last", str(path)], ["summary", "--by", "agent", str(path)]):
        code, out, err = _strict_run(argv)
        assert code == 0, (argv, err)
        assert "1 lines or records could not be used" in out
    code, out, err = _strict_run(["check", str(path)])
    assert f"problem: {path}:2: {jsonl.NOT_UNICODE}" in out.splitlines()
    target = tmp_path / "report.html"
    code, out, err = _strict_run(["report", "--html", str(target), str(path)])
    assert code == 0 and target.read_text(encoding="utf-8")


def test_a_lone_surrogate_in_a_state_file_is_refused_at_load(tmp_path, capsys):
    """The session state and the kit state refuse a lone surrogate when they
    are read, naming the file; a later command or turn start reports it
    instead of failing when it saves."""
    from alr_emit import commands, kit

    ctx = commands.Context("test-cli", "sess-1", env={"XDG_STATE_HOME": str(tmp_path / "state")},
                           cwd=tmp_path)
    store = ctx.store()
    store.dir.mkdir(parents=True)
    state = {**store.fresh("personal"), "x_note": "a\ud800"}
    store.state_path.write_text(json.dumps(state), encoding="utf-8")
    assert "\\ud800" in store.state_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match=jsonl.NOT_UNICODE) as raised:
        store.load("personal")
    assert str(store.state_path) in str(raised.value)

    result = commands.run("/alr-tag add project:y", ctx)
    assert result is not None and result.refused, result
    assert str(store.state_path) in result.text and jsonl.NOT_UNICODE in result.text
    capsys.readouterr()
    assert commands.turn_start(ctx, 1, "p-1") is None
    err = capsys.readouterr().err
    # the note names the class and the end of the file, never the message
    assert "turn not journalled (StateFileError in ..." in err and err.endswith(os.sep + "state.json)\n")
    assert jsonl.NOT_UNICODE not in err
    assert "\\ud800" in store.state_path.read_text(encoding="utf-8")   # left as it was

    home = tmp_path / "home"
    kit_state = kit.paths.kit_dir(home) / "state.json"
    kit_state.parent.mkdir(parents=True)
    kit_state.write_text(json.dumps({"written": ["a\udc00"]}), encoding="utf-8")
    with pytest.raises(kit.KitError, match="not valid Unicode") as raised:
        kit.load_state(home)
    assert str(kit_state) in str(raised.value)


# ------------------------------------------------------ values echoed in messages

_FORGED = "zz\nproblem: /forged:1: X\x1b[2J\x00 tail"


def test_an_unknown_schema_name_is_echoed_escaped(tmp_path):
    """A schema name holding a newline, an escape sequence and a NUL is
    counted under its escaped form: no forged line, no raw control byte."""
    import random

    rng = random.Random(4)
    path = tmp_path / "records.jsonl"
    path.write_bytes(mc.dumps(mc.good_record(rng, 1)) + b"\n"
                     + mc.dumps({"alr_schema": _FORGED}) + b"\n"
                     + mc.dumps(mc.good_record(rng, 2)) + b"\n")
    for argv in (["check", str(path)], ["summary", str(path)], ["turns", "last", str(path)]):
        _, out, err = run(argv)
        text = out + err
        assert not any(line.startswith("problem: /forged") for line in text.splitlines()), argv
        assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f]", text), argv
        assert "zz\\x0aproblem: /forged:1: X\\x1b[2J\\x" in text, argv
        assert jsonl.ESCAPED_MARK in text, argv
    _, out, _ = run(["check", "--json", str(path)])
    (name,) = json.loads(out)["other_schemas"]
    assert name.endswith(jsonl.ESCAPED_MARK) and name.isprintable()


@pytest.mark.parametrize(("value", "shown"), [
    ("alr/9.9", "alr/9.9"),
    ("a\\b", "a\\\\b" + jsonl.ESCAPED_MARK),
    ("a\u2028b\u202ec", "a\\u2028b\\u202ec" + jsonl.ESCAPED_MARK),
    ("x" * 41, "x" * 40 + "..." + jsonl.ESCAPED_MARK),
    ("\x00" * 20, "\\x00" * 10 + "..." + jsonl.ESCAPED_MARK),
])
def test_the_escaped_form(value, shown):
    assert jsonl.escaped(value) == shown


def _no_forged_line(text: str, where) -> None:
    assert not any(line.startswith("problem: /forged") for line in text.splitlines()), where
    assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f]", text), where


def test_a_valid_record_id_is_echoed_escaped_on_every_check_line(tmp_path, monkeypatch):
    """A valid record whose alr_id holds a newline, an escape sequence and a
    NUL, and that draws a note, a required_tags warning and a reserved-tag
    warning, forges no line in ``alr check``; nor do a repeated such id, or
    such ids named by a refusal of ``alr turns`` or ``alr grade``."""
    import random

    cfg = tmp_path / "xdg" / "openalr"
    cfg.mkdir(parents=True)
    (cfg / "config.toml").write_text('required_tags = ["task:"]\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    rng = random.Random(6)
    flagged = {**mc.good_record(rng, 1), "alr_id": _FORGED, "cost_share_usd": 0.5,
               "tags": ["project:P", "project:Q"]}
    twice = {**mc.good_record(rng, 2), "alr_id": _FORGED + " again"}
    by_session = [{**mc.good_record(rng, n), "session_id": _FORGED + str(n),
                   "request_id": _FORGED + str(n)} for n in (3, 4)]
    path = tmp_path / "records.jsonl"
    path.write_bytes(b"".join(mc.dumps(doc) + b"\n"
                              for doc in (flagged, twice, {**twice, "x_second_copy": True},
                                          *by_session)))

    code, out, err = run(["check", str(path)])
    _no_forged_line(out + err, "check")
    lines = out.splitlines()
    shown = jsonl.escaped_id(_FORGED)
    assert f"note: record {shown}: " in out, out
    assert any(line.startswith("warning: ") and "(required_tags): " in line
               and shown in line for line in lines), out
    assert f"warning: record {shown} holds two values" in out, out
    assert f"problem: alr_id {jsonl.escaped_id(_FORGED + ' again')}: repeated 2 times" in out, out
    assert json.loads(run(["check", "--json", str(path)])[1])["notes"][0]["alr_id"] == _FORGED

    code, out, err = run(["turns", "zz", str(path)])
    assert code != 0 and "matches 2 sessions" in err, err
    _no_forged_line(out + err, "turns")
    code, out, err = run(["grade", "zz", "3", "--file", str(path)])
    assert code != 0 and " requests: " in err, err
    _no_forged_line(out + err, "grade")


_SDK_REQUEST = "00000000-0000-0000-0000-000000000007:t0012"


@pytest.mark.parametrize(("value", "shown"), [
    (_SDK_REQUEST, _SDK_REQUEST),
    ("x" * 41, "x" * 41),
    ("x" * jsonl.ID_MAX, "x" * jsonl.ID_MAX),
    ("a\\b c~", "a\\b c~"),
    ("x" * (jsonl.ID_MAX + 1), "x" * 40 + "..." + jsonl.ESCAPED_MARK),
    ("caf\u00e9", "caf\\xe9" + jsonl.ESCAPED_MARK),
    ("a\u202eb", "a\\u202eb" + jsonl.ESCAPED_MARK),
    ("a\\b\nc", "a\\\\b\\x0ac" + jsonl.ESCAPED_MARK),
    ("\x00" * 20, "\\x00" * 10 + "..." + jsonl.ESCAPED_MARK),
])
def test_the_id_form(value, shown):
    """An id of plain printable ASCII up to the tag length is shown whole and
    unmarked; any other id is escaped, cut and marked."""
    assert jsonl.escaped_id(value) == shown


def test_an_adapter_request_id_is_shown_whole_in_check_text(tmp_path):
    """Tag events for two turns of one session stay told apart in the text,
    and the id is not marked as escaped."""
    import random

    from alr_emit.amendments import build_tag

    rng = random.Random(5)
    other = _SDK_REQUEST[:-4] + "0013"
    path = tmp_path / "records.jsonl"
    path.write_bytes(b"".join(
        mc.dumps(doc) + b"\n" for doc in (
            mc.good_record(rng, 1),
            build_tag(request_id=_SDK_REQUEST, tag="project:p", tagged_by="me"),
            build_tag(request_id=other, tag="project:p", tagged_by="me"))))
    _, out, _ = run(["check", str(path)])
    lines = [line for line in out.splitlines() if line.startswith("unmatched tag event")]
    assert len(lines) == 2, out
    assert any(line.endswith(f"on request {_SDK_REQUEST}") for line in lines), out
    assert any(line.endswith(f"on request {other}") for line in lines), out
    assert jsonl.ESCAPED_MARK not in out


# ------------------------------------------- record fields shown by the views

# Line and paragraph separators, the bidi marks, a bidi override, zero-width
# characters, the BOM and the soft hyphen: each is a valid character in a
# record's string field, and none may reach the terminal raw.
_HIDDEN_CHARS = ("\u2028", "\u2029", "\u200e", "\u200f", "\u061c", "\u200b", "\ufeff",
                 "\u00ad", "\u202e")
_HIDDEN_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}


def _real_alr(argv: list[str], tmp_path: Path) -> tuple[int, str]:
    """``argv`` through the installed ``alr`` console script, stores in ``tmp_path``."""
    import os
    import shutil
    import subprocess
    import sys
    import sysconfig

    # where pip puts this Python's console scripts: bin/ beside it in a venv or on POSIX,
    # Scripts\ on Windows (beside the interpreter only in a venv)
    places = os.pathsep.join(dict.fromkeys([sysconfig.get_path("scripts"),
                                            str(Path(sys.executable).parent)]))
    exe = shutil.which("alr", path=places)
    assert exe, f"the alr console script is not installed for this Python ({places})"
    env = {**os.environ, "HOME": str(tmp_path / "home"),
           "ALR_EMIT_HOME": str(tmp_path / "emit-home"),
           "ALR_EMIT_SINK": str(tmp_path / "sink.jsonl"),
           "ALR_EMIT_PRICES_DIR": str(tmp_path / "prices"),
           "XDG_CONFIG_HOME": str(tmp_path / "xdg"), "XDG_STATE_HOME": str(tmp_path / "state"),
           "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "TZ": "UTC"}
    done = subprocess.run([exe, *argv], env=env, cwd=tmp_path, capture_output=True,
                          timeout=120, check=False)
    text = (done.stdout + done.stderr).decode("utf-8")
    if os.name == "nt":
        # a Windows text-mode stream ends each line CRLF: only a CR directly before LF
        # is that ending; any other CR stays, so a CR inside a field still fails below
        text = text.replace("\r\n", "\n")
    return done.returncode, text


def _shown_clean(text: str, where) -> None:
    """No line of ``text`` under ``str.splitlines()`` starts a forged problem,
    and no control, format or line-separator character is in it."""
    import unicodedata

    lines = text.splitlines()
    assert not any(line.startswith("problem:") for line in lines), (where, text)
    hidden = sorted({f"U+{ord(ch):04X}" for ch in text
                     if ch != "\n" and unicodedata.category(ch) in _HIDDEN_CATEGORIES})
    assert not hidden, (where, hidden)


def test_record_fields_are_shown_without_hidden_characters(tmp_path):
    """Valid records whose model, harness, agent id and session id hold a line
    separator, a bidi mark or override, or a zero-width character print
    through the real ``alr summary``, ``alr turns`` and ``alr tail`` with
    that character neutralised: no forged line, nothing hidden."""
    import random

    from alr_emit.validate import validate_record

    rng = random.Random(7)
    docs = []
    for n, ch in enumerate(_HIDDEN_CHARS, start=1):
        forged = f"{ch}problem: /forged:{n}: x"
        doc = {**mc.good_record(rng, n), "model": f"model-{n}{forged}",
               "harness": f"harness-{n}{forged}", "agent_id": f"agent-{n}{forged}",
               "session_id": f"s{n}-{forged}"}
        ok, reason = validate_record(doc)
        assert ok, (n, reason)
        docs.append(doc)
    path = tmp_path / "records.jsonl"
    path.write_bytes(b"".join(mc.dumps(doc) + b"\n" for doc in docs))

    runs = [["summary", "--by", by, str(path)] for by in ("model", "harness", "agent")]
    runs += [["turns", f"s{n}-", str(path)] for n in range(1, len(_HIDDEN_CHARS) + 1)]
    runs += [["tail", "-n", "50", "--tz", "utc", str(path)]]
    for argv in runs:
        code, text = _real_alr(argv, tmp_path)
        assert code == 0, (argv, text)
        _shown_clean(text, argv)
        shown = "1?problem: /forged:1: x"         # the field reached the screen, neutralised
        if argv[0] == "turns":
            shown = f"{argv[1]}?problem: /forged:"
        assert shown in text, (argv, text)


@pytest.mark.smoke
def test_price_book_fields_are_shown_on_one_line(tmp_path):
    """A price book whose published date ends in a newline is refused (the
    date-time ends at the offset), with no forged line; the same book without
    the newline is shown by ``alr prices show`` on one line."""
    from importlib import resources

    from alr_emit.viewer.pricebook import BUNDLED, PriceBookError

    data = json.loads(resources.files("alr_emit.viewer").joinpath(BUNDLED)
                      .read_text(encoding="utf-8"))
    published = data["published_at"]
    data["published_at"] = published + "\n"
    book = tmp_path / "book.json"
    book.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PriceBookError, match="published_at must be an RFC 3339"):
        load_price_book(str(book))
    code, text = _real_alr(["prices", "show", "--price-book", str(book)], tmp_path)
    assert code != 0 and "published_at must be an RFC 3339" in text, text
    _shown_clean(text, "prices show (refused)")

    data["published_at"] = published
    book.write_text(json.dumps(data), encoding="utf-8")
    code, text = _real_alr(["prices", "show", "--price-book", str(book)], tmp_path)
    assert code == 0, text
    (line,) = [line for line in text.splitlines() if line.startswith("in use: ")]
    assert f"published {published}, " in line and " models (" in line, text
    _shown_clean(text, "prices show")
