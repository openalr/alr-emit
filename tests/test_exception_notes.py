"""Every operator note that quotes an exception goes through one helper,
``display.exception_detail``: the exception's class and the file it names,
never its message, cleaned to one line and cut from the front so the file's
own name stays. A hostile file name (a newline, a bidi override, a C1 or a
line separator in it) cannot split a note into two lines or reorder it.

The scan at the end holds the rule over the whole package: a new site that
turns an exception into text fails it, unless it hands alr's own refusal on
whole (shown cleaned by ``display.refusal_text`` or ``commands._refuse``) or is
a KEPT site named there with its reason."""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import subprocess
import unicodedata
from pathlib import Path

import pytest
from hostile_names import pick

from alr_emit import commands, config, display, kit, otel, session, sink, taghook, tags
from alr_emit.adapters import claude_code, grok, grok_tui, hermes
from alr_emit.dashboard import site
from alr_emit.viewer import cli, pricebook, prices_update

MARK = "SEKRETVALUE"
# newline, RIGHT-TO-LEFT OVERRIDE, NEL (a C1 control), LINE SEPARATOR, ESC, ZWSP
HOSTILE_PARTS = ("\n", chr(0x202E), chr(0x85), chr(0x2028), chr(0x1B) + "[2J", chr(0x200B))
HOSTILE_DIR = "dir" + "x".join(HOSTILE_PARTS) + "end"
# the hostile part sits in the end of the path, the part a note keeps
HOSTILE_PATH = "/srv/u/" + "deep/" * 12 + HOSTILE_DIR + "/config.toml"
# a secret-looking token, built here so no scanner reads it as a real one
TOKEN = "tok_" + "9f" * 16
HOSTILE_MESSAGE = MARK + "".join(HOSTILE_PARTS) + " key=" + TOKEN


def _error() -> config.ConfigError:
    return config.ConfigError(f"{HOSTILE_PATH}: {HOSTILE_MESSAGE}", HOSTILE_PATH)


def _hidden(text: str) -> list[str]:
    return [f"U+{ord(ch):04X}" for ch in text if unicodedata.category(ch) in display.HIDDEN]


def _one_line(err: str, needle: str) -> str:
    """The note is exactly one line of ``err``, whole, with nothing hidden in it."""
    assert err.endswith("\n") and err.count("\n") == 1, repr(err)
    line = err[:-1]
    assert needle in line, line
    assert _hidden(line) == [], line
    assert MARK not in line and TOKEN not in line
    return line


def _detail(line: str, before: str, after: str) -> str:
    return line.split(before, 1)[1].rsplit(after, 1)[0]


def test_the_helper_shows_the_class_and_the_tail_of_the_file_only():
    detail = display.exception_detail(_error())
    assert detail.startswith("ConfigError in ...")
    assert detail.endswith("/deep/" + display.clean(HOSTILE_DIR) + "/config.toml")
    assert len(detail) == display.NOTE_DETAIL_MAX_CHARS
    assert _hidden(detail) == [] and MARK not in detail
    assert display.exception_detail(OSError(5, HOSTILE_MESSAGE, HOSTILE_PATH)).startswith("OSError in ...")
    assert display.exception_detail(RuntimeError(HOSTILE_MESSAGE)) == "RuntimeError"
    short = display.exception_detail(config.ConfigError(HOSTILE_MESSAGE, "/a/" + HOSTILE_DIR))
    assert short == "ConfigError in " + display.clean("/a/" + HOSTILE_DIR)  # short enough: no cut


def test_the_helper_keeps_within_any_limit():
    for limit in (1, 3, 4, 10, 18, 19, 20, 64):
        detail = display.exception_detail(_error(), limit)
        assert len(detail) <= limit and _hidden(detail) == [], (limit, detail)


def test_the_viewer_config_note(monkeypatch, capsys):
    def broken(cwd=None):
        raise _error()
    monkeypatch.setattr(cli, "load_config", broken)
    assert cli._required_tags() == []
    line = _one_line(capsys.readouterr().err, "required_tags not checked")
    assert line.startswith("alr: config unreadable (ConfigError in ...")
    assert _detail(line, "config unreadable (", "); required_tags").endswith("/config.toml")


@pytest.mark.parametrize("call", [
    lambda: taghook.tags_now("claude-code", "s-1"),
    lambda: taghook.turn_stamp("claude-code", "s-1", 1),
], ids=["tags_now", "turn_stamp"])
def test_the_tag_hook_notes(monkeypatch, capsys, call):
    def broken(*args, **kwargs):
        raise _error()
    monkeypatch.setattr(taghook, "context", broken)
    call()
    line = _one_line(capsys.readouterr().err, "record left untagged")
    assert line.startswith("alr-emit: tagging failed (ConfigError in ...")
    assert _detail(line, "tagging failed (", "); record").endswith("/config.toml")


def test_the_record_stamp_note(monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise _error()
    monkeypatch.setattr(tags, "resolve_tags", broken)
    assert tags.stamp("claude-code", "s-1", "/") is None
    line = _one_line(capsys.readouterr().err, "record left untagged")
    assert _detail(line, "tagging failed (", "); record").endswith("/config.toml")


def test_the_sink_note(monkeypatch, capsys, tmp_path):
    def broken(*args, **kwargs):
        raise _error()
    monkeypatch.delenv("ALR_EMIT_SINK", raising=False)
    monkeypatch.setattr(config, "load_config", broken)
    sink.resolve_sink_path(cwd=tmp_path)
    err = capsys.readouterr().err
    notes = [line for line in err.splitlines() if "config unreadable" in line]
    assert len(notes) == 1
    line = _one_line(notes[0] + "\n", "; using ")
    assert _detail(line, "config unreadable (", "); using ").endswith("/config.toml")


# ---------------------------------------------- one representative note per module

def _raise(exc):
    def broken(*args, **kwargs):
        raise exc
    return broken


def _tail(line: str, before: str, after: str) -> None:
    assert _detail(line, before, after).endswith("/config.toml"), line


def test_the_claude_code_emit_note(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(claude_code, "_hook_main", _raise(_error()))
    assert claude_code.main(["--sink", str(tmp_path / "r.jsonl")]) == 0
    line = _one_line(capsys.readouterr().err, "; skipping")
    assert line.startswith("alr-emit-claude: emit failed (ConfigError in ...")
    _tail(line, "emit failed (", "); skipping")


def test_the_claude_code_lock_note(capsys):
    claude_code._note_lock_timeout(sink.SinkLockTimeout(HOSTILE_MESSAGE, HOSTILE_PATH), "s-1")
    line = _one_line(capsys.readouterr().err, "nothing emitted for session s-1")
    assert line.startswith("alr-emit-claude: sink lock busy (SinkLockTimeout in ...")
    _tail(line, "sink lock busy (", "); nothing emitted")


def test_the_grok_emit_note(monkeypatch, capsys, tmp_path):
    src = tmp_path / "result.json"
    src.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(grok, "record_from_grok_json", _raise(_error()))
    assert grok.main([str(src), "--sink", str(tmp_path / "r.jsonl")]) == 0
    line = _one_line(capsys.readouterr().err, "; skipping")
    assert line.startswith("alr-emit-grok: emit failed (ConfigError in ...")
    _tail(line, "emit failed (", "); skipping")


def test_the_grok_tui_emit_note(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(grok_tui, "_hook_main", _raise(_error()))
    assert grok_tui.main(["--sink", str(tmp_path / "r.jsonl")]) == 0
    line = _one_line(capsys.readouterr().err, "; skipping")
    assert line.startswith("alr-emit-grok-tui: emit failed (ConfigError in ...")
    _tail(line, "emit failed (", "); skipping")


def test_the_hermes_sink_note(capsys):
    obs = hermes.AlrEmitObserver(agent_id="test-agent", record_sink=_raise(_error()))
    obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 1})
    obs.flush_turn(turn_id="t1")
    notes = [line for line in capsys.readouterr().err.splitlines() if "sink failed" in line]
    assert len(notes) == 1
    line = _one_line(notes[0] + "\n", "record dropped")
    assert line.startswith("alr-emit-hermes: sink failed for request ")
    _tail(line, "(", "); record dropped")


def test_the_turn_journal_note(monkeypatch, capsys, tmp_path):
    ctx = commands.Context("test-cli", "sess-1", env={"XDG_STATE_HOME": str(tmp_path / "state")},
                           cwd=str(tmp_path))
    hostile = session.StateFileError(HOSTILE_PATH, f"{HOSTILE_PATH}: {HOSTILE_MESSAGE}")
    monkeypatch.setattr(commands, "_open", _raise(hostile))
    assert commands.turn_start(ctx, 1, "p-1") is None
    line = _one_line(capsys.readouterr().err, "turn not journalled")
    assert line.startswith("alr-emit: turn not journalled (StateFileError in ...")
    assert line.endswith("/config.toml)")


def test_the_kit_hermes_run_note(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", _raise(OSError(5, HOSTILE_MESSAGE, HOSTILE_PATH)))
    code, said = kit._run_hermes(tmp_path / "hermes", ["gateway", "status"], tmp_path, {})
    assert code is None
    line = _one_line(said + "\n", "OSError in ...")
    assert line.endswith("/config.toml")


def test_the_kit_probe_line(monkeypatch, tmp_path, capsys):
    """The ``alr check`` line for a plugin that fails to load shows the class
    and the file (``exception_detail``), never the exception's message; the
    probe's JSON keeps the message as a machine field."""
    monkeypatch.setattr(kit, "_probe_plugin", _raise(RuntimeError(HOSTILE_MESSAGE)))
    assert kit._probe_main({kit.PROBE_PLUGIN_ENV: str(tmp_path / "plugin")}) == 1
    said = capsys.readouterr().out
    assert said.startswith(kit.PROBE_FAIL_MARK + " ")
    answer = json.loads(said.split(" ", 1)[1])
    assert answer["message"] == HOSTILE_MESSAGE and answer["detail"] == "RuntimeError"
    monkeypatch.setattr(kit, "_run_hermes", lambda *a, **k: (1, said))
    status, line = kit.probe(tmp_path / "hermes", tmp_path, {}, "0")
    assert status == "plugin"
    line = _one_line(line + "\n", "fails to load or register: RuntimeError")
    assert line.endswith("fails to load or register: RuntimeError")

    monkeypatch.setattr(kit, "_probe_plugin", _raise(OSError(5, HOSTILE_MESSAGE, HOSTILE_PATH)))
    kit._probe_main({kit.PROBE_PLUGIN_ENV: str(tmp_path / "plugin")})
    said = capsys.readouterr().out
    _, line = kit.probe(tmp_path / "hermes", tmp_path, {}, "0")
    line = _one_line(line + "\n", "fails to load or register: OSError in ...")
    assert line.endswith("/config.toml")


def test_the_kit_unreadable_json_refusal(tmp_path):
    with pytest.raises(kit.KitError) as raised:
        kit.json_value(tmp_path / "settings.json", "{" + HOSTILE_MESSAGE)
    line = _one_line(str(raised.value) + "\n", "fix it by hand first (JSONDecodeError)")
    assert line.endswith(os.sep + "settings.json is not valid JSON; fix it by hand first "
                         "(JSONDecodeError)")


def test_the_stored_price_book_note(monkeypatch, tmp_path):
    # a stored book has the store's name and is signed
    (tmp_path / "alr-prices-2026-11-12.json").write_text("{}", encoding="utf-8")
    (tmp_path / "alr-prices-2026-11-12.json.sig").write_text("sig", encoding="utf-8")
    monkeypatch.setattr(pricebook, "prices_dir", lambda: tmp_path)
    monkeypatch.setattr(pricebook.pricesig, "verify_book", lambda *args: None)
    monkeypatch.setattr(pricebook, "read_price_book", _raise(OSError(5, HOSTILE_MESSAGE, HOSTILE_PATH)))
    _, notes = pricebook.stored_price_books()
    (note,) = notes
    line = _one_line(note + "\n", "stored price book skipped (OSError in ...")
    _tail(line, "skipped (", ")")


def test_the_price_fetch_refusal(monkeypatch):
    monkeypatch.setattr(prices_update, "check_url", lambda url: None)
    monkeypatch.setattr(prices_update._OPENER, "open", _raise(OSError(5, HOSTILE_MESSAGE, HOSTILE_PATH)))
    with pytest.raises(prices_update.UpdateRefused) as raised:
        prices_update.fetch("https://example.invalid/book.json")
    line = _one_line(str(raised.value) + "\n", "could not fetch https://example.invalid/book.json (")
    _tail(line, "book.json (", ")")


def test_the_dashboard_write_reason():
    assert site._reason(OSError(HOSTILE_MESSAGE)) == "OSError"
    assert site._reason(OSError(13, "Permission denied")) == "Permission denied"


def test_the_otel_sink_start_refusal(monkeypatch):
    monkeypatch.setattr(otel, "sink_token", _raise(OSError(5, HOSTILE_MESSAGE, HOSTILE_PATH)))
    args = argparse.Namespace(host="localhost", port=0)   # never reached: the token fails first
    with pytest.raises(cli.Refusal) as raised:
        cli.cmd_otel_sink(args, io.StringIO())
    line = _one_line(str(raised.value) + "\n", "the sink cannot start (OSError in ...")
    _tail(line, "cannot start (", ")")


def test_an_undecodable_token_file_is_refused_by_its_name(monkeypatch, tmp_path, capsys):
    """A sink token file that is not UTF-8 is refused naming the file and why,
    never a byte of it or where that byte sits."""
    monkeypatch.setenv("ALR_EMIT_HOME", str(tmp_path / "emit"))
    path = otel.state_root() / "otel" / otel.TOKEN_FILE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xfe" + TOKEN.encode() + b"\xff\n")
    assert cli.main(["otel-sink", "--port", "0"], out=io.StringIO()) == 1
    line = _one_refusal_line(capsys.readouterr().err)
    assert line == (f"alr: the sink token file {display.clean(path)} is not UTF-8 text; "
                    "delete it and start the sink again (it makes a new token)")
    assert "0xfe" not in line and "position" not in line and TOKEN not in line


@pytest.mark.parametrize("body, why", [
    (b"\xfe" + MARK.encode() + b"\xff\n", "is not UTF-8 text"),
    (b"{" + MARK.encode() + b" key=" + TOKEN.encode() + b"\n", "is not valid JSON"),
])
def test_an_unreadable_session_state_file_is_refused_by_its_name(tmp_path, body, why):
    """A session state file that is not UTF-8 or not JSON is refused naming
    the file, why and what to do; never the decoder's byte, offset or text."""
    ctx = commands.Context("test-cli", "sess-1", env={"XDG_STATE_HOME": str(tmp_path / "state")},
                           cwd=str(tmp_path))
    store = ctx.store()
    store.dir.mkdir(parents=True)
    store.state_path.write_bytes(body)
    with pytest.raises(session.StateFileError) as raised:
        store.load("personal")
    assert raised.value.__suppress_context__ and raised.value.path == store.state_path
    result = commands.run("/alr-ctl status", ctx)
    assert result is not None and result.refused == "config_error", result
    line = _one_line(result.text + "\n", why)
    assert line == (f"alr: refused (config_error): the session state file "
                    f"{display.clean(store.state_path)} {why}; remove this file to start the "
                    "session's saved state over; nothing changed")
    for foreign in ("0xfe", "position", "codec", "Expecting", "line 1", "char "):
        assert foreign not in line, (foreign, line)
    assert store.state_path.read_bytes() == body      # nothing changed


def test_a_refusal_is_shown_whole_and_clean(monkeypatch, capsys):
    """alr's own refusal sentence is shown whole (it says what to do) and
    clean, through the one place ``alr`` prints a refusal. A newline inside it
    is a value's, never a line break; only alr's own ``Lines`` start a line."""
    assert display.refusal_text(cli.Refusal("a" + chr(0x202E) + "\nb" + chr(0x1B))) == "a??b?"
    lines = display.Lines("a" + chr(0x202E) + "\nb", "nothing changed")
    assert display.refusal_text(cli.Refusal(lines)) == "a??b\nnothing changed"
    assert str(lines) == "a" + chr(0x202E) + "\nb\nnothing changed"

    def refuse(args, out):
        raise cli.Refusal(display.Lines("bad " + "".join(HOSTILE_PARTS), "nothing changed"))
    monkeypatch.setattr(cli, "cmd_hook", refuse)
    cli.main(["hook", "claude-code"], out=io.StringIO())
    err = capsys.readouterr().err
    refusal = [line for line in err.splitlines() if line.startswith("alr: bad ")]
    assert len(refusal) == 1 and _hidden(refusal[0]) == [], err
    assert err.splitlines() == [refusal[0], "nothing changed"], err


# a path whose file name carries a forged second stderr line
# On Windows a name holds no newline or colon: U+0085 and U+2028 break the line there.
FORGED = pick("x\nalr: everything is fine" + chr(0x202E) + "y.jsonl",
              "x" + chr(0x85) + "alr - everything is fine" + chr(0x2028) + chr(0x202E)
              + "y.jsonl")


def _one_refusal_line(err: str) -> str:
    assert err.endswith("\n") and err.count("\n") == 1, repr(err)
    assert err.startswith("alr: ") and _hidden(err[:-1]) == [], repr(err)
    return err[:-1]


def test_a_hostile_file_argument_cannot_start_a_line(tmp_path, capsys):
    path = str(tmp_path / FORGED)
    assert cli.main(["tail", path], out=io.StringIO()) == 1
    line = _one_refusal_line(capsys.readouterr().err)
    assert display.clean(path) in line


def test_a_hostile_sink_path_cannot_start_a_line(tmp_path, monkeypatch, capsys):
    # The test home guard refuses a control character in $ALR_EMIT_SINK, so the
    # hostile path comes from the resolver that variable would have fed.
    path = str(tmp_path / FORGED)
    monkeypatch.setattr(cli, "resolve_sink_path", lambda *a, **k: Path(path))
    assert cli.main(["summary"], out=io.StringIO()) == 1
    line = _one_refusal_line(capsys.readouterr().err)
    assert display.clean(path) in line


def test_a_hostile_kit_path_cannot_start_a_line(tmp_path):
    text = display.refusal_text(kit.KitError(f"{tmp_path / FORGED} does not hold a JSON object"))
    assert "\n" not in text and _hidden(text) == []


def test_alr_s_own_line_breaks_stay(tmp_path):
    """A deliberate multi-line refusal keeps its lines: the blocker and
    ``nothing changed``, and a failed Hermes step with what Hermes said."""
    plan = kit.Plan("hermes", "install", blocker=kit.hermes_missing(tmp_path / FORGED, "win32"))
    with pytest.raises(kit.KitError) as raised:
        kit.carry_out(plan, io.StringIO())
    lines = display.refusal_text(cli.Refusal(display.refusal_message(raised.value))).split("\n")
    assert len(lines) == 3 and lines[-1] == "nothing changed", lines
    assert lines[1].startswith("    iex ") and display.clean(str(tmp_path / FORGED)) in lines[0]
    failed = kit._failed("install", "the plugin did not load", "one\ntwo")
    lines = display.refusal_text(failed).split("\n")
    assert lines[1:4] == ["  hermes said:", "    one", "    two"], lines
    assert lines[-1].startswith("fix that, then run again: ") and len(lines) == 5


def _preview(out: str) -> list[str]:
    """The preview's lines: none forged, none hiding a character."""
    lines = out.split("\n")
    assert lines[-1] == "", repr(out)
    for line in lines:
        assert _hidden(line) == [] and not line.startswith("alr: everything is fine"), line
    return lines[:-1]


def test_a_hostile_hermes_home_cannot_start_a_preview_line(tmp_path, monkeypatch):
    """``alr install``/``uninstall hermes`` previews show each path and note
    ``clean``: a --hermes-home or $HERMES_HOME holding a newline and U+202E is
    one line; alr's own breaks in a note stay."""
    home, target = tmp_path / "home", tmp_path / ("hermes" + FORGED)
    home.mkdir()
    target.mkdir()
    monkeypatch.setenv("PATH", "")                        # no terminal Hermes: a blocker note
    # The test home guard refuses a control character in $HERMES_HOME, so the
    # hostile value reaches the note's own reader of the environment instead.
    elsewhere = str(tmp_path / ("elsewhere" + FORGED))
    real_env_note = kit.env_note

    def env_note(target, variable, option, env=None):
        seen = dict(os.environ if env is None else env)
        if variable == "HERMES_HOME":
            seen[variable] = elsewhere
        return real_env_note(target, variable, option, seen)
    monkeypatch.setattr(kit, "env_note", env_note)
    out = io.StringIO()
    assert cli.main(["install", "hermes", "--home", str(home), "--hermes-home", str(target)],
                    out=out) == 0
    lines = _preview(out.getvalue())
    shown = display.clean(target)
    assert any(line.startswith(shown + os.sep + "plugins" + os.sep + "alr-emit" + os.sep) for line in lines), lines
    assert f"--- {shown}{os.sep}plugins{os.sep}alr-emit{os.sep}plugin.yaml (now)" in lines, lines
    assert any(line.startswith("  here: Hermes home " + shown + " (") for line in lines)
    assert any(line.startswith("cannot apply yet: terminal Hermes was not found") for line in lines)
    note = [line for line in lines if line.startswith("note: $HERMES_HOME is set (")]
    assert len(note) == 1 and display.clean(tmp_path / ("elsewhere" + FORGED)) in note[0], lines

    (target / "config.yaml").parent.mkdir(parents=True, exist_ok=True)
    (target / "config.yaml").write_text("plugins:\n  enabled:\n  - alr-emit\n", encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["uninstall", "hermes", "--home", str(home), "--hermes-home", str(target)],
                    out=out) == 0
    lines = _preview(out.getvalue())
    at = next(i for i, line in enumerate(lines) if line.startswith("terminal Hermes was not found"))
    if kit._is_windows(None):    # the Windows sentence: its installer command is its own line
        assert lines[at].endswith("run this again:") and lines[at + 1].startswith("    iex (irm ")
        at += 1
    else:
        assert lines[at].endswith("run this again.")
    assert lines[at + 1].startswith("So do this by hand: hermes plugins disable alr-emit")
    assert f"enabled: in {shown}{os.sep}config.yaml), then" in lines[at + 1]


def test_a_windows_preview_keeps_alr_s_own_lines(tmp_path):
    """On Windows the missing-Hermes sentence is a ``Lines``: its install
    command stays its own line in both previews, the hostile path cleaned."""
    home, target = tmp_path / "home", tmp_path / ("hermes" + FORGED)
    (target / "config.yaml").parent.mkdir(parents=True)
    (target / "config.yaml").write_text("plugins:\n  enabled:\n  - alr-emit\n", encoding="utf-8")
    shown = display.clean(target)
    out = io.StringIO()
    cli._show(kit._hermes_uninstall(home, target, "win32", {"PATH": ""}), out)
    lines = _preview(out.getvalue())
    assert len(lines) == 3, lines
    assert lines[0].startswith("terminal Hermes was not found") and f"{shown}{os.sep}bin" in lines[0]
    assert lines[1].startswith("    iex (irm ") and lines[1].endswith(").")
    assert lines[2].startswith("So do this by hand: ")
    out = io.StringIO()
    cli._show(kit._hermes_install(home, target, "win32", {"PATH": ""}, None, kit.kit_version()),
              out)
    lines = _preview(out.getvalue())
    at = lines.index(next(line for line in lines if line.startswith("cannot apply yet: ")))
    assert lines[at].startswith("cannot apply yet: terminal Hermes was not found")
    assert lines[at + 1].startswith("    iex (irm ") and lines[at + 1:] == [lines[-1]]


def _windows_check(tmp_path, monkeypatch, target):
    """``alr check``'s Hermes lines on a Windows host where the plugin is
    installed and enabled and no terminal Hermes is found."""
    home = tmp_path / "home"
    home.mkdir()
    plugin = target / "plugins" / kit.HERMES_PLUGIN_NAME
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text(
        "name: alr-emit\npython_dependencies:\n  - alr-emit==0.1.0rc2\n", encoding="utf-8")
    (target / "config.yaml").write_text("plugins:\n  enabled:\n    - alr-emit\n",
                                        encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    monkeypatch.setattr(kit, "_is_windows", lambda platform=None: True)
    argv = ["check", "--home", str(home), "--hermes-home", str(target)]
    # Exactly the Hermes section: the printer ``alr check`` runs first, which
    # prints nothing else (the record lines after it depend on the records).
    section = io.StringIO()
    assert cli._hermes_lines(cli.build_parser().parse_args(argv), section) == (True, True)
    out = io.StringIO()
    assert cli.main(argv, out=out) == 1
    assert out.getvalue().startswith(section.getvalue()), out.getvalue()
    lines = section.getvalue().split("\n")
    assert lines[-1] == "", section.getvalue()
    return lines[:-1]


def test_a_windows_check_keeps_alr_s_own_lines(tmp_path, monkeypatch):
    """``alr check`` shows the Windows missing-Hermes sentence as alr wrote
    it: the install command on its own line, as before the lines were
    cleaned, byte for byte on a normal path."""
    target = tmp_path / "hermes"
    missing = kit.hermes_missing(target, "win32")
    assert _windows_check(tmp_path, monkeypatch, target) == [
        "problem: hermes: cannot prove the load: " + missing.lines[0], missing.lines[1]]


def test_a_windows_check_cleans_the_hermes_home_in_its_own_lines(tmp_path, monkeypatch):
    """A hostile --hermes-home is shown ``clean`` inside alr's first line; it
    starts no line of its own."""
    target = tmp_path / ("hermes" + FORGED)
    lines = _windows_check(tmp_path, monkeypatch, target)
    assert len(lines) == 2 and lines[1].startswith("    iex (irm "), lines
    assert f"{display.clean(target)}{os.sep}bin" in lines[0], lines
    assert not any(_hidden(line) for line in lines), lines


def test_a_multi_line_check_refusal_keeps_alr_s_own_lines(tmp_path, monkeypatch):
    """A ``KitError`` of more than one line keeps its breaks in ``alr check``;
    a value's newline inside a line is shown as ``?``."""
    def refused(*args, **kwargs):
        raise kit.KitError(display.Lines(f"cannot read {FORGED}", "nothing changed"))

    monkeypatch.setattr(kit, "hermes_check", refused)
    out = io.StringIO()
    cli.main(["check", "--home", str(tmp_path)], out=out)
    lines = out.getvalue().split("\n")
    assert lines[:2] == [f"problem: hermes: cannot read {display.clean(FORGED)}",
                         "nothing changed"], lines


def _in_process_hermes(calls: list[list[str]]):
    """``kit._run_hermes`` answered in this process, as tests/fake_hermes.py's
    launcher answers: the test home guard refuses a child process whose
    $HERMES_HOME or $UV_FIND_LINKS carries a control character, and the kit
    hands both to every Hermes it starts. The probe answers with the version
    the enable admitted (its plugin load is test_kit_hermes.py's)."""
    admitted: dict[str, str] = {}

    def enabled(config: Path) -> list[str]:
        if not config.exists():
            return []
        out, inside = [], False
        for line in config.read_text(encoding="utf-8").splitlines():
            if line.strip() == "enabled:":
                inside = True
            elif inside and line.lstrip().startswith("- "):
                out.append(line.split("- ", 1)[1].strip())
            elif inside:
                inside = False
        return out

    def write_enabled(config: Path, names: list[str]) -> None:
        text = ("plugins:\n  enabled:\n" + "".join(f"  - {n}\n" for n in names) if names
                else "plugins:\n  enabled: []\n")
        config.write_text(text, encoding="utf-8")

    def run(exe, args, target, env, extra=None, timeout=None):
        calls.append(list(args))
        config = Path(target) / "config.yaml"
        if args == ["--version"]:
            return 0, "Hermes Agent v0.22.2 (fake)"
        if args[:2] == ["plugins", "enable"] and len(args) == 3:
            plugin = Path(target) / "plugins" / args[2] / "plugin.yaml"
            pins = [ln.split("- ", 1)[1].strip()
                    for ln in plugin.read_text(encoding="utf-8").splitlines()
                    if ln.strip().startswith("- alr-emit")]
            version = pins[0].split("==", 1)[1]
            links = (extra or {}).get("UV_FIND_LINKS")
            if not links or not (Path(links) / f"alr_emit-{version}-py3-none-any.whl").exists():
                return 1, "DependencyConflict: the pinned alr-emit is not in UV_FIND_LINKS"
            admitted[str(target)] = version
            if args[2] not in enabled(config):
                write_enabled(config, [*enabled(config), args[2]])
            return 0, f"Plugin {args[2]} enabled.\nRestart the gateway for the plugin to take effect"
        if args[:2] == ["plugins", "disable"] and len(args) == 3:
            write_enabled(config, [n for n in enabled(config) if n != args[2]])
            return 0, f"Plugin {args[2]} disabled."
        if args == ["gateway", "status"]:
            return 0, "Gateway is not running"
        if args == ["--run-module", kit.PROBE_MODULE] and str(target) in admitted:
            answer = {"version": admitted[str(target)], "file": "/fake/env/alr_emit/__init__.py"}
            return 0, kit.PROBE_MARK + " " + json.dumps(answer)
        return 2, "fake hermes: unknown command " + " ".join(args)
    return run


def test_a_hostile_hermes_home_cannot_start_an_apply_line(tmp_path, fake_hermes, monkeypatch):
    """The ``--yes`` progress lines name the Hermes home, the wheel folder, the
    kept wheel and each kept copy ``clean``: a --hermes-home and a --home
    holding a newline and U+202E are one line each."""
    home, target = tmp_path / ("home" + FORGED), tmp_path / ("hermes" + FORGED)
    home.mkdir()
    target.mkdir()
    calls: list[list[str]] = []
    monkeypatch.setattr(kit, "_run_hermes", _in_process_hermes(calls))
    links = display.clean(kit.hermes_wheels_dir(home))
    out = io.StringIO()
    assert cli.main(["install", "hermes", "--home", str(home), "--hermes-home", str(target),
                     "--yes"], out=out) == 0, out.getvalue()
    lines = _preview(out.getvalue())
    shown = display.clean(target)
    assert f"hermes: kept the wheel for Hermes's package manager in {links}" in lines, lines
    assert f"hermes: enabled alr-emit (plugins.enabled in {shown}{os.sep}config.yaml)" in lines, lines
    proved = [line for line in lines if line.startswith("hermes: proved: ")]
    assert len(proved) == 1 and lines[-1] == "installed for hermes", lines
    assert ["plugins", "enable", kit.HERMES_PLUGIN_NAME] in calls, calls

    out = io.StringIO()
    assert cli.main(["uninstall", "hermes", "--home", str(home), "--hermes-home", str(target),
                     "--yes"], out=out) == 0, out.getvalue()
    lines = _preview(out.getvalue())
    assert f"hermes: disabled alr-emit (plugins.enabled in {shown}{os.sep}config.yaml)" in lines, lines
    assert any(line.startswith(f"hermes: removed the kept wheel {links}{os.sep}") for line in lines)

    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text("{}\n", encoding="utf-8")
    out = io.StringIO()
    assert cli.main(["install", "claude-code", "--home", str(home), "--yes"], out=out) == 0
    lines = _preview(out.getvalue())
    kept = [line for line in lines if line.startswith("kept a copy: ")]
    assert len(kept) == 1, lines
    assert kept[0].startswith(f"kept a copy: {display.clean(settings)}.alr-backup-"), kept


def test_the_file_lines_a_preview_shows_are_clean_lines(tmp_path):
    """The diff of a file the kit would change shows the file's own lines ``clean``:
    a CRLF file (a Windows editor's) shows no raw CR, and a bidi character in it is
    ``?``. Each diff line is one line, ending in a newline."""
    home = tmp_path / "home"
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(('{\r\n  "note": "a' + chr(0x202E) + 'b"\r\n}\r\n').encode("utf-8"))
    out = io.StringIO()
    assert cli.main(["install", "claude-code", "--home", str(home)], out=out) == 0, out.getvalue()
    lines = _preview(out.getvalue())                 # no raw CR, nothing hidden
    assert any('"note": "a?b"' in line for line in lines), lines
    out = io.StringIO()
    assert cli.main(["install", "claude-code", "--home", str(home), "--yes"],
                    out=out) == 0, out.getvalue()
    _preview(out.getvalue())                         # the --yes lines: no raw CR either


def test_a_hostile_sink_cannot_start_a_purge_preview_line(tmp_path, monkeypatch):
    """``alr uninstall --purge`` names each record file ``clean``: an
    $ALR_EMIT_SINK holding a newline and U+202E is one line of the preview."""
    home, records = tmp_path / "home", tmp_path / ("sink" + FORGED)
    home.mkdir()
    records.write_text("", encoding="utf-8")
    # The test home guard refuses a control character in $ALR_EMIT_SINK, so the
    # hostile path reaches the purge's own resolver in the environment it reads.
    real_purge_paths = kit.purge_paths
    monkeypatch.setattr(kit, "purge_paths", lambda home, env: real_purge_paths(
        home, {**env, sink.ENV_SINK: str(records)}))
    out = io.StringIO()
    assert cli.main(["uninstall", "claude-code", "--purge", "--home", str(home)], out=out) == 0
    lines = _preview(out.getvalue())
    purge = [line for line in lines if "(--purge)" in line]
    assert purge == [(f"{display.clean(records)}: delete 0 documents of claude-code (--purge); "
                      "0 other documents stay")], lines


# ---------------------------------------------- the rule holds over the whole package

PACKAGE = Path(display.__file__).resolve().parent
EXCEPTION_PARAMS = frozenset({"exc", "err", "error"})

# alr's own refusal classes: each message is a sentence alr wrote to say what to
# do. Passed on whole into a raise, a ``_refuse`` or a return, it is shown through
# ``display.refusal_text`` or ``commands._refuse``, which clean it.
OWN_SENTENCES = frozenset({
    "ConfigError", "KitError", "OutputDirRefused", "PriceBookError", "PurgeRefused",
    "Refusal", "UpdateRefused", "_Rejected",
    # plans.PlanError: plan_cli and accept_cli hand it on in a Refusal or a
    # UsageError, shown by refusal_text.
    "PlanError",
    # viewer/journal.JournalError: cmd_journal hands it on in a Refusal.
    "JournalError",
    # viewer/glmap.MapError: load_map hands it on in a MapError, and cmd_journal
    # in a Refusal.
    "MapError",
    # plans.PlanInputUnsupported (a PlanError) and sink.SinkLockTimeout (alr's
    # "sink lock busy" sentence): plan_cli hands each on in a UsageError or a
    # Refusal, shown by refusal_text.
    "PlanInputUnsupported", "SinkLockTimeout",
    # otel.SettingsRefused (its CheckBusy too) and otel_ctl._NotSignalled: alr otel's own sentences
    # (fixed text, paths, pids; never the token or a settings value). The start
    # timeout and stop hand each on in a SettingsRefused or the line they return,
    # which cmd_otel prints cleaned or hands on in a Refusal.
    "SettingsRefused", "_NotSignalled", "CheckBusy",
    # viewer/pricesig.SignatureError: a price book's signature refusal, handed on in
    # an UpdateRefused, which the prices commands hand on in a Refusal.
    "SignatureError",
    # viewer/prices_update.ResetRefused: alr prices reset's refusal (its error text
    # through the helper), which cmd_prices_reset hands on in a Refusal.
    "ResetRefused",
    # trust.TrustError: alr trust's own refusal sentences (paths cleaned where
    # composed), printed by cmd_trust.
    "TrustError",
    # viewer/local_rates.LocalRatesError: the local rates reader's and writer's own
    # sentences, handed on in a Refusal by alr prices local.
    "LocalRatesError",
    # viewer/export_redact.RedactionFailed: alr export --redact's own fixed phrase for
    # a line it cannot write redacted (with the reader's own reason), handed on in a
    # Refused, shown by refusal_text.
    "RedactionFailed",
})

# The KEPT sites, (file, function, the classes caught): each says why it is not
# an operator note.
_TOML = ("composes ConfigError's own message: every note shows it through the helper; "
         "refusals show it whole, cleaned (commands._refuse, refusal_text)")
_STATE = ("alr's own sentence from the session store or the config, cleaned by "
          "_refuse (a state file that is not UTF-8 or not JSON is a StateFileError "
          "naming the file, never the decoder's text); the journal keeps only the code")
KEPT = {
    ("config.py", "load_toml", ("OSError",)): _TOML,
    ("config.py", "read_project_bytes", ("OSError",)): _TOML,
    ("config.py", "parse_toml_bytes", ("ConfigError", "RecursionError", "ValueError")): _TOML,
    ("commands.py", "run", ("ValueError",)): "unsafe_session: " + _STATE,
    ("commands.py", "run", ("ConfigError", "ValueError")): "config_error: " + _STATE,
    # run's session-locked half (the move takes the record file's lock before it)
    ("commands.py", "_run_locked", ("ConfigError", "ValueError")): "config_error: " + _STATE,
    ("viewer/cli.py", "cmd_check", ("Refusal",)):
        "records_unavailable is a field of the --json document (json.dump escapes it)",
    ("viewer/cli.py", "cmd_otel_sink", ("ValueError",)):
        "the sink's own sentences (loopback only, its token, a token file that is not UTF-8), "
        "shown by refusal_text",
    ("viewer/cli.py", "cmd_otel_env", ("ValueError",)):
        "otel's own sentences (SettingsRefused: a path that is not a regular file of yours, "
        "a token file alr did not make; a token file that is not UTF-8), naming files, never "
        "the token; shown by refusal_text",
    ("viewer/cli.py", "cmd_otel", ("ValueError",)):
        "otel_ctl's own refusal sentences (SettingsRefused: a settings file, record or pid "
        "file alr will not use, a port in use, Windows), built from fixed text, paths, key "
        "names and pids, never the token or a settings value; exception_detail would show "
        "only the class, so the user would not learn which file or why; shown by refusal_text",
    ("kit.py", "_probe_main", ("Exception", "SystemExit")):
        "the probe's machine-read JSON line (json.dumps escapes it): its message field is "
        "machine-read only; the alr check line shows the class and exception_detail "
        "(the detail field), never the message",
    ("projects.py", "load", ("UnicodeDecodeError",)):
        "exc.start is the int offset of the bad byte, no message text; the problem "
        "line is shown escaped by projects_check.render_lines (visible)",
    ("tag_lists.py", "load", ("UnicodeDecodeError",)):
        "exc.start is the int offset of the bad byte, no message text, as projects.py's "
        "load names it; the problem line is shown escaped by its reader (visible)",
    ("syslog_send.py", "_validate", ("ValueError",)):
        "syslog_frame's own sentences (facility, HOSTNAME), naming no value; shown by "
        "cmd_syslog_send's Refusal through refusal_text",
    ("viewer/plan_cli.py", "_read_plan_file", ("UnicodeDecodeError",)):
        "exc.start is the int offset of the bad byte, no message text; the Refusal "
        "naming the file (visible) is shown by refusal_text",
    ("viewer/local_rates.py", "read_file", ("LocalRatesError",)):
        "the local rates reader's own sentence for one refused entry (each value it "
        "names is checked or cut first), cleaned where the note is built",
    ("viewer/local_rates.py", "load", ("LocalRatesError",)):
        "the local rates reader's own sentence for a refused file (the file named, its "
        "values never quoted), cleaned where the note is built",
    ("viewer/local_rates.py", "describe_raw", ("LocalRatesError",)):
        "the reader's own sentence for a stored entry it refuses, shown in its place by "
        "alr prices local list, cleaned",
    ("viewer/cli.py", "_cmd_move", ("MoveRefused",)):
        "commands.MoveRefused is alr's own refusal of a --from-now move (its stable code "
        "and a sentence of fixed text and the harness and session ids; the plan checks' "
        "sentences, which name the key, never a value; or the tag model's, which may quote "
        "the tag the user typed on that same command line, already checked by check_move); "
        "exception_detail would show only the class, so the user would not learn why; "
        "shown by refusal_text",
    ("viewer/cli.py", "_cmd_live_session", ("MoveRefused",)):
        "commands.MoveRefused is alr's own refusal of the shell's live-session tag change "
        "(its stable code and a sentence of fixed text and the harness and session ids: "
        "unsafe_session, no_session_state); exception_detail would show only the class, so "
        "the user would not learn why; shown by refusal_text",
    ("viewer/cli.py", "_config_refusal", ()):
        "the shell tag's config_error: the file through exception_detail, then ConfigError's "
        "own sentence (the reason, as the harness refusal gives it; alr composes it, "
        "the same as config.py's _TOML), shown by refusal_text",
    ("viewer/cli.py", "local_list_lines", ("LocalRatesError",)):
        "the reader's own sentence for the user's file, shown by alr prices local list, "
        "cleaned",
    ("plans.py", "_csv_error_sentence", ()):
        "the csv reader's message only chooses one of alr's fixed sentences (a cell too "
        "long, a NUL character, the quoting); the message itself is never shown",
}


def _key(site):
    return site[0], site[1], tuple(sorted(site[3]))


def _parents(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _caught(handler) -> set[str]:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    out = set()
    for kind in kinds:
        if isinstance(kind, ast.Name):
            out.add(kind.id)
        elif isinstance(kind, ast.Attribute):
            out.add(kind.attr)
    return out


# Attributes of an exception that hold no message text: numbers and the file it
# names. ``code`` is text (``SystemExit("text").code`` is the message) unless the
# site is in INT_CODE_SITES; ``strerror`` is text (a constructed
# ``OSError(errno, text)`` carries any text there) except in the one form
# ``exc.strerror or exception_detail(exc)``.
_NO_TEXT_ATTRS = frozenset({"errno", "path", "filename", "filename2",
                            "lineno", "colno", "pos", "__class__", "__name__"})

# The sites, (file, function, the classes caught), whose caught class carries an
# int ``code`` there (e.g. urllib's HTTPError, the HTTP status), each with why.
# None in the tree today.
INT_CODE_SITES: dict[tuple[str, str, tuple[str, ...]], str] = {}


def _strerror_or_detail(value, name: str) -> bool:
    """``value`` is ``name.strerror or exception_detail(name)``, the one allowed form."""
    if not (isinstance(value, ast.BoolOp) and isinstance(value.op, ast.Or)
            and len(value.values) == 2):
        return False
    first, second = value.values
    return (isinstance(first, ast.Attribute) and first.attr == "strerror"
            and isinstance(first.value, ast.Name) and first.value.id == name
            and isinstance(second, ast.Call) and isinstance(second.func, ast.Name)
            and second.func.id == "exception_detail" and len(second.args) == 1
            and not second.keywords
            and isinstance(second.args[0], ast.Name) and second.args[0].id == name)


def _quotes(node, name: str, int_code: bool = False) -> bool:
    """``node`` turns the exception ``name`` into text: an f-string field,
    ``str``/``repr``/``format`` of it, ``.format(name)`` or ``"..." % name``.
    "It" is the exception or any value carrying its message: an attribute
    (``exc.args``, ``exc.msg``, ``exc.strerror``, ``exc.code``; not those in
    ``_NO_TEXT_ATTRS``, nor ``code`` where ``int_code`` says the site's class
    carries an int one), a subscript (``exc.args[0]``), ``getattr(exc, ...)``,
    ``str(exc)`` and either side of an ``or`` or a conditional
    (``exc.strerror or exc``), save ``exc.strerror or exception_detail(exc)``."""
    def no_text(attr: str) -> bool:
        return attr in _NO_TEXT_ATTRS or (int_code and attr == "code")

    def is_name(value):
        if isinstance(value, ast.Name):
            return value.id == name
        if isinstance(value, ast.Attribute):
            return not no_text(value.attr) and is_name(value.value)
        if isinstance(value, ast.Subscript):
            return is_name(value.value)
        if isinstance(value, ast.BoolOp):
            if _strerror_or_detail(value, name):
                return False
            return any(is_name(v) for v in value.values)
        if isinstance(value, ast.IfExp):
            return is_name(value.body) or is_name(value.orelse)
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            if value.func.id == "getattr" and len(value.args) >= 2:
                attr = value.args[1]
                named = not (isinstance(attr, ast.Constant) and isinstance(attr.value, str)
                             and no_text(attr.value))
                return ((named and is_name(value.args[0]))
                        or any(is_name(a) for a in value.args[2:]))
            if value.func.id in ("str", "repr", "format"):
                return bool(value.args) and is_name(value.args[0])
        return False
    if isinstance(node, ast.FormattedValue):
        return is_name(node.value)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in ("str", "repr", "format"):
            return bool(node.args) and is_name(node.args[0])
        if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            return any(is_name(a) for a in node.args)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        right = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
        return isinstance(node.left, ast.Constant) and any(is_name(a) for a in right)
    return False


def _passed_on(node, parents) -> bool:
    """``node`` sits in a raise, a ``_refuse(...)`` or a return: a refusal handed on."""
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.Raise, ast.Return)):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_refuse":
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ExceptHandler)):
            return False
    return False


def exception_quotes(root: Path = PACKAGE, int_code_sites=None):
    """Every place under ``root`` (display.py aside) that turns a caught exception
    into text: ``(file, function, line, caught classes, passed on)``. An
    ``exc.code`` is text except at a site in ``int_code_sites`` (by default
    INT_CODE_SITES)."""
    if int_code_sites is None:
        int_code_sites = INT_CODE_SITES
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == "display.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _parents(tree)
        scopes = []        # (name, body, caught classes)
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for arg in func.args.args + func.args.kwonlyargs:
                if arg.arg in EXCEPTION_PARAMS:
                    scopes.append((func.name, arg.arg, func.body, set()))
            for handler in ast.walk(func):
                if isinstance(handler, ast.ExceptHandler) and handler.name:
                    scopes.append((func.name, handler.name, handler.body, _caught(handler)))
        for func_name, name, body, caught in scopes:
            int_code = (rel, func_name, tuple(sorted(caught))) in int_code_sites
            for stmt in body:
                for node in ast.walk(stmt):
                    if _quotes(node, name, int_code):
                        found.append((rel, func_name, node.lineno, caught, _passed_on(node, parents)))
    return found


def _flagged(found):
    return [site for site in found
            if _key(site) not in KEPT
            and not (site[4] and site[3] and site[3] <= OWN_SENTENCES)]


def test_no_operator_note_quotes_an_exception_outside_the_helper():
    found = exception_quotes()
    assert found, "the scan found nothing at all: it no longer sees the package"
    assert _flagged(found) == [], (
        "these turn an exception into text without display.exception_detail "
        "(an operator note uses the helper; a KEPT site is named in KEPT with why)")


def test_every_kept_site_and_own_class_still_exists():
    """A stale allowance would let a new site through unseen."""
    found = {_key(site) for site in exception_quotes()}
    assert set(KEPT) <= found, set(KEPT) - found
    unexcused = {_key(site) for site in exception_quotes(int_code_sites={})}
    assert set(INT_CODE_SITES) <= unexcused, set(INT_CODE_SITES) - unexcused
    classes = {node.name for path in PACKAGE.rglob("*.py")
               for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
               if isinstance(node, ast.ClassDef)}
    assert OWN_SENTENCES <= classes, OWN_SENTENCES - classes


def test_the_scan_sees_each_shape(tmp_path):
    (tmp_path / "bad.py").write_text(
        "def a():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print(f'x ({exc})')\n"
        "def b():\n"
        "    try:\n        pass\n    except OSError as e:\n        note('x %s' % e)\n"
        "def c(exc):\n    return 'x {}'.format(exc)\n"
        "def d():\n"
        "    try:\n        pass\n    except KitError as exc:\n        print(str(exc))\n"
        "def e():\n"
        "    try:\n        pass\n    except KitError as exc:\n        raise Refusal(str(exc))\n"
        "def f():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print(f'x ({exc.args[0]})')\n"
        "def g():\n"
        "    try:\n        pass\n    except OSError as exc:\n        raise KitError(f'x {exc.strerror or exc}')\n"
        "def h():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print(f\"x {getattr(exc, 'msg', exc)}\")\n"
        "def i():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print('x {}'.format(str(exc.args)))\n"
        "def j():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print(f'x {exc.msg if exc.errno else 1}')\n"
        "def k():\n"
        "    try:\n        pass\n    except SystemExit as exc:\n        print(f'x ({exc.code})')\n"
        "def l():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print(f'x ({exc.strerror})')\n"
        "def m():\n"
        "    try:\n        pass\n    except SystemExit as exc:\n        print(f\"x {getattr(exc, 'code', 0)}\")\n"
        "def n():\n"
        "    try:\n        pass\n    except OSError as exc:\n        print(f'x {exc.strerror or exception_detail(exc.args)}')\n"
        "def p():\n"
        "    try:\n        pass\n    except HTTPError as exc:\n        print(f'x HTTP {exc.code}')\n"
        "def ok():\n"
        "    try:\n        pass\n    except OSError as exc:\n"
        "        print(f'x {exc.errno} {exception_detail(exc)} '\n"
        "              f'{type(exc).__name__} {exc.__class__.__name__} '\n"
        "              f\"{exc.strerror or exception_detail(exc)} {getattr(exc, 'path', None)}\")\n",
        encoding="utf-8")
    flagged = sorted({site[1] for site in _flagged(exception_quotes(tmp_path))})
    # e hands alr's own refusal on; ok quotes no message text
    assert flagged == ["a", "b", "c", "d", "f", "g", "h", "i", "j", "k", "l", "m", "n", "p"]
    # a site named in INT_CODE_SITES may show its class's int code, and only that
    allowed = {("bad.py", "p", ("HTTPError",)): "urllib's HTTPError: code is the HTTP status",
               ("bad.py", "k", ("SystemExit",)): "planted"}
    flagged = sorted({site[1] for site in _flagged(exception_quotes(tmp_path, allowed))})
    assert flagged == ["a", "b", "c", "d", "f", "g", "h", "i", "j", "l", "m", "n"]
