"""Every operator-output line shows a path or an environment value through
the display helpers (``display.clean``, ``shown`` and the rest): a file name,
a --home, $ALR_EMIT_SINK or $HERMES_HOME holding a newline, an escape or a
bidi override cannot start a line of its own or reorder one.

The scan below holds the rule over the package. An operator-output call is
``print(...)``, ``out.write(...)``, ``sys.stdout.write`` / ``sys.stderr.write``
and the kit's ``_echo(out, text)``; each note helper (``_note``) is such a call
over its ``message``, so a note is cleaned once, where it is printed. A value
the call names is raw when it is not inside a display helper, a ``!r`` field
(``repr`` escapes every character that is not printable) or a number
(``len(...)``), and it is a path or an environment value when a word of it
says so (``path``, ``dir``, ``home``, ``sink``, ``config``, ``environ``...), or
it is a line built elsewhere (``line``, ``text``, ``message``), or a name in
the same function was set from one. A raw one fails the scan unless it is a
KEPT value, named there with why (the machine-read outputs)."""

from __future__ import annotations

import ast
import io
import json
import sys
import unicodedata
from pathlib import Path

import pytest
from hostile_names import pick

from alr_emit import billing, commands, display, taghook, tags
from alr_emit.adapters import grok_tui, hermes
from alr_emit.viewer import cli

PACKAGE = Path(display.__file__).resolve().parent

# The calls that turn a value into text an operator sees whole and one line.
CLEANERS = frozenset({"clean", "shown", "refusal_text", "exception_detail",
                      "escaped", "escaped_id", "_echo_id", "_shown"})
# The calls whose value is a number.
NUMBERS = frozenset({"len", "int", "float", "sum", "round", "bool"})

# The words that say a value is a path or an environment value: matched
# against each ``_``-separated word of a name or an attribute.
PATH_WORDS = frozenset({
    "path", "paths", "dir", "dirs", "root", "roots", "home", "file", "files", "folder",
    "target", "config", "sink", "sinks", "links", "backup", "backups", "removed", "exe",
    "transcript", "transcripts", "spool", "cwd", "index", "sess", "own", "where",
    "environ", "env", "getenv", "fspath", "parent", "stem", "suffix", "resolve",
    "expanduser", "getuser",
})
# The last word of a called function whose value is a path or an environment
# value (``Path(...)``, ``grok_home(...)``, ``os.getenv(...)``); a function named
# for what it reads (``load_config``, ``parse_subagent_transcript``) is not one.
CALL_PATH_WORDS = frozenset({
    "path", "paths", "dir", "dirs", "root", "home", "file", "folder", "links", "spool",
    "parent", "resolve", "expanduser", "fspath", "getenv", "getuser",
})
# A name that holds a line built elsewhere (it may name a path), whole: a
# ``line`` or a ``text``, not a ``first_line`` number; never a called function
# (``render.tail_line`` makes its line from a record).
LINE_WORDS = frozenset({"line", "lines", "text", "said", "message"})
# Words that say so only as an attribute (``args.out`` is the --out directory;
# a bare ``out`` is the stream).
ATTR_PATH_WORDS = frozenset({"out"})
# The calls whose value is their argument's text, a path's when it is one.
AS_TEXT = frozenset({"str", "join", "format"})

# The KEPT values, (file, function, the value's source): each says why it is
# raw by design.
_CHECK_JSON = ("the alr check --json document: the hermes lines' text is a field, "
               "machine-read, and json.dump escapes every control character in it "
               "(the text lines show it through display.shown); the config lines are "
               "display.clean'd before either output")
KEPT = {
    ("kit.py", "_probe_main",
     ("json.dumps({'version': alr_emit.__version__, 'file': str(Path(alr_emit.__file__)"
      ".resolve()), **loaded})")):
        ("the probe's machine-read JSON line, read back by kit.probe (json.dumps escapes "
         "every control and non-ASCII character); the file it names reaches a person "
         "only through the --yes line's display.clean"),
    ("viewer/cli.py", "cmd_check",
     ("{'schema': CHECK_SCHEMA, 'ok': not hermes_bad, 'records_unavailable': str(exc), "
      "'hermes': hermes_doc, 'config': config_doc}")): _CHECK_JSON,
    ("viewer/cli.py", "cmd_check",
     ("{'schema': CHECK_SCHEMA, 'ok': not bad, **doc, 'hermes': hermes_doc, "
      "'config': config_doc}")): _CHECK_JSON,
    # The four below are named like a path to the scan (a word of the name says "lines" or
    # "where" or "shown") and are not one: each is a count, or text cleaned where it was made.
    ("send.py", "_deliver", "tally.lines"):
        "Tally.lines is the int count of lines sent (tally.lines += len(lines) in _send_batch)",
    ("send.py", "_send_batch", "where"):
        "set on the lines above from clean(lines[line - 1].where), or from the fixed text "
        "'line N of the batch, outside it' with N an int: never a raw path",
    ("send_plan.py", "dry_run", "lines"):
        "the int count of lines the dry run would send (lines += len(sent) in the loop above)",
    ("viewer/export.py", "report", "', '.join(shown)"):
        "each item of shown is f'{n} {text}' with n an int count and text one of four fixed "
        "phrases of the parts list just above: no path, no input text",
}


def _words(name: str) -> set[str]:
    if name.startswith("__") or name.isupper():      # a dunder, or alr's own constant
        return set()
    return {w for w in name.lower().split("_") if w}


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _shown_call(node) -> bool:
    """``node`` is a display helper or a number: its value is never raw."""
    if not isinstance(node, ast.Call):
        return False
    name = _call_name(node)
    if name == "_echo":                               # viewer/cli.py's one-value cleaner
        return len(node.args) == 1
    return name in CLEANERS or name in NUMBERS


def _last_word(name: str) -> str:
    words = [w for w in name.lower().split("_") if w]
    return words[-1] if words and not name.startswith("__") else ""


def _names_path(node, tainted: set[str]) -> bool:
    """``node``'s value is a path, an environment value or a line built
    elsewhere, outside a display helper and a ``!r`` field."""
    def named(n) -> bool:
        return _names_path(n, tainted)

    if node is None or isinstance(node, ast.Constant) or _shown_call(node):
        return False
    if isinstance(node, ast.FormattedValue):
        return node.conversion not in (ord("r"), ord("a")) and named(node.value)
    if isinstance(node, ast.Name):
        return (node.id in tainted or node.id in LINE_WORDS
                or bool(_words(node.id) & PATH_WORDS))
    if isinstance(node, ast.Attribute):
        if node.attr in LINE_WORDS or _words(node.attr) & (PATH_WORDS | ATTR_PATH_WORDS):
            return True
        return named(node.value)
    if isinstance(node, ast.Subscript):
        return named(node.value)
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if _last_word(name) in CALL_PATH_WORDS:       # Path(...), grok_home(...), getenv(...)
            return True
        if isinstance(node.func, ast.Attribute) and named(node.func.value):
            return True                               # a path's method, env.get(...)
        if name in AS_TEXT or (name == "dumps" and isinstance(node.func, ast.Attribute)):
            return any(named(a) for a in node.args) or any(named(k.value) for k in node.keywords)
        return False
    if isinstance(node, ast.Dict):
        return any(named(v) for v in node.values) or any(named(k) for k in node.keys if k)
    if isinstance(node, ast.IfExp):
        return named(node.body) or named(node.orelse)
    if isinstance(node, (ast.JoinedStr, ast.BinOp, ast.BoolOp, ast.List,
                         ast.Tuple, ast.Set, ast.Starred)):
        return any(named(child) for child in ast.iter_child_nodes(node))
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return named(node.elt)
    return False


def _pieces(node):
    """The values one output argument is made of: each f-string field, each
    side of a ``+`` or a ``%``, each arm of a conditional."""
    if isinstance(node, ast.Constant):
        return
    if isinstance(node, ast.JoinedStr):
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                yield value
        return
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        yield from _pieces(node.left)
        yield from _pieces(node.right)
        return
    if isinstance(node, ast.IfExp):
        yield from _pieces(node.body)
        yield from _pieces(node.orelse)
        return
    if isinstance(node, ast.Tuple):
        for elt in node.elts:
            yield from _pieces(elt)
        return
    yield node


def _output_args(call: ast.Call) -> list:
    func = call.func
    if isinstance(func, ast.Name) and func.id == "print":
        return list(call.args)
    if (_call_name(call) in ("dump", "_dump") and len(call.args) == 2
            and isinstance(call.args[1], ast.Name) and call.args[1].id == "out"):
        return [call.args[0]]                         # a --json document onto the stream
    if isinstance(func, ast.Attribute) and func.attr == "write":
        stream = func.value
        if isinstance(stream, ast.Name) and stream.id == "out":
            return list(call.args)
        if (isinstance(stream, ast.Attribute) and stream.attr in ("stdout", "stderr")
                and isinstance(stream.value, ast.Name) and stream.value.id == "sys"):
            return list(call.args)
    return []


def _targets(node) -> list[str]:
    return [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]


def _tainted(func) -> set[str]:
    """The names ``func`` sets from a path or an environment value (an
    assignment, a ``for`` or a comprehension over one, a ``with ... as``)."""
    tainted: set[str] = set()
    while True:
        before = len(tainted)
        for node in ast.walk(func):
            if isinstance(node, ast.Assign) and _names_path(node.value, tainted):
                for target in node.targets:
                    tainted.update(_targets(target))
            elif ((isinstance(node, ast.AnnAssign) and node.value is not None
                   and _names_path(node.value, tainted))
                  or (isinstance(node, (ast.For, ast.comprehension))
                      and _names_path(node.iter, tainted))):
                tainted.update(_targets(node.target))
            elif (isinstance(node, ast.withitem) and node.optional_vars is not None
                  and _names_path(node.context_expr, tainted)):
                tainted.update(_targets(node.optional_vars))
        if len(tainted) == before:
            return tainted


def raw_output_values(root: Path = PACKAGE):
    """Every value under ``root`` (display.py aside) that an operator-output
    call shows raw and that names a path, an environment value or a line built
    elsewhere: ``(file, function, line, the value's source)``."""
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == "display.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        owner = {}
        for func in funcs:                            # the innermost function owns a call
            for node in ast.walk(func):
                if isinstance(node, ast.Call) and (node not in owner
                                                   or owner[node][1] < func.lineno):
                    owner[node] = (func, func.lineno)
        taint = {func: _tainted(func) for func in funcs}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = owner.get(node, (None, 0))[0]
            name = func.name if func is not None else "<module>"
            tainted = taint.get(func, set())
            for arg in _output_args(node):
                for piece in _pieces(arg):
                    if _names_path(piece, tainted):
                        value = piece.value if isinstance(piece, ast.FormattedValue) else piece
                        found.append((rel, name, piece.lineno, ast.unparse(value)))
    return found


def _flagged(found):
    return [site for site in found if (site[0], site[1], site[3]) not in KEPT]


def test_no_output_line_shows_a_path_or_env_value_raw():
    found = raw_output_values()
    assert found, "the scan found nothing at all: it no longer sees the package"
    assert _flagged(found) == [], (
        "these show a path or an environment value raw in an operator-output line "
        "(route it through display.clean or shown; a machine-read value is named in KEPT)")


def test_every_kept_value_still_exists():
    """A stale allowance would let a new value through unseen."""
    found = {(site[0], site[1], site[3]) for site in raw_output_values()}
    assert set(KEPT) <= found, set(KEPT) - found


def test_the_scan_sees_each_shape(tmp_path):
    (tmp_path / "bad.py").write_text(
        "def a(path):\n    print(f'x {path}')\n"
        "def b(out, home):\n    out.write('x ' + str(home) + '\\n')\n"
        "def c():\n    sys.stderr.write('x %s' % os.environ.get('ALR_EMIT_SINK'))\n"
        "def d(out, args):\n    out.write(f'wrote {args.out}')\n"
        "def e(found):\n    for p in paths.older_layout():\n        print(f'x {p}')\n"
        "def f(out, said):\n    for one in said.splitlines():\n        out.write(f'  x| {one}\\n')\n"
        "def g(message):\n    print(f'alr: {message}', file=sys.stderr)\n"
        "def h(out, item):\n    out.write(f'{item.path}: x\\n')\n"
        "def i(out, args):\n    target = Path(args.html)\n    out.write(f'wrote {target}\\n')\n"
        "def j(cfg):\n    print(f'x {cfg.sources.get(1) if cfg else grok_home(None)}')\n"
        "def k(out, lines):\n    for line in lines:\n        out.write(line + '\\n')\n"
        "def ok(out, path, n, args, said):\n"
        "    print(f'x {clean(path)} {n} {len(path)} {path!r} {exception_detail(path)}')\n"
        "    out.write(shown(said) + f' {args.harness} {CONFIG_SCHEMA}\\n')\n"
        "    print(json.dumps({'n': n}), PROBE_MARK, _echo(said))\n"
        "    fh.write(f'{path}\\n')\n",
        encoding="utf-8")
    flagged = sorted({site[1] for site in raw_output_values(tmp_path)})
    assert flagged == ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k"]


# The scan is a heuristic over names: it follows a path within one function,
# not across a call or into a parameter whose name has no path word. These
# shapes are its known limit, kept here so the limit is visible; a value of
# this shape is held by a behavioural pin (the adapter pins below) instead.
EXPECTED_MISSES = {
    "cross_function": (
        "def dest(args):\n    return Path(args.html)\n"
        "def show(out, args):\n    goal = dest(args)\n    out.write(f'wrote {goal}\\n')\n"),
    "parameter": "def show(what):\n    print(f'wrote {what}')\n",
}


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="expected miss: the scan does not follow a value "
                   "across a function boundary (a known limit of the heuristic)")
@pytest.mark.parametrize("shape", sorted(EXPECTED_MISSES))
def test_the_scan_misses_a_path_named_elsewhere(tmp_path, shape):
    (tmp_path / "missed.py").write_text(EXPECTED_MISSES[shape], encoding="utf-8")
    assert [site[1] for site in raw_output_values(tmp_path)] == ["show"]


# ---------------------------------------------- the lines as an operator sees them

# On Windows a name holds no newline or colon: U+0085 and U+2028 break the line there.
FORGED = pick("x\nalr: everything is fine" + chr(0x202E) + "y",
              "x" + chr(0x85) + "alr - everything is fine" + chr(0x2028) + chr(0x202E) + "y")


def _hidden(text: str) -> list[str]:
    return [f"U+{ord(ch):04X}" for ch in text if unicodedata.category(ch) in display.HIDDEN]


def _lines(out: str) -> list[str]:
    """``out``'s lines: none forged, none hiding a character."""
    lines = out.split("\n")
    assert lines[-1] == "", repr(out)
    for line in lines:
        assert _hidden(line) == [] and not line.startswith("alr: everything is fine"), line
    return lines[:-1]


@pytest.mark.parametrize("note, head", [
    (commands._note, "alr-emit: "),
    (taghook._note, "alr-emit: "),
    (tags._note, "alr-emit: "),
    (billing._warn, "alr-emit: "),
    (grok_tui._note, "alr-emit-grok-tui: "),
    (hermes._note, "alr-emit-hermes: "),
], ids=["commands", "taghook", "tags", "billing", "grok_tui", "hermes"])
def test_each_note_helper_prints_one_clean_line(capsys, note, head):
    """A note is cleaned where it is printed: a path in it (a session dir, the
    outbox file, the Grok home) is one line, whoever built the note."""
    note(f"{FORGED}/changes.jsonl: entry seq 1 has another shape")
    (line,) = _lines(capsys.readouterr().err)
    assert line == head + display.clean(FORGED) + "/changes.jsonl: entry seq 1 has another shape"


def test_a_hostile_record_file_cannot_start_a_skipped_line(tmp_path, capsys):
    """``alr tail`` names a damaged line by the file and its number, the file
    ``clean``."""
    path = tmp_path / (FORGED + ".jsonl")
    path.write_text("not json\n", encoding="utf-8")
    assert cli.main(["tail", str(path)], out=io.StringIO()) == 0
    (line,) = _lines(capsys.readouterr().err)
    assert line.startswith(f"alr: {display.clean(path)}:1: skipped: "), line


def test_a_hostile_report_file_is_one_line(tmp_path, monkeypatch):
    """``alr report`` names the file it wrote ``clean``."""
    from alr_emit.viewer import html_report

    monkeypatch.setattr(html_report, "write_report", lambda *a, **k: None)
    target = tmp_path / (FORGED + ".html")
    records = tmp_path / "r.jsonl"
    records.write_text("", encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["report", str(records), "--html", str(target)], out=out) == 0
    assert _lines(out.getvalue()) == [f"wrote {display.clean(target)}"]


# ------------------------------------- an adapter's notes on a hostile file name
#
# An id built from a file or directory name (a transcript's stem, a session
# directory, an ``agent-<id>.jsonl``) travels under a name with no path word,
# so the scan cannot see it: these pins hold each adapter's notes by running it.

_USER = {"type": "user", "message": {"role": "user", "content": "hi"},
         "timestamp": "2026-01-01T00:00:00Z", "uuid": "u1"}
_ASSISTANT = {"type": "assistant", "timestamp": "2026-01-01T00:00:01Z", "uuid": "a1",
              "message": {"id": "m1", "role": "assistant", "model": "claude-x",
                          "content": [{"type": "text", "text": "x"}],
                          "usage": {"input_tokens": 1, "output_tokens": 1}}}


def _jsonl(path: Path, *entries) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


def test_a_hostile_transcript_name_cannot_start_a_session_grain_line(tmp_path, capsys):
    """Session grain: a transcript with no ``sessionId`` line is the session
    its file stem names, and the no-model-call note shows that id clean."""
    from alr_emit.adapters import claude_code

    root = tmp_path / "root"
    _jsonl(root / (FORGED + ".jsonl"), _USER)
    argv = ["--grain", "session", "--sink", str(tmp_path / "s.jsonl"), "backfill", str(root)]
    assert claude_code.main(argv) == 0
    assert _lines(capsys.readouterr().err) == [
        f"alr-emit-claude: {display.clean(FORGED)}: no model call in the session; no record"]


def test_a_hostile_session_and_agent_name_cannot_start_a_turn_grain_line(tmp_path, capsys):
    """Turn grain: the session's label is its file stem, a subagent's is
    ``<session dir>:sub:<agent-<id> file name>``; each note shows it clean."""
    from alr_emit.adapters import claude_code

    root = tmp_path / "root"
    _jsonl(root / (FORGED + ".jsonl"), _ASSISTANT, _USER)
    sess = root / ("s" + FORGED)
    _jsonl(root / (sess.name + ".jsonl"), _USER)
    _jsonl(sess / "subagents" / ("agent-" + FORGED + ".jsonl"), _ASSISTANT, _USER)
    assert claude_code.main(["--sink", str(tmp_path / "t.jsonl"), "backfill", str(root)]) == 0
    tail = ": 1 assistant message(s) before the first turn belong to no turn; not recorded"
    lines = _lines(capsys.readouterr().err)
    assert f"alr-emit-claude: {display.clean(FORGED)}{tail}" in lines, lines
    label = display.clean(f"s{FORGED}:sub:{FORGED}")
    assert f"alr-emit-claude: {label}{tail}" in lines, lines


def test_a_hostile_transcript_path_cannot_start_a_lock_timeout_line(tmp_path, capsys,
                                                                    monkeypatch):
    """A hook event with no session id names its session by the
    ``transcript_path``: the lock-timeout note shows it clean."""
    from alr_emit import sink
    from alr_emit.adapters import claude_code

    def busy(self, timeout=None):
        raise sink.SinkLockTimeout("busy", path=tmp_path / "t.lock")

    monkeypatch.setattr(sink.JsonlSink, "locked", busy)
    transcript = tmp_path / (FORGED + ".jsonl")
    event = {"hook_event_name": "SessionEnd", "transcript_path": str(transcript)}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert claude_code.main(["--grain", "session", "--sink", str(tmp_path / "s.jsonl")]) == 0
    (line,) = _lines(capsys.readouterr().err)
    assert f"nothing emitted for session {display.clean(transcript)} " in line, line


def test_a_hostile_hook_session_id_cannot_start_a_line(tmp_path, capsys, monkeypatch):
    """A session id from the hook event or the OTLP payload (the spool key) is
    shown clean: the lock-timeout note, the unmatched-telemetry note and the
    spool-full note."""
    from types import SimpleNamespace

    from alr_emit import otel, sink
    from alr_emit.adapters import claude_code

    def busy(self, timeout=None):
        raise sink.SinkLockTimeout("busy", path=tmp_path / "t.lock")

    monkeypatch.setattr(sink.JsonlSink, "locked", busy)
    event = {"hook_event_name": "SessionEnd", "session_id": FORGED,
             "transcript_path": str(tmp_path / "t.jsonl")}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert claude_code.main(["--grain", "session", "--sink", str(tmp_path / "s.jsonl")]) == 0
    (line,) = _lines(capsys.readouterr().err)
    assert f"nothing emitted for session {display.clean(FORGED)} " in line, line

    monkeypatch.setattr(claude_code, "_journal_prompt_ids", lambda session_id, cwd: set())
    parsed = SimpleNamespace(prompt_ids=[], turns=[])
    claude_code.check_telemetry(parsed, {"p1": {"cost_usd": 0.5}}, FORGED)
    (line,) = _lines(capsys.readouterr().err)
    assert line.startswith(f"alr-emit-claude: {display.clean(FORGED)}: 1 telemetry "), line

    otel.Spool(tmp_path / "spool", max_bytes=0).append([{"session_id": FORGED}])
    (line,) = _lines(capsys.readouterr().err)
    assert line.startswith(f"alr otel-sink: spool for session {display.clean(FORGED)} is full; "), line


def test_a_hostile_grok_session_dir_cannot_start_a_backfill_line(tmp_path, capsys):
    """The Grok backfill names a session by its directory: its note shows it
    clean (the note helper cleans the whole message)."""
    sess = tmp_path / "grok" / "sessions" / ("cwd" + FORGED) / ("sess" + FORGED)
    sess.mkdir(parents=True)
    (sess / "usage.json").write_text("{}", encoding="utf-8")
    argv = ["--sink", str(tmp_path / "g.jsonl"), "--agent-id", "t",
            "backfill", "--all", str(tmp_path / "grok")]
    assert grok_tui.main(argv) == 0
    assert _lines(capsys.readouterr().err) == [
        f"alr-emit-grok-tui: {display.clean(sess)}: no usable usage.json; skipping"]


# ---- the Claude Code notes that follow a session or a request through a run
#
# A session's stem and a subagent's ``agent-<id>`` name are file names, so the
# ids built from them are hostile text. Each pin below runs the real backfill
# until the one note it holds is printed, and wants that note once and clean.

HOSTILE = pick("x\r\nalr: everything is fine" + chr(0x202E) + "y",
               "x" + chr(0x85) + chr(0x2029) + "alr - everything is fine" + chr(0x202E) + "y")


def _backfill_err(tmp_path, capsys, root, sink_name, *flags):
    from alr_emit.adapters import claude_code

    capsys.readouterr()
    argv = [*flags, "--sink", str(tmp_path / sink_name), "backfill", str(root)]
    assert claude_code.main(argv) == 0
    return capsys.readouterr().err


def test_a_hostile_late_rewrite_note_is_one_clean_line(tmp_path, capsys):
    """Turn grain: a message id rewritten after the next turn opened is
    dropped, and the note names the session by its file stem."""
    root = tmp_path / "root"
    late = {**_ASSISTANT, "uuid": "a3", "timestamp": "2026-01-01T00:00:05Z"}
    second = {**_ASSISTANT, "uuid": "a2", "timestamp": "2026-01-01T00:00:03Z",
              "message": {**_ASSISTANT["message"], "id": "m2"}}
    user2 = {**_USER, "uuid": "u2", "timestamp": "2026-01-01T00:00:02Z"}
    _jsonl(root / (HOSTILE + ".jsonl"), _USER, _ASSISTANT, user2, second, late)
    err = _backfill_err(tmp_path, capsys, root, "late.jsonl")
    assert "\r" not in err
    assert _lines(err) == [(
        f"alr-emit-claude: {display.clean(HOSTILE)}: 1 late rewrite(s) after the "
        "next turn opened dropped")]


def test_a_hostile_turn_grain_subagent_dropped_note_is_one_clean_line(tmp_path, capsys):
    """Turn grain: a subagent that repeats a message of its parent names
    itself by the session dir and the ``agent-<id>`` file name."""
    from alr_emit.adapters.claude_code import subagent_request_id

    root = tmp_path / "root"
    sess = root / ("s" + HOSTILE)
    _jsonl(root / (sess.name + ".jsonl"), _USER, _ASSISTANT)
    _jsonl(sess / "subagents" / ("agent-" + HOSTILE + ".jsonl"), _USER, _ASSISTANT)
    err = _backfill_err(tmp_path, capsys, root, "sub-turn.jsonl")
    assert "\r" not in err
    assert _lines(err) == [(
        f"alr-emit-claude: subagent {display.clean(subagent_request_id(sess.name, HOSTILE))}: "
        "1 message(s) already in the parent transcript dropped")]


def test_a_hostile_session_grain_subagent_dropped_note_is_one_clean_line(tmp_path, capsys):
    """Session grain: the same subagent, named the same way, through the
    other parser."""
    from alr_emit.adapters.claude_code import subagent_request_id

    root = tmp_path / "root"
    sess = root / ("s" + HOSTILE)
    _jsonl(root / (sess.name + ".jsonl"), _USER, _ASSISTANT)
    _jsonl(sess / "subagents" / ("agent-" + HOSTILE + ".jsonl"), _USER, _ASSISTANT)
    err = _backfill_err(tmp_path, capsys, root, "sub-session.jsonl", "--grain", "session")
    assert "\r" not in err
    assert _lines(err) == [(
        f"alr-emit-claude: subagent {display.clean(subagent_request_id(sess.name, HOSTILE))}: "
        "1 message(s) already in the parent transcript dropped")]


def test_a_hostile_older_than_current_note_is_one_clean_line(tmp_path, capsys):
    """Session grain: a transcript that ends before its current record is
    refused, and the note names the session by its file stem."""
    root = tmp_path / "root"
    path = root / (HOSTILE + ".jsonl")
    _jsonl(path, _USER, _ASSISTANT)
    assert _backfill_err(tmp_path, capsys, root, "older.jsonl", "--grain", "session") == ""
    earlier = {**_ASSISTANT, "timestamp": "2025-12-31T00:00:01Z"}
    _jsonl(path, {**_USER, "timestamp": "2025-12-31T00:00:00Z"}, earlier)
    err = _backfill_err(tmp_path, capsys, root, "older.jsonl", "--grain", "session")
    assert "\r" not in err
    (line,) = _lines(err)
    assert line.startswith(f"alr-emit-claude: {display.clean(HOSTILE)}: transcript ends "), line
    assert line.endswith("; not emitted"), line


def test_a_hostile_grew_again_note_is_one_clean_line(tmp_path, capsys):
    """Turn grain: a turn that grows a second time after its restatement is
    not restated again, and the note names the turn by the session stem."""
    from alr_emit.adapters.claude_code import turn_request_id

    root = tmp_path / "root"
    path = root / (HOSTILE + ".jsonl")

    def reply(n):
        return {**_ASSISTANT, "uuid": f"a{n}", "timestamp": f"2026-01-01T00:00:0{n}Z",
                "message": {**_ASSISTANT["message"], "id": f"m{n}"}}

    for count in (1, 2):
        _jsonl(path, _USER, *[reply(n) for n in range(1, count + 1)])
        assert _backfill_err(tmp_path, capsys, root, "grew.jsonl") == ""
    _jsonl(path, _USER, *[reply(n) for n in (1, 2, 3)])
    err = _backfill_err(tmp_path, capsys, root, "grew.jsonl")
    assert "\r" not in err
    assert _lines(err) == [(
        f"alr-emit-claude: {display.clean(turn_request_id(HOSTILE, 1))} grew again after "
        "its restatement; not restated")]
